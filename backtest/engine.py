"""Strategy-agnostic backtest engine: signals -> daily PnL and trades.

Timing (the only place with a lag):
    signal known at settle t  ->  entry at settle t+1  ->  first PnL on t+1 -> t+2.
Per day, for an open position:
    PnL_t = side * lots * radj change_t * contract_size   (size in the price's uom)
    exits checked at settle t, in order: SL -> TP -> MAXHOLD -> ROLL -> FLIP
    (SL/TP on the cumulative radj change since entry, in multiples of the
    entry VaR; ROLL = held matkey changes; FLIP uses the signal of t-1).
Sizing: lots = min(floor(budget / (VaR_eff * contract_size)), max_lots), fixed
at entry, with VaR_eff = max(VaR60_{t-1}, var_floor). TP/SL use VaR_eff too.
Costs: cost_per_side * legs * contract_size * lots, on entry and on exit.
Cost filter: an entry is skipped when 2 * cost_per_side * legs / VaR_eff >
global max_cost_pct_var (round-trip cost as a share of the 1-day risk).
No entry on the same day as an exit; re-entry from the next settle.
Signals with a `report` column (id of the report in use): after an SL no new entry
until the report changes.
Fill of SL and TP (param_set stop_fill, default "settle"):
    "settle" -> out at the settle of the day the level is passed (results before 27-12-2026).
    "level"  -> out at the SL/TP level itself, as a resting order would; an SL also pays
                stop_slippage (price units). A level touched and lost before the settle is not seen.
Roll (param_set roll_mode, default "exit"):
    "exit"     -> the trade closes when the held matkey changes (ROLL), re-entry
                  from the next settle if the signal is still on (r2v sets).
    "same_day" -> the position is rolled into the new contract at the same
                  settle (calendar roll): same trade, same lots, TP/SL/max-hold
                  counters carry on, roll cost = exit + entry cost; `rolls` counts it.
"""

import math

import pandas as pd

from backtest.io import (
    DATE_FORMAT,
    max_lots,
    var_floor,
    load_traded,
    resolve_params,
    sample_label,
    save_table,
    sst_dir,
    write_params_snapshot,
)


PNL_COLUMNS = [
    "valuedate",
    "strategy",
    "ticker",
    "dataset",
    "mseries",
    "matkey",        # contract the day's PnL was earned on
    "lots",          # signed position held over (t-1, t]
    "radj_chg",
    "gross_pnl",
    "cost",
    "net_pnl",
    "cum_pnl",
    "sample",
]

TRADE_COLUMNS = [
    "trade_id",
    "strategy",
    "ticker",
    "dataset",
    "mseries",
    "matkey",
    "entry_date",
    "exit_date",
    "side",
    "lots",
    "entry_signal_value",
    "entry_var",     # VaR_eff used for size and TP/SL
    "var_floored",   # VaR60 was below the floor
    "lots_capped",   # size hit max_lots
    "days_held",
    "exit_reason",   # SL / TP / MAXHOLD / ROLL / FLIP / END (still open at data end)
    "is_reentry",
    "rolls",         # same-day rolls inside the trade (roll_mode same_day)
    "gross_pnl",
    "cost",
    "net_pnl",
    "sample",
]


