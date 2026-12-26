# ARCHIVE (v0): reference only, not run by any runner. See strategies/STRATEGIES.md, section 1.
"""Inventory (fundamental) signals from EIA weekly stocks (WPSR).

Two families, both on radj M1 of the mapped ticker:
    inv_surp  cumulative stock surprise vs the 5y seasonal norm, as a z-score
    inv_lvl   stock level vs the 5y same-week average (dev_pct), rolling p20/p80

Low / falling-faster-than-normal stocks = tight = long. See
strategies/STRATEGIES.md section 2.6 for the rules and worked examples.

Timing. WPSR comes out Wednesday 10:30 ET (week ending the previous Friday),
before the CL/RB/HO settle (~14:30 ET). The engine enters at the settle AFTER
the signal date, so:
    entry "release_day": the weekly signal is stamped on the last trading day
        BEFORE the release -> engine entry = release-day settle (TAS). The
        stamp is a timing convention only: no data after the release is used.
    entry "next_day": stamped on the release day -> entry the next settle
        (robustness check).
Release date = week ending + 5 days (Wednesday), +1 day for each US federal
holiday from Monday to Wednesday of that week (EIA is a federal agency).
Approximate for a few Christmas / New Year weeks.
"""

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

from backtest.io import load_px
from utils.paths import get_data_root


WEEKLY_COLUMNS = [
    "valuedate",      # week ending (Friday), dd-mm-yyyy
    "release_date",   # estimated WPSR release
    "stamp_date",     # signal date seen by the engine (entry = next settle)
    "stocks",         # kb
    "avg5y",          # same week, average of the previous 5 years
    "d_act",          # weekly change
    "d_exp",          # same week change, average of the previous 5 years
    "surprise",       # d_act - d_exp
    "cum",            # sum of the last n surprises (inv_surp)
    "sd",             # rolling std of the weekly surprise (inv_surp)
    "dev_pct",        # stocks / avg5y - 1 (inv_lvl)
    "lo",             # threshold for long  (inv_surp: -threshold, inv_lvl: rolling p(1-pct))
    "hi",             # threshold for short (inv_surp: +threshold, inv_lvl: rolling p(pct))
    "lvl_lo",         # inv_surp level_filter "pct": rolling p(1-pct) of dev_pct
    "lvl_hi",         # inv_surp level_filter "pct": rolling p(pct) of dev_pct
    "signal_value",   # z (inv_surp) or dev_pct (inv_lvl)
    "signal",
]


def load_weekly_stocks(name: str) -> pd.Series:
    """Weekly stocks (kb) for one node of data/eia/weekly/detailed/stocks.parquet."""
    path = get_data_root() / "eia" / "weekly" / "detailed" / "stocks.parquet"
    data = pd.read_parquet(path, columns=["valuedate", "name", "value"])
    data = data[data["name"] == name]
    if data.empty:
        raise KeyError(f"No stocks series '{name}' in {path}")
    series = (
        data.assign(valuedate=pd.to_datetime(data["valuedate"]))
        .set_index("valuedate")["value"]
        .astype(float)
        .sort_index()
    )
    return series[~series.index.duplicated(keep="last")]


