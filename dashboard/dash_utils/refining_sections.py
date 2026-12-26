"""Supply & Demand → US Refining page: Gulf Coast refinery margin model (refining/).

Reads data/refining/<config>/<mode>/<crude>/{refinery_margin,unit_margins,unit_balance}.parquet and
the two price decks. Nothing is written. Assumptions: refining/REFINERY_HYP.md.

Two margins, never mixed:
    real   net_after_rin_usd_bbl, CL M1 contract month   -> levels, averages, percentiles, seasonality
    radj   radj_chg_usd_bbl, same contract on both days  -> changes (1D, 20D, attribution, trend)
"""

from typing import NamedTuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from dash_utils.charts import show_seasonal
from dash_utils.loaders import load_refining, refining_path
from dash_utils.snd_sections import YIELD_WINDOW, _refining_inputs, _yield_numerator
from dash_utils.transforms import (
    RANGE_OPTIONS,
    build_seasonal_frame,
    combine_series,
    get_range_start,
    ratio_series,
    to_series,
)
from refining.attribution import (
    GROUP_OF,
    build_terms,
    compare_setups,
    group_values,
    net_streams,
    roll_days,
    same_contract_changes,
)
from refining.mass_balance import load_refining_cfg
from utils.paths import get_config_root


REPORTS_URL = "https://github.com/dmngalassi/cmr/blob/main/reports/refining"
REPORTS = {
    "Report 05: model hypotheses": f"{REPORTS_URL}/05_refinery_model_hypothesis.pdf",
    "Report 06: refinery margin model v2": f"{REPORTS_URL}/06_refinery_margin_model_v2.pdf",
}
CONFIGS = {"super_complex": "Super complex", "complex": "Complex",
           "hydroskimming": "Hydroskimming", "cdu_only": "CDU only"}
MODES = {"normal": "Normal", "max_gasoline": "Max gasoline", "max_diesel": "Max diesel"}
CRUDES = {"wti_light": "WTI Houston", "mars": "Mars", "cold_lake": "Cold Lake"}

MARGIN = "net_after_rin_usd_bbl"
UNIT = "USD/bbl of crude"
YEAR_DAYS = 252
SEASONAL_YEARS = 4
STALE_DAYS = 5
NEGATIVE_WTI = pd.Timestamp(2020, 4, 20)    # the margin has no meaning on that day (REFINERY_HYP.md 3)
WINDOWS = {"1D": 1, "5D": 5, "20D": 20, "60D": 60}

BLUE, ORANGE, GREEN, RED, GREY = "#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#7f7f7f"
CRUDE_COLORS = {"wti_light": BLUE, "mars": ORANGE, "cold_lake": "#17a589"}
GROUP_COLORS = {
    "Crude": "#4d4d4d", "Gasoline": "#f28e2b", "Diesel": "#2f7ed8", "Jet": "#17b890",
    "LPG and naphtha": "#9b6dd7", "Raw distillates": "#d4b106", "Fuel oil and residue": "#a07855",
    "Petcoke": "#22262b", "Gas and hydrogen": "#86bcb6", "RIN": "#e15759", "Opex": "#bab0ac",
}
STREAM_LABELS = {
    "lsr": "light naphtha", "hsr": "heavy naphtha", "kero": "kerosene", "sr_gasoil": "gasoil",
    "ar": "atm. residue", "vgo": "VGO", "vr": "vacuum residue", "treated_naphtha": "treated naphtha",
    "coker_naphtha": "coker naphtha", "coker_gasoil": "coker gasoil", "hc_heavy_naphtha": "HC heavy naphtha",
    "hc_light_naphtha": "HC light naphtha", "wild_naphtha": "naphtha from DHT", "lco": "LCO", "fcc_c4": "C4",
    "lpg": "LPG", "uco": "UCO", "fcc_gasoline": "FCC gasoline", "ulsd_dht": "ULSD (DHT)", "ulsd_hc": "ULSD (HC)",
    "jet_kht": "jet (KHT)", "jet_hc": "jet (HC)", "fuel_gas": "fuel gas", "rin": "RIN cost",
}
SANKEY_HIDDEN = ("fuel_gas", "hydrogen", "h2s", "fcc_coke")
YIELD_GROUPS = ["Gasoline", "Diesel", "Jet", "LPG and naphtha", "Raw distillates", "Fuel oil and residue"]


class Setup(NamedTuple):
    config: str
    mode: str
    crude: str
    range_label: str

    @property
    def plant(self) -> tuple[str, str, str]:
        return self.config, self.mode, self.crude


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------

def _label(plant: tuple[str, str, str]) -> str:
    config, mode, crude = plant
    return f"{CRUDES[crude]}, {CONFIGS[config].lower()}, {MODES[mode].lower()}"