def simulate_series(series: pd.DataFrame, params: dict) -> tuple[list, list, int]:
    """Run the day-by-day state machine on one (ticker, dataset, mseries).

    series: sorted by _date with columns
        _date, matkey, value (radj), var, signal, signal_value [, hold] [, report]
    Returns (daily_rows, trade_rows, blocked_entry_days).
    """
    g = params["global"]
    ex = params["exit"]
    ticker = params["_ticker"]
    size = float(g["contract_size"][ticker])      # bbl (USD/bbl) or gal (USD/gal)
    budget_cfg = g["budget_var_usd"]
    budget = float(
        budget_cfg[params["params"]["dataset"]]
        if isinstance(budget_cfg, dict)
        else budget_cfg
    )
    cost_per_side_px = (
        float(g["cost_per_side"][ticker])
        * int(g["legs_per_dataset"][params["params"]["dataset"]])
    )                                            # price units, all legs
    cost_per_lot = cost_per_side_px * size
    max_cost = g.get("max_cost_pct_var")        # None = filter off
    sl, tp = ex["sl_var"], ex["tp_var"]
    floor_var = var_floor(params, ticker)
    lot_cap = max_lots(params, ticker)
    max_hold = ex["max_hold"]                    # None = no max hold (exit by TP/SL/roll)
    exit_on_flip = bool(ex["exit_on_flip"])
    roll_mode = params["params"].get("roll_mode", "exit")
    if roll_mode not in ("exit", "same_day"):
        raise ValueError(f"Unknown roll_mode '{roll_mode}' (exit | same_day).")

    stop_fill = params["params"].get("stop_fill", "settle")
    if stop_fill not in ("settle", "level"):
        raise ValueError(f"Unknown stop_fill '{stop_fill}' (settle | level).")
    slippage = float(params["params"].get("stop_slippage", 0.0))

    daily, trades = [], []
    blocked = 0                # entries skipped by the cost filter
    pos = None                 # open trade state
    last_exit_day = None       # index of the last exit
    last_exit_side = 0

    rows = series.reset_index(drop=True)
    # Optional `hold` column (event-entry strategies, e.g. cta band): `signal`
    # = entry event only, `hold` = state to keep. FLIP then uses hold
    # (whatever exit_on_flip says), and no re-entry happens unless a new
    # entry event fires. Without `hold`, behaviour is unchanged.
    has_hold = "hold" in rows.columns
    # Optional `report` column (e.g. cover): after an SL wait for the next report.
    has_report = "report" in rows.columns
    stopped_report = None      # report in use on the day of the last SL
    for i in range(1, len(rows)):
        prev, row = rows.iloc[i - 1], rows.iloc[i]
        chg = row["value"] - prev["value"]
        chg = 0.0 if pd.isna(chg) else float(chg)
        gross = cost = 0.0
        held_lots = 0
        pnl_matkey = prev["matkey"]

        # 1. Mark the open position to the settle of t, then check exits.
        if pos is not None:
            held_lots = pos["side"] * pos["lots"]
            gross = held_lots * chg * size
            pos["gross"] += gross
            pos["cum_chg"] += chg
            pos["days"] += 1

            move = pos["side"] * pos["cum_chg"]          # price units in our favour
            reason = None
            if sl is not None and move <= -sl * pos["var"]:
                reason = "SL"
            elif tp is not None and move >= tp * pos["var"]:
                reason = "TP"
            elif max_hold is not None and pos["days"] >= int(max_hold):
                reason = "MAXHOLD"
            elif row["matkey"] != pos["matkey"] and roll_mode == "exit":
                reason = "ROLL"
            elif has_hold and prev["hold"] != pos["side"]:
                reason = "FLIP"                          # hold state ended (always on when present)
            elif not has_hold and exit_on_flip and prev["signal"] != pos["side"]:
                reason = "FLIP"

            if stop_fill == "level" and reason in ("SL", "TP"):
                # Example: long, VaR 0.60, SL 3 -> level -1.80; settle at -2.40, slippage 0.05 -> out at -1.85.
                level = tp * pos["var"] if reason == "TP" else -sl * pos["var"] - slippage
                correction = (level - move) * pos["lots"] * size
                gross += correction
                pos["gross"] += correction

            if reason is None and row["matkey"] != pos["matkey"]:
                # same_day: calendar roll into the new contract at this settle.
                roll_cost = 2 * cost_per_lot * pos["lots"]
                cost += roll_cost
                pos["cost"] += roll_cost
                pos["matkey"] = row["matkey"]
                pos["rolls"] += 1

            if reason:
                exit_cost = cost_per_lot * pos["lots"]
                cost += exit_cost
                pos["cost"] += exit_cost
                trades.append(_close(pos, row["_date"], reason))
                last_exit_day, last_exit_side = i, pos["side"]
                if has_report and reason == "SL":
                    # Latest report published at this settle. With entry "release_day" the row of t
                    # already carries the report of t+1, not published yet.
                    same_day = params["params"].get("entry") == "release_day"
                    stopped_report = prev["report"] if same_day else row["report"]
                pos = None

        # 2. Flat (and not exited today): enter on yesterday's signal.
        elif last_exit_day != i:
            side = int(prev["signal"])
            if has_report and prev["report"] == stopped_report:
                side = 0                                 # stopped: wait for the next report
            var = prev["var"]
            floored = floor_var is not None and pd.notna(var) and var < floor_var
            if floored:
                var = floor_var
            too_costly = (
                max_cost is not None and side != 0 and pd.notna(var) and var > 0
                and 2 * cost_per_side_px / var > float(max_cost)
            )
            if too_costly:
                blocked += 1
            elif side != 0 and pd.notna(var) and var > 0:
                lots = math.floor(budget / (var * size))
                capped = lot_cap is not None and lots > lot_cap
                if capped:
                    lots = lot_cap
                if lots >= 1:
                    entry_cost = cost_per_lot * lots
                    cost += entry_cost
                    pos = {
                        "side": side,
                        "lots": lots,
                        "var": float(var),
                        "floored": bool(floored),
                        "capped": bool(capped),
                        "matkey": row["matkey"],          # contract held now
                        "entry_matkey": row["matkey"],    # contract at entry
                        "rolls": 0,
                        "entry_date": row["_date"],
                        "signal_value": prev["signal_value"],
                        "is_reentry": last_exit_day == i - 1 and last_exit_side == side,
                        "cum_chg": 0.0,
                        "days": 0,
                        "gross": 0.0,
                        "cost": entry_cost,
                    }

        daily.append(
            {
                "_date": row["_date"],
                "matkey": pnl_matkey if held_lots else row["matkey"],
                "lots": held_lots,
                "radj_chg": round(chg, 4),
                "gross_pnl": gross,
                "cost": cost,
            }
        )

    if pos is not None:   # still open at the end of the data: mark-to-market
        trades.append(_close(pos, rows.iloc[-1]["_date"], "END"))

    return daily, trades, blocked


