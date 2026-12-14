import pandas as pd
import streamlit as st
import yaml

from dash_utils.charts import (
    show_forward_curve,
    show_price_timeseries,
    show_price_sma_rsi,
)
from dash_utils.loaders import (
    load_indicator_data,
    load_price_data,
)
from utils.paths import get_config_root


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

def render_technicals_risk_section(ticker, product_name):
    """Render technical indicators and rolling risk for a ticker."""
    st.header("Technicals and risk")

    with (get_config_root() / "analytics.yaml").open(
        encoding="utf-8"
    ) as file:
        analytics_config = yaml.safe_load(file)

    technical_config = analytics_config["technical_indicators"]
    sma_periods = technical_config["sma"]["periods"]
    rsi_period = technical_config["rsi"]["period"]

    metrics_config = analytics_config["metrics"]
    vol_window = metrics_config["volatility"]["window"]
    var_window = metrics_config["historical_var"]["window"]
    vol_label = f"{vol_window}D rolling vol"
    var_label = f"1D 95% VaR ({var_window}D window)"

    range_col, dataset_col, prompt_col = st.columns([2, 1, 1])

    with range_col:
        selected_range = st.radio(
            "Data range",
            ["1M", "3M", "YTD", "1Y", "5Y", "MAX"],
            index=5,
            horizontal=True,
            key=f"{ticker}_tech_range",
        )

    with dataset_col:
        dataset = st.selectbox(
            "Dataset",
            ["outright", "ts12", "ts26"],
            key=f"{ticker}_tech_dataset",
        )

    price_data = load_price_data(ticker, "radj", dataset)
    if price_data.empty:
        st.info(f"No roll-adjusted data available for {ticker} {dataset}.")
        return

    available_mseries = sorted(
        price_data["mseries"].dropna().astype(int).unique()
    )

    with prompt_col:
        selected_mseries = st.selectbox(
            "Promptness",
            available_mseries,
            index=available_mseries.index(1) if 1 in available_mseries else 0,
            format_func=lambda value: f"M{value}",
            key=f"{ticker}_tech_promptness",
        )

    latest_date = price_data["valuedate"].max()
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

    price_series = price_data.loc[
        price_data["mseries"] == selected_mseries
    ].copy()

    if start_date is not None:
        price_series = price_series.loc[
            price_series["valuedate"] >= start_date
        ]

    indicator_columns = st.columns(len(sma_periods) + 1)
    selected_sma_periods = []

    for index, period in enumerate(sma_periods):
        with indicator_columns[index]:
            if st.checkbox(
                f"SMA{period}",
                value=period in (5, 20),
                key=f"{ticker}_{dataset}_sma{period}",
            ):
                selected_sma_periods.append(period)

    with indicator_columns[-1]:
        show_rsi_chart = st.checkbox(
            f"RSI{rsi_period}",
            value=True,
            key=f"{ticker}_{dataset}_rsi{rsi_period}",
        )

    sma_data_by_period = {}
    for period in selected_sma_periods:
        sma_data = load_indicator_data(
            ticker=ticker,
            indicator="sma",
            dataset=dataset,
            parameter=f"sma{period}",
        )

        sma_series = sma_data.loc[
            sma_data["mseries"] == selected_mseries
        ].copy()

        if start_date is not None:
            sma_series = sma_series.loc[
                sma_series["valuedate"] >= start_date
            ]

        sma_data_by_period[period] = sma_series

    if show_rsi_chart:
        rsi_data = load_indicator_data(
            ticker=ticker,
            indicator="rsi",
            dataset=dataset,
            parameter=f"rsi{rsi_period}",
        )
        rsi_series = rsi_data.loc[
            rsi_data["mseries"] == selected_mseries
        ].copy()

        if start_date is not None:
            rsi_series = rsi_series.loc[
                rsi_series["valuedate"] >= start_date
            ]
    else:
        rsi_series = price_series.iloc[0:0].copy()

    volatility_data = load_indicator_data(
        ticker=ticker,
        indicator="vol",
        dataset=dataset,
    )
    var_data = load_indicator_data(
        ticker=ticker,
        indicator="var",
        dataset=dataset,
    )

    volatility_series = volatility_data.loc[
        volatility_data["mseries"] == selected_mseries
    ].copy()
    var_series = var_data.loc[
        var_data["mseries"] == selected_mseries
    ].copy()

    if start_date is not None:
        volatility_series = volatility_series.loc[
            volatility_series["valuedate"] >= start_date
        ]
        var_series = var_series.loc[
            var_series["valuedate"] >= start_date
        ]

    # Keep only calculated risk observations when selecting the latest values.
    volatility_values = volatility_series.dropna(subset=["value"]).sort_values(
        "valuedate"
    )
    var_values = var_series.dropna(subset=["value"]).sort_values("valuedate")
    price_values = price_series.dropna(subset=["value"]).sort_values("valuedate")

    metric_cols = st.columns(3)

    with metric_cols[0]:
        if price_values.empty:
            st.metric("Last value", "—")
        else:
            last_price = price_values.iloc[-1]
            price_unit = last_price["uom"]
            st.metric(
                "Last value",
                f"{last_price['value']:,.2f} {price_unit}",
            )

    with metric_cols[1]:
        if volatility_values.empty:
            st.metric(vol_label, "—")
        else:
            last_volatility = volatility_values.iloc[-1]
            st.metric(
                vol_label,
                f"{last_volatility['value']:,.2f} {last_volatility['uom']}",
            )

    with metric_cols[2]:
        if var_values.empty:
            st.metric(var_label, "—")
        else:
            last_var = var_values.iloc[-1]
            st.metric(
                var_label,
                f"{last_var['value']:,.2f} {last_var['uom']}",
            )

    price_unit = (
        price_series["uom"].iloc[0]
        if not price_series.empty
        else ""
    )

    show_price_sma_rsi(
        price_data=price_series,
        sma_data_by_period=sma_data_by_period,
        rsi_data=rsi_series,
        title=f"{product_name} {dataset} — M{selected_mseries}",
        price_unit=price_unit,
        rsi_period=rsi_period,
    )