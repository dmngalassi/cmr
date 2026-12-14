import pandas as pd
import streamlit as st

from dash_utils.charts import (
    show_deviation,
    show_level_with_bands,
    show_scorecard,
    show_seasonal,
    show_surprise,
)
from dash_utils.loaders import load_eia_weekly
from dash_utils.transforms import (
    add_vol_bands,
    build_seasonal_frame,
    build_surprise_frame,
    days_of_cover,
    rebase_to_first_week,
    seasonal_deviation,
    stock_metrics,
    to_series,
)


# Seasonal window: completed years before the current one. Move to 5 once
# the weekly history covers five full years.
SEASONAL_YEARS = 4

# Level chart: rolling mean ± BAND_STD × rolling std of the level.
BAND_WINDOW = 13
BAND_STD = 2.0

# Days of cover: stocks / COVER_WINDOW-week average of demand.
COVER_WINDOW = 4

# Scorecard: this week's change vs the mean change of the previous TREND_WEEKS
# reports, and the TREND_WEEKS-week change vs its seasonal average.
TREND_WEEKS = 4

KB_TO_MB = 1 / 1000

# label -> stock series name, demand (flow, series name) or None, cover label
US_STOCK_PRODUCTS = {
    "Crude (commercial)": {
        "stock": "stocks_crude_commercial",
        "demand": ("runs", "runs_crude_net_input"),
        "cover_label": "days of crude runs",
    },
    "Crude (Cushing)": {
        "stock": "stocks_crude_commercial_cushing",
        "demand": None,
        "cover_label": None,
    },
    "Crude (SPR)": {
        "stock": "stocks_crude_spr",
        "demand": None,
        "cover_label": None,
    },
    "Gasoline (total)": {
        "stock": "stocks_gasoline_total",
        "demand": ("product_supplied", "product_supplied_gasoline_finished"),
        "cover_label": "days of demand",
    },
    "Distillate": {
        "stock": "stocks_distillate",
        "demand": ("product_supplied", "product_supplied_distillate"),
        "cover_label": "days of demand",
    },
    "Jet / kero": {
        "stock": "stocks_jet_kero",
        "demand": ("product_supplied", "product_supplied_jet_kero"),
        "cover_label": "days of demand",
    },
    "Propane / propylene": {
        "stock": "stocks_propane_propylene",
        "demand": ("product_supplied", "product_supplied_propane_propylene"),
        "cover_label": "days of demand",
    },
    "Total commercial oil": {
        "stock": "stocks_total_oil_commercial",
        "demand": ("product_supplied", "product_supplied_total_products"),
        "cover_label": "days of demand",
    },
}


def render_us_stocks_scorecard():
    """Render the latest-week summary table for all US stock products."""
    window = f"{SEASONAL_YEARS}Y"
    columns = {
        "level": "Level (mb)",
        "ww": "w/w",
        "seasonal_surprise": "Seasonal surprise",
        "vs_trend": f"vs {TREND_WEEKS}W trend",
        "vs_avg": f"vs {window} avg",
        "vs_avg_pct": f"vs {window} avg %",
        "range_pctl": f"{window} range pctl",
        "ytd_vs_normal": "YTD vs normal",
        "nw_vs_seasonal": f"{TREND_WEEKS}W chg vs seasonal",
        "zscore": f"z-score ({BAND_WINDOW}W)",
        "cover": "Days of cover",
        "cover_vs_avg": f"Cover vs {window} avg",
    }
    signed = "{:+,.1f}"
    formats = {
        columns["level"]: "{:,.1f}",
        columns["ww"]: signed,
        columns["seasonal_surprise"]: signed,
        columns["vs_trend"]: signed,
        columns["vs_avg"]: signed,
        columns["vs_avg_pct"]: "{:+.1f}%",
        columns["range_pctl"]: "{:.0f}%",
        columns["ytd_vs_normal"]: signed,
        columns["nw_vs_seasonal"]: signed,
        columns["zscore"]: "{:+.2f}",
        columns["cover"]: "{:.1f}",
        columns["cover_vs_avg"]: signed,
    }
    # Neutral value per coloured column: below = green (bullish), above = red.
    centers = {
        label: 0.0
        for key, label in columns.items()
        if key not in ("level", "cover")
    }
    centers[columns["range_pctl"]] = 50.0

    stocks = load_eia_weekly("stocks")
    rows = {}
    latest_date = None

    for product, spec in US_STOCK_PRODUCTS.items():
        stock_kb = to_series(stocks, spec["stock"])
        if stock_kb.empty:
            continue

        stock_mb = stock_kb.assign(value=stock_kb["value"] * KB_TO_MB)
        latest_date = stock_mb["valuedate"].max()

        cover = None
        if spec["demand"] is not None:
            demand_flow, demand_name = spec["demand"]
            demand = to_series(load_eia_weekly(demand_flow), demand_name)
            cover = days_of_cover(stock_kb, demand, window=COVER_WINDOW)

        rows[product] = stock_metrics(
            stock_mb,
            cover=cover,
            years=SEASONAL_YEARS,
            band_window=BAND_WINDOW,
            band_std=BAND_STD,
            trend_weeks=TREND_WEEKS,
        )

    table = pd.DataFrame.from_dict(rows, orient="index")
    table = table.rename(columns=columns)[list(columns.values())]

    st.subheader(
        f"Summary — week ending {latest_date:%d-%m-%Y}"
        if latest_date is not None
        else "Summary"
    )
    show_scorecard(
        table,
        formats=formats,
        centers=centers,
        neutral_rows=("Crude (SPR)",),
        caption=(
            "Green = bullish (lower / drawing more than normal), "
            "red = bearish. SPR row uncoloured (an SPR draw adds supply). "
            "Seasonal surprise is a proxy for the consensus miss "
            "(no analyst survey). Stocks in mb, cover in days."
        ),
    )

    with st.expander("What do these metrics mean?", expanded=False):
        st.markdown(
            f"""
All metrics refer to the latest report and its ISO week. The seasonal window
is the {SEASONAL_YEARS} completed years before the current one.

| Metric | Formula | How to read it |
|---|---|---|
| **Level (mb)** | Latest stocks, million barrels | Context only, not coloured. |
| **w/w** | Level − previous week | The headline build (+) or draw (−). |
| **Seasonal surprise** | w/w − {window} avg w/w for the same week | Was the move bigger or smaller than normal for this time of year? Our proxy for the consensus miss. |
| **vs {TREND_WEEKS}W trend** | w/w − mean of the previous {TREND_WEEKS} weekly changes | Is this week breaking from the recent trend? |
| **vs {window} avg / %** | Level − {window} avg level for the same week | Structural tightness: below average = tight. |
| **{window} range pctl** | Position of the level in the {window} min–max for this week, clipped 0–100% | 0% = at or below the seasonal low, 100% = at or above the high. |
| **YTD vs normal** | (Level − level in week 1) − {window} avg of the same | Has this year drawn more (−) or built more (+) than usual since January? |
| **{TREND_WEEKS}W chg vs seasonal** | {TREND_WEEKS}-week change − {window} avg {TREND_WEEKS}-week change | A one-month trend vs seasonal, less noisy than one week. |
| **z-score ({BAND_WINDOW}W)** | (Level − {BAND_WINDOW}W MA) / {BAND_WINDOW}W std | Beyond ±{BAND_STD:g} = outside the vol bands, an unusual move. |
| **Days of cover** | Stocks (kb) / {COVER_WINDOW}W avg demand (kb/d) | Stocks adjusted for demand. Crude uses refinery crude runs. Not shown for Cushing and SPR. |
| **Cover vs {window} avg** | Days of cover − {window} avg for the same week | Fewer days than normal = tight. |

**Colours:** green = bullish for price (lower stocks or bigger draws than normal),
red = bearish. Intensity scales with the size of the deviation within each column.
The range percentile is centred at 50%. The SPR row is left uncoloured because an
SPR draw releases crude into the market (bearish), the opposite of commercial stocks.
"""
        )


