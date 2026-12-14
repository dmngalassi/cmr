"""Pure pandas transforms for the dashboard.

No Streamlit imports here: every function takes and returns plain pandas
objects, so it can be reused across sections and checked in a notebook.
"""
from collections.abc import Iterable

import pandas as pd


RANGE_OPTIONS = ["1M", "3M", "YTD", "1Y", "5Y", "MAX"]


def get_range_start(
    latest_date: pd.Timestamp,
    range_label: str,
) -> pd.Timestamp | None:
    """Return the start date for a range label, or None for MAX."""
    range_start_dates = {
        "1M": latest_date - pd.DateOffset(months=1),
        "3M": latest_date - pd.DateOffset(months=3),
        "YTD": pd.Timestamp(
            year=latest_date.year,
            month=1,
            day=1,
        ),
        "1Y": latest_date - pd.DateOffset(years=1),
        "5Y": latest_date - pd.DateOffset(years=5),
        "MAX": None,
    }

    if range_label not in range_start_dates:
        raise ValueError(
            f"Unknown range '{range_label}'. Choose from {RANGE_OPTIONS}."
        )

    return range_start_dates[range_label]


def select_series(
    data: pd.DataFrame,
    mseries: int | None,
    start_date: pd.Timestamp | None = None,
) -> pd.DataFrame:
    """Filter a standard-format frame to one promptness and a start date.

    Returns an empty frame with the same columns when mseries is None.
    """
    if mseries is None:
        return data.iloc[0:0].copy()

    series = data.loc[data["mseries"] == mseries].copy()

    if start_date is not None:
        series = series.loc[series["valuedate"] >= start_date]

    return series


def common_mseries(frames: Iterable[pd.DataFrame]) -> list[int]:
    """Return the sorted promptness levels present in every frame."""
    common = None
    for data in frames:
        current = set(data["mseries"].dropna().astype(int).unique())
        common = current if common is None else common.intersection(current)

    return sorted(common or [])


def pick_snapshot_dates(
    dates: list[pd.Timestamp],
) -> dict[pd.Timestamp, str]:
    """Map curve dates to labels: Last, Yday, 1W ago, 1M ago.

    `dates` must be sorted ascending with at least two entries. For each
    target, the latest available date on or before it is used; when two
    targets land on the same date, the first label wins.
    """
    latest_date = dates[-1]
    previous_date = dates[-2]

    target_dates = [
        ("Last", latest_date),
        ("Yday", previous_date),
        ("1W ago", latest_date - pd.Timedelta(days=7)),
        ("1M ago", latest_date - pd.DateOffset(months=1)),
    ]

    snapshots: dict[pd.Timestamp, str] = {}
    for label, target_date in target_dates:
        eligible_dates = [
            valuedate
            for valuedate in dates
            if valuedate <= target_date
        ]
        if eligible_dates:
            snapshots.setdefault(eligible_dates[-1], label)

    return snapshots


def build_curve_snapshots(
    data: pd.DataFrame,
    snapshots: dict[pd.Timestamp, str],
    max_mseries: int = 18,
) -> pd.DataFrame:
    """Stack one curve per snapshot date, labelled in a `snapshot` column."""
    curves = []
    for selected_date, label in snapshots.items():
        curve = data.loc[
            (data["valuedate"] == selected_date)
            & (data["mseries"] <= max_mseries)
        ].copy()
        curve["snapshot"] = label
        curves.append(curve)

    return pd.concat(curves, ignore_index=True)


def last_valid(data: pd.DataFrame) -> pd.Series | None:
    """Return the latest row with a non-null value, or None."""
    values = data.dropna(subset=["value"]).sort_values("valuedate")
    if values.empty:
        return None
    return values.iloc[-1]


# ---------------------------------------------------------------------------
# Generic series transforms (input: DataFrame[valuedate, value])
# ---------------------------------------------------------------------------

def to_series(data: pd.DataFrame, name: str, scale: float = 1.0) -> pd.DataFrame:
    """Extract one named series from a long frame as [valuedate, value].

    `scale` multiplies the values, e.g. 1 / 1000 to turn kb into mb.
    """
    series = data.loc[data["name"] == name, ["valuedate", "value"]].copy()
    series["value"] = series["value"] * scale
    return series.sort_values("valuedate").reset_index(drop=True)


