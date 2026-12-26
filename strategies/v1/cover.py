"""Days of cover signals: is a product tight for the season, or getting tighter?

    cover   = stocks / average demand + exports of the last 4 weeks              (days)
    gap     = cover / median cover of the same week in the previous 5 years - 1
    level   = gap / standard deviation of the gap over the last 52 weeks
    change  = 4-week change of the gap / its standard deviation over the last 52 weeks

    tight    buy the crack if level < -1                      sell if level > 1
    tighter  buy the crack if change < -1                     sell if change > 1
    both     buy if level < -1 and the gap fell in 4 weeks    sell if level > 1 and it rose

Optional checks: `price_check` (crack not already at the extreme of its last 90 days) and
`runs_check` (refinery utilization below its seasonal norm to buy, above to sell).

Example with made-up numbers: stocks 110,000 kb, demand + exports 5,000 kb/d -> cover 22.0 days.
Norm 27.0 -> gap -18.5%. Standard deviation 12% -> level -1.54 -> tight, buy.

Output, one row per trading day (made-up numbers):
    _date       mseries  matkey  signal_value  signal  report
    2021-03-03  2        052021  -1.54         1       2021-03-03
    2021-03-04  2        052021  -1.54         1       2021-03-03
`report` = release date of the EIA report in use: after a stop the engine waits for the next one.
"""

import numpy as np
import pandas as pd

from backtest.io import load_px
from strategies.v1.carry import next_roll_dates
from strategies.v1.stocks import load_weekly, seasonal_median, stamp_on_trading_days


HELD_MSERIES = 2


def weekly_cover(stocks: str, demand: list[str], p: dict) -> pd.DataFrame:
    """Weekly cover, gap, level and change of one product (index = week ending)."""
    weeks, std_weeks = int(p["average_weeks"]), int(p["std_weeks"])
    use = sum(load_weekly("exports" if n.startswith("exports") else "product_supplied", n) for n in demand)
    out = pd.DataFrame({"cover": load_weekly("stocks", stocks) / use.rolling(weeks).mean()}).dropna()
    out["norm"] = seasonal_median(out["cover"], int(p["norm_years"]))
    out["gap"] = out["cover"] / out["norm"] - 1
    out["gap_chg"] = out["gap"] - out["gap"].shift(int(p["change_weeks"]))
    out["level"] = out["gap"] / out["gap"].rolling(std_weeks).std()
    out["change"] = out["gap_chg"] / out["gap_chg"].rolling(std_weeks).std()
    return out


def weekly_runs_gap(series: str, p: dict) -> pd.Series:
    """4-week average utilization minus its seasonal norm, in points."""
    runs = load_weekly("runs", series).rolling(int(p["average_weeks"])).mean().dropna()
    return runs - seasonal_median(runs, int(p["norm_years"]))


def build_cover(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """Daily cover signal for one crack: _date, mseries, matkey, signal_value, signal, report."""
    p = params["params"]
    radj = load_px(ticker, source, "radj", p["dataset"])
    out = (
        radj.loc[radj["mseries"] == HELD_MSERIES, ["_date", "mseries", "matkey", "value"]]
        .sort_values("_date")
        .reset_index(drop=True)
    )
    out["_date"] = out["_date"].astype("datetime64[ns]")

    # EIA is out at 16:30 Rome, four hours before the settle, so we can enter at that same settle.
    # The engine enters one day after the signal: entry "release_day" dates the report on the trading
    # day before its release (the entry is still after it), "next_day" on the release day itself.
    weekly = weekly_cover(**p["series"][ticker], p=p)
    if p.get("runs_check"):
        weekly["runs_gap"] = weekly_runs_gap(p["runs_check"], p)
    weekly = stamp_on_trading_days(weekly, pd.DatetimeIndex(out["_date"]), p["entry"])
    weekly = weekly.dropna(subset=["stamp_date"]).sort_values("stamp_date")
    weekly = weekly.drop_duplicates("stamp_date", keep="last").astype({"stamp_date": "datetime64[ns]"})
    out = pd.merge_asof(out, weekly, left_on="_date", right_on="stamp_date")

    limit = float(p["threshold"])
    if p["signal"] == "tight":
        value, long_on, short_on = out["level"], out["level"] < -limit, out["level"] > limit
    elif p["signal"] == "tighter":
        value, long_on, short_on = out["change"], out["change"] < -limit, out["change"] > limit
    elif p["signal"] == "both":
        value = out["level"]
        long_on = (out["level"] < -limit) & (out["gap_chg"] < 0)
        short_on = (out["level"] > limit) & (out["gap_chg"] > 0)
    else:
        raise ValueError(f"Unknown signal '{p['signal']}' (tight | tighter | both).")

    if p.get("price_check"):
        days, pct = int(p["price_check"]["window"]), float(p["price_check"]["pct"])
        rolling = out["value"].rolling(days, min_periods=days)
        long_on &= out["value"] <= rolling.quantile(pct)
        short_on &= out["value"] >= rolling.quantile(1 - pct)
    if p.get("runs_check"):
        long_on &= out["runs_gap"] < 0
        short_on &= out["runs_gap"] > 0

    # The crack rolls with its first leg to expire. Entry is the settle after the signal.
    legs = p["legs"][ticker]
    roll = pd.concat([next_roll_dates(leg, out["matkey"]) for leg in legs], axis=1).min(axis=1)
    days_to_roll = np.busday_count(
        out["_date"].to_numpy().astype("datetime64[D]"), roll.to_numpy().astype("datetime64[D]")
    )
    can_enter = days_to_roll > int(p["no_entry_days"]) + 1

    out["signal"] = 0
    out.loc[long_on & can_enter, "signal"] = 1
    out.loc[short_on & can_enter, "signal"] = -1
    out["signal_value"] = value.round(4)
    out["report"] = out["release_date"].dt.strftime("%Y-%m-%d").fillna("")
    return out[["_date", "mseries", "matkey", "signal_value", "signal", "report"]]