def _stream(name: str) -> str:
    label = STREAM_LABELS.get(name, name.replace("_", " "))
    return label[:1].upper() + label[1:]


def _margin(plant: tuple[str, str, str]) -> pd.DataFrame:
    return load_refining(*plant, "refinery_margin").set_index("date")


def _level(plant: tuple[str, str, str]) -> pd.Series:
    """Real margin after RIN, without the day of negative WTI."""
    return _margin(plant)[MARGIN].drop(NEGATIVE_WTI, errors="ignore")


def _cut(data, range_label: str):
    """Rows of the selected range (index = date)."""
    start = get_range_start(data.index.max(), range_label)
    return data if start is None else data.loc[data.index >= start]


@st.cache_data(show_spinner=False)
def _terms_cached(config, mode, crude, stamps):
    """Quantities and prices of one setup, on the front and on the roll contract.
    `stamps` (file times) only makes the cache follow the pipeline."""
    cfg = load_refining_cfg()
    balance = load_refining(config, mode, crude, "unit_balance")
    front_deck, roll_deck = load_refining("price_deck"), load_refining("roll", "price_deck")
    terms, front = build_terms(balance, front_deck, cfg, config, mode, crude)
    _, roll = build_terms(balance, roll_deck, cfg, config, mode, crude)
    return terms, front, same_contract_changes(front, roll, roll_days(roll_deck))


