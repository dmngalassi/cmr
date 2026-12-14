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
