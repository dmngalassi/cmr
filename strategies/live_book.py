"""Live (paper) book: the rules of a book of config/book.yaml, run forward one market day at a time.

Same rules and same timing as the backtest: signal at settle t, entry at settle t+1, SL / TP / max hold / roll
checked at each settle. What is different from strategies/book.py:
  - the book starts empty: a line enters only on trades its backtest decides from the start date on
    (a trade already open that day is skipped, the line waits for the next one);
  - the state (open positions, orders) is carried from the log, days already written are never recomputed;
  - a settle revised after we used it enters as an ADJUST row on the first new day;
  - drawdown from the P&L peak >= dd_close: everything out at the next settle, book stopped.

One day t, in order (process_day):
  1. P&L of the open positions over (t-1, t], then exits: SL, TP, MAXHOLD, ROLL (engine order)
  2. orders decided at t-1 are filled at the settle of t
  3. orders for t+1: lots = floor(line budget / (VaR * contract size)), then VaR and stress limits

Example with made-up numbers, Brent carry: budget $60k, VaR 4.00 $/bbl -> 60,000 / (4.00 x 1,000) = 15 lots
    long at 78.00, 1.5 VaR = 6.00 -> SL 72.00, TP 84.00; settle 84.50 -> out at 84.00
    P&L = 6.00 x 15 x 1,000 = 90,000, less 150 of costs on each side = 89,700

Nothing here writes to disk: strategies/live_log.py does.
"""

import copy
import math

import numpy as np
import pandas as pd

from backtest.engine import simulate_series
from backtest.io import DATE_FORMAT, load_px, load_strategies_config, load_traded, resolve_params
from strategies.book import (
    PAIR_LOTS,
    compute_weights,
    es_and_components,
    load_book_config,
    stress_scale,
    var_and_components,
)
from strategies.signals import SIGNAL_BUILDERS
from strategies.v1.curve_mom_pairs import PAIR_SETS, TICKERS, load_panel, simulate_pairs


# adj_pnl: USD not explained by lots x price, a revised settle (ADJUST) or a pair closed at its SL / TP level.
# net_pnl: result of the whole trade after costs, only on the row that closes it -> the column sums to the closed P&L.
TRADE_COLUMNS = ["trade_date", "signal_date", "line", "trade_id", "action", "reason", "ticker", "matkey",
                 "lots_requested", "lots", "price", "cost", "signal_value", "entry_var", "sl_level", "tp_level",
                 "adj_pnl", "net_pnl"]
POSITION_COLUMNS = ["line", "trade_id", "ticker", "matkey", "lots", "entry_date", "entry_price", "settle",
                    "sl_level", "tp_level", "days_held", "open_pnl", "var_standalone", "var_component"]
ORDER_COLUMNS = ["decided_on", "line", "trade_id", "action", "reason", "ticker", "lots_requested", "lots",
                 "signal_value", "entry_var", "line_budget"]


def empty_state() -> dict:
    """State of a book that has not started: what is carried from one day to the next."""
    return {"positions": [], "orders": [], "next_trade_id": 1, "cum_pnl": 0.0, "peak_pnl": 0.0,
            "stopped_on": None}


# ------------------------------------------------------------------ market data and signals
class Market:
    """Prices, unit backtests and line budgets of a book, up to the last settle present for every market."""

    def __init__(self, book: str, variant: str, source: str = "live", until: pd.Timestamp | None = None):
        self.cfg = load_book_config(book, variant)
        self.g = load_strategies_config()["global"]
        if float(self.cfg["cap_from_util"]) > 0 or self.cfg.get("stress_scope", "history") != "history":
            raise ValueError("The live book supports cap_from_util 0 and stress_scope history only.")
        self.usd = {t: float(v) for t, v in self.g["contract_size"].items()}
        self.lines = [self._load_line(spec, source) for spec in self.cfg["lines"]]
        last = min(ln["last"] for ln in self.lines)
        self.last = last if until is None else min(last, until)
        for ln in self.lines:
            self._simulate(ln)
        self.by_name = {ln["line"]: ln for ln in self.lines}

        self.cal = pd.DatetimeIndex(sorted(set().union(*[set(ln["pnl"]["_date"]) for ln in self.lines])))
        weights = compute_weights(self.lines, self.cal, self.cfg)
        self.budget = weights.set_index(["_date", "line"])["budget"].to_dict()

        # price changes per series held: on the book calendar for the VaR, on every past day for the stress
        full = {}
        for ln in self.lines:
            for ticker in ln["radj"]:
                key = (ticker, ln["dataset"], ln["mseries"])
                if key not in full:
                    px = load_px(ticker, source, "radj", ln["dataset"])
                    px = px[(px["mseries"] == ln["mseries"]) & (px["_date"] <= self.last)].drop_duplicates("_date")
                    full[key] = px.set_index("_date")["value"].sort_index().diff().dropna()
        hcal = pd.DatetimeIndex(sorted(set().union(*[set(x.index) for x in full.values()])))
        self.hcal = hcal
        self.chg = {k: x.reindex(self.cal).fillna(0.0).to_numpy() for k, x in full.items()}
        self.chg_long = {k: x.reindex(hcal).fillna(0.0).to_numpy() for k, x in full.items()}
        self.first = {k: int(hcal.searchsorted(x.index[0])) for k, x in full.items()}

        fixed = pd.concat([load_px(t, source, "fixed", "outright").assign(ticker=t) for t in TICKERS])
        self.fixed_rows = fixed[fixed["_date"] <= self.last]
        self.fixed = dict(zip(zip(fixed["ticker"], fixed["matkey"], fixed["_date"]), fixed["value"]))

    def _load_line(self, spec: dict, source: str) -> dict:
        """Prices held, signals and exit rules of one line, computed in memory (data/sst is not touched)."""
        strategy, param_set, ticker = spec["strategy"], spec["param_set"], spec["ticker"]
        name = f"{strategy}/{param_set}"
        if ticker == "PAIR":
            params = resolve_params(strategy, PAIR_SETS[param_set])
            panel = load_panel(source, params)
            dataset, mseries = "outright", 2
            line = {"line": name, "panel": panel,
                    "radj": {t: panel["price"][t] for t in TICKERS}, "matkey": {t: panel["matkey"][t] for t in TICKERS}}
        else:
            params = {**resolve_params(strategy, param_set), "_ticker": ticker}
            if params["exit"]["exit_on_flip"]:
                raise ValueError(f"{name}: exit_on_flip is not supported by the live book.")
            signals = SIGNAL_BUILDERS[strategy](ticker, source, params)
            if {"hold", "report"} & set(signals) or signals["mseries"].nunique() != 1:
                raise ValueError(f"{name}: hold / report signals and several mseries are not supported.")
            dataset, mseries = params["params"]["dataset"], int(signals["mseries"].iloc[0])
            radj, var = load_traded(ticker, source, params)
            rows = (radj.loc[radj["mseries"] == mseries, ["_date", "matkey", "value"]]
                    .merge(var.loc[var["mseries"] == mseries, ["_date", "value"]].rename(columns={"value": "var"}),
                           on="_date", how="left")
                    .merge(signals[["_date", "signal", "signal_value"]], on="_date", how="left")
                    .sort_values("_date").reset_index(drop=True))
            rows["signal"] = rows["signal"].fillna(0).astype(int)
            table = rows.set_index("_date")
            line = {"line": f"{ticker} {name}", "rows": rows,
                    "radj": {ticker: table["value"]}, "matkey": {ticker: table["matkey"]}}
            if rows["var"].last_valid_index() is None:
                raise ValueError(f"{line['line']}: no VaR.")
            line["last"] = rows["_date"].iloc[rows["var"].last_valid_index()]
        line.setdefault("last", min(s.index.max() for s in line["radj"].values()))
        return {**line, "strategy": strategy, "ticker": ticker, "dataset": dataset, "mseries": mseries,
                "params": params}

    def _simulate(self, ln: dict) -> None:
        """Unit backtest ($100k of VaR) up to the last settle -> unit P&L for the budgets and the entries by day.

        A dummy day is added at the end, so the engine itself tells which trade it would open at the next
        settle: entries[t] is the trade decided at the settle of t.
        """
        dummy = self.last + pd.Timedelta(days=1)
        if ln["ticker"] == "PAIR":
            panel = {}
            for field, table in ln["panel"].items():
                table = table[table.index <= self.last]
                panel[field] = pd.concat([table, table.iloc[[-1]].set_axis([dummy])])
            pnl, trades = simulate_pairs(panel, ln["params"])
            start = pd.to_datetime(ln["params"]["params"]["start"], format=DATE_FORMAT)
            pnl = pnl[pnl["_date"] >= start]
            dates, score = panel["price"].index, panel["momentum"]
            trades = trades.to_dict("records")
        else:
            rows = ln["rows"][ln["rows"]["_date"] <= self.last]
            rows = pd.concat([rows, rows.iloc[[-1]].assign(_date=dummy)], ignore_index=True)
            daily, trades, _ = simulate_series(rows, ln["params"])
            pnl = pd.DataFrame(daily)
            pnl["net_pnl"] = pnl["gross_pnl"] - pnl["cost"]
            dates = pd.DatetimeIndex(rows["_date"])

        pnl = pnl[pnl["_date"] < dummy]
        ln["pnl"] = pnl[["_date", "net_pnl"]].assign(net_pnl=pnl["net_pnl"].round(2)).reset_index(drop=True)
        ln["dates"] = dates[:-1]
        ln["entries"] = {}
        for tr in trades:
            if ln["ticker"] == "PAIR":
                entry = pd.to_datetime(tr["entry_date"], format=DATE_FORMAT)
                decided = dates[dates.get_loc(entry) - 1]
                gap = score.loc[decided, tr["long"]] - score.loc[decided, tr["short"]]
                order = {"unit": {tr["long"]: int(tr["lots_long"]), tr["short"]: int(tr["lots_short"])},
                         "var": None, "signal_value": round(float(gap), 5)}
            else:
                decided = dates[dates.get_loc(tr["entry_date"]) - 1]
                order = {"unit": {ln["ticker"]: int(tr["side"] * tr["lots"])}, "var": float(tr["entry_var"]),
                         "signal_value": float(tr["entry_signal_value"])}
            ln["entries"][decided] = order

    # -------------------------------------------------------------- small helpers
    def key(self, line: str, ticker: str) -> tuple:
        ln = self.by_name[line]
        return ticker, ln["dataset"], ln["mseries"]

    def move(self, line: str, legs: dict, changes: dict) -> np.ndarray:
        """USD of the lots in `legs` for every price change in `changes`."""
        return sum(n * self.usd[t] * changes[self.key(line, t)] for t, n in legs.items())

    def cost_per_lot(self, line: str, ticker: str) -> float:
        """USD per lot and per side: 1 tick per leg."""
        g = self.by_name[line]["params"]["global"]
        legs = int(g["legs_per_dataset"][self.by_name[line]["dataset"]])
        return float(g["cost_per_side"][ticker]) * legs * self.usd[ticker]

    def settle(self, line: str, ticker: str, matkey: str, day: pd.Timestamp) -> float:
        """Settle of the contract; near minus far leg for a calendar spread (ts112 = M1 - M12)."""
        dataset = self.by_name[line]["dataset"]
        price = self.fixed.get((ticker, matkey, day), np.nan)
        if dataset == "outright":
            return float(price)
        return float(price - self.fixed.get((ticker, far_leg(matkey, dataset), day), np.nan))