def _close(pos: dict, exit_date, reason: str) -> dict:
    return {
        "matkey": pos["entry_matkey"],
        "entry_date": pos["entry_date"],
        "exit_date": exit_date,
        "side": pos["side"],
        "lots": pos["lots"],
        "entry_signal_value": pos["signal_value"],
        "entry_var": pos["var"],
        "var_floored": pos["floored"],
        "lots_capped": pos["capped"],
        "days_held": pos["days"],
        "exit_reason": reason,
        "is_reentry": bool(pos["is_reentry"]),
        "rolls": pos["rolls"],
        "gross_pnl": round(pos["gross"], 2),
        "cost": round(pos["cost"], 2),
        "net_pnl": round(pos["gross"] - pos["cost"], 2),
    }


def run_backtest(
    strategy: str = "carry",
    param_set: str = "m2_q_v60",
    source: str = "live",
    tickers: list[str] | None = None,
):
    """Backtest saved signals for one strategy/param_set.

    Reads  .../<param_set>/signals/<dataset>.parquet + radj + var layers.
    Writes .../<param_set>/pnl/<dataset>.parquet and trades/<dataset>.parquet.
    """
    params = resolve_params(strategy, param_set)
    dataset = params["params"]["dataset"]
    is_end = params["global"]["sample_split"]["is_end"]
    tickers = tickers or params["params"]["tickers"]

    for ticker in tickers:
        write_params_snapshot(params, source, ticker)   # frozen after OOS reveal
        out_dir = sst_dir(source, ticker, strategy, param_set)

        signals = pd.read_parquet(out_dir / "signals" / f"{dataset}.parquet")
        signals["_date"] = pd.to_datetime(signals["valuedate"], format=DATE_FORMAT)
        radj, var = load_traded(ticker, source, params)

        all_daily, all_trades = [], []
        for mseries, sig in signals.groupby("mseries"):
            series = (
                radj.loc[radj["mseries"] == mseries, ["_date", "matkey", "value"]]
                .merge(
                    var.loc[var["mseries"] == mseries, ["_date", "value"]].rename(
                        columns={"value": "var"}
                    ),
                    on="_date",
                    how="left",
                )
                .merge(sig[["_date", "signal", "signal_value"]
                           + [c for c in ("hold", "report") if c in sig]], on="_date", how="left")
                .sort_values("_date")
            )
            series["signal"] = series["signal"].fillna(0).astype(int)
            if "hold" in series:
                series["hold"] = series["hold"].fillna(0).astype(int)

            daily, trades, blocked = simulate_series(series, {**params, "_ticker": ticker})
            if blocked:
                print(f"{ticker} {strategy}/{param_set} M{int(mseries)}: "
                      f"{blocked} entry days blocked by the cost filter")
            for record in daily:
                record["mseries"] = int(mseries)
            for record in trades:
                record["mseries"] = int(mseries)
            all_daily += daily
            all_trades += trades

        _save_pnl(all_daily, ticker, dataset, strategy, is_end, out_dir)
        _save_trades(all_trades, ticker, dataset, strategy, is_end, out_dir)


def _save_pnl(daily, ticker, dataset, strategy, is_end, out_dir):
    pnl = pd.DataFrame(daily).sort_values(["mseries", "_date"])
    pnl["net_pnl"] = pnl["gross_pnl"] - pnl["cost"]
    pnl["cum_pnl"] = pnl.groupby("mseries")["net_pnl"].cumsum()
    for column in ("gross_pnl", "cost", "net_pnl", "cum_pnl"):
        pnl[column] = pnl[column].round(2)
    pnl["valuedate"] = pnl["_date"].dt.strftime(DATE_FORMAT)
    pnl["strategy"], pnl["ticker"], pnl["dataset"] = strategy, ticker, dataset
    pnl["sample"] = sample_label(pnl["_date"], is_end)
    pnl = pnl.sort_values(["_date", "mseries"])

    saved = save_table(pnl, out_dir / "pnl" / f"{dataset}.parquet", PNL_COLUMNS)
    # Console shows IS only: OOS is revealed through the report.
    is_net = round(pnl.loc[pnl["sample"] == "IS", "net_pnl"].sum())
    print(f"{ticker} {strategy} pnl: {len(pnl):,} rows, IS net {is_net:,} -> {saved}")


def _save_trades(trades, ticker, dataset, strategy, is_end, out_dir):
    if not trades:
        print(f"{ticker} {strategy}: no trades, trades file not written.")
        return
    tr = pd.DataFrame(trades).sort_values(["mseries", "entry_date"])
    tr["sample"] = sample_label(tr["entry_date"], is_end)
    tr["trade_id"] = range(1, len(tr) + 1)
    tr["entry_date"] = tr["entry_date"].dt.strftime(DATE_FORMAT)
    tr["exit_date"] = tr["exit_date"].dt.strftime(DATE_FORMAT)
    tr["strategy"], tr["ticker"], tr["dataset"] = strategy, ticker, dataset

    saved = save_table(tr, out_dir / "trades" / f"{dataset}.parquet", TRADE_COLUMNS)
    is_trades = tr.loc[tr["sample"] == "IS"]
    reasons = is_trades["exit_reason"].value_counts().to_dict()
    print(f"{ticker} {strategy} trades: IS {len(is_trades):,} ({reasons}) -> {saved}")


if __name__ == "__main__":
    run_backtest()