def add_vol_bands(
    series: pd.DataFrame,
    window: int = 13,
    n_std: float = 2.0,
) -> pd.DataFrame:
    """Add rolling mean and ±n_std bands from the rolling std of the level.

    Adds columns: ma, std, upper, lower (NaN until `window` observations).
    """
    result = series.sort_values("valuedate").reset_index(drop=True).copy()
    rolling = result["value"].rolling(window=window, min_periods=window)
    result["ma"] = rolling.mean()
    result["std"] = rolling.std(ddof=1)
    result["upper"] = result["ma"] + n_std * result["std"]
    result["lower"] = result["ma"] - n_std * result["std"]
    return result


def weekly_change(series: pd.DataFrame) -> pd.DataFrame:
    """Week-on-week change between consecutive reports."""
    result = series.sort_values("valuedate").reset_index(drop=True).copy()
    result["value"] = result["value"].diff()
    return result.dropna(subset=["value"]).reset_index(drop=True)


def days_of_cover(
    stocks: pd.DataFrame,
    demand: pd.DataFrame,
    window: int = 4,
) -> pd.DataFrame:
    """Stocks (kb) divided by the `window`-week average of demand (kb/d).

    Both inputs are [valuedate, value]; output is [valuedate, value] in days.
    """
    demand_avg = demand.sort_values("valuedate").copy()
    demand_avg["demand_avg"] = (
        demand_avg["value"].rolling(window=window, min_periods=window).mean()
    )
    merged = stocks.merge(
        demand_avg[["valuedate", "demand_avg"]],
        on="valuedate",
        how="inner",
    )
    merged["value"] = merged["value"] / merged["demand_avg"]
    return (
        merged.dropna(subset=["value"])[["valuedate", "value"]]
        .reset_index(drop=True)
    )


# ---------------------------------------------------------------------------
# Seasonal transforms (weekly data, ISO weeks)
# ---------------------------------------------------------------------------

def add_week_keys(series: pd.DataFrame) -> pd.DataFrame:
    """Add ISO `year` and `week` columns; week 53 is folded into 52."""
    result = series.copy()
    iso = result["valuedate"].dt.isocalendar()
    result["year"] = iso["year"].astype(int).to_numpy()
    result["week"] = iso["week"].astype(int).clip(upper=52).to_numpy()
    return result


def history_years(current_year: int, years: int) -> list[int]:
    """The `years` completed years before `current_year`, oldest first."""
    return list(range(current_year - years, current_year))


def build_seasonal_frame(series: pd.DataFrame, years: int = 4) -> pd.DataFrame:
    """Pivot a weekly series into one column per ISO year plus stats.

    Output: index `week` (1–52); one int column per year (history years and
    the current year, i.e. the latest ISO year in the data); and `avg`, `min`,
    `max` computed across the history years only. When week 53 and week 52
    both exist, the later report is kept.

    Example (distillate stocks, mb, years=4):
        week | 2022  | ... | 2026  | avg   | min   | max
         49  | 120.2 | ... | 112.7 | 118.0 | 113.5 | 121.3
    """
    keyed = add_week_keys(series).sort_values("valuedate")
    current_year = int(keyed["year"].max())
    hist = history_years(current_year, years)

    wide = keyed.pivot_table(
        index="week",
        columns="year",
        values="value",
        aggfunc="last",
    )
    wide = wide.reindex(range(1, 53))
    wide.columns = [int(column) for column in wide.columns]

    keep_years = [year for year in hist + [current_year] if year in wide.columns]
    seasonal = wide[keep_years].copy()

    hist_present = [year for year in hist if year in wide.columns]
    seasonal["avg"] = wide[hist_present].mean(axis=1)
    seasonal["min"] = wide[hist_present].min(axis=1)
    seasonal["max"] = wide[hist_present].max(axis=1)

    seasonal.index.name = "week"
    seasonal.attrs["current_year"] = current_year
    seasonal.attrs["history_years"] = hist_present
    return seasonal


def rebase_to_first_week(series: pd.DataFrame) -> pd.DataFrame:
    """Subtract each ISO year's first report, so every year starts at 0."""
    keyed = add_week_keys(series).sort_values("valuedate")
    first_values = keyed.groupby("year")["value"].transform("first")
    result = keyed[["valuedate"]].copy()
    result["value"] = keyed["value"] - first_values
    return result.reset_index(drop=True)


def seasonal_deviation(seasonal: pd.DataFrame) -> pd.DataFrame:
    """Current year minus the history average, by week: [week, value]."""
    current_year = seasonal.attrs["current_year"]
    deviation = (seasonal[current_year] - seasonal["avg"]).rename("value")
    return deviation.dropna().reset_index()


def build_surprise_frame(series: pd.DataFrame, years: int = 4) -> pd.DataFrame:
    """Weekly change of the current year vs the history-average change.

    Output columns: week, actual, avg, surprise (= actual − avg).
    """
    seasonal_change = build_seasonal_frame(weekly_change(series), years=years)
    current_year = seasonal_change.attrs["current_year"]
    surprise = pd.DataFrame({
        "actual": seasonal_change[current_year],
        "avg": seasonal_change["avg"],
    })
    surprise["surprise"] = surprise["actual"] - surprise["avg"]
    surprise.attrs = dict(seasonal_change.attrs)
    return surprise.reset_index()


# ---------------------------------------------------------------------------
# Latest-week summary metrics (scorecard)
# ---------------------------------------------------------------------------

def period_change(series: pd.DataFrame, periods: int) -> pd.DataFrame:
    """Change versus `periods` reports earlier (e.g. 4 = four-week change)."""
    result = series.sort_values("valuedate").reset_index(drop=True).copy()
    result["value"] = result["value"] - result["value"].shift(periods)
    return result.dropna(subset=["value"]).reset_index(drop=True)


def _at(frame: pd.DataFrame, week: int, column) -> float:
    """Value of a seasonal frame at (week, column), NaN when missing."""
    if column not in frame.columns or week not in frame.index:
        return float("nan")
    return float(frame.at[week, column])


def stock_metrics(
    series: pd.DataFrame,
    cover: pd.DataFrame | None = None,
    years: int = 4,
    band_window: int = 13,
    band_std: float = 2.0,
    trend_weeks: int = 4,
) -> dict[str, float]:
    """Latest-week scorecard metrics for one stock series.

    `series` is [valuedate, value] (e.g. mb); `cover` is days of cover as
    [valuedate, value] or None. All comparisons use the latest report's ISO
    week. Keys:
        level, ww, seasonal_surprise, vs_trend, vs_avg, vs_avg_pct,
        range_pctl, ytd_vs_normal, nw_vs_seasonal, zscore,
        cover, cover_vs_avg
    """
    nan = float("nan")
    series = series.sort_values("valuedate").reset_index(drop=True)
    latest = add_week_keys(series.tail(1)).iloc[0]
    week = int(latest["week"])
    level = float(latest["value"])

    seasonal = build_seasonal_frame(series, years=years)
    current_year = seasonal.attrs["current_year"]
    avg = _at(seasonal, week, "avg")
    low = _at(seasonal, week, "min")
    high = _at(seasonal, week, "max")

    changes = weekly_change(series)["value"]
    ww = float(changes.iloc[-1]) if len(changes) else nan
    previous = changes.iloc[-(trend_weeks + 1):-1]
    vs_trend = (
        ww - float(previous.mean())
        if len(previous) == trend_weeks
        else nan
    )

    surprise = build_surprise_frame(series, years=years).set_index("week")
    seasonal_surprise = _at(surprise, week, "surprise")

    rebased = build_seasonal_frame(rebase_to_first_week(series), years=years)
    ytd_vs_normal = _at(rebased, week, current_year) - _at(rebased, week, "avg")

    nw = build_seasonal_frame(period_change(series, trend_weeks), years=years)
    nw_vs_seasonal = _at(nw, week, current_year) - _at(nw, week, "avg")

    bands = add_vol_bands(series, window=band_window, n_std=band_std).iloc[-1]
    zscore = (
        (level - bands["ma"]) / bands["std"]
        if pd.notna(bands["std"]) and bands["std"] > 0
        else nan
    )

    range_pctl = (
        min(max((level - low) / (high - low) * 100, 0.0), 100.0)
        if pd.notna(low) and pd.notna(high) and high > low
        else nan
    )

    cover_value = cover_vs_avg = nan
    if cover is not None and not cover.empty:
        cover = cover.sort_values("valuedate")
        cover_week = int(add_week_keys(cover.tail(1)).iloc[0]["week"])
        cover_seasonal = build_seasonal_frame(cover, years=years)
        cover_value = float(cover["value"].iloc[-1])
        cover_vs_avg = cover_value - _at(cover_seasonal, cover_week, "avg")

    return {
        "level": level,
        "ww": ww,
        "seasonal_surprise": seasonal_surprise,
        "vs_trend": vs_trend,
        "vs_avg": level - avg,
        "vs_avg_pct": (level - avg) / avg * 100 if avg else nan,
        "range_pctl": range_pctl,
        "ytd_vs_normal": ytd_vs_normal,
        "nw_vs_seasonal": nw_vs_seasonal,
        "zscore": zscore,
        "cover": cover_value,
        "cover_vs_avg": cover_vs_avg,
    }


# ---------------------------------------------------------------------------
# Demand transforms
# ---------------------------------------------------------------------------

def rolling_mean(series: pd.DataFrame, window: int = 4) -> pd.DataFrame:
    """Trailing `window`-report mean as [valuedate, value] (NaN rows dropped)."""
    result = series.sort_values("valuedate").reset_index(drop=True).copy()
    result["value"] = result["value"].rolling(window=window, min_periods=window).mean()
    return result.dropna(subset=["value"]).reset_index(drop=True)


def demand_metrics(
    series: pd.DataFrame,
    years: int = 4,
    ma_window: int = 4,
    trend_weeks: int = 4,
) -> dict[str, float]:
    """Latest-week summary metrics for one weekly demand series (kb/d).

    Keys: ma, ma_ww, vs_avg, range_pctl, vs_trend.
    Seasonal comparisons use the moving average (MA); ma_ww = MA − previous MA.
    """
    nan = float("nan")
    keys = ("ma", "ma_ww", "vs_avg", "range_pctl", "vs_trend")
    series = series.sort_values("valuedate").reset_index(drop=True)
    ma = rolling_mean(series, window=ma_window)
    if ma.empty:
        return {key: nan for key in keys}

    week = int(add_week_keys(ma.tail(1)).iloc[0]["week"])
    latest_ma = float(ma["value"].iloc[-1])
    ma_ww = (
        latest_ma - float(ma["value"].iloc[-2])
        if len(ma) > 1
        else nan
    )

    seasonal = build_seasonal_frame(ma, years=years)
    avg = _at(seasonal, week, "avg")
    low = _at(seasonal, week, "min")
    high = _at(seasonal, week, "max")

    range_pctl = (
        min(max((latest_ma - low) / (high - low) * 100, 0.0), 100.0)
        if pd.notna(low) and pd.notna(high) and high > low
        else nan
    )

    raw = series["value"]
    previous = raw.iloc[-(trend_weeks + 1):-1]
    vs_trend = (
        float(raw.iloc[-1]) - float(previous.mean())
        if len(previous) == trend_weeks
        else nan
    )

    return {
        "ma": latest_ma,
        "ma_ww": ma_ww,
        "vs_avg": latest_ma - avg,
        "range_pctl": range_pctl,
        "vs_trend": vs_trend,
    }


# ---------------------------------------------------------------------------
# Refining transforms
# ---------------------------------------------------------------------------

def combine_series(terms: list[tuple[pd.DataFrame, float]]) -> pd.DataFrame:
    """Signed sum of several [valuedate, value] series on their common dates.

    Example: combine_series([(finished, +1), (ethanol, -1)]) = finished − ethanol.
    """
    combined = None
    for index, (series, sign) in enumerate(terms):
        term = series[["valuedate", "value"]].rename(columns={"value": f"t{index}"})
        term[f"t{index}"] = term[f"t{index}"] * sign
        combined = term if combined is None else combined.merge(term, on="valuedate")

    value_columns = [column for column in combined.columns if column != "valuedate"]
    combined["value"] = combined[value_columns].sum(axis=1, min_count=len(value_columns))
    return (
        combined[["valuedate", "value"]]
        .dropna(subset=["value"])
        .sort_values("valuedate")
        .reset_index(drop=True)
    )


def ratio_series(
    numerator: pd.DataFrame,
    denominator: pd.DataFrame,
    window: int = 1,
    scale: float = 100.0,
) -> pd.DataFrame:
    """scale × sum(numerator) / sum(denominator) over trailing `window` reports.

    window=1 gives the plain weekly ratio; window=4 a 4-week yield, which is
    smoother than averaging weekly ratios. Output: [valuedate, value].
    """
    merged = numerator.merge(denominator, on="valuedate", suffixes=("_num", "_den"))
    merged = merged.sort_values("valuedate").reset_index(drop=True)
    num = merged["value_num"].rolling(window=window, min_periods=window).sum()
    den = merged["value_den"].rolling(window=window, min_periods=window).sum()
    merged["value"] = scale * num / den
    return (
        merged.dropna(subset=["value"])[["valuedate", "value"]]
        .reset_index(drop=True)
    )


def to_monthly_mean(series: pd.DataFrame) -> pd.DataFrame:
    """Average weekly observations by the calendar month of `valuedate`.

    Output valuedate is the first day of the month.
    """
    result = series.copy()
    result["valuedate"] = result["valuedate"].dt.to_period("M").dt.to_timestamp()
    return result.groupby("valuedate", as_index=False)["value"].mean()


def compare_series(proxy: pd.DataFrame, official: pd.DataFrame) -> pd.DataFrame:
    """Align a proxy with an official series: [valuedate, proxy, official, diff]."""
    merged = proxy.merge(official, on="valuedate", suffixes=("_proxy", "_official"))
    merged = merged.rename(columns={
        "value_proxy": "proxy",
        "value_official": "official",
    })
    merged["diff"] = merged["proxy"] - merged["official"]
    return merged.sort_values("valuedate").reset_index(drop=True)


def comparison_stats(comparison: pd.DataFrame) -> dict[str, float]:
    """Bias, mean absolute miss, max absolute miss and correlation of a comparison."""
    nan = float("nan")
    data = comparison.dropna(subset=["proxy", "official"])
    if data.empty:
        return {"n": 0, "bias": nan, "mae": nan, "max_abs": nan, "corr": nan}
    return {
        "n": int(len(data)),
        "bias": float(data["diff"].mean()),
        "mae": float(data["diff"].abs().mean()),
        "max_abs": float(data["diff"].abs().max()),
        "corr": float(data["proxy"].corr(data["official"])) if len(data) > 2 else nan,
    }


def weekly_metrics(
    series: pd.DataFrame,
    years: int = 4,
    trend_weeks: int = 4,
) -> dict[str, float]:
    """Latest-week metrics for any weekly series.

    Keys: latest, ww, vs_avg, range_pctl, vs_trend.
    """
    nan = float("nan")
    series = series.sort_values("valuedate").reset_index(drop=True)
    if series.empty:
        return {key: nan for key in ("latest", "ww", "vs_avg", "range_pctl", "vs_trend")}

    week = int(add_week_keys(series.tail(1)).iloc[0]["week"])
    latest = float(series["value"].iloc[-1])

    changes = weekly_change(series)["value"]
    ww = float(changes.iloc[-1]) if len(changes) else nan

    seasonal = build_seasonal_frame(series, years=years)
    avg = _at(seasonal, week, "avg")
    low = _at(seasonal, week, "min")
    high = _at(seasonal, week, "max")
    range_pctl = (
        min(max((latest - low) / (high - low) * 100, 0.0), 100.0)
        if pd.notna(low) and pd.notna(high) and high > low
        else nan
    )

    previous = series["value"].iloc[-(trend_weeks + 1):-1]
    vs_trend = (
        latest - float(previous.mean())
        if len(previous) == trend_weeks
        else nan
    )

    return {
        "latest": latest,
        "ww": ww,
        "vs_avg": latest - avg,
        "range_pctl": range_pctl,
        "vs_trend": vs_trend,
    }


# ---------------------------------------------------------------------------
# Balance tables
# ---------------------------------------------------------------------------

def wide_from_series(series_by_label: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Outer-join several [valuedate, value] series into one wide frame.

    Output: index valuedate (sorted), one column per label.
    """
    columns = {
        label: series.set_index("valuedate")["value"]
        for label, series in series_by_label.items()
    }
    return pd.DataFrame(columns).sort_index()


def balance_table(
    wide: pd.DataFrame,
    rows: list[str],
    weeks: int = 8,
    years: int = 4,
) -> pd.DataFrame:
    """Rows × latest `weeks` columns (newest first) plus w/w and vs seasonal avg.

    `wide` is indexed by valuedate with one column per balance line. Extra
    columns: "w/w" (latest − previous) and "vs {years}Y avg" (latest − history
    average for the same ISO week).
    """
    data = wide[rows].dropna(how="all")
    recent = data.tail(weeks).iloc[::-1]

    table = recent.T
    table.columns = [f"{date:%d-%b}" for date in recent.index]

    latest = data.iloc[-1]
    previous = data.iloc[-2] if len(data) > 1 else latest * float("nan")
    table["w/w"] = latest - previous

    vs_avg = {}
    for row in rows:
        series = data[row].dropna().rename("value").rename_axis("valuedate").reset_index()
        if series.empty:
            vs_avg[row] = float("nan")
            continue
        week = int(add_week_keys(series.tail(1)).iloc[0]["week"])
        seasonal = build_seasonal_frame(series, years=years)
        vs_avg[row] = float(series["value"].iloc[-1]) - _at(seasonal, week, "avg")
    table[f"vs {years}Y avg"] = pd.Series(vs_avg)

    return table