def far_leg(near: str, dataset: str) -> str:
    """Far contract of a calendar spread: ts112 = M1 minus M12, 11 months later. '022027' -> '012028'."""
    month = int(near[2:]) * 12 + int(near[:2]) - 1 + int(dataset[3:]) - int(dataset[2])
    return f"{month % 12 + 1:02d}{month // 12}"


def contract(line: dict, matkey: str) -> str:
    """Contract as written in the log: '022027', or both legs of a spread '022027/012028'."""
    return matkey if line["dataset"] == "outright" else f"{matkey}/{far_leg(matkey, line['dataset'])}"


def book_legs(order: dict, book_lots: int) -> dict:
    """Whole lots per ticker. A pair is sized in percent of its $100k unit trade.

    Example: unit long 27 B / short 21 RB, 190% -> 51.3 / -39.9 -> 51 / -40.
    """
    if order["var"] is not None:
        (ticker, unit), = order["unit"].items()
        return {ticker: int(math.copysign(book_lots, unit))}
    return {t: int(abs(u * book_lots / PAIR_LOTS) + 0.5) * (1 if u > 0 else -1) for t, u in order["unit"].items()}


# ------------------------------------------------------------------ one day
def process_day(mkt: Market, state: dict, day: pd.Timestamp, limits: dict) -> dict:
    """Move the book from the previous settle to the settle of `day`.

    limits: dd_warn and dd_close in USD. Returns state (new), trades, positions, orders (tables) and book (dict).
    """
    state = copy.deepcopy(state)
    rows, gross_day, cost_day, adjust_day = [], 0.0, 0.0, 0.0
    text = day.strftime(DATE_FORMAT)

    # 1. open positions: revised settles, P&L of the day, exits
    still_open = []
    for pos in state["positions"]:
        if day not in mkt.by_name[pos["line"]]["matkey"][next(iter(pos["legs"]))].index:
            still_open.append(pos)                       # this market did not settle (holiday)
            continue
        adjust, gross, cost, closed, new_rows = _mark(mkt, pos, day)
        adjust_day += adjust
        gross_day += gross + adjust
        cost_day += cost
        rows += [{"trade_date": text, **r} for r in new_rows]
        if not closed:
            still_open.append(pos)
    state["positions"] = still_open

    # 2. orders of the previous settle are filled at this one
    waiting = []
    for order in state["orders"]:
        ln = mkt.by_name[order["line"]]
        if any(day not in ln["matkey"][t].index for t in order["unit"]):
            waiting.append(order)
            continue
        pos, cost, new_rows = _fill(mkt, order, day)
        cost_day += cost
        rows += [{"trade_date": text, **r} for r in new_rows]
        state["positions"].append(pos)
    state["orders"] = waiting

    # 3. drawdown rule, then orders for the next settle
    net = gross_day - cost_day
    state["cum_pnl"] += net
    state["peak_pnl"] = max(state["peak_pnl"], state["cum_pnl"])
    drawdown = state["cum_pnl"] - state["peak_pnl"]
    if state["stopped_on"] is None and drawdown <= -float(limits["dd_close"]):
        state["stopped_on"] = text
        state["orders"] = []
        for pos in state["positions"]:
            pos["close_next"] = True
    risk = _decide(mkt, state, day)

    book = {"valuedate": text, "gross_pnl": gross_day, "adjust_pnl": adjust_day, "cost": cost_day, "net_pnl": net,
            "cum_pnl": state["cum_pnl"], "drawdown": drawdown,
            "status": "STOPPED" if state["stopped_on"] else
                      "WARNING" if drawdown <= -float(limits["dd_warn"]) else "OK",
            "n_positions": len(state["positions"]), "n_orders": len(state["orders"]), **risk["book"]}
    return {
        "state": state,
        "trades": pd.DataFrame(rows, columns=TRADE_COLUMNS),
        "positions": _positions_table(mkt, state, day, risk["var"]),
        "orders": _orders_table(state, text),
        "book": book,
    }


