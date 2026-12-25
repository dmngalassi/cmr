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
from dash_utils.transforms import (
    RANGE_OPTIONS,
    build_curve_snapshots,
    common_mseries,
    get_range_start,
    last_valid,
    pick_snapshot_dates,
    select_series,
)
from utils.paths import get_config_root


def _unit_of(data):
    """Return the first uom of a frame, or an empty string."""
    return data["uom"].iloc[0] if not data.empty else ""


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
            RANGE_OPTIONS,
            index=RANGE_OPTIONS.index("1Y"),
            horizontal=True,
            key=f"{ticker}_radj_range",
        )

    # Restrict the selector to mseries available in all three datasets.
    available_mseries = common_mseries(radj_data.values())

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

    start_date = get_range_start(latest_date, selected_range)

    chart_columns = st.columns(3)

    for column, dataset in zip(chart_columns, datasets):
        with column:
            chart_data = select_series(
                radj_data[dataset],
                selected_mseries,
                start_date,
            )

            show_price_timeseries(
                chart_data,
                title=(
                    f"{labels[dataset]} — "
                    f"M{selected_mseries} — {selected_range}"
                    if selected_mseries is not None
                    else labels[dataset]
                ),
                y_axis_title=_unit_of(chart_data),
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

    # Latest shared trading-data date on or before each target.
    snapshots = pick_snapshot_dates(common_dates)

    if len(snapshots) < 2:
        st.info("Not enough distinct dates to compare curve shapes.")
        return

    outright_curves = build_curve_snapshots(fixed_outright, snapshots)
    ts12_curves = build_curve_snapshots(fixed_ts12, snapshots)

    left_column, right_column = st.columns(2)

    with left_column:
        show_forward_curve(
            outright_curves,
            title=f"{product_name} outright",
            y_axis_title=_unit_of(outright_curves),
            as_of_date=latest_date,
        )

    with right_column:
        show_forward_curve(
            ts12_curves,
            title=f"{product_name} front spread (shape of shape)",
            y_axis_title=_unit_of(ts12_curves),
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
    vol_windows = metrics_config["volatility"]["windows"]
    var_windows = metrics_config["historical_var"]["windows"]
    risk_windows = [w for w in vol_windows if w in var_windows]

    range_col, dataset_col, prompt_col, window_col = st.columns([2, 1, 1, 1])

    with range_col:
        selected_range = st.radio(
            "Data range",
            RANGE_OPTIONS,
            index=RANGE_OPTIONS.index("1Y"),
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

    with window_col:
        risk_window = st.selectbox(
            "Risk window",
            risk_windows,
            index=0,
            format_func=lambda value: f"{value}D",
            key=f"{ticker}_tech_risk_window",
        )

    vol_label = f"{risk_window}D rolling vol"
    var_label = f"1D 95% VaR ({risk_window}D window)"

    latest_date = price_data["valuedate"].max()
    start_date = get_range_start(latest_date, selected_range)

    price_series = select_series(price_data, selected_mseries, start_date)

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

    sma_data_by_period = {
        period: select_series(
            load_indicator_data(
                ticker=ticker,
                indicator="sma",
                dataset=dataset,
                parameter=f"sma{period}",
            ),
            selected_mseries,
            start_date,
        )
        for period in selected_sma_periods
    }

    if show_rsi_chart:
        rsi_series = select_series(
            load_indicator_data(
                ticker=ticker,
                indicator="rsi",
                dataset=dataset,
                parameter=f"rsi{rsi_period}",
            ),
            selected_mseries,
            start_date,
        )
    else:
        rsi_series = price_series.iloc[0:0].copy()

    # Long windows (60D/90D) are skipped by var_vol.py until the live
    # history is long enough, so a missing file means "not enough data yet".
    risk_series = {}
    for indicator in ("vol", "var"):
        try:
            risk_series[indicator] = select_series(
                load_indicator_data(
                    ticker=ticker,
                    indicator=indicator,
                    dataset=dataset,
                    parameter=f"{indicator}{risk_window}",
                ),
                selected_mseries,
                start_date,
            )
        except FileNotFoundError:
            risk_series[indicator] = price_series.iloc[0:0].copy()
            st.caption(
                f"No {risk_window}D {indicator} for {ticker} {dataset} yet "
                "(not enough history)."
            )
    volatility_series = risk_series["vol"]
    var_series = risk_series["var"]

    # Latest calculated observation for each metric tile.
    last_price = last_valid(price_series)
    last_volatility = last_valid(volatility_series)
    last_var = last_valid(var_series)

    metric_cols = st.columns(3)

    with metric_cols[0]:
        if last_price is None:
            st.metric("Last value", "—")
        else:
            st.metric(
                "Last value",
                f"{last_price['value']:,.2f} {last_price['uom']}",
            )

    with metric_cols[1]:
        if last_volatility is None:
            st.metric(vol_label, "—")
        else:
            st.metric(
                vol_label,
                f"{last_volatility['value']:,.2f} {last_volatility['uom']}",
            )

    with metric_cols[2]:
        if last_var is None:
            st.metric(var_label, "—")
        else:
            st.metric(
                var_label,
                f"{last_var['value']:,.2f} {last_var['uom']}",
            )

    show_price_sma_rsi(
        price_data=price_series,
        sma_data_by_period=sma_data_by_period,
        rsi_data=rsi_series,
        title=f"{product_name} {dataset} — M{selected_mseries}",
        price_unit=_unit_of(price_series),
        rsi_period=rsi_period,
    )
