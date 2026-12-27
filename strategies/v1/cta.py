"""CTA flow signals: trade with the trend followers while they build, against them when they are full.

Inputs, one row per trading day, from models/cta.py (index.parquet) and the open interest file:
    trend   = 100 * S            strength of the trend, -100 to +100
    size    = p97_index          estimated CTA position, % of its usual peak over the last year
    rank    = rank_index         share of days of the last year with a smaller position
    oi_chg  = 5-day change of open interest summed over M1-M18, known `oi_lag` trading days late
    px_chg  = 5-day change of radj M1 over the same days as oi_chg

Family T (idea: trend), with the CTAs. Long rules, shorts are the mirror image:
    strength  trend or rank beyond its limit
    room      optional: size or rank below `room_limit`
    confirm   optional, longs only: px_chg > 0 and oi_chg > 0 (new longs)

Family R (idea: reversal), against the CTAs. Rules when they are full of longs, we sell:
    ruler     size or rank beyond its limit
    trigger   none        sell because they are full
              weaker      trend lower than 5 days ago
              closing     px_chg < 0 and oi_chg < 0 (longs leaving). Sells only: open interest does
                          not recognise short covering (52% right against COT, 2017-2022)
After a stop, family R waits until the CTAs are no longer full and fill up again (`report` column).

Example with made-up numbers: trend +40, size +55, rank +80, price +1.20 and OI +30k in 5 days
    T: strong trend, room by size (55 < 70), not by rank (80 > 70), new longs -> buy if ruler = size
    R: not full by size (55 < 80) -> no trade

Output, one row per trading day (made-up numbers):
    _date       mseries  matkey  signal_value  signal  report
    2021-03-03  2        052021  40.0          1       0
"""

import numpy as np
import pandas as pd

from backtest.io import DATE_FORMAT, load_px
from strategies.v1.carry import next_roll_dates
from utils.paths import get_data_root


HELD_MSERIES = 2
COLUMNS = {"trend": "S", "size": "p97_index", "rank": "rank_index"}


def load_cta(ticker: str, source: str, combo: str) -> pd.DataFrame:
    """Daily trend, size and rank of the CTA model."""
    path = get_data_root() / "models" / "cta" / source / ticker / combo / "index.parquet"
    if not path.exists():
        raise FileNotFoundError(f"Missing CTA index: {path} (run python -m runners.run_models)")
    index = pd.read_parquet(path, columns=["valuedate", *COLUMNS.values()])
    index["_date"] = pd.to_datetime(index["valuedate"], format=DATE_FORMAT)
    index = index.rename(columns={column: name for name, column in COLUMNS.items()})
    index["trend"] *= 100
    return index[["_date", *COLUMNS]].sort_values("_date").reset_index(drop=True)


def price_oi_changes(ticker: str, source: str, dates: pd.Series, days: int, lag: int) -> pd.DataFrame:
    """Price and open interest change over the same `days` trading days, ending `lag` days ago."""
    oi = load_px(ticker, source, "fixed", "oi").groupby("_date")["value"].sum().reindex(dates)
    m1 = load_px(ticker, source, "radj", "outright")
    m1 = m1[m1["mseries"] == 1].set_index("_date")["value"].reindex(dates)
    return pd.DataFrame({
        "px_chg": (m1 - m1.shift(days)).shift(lag).to_numpy(),
        "oi_chg": (oi - oi.shift(days)).shift(lag).to_numpy(),
    })


def trend_signal(out: pd.DataFrame, p: dict) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Family T: (signal value, long_on, short_on)."""
    value = out[p["strength"]]
    limit = float(p["strength_limit"][p["strength"]])
    long_on, short_on = value > limit, value < -limit
    if p.get("room"):
        has_room = out[p["room"]].abs() < float(p["room_limit"])
        long_on &= has_room
        short_on &= has_room
    if p.get("confirm"):
        long_on &= (out["px_chg"] > 0) & (out["oi_chg"] > 0)
    return value, long_on, short_on


def reversal_signal(out: pd.DataFrame, p: dict) -> tuple[pd.Series, pd.Series, pd.Series]:
    """Family R: (signal value, long_on, short_on). Sets out['report'] = id of the current full spell."""
    value = out[p["ruler"]]
    limit = float(p["full_limit"][p["ruler"]])
    full = pd.Series(np.select([value > limit, value < -limit], [1, -1], 0), index=out.index)
    out["report"] = (full.ne(full.shift()) & full.ne(0)).cumsum()

    short_on, long_on = full == 1, full == -1
    if p["trigger"] == "weaker":
        change = out["trend"] - out["trend"].shift(int(p["change_days"]))
        short_on &= change < 0
        long_on &= change > 0
    elif p["trigger"] == "closing":
        short_on &= (out["px_chg"] < 0) & (out["oi_chg"] < 0)
        long_on &= False
    elif p["trigger"] != "none":
        raise ValueError(f"Unknown trigger '{p['trigger']}' (none | weaker | closing).")
    return value, long_on, short_on


def build_cta(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """Daily CTA signal: _date, mseries, matkey, signal_value, signal [, report]."""
    p = params["params"]
    radj = load_px(ticker, source, "radj", p["dataset"])
    out = (
        radj.loc[radj["mseries"] == HELD_MSERIES, ["_date", "mseries", "matkey"]]
        .merge(load_cta(ticker, source, p["combo"]), on="_date", how="left")
        .sort_values("_date")
        .reset_index(drop=True)
    )
    changes = price_oi_changes(ticker, source, out["_date"], int(p["change_days"]), int(p["oi_lag"]))
    out = pd.concat([out, changes], axis=1)

    if p["idea"] == "trend":
        value, long_on, short_on = trend_signal(out, p)
    elif p["idea"] == "reversal":
        value, long_on, short_on = reversal_signal(out, p)
    else:
        raise ValueError(f"Unknown idea '{p['idea']}' (trend | reversal).")

    # Entry is the settle after the signal: it must fall before the last n weekdays and the roll day.
    days_to_roll = np.busday_count(
        out["_date"].to_numpy().astype("datetime64[D]"),
        next_roll_dates(ticker, out["matkey"]).to_numpy().astype("datetime64[D]"),
    )
    can_enter = days_to_roll > int(p["no_entry_days"]) + 1

    out["signal"] = 0
    out.loc[long_on & can_enter, "signal"] = 1
    out.loc[short_on & can_enter, "signal"] = -1
    out["signal_value"] = value.round(2)
    columns = ["_date", "mseries", "matkey", "signal_value", "signal"]
    return out[columns + (["report"] if "report" in out else [])]