def render_us_stocks_section():
    """Render the US weekly stocks tab: levels, seasonals, deviation, surprise, cover."""
    render_us_stocks_scorecard()
    st.divider()

    product = st.selectbox(
        "Product",
        list(US_STOCK_PRODUCTS),
        index=list(US_STOCK_PRODUCTS).index("Crude (commercial)"),
        key="US_stocks_product",
    )
    spec = US_STOCK_PRODUCTS[product]

    stocks = load_eia_weekly("stocks")
    stock_kb = to_series(stocks, spec["stock"])

    if stock_kb.empty:
        st.info(f"No stock data available for {product}.")
        return

    stock_mb = stock_kb.assign(value=stock_kb["value"] * KB_TO_MB)
    seasonal = build_seasonal_frame(stock_mb, years=SEASONAL_YEARS)
    hist_years = seasonal.attrs["history_years"]
    window_label = f"{len(hist_years)}Y"

    st.caption(
        f"Latest report: week ending {stock_mb['valuedate'].max():%d-%m-%Y} · "
        f"seasonal window: {hist_years[0]}–{hist_years[-1]} ({window_label})"
        if hist_years
        else f"Latest report: week ending {stock_mb['valuedate'].max():%d-%m-%Y}"
    )

    # Row 1: level with vol bands | seasonal levels
    left, right = st.columns(2)
    with left:
        show_level_with_bands(
            add_vol_bands(stock_mb, window=BAND_WINDOW, n_std=BAND_STD),
            title=f"{product} stocks — {BAND_WINDOW}W MA ±{BAND_STD:g}σ",
            y_axis_title="mb",
            band_label=f"±{BAND_STD:g}σ",
        )
    with right:
        show_seasonal(
            seasonal,
            title=f"{product} stocks — seasonal",
            y_axis_title="mb",
        )

    # Row 2: seasonal rebased to week 1 | deviation vs seasonal average
    left, right = st.columns(2)
    with left:
        show_seasonal(
            build_seasonal_frame(
                rebase_to_first_week(stock_mb),
                years=SEASONAL_YEARS,
            ),
            title=f"{product} stocks — change since week 1",
            y_axis_title="mb vs week 1",
            show_band=False,
        )
    with right:
        show_deviation(
            seasonal_deviation(seasonal),
            title=f"{product} stocks — deviation vs {window_label} avg",
            y_axis_title="mb",
        )

    # Row 3: seasonal surprise | days of cover
    left, right = st.columns(2)
    with left:
        show_surprise(
            build_surprise_frame(stock_mb, years=SEASONAL_YEARS),
            title=f"{product} weekly change vs {window_label} avg change",
            y_axis_title="mb w/w",
        )
    with right:
        if spec["demand"] is None:
            st.info(f"Days of cover is not defined for {product}.")
        else:
            demand_flow, demand_name = spec["demand"]
            demand = to_series(load_eia_weekly(demand_flow), demand_name)
            cover = days_of_cover(stock_kb, demand, window=COVER_WINDOW)
            show_seasonal(
                build_seasonal_frame(cover, years=SEASONAL_YEARS),
                title=f"{product} — {spec['cover_label']} (seasonal)",
                y_axis_title="days",
            )
