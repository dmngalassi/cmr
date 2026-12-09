import pandas as pd
import streamlit as st

from dash_utils.charts import show_forward_curve, show_price_timeseries
from dash_utils.loaders import load_price_data


def render_radj_section(ticker):
    """Render three roll-adjusted time series with shared filters."""
    st.header("Roll-adjusted prices and spreads")

    datasets = ("outright", "ts12", "ts26")
    labels = {
        "outright": "Outright",
        "ts12": "TS12",
        "ts26": "TS26",
    }

    radj_data = {
        dataset: load_price_data(ticker, "radj", dataset)
        for dataset in datasets
    }

    available_latest_dates = [
        data["valuedate"].max()
        for data in radj_data.values()
        if not data.empty
    ]
    if not available_latest_dates:
        st.info(f"No roll-adjusted data available for {ticker}.")
        return

    latest_date = max(available_latest_dates)

    filter_col, prompt_col = st.columns([2, 1])

    with filter_col:
        selected_range = st.radio(
            "Data range",
            ["1M", "3M", "YTD", "1Y", "5Y", "MAX"],
            index=5,
            horizontal=True,
            key=f"{ticker}_radj_range",
        )

    # Restrict the selector to mseries available in all three datasets.
    available_mseries = None
    for data in radj_data.values():
        current_mseries = set(data["mseries"].dropna().astype(int).unique())
        available_mseries = (
            current_mseries
            if available_mseries is None
            else available_mseries.intersection(current_mseries)
        )

    available_mseries = sorted(available_mseries or [])

    with prompt_col:
        if available_mseries:
            selected_mseries = st.selectbox(
                "Promptness",
                available_mseries,
                index=(
                    available_mseries.index(1)
                    if 1 in available_mseries
                    else 0
                ),
                format_func=lambda value: f"M{value}",
                key=f"{ticker}_radj_promptness",
            )
        else:
            selected_mseries = None
            st.info("No common promptness levels across these datasets.")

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
    start_date = range_start_dates[selected_range]

    chart_columns = st.columns(3)

    for column, dataset in zip(chart_columns, datasets):
        with column:
            data = radj_data[dataset]

            if selected_mseries is None:
                chart_data = data.iloc[0:0].copy()
            else:
                chart_data = data.loc[
                    data["mseries"] == selected_mseries
                ].copy()

                if start_date is not None:
                    chart_data = chart_data.loc[
                        chart_data["valuedate"] >= start_date
                    ]

            unit = (
                chart_data["uom"].iloc[0]
                if not chart_data.empty
                else ""
            )

            show_price_timeseries(
                chart_data,
                title=(
                    f"{labels[dataset]} — "
                    f"M{selected_mseries} — {selected_range}"
                    if selected_mseries is not None
                    else labels[dataset]
                ),
                y_axis_title=unit,
            )


def render_shape_section(ticker, product_name):
    """Render outright and TS12 fixed curves for recent reference dates."""
    st.header("Curve shape")

    fixed_outright = load_price_data(ticker, "fixed", "outright")
    fixed_ts12 = load_price_data(ticker, "fixed", "ts12")

    outright_dates = set(fixed_outright["valuedate"].dropna())
    ts12_dates = set(fixed_ts12["valuedate"].dropna())
    common_dates = sorted(outright_dates.intersection(ts12_dates))

    if len(common_dates) < 2:
        st.info("Not enough shared dates to compare curve shapes.")
        return

    latest_date = common_dates[-1]
    previous_date = common_dates[-2]

    target_dates = [
        ("Last", latest_date),
        ("Yday", previous_date),
        ("1W ago", latest_date - pd.Timedelta(days=7)),
        ("1M ago", latest_date - pd.DateOffset(months=1)),
    ]

    # Select the latest shared trading-data date on or before each target.
    snapshots = {}
    for label, target_date in target_dates:
        eligible_dates = [
            valuedate
            for valuedate in common_dates
            if valuedate <= target_date
        ]
        if eligible_dates:
            selected_date = eligible_dates[-1]
            snapshots.setdefault(selected_date, label)

    if len(snapshots) < 2:
        st.info("Not enough distinct dates to compare curve shapes.")
        return

    outright_snapshots = []
    ts12_snapshots = []

    for selected_date, label in snapshots.items():
        outright_snapshot = fixed_outright.loc[
            (fixed_outright["valuedate"] == selected_date)
            & (fixed_outright["mseries"] <= 18)
        ].copy()
        outright_snapshot["snapshot"] = label
        outright_snapshots.append(outright_snapshot)

        ts12_snapshot = fixed_ts12.loc[
            (fixed_ts12["valuedate"] == selected_date)
            & (fixed_ts12["mseries"] <= 18)
        ].copy()
        ts12_snapshot["snapshot"] = label
        ts12_snapshots.append(ts12_snapshot)

    outright_curves = pd.concat(
        outright_snapshots,
        ignore_index=True,
    )
    ts12_curves = pd.concat(
        ts12_snapshots,
        ignore_index=True,
    )

    left_column, right_column = st.columns(2)

    with left_column:
        unit = (
            outright_curves["uom"].iloc[0]
            if not outright_curves.empty
            else ""
        )
        show_forward_curve(
            outright_curves,
            title=f"{product_name} outright",
            y_axis_title=unit,
            as_of_date=latest_date,
        )

    with right_column:
        unit = (
            ts12_curves["uom"].iloc[0]
            if not ts12_curves.empty
            else ""
        )
        show_forward_curve(
            ts12_curves,
            title=f"{product_name} front spread (shape of shape)",
            y_axis_title=unit,
            as_of_date=latest_date,
        )