"""Relative curve momentum: long M2 of the strongest market, short M2 of the weakest, same VaR per leg.

The engine trades one instrument at a time, so the pair has its own small simulation. Timing, sizing
and costs are those of backtest/engine.py: signal at settle t, entry at t+1, 1-day VaR budget per leg,
1 tick per side and per leg, no entry on the day of an exit.
    exit: pair P&L beyond +-k times the budget of ONE leg, or the first roll of the two contracts.
    With the global stop_fill "level" the pair closes exactly at +-k, and a stop pays the slippage on both legs.

Example with made-up numbers: HO +0.038, CL +0.016, B +0.008, RB -0.014 -> long HO M2, short RB M2
    fast exit: closed when the two legs together make or lose $150k (1.5 x $100k)

Run (repo root):  python -m strategies.v1.curve_mom_pairs
Writes data/sst/<source>/PAIR/curve_mom/<name>/{pnl,trades}/outright.parquet and params.yaml, read by the
results page. In-sample only, unless 2023 onwards was revealed for that pair (oos_revealed.yaml).
"""

import math
from datetime import date

import pandas as pd
import yaml

from backtest.io import (
    DATE_FORMAT,
    load_px,
    max_lots,
    resolve_params,
    sample_label,
    save_table,
    sst_dir,
    write_params_snapshot,
)
from strategies.v1.curve_mom import HELD_MSERIES, curve_momentum


TICKERS = ["CL", "B", "HO", "RB"]
PAIR_TICKER = "PAIR"          # folder name of the pair under data/sst/<source>/
# name of the pair test -> param_set of curve_mom with the same window and exit
PAIR_SETS = {
    "pair_3m_fast": "own_3m_fast",
    "pair_3m_swing": "own_3m_swing",
    "pair_12m_fast": "own_12m_fast",
    "pair_12m_swing": "own_12m_swing",
}
ID_COLUMNS = ["strategy", "ticker", "dataset", "mseries"]
PNL_COLUMNS = ["valuedate", *ID_COLUMNS, "long", "short",
               "lots",        # 1 = pair open over (t-1, t], 0 = flat; lots per leg are in the trades
               "gross_pnl", "cost", "net_pnl", "cum_pnl", "sample"]
TRADE_COLUMNS = ["trade_id", *ID_COLUMNS, "long", "short", "matkey_long", "matkey_short",
                 "entry_date", "exit_date", "lots_long", "lots_short", "days_held", "exit_reason",
                 "gross_pnl", "cost", "net_pnl", "sample"]


def load_panel(source: str, params: dict) -> dict[str, pd.DataFrame]:
    """field -> table of dates x tickers, on the days when all four markets settled."""
    frames = {}
    for ticker in TICKERS:
        data = curve_momentum(ticker, source, params["params"]).set_index("_date")
        for name, layer in (("price", "radj"), ("var", f"var/{params['global']['var_parameter']}")):
            px = load_px(ticker, source, layer, "outright")
            px = px[px["mseries"] == HELD_MSERIES].drop_duplicates("_date").set_index("_date")["value"]
            data[name] = px.reindex(data.index)
        frames[ticker] = data
    fields = ["matkey", "momentum", "shadow", "can_enter", "price", "var"]
    return {f: pd.concat({t: d[f] for t, d in frames.items()}, axis=1, join="inner").sort_index()
            for f in fields}


