import pandas as pd
import streamlit as st

from dash_utils.charts import (
    show_contributions,
    show_deviation,
    show_inputs_vs_capacity,
    show_level_with_bands,
    show_proxy_check,
    show_raw_and_ma,
    show_scorecard,
    show_seasonal,
    show_surprise,
)
from dash_utils.loaders import (
    load_eia_weekly,
    load_eia_weekly_summary,
    load_eia_yields,
)
from dash_utils.transforms import (
    add_vol_bands,
    balance_table,
    build_seasonal_frame,
    build_surprise_frame,
    combine_series,
    compare_series,
    comparison_stats,
    days_of_cover,
    demand_metrics,
    ratio_series,
    rebase_to_first_week,
    rolling_mean,
    seasonal_deviation,
    stock_metrics,
    to_monthly_mean,
    to_series,
    weekly_metrics,
    wide_from_series,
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

# Demand: weekly product supplied is noisy, read it on a moving average.
DEMAND_MA_WINDOW = 4

# Refining: yields on trailing YIELD_WINDOW-week sums (output / gross inputs).
YIELD_WINDOW = 4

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


# label -> EIA weekly product supplied series name
US_DEMAND_PRODUCTS = {
    "Gasoline": "product_supplied_gasoline_finished",
    "Distillate": "product_supplied_distillate",
    "Jet / kero": "product_supplied_jet_kero",
    "Propane / propylene": "product_supplied_propane_propylene",
    "Residual": "product_supplied_residual",
    "Other oils": "product_supplied_other_oils",
    "Total products": "product_supplied_total_products",
}


def render_us_demand_scorecard():
    """Render the latest-week summary table for US implied demand."""
    window = f"{SEASONAL_YEARS}Y"
    ma = f"{DEMAND_MA_WINDOW}WMA"
    columns = {
        "ma": f"{ma} (kb/d)",
        "ma_ww": f"{ma} w/w",
        "vs_avg": f"vs {window} avg",
        "range_pctl": f"{window} range pctl",
        "vs_trend": f"Weekly vs {TREND_WEEKS}W trend",
    }
    signed = "{:+,.0f}"
    formats = {
        columns["ma"]: "{:,.0f}",
        columns["ma_ww"]: signed,
        columns["vs_avg"]: signed,
        columns["range_pctl"]: "{:.0f}%",
        columns["vs_trend"]: signed,
    }
    # Neutral value per coloured column: above = green (bullish), below = red.
    centers = {
        label: 0.0
        for key, label in columns.items()
        if key != "ma"
    }
    centers[columns["range_pctl"]] = 50.0

    demand = load_eia_weekly("product_supplied")
    rows = {}
    latest_date = None

    for product, name in US_DEMAND_PRODUCTS.items():
        series = to_series(demand, name)
        if series.empty:
            continue
        latest_date = series["valuedate"].max()
        rows[product] = demand_metrics(
            series,
            years=SEASONAL_YEARS,
            ma_window=DEMAND_MA_WINDOW,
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
        bullish_when="above",
        caption=(
            "Green = bullish (demand higher / stronger than normal), "
            "red = bearish. Implied demand = EIA product supplied, kb/d."
        ),
    )

    with st.expander("What do these metrics mean?", expanded=False):
        st.markdown(
            f"""
Implied demand is EIA *product supplied*: production + imports − exports − stock change.
It measures disappearance, not true consumption, and is noisy week to week
(holidays, export estimates), so seasonal comparisons use the {ma}.
The seasonal window is the {SEASONAL_YEARS} completed years before the current one.

| Metric | Formula | How to read it |
|---|---|---|
| **{ma}** | Mean of the last {DEMAND_MA_WINDOW} weekly values | Smoothed demand level. Not coloured. |
| **{ma} w/w** | {ma} − last week's {ma} | Is smoothed demand rising or falling? |
| **vs {window} avg** | {ma} − {window} avg {ma} for the same week | Demand strength vs normal for this time of year, kb/d. |
| **{window} range pctl** | Position of the {ma} in the {window} min–max for this week, clipped 0–100% | 100% = strongest in the window, 0% = weakest. |
| **Weekly vs {TREND_WEEKS}W trend** | Latest weekly value − mean of the previous {TREND_WEEKS} weekly values | Was this week's print strong vs the recent run-rate? Noisy. |

**Colours:** green = bullish for price (demand above normal), red = bearish.
This is the opposite direction to the Stocks tab, where lower is bullish.
"""
        )


def render_us_demand_section():
    """Render the US weekly demand tab: summary, seasonal, level, deviation."""
    render_us_demand_scorecard()
    st.divider()

    ma = f"{DEMAND_MA_WINDOW}WMA"
    window = f"{SEASONAL_YEARS}Y"

    product_col, view_col = st.columns([2, 1])
    with product_col:
        product = st.selectbox(
            "Product",
            list(US_DEMAND_PRODUCTS),
            index=0,
            key="US_demand_product",
        )
    with view_col:
        view = st.radio(
            "Seasonal charts on",
            [ma, "Weekly"],
            index=0,
            horizontal=True,
            key="US_demand_view",
        )

    raw = to_series(load_eia_weekly("product_supplied"), US_DEMAND_PRODUCTS[product])
    if raw.empty:
        st.info(f"No demand data available for {product}.")
        return

    ma_series = rolling_mean(raw, window=DEMAND_MA_WINDOW)
    view_series = ma_series if view == ma else raw
    view_label = ma if view == ma else "weekly"
    seasonal = build_seasonal_frame(view_series, years=SEASONAL_YEARS)

    # Row 1: seasonal, full width
    show_seasonal(
        seasonal,
        title=f"{product} implied demand — seasonal ({view_label})",
        y_axis_title="kb/d",
    )

    # Row 2: weekly + moving average | deviation vs seasonal average
    left, right = st.columns(2)
    with left:
        raw_with_ma = raw.assign(
            ma=raw["value"].rolling(
                window=DEMAND_MA_WINDOW,
                min_periods=DEMAND_MA_WINDOW,
            ).mean()
        )
        show_raw_and_ma(
            raw_with_ma,
            title=f"{product} implied demand — weekly and {ma}",
            y_axis_title="kb/d",
            ma_label=ma,
        )
    with right:
        show_deviation(
            seasonal_deviation(seasonal),
            title=f"{product} demand — deviation vs {window} avg ({view_label})",
            y_axis_title="kb/d",
            bullish_when="above",
        )


# Yield products: label -> numerator terms (flow, series, sign), PSM product
# key, output series for the output chart, and the method text shown under the
# charts. Denominator for every yield: runs_gross_inputs.
#
# Gasoline uses model C2. US refiners mostly ship blending components
# (RBOB/CBOB), finished at terminals, so refinery gasoline output is rebuilt as:
#   finished gasoline − ethanol blended − net input of blending components
#   − imported blending components
# Checked vs EIA PSM (Dec-2021 to Sep-2026, 58 months): bias −0.11 pp,
# mean abs miss 1.02 pp, correlation 0.82 (method A was 0.15).
US_YIELD_PRODUCTS = {
    "Gasoline": {
        "output": "production_total_gasoline_finished",
        "terms": [
            ("production", "production_total_gasoline_finished", 1.0),
            ("runs", "runs_ethanol_net_input", -1.0),
            ("runs", "runs_gasoline_blending_components_net_input", -1.0),
            ("imports", "imports_gasoline_blending_components", -1.0),
        ],
        "psm_product": "gasoline",
        "label": "Gasoline yield (model)",
        "method": (
            "Model C2 = (finished gasoline production − ethanol blended − "
            "net input of gasoline blending components − imported blending "
            "components) / refinery gross inputs. Rebuilds refinery gasoline "
            "output, since US refiners mostly ship RBOB/CBOB blendstock that is "
            "finished with ethanol at terminals. The net-input term captures "
            "components made but not yet blended (tank build) or drawn from "
            "tanks; imports are removed because refineries did not make them. "
            "Component exports are not reported weekly and are left out."
        ),
    },
    "Distillate": {
        "output": "production_refiner_distillate",
        "terms": [("production", "production_refiner_distillate", 1.0)],
        "psm_product": "distillate",
        "label": "Distillate yield",
        "method": (
            "Refiner distillate production / refinery gross inputs. "
            "Distillate leaves the refinery finished, so no adjustment is needed."
        ),
    },
    "Jet": {
        "output": "production_refiner_jet_kero",
        "terms": [("production", "production_refiner_jet_kero", 1.0)],
        "psm_product": "jet_kero",
        "label": "Jet yield",
        "method": (
            "Refiner kerosene-type jet fuel production / refinery gross inputs. "
            "Jet leaves the refinery finished, so no adjustment is needed."
        ),
    },
}


def _refining_inputs():
    """Load the weekly flows needed by the refining tab once per render."""
    return {
        "runs": load_eia_weekly("runs"),
        "production": load_eia_weekly("production"),
        "imports": load_eia_weekly("imports"),
    }


def _yield_numerator(product, flows):
    """Weekly output used as the yield numerator for one product (kb/d)."""
    terms = US_YIELD_PRODUCTS[product]["terms"]
    return combine_series([
        (to_series(flows[flow], name), sign)
        for flow, name, sign in terms
    ])


def render_us_refining_scorecard(flows):
    """Render the latest-week summary table for US refining."""
    runs, production = flows["runs"], flows["production"]
    window = f"{SEASONAL_YEARS}Y"
    gross = to_series(runs, "runs_gross_inputs")

    rows_spec = {
        "Crude runs": ("kb/d", to_series(runs, "runs_crude_net_input")),
        "Gross inputs": ("kb/d", gross),
        "Utilisation": ("%", to_series(runs, "runs_utilization")),
        "Gasoline output (finished)": (
            "kb/d", to_series(production, "production_total_gasoline_finished"),
        ),
        "Distillate output": ("kb/d", to_series(production, "production_refiner_distillate")),
        "Jet output": ("kb/d", to_series(production, "production_refiner_jet_kero")),
        "Resid output": ("kb/d", to_series(production, "production_refiner_residual")),
    }
    for product, spec in US_YIELD_PRODUCTS.items():
        rows_spec[spec["label"]] = (
            "%",
            ratio_series(
                _yield_numerator(product, flows),
                gross,
                window=YIELD_WINDOW,
            ),
        )

    columns = {
        "latest": "Latest",
        "ww": "w/w",
        "vs_avg": f"vs {window} avg",
        "range_pctl": f"{window} range pctl",
        "vs_trend": f"vs {TREND_WEEKS}W trend",
    }
    rows = {}
    latest_date = None
    for label, (unit, series) in rows_spec.items():
        if series.empty:
            continue
        latest_date = series["valuedate"].max()
        rows[label] = {
            "unit": unit,
            **weekly_metrics(series, years=SEASONAL_YEARS, trend_weeks=TREND_WEEKS),
        }

    table = pd.DataFrame.from_dict(rows, orient="index")
    table = table.rename(columns={"unit": "Unit", **columns})
    table = table[["Unit", *columns.values()]]

    signed = "{:+,.1f}"
    formats = {
        columns["latest"]: "{:,.1f}",
        columns["ww"]: signed,
        columns["vs_avg"]: signed,
        columns["range_pctl"]: "{:.0f}%",
        columns["vs_trend"]: signed,
    }
    centers = {
        columns["ww"]: 0.0,
        columns["vs_avg"]: 0.0,
        columns["range_pctl"]: 50.0,
        columns["vs_trend"]: 0.0,
    }

    st.subheader(
        f"Summary — week ending {latest_date:%d-%m-%Y}"
        if latest_date is not None
        else "Summary"
    )
    show_scorecard(
        table,
        formats=formats,
        centers=centers,
        bullish_when="below",
        scale_group_column="Unit",
        caption=(
            "Colours from the crack-spread view: higher runs, utilisation, "
            "output or yield = more product supply = red (bearish cracks); "
            "lower = green. For crude itself the reading is the opposite."
        ),
    )

    with st.expander("What do these metrics mean?", expanded=False):
        st.markdown(
            f"""
Weekly EIA refinery data. The seasonal window is the {SEASONAL_YEARS} completed years
before the current one.

| Row | Definition |
|---|---|
| **Crude runs** | Refiner net input of crude oil, kb/d. |
| **Gross inputs** | Gross input to crude distillation units, kb/d. |
| **Utilisation** | Gross inputs / operable distillation capacity, %. |
| **Gasoline output (finished)** | Total finished gasoline production, unadjusted. Includes ethanol blended at terminals. |
| **Distillate / Jet / Resid output** | Refiner production, kb/d. |
| **Distillate / Jet yield** | Refiner output / gross inputs, on {YIELD_WINDOW}-week sums, %. |
| **Gasoline yield (model)** | (Finished gasoline − ethanol blended − net input of blending components − imported blending components) / gross inputs, on {YIELD_WINDOW}-week sums, %. Rebuilds refinery gasoline output, because US refiners mostly ship RBOB/CBOB blendstock. Validated against EIA PSM in the proxy check below. |

| Column | Formula |
|---|---|
| **Latest** | Latest weekly value (unit in the Unit column). |
| **w/w** | Latest − previous week. |
| **vs {window} avg** | Latest − {window} avg for the same ISO week. |
| **{window} range pctl** | Position in the {window} min–max for this week, clipped 0–100%. |
| **vs {TREND_WEEKS}W trend** | Latest − mean of the previous {TREND_WEEKS} weeks. |

**Colours:** crack-spread view. More runs or output means more product supply,
which is bearish for cracks (red). For crude prices, higher runs are bullish
(more crude demand), so read the crude rows the other way round.
"""
        )


def render_us_refining_section():
    """Render the US weekly refining tab: summary, runs, utilisation, output, yields, proxy check."""
    flows = _refining_inputs()
    runs, production = flows["runs"], flows["production"]
    render_us_refining_scorecard(flows)
    st.divider()

    gross = to_series(runs, "runs_gross_inputs")

    # Row 1: crude runs seasonal | gasoline − distillate yield spread seasonal
    left, right = st.columns(2)
    with left:
        show_seasonal(
            build_seasonal_frame(
                to_series(runs, "runs_crude_net_input"),
                years=SEASONAL_YEARS,
            ),
            title="US crude runs — seasonal",
            y_axis_title="kb/d",
        )
    with right:
        gasoline_yield = ratio_series(
            _yield_numerator("Gasoline", flows), gross, window=YIELD_WINDOW,
        )
        distillate_yield = ratio_series(
            _yield_numerator("Distillate", flows), gross, window=YIELD_WINDOW,
        )
        show_seasonal(
            build_seasonal_frame(
                combine_series([(gasoline_yield, 1.0), (distillate_yield, -1.0)]),
                years=SEASONAL_YEARS,
            ),
            title=f"Gasoline − distillate yield spread — seasonal ({YIELD_WINDOW}W)",
            y_axis_title="pp",
        )
        st.caption(
            "Gasoline yield (model) − distillate yield, in percentage points, on "
            f"{YIELD_WINDOW}-week sums. Higher = refineries running max gasoline, "
            "lower = max distillate. Compare with the seasonal average: the spread "
            "normally widens into the summer driving season and narrows into winter."
        )

    # Row 2: utilisation seasonal | gross inputs vs capacity
    left, right = st.columns(2)
    with left:
        show_seasonal(
            build_seasonal_frame(
                to_series(runs, "runs_utilization"),
                years=SEASONAL_YEARS,
            ),
            title="Refinery utilisation — seasonal",
            y_axis_title="%",
        )
    with right:
        capacity = to_series(runs, "runs_crude_distillation_capacity")
        inputs_capacity = gross.rename(columns={"value": "inputs"}).merge(
            capacity.rename(columns={"value": "capacity"}),
            on="valuedate",
        )
        show_inputs_vs_capacity(
            inputs_capacity,
            title="Gross inputs vs operable capacity (shaded = spare capacity)",
            y_axis_title="kb/d",
        )

    # Rows 3–5: one row per product, output seasonal | yield seasonal
    for product, spec in US_YIELD_PRODUCTS.items():
        left, right = st.columns(2)
        with left:
            show_seasonal(
                build_seasonal_frame(
                    to_series(production, spec["output"]),
                    years=SEASONAL_YEARS,
                ),
                title=f"{product} output — seasonal",
                y_axis_title="kb/d",
            )
        with right:
            show_seasonal(
                build_seasonal_frame(
                    ratio_series(
                        _yield_numerator(product, flows),
                        gross,
                        window=YIELD_WINDOW,
                    ),
                    years=SEASONAL_YEARS,
                ),
                title=f"{spec['label']} — seasonal ({YIELD_WINDOW}W)",
                y_axis_title="% of gross inputs",
            )
            st.caption(f"{spec['method']} Computed on {YIELD_WINDOW}-week sums.")

    # Proxy check: weekly yields averaged to months vs EIA PSM official yields
    with st.expander("Proxy check: weekly yields vs EIA PSM official yields", expanded=False):
        try:
            psm = load_eia_yields()
        except FileNotFoundError:
            st.info(
                "No PSM yields file yet. Run "
                "`python -m fetchers.snd.eia.fetch_eia_yields`."
            )
            return

        st.caption(
            "Weekly yields (window = 1 week) averaged by calendar month of the "
            "week-ending date, against EIA PSM monthly yields. PSM divides by "
            "crude + net unfinished oils input; we divide by gross inputs, so a "
            "stable bias is expected. Diff = proxy − official, in percentage points."
        )

        for product, spec in US_YIELD_PRODUCTS.items():
            official = psm.loc[
                psm["product"] == spec["psm_product"],
                ["valuedate", "value"],
            ]
            proxy = to_monthly_mean(
                ratio_series(
                    _yield_numerator(product, flows),
                    gross,
                    window=1,
                )
            )
            comparison = compare_series(proxy, official)
            show_proxy_check(
                comparison,
                title=f"{spec['label']} vs EIA PSM",
                y_axis_title="%",
            )
            stats = comparison_stats(comparison)
            st.caption(
                f"**How the weekly value is calculated:** {spec['method']} "
                f"Weekly values are averaged by calendar month and compared with "
                f"the official EIA PSM yield.  \n"
                f"**Fit:** {stats['n']} months · bias {stats['bias']:+.2f} pp · "
                f"mean abs miss {stats['mae']:.2f} pp · "
                f"max miss {stats['max_abs']:.2f} pp · "
                f"correlation {stats['corr']:.2f}"
            )


# ---------------------------------------------------------------------------
# Crude balance
# ---------------------------------------------------------------------------

# Adjustment chart: band = rolling mean ± ADJ_BAND_STD × rolling std.
ADJ_BAND_WINDOW = 26
ADJ_BAND_STD = 2.0

# Weekly crude balance (EIA WPSR Table 1), kb/d:
#   production + imports − exports + transfers + adjustment
#     = refinery runs + commercial stock change + SPR stock change
CRUDE_BALANCE_ROWS = [
    "Production",
    "Imports",
    "Exports",
    "Net imports",
    "Transfers to crude supply",
    "TOTAL SUPPLY",
    "Refinery crude runs",
    "Commercial stock change",
    "SPR stock change",
    "TOTAL DISPOSITION",
    "ADJUSTMENT (unaccounted)",
]
# Crude-price view: which direction is bullish for each coloured row.
CRUDE_BALANCE_BULLISH = {
    "Production": "below",
    "Imports": "below",
    "Exports": "below",  # shown negative: more exports = more negative = bullish
    "Net imports": "below",
    "Transfers to crude supply": "below",
    "TOTAL SUPPLY": "below",
    "Refinery crude runs": "above",
    "Commercial stock change": "below",
    "SPR stock change": "below",
}
CRUDE_BALANCE_NEUTRAL = (
    "TOTAL DISPOSITION",
    "ADJUSTMENT (unaccounted)",
)


def _crude_balance_wide():
    """Weekly crude balance lines as a wide frame (index valuedate, kb/d)."""
    production = load_eia_weekly_summary("production")
    flows = load_eia_weekly_summary("flows")
    transfers = load_eia_weekly_summary("transfers")
    adjustments = load_eia_weekly_summary("adjustments")
    stock_change = load_eia_weekly_summary("stock_change")
    runs = load_eia_weekly_summary("refinery_runs")

    wide = wide_from_series({
        "Production": to_series(production, "crude_production"),
        "Imports": to_series(flows, "crude_imports"),
        "Exports": to_series(flows, "crude_exports", scale=-1.0),
        "Transfers to crude supply": to_series(transfers, "transfer_to_crude"),
        "Refinery crude runs": to_series(runs, "crude_refinery_input"),
        "Commercial stock change": to_series(stock_change, "crude_commercial_stock_change"),
        "SPR stock change": to_series(stock_change, "crude_spr_stock_change"),
        "ADJUSTMENT (unaccounted)": to_series(adjustments, "crude_adjustment"),
    })

    # EIA reports transfers to crude supply only from Nov-2023; before that the
    # balance closes with transfers = 0, so fill the gap with 0.
    wide["Transfers to crude supply"] = wide["Transfers to crude supply"].fillna(0.0)

    wide["Net imports"] = wide["Imports"] + wide["Exports"]
    wide["TOTAL SUPPLY"] = (
        wide["Production"] + wide["Net imports"] + wide["Transfers to crude supply"]
    )
    wide["TOTAL DISPOSITION"] = (
        wide["Refinery crude runs"]
        + wide["Commercial stock change"]
        + wide["SPR stock change"]
    )
    # Keep only weeks where the core balance lines exist.
    return wide.dropna(subset=["Production", "Refinery crude runs"])


def _series_from_wide(wide, column):
    """One wide column back to [valuedate, value]."""
    return (
        wide[column].dropna().rename("value").rename_axis("valuedate").reset_index()
    )


def render_us_crude_balance_section():
    """Render the US weekly crude balance tab: balance table and charts."""
    wide = _crude_balance_wide()
    if wide.empty:
        st.info("No crude balance data available.")
        return

    window = f"{SEASONAL_YEARS}Y"
    ma = f"{DEMAND_MA_WINDOW}WMA"

    # ---- Balance table
    header_col, weeks_col = st.columns([3, 1])
    with header_col:
        st.subheader(
            f"US crude balance — week ending {wide.index.max():%d-%m-%Y} (kb/d)"
        )
    with weeks_col:
        weeks = st.radio(
            "Weeks shown",
            [8, 13, 26],
            index=0,
            horizontal=True,
            key="US_crude_weeks",
        )

    table = balance_table(wide, CRUDE_BALANCE_ROWS, weeks=weeks, years=SEASONAL_YEARS)
    week_columns = [column for column in table.columns if column not in ("w/w", f"vs {window} avg")]
    formats = {column: "{:,.0f}" for column in week_columns}
    formats["w/w"] = "{:+,.0f}"
    formats[f"vs {window} avg"] = "{:+,.0f}"

    show_scorecard(
        table,
        formats=formats,
        centers={"w/w": 0.0, f"vs {window} avg": 0.0},
        neutral_rows=CRUDE_BALANCE_NEUTRAL,
        row_bullish_when=CRUDE_BALANCE_BULLISH,
        caption=(
            "Crude-price view on w/w and vs-average columns: more supply or a "
            "stock build = red, more runs or a draw = green. Exports are shown "
            "negative. Adjustment = EIA 'unaccounted for crude' that closes the "
            "balance."
        ),
    )

    with st.expander("How is this balance built?", expanded=False):
        st.markdown(
            f"""
EIA weekly crude balance (WPSR Table 1), all in kb/d:

**Production + Imports − Exports + Transfers + Adjustment = Refinery runs + Commercial stock change + SPR stock change**

| Line | Definition |
|---|---|
| **Production** | Weekly US field production. An EIA estimate, rounded to 100 kb/d and re-benchmarked to monthly data, so steps are often methodology, not real changes. |
| **Imports / Exports** | Crude imports and exports. Exports are shown negative. |
| **Net imports** | Imports − exports. |
| **Transfers to crude supply** | Other liquids (e.g. condensate, unfinished oils) moved into crude supply. Reported from Nov 2023; earlier weeks are 0, and the balance still closes. |
| **TOTAL SUPPLY** | Production + net imports + transfers. |
| **Refinery crude runs** | Refiner net input of crude oil. |
| **Commercial / SPR stock change** | Weekly change in stocks, expressed as a daily rate (Δ stocks / 7). |
| **TOTAL DISPOSITION** | Runs + commercial stock change + SPR stock change. |
| **ADJUSTMENT** | EIA's "unaccounted for crude": disposition − supply. A large value means the components don't add up and the stock print is less reliable. |

**w/w** = latest − previous week. **vs {window} avg** = latest − {window} average for the same ISO week.
"""
        )

    st.divider()

    # ---- Row 1: stock change decomposition (levels) | adjustment 4WMA with bands
    left, right = st.columns(2)
    with left:
        recent = wide.tail(26)
        components = pd.DataFrame({
            "Production": recent["Production"],
            "Net imports": recent["Net imports"],
            "Transfers": recent["Transfers to crude supply"],
            "Adjustment": recent["ADJUSTMENT (unaccounted)"],
            "− Runs": -recent["Refinery crude runs"],
        })
        total = recent["Commercial stock change"] + recent["SPR stock change"]
        show_contributions(
            components,
            total,
            title="Crude stock change and its components (26W)",
            y_axis_title="kb/d",
            total_label="Total stock change (comm. + SPR)",
        )
        st.caption(
            "Bars: production, net imports, transfers and adjustment push stocks "
            "up; runs (negative) pull them down. Their sum is the total weekly "
            "stock change (line, commercial + SPR, kb/d)."
        )
    with right:
        adjustment = _series_from_wide(wide, "ADJUSTMENT (unaccounted)")
        # Band from the raw weekly adjustment; plotted line is its 4WMA.
        adjustment_plot = add_vol_bands(
            adjustment, window=ADJ_BAND_WINDOW, n_std=ADJ_BAND_STD,
        )
        adjustment_plot["value"] = (
            adjustment_plot["value"]
            .rolling(window=DEMAND_MA_WINDOW, min_periods=DEMAND_MA_WINDOW)
            .mean()
        )
        show_level_with_bands(
            adjustment_plot,
            title=(
                f"Crude adjustment — {ma} vs weekly "
                f"{ADJ_BAND_WINDOW}W mean ±{ADJ_BAND_STD:g}σ"
            ),
            y_axis_title="kb/d",
            band_label=f"±{ADJ_BAND_STD:g}σ (weekly)",
            value_label=f"Adjustment {ma}",
        )
        st.caption(
            f"Line: {ma} of the adjustment. Shaded band: {ADJ_BAND_WINDOW}-week "
            f"mean ±{ADJ_BAND_STD:g}σ of the raw weekly adjustment. A {ma} "
            "drifting toward the band edge means the balance has been "
            "persistently off for a month: be careful with the stock prints."
        )

    # ---- Row 2: net imports seasonal | exports seasonal
    left, right = st.columns(2)
    with left:
        show_seasonal(
            build_seasonal_frame(
                rolling_mean(_series_from_wide(wide, "Net imports"), window=DEMAND_MA_WINDOW),
                years=SEASONAL_YEARS,
            ),
            title=f"Crude net imports — seasonal ({ma})",
            y_axis_title="kb/d",
        )
    with right:
        exports = _series_from_wide(wide, "Exports")
        exports = exports.assign(value=-exports["value"])
        show_seasonal(
            build_seasonal_frame(
                rolling_mean(exports, window=DEMAND_MA_WINDOW),
                years=SEASONAL_YEARS,
            ),
            title=f"Crude exports — seasonal ({ma})",
            y_axis_title="kb/d",
        )

    # ---- Row 3: production weekly + 4WMA | runs − supply seasonal
    left, right = st.columns(2)
    with left:
        production = _series_from_wide(wide, "Production")
        show_raw_and_ma(
            production.assign(
                ma=production["value"].rolling(
                    window=DEMAND_MA_WINDOW, min_periods=DEMAND_MA_WINDOW,
                ).mean()
            ),
            title=f"US crude production — weekly and {ma}",
            y_axis_title="kb/d",
            ma_label=ma,
        )
        st.caption(
            "Weekly production is an EIA estimate rounded to 100 kb/d and "
            "re-benchmarked monthly: steps are often methodology, not real changes."
        )
    with right:
        pull = wide["Refinery crude runs"] - wide["TOTAL SUPPLY"]
        pull_series = pull.dropna().rename("value").rename_axis("valuedate").reset_index()
        show_seasonal(
            build_seasonal_frame(
                rolling_mean(pull_series, window=DEMAND_MA_WINDOW),
                years=SEASONAL_YEARS,
            ),
            title=f"Runs − total supply — seasonal ({ma})",
            y_axis_title="kb/d",
        )
        st.caption(
            "Positive = refineries are running more crude than production, net "
            "imports and transfers provide, so stocks must draw (before the "
            "adjustment). Negative = implied build."
        )