def _mark(mkt: Market, pos: dict, day: pd.Timestamp) -> tuple[float, float, float, bool, list]:
    """P&L of one position over the day and its exit, if any: (adjust, gross, cost, closed, log rows)."""
    name, ln = pos["line"], mkt.by_name[pos["line"]]
    ex, g, pair = ln["params"]["exit"], ln["params"]["global"], pos["var"] is None
    entry = pd.to_datetime(pos["entry_date"], format=DATE_FORMAT)
    legs, rows = pos["legs"], []
    unit_scale = pos["book_lots"] / PAIR_LOTS if pair else 1.0

    # Settles revised since they were used: true-up of the P&L already booked, at today's lots.
    adjust = 0.0
    for ticker, lots in legs.items():
        series = ln["radj"][ticker]
        prev = series.index[series.index.get_loc(day) - 1]
        diff = float(series.loc[prev] - series.loc[entry]) - pos["cum_chg"][ticker]
        if abs(diff) > 0.5 * float(g["cost_per_side"][ticker]):
            usd = lots * mkt.usd[ticker] * diff
            adjust += usd
            pos["cum_chg"][ticker] += diff
            pos["unit_gross"] += pos["unit"][ticker] * mkt.usd[ticker] * diff
            rows.append(_row(pos, "ADJUST", "PRICE_REVISED", ticker, contract(ln, pos["matkey"][ticker]), 0,
                             adj_pnl=usd))

    gross = 0.0
    for ticker, lots in legs.items():
        series = ln["radj"][ticker]
        i = series.index.get_loc(day)
        chg = float(series.iloc[i] - series.iloc[i - 1])
        chg = 0.0 if math.isnan(chg) else chg
        gross += lots * mkt.usd[ticker] * chg
        pos["cum_chg"][ticker] += chg
        pos["unit_gross"] += pos["unit"][ticker] * mkt.usd[ticker] * chg
    pos["days"] += 1

    # Exits, in the order of the engine. Single market: price move in our favour vs k x entry VaR.
    # Pair: P&L of the unit trade vs k x $100k.
    if pair:
        budget = float(g["budget_var_usd"]["outright"])
        move, slip = pos["unit_gross"], sum(abs(u) * float(g["stop_slippage"][t]) * mkt.usd[t]
                                            for t, u in pos["unit"].items())
    else:
        (ticker, lots), = legs.items()
        budget, slip = pos["var"], float(g["stop_slippage"][ticker])
        move = math.copysign(1, lots) * pos["cum_chg"][ticker]
    now = {t: ln["matkey"][t].loc[day] for t in legs}
    rolled = [t for t in legs if now[t] != pos["matkey"][t]]
    same_day = ln["params"]["params"].get("roll_mode", "exit") == "same_day"
    reason = None
    if ex["sl_var"] is not None and move <= -ex["sl_var"] * budget:
        reason = "SL"
    elif ex["tp_var"] is not None and move >= ex["tp_var"] * budget:
        reason = "TP"
    elif ex["max_hold"] is not None and pos["days"] >= int(ex["max_hold"]):
        reason = "MAXHOLD"
    elif rolled and not same_day:
        reason = "ROLL"
    elif pos.get("close_next"):
        reason = "BOOK_STOP"

    level_adj = 0.0
    if reason in ("SL", "TP") and g.get("stop_fill") == "level":
        level = ex["tp_var"] * budget if reason == "TP" else -ex["sl_var"] * budget - slip
        per_unit = unit_scale if pair else abs(next(iter(legs.values()))) * mkt.usd[ticker]
        level_adj = (level - move) * per_unit
        gross += level_adj
    pos["gross"] += gross + adjust

    if reason:
        cost = sum(abs(n) * mkt.cost_per_lot(name, t) for t, n in legs.items())
        pos["cost"] += cost
        for j, (ticker, lots) in enumerate(legs.items()):
            price = mkt.settle(name, ticker, pos["matkey"][ticker], day)
            if level_adj and not pair:
                price += level_adj / (lots * mkt.usd[ticker])
            first = j == 0                                # result of the whole trade, on its first row
            rows.append(_row(pos, "EXIT", reason, ticker, contract(ln, pos["matkey"][ticker]), -lots,
                             price=price, cost=abs(lots) * mkt.cost_per_lot(name, ticker),
                             adj_pnl=level_adj if first and pair else np.nan,
                             net_pnl=pos["gross"] - pos["cost"] if first else np.nan))
        return adjust, gross, cost, True, rows

    cost = 0.0
    if rolled:                                            # calendar roll at this settle: out and in again
        for ticker in rolled:
            lots, half = legs[ticker], abs(legs[ticker]) * mkt.cost_per_lot(name, ticker)
            for matkey, n in ((pos["matkey"][ticker], -lots), (now[ticker], lots)):
                rows.append(_row(pos, "ROLL", "ROLL", ticker, contract(ln, matkey), n,
                                 price=mkt.settle(name, ticker, matkey, day), cost=half))
            cost += 2 * half
            pos["matkey"][ticker] = now[ticker]
    if pos.get("trim_to") is not None:                    # VaR limit: cut decided at the previous settle
        new = book_legs(pos, pos["trim_to"])
        for ticker, lots in legs.items():
            cut = new[ticker] - lots
            if cut:
                c = abs(cut) * mkt.cost_per_lot(name, ticker)
                cost += c
                rows.append(_row(pos, "TRIM", "VAR_LIMIT", ticker, contract(ln, pos["matkey"][ticker]), cut,
                                 price=mkt.settle(name, ticker, pos["matkey"][ticker], day), cost=c))
        pos["legs"], pos["book_lots"], pos["trim_to"] = new, pos["trim_to"], None
    pos["cost"] += cost
    closed = pos["book_lots"] == 0
    if closed:                                            # cut to zero: the result goes on the last TRIM row
        rows[-1]["net_pnl"] = pos["gross"] - pos["cost"]
    return adjust, gross, cost, closed, rows