def simulate_pairs(panel: dict[str, pd.DataFrame], params: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Day-by-day simulation of the pair: (daily P&L, trades)."""
    g = params["global"]
    budget = float(g["budget_var_usd"]["outright"])
    stop, target = params["exit"]["sl_var"] * budget, params["exit"]["tp_var"] * budget
    size, tick = g["contract_size"], g["cost_per_side"]
    score = panel["momentum"].mask(panel["shadow"].astype(bool))
    price, matkey, dates = panel["price"], panel["matkey"], panel["price"].index

    def leg_lots(ticker: str, var: float) -> int:
        if not var > 0 or 2 * tick[ticker] / var > g["max_cost_pct_var"]:
            return 0
        lots = math.floor(budget / (var * size[ticker]))
        cap = max_lots(params, ticker)
        return lots if cap is None else min(lots, cap)

    daily, trades, pos = [], [], None
    for i in range(1, len(dates)):
        gross = cost = 0.0
        held = (pos["long"], pos["short"]) if pos else ("", "")
        if pos:
            for ticker, lots in pos["lots"].items():
                gross += lots * (price[ticker].iloc[i] - price[ticker].iloc[i - 1]) * size[ticker]
            pos["gross"] += gross
            pos["days"] += 1
            rolled = any(matkey[t].iloc[i] != pos["matkey"][t] for t in pos["lots"])
            reason = ("SL" if pos["gross"] <= -stop else "TP" if pos["gross"] >= target
                      else "ROLL" if rolled else None)
            if g.get("stop_fill") == "level" and reason in ("SL", "TP"):
                slippage = sum(abs(n) * g["stop_slippage"][t] * size[t] for t, n in pos["lots"].items())
                correction = (target if reason == "TP" else -stop - slippage) - pos["gross"]
                gross += correction
                pos["gross"] += correction
            if reason:
                cost = pos["cost_side"]
                trades.append(_trade(pos, dates[i], reason, 2 * cost))
                pos = None
        else:
            ranking = score.iloc[i - 1].dropna()
            if len(ranking) >= 2 and ranking.max() > ranking.min():
                long, short = ranking.idxmax(), ranking.idxmin()
                allowed = panel["can_enter"].iloc[i - 1]
                lots = {long: leg_lots(long, panel["var"][long].iloc[i - 1]),
                        short: -leg_lots(short, panel["var"][short].iloc[i - 1])}
                if allowed[long] and allowed[short] and all(lots.values()):
                    cost = sum(abs(n) * tick[t] * size[t] for t, n in lots.items())
                    pos = {"long": long, "short": short, "lots": lots, "entry": dates[i], "days": 0,
                           "gross": 0.0, "cost_side": cost,
                           "matkey": {t: matkey[t].iloc[i] for t in lots}}
        daily.append((dates[i], *held, gross, cost, gross - cost))
    if pos:
        trades.append(_trade(pos, dates[-1], "END", pos["cost_side"]))
    return pd.DataFrame(daily, columns=["_date", "long", "short", "gross_pnl", "cost", "net_pnl"]), pd.DataFrame(trades)


def _trade(pos: dict, exit_date, reason: str, cost: float) -> dict:
    return {
        "_date": pos["entry"],
        "entry_date": pos["entry"].strftime(DATE_FORMAT), "exit_date": exit_date.strftime(DATE_FORMAT),
        "long": pos["long"], "short": pos["short"],
        "matkey_long": pos["matkey"][pos["long"]], "matkey_short": pos["matkey"][pos["short"]],
        "lots_long": pos["lots"][pos["long"]], "lots_short": pos["lots"][pos["short"]],
        "days_held": pos["days"], "exit_reason": reason,
        "gross_pnl": round(pos["gross"], 2), "cost": round(cost, 2),
        "net_pnl": round(pos["gross"] - cost, 2),
    }


def run_curve_mom_pairs(source: str = "live", names: list[str] | None = None, reveal_oos: bool = False):
    """Simulate and save the pair tests.

    reveal_oos=True opens 2023 onwards for the named pairs and freezes their params, like backtest/report.py.
    A pair already revealed is always run to the latest settle.
    """
    if reveal_oos and not names:
        raise ValueError("reveal_oos=True needs the names of the pairs to open.")

    for name in names or list(PAIR_SETS):
        params = {**resolve_params("curve_mom", PAIR_SETS[name]), "param_set": name}
        params["params"]["rule"] = "pair"
        write_params_snapshot(params, source, PAIR_TICKER)      # refuses changes after the reveal
        folder = sst_dir(source, PAIR_TICKER, "curve_mom", name)
        stamp = folder / "oos_revealed.yaml"
        if reveal_oos and not stamp.exists():
            with stamp.open("w", encoding="utf-8") as file:
                yaml.safe_dump({"revealed_on": date.today().strftime(DATE_FORMAT), "params": params},
                               file, sort_keys=False)

        is_end = params["global"]["sample_split"]["is_end"]
        panel = load_panel(source, params)
        if not stamp.exists():
            last = pd.to_datetime(is_end, format=DATE_FORMAT)
            panel = {field: table[table.index <= last] for field, table in panel.items()}
        pnl, trades = simulate_pairs(panel, params)

        pnl = pnl[pnl["_date"] >= pd.to_datetime(params["params"]["start"], format=DATE_FORMAT)].copy()
        pnl["valuedate"] = pnl["_date"].dt.strftime(DATE_FORMAT)
        pnl["lots"] = (pnl["long"] != "").astype(int)
        pnl["cum_pnl"] = pnl["net_pnl"].cumsum()
        money = ["gross_pnl", "cost", "net_pnl", "cum_pnl"]
        pnl[money] = pnl[money].round(2)
        trades["trade_id"] = range(1, len(trades) + 1)
        for table in (pnl, trades):
            table["strategy"], table["ticker"] = "curve_mom", PAIR_TICKER
            table["dataset"], table["mseries"] = "outright", HELD_MSERIES
            table["sample"] = sample_label(table["_date"], is_end)
        save_table(pnl, folder / "pnl" / "outright.parquet", PNL_COLUMNS)
        save_table(trades, folder / "trades" / "outright.parquet", TRADE_COLUMNS)

        for sample, daily in pnl.groupby("sample")["net_pnl"]:
            print(f"{name} {sample}: Sharpe {daily.mean() / daily.std() * 252 ** 0.5:.2f}, "
                  f"net {daily.sum():,.0f}, {(trades['sample'] == sample).sum()} trades -> {folder}")


if __name__ == "__main__":
    run_curve_mom_pairs()
