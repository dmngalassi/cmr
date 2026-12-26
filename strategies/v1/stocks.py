"""EIA weekly (WPSR) helpers: load a series, seasonal norm, release dates.

Release date = week ending (Friday) + 5 days (Wednesday), +1 day for each US federal holiday from
Monday to Wednesday of that week. Approximate for a few Christmas / New Year weeks.
"""

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

from utils.paths import get_data_root


def load_weekly(table: str, name: str) -> pd.Series:
    """One weekly series of data/eia/weekly/detailed/<table>.parquet, by week ending."""
    path = get_data_root() / "eia" / "weekly" / "detailed" / f"{table}.parquet"
    data = pd.read_parquet(path, columns=["valuedate", "name", "value"])
    data = data[data["name"] == name]
    if data.empty:
        raise KeyError(f"No weekly series '{name}' in {path}")
    series = (
        data.assign(valuedate=pd.to_datetime(data["valuedate"], format="%d-%m-%Y"))
        .set_index("valuedate")["value"]
        .astype(float)
        .sort_index()
    )
    return series[~series.index.duplicated(keep="last")]


def load_weekly_stocks(name: str) -> pd.Series:
    """Weekly stocks (kb) for one node of data/eia/weekly/detailed/stocks.parquet."""
    return load_weekly("stocks", name)


def seasonal_median(series: pd.Series, years: int = 5) -> pd.Series:
    """Median of the same week in the previous `years` years (nearest week, no look-ahead).

    NaN unless all the past years exist. Median, not mean: one abnormal year (2020) does not move it.
    """
    past = [
        series.reindex(series.index - pd.DateOffset(years=k), method="nearest",
                       tolerance=pd.Timedelta(days=3)).to_numpy()
        for k in range(1, years + 1)
    ]
    return pd.DataFrame(np.vstack(past).T, index=series.index).median(axis=1, skipna=False)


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