def _fill(mkt: Market, order: dict, day: pd.Timestamp) -> tuple[dict, float, list]:
    """Order -> position at the settle of `day`: (position, cost, log rows)."""
    name, ln = order["line"], mkt.by_name[order["line"]]
    legs = book_legs(order, order["book_lots"])
    pos = {**order, "legs": legs, "matkey": {t: ln["matkey"][t].loc[day] for t in legs},
           "entry_date": day.strftime(DATE_FORMAT), "days": 0, "cum_chg": {t: 0.0 for t in legs},
           "unit_gross": 0.0, "gross": 0.0, "cost": 0.0, "trim_to": None}
    pos["entry_price"] = {t: mkt.settle(name, t, pos["matkey"][t], day) for t in legs}
    asked = book_legs(order, order["lots_requested"])
    rows = []
    for ticker, lots in legs.items():
        cost = abs(lots) * mkt.cost_per_lot(name, ticker)
        pos["cost"] += cost
        sl, tp = _levels(mkt, pos, ticker, day)
        rows.append({**_row(pos, "ENTRY", "SIGNAL", ticker, contract(ln, pos["matkey"][ticker]), lots,
                            price=pos["entry_price"][ticker], cost=cost),
                     "lots_requested": asked[ticker], "sl_level": sl, "tp_level": tp})
    return pos, pos["cost"], rows


def _row(pos: dict, action: str, reason: str, ticker: str, matkey: str, lots: int, **values) -> dict:
    return {"signal_date": pos["decided_on"] if action == "ENTRY" else "", "line": pos["line"],
            "trade_id": pos["trade_id"], "action": action, "reason": reason, "ticker": ticker, "matkey": matkey,
            "lots": lots, "signal_value": pos["signal_value"] if action == "ENTRY" else np.nan,
            "entry_var": pos["var"] if action == "ENTRY" else np.nan, **values}


def _levels(mkt: Market, pos: dict, ticker: str, day: pd.Timestamp) -> tuple[float, float]:
    """SL and TP as prices of the contract held now. A pair has them on its P&L, not on a price: nan."""
    if pos["var"] is None:
        return np.nan, np.nan
    ex = mkt.by_name[pos["line"]]["params"]["exit"]
    side = 1 if pos["legs"][ticker] > 0 else -1
    zero = mkt.settle(pos["line"], ticker, pos["matkey"][ticker], day) - pos["cum_chg"][ticker]
    return tuple(zero + side * sign * k * pos["var"] if k is not None else np.nan
                 for sign, k in ((-1, ex["sl_var"]), (1, ex["tp_var"])))


# ------------------------------------------------------------------ orders for the next settle
def _decide(mkt: Market, state: dict, day: pd.Timestamp) -> dict:
    """New orders and trims at the settle of `day`, with the limits of config/book.yaml (rules of strategies/book.py)."""
    cfg, i = mkt.cfg, mkt.cal.get_loc(day)
    q, window = float(cfg["var_q"]), int(cfg["var_window"])
    limit = float(cfg["limit"])
    target = float(cfg["act_at"]) * limit
    lo = max(0, i - window + 1)
    if i + 1 < window:
        raise ValueError(f"Less than {window} days of prices before {day:%d-%m-%Y}: no VaR.")
    recent = {k: x[lo:i + 1] for k, x in mkt.chg.items()}
    end = int(mkt.hcal.searchsorted(day, side="right"))

    held = [p for p in state["positions"] if not p.get("close_next")]
    waiting = list(state["orders"])                       # market closed today: still to be filled
    busy = {p["line"] for p in state["positions"]} | {o["line"] for o in state["orders"]}
    new = []
    for ln in mkt.lines:
        order, budget = ln["entries"].get(day), mkt.budget.get((day, ln["line"]))
        if state["stopped_on"] or order is None or budget is None or ln["line"] in busy or np.isnan(budget):
            continue
        if order["var"] is None:
            lots = math.floor(budget / float(mkt.g["budget_var_usd"]["outright"]) * PAIR_LOTS)
        else:
            lots = min(math.floor(budget / (order["var"] * mkt.usd[ln["ticker"]])),
                       int(mkt.g["max_lots"][ln["ticker"]]))
        new.append({"line": ln["line"], "decided_on": day.strftime(DATE_FORMAT), **order,
                    "lots_requested": int(lots), "book_lots": int(lots), "line_budget": float(budget)})

    def scenarios(items, changes, rows=slice(None)):
        if not items:
            return np.zeros((0, len(next(iter(changes.values()))[rows])))
        return np.vstack([mkt.move(it["line"], book_legs(it, it["book_lots"]), changes)[rows] for it in items])

    # VaR limit: cut the open trades first (highest component VaR), then the new ones
    s_open, s_new = scenarios(held, recent), scenarios(new, recent)
    v0 = var_and_components(s_open, q)[0] if held else 0.0
    v1 = var_and_components(np.vstack([s_open, s_new]), q)[0] if held or new else 0.0
    zone, scale = "normal", 1.0
    if v0 > target:
        zone, scale = "trimmed", 0.0
        _trim(held, s_open, q, target)
    elif v1 > target and new:
        zone = "scaled"
        scale = max(0.0, min(1.0, (target - v0) / (v1 - v0))) if v1 > v0 else 0.0
    after = [{**p, "book_lots": p["book_lots"] if p.get("trim_to") is None else p["trim_to"]} for p in held]

    # stress limit: worst past day on open + new, only the new ones are cut
    def past_days(items):
        return slice(max(mkt.first[mkt.key(it["line"], t)] for it in items for t in it["unit"]), end)

    if cfg.get("stress_limit") and new and scale > 0:
        days = past_days(after + new)
        o, n = (scenarios(x, mkt.chg_long, days).sum(axis=0) for x in (after, new))
        cut = stress_scale(o if after else 0 * n, n, float(cfg["stress_limit"]), scale)
        if cut < scale:
            scale, zone = cut, "stress"
    for order in new:
        order["book_lots"] = math.floor(order["lots_requested"] * scale)
        if order["book_lots"] > 0:
            order["trade_id"] = state["next_trade_id"]
            state["next_trade_id"] += 1
            state["orders"].append(order)

    # risk of the book carried to the next settle
    carried = [p for p in after if p["book_lots"]] + waiting + [o for o in new if o["book_lots"] > 0]
    out = {"var95": 0.0, "var_util": 0.0, "es975": 0.0, "worst_past_day": 0.0, "worst_past_date": "",
           "zone": zone, "entry_scale": scale}
    detail = {}
    if carried:
        S = scenarios(carried, recent)
        var, comp = var_and_components(S, q)
        out.update(var95=var, var_util=var / limit, es975=es_and_components(S, float(cfg.get("es_q", 0.975)))[0])
        days = past_days(carried)
        past = scenarios(carried, mkt.chg_long, days).sum(axis=0)
        j = int(np.argmin(past))
        out.update(worst_past_day=float(past[j]), worst_past_date=mkt.hcal[days.start + j].strftime(DATE_FORMAT))
        detail = {it["trade_id"]: (float(-np.quantile(S[n], 1 - q)), float(comp[n])) for n, it in enumerate(carried)}
    return {"book": out, "var": detail}


def _trim(held: list, scen: np.ndarray, q: float, target: float) -> None:
    """Set trim_to on open positions: fewest lots that bring the VaR to target, highest component VaR first."""
    lots = [p["book_lots"] for p in held]
    unit = np.vstack([scen[j] / lots[j] for j in range(len(held))])
    scen, done = scen.copy(), set()
    var, comp = var_and_components(scen, q)
    while var > target and len(done) < len(held):
        todo = [j for j in np.argsort(-comp) if j not in done and comp[j] > 0]
        if not todo:
            break
        j = todo[0]

        def var_with(cut):
            trial = scen.copy()
            trial[j] = unit[j] * (lots[j] - cut)
            return var_and_components(trial, q)[0]

        a, b = 0, lots[j]
        if var_with(b) <= target:
            while b - a > 1:
                m = (a + b) // 2
                a, b = (m, b) if var_with(m) > target else (a, m)
        scen[j] = unit[j] * (lots[j] - b)
        held[j]["trim_to"] = int(lots[j] - b)
        done.add(j)
        var, comp = var_and_components(scen, q)


# ------------------------------------------------------------------ tables
def _positions_table(mkt: Market, state: dict, day: pd.Timestamp, risk: dict) -> pd.DataFrame:
    rows = []
    for pos in state["positions"]:
        ln = mkt.by_name[pos["line"]]
        for j, (ticker, lots) in enumerate(pos["legs"].items()):
            sl, tp = _levels(mkt, pos, ticker, day)
            var, comp = risk.get(pos["trade_id"], (np.nan, np.nan)) if j == 0 else (np.nan, np.nan)
            rows.append((pos["line"], pos["trade_id"], ticker, contract(ln, pos["matkey"][ticker]), lots,
                         pos["entry_date"], pos["entry_price"][ticker],
                         mkt.settle(pos["line"], ticker, pos["matkey"][ticker], day), sl, tp, pos["days"],
                         pos["gross"] - pos["cost"] if j == 0 else np.nan, var, comp))
    return pd.DataFrame(rows, columns=POSITION_COLUMNS)


def _orders_table(state: dict, day: str) -> pd.DataFrame:
    """What will be done at the next settle whatever the price: entries, trims, book stop."""
    rows = []
    for order in state["orders"]:
        legs, asked = book_legs(order, order["book_lots"]), book_legs(order, order["lots_requested"])
        rows += [(order["decided_on"], order["line"], order["trade_id"], "ENTRY", "SIGNAL", t, asked[t], n,
                  order["signal_value"], order["var"], order["line_budget"]) for t, n in legs.items()]
    for pos in state["positions"]:
        if pos.get("close_next"):
            target, action, reason = 0, "EXIT", "BOOK_STOP"
        elif pos.get("trim_to") is not None:
            target, action, reason = pos["trim_to"], "TRIM", "VAR_LIMIT"
        else:
            continue
        new = book_legs(pos, target)
        rows += [(day, pos["line"], pos["trade_id"], action, reason, t, np.nan, new[t] - n, np.nan, np.nan, np.nan)
                 for t, n in pos["legs"].items()]
    return pd.DataFrame(rows, columns=ORDER_COLUMNS)