def release_dates(weeks: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Estimated WPSR release: week ending (Fri) + 5 days, +1 per Mon-Wed federal holiday."""
    holidays = USFederalHolidayCalendar().holidays(
        start=weeks.min(), end=weeks.max() + pd.Timedelta(days=14)
    )
    base = weeks + pd.Timedelta(days=5)
    shift = [
        int(((holidays >= wed - pd.Timedelta(days=2)) & (holidays <= wed)).sum())
        for wed in base
    ]
    return base + pd.to_timedelta(shift, unit="D")


def seasonal_base(stocks: pd.Series, years: int = 5) -> pd.DataFrame:
    """Per week: stocks, weekly change, and their same-week averages over the
    previous `years` years (nearest stored week to t - k years, k = 1..years).
    NaN unless all `years` past values exist (no look-ahead: only past years).
    """
    frame = pd.DataFrame({"stocks": stocks, "d_act": stocks.diff()})
    frame.index.name = "valuedate"
    history = frame.reset_index().rename(columns={"valuedate": "_past_date"})
    history = history.sort_values("_past_date")

    levels, changes = [], []
    for k in range(1, years + 1):
        probe = pd.DataFrame({"_past_date": frame.index - pd.DateOffset(years=k)})
        probe["_row"] = np.arange(len(probe))
        matched = pd.merge_asof(
            probe.sort_values("_past_date"),
            history,
            on="_past_date",
            direction="nearest",
            tolerance=pd.Timedelta(days=3),
        ).sort_values("_row")
        levels.append(matched["stocks"].to_numpy())
        changes.append(matched["d_act"].to_numpy())

    # plain mean: NaN if any of the `years` values is missing
    frame["avg5y"] = np.vstack(levels).mean(axis=0)
    frame["d_exp"] = np.vstack(changes).mean(axis=0)
    frame["surprise"] = frame["d_act"] - frame["d_exp"]
    return frame


def weekly_surprise_signal(
    base: pd.DataFrame,
    n: int,
    threshold: float,
    sd_window: int = 156,
    sd_min: int = 52,
) -> pd.DataFrame:
    """inv_surp: z = sum of the last n surprises / (rolling sd of the weekly
    surprise * sqrt(n)). Long if z <= -threshold (tighter than normal), short
    if z >= +threshold. The sd window ends at t (known at the release).
    """
    out = base.copy()
    out["cum"] = out["surprise"].rolling(n, min_periods=n).sum()
    out["sd"] = out["surprise"].rolling(sd_window, min_periods=sd_min).std()
    z = out["cum"] / (out["sd"] * np.sqrt(n))
    out["signal_value"] = z.where(out["sd"] > 0)
    out["lo"], out["hi"] = -threshold, threshold
    out["signal"] = 0
    out.loc[out["signal_value"] <= -threshold, "signal"] = 1
    out.loc[out["signal_value"] >= threshold, "signal"] = -1
    return out


def weekly_level_signal(
    base: pd.DataFrame,
    pct: float,
    window: int = 156,
    min_periods: int = 52,
) -> pd.DataFrame:
    """inv_lvl: dev_pct = stocks / avg5y - 1 vs its rolling p(1-pct) / p(pct)
    (trailing `window` weeks incl. t). Long if dev <= lo and dev < 0 (low AND
    below the 5y average), short if dev >= hi and dev > 0 (same sign rule as r2v).
    """
    out = base.copy()
    out["dev_pct"] = out["stocks"] / out["avg5y"] - 1
    rolling = out["dev_pct"].rolling(window, min_periods=min_periods)
    out["lo"], out["hi"] = rolling.quantile(1 - pct), rolling.quantile(pct)
    dev = out["dev_pct"]
    out["signal_value"] = dev
    out["signal"] = 0
    out.loc[(dev <= out["lo"]) & (dev < 0), "signal"] = 1
    out.loc[(dev >= out["hi"]) & (dev > 0), "signal"] = -1
    return out


def apply_level_filter(
    surp: pd.DataFrame,
    base: pd.DataFrame,
    mode: str,
    pct: float = 0.8,
    window: int = 156,
    min_periods: int = 52,
) -> pd.DataFrame:
    """Tight AND tightening: keep an inv_surp signal only if the stock level agrees.
    mode "sign": long needs dev_pct < 0, short needs dev_pct > 0.
    mode "pct":  long needs dev_pct <= rolling p(1-pct), short dev_pct >= p(pct)
                 (the inv_lvl bands; window ends at t, no look-ahead).
    """
    level = weekly_level_signal(base, pct, window, min_periods)
    out = surp.copy()
    out["dev_pct"] = level["dev_pct"]
    dev = out["dev_pct"]
    if mode == "sign":
        long_ok, short_ok = dev < 0, dev > 0
    elif mode == "pct":
        out["lvl_lo"], out["lvl_hi"] = level["lo"], level["hi"]
        long_ok, short_ok = dev <= out["lvl_lo"], dev >= out["lvl_hi"]
    else:
        raise ValueError(f"Unknown level_filter '{mode}' (sign | pct).")
    out.loc[(out["signal"] == 1) & ~long_ok, "signal"] = 0
    out.loc[(out["signal"] == -1) & ~short_ok, "signal"] = 0
    return out


def stamp_on_trading_days(
    weekly: pd.DataFrame, trading_days: pd.DatetimeIndex, entry: str
) -> pd.DataFrame:
    """Add release_date / stamp_date. release_day -> last trading day before
    the release; next_day -> the release day (or the next trading day)."""
    if entry not in ("release_day", "next_day"):
        raise ValueError(f"Unknown entry '{entry}' (release_day | next_day).")
    out = weekly.copy()
    out["release_date"] = release_dates(out.index)
    days = trading_days.sort_values()
    if entry == "release_day":
        pos = days.searchsorted(out["release_date"].to_numpy(), side="left") - 1
    else:
        pos = days.searchsorted(out["release_date"].to_numpy(), side="left")
    # releases after the last price date get no stamp (no look-ahead at the data end)
    valid = (pos >= 0) & (out["release_date"].to_numpy() <= days[-1])
    out["stamp_date"] = pd.NaT
    out.loc[valid, "stamp_date"] = days[pos[valid]]
    return out


def to_daily(weekly: pd.DataFrame, m1: pd.DataFrame) -> pd.DataFrame:
    """Carry the latest stamped weekly signal onto each M1 trading day."""
    stamped = (
        weekly.dropna(subset=["stamp_date"])
        .loc[:, ["stamp_date", "signal_value", "signal"]]
        .sort_values("stamp_date")
        .drop_duplicates("stamp_date", keep="last")
    )
    stamped["stamp_date"] = stamped["stamp_date"].astype("datetime64[ns]")
    m1 = m1.assign(_date=m1["_date"].astype("datetime64[ns]"))
    daily = pd.merge_asof(
        m1.sort_values("_date"),
        stamped,
        left_on="_date",
        right_on="stamp_date",
        direction="backward",
    )
    daily["signal"] = daily["signal"].fillna(0).astype(int)
    return daily[["_date", "mseries", "matkey", "signal_value", "signal"]]


def build_weekly(params: dict, trading_days: pd.DatetimeIndex, strategy: str) -> pd.DataFrame:
    """Weekly signal table for one param set (all WEEKLY_COLUMNS but valuedate)."""
    p = params["params"]
    base = seasonal_base(load_weekly_stocks(p["series"]), int(p.get("base_years", 5)))
    if strategy == "inv_surp":
        weekly = weekly_surprise_signal(
            base, int(p["n"]), float(p["threshold"]),
            int(p.get("sd_window", 156)), int(p.get("sd_min", 52)),
        )
        if p.get("level_filter"):
            weekly = apply_level_filter(
                weekly, base, p["level_filter"], float(p.get("pct", 0.8)),
                int(p.get("window", 156)), int(p.get("min_periods", 52)),
            )
    elif strategy == "inv_lvl":
        weekly = weekly_level_signal(
            base, float(p["pct"]), int(p.get("window", 156)), int(p.get("min_periods", 52)),
        )
    else:
        raise ValueError(f"Unknown inventory strategy '{strategy}'.")
    weekly = stamp_on_trading_days(weekly, trading_days, p.get("entry", "release_day"))
    for column in WEEKLY_COLUMNS[1:]:
        if column not in weekly:
            weekly[column] = np.nan
    return weekly


def build_inventory(ticker: str, source: str, params: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(daily signal frame for the engine, weekly diagnostics table)."""
    p = params["params"]
    radj = load_px(ticker, source, "radj", p["dataset"])
    m1 = radj.loc[radj["mseries"].isin([int(m) for m in p["mseries"]]),
                  ["_date", "mseries", "matkey"]]
    trading_days = pd.DatetimeIndex(m1["_date"].unique())
    weekly = build_weekly(params, trading_days, params["strategy"])

    daily = to_daily(weekly, m1)
    daily["signal_value"] = daily["signal_value"].round(4)
    return daily, weekly