def _terms(plant: tuple[str, str, str]) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(terms, front prices, daily same-contract price changes). See refining/attribution.py."""
    files = [refining_path("price_deck"), refining_path("roll", "price_deck"),
             refining_path(*plant, "unit_balance"), get_config_root() / "refining.yaml"]
    return _terms_cached(*plant, tuple(f.stat().st_mtime for f in files))


def _figure(title: str, y_title: str = UNIT, height: int = 420) -> go.Figure:
    fig = go.Figure()
    fig.update_layout(title=title, yaxis_title=y_title, height=height, hovermode="x unified",
                      legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0))
    return fig


def _show(fig: go.Figure, key: str) -> None:
    st.plotly_chart(fig, width="stretch", key=f"refining_{key}")


# ---------------------------------------------------------------------------
# Header, filters, scorecard
# ---------------------------------------------------------------------------

def render_refining_header():
    """Links to the reports and one line on what the page is."""
    st.caption(
            "Read the reports for the model assumptions and the methodology")
    st.markdown(" · ".join(f"[{name}]({url})" for name, url in REPORTS.items()))
    st.caption(
        "Gulf Coast refinery margin model. The net margin is after OPEX and RINs, expressed in USD per barrel of crude. The calculation is based on differentials to "
        "the promptest WTI contract (CL M1). Four ideal plants are modelled without capacity limits (basically we assume units capacity is unlimited - future models may take into account these limits and perform by single refinery optimization and aggregate at PADD and country level)"
    )


def render_refining_controls() -> Setup | None:
    """Plant, mode, crude and range. Returns None if the pipeline has never run."""
    cols = st.columns([1.2, 1.2, 1.2, 2])
    config = cols[0].selectbox("Plant", CONFIGS, format_func=CONFIGS.get, key="refining_config")
    mode = cols[1].selectbox("Mode", MODES, format_func=MODES.get, key="refining_mode")
    crude = cols[2].selectbox("Crude", CRUDES, format_func=CRUDES.get, key="refining_crude")
    range_label = cols[3].radio("Data range", RANGE_OPTIONS, index=RANGE_OPTIONS.index("1Y"),
                                horizontal=True, key="refining_range")
    setup = Setup(config, mode, crude, range_label)

    needed = [refining_path("price_deck"), refining_path("roll", "price_deck")] + [
        refining_path(a, b, c, "refinery_margin") for a in CONFIGS for b in MODES for c in CRUDES]
    if not all(path.exists() for path in needed):
        st.info("Refinery files are missing. Run `python -m runners.run_refining_pipeline`.")
        return None

    margin_file = refining_path(*setup.plant, "refinery_margin")
    if (get_config_root() / "refining.yaml").stat().st_mtime > margin_file.stat().st_mtime:
        st.warning("`config/refining.yaml` changed after these margins were calculated. "
                   "Run `python -m runners.run_refining_pipeline` to update them.")
    last = _margin(setup.plant).index.max()
    if (pd.Timestamp.today().normalize() - last).days > STALE_DAYS:
        st.warning(f"Prices stop at {last:%d-%m-%Y}: use this page for analysis, not as a live signal.")
    if crude == "cold_lake":
        st.warning("Cold Lake is an estimate: the monthly WCS discount is carried forward until the new one "
                   "is published, and before June 2024 the margin is too high.")
    return setup


def render_refining_scorecard(setup: Setup):
    """Tiles of the selected setup, then the three crudes in the same plant and mode."""
    config, mode, crude, _ = setup
    rows = {}
    for name in CRUDES:
        plant = (config, mode, name)
        level, change = _level(plant), _margin(plant)["radj_chg_usd_bbl"]
        year = level.iloc[-YEAR_DAYS:]
        rows[name] = {"last": level.iloc[-1], "d1": change.iloc[-1], "d5": change.iloc[-5:].sum(),
                      "d20": change.iloc[-20:].sum(), "pctl": 100 * year.rank(pct=True).iloc[-1],
                      "avg": year.mean()}
    own = rows[crude]
    gain = _level((config, "max_diesel", crude)).iloc[-1] - _level((config, "max_gasoline", crude)).iloc[-1]

    tiles = st.columns(5)
    tiles[0].metric("Margin after RIN", f"{own['last']:.1f}", f"{own['d1']:+.2f} 1D", border=True)
    tiles[1].metric("Change 20D, same contract", f"{own['d20']:+.1f}", border=True)
    tiles[2].metric("1Y percentile", f"{own['pctl']:.0f}%", border=True)
    tiles[3].metric("1Y average", f"{own['avg']:.1f}", border=True)
    tiles[4].metric("Max diesel − max gasoline", f"{gain:+.1f}", border=True,
                    help="Above zero the model prefers diesel, below zero gasoline.")

    table = pd.DataFrame(rows).T.rename(index=CRUDES, columns={
        "last": "Margin", "d1": "1D", "d5": "5D", "d20": "20D", "pctl": "1Y percentile", "avg": "1Y average"})
    with st.expander(f"The three crudes, {CONFIGS[config].lower()}, {MODES[mode].lower()}", expanded=True):
        st.dataframe(table.style.format({
            "Margin": "{:.1f}", "1D": "{:+.2f}", "5D": "{:+.1f}", "20D": "{:+.1f}",
            "1Y percentile": "{:.0f}%", "1Y average": "{:.1f}"}), width="stretch")
        st.caption(f"{UNIT}. Margin, percentile and average: real margin. "
                   "1D, 5D and 20D: roll-adjusted, always the same contract month.")


# ---------------------------------------------------------------------------
# Margin: time series, seasonality, roll-adjusted, map
# ---------------------------------------------------------------------------

def render_refining_margin(setup: Setup):
    """Real margin, seasonality, same-contract trend and the plant x crude map."""
    config, mode, crude, range_label = setup

    left, right = st.columns(2)
    with left:
        fig = _figure(f"Real margin after RIN — {CONFIGS[config]}, {MODES[mode].lower()}")
        for name in CRUDES:
            series = _cut(_level((config, mode, name)), range_label)
            fig.add_scatter(x=series.index, y=series, name=CRUDES[name], mode="lines",
                            line=dict(color=CRUDE_COLORS[name], width=2.8 if name == crude else 1.3),
                            hovertemplate="%{y:.1f}")
        fig.add_hline(y=0, line_color=GREY, line_width=1)
        _show(fig, "level")
        st.caption("Contract month of CL M1. It can jump on the days the contract changes. "
                   "20-04-2020 (negative WTI) is left out.")
    with right:
        fig = _figure("Roll-adjusted change since the start of the range")
        for name in CRUDES:
            change = _cut(_margin((config, mode, name))["radj_chg_usd_bbl"], range_label).fillna(0.0)
            path = change.cumsum() - change.iloc[0]
            fig.add_scatter(x=path.index, y=path, name=CRUDES[name], mode="lines",
                            line=dict(color=CRUDE_COLORS[name], width=2.8 if name == crude else 1.3),
                            hovertemplate="%{y:+.1f}")
        fig.add_hline(y=0, line_color=GREY, line_width=1)
        _show(fig, "radj")
        st.caption("Sum of the daily changes on the same contract. Only the change has a meaning, "
                   "so every line starts from zero.")

    left, right = st.columns(2)
    with left:
        level = _level(setup.plant).rename("value").rename_axis("valuedate").reset_index()
        show_seasonal(build_seasonal_frame(level, years=SEASONAL_YEARS),
                      title=f"Seasonality — {_label(setup.plant)}", y_axis_title=UNIT)
        st.caption(f"Real margin, last day of each week. Range and average: previous {SEASONAL_YEARS} years, "
                   "which include the 2022 spike.")
    with right:
        _render_map(mode)


def _render_map(mode: str):
    """Heatmap: one cell per plant and crude."""
    options = {"Margin today": "{:.1f}", "Change 20D": "{:+.1f}", "1Y percentile": "{:.0f}%"}
    picked = st.radio("Map shows", options, horizontal=True, key="refining_map_metric")

    def cell(plant):
        if picked == "Change 20D":
            return _margin(plant)["radj_chg_usd_bbl"].iloc[-20:].sum()
        level = _level(plant)
        return level.iloc[-1] if picked == "Margin today" else 100 * level.iloc[-YEAR_DAYS:].rank(pct=True).iloc[-1]

    grid = pd.DataFrame({CRUDES[c]: {CONFIGS[a]: cell((a, mode, c)) for a in CONFIGS} for c in CRUDES})
    # one hue for levels, two hues around zero for changes
    scale = (dict(colorscale="RdBu", zmid=0) if picked == "Change 20D"
             else dict(colorscale="Blues", zmin=0, zmax=100) if picked == "1Y percentile"
             else dict(colorscale="Blues"))
    fig = go.Figure(go.Heatmap(
        z=grid.values, x=grid.columns, y=grid.index, showscale=False, xgap=3, ygap=3, **scale,
        text=[[options[picked].format(v) for v in row] for row in grid.values], texttemplate="%{text}",
        textfont=dict(size=17), hovertemplate="%{y}, %{x}: %{text}<extra></extra>"))
    fig.update_layout(title=f"Which plant earns on which crude — {MODES[mode].lower()} mode", height=360,
                      yaxis=dict(autorange="reversed"))
    _show(fig, "map")
    st.caption("Read down a column to see what more conversion units are worth on that crude. "
               "Read along a row to see which crude that plant prefers.")


# ---------------------------------------------------------------------------
# Why it moved
# ---------------------------------------------------------------------------

def render_refining_attribution(setup: Setup):
    """Change of the margin split by product: yield x price change, on the same contract."""
    terms, front, changes = _terms(setup.plant)
    picked = st.radio("Change over", [*WINDOWS, "Data range"], index=2, horizontal=True,
                      key="refining_attr_window")
    window = (_cut(changes, setup.range_label).iloc[1:] if picked == "Data range"
              else changes.iloc[-WINDOWS[picked]:])
    contrib = window.mul(terms["qty"])
    by_group = group_values(terms, contrib)
    moves = by_group.sum()
    moves = moves[moves.abs() >= 0.05]            # smaller ones would read 0.0
    total = by_group.to_numpy().sum()

    left, right = st.columns([1.15, 1])
    with left:
        fig = _figure(f"What moved the margin: {total:+.1f} {UNIT}", height=460)
        fig.add_waterfall(
            x=[*moves.index, "Margin"], y=[*moves, 0], measure=["relative"] * len(moves) + ["total"],
            text=[f"{v:+.1f}" for v in moves] + [f"{total:+.1f}"], textposition="outside",
            increasing_marker_color=GREEN, decreasing_marker_color=RED, totals_marker_color=GREY,
            connector_line_color="#c8c8c8", hovertemplate="%{x}: %{text}<extra></extra>")
        fig.update_layout(showlegend=False, hovermode="closest")
        fig.update_yaxes(automargin=True)
        fig.update_traces(cliponaxis=False)
        _show(fig, "waterfall")
        st.caption(f"{_label(setup.plant)}. From {window.index[0]:%d-%m-%Y} to {window.index[-1]:%d-%m-%Y}, "
                   "same contract month every day. Effects below 0.05 are left out.")
    with right:
        detail = pd.DataFrame({
            "Group": terms["group"], "Yield": terms["qty"], "Unit": terms["unit"],
            "Price": front.iloc[-1], "Price change": window.sum(), "Effect": contrib.sum()})
        detail = detail.drop(index="opex").sort_values("Effect", key=abs, ascending=False)
        detail.index = [_stream(name) for name in detail.index]
        st.markdown("**Yield × price change = effect**")
        st.dataframe(detail.style.format({"Yield": "{:+.3f}", "Price": "{:.1f}", "Price change": "{:+.1f}",
                                          "Effect": "{:+.2f}"}), width="stretch", height=420)
        st.caption("Yield: units per barrel of crude (minus = bought or paid). Price: USD per that unit. "
                   "In one setup the yields never change, so every move comes from prices. "
                   "Yields matter between setups: see Compare setups.")

    weekly = _cut(group_values(terms, changes.mul(terms["qty"])), setup.range_label)
    weekly = weekly.drop(columns="Opex", errors="ignore").resample("W-FRI").sum()
    fig = _figure("Weekly change of the margin by component", height=460)
    for group in weekly.columns:
        fig.add_bar(x=weekly.index, y=weekly[group], name=group, marker_color=GROUP_COLORS[group],
                    hovertemplate="%{y:+.1f}")
    fig.add_scatter(x=weekly.index, y=weekly.sum(axis=1), name="Margin", mode="lines+markers",
                    line=dict(color=RED, width=2), marker_size=5, hovertemplate="%{y:+.1f}")
    fig.update_layout(barmode="relative")
    _show(fig, "weekly_attr")
    st.caption("Roll-adjusted. Crude and products usually move together, so the bars are large and the line is small.")


# ---------------------------------------------------------------------------
# Diesel or gasoline
# ---------------------------------------------------------------------------

def _mode_gain(config: str, crude: str) -> pd.Series:
    return _level((config, "max_diesel", crude)) - _level((config, "max_gasoline", crude))


def _product_gaps() -> pd.DataFrame:
    """ULSD and jet minus regular gasoline, USD/bbl, CL M1 contract month. Columns: gap, jet."""
    products = load_refining("final_products").pivot(index="date", columns="product", values="value")
    gaps = pd.DataFrame({"gap": products["ULSD"] - products["GASOLINE"],
                         "jet": products["JET"] - products["GASOLINE"]})
    return gaps.drop(NEGATIVE_WTI, errors="ignore")


def _switch_point(gap: pd.Series, gain: pd.Series) -> tuple[float, float] | None:
    """(ULSD premium where the fitted gain is zero, slope). None if the days do not show a switch:
    both modes must win at least once and the crossing must be inside the observed premiums.
    Example, WTI super complex, 1Y: gain = 0.157 x gap - 0.62, so the switch is at 0.62 / 0.157 = 4.0."""
    if gap.nunique() < 3 or not (gain.min() < 0 < gain.max()):
        return None
    slope, intercept = np.polyfit(gap, gain, 1)
    if slope <= 0 or not gap.min() <= -intercept / slope <= gap.max():
        return None
    return -intercept / slope, slope


def _show_switch_chart(gain: pd.Series):
    """One dot per day: ULSD premium (x), gain of max diesel (y), jet premium (colour)."""
    days = _product_gaps().join(gain.rename("gain"), how="inner").dropna()
    fig = _figure("When does max diesel pay?", y_title="Max diesel − max gasoline, USD/bbl", height=460)
    fig.add_scatter(
        x=days["gap"], y=days["gain"], mode="markers", name="One day", showlegend=False,
        customdata=days["jet"], text=days.index.strftime("%d-%m-%Y"),
        marker=dict(color=days["jet"], colorscale="Viridis", reversescale=True, size=7, opacity=0.8,
                    colorbar=dict(title=dict(text="Jet − gasoline", side="right"), thickness=12)),
        hovertemplate="%{text}<br>ULSD − gasoline %{x:.1f}<br>jet − gasoline %{customdata:.1f}"
                      "<br>gain %{y:+.1f}<extra></extra>")
    fig.add_scatter(x=days["gap"].iloc[-1:], y=days["gain"].iloc[-1:], mode="markers", name="Latest day",
                    marker=dict(color=RED, size=14, line=dict(color="white", width=2)),
                    hovertemplate="Latest: gap %{x:.1f}, gain %{y:+.1f}<extra></extra>")
    fig.add_hline(y=0, line_color=GREY, line_width=1)
    switch = _switch_point(days["gap"], days["gain"])
    if switch is not None:
        fig.add_vline(x=switch[0], line_color=RED, line_dash="dash", line_width=1.5,
                      annotation_text=f"Switch at {switch[0]:+.1f}", annotation_position="bottom right",
                      annotation_font_color=RED)
    fig.update_layout(hovermode="closest", xaxis_title="ULSD − regular gasoline, USD/bbl")
    _show(fig, "mode_rule")

    if switch is None:
        note = "No switch point: in this range one mode wins every day or the line does not cross zero. "
    else:
        note = (f"Above a ULSD premium of about {switch[0]:.0f} USD/bbl max diesel pays more. Each extra 10 USD "
                f"adds about {10 * switch[1]:.1f}. It is an average line, so close to it both modes can win. ")
    st.caption(note + "Each dot is one day. Colour: jet premium. Max diesel also makes more jet, "
                      "so with the same ULSD premium an expensive jet makes the switch pay more.")


def render_refining_mode_switch(setup: Setup):
    """Max diesel margin minus max gasoline margin: which way the refiner should lean."""
    config, _, crude, range_label = setup
    gain_all = _mode_gain(config, crude)
    gain = _cut(gain_all, range_label)

    left, right = st.columns([1.5, 1])
    with left:
        fig = _figure(f"Max diesel − max gasoline — {CRUDES[crude]}, {CONFIGS[config].lower()}", height=460)
        fig.add_scatter(x=gain.index, y=gain.clip(lower=0), fill="tozeroy", mode="lines", line_width=0,
                        fillcolor="rgba(47, 126, 216, 0.35)", name="Diesel pays more", hoverinfo="skip")
        fig.add_scatter(x=gain.index, y=gain.clip(upper=0), fill="tozeroy", mode="lines", line_width=0,
                        fillcolor="rgba(242, 142, 43, 0.40)", name="Gasoline pays more", hoverinfo="skip")
        fig.add_scatter(x=gain.index, y=gain, mode="lines", line=dict(color="#4d4d4d", width=1.6),
                        name="Difference", hovertemplate="%{y:+.1f}")
        _show(fig, "mode_gain")
        st.caption(f"Diesel pays more on {100 * (gain > 0).mean():.0f}% of the days in the range. "
                   "Same day, same contract on both sides, so the roll does not distort the sign.")
    with right:
        _show_switch_chart(gain)

    left, right = st.columns([1.5, 1])
    with left:
        series = gain_all.rename("value").rename_axis("valuedate").reset_index()
        show_seasonal(build_seasonal_frame(series, years=SEASONAL_YEARS),
                      title="Max diesel − max gasoline — seasonality", y_axis_title=UNIT)
    with right:
        _yield_by_mode(config, crude)


def _barrels(plant: tuple[str, str, str]) -> pd.Series:
    """Barrels of each product group per 100 barrels of crude."""
    balance = load_refining(*plant, "unit_balance")
    density = balance.groupby("stream")["density"].first()
    net = net_streams(balance)
    crude_volume = -net["crude"] / density["crude"]
    volume = (net / density).drop("crude").dropna()
    return (100 * volume / crude_volume).groupby(volume.index.map(GROUP_OF)).sum()


def _yield_by_mode(config: str, crude: str):
    """Grouped bars: what comes out of 100 barrels of crude in the three modes."""
    bars = pd.DataFrame({mode: _barrels((config, mode, crude)) for mode in MODES}).reindex(YIELD_GROUPS).dropna()
    fig = _figure("What comes out of 100 barrels", y_title="Barrels", height=460)
    for mode, color in zip(MODES, ("#b8bec6", GROUP_COLORS["Gasoline"], GROUP_COLORS["Diesel"])):
        fig.add_bar(x=bars.index, y=bars[mode], name=MODES[mode], marker_color=color, hovertemplate="%{y:.1f}")
    _show(fig, "yield_mode")
    st.caption("Liquids only. The total can be above 100: cracked products are lighter and take more volume.")


# ---------------------------------------------------------------------------
# Compare setups
# ---------------------------------------------------------------------------

def render_refining_compare(setup: Setup):
    """Margin of B minus margin of A, split into yields and prices."""
    st.markdown(f"**A** = {_label(setup.plant)} (the filters above). Choose **B**:")
    other_mode = "max_diesel" if setup.mode != "max_diesel" else "max_gasoline"
    cols = st.columns([1.2, 1.2, 1.2, 2])
    plant_b = (
        cols[0].selectbox("Plant B", CONFIGS, index=list(CONFIGS).index(setup.config),
                          format_func=CONFIGS.get, key="refining_b_config"),
        cols[1].selectbox("Mode B", MODES, index=list(MODES).index(other_mode),
                          format_func=MODES.get, key="refining_b_mode"),
        cols[2].selectbox("Crude B", CRUDES, index=list(CRUDES).index(setup.crude),
                          format_func=CRUDES.get, key="refining_b_crude"),
    )
    when = cols[3].radio("Prices", ["Latest day", "Average of the data range"], horizontal=True,
                         key="refining_b_when")
    if plant_b == setup.plant:
        st.info("A and B are the same setup. Change the plant, the mode or the crude of B.")
        return

    (terms_a, front_a, _), (terms_b, front_b, _) = _terms(setup.plant), _terms(plant_b)

    def pick(front):
        if when == "Latest day":
            return front.iloc[-1]
        return _cut(front.drop(NEGATIVE_WTI, errors="ignore"), setup.range_label).mean()

    price_a, price_b = pick(front_a), pick(front_b)
    split = compare_setups(terms_a, price_a, terms_b, price_b)
    margin_a, margin_b = (price_a * terms_a["qty"]).sum(), (price_b * terms_b["qty"]).sum()

    tiles = st.columns(5)
    tiles[0].metric("Margin A", f"{margin_a:.1f}", border=True)
    tiles[1].metric("Margin B", f"{margin_b:.1f}", border=True)
    tiles[2].metric("B − A", f"{margin_b - margin_a:+.1f}", border=True)
    tiles[3].metric("From yields and costs", f"{split['yield_effect'].sum():+.1f}", border=True)
    tiles[4].metric("From prices", f"{split['price_effect'].sum():+.1f}", border=True)

    split = split[split.drop(columns="total").abs().max(axis=1) > 0.005]
    left, right = st.columns([1.15, 1])
    with left:
        fig = _figure("B − A by product", height=460)
        fig.add_bar(x=split.index, y=split["yield_effect"], name="Yields and costs", marker_color=BLUE,
                    hovertemplate="%{y:+.2f}")
        fig.add_bar(x=split.index, y=split["price_effect"], name="Prices", marker_color="#f2b701",
                    hovertemplate="%{y:+.2f}")
        fig.add_hline(y=0, line_color=GREY, line_width=1)
        _show(fig, "compare_split")
        st.caption("Yields: B makes more or less of a product. Prices: the same stream has another price, which "
                   "happens for crude, residue and slurry (sulphur) and reformate (octane).")
    with right:
        diff = _cut((_level(plant_b) - _level(setup.plant)).dropna(), setup.range_label)
        fig = _figure("Margin B − margin A over time", height=460)
        fig.add_scatter(x=diff.index, y=diff, mode="lines", line=dict(color=BLUE, width=2), name="B − A",
                        fill="tozeroy", fillcolor="rgba(31, 119, 180, 0.12)", hovertemplate="%{y:+.1f}")
        _show(fig, "compare_time")
        st.caption(f"B = {_label(plant_b)}. Average in the range {diff.mean():+.1f}, B is better on "
                   f"{100 * (diff > 0).mean():.0f}% of the days.")

    names = terms_a.index.union(terms_b.index).drop("opex")
    table = pd.DataFrame({
        "Group": names.map(GROUP_OF), "Unit": terms_a["unit"].reindex(names).fillna(terms_b["unit"]),
        "Yield A": terms_a["qty"].reindex(names, fill_value=0.0),
        "Yield B": terms_b["qty"].reindex(names, fill_value=0.0),
        "Price A": price_a.reindex(names), "Price B": price_b.reindex(names)}, index=names)
    table["Value B − A"] = (table["Yield B"] * table["Price B"].fillna(0)
                            - table["Yield A"] * table["Price A"].fillna(0))
    table = table.sort_values("Value B − A", key=abs, ascending=False)
    table.index = [_stream(name) for name in table.index]
    with st.expander("Yields and prices, stream by stream"):
        st.dataframe(table.style.format({
            "Yield A": "{:+.3f}", "Yield B": "{:+.3f}", "Price A": "{:.1f}", "Price B": "{:.1f}",
            "Value B − A": "{:+.2f}"}, na_rep="—"), width="stretch")
        st.caption("Yield: units per barrel of crude (minus = bought or paid). Price: USD per that unit.")


# ---------------------------------------------------------------------------
# Inside the plant
# ---------------------------------------------------------------------------

def _rgba(hex_color: str, alpha: float) -> str:
    red, green, blue = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    return f"rgba({red}, {green}, {blue}, {alpha})"


def _sankey_links(balance: pd.DataFrame) -> pd.DataFrame:
    """Flows as source, target, stream, t. Each producer of a stream feeds its users pro rata;
    what no unit uses goes to its product group. Example: VGO 17.6 t -> FCC 11.4, HC 6.2."""
    flows = balance[~balance["stream"].isin(SANKEY_HIDDEN)]
    made, used = flows[flows["direction"] == "out"], flows[flows["direction"] == "in"]
    rows = [("Crude", row.unit, "crude", row.t) for row in used[used["stream"] == "crude"].itertuples()]
    for row in made.itertuples():
        total = made.loc[made["stream"] == row.stream, "t"].sum()
        users = used[used["stream"] == row.stream]
        rows += [(row.unit, user.unit, row.stream, row.t * user.t / total) for user in users.itertuples()]
        rows.append((row.unit, GROUP_OF[row.stream], row.stream, row.t * (1 - users["t"].sum() / total)))
    links = pd.DataFrame(rows, columns=["source", "target", "stream", "t"])
    return links[links["t"] > 0.005]


def _show_sankey(plant: tuple[str, str, str]):
    balance = load_refining(*plant, "unit_balance")
    links = _sankey_links(balance)
    nodes = list(dict.fromkeys([*links["source"], *links["target"]]))
    position = {node: i for i, node in enumerate(nodes)}
    into, out_of = links.groupby("target")["t"].sum(), links.groupby("source")["t"].sum()
    size = {node: into.get(node, out_of.get(node, 0.0)) for node in nodes}
    colors = [GROUP_COLORS.get(node, "#8a98a8") for node in nodes]

    fig = go.Figure(go.Sankey(
        arrangement="snap",
        node=dict(label=[f"{n}  {size[n]:.1f} t" if n in GROUP_COLORS else n for n in nodes],
                  color=colors, pad=22, thickness=18, line_width=0,
                  hovertemplate="%{label}: %{value:.1f} t<extra></extra>"),
        link=dict(
            source=links["source"].map(position), target=links["target"].map(position), value=links["t"],
            label=[_stream(s) for s in links["stream"]],
            color=[_rgba(GROUP_COLORS[t], 0.45) if t in GROUP_COLORS else "rgba(150, 162, 176, 0.35)"
                   for t in links["target"]],
            hovertemplate="%{label}: %{value:.1f} t<br>%{source.label} → %{target.label}<extra></extra>"),
    ))
    fig.update_layout(title=f"Where the tonnes go — {_label(plant)}", height=560, font_size=13,
                      margin=dict(l=10, r=10, t=60, b=20))
    _show(fig, "sankey")
    hidden = balance[balance["stream"].isin(SANKEY_HIDDEN) & (balance["direction"] == "out")]["t"].sum()
    st.caption(f"Tonnes per 100 t of crude. Grey: streams that go to another unit. Colour: products sold. "
               f"Fuel gas, hydrogen, H2S and FCC coke are not drawn ({hidden:.1f} t made).")


def render_refining_plant(setup: Setup):
    """Sankey, margin by unit and what the barrel is worth."""
    _show_sankey(setup.plant)

    units = load_refining(*setup.plant, "unit_margins")
    units = units[units["date"] != NEGATIVE_WTI].pivot(index="date", columns="unit", values="net_usd_bbl_crude")
    by_unit = pd.DataFrame({"Latest day": units.iloc[-1], "Average of the data range":
                            _cut(units, setup.range_label).mean()}).sort_values("Latest day")
    terms, front, _ = _terms(setup.plant)

    left, right = st.columns(2)
    with left:
        fig = _figure("Which unit earns the margin (before RIN)", y_title="", height=460)
        for column, color in zip(by_unit.columns, (BLUE, "#b8bec6")):
            fig.add_bar(y=by_unit.index, x=by_unit[column], name=column, orientation="h", marker_color=color,
                        hovertemplate="%{x:+.1f}")
        fig.update_layout(hovermode="y unified", xaxis_title=UNIT)
        _show(fig, "units")
        st.caption("Net of energy and costs. The CDU looks rich because raw cuts are priced close to finished "
                   "products, so read the upgrading units against each other.")
    with right:
        value = pd.DataFrame({"Group": terms["group"], "Yield": terms["qty"], "Unit": terms["unit"],
                              "Price": front.iloc[-1], "Value": terms["qty"] * front.iloc[-1]})
        value = value.sort_values("Value", ascending=False)
        value.index = [_stream(name) for name in value.index]
        st.markdown(f"**What the barrel is worth, {front.index[-1]:%d-%m-%Y}**")
        st.dataframe(value.style.format({"Yield": "{:+.3f}", "Price": "{:.1f}", "Value": "{:+.2f}"}),
                     width="stretch", height=420)
        st.caption(f"Value = yield × price, {UNIT}. The sum is the margin after RIN: {value['Value'].sum():.1f}.")


# ---------------------------------------------------------------------------
# Model vs EIA
# ---------------------------------------------------------------------------

def _show_two_panels(top, bottom, titles, colors, title, key):
    """Two weekly series on one time axis, each with its own scale."""
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.12, subplot_titles=titles)
    for row, (series, color) in enumerate(zip((top, bottom), colors), start=1):
        fig.add_scatter(x=series.index, y=series, mode="lines", line=dict(color=color, width=2),
                        showlegend=False, hovertemplate="%{y:.1f}<extra></extra>", row=row, col=1)
    fig.update_layout(title=title, height=520, hovermode="x unified")
    _show(fig, key)


def render_refining_eia_check(setup: Setup):
    """Do US refiners follow the model? Weekly EIA yields and runs under the model signals."""
    try:
        flows = _refining_inputs()
    except FileNotFoundError:
        st.info("EIA weekly files are missing. Run `python -m runners.run_daily --only eia_weekly_balance,eia_weekly_detailed_balance --force`.")
        return
    gross = to_series(flows["runs"], "runs_gross_inputs")
    yields = {product: ratio_series(_yield_numerator(product, flows), gross, window=YIELD_WINDOW)
              for product in ("Gasoline", "Distillate")}

    def weekly(series):
        return _cut(series.set_index("valuedate")["value"], setup.range_label)

    gain = _cut(_mode_gain(setup.config, setup.crude).resample("W-FRI").mean().dropna(), setup.range_label)
    level = _cut(_level(setup.plant).resample("W-FRI").mean().dropna(), setup.range_label)
    spread = weekly(combine_series([(yields["Distillate"], 1.0), (yields["Gasoline"], -1.0)]))
    utilisation = weekly(to_series(flows["runs"], "runs_utilization"))

    left, right = st.columns(2)
    with left:
        _show_two_panels(gain, spread,
                         ("Model: max diesel − max gasoline, USD/bbl",
                          f"EIA: distillate − gasoline yield, {YIELD_WINDOW}W, points"),
                         (BLUE, ORANGE), "Do refiners lean to diesel when it pays?", "eia_mode")
    with right:
        _show_two_panels(level, utilisation,
                         (f"Model: margin after RIN, {UNIT}", "EIA: refinery utilisation, %"),
                         (BLUE, ORANGE), "Do refiners run harder when they earn more?", "eia_runs")
    st.caption("EIA figures are for the whole US, the model is a Gulf Coast plant. Yields and runs also follow "
               "the season and maintenance, so compare turning points, not levels. This is not a tested signal. "
               "More EIA detail is in US Weekly, Refining tab.")
