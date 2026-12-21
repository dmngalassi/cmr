"""Money Flow → CTA page: CTA positioning model (models/cta.py, models/cta_k.py).

Reads data/models/cta/<source>/<T>/<combo>/{index,ladder,k}.parquet and the radj M1
technicals (SMA, RSI, MACD) of the same price tree. Spec: models/MODELS.md §1.

Units for positions and flows:
    pos     model units (S / vol_used), always available
    lots    pos × K, K = rolling 2y COT fit known on that day (k.parquet, released Friday)
    % OI    lots / COT open interest (TOTAL) × 100, comparable across products
"""

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yaml
from plotly.subplots import make_subplots

from dash_utils.loaders import list_cta_combos, load_cta, load_indicator_data, load_price_data
from dash_utils.transforms import RANGE_OPTIONS, get_range_start
from models.cta_k import _r2_pred, attach_k
from utils.paths import get_config_root


CTA_TICKERS = [("CL", "WTI"), ("B", "Brent"), ("RB", "RBOB"), ("HO", "ULSD")]
SOURCES = ["live", "eia_historical"]   # live = default; eia_historical kept for comparison until retired
UNITS = ["pos", "lots", "% OI"]
INDEX_KINDS = {"rank": "rank_index", "p97": "p97_index"}   # MODELS.md §1.9; both read with ±80, first = default
CROWDED = 80                       # |index| ≥ 80 = crowded (MODELS.md §1.3)
LONG_FILL = "rgba(44, 160, 44, 0.12)"
SHORT_FILL = "rgba(214, 39, 40, 0.12)"
GREEN, RED, GREY = "#2ca02c", "#d62728", "#7f7f7f"
TICKER_COLORS = {"CL": "#1f77b4", "B": "#2ca02c", "RB": "#ff7f0e", "HO": "#9467bd"}
LB_COLORS = ["#08519c", "#3182bd", "#6baed6", "#9ecae1"]

# Model validity badge (MODELS.md §1.10). Computed from k.parquet only, no look-ahead:
# lots = 104w predictive R² of dmm vs dpos × K_used (K_used = K_{T-1}), same horizon as K and as the
# validation's rolling-K R²; signal = 2y fit R² + 104w sign hit. Last 52w shown as early warning only.
VALIDITY_WEEKS = 104
RECENT_WEEKS = 52
LOTS_R2_OK, LOTS_R2_WEAK = 0.20, 0.10   # ≥ 0.20 usable · 0.10–0.20 indicative · < 0.10 not reliable
SIGNAL_R2_MIN, SIGNAL_HIT_MIN = 0.20, 0.55
VALIDATION_NOTES = {                     # static, from the 21-12-2026 revalidation (MODELS.md §1.10)
    "CL": "Validation 21-12-2026: lots indicative; short-side MM response weak, "
          "so downside forced selling is likely overstated.",
    "HO": "Validation 21-12-2026: index only; short-side MM response ≈ 0, "
          "so downside forced selling is likely overstated.",
    "B": "Validation 21-12-2026: validated (index, ladder, lots).",
    "RB": "Validation 21-12-2026: validated (index, ladder, lots).",
}


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------

def _default_combo() -> str | None:
    with (get_config_root() / "models.yaml").open(encoding="utf-8") as file:
        combos = yaml.safe_load(file)["cta"].get("combos") or {}
    return next(iter(combos), None)


def _try_load(source, ticker, combo, table):
    try:
        return load_cta(source, ticker, combo, table)
    except FileNotFoundError:
        return None


def _with_index(df: pd.DataFrame | None, kind: str) -> pd.DataFrame | None:
    """Copy of an index/ladder table with the chosen index aliased to 'index' / 'index_scen'.

    Files written before the dual index (single 'index' column = rank) still load as rank.
    Returns None when the chosen index is missing (re-run models.cta).
    """
    if df is None:
        return None
    col = INDEX_KINDS[kind]
    out = df.copy()
    for suffix, alias in (("", "index"), ("_scen", "index_scen")):
        if f"{col}{suffix}" in out.columns:
            out[alias] = out[f"{col}{suffix}"]
        elif kind == "rank" and alias in out.columns:
            pass                                   # legacy file: 'index' is the rank
        elif alias in out.columns or f"rank_index{suffix}" in out.columns:
            return None                            # file has another index but not the chosen one
    return out


def _index_range(values, pad: float = 5.0) -> list[float]:
    """Y range that always shows ±100 and stretches when p97 goes beyond it."""
    v = pd.Series(values).dropna()
    lo = min(-105.0, v.min() - pad) if len(v) else -105.0
    hi = max(105.0, v.max() + pad) if len(v) else 105.0
    return [lo, hi]


def _m1(ticker, source, indicator, parameter, component=None):
    """radj M1 indicator series (valuedate, value), empty if the file is missing."""
    try:
        data = load_indicator_data(ticker, indicator, "outright", parameter=parameter,
                                   component=component, source=source)
    except FileNotFoundError:
        return pd.DataFrame(columns=["valuedate", "value"])
    return data.loc[data["mseries"] == 1, ["valuedate", "value"]]


def _price_uom(ticker, source) -> str:
    try:
        data = load_price_data(ticker, "radj", "outright", source=source)
        return str(data["uom"].iloc[0]) if not data.empty else ""
    except FileNotFoundError:
        return ""


def model_validity(k: pd.DataFrame | None, asof: pd.Timestamp | None = None) -> dict | None:
    """Trailing validity of the CTA model vs COT, from k.parquet rows released by `asof`.

    lots_r2 = 1 - SSE/SST of dmm vs dpos × K_used over the last VALIDITY_WEEKS weeks (as used for lots);
    r2 = latest 2y fit R²; hit = share of weeks with sign(dpos) == sign(dmm), same weeks.
    """
    if k is None or k.empty:
        return None
    rows = k if asof is None else k[k["release_date"] <= asof]
    rows = rows.dropna(subset=["dpos", "dmm", "K_used"]).tail(VALIDITY_WEEKS)
    if len(rows) < VALIDITY_WEEKS // 2:
        return None
    dpos, dmm = rows["dpos"].to_numpy(), rows["dmm"].to_numpy()
    moved = (dpos != 0) & (dmm != 0)
    pred = dpos * rows["K_used"].to_numpy()
    lots_r2 = _r2_pred(dmm, pred)
    recent_r2 = _r2_pred(dmm[-RECENT_WEEKS:], pred[-RECENT_WEEKS:])
    if lots_r2 >= LOTS_R2_OK:
        lots = ("🟢", "lots usable")
    elif lots_r2 >= LOTS_R2_WEAK:
        lots = ("🟡", "lots indicative")
    else:
        lots = ("🔴", "lots not reliable, read the index only")
    r2 = float(rows["r2"].iloc[-1])
    hit = float(np.mean(np.sign(dpos[moved]) == np.sign(dmm[moved]))) if moved.any() else np.nan
    signal_ok = r2 >= SIGNAL_R2_MIN and hit >= SIGNAL_HIT_MIN
    return {"lots_r2": lots_r2, "recent_r2": recent_r2, "lots_icon": lots[0], "lots_text": lots[1],
            "lots_ok": lots[0] == "🟢",
            "r2": r2, "hit": hit, "signal_ok": signal_ok, "n": len(rows),
            "cot_week": rows["valuedate"].iloc[-1]}


def validity_caption(ticker: str, v: dict | None) -> str:
    """One-line validity summary for a product tab."""
    note = VALIDATION_NOTES.get(ticker, "")
    if v is None:
        return f"{ticker}: model validity n/a (k.parquet missing or < {VALIDITY_WEEKS // 2} COT weeks). {note}"
    signal = "signal OK" if v["signal_ok"] else "⚠️ signal weak"
    return (f"{v['lots_icon']} **{ticker}: {signal}** (R² 2y {v['r2']:.2f}, hit {v['hit']:.0%}), "
            f"**{v['lots_text']}** ({v['n']}w pred R² {v['lots_r2']:.2f}, last {RECENT_WEEKS}w "
            f"{v['recent_r2']:.2f}, to COT week {v['cot_week']:%d-%m-%Y}). {note}")


def _with_k(frame: pd.DataFrame, k: pd.DataFrame | None) -> pd.DataFrame:
    """Add K and oi known on each date (NaN when k.parquet is missing or before the first K)."""
    if k is None or k["K"].notna().sum() == 0:
        out = frame.copy()
        out["K"], out["oi"], out["cot_week"] = np.nan, np.nan, pd.NaT
        return out
    k_str = k.copy()
    for column in ("valuedate", "release_date"):
        k_str[column] = k_str[column].dt.strftime("%d-%m-%Y")
    return attach_k(frame, k_str, date_col="valuedate")


def _in_unit(values: pd.Series, frame: pd.DataFrame, unit: str) -> pd.Series:
    """Convert a pos-unit column to the chosen unit using the frame's K and oi columns."""
    if unit == "lots":
        return values * frame["K"]
    if unit == "% OI":
        return 100.0 * values * frame["K"] / frame["oi"]
    return values


def _fmt_unit(value, unit: str) -> str:
    if value is None or pd.isna(value):
        return "—"
    if unit == "lots":
        return f"{value:,.0f}"
    if unit == "% OI":
        return f"{value:+.2f}%"
    return f"{value:+.3f}"


# ---------------------------------------------------------------------------
# Pure transforms
# ---------------------------------------------------------------------------

def crowded_runs(ix: pd.DataFrame, level: float = CROWDED) -> list[tuple]:
    """Contiguous runs with |index| ≥ level: [(start, end, +1/-1), ...]."""
    side = np.where(ix["index"] >= level, 1, np.where(ix["index"] <= -level, -1, 0))
    runs, start = [], None
    dates = ix["valuedate"].to_numpy()
    for i, s in enumerate(side):
        if start is not None and s != side[start]:
            runs.append((dates[start], dates[i - 1], int(side[start])))
            start = None
        if start is None and s != 0:
            start = i
    if start is not None:
        runs.append((dates[start], dates[-1], int(side[start])))
    return runs


def days_since_crowded(ix: pd.DataFrame, asof, level: float = CROWDED) -> int | None:
    """Trading days since |index| was last ≥ level (0 = crowded today), None if never."""
    hist = ix.loc[ix["valuedate"] <= asof].reset_index(drop=True)
    hit = np.flatnonzero(hist["index"].abs().to_numpy() >= level)
    return None if len(hit) == 0 else int(len(hist) - 1 - hit[-1])


def crowded_counts(ix: pd.DataFrame, start, asof, level: float = CROWDED) -> dict:
    """Episodes (entries) and days at ≥ +level / ≤ −level between start (None = all) and asof.

    A run already in progress at `start` counts as one episode.
    """
    win = ix.loc[ix["valuedate"] <= asof]
    if start is not None:
        win = win.loc[win["valuedate"] >= start]
    runs = crowded_runs(win, level)
    return {
        "long_ep": sum(1 for *_, side in runs if side > 0),
        "short_ep": sum(1 for *_, side in runs if side < 0),
        "long_days": int((win["index"] >= level).sum()),
        "short_days": int((win["index"] <= -level).sum()),
        "days": len(win),
    }


def crossings(ladder_day: pd.DataFrame, column: str, level: float) -> list[tuple[float, float]]:
    """Prices (and k) where `column` crosses `level` across the ladder rungs (linear interp)."""
    lad = ladder_day.sort_values("k")
    y = lad[column].to_numpy() - level
    px, ks = lad["px_scen"].to_numpy(), lad["k"].to_numpy()
    out = []
    for i in range(len(y) - 1):
        if np.isnan(y[i]) or np.isnan(y[i + 1]) or y[i] == y[i + 1]:
            continue
        if y[i] == 0 or y[i] * y[i + 1] < 0:
            w = y[i] / (y[i] - y[i + 1])
            out.append((px[i] + w * (px[i + 1] - px[i]), ks[i] + w * (ks[i + 1] - ks[i])))
    return out


def trigger_levels(ladder_day: pd.DataFrame, pos_today: float) -> pd.DataFrame:
    """Viz A: price levels where CTA behaviour changes, within the ±3σ ladder."""
    rows = []
    checks = [
        ("Pivot: CTA flow = 0 (buy above / sell below)", "dpos", 0.0),
        ("Flip: CTA book changes sign", "pos_scen", 0.0),
        (f"Index crosses +{CROWDED} (crowded long)", "index_scen", CROWDED),
        (f"Index crosses −{CROWDED} (crowded short)", "index_scen", -CROWDED),
    ]
    for label, column, level in checks:
        hits = crossings(ladder_day, column, level)
        if not hits:
            rows.append({"level": label, "price": np.nan, "move (σ)": np.nan, "note": "outside ±3σ"})
        for price, k in hits:
            rows.append({"level": label, "price": price, "move (σ)": k, "note": ""})
    if pos_today == 0:
        rows.append({"level": "pos today is 0", "price": np.nan, "move (σ)": np.nan, "note": ""})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------

def _chart_trend(ix, sma20, sma50, rsi, macd, title, uom, asof):
    """Price + SMAs (crowded shading) / CTA index / RSI14 / MACD on one date axis."""
    fig = make_subplots(
        rows=4, cols=1, shared_xaxes=True, vertical_spacing=0.03,
        row_heights=[0.42, 0.2, 0.16, 0.22],
        subplot_titles=("radj M1 + SMA20/50 (shaded: |index| ≥ 80)", "CTA index (± 80 = crowded)", "RSI14", "MACD 12/26/9"),
    )
    fig.add_trace(go.Scatter(x=ix["valuedate"], y=ix["px"], name="radj M1", line=dict(color="#1f77b4")), 1, 1)
    for data, name, dash in ((sma20, "SMA20", "dash"), (sma50, "SMA50", "dot")):
        if not data.empty:
            fig.add_trace(go.Scatter(x=data["valuedate"], y=data["value"], name=name,
                                     line=dict(dash=dash, width=1.2)), 1, 1)
    for start, end, side in crowded_runs(ix):
        fig.add_vrect(x0=start, x1=end, fillcolor=LONG_FILL if side > 0 else SHORT_FILL,
                      line_width=0, layer="below", row=1, col=1)

    fig.add_trace(go.Scatter(x=ix["valuedate"], y=ix["index"], name="CTA index",
                             line=dict(color="#ABF237", width=1.3)), 2, 1)
    for level, color in ((CROWDED, GREEN), (-CROWDED, RED), (0, GREY)):
        fig.add_hline(y=level, line_dash="dash", line_color=color, line_width=1, row=2, col=1)

    if not rsi.empty:
        fig.add_trace(go.Scatter(x=rsi["valuedate"], y=rsi["value"], name="RSI14",
                                 line=dict(color="#8c564b", width=1.2)), 3, 1)
        for level in (30, 70):
            fig.add_hline(y=level, line_dash="dash", line_color=GREY, line_width=1, row=3, col=1)

    hist, line, signal = macd
    if not hist.empty:
        fig.add_trace(go.Bar(x=hist["valuedate"], y=hist["value"], name="MACD hist",
                             marker_color=np.where(hist["value"] >= 0, GREEN, RED)), 4, 1)
    if not line.empty:
        fig.add_trace(go.Scatter(x=line["valuedate"], y=line["value"], name="MACD",
                                 line=dict(color="#1f77b4", width=1.2)), 4, 1)
    if not signal.empty:
        fig.add_trace(go.Scatter(x=signal["valuedate"], y=signal["value"], name="Signal",
                                 line=dict(color="#ff7f0e", width=1.2)), 4, 1)

    fig.add_vline(x=asof, line_dash="dot", line_color=GREY, row="all", col=1)
    fig.update_yaxes(title_text=uom, row=1, col=1)
    fig.update_yaxes(range=_index_range(ix["index"]), row=2, col=1)
    fig.update_yaxes(range=[0, 100], row=3, col=1)
    fig.update_layout(title=title, height=920, hovermode="x unified", bargap=0,
                      margin=dict(b=90),
                      legend=dict(orientation="h", yanchor="top", y=-0.04, x=0))
    st.plotly_chart(fig, width="stretch")


def _chart_ladder(lad, unit, px_today, px_next, title, uom):
    """Flow per scenario price (bars) and the index the scenario would print (line, right axis)."""
    flow = lad["flow"]
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(go.Bar(
        x=lad["px_scen"], y=flow, name=f"CTA flow ({unit})",
        marker_color=np.where(flow >= 0, GREEN, RED),
        customdata=np.c_[lad["k"], lad["dpos_pct"], lad["index_scen"]],
        hovertemplate=("px %{x:.2f} (k %{customdata[0]:+.1f}σ)<br>flow %{y:,.3f}"
                       "<br>Δpos %{customdata[1]:+.1f}%<br>index %{customdata[2]:.0f}<extra></extra>"),
    ), secondary_y=False)
    fig.add_trace(go.Scatter(x=lad["px_scen"], y=lad["index_scen"], name="index if settle = px",
                             mode="lines+markers", line=dict(color="#7B89F1", width=1)), secondary_y=True)
    fig.add_vline(x=px_today, line_dash="dash", line_color=GREY,
                  annotation_text=f"today {px_today:.2f}", annotation_position="top left")
    if px_next is not None:
        fig.add_vline(x=px_next, line_dash="dot", line_color="#9467bd",
                      annotation_text=f"next settle {px_next:.2f}", annotation_position="top right")
    fig.update_yaxes(title_text=f"flow ({unit})", secondary_y=False)
    idx = lad["index_scen"].dropna()
    pad = max(3.0, 0.15 * (idx.max() - idx.min())) if len(idx) else 5.0
    fig.update_yaxes(title_text="index", secondary_y=True, showgrid=False,
                     range=[idx.min() - pad, idx.max() + pad] if len(idx) else None)
    fig.update_xaxes(title_text=f"tomorrow's settle ({uom})")
    fig.update_layout(title=title, height=430, hovermode="x unified",
                      legend=dict(orientation="h", y=1.1, x=0))
    st.plotly_chart(fig, width="stretch")


def _chart_components(ix, asof):
    """Viz B: which trend speed drives the book (s_L in −1…+1) and the blend S."""
    fig = go.Figure()
    lbs = [c[2:] for c in ix.columns if c.startswith("s_")]
    for lb, color in zip(lbs, LB_COLORS):
        fig.add_trace(go.Scatter(x=ix["valuedate"], y=ix[f"s_{lb}"], name=f"s_{lb}",
                                 line=dict(color=color, width=1.1)))
    fig.add_trace(go.Scatter(x=ix["valuedate"], y=ix["S"], name="S (blend)",
                             line=dict(color="#F66161", width=2)))
    fig.add_hline(y=0, line_color=GREY, line_width=1)
    fig.add_vline(x=asof, line_dash="dot", line_color=GREY)
    fig.update_layout(title="Trend speeds: s_L = tanh(t_L / 2)", height=380, hovermode="x unified",
                      yaxis=dict(range=[-1.05, 1.05]), legend=dict(orientation="h", y=-0.15))
    st.plotly_chart(fig, width="stretch")


def _chart_vol(ix, uom, asof):
    """Viz C: sizing vol vs floor. vol_used above vol = floor binding (2x leverage cap)."""
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=ix["valuedate"], y=ix["vol"], name="vol60 (lag 1)",
                             line=dict(color="#1f77b4", width=1.2)))
    fig.add_trace(go.Scatter(x=ix["valuedate"], y=ix["vol_floor"], name="floor (½ × 252d median)",
                             line=dict(color=RED, dash="dash", width=1)))
    fig.add_trace(go.Scatter(x=ix["valuedate"], y=ix["vol_used"], name="vol_used",
                             line=dict(color="#9E8B8B", width=1.8)))
    fig.add_vline(x=asof, line_dash="dot", line_color=GREY)
    fig.update_layout(title="Sizing vol: rising vol = CTAs cut size without a view change",
                      height=380, hovermode="x unified", yaxis_title=f"{uom} / day",
                      legend=dict(orientation="h", y=-0.15))
    st.plotly_chart(fig, width="stretch")


def _chart_vs_cot(k, unit, title):
    """Viz D: COT managed money vs model book (same unit), rolling fit quality and K below."""
    pct = unit == "% OI"
    mm = k["mm_net_pct_oi"] if pct else k["mm_net"]
    model = k["pos_pct_oi"] if pct else k["pos_lots"]
    label = "% of OI" if pct else "lots"
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, vertical_spacing=0.05,
                        row_heights=[0.5, 0.25, 0.25],
                        subplot_titles=(f"Managed money net vs model CTA book ({label})",
                                        "Rolling R² of weekly changes", "K (contracts per unit pos)"))
    fig.add_trace(go.Scatter(x=k["valuedate"], y=mm, name="COT managed money net",
                             line=dict(color=GREY, width=1.5)), 1, 1)
    fig.add_trace(go.Scatter(x=k["valuedate"], y=model, name="model: pos × K",
                             line=dict(color="#1f77b4", width=1.5)), 1, 1)
    fig.add_trace(go.Scatter(x=k["valuedate"], y=k["r2"], name="R² 2y (used)",
                             line=dict(color="#68D448", width=1.5)), 2, 1)
    fig.add_trace(go.Scatter(x=k["valuedate"], y=k["r2_52"], name="R² 1y (diag)",
                             line=dict(color="#bbbbbb", width=1)), 2, 1)
    fig.add_trace(go.Scatter(x=k["valuedate"], y=k["K"], name="K 2y (used)",
                             line=dict(color="#68D448", width=1.5)), 3, 1)
    fig.add_trace(go.Scatter(x=k["valuedate"], y=k["K_52"], name="K 1y (diag)",
                             line=dict(color="#bbbbbb", width=1)), 3, 1)
    fig.add_hline(y=0, line_color=GREY, line_width=1, row=1, col=1)
    fig.update_yaxes(range=[0, 1], row=2, col=1)
    fig.update_layout(title=title, height=740, hovermode="x unified", margin=dict(b=90),
                      legend=dict(orientation="h", yanchor="top", y=-0.06, x=0))
    st.plotly_chart(fig, width="stretch")


def _chart_share_oi(view, k, title, asof, color="#1f77b4"):
    """Viz E: model CTA book as % of COT open interest (daily, K and OI known that day),
    with COT managed money net % OI (weekly) as reference. Positive = net long."""
    share = 100.0 * view["pos"] * view["K"] / view["oi"]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=view["valuedate"], y=share.clip(lower=0), fill="tozeroy", mode="none",
                             fillcolor=LONG_FILL, showlegend=False, hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=view["valuedate"], y=share.clip(upper=0), fill="tozeroy", mode="none",
                             fillcolor=SHORT_FILL, showlegend=False, hoverinfo="skip"))
    fig.add_trace(go.Scatter(x=view["valuedate"], y=share, name="model CTA book (% OI)",
                             line=dict(color=color, width=1.5)))
    if k is not None and not k.empty:
        fig.add_trace(go.Scatter(x=k["valuedate"], y=k["mm_net_pct_oi"], name="COT managed money net (% OI)",
                                 line=dict(color=GREY, width=1.2, dash="dot")))
    fig.add_hline(y=0, line_color=GREY, line_width=1)
    fig.add_vline(x=asof, line_dash="dot", line_color=GREY, line_width=1)
    fig.update_layout(title=title, height=360, hovermode="x unified", yaxis_title="% of open interest",
                      legend=dict(orientation="h", y=1.12, x=0))
    st.plotly_chart(fig, width="stretch")


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def render_cta_controls() -> tuple[str, str | None, str]:
    """Page-level price tree, combo and index definition. Returns (source, combo, index_kind)."""
    source_col, combo_col, index_col = st.columns([1, 1, 1])
    with index_col:
        kind = st.radio("Index", list(INDEX_KINDS), index=0, horizontal=True, key="cta_index_kind",
                        help="p97: pos as % of the 97th percentile of |pos| over 1y (size, uncapped). "
                             "rank: percentile of |pos| over 1y (−100…+100). Crowded = ±80 for both.")
    with source_col:
        source = st.radio("Price tree", SOURCES, index=0, horizontal=True, key="cta_source",
                          help="live = Barchart 2014 to 18-12-2026 + finzdata after, M1-M18. "
                               "eia_historical = legacy EIA M1-M4, ends 05-04-2024, kept for comparison until retired.")
    combos = sorted(set().union(*(list_cta_combos(source, t) for t, _ in CTA_TICKERS)))
    if not combos:
        st.info(f"No CTA outputs under data/models/cta/{source}/ yet. "
                f"Run `python -m runners.run_models` with source: {source} in config/models.yaml.")
        return source, None, kind
    default = _default_combo()
    with combo_col:
        combo = st.selectbox("Model combo", combos,
                             index=combos.index(default) if default in combos else 0, key="cta_combo")
    return source, combo, kind


def render_cta_cross_section(source: str, combo: str, kind: str = "rank"):
    """Viz E: CTA index of the whole complex on one chart."""
    st.header("Complex overview")
    frames = {t: _with_index(_try_load(source, t, combo, "index"), kind) for t, _ in CTA_TICKERS}
    frames = {t: f for t, f in frames.items() if f is not None and not f.empty}
    if not frames:
        st.info("No CTA index for this source/combo.")
        return
    latest = max(f["valuedate"].max() for f in frames.values())
    selected_range = st.radio("Data range", RANGE_OPTIONS, index=3, horizontal=True, key="cta_cross_range")
    start = get_range_start(latest, selected_range)

    cols = st.columns(len(CTA_TICKERS))
    for col, (ticker, name) in zip(cols, CTA_TICKERS):
        f = frames.get(ticker)
        with col:
            if f is None:
                st.metric(f"{name} index", "—")
                continue
            last = f.iloc[-1]
            prev = f.iloc[-6] if len(f) > 5 else f.iloc[0]
            st.metric(f"{name} index ({last['valuedate']:%d-%m-%Y})", f"{last['index']:+.0f}",
                      delta=f"{last['index'] - prev['index']:+.0f} vs 5d ago")

    fig = go.Figure()
    for ticker, name in CTA_TICKERS:
        f = frames.get(ticker)
        if f is None:
            continue
        f = f if start is None else f[f["valuedate"] >= start]
        fig.add_trace(go.Scatter(x=f["valuedate"], y=f["index"], name=name,
                                 line=dict(color=TICKER_COLORS[ticker], width=1.4)))
    for level, color in ((CROWDED, GREEN), (-CROWDED, RED), (0, GREY)):
        fig.add_hline(y=level, line_dash="dash", line_color=color, line_width=1)
    shown = pd.concat([f["index"] for f in frames.values()])
    fig.update_layout(title=f"CTA {kind} index: " + " vs ".join(n for _, n in CTA_TICKERS),
                      height=360, hovermode="x unified",
                      yaxis=dict(range=_index_range(shown)), legend=dict(orientation="h", y=1.12, x=0))
    st.plotly_chart(fig, width="stretch")


def render_cta_section(ticker: str, product_name: str, source: str, combo: str, kind: str = "rank"):
    """One product tab: KPIs, trend chart, ladder + trigger levels, speeds, vol, model vs COT."""
    ix = _with_index(_try_load(source, ticker, combo, "index"), kind)
    if ix is None or ix.empty:
        st.info(f"No CTA {kind} index for {ticker} ({source}, {combo}): re-run `python -m models.cta`.")
        return
    ladder = _with_index(_try_load(source, ticker, combo, "ladder"), kind)
    k = _try_load(source, ticker, combo, "k")
    uom = _price_uom(ticker, source)
    ix = _with_k(ix, k)

    # ---- controls -----------------------------------------------------------
    first, last = ix["valuedate"].min(), ix["valuedate"].max()
    range_col, date_col, unit_col = st.columns([2, 1, 1])
    with range_col:
        selected_range = st.radio("Data range", RANGE_OPTIONS, index=3, horizontal=True,
                                  key=f"{ticker}_cta_range")
    with date_col:
        picked = st.date_input("As of", value=last.date(), min_value=first.date(), max_value=last.date(),
                               format="DD-MM-YYYY", key=f"{ticker}_cta_asof")
    with unit_col:
        unit = st.radio("Unit", UNITS, index=1, horizontal=True, key=f"{ticker}_cta_unit",
                        help="lots = pos × K (rolling 2y COT fit known that day); % OI = lots / COT open interest")

    asof = ix.loc[ix["valuedate"] <= pd.Timestamp(picked), "valuedate"].max()
    row = ix.loc[ix["valuedate"] == asof].iloc[0]
    pos_i = ix.index[ix["valuedate"] == asof][0]
    if unit != "pos" and pd.isna(row["K"]):
        st.caption(f"No K on {asof:%d-%m-%Y} (first K needs 52 COT weeks, or k.parquet is missing): "
                   "showing pos units.")
        unit = "pos"
    if asof != pd.Timestamp(picked):
        st.caption(f"{picked:%d-%m-%Y} is not a trading day: using {asof:%d-%m-%Y}.")

    # ---- KPIs (2 rows × 4) ------------------------------------------------------
    start = get_range_start(last, selected_range)
    prev1 = ix.iloc[pos_i - 1] if pos_i >= 1 else row
    prev5 = ix.iloc[pos_i - 5] if pos_i >= 5 else ix.iloc[0]
    since = days_since_crowded(ix, asof)
    pos_unit = _in_unit(ix.loc[[pos_i], "pos"], ix.loc[[pos_i]], unit).iloc[0]
    floor_binding = row["vol"] < row["vol_floor"]
    counts = crowded_counts(ix, get_range_start(asof, selected_range), asof)   # range ending at as-of
    pivots = []
    if ladder is not None:
        pivots = crossings(ladder[ladder["valuedate"] == asof], "dpos", 0.0)

    r1 = st.columns(4)
    r1[0].metric(f"CTA index ({kind})", f"{row['index']:+.0f}", delta=f"{row['index'] - prev1['index']:+.0f} 1d")
    r1[1].metric("Index Δ 5d", f"{row['index'] - prev5['index']:+.0f}")
    r1[2].metric("Sizing vol", f"{row['vol_used']:.3f}",
                 delta="floor binding" if floor_binding else "above floor", delta_color="off")
    if pivots:
        price, k_sig = pivots[0]
        r1[3].metric("Pivot (CTA flow = 0)", f"{price:.2f}", delta=f"{k_sig:+.2f}σ vs today", delta_color="off",
                     help="Tomorrow's settle where the model CTA neither buys nor sells: above = buy, below = sell.")
    else:
        r1[3].metric("Pivot (CTA flow = 0)", "outside ±3σ")

    r2 = st.columns(4)
    r2[0].metric(f"Crowded episodes ({selected_range})", f"↑ {counts['long_ep']} · ↓ {counts['short_ep']}",
                 help=(f"Entries into index ≥ +{CROWDED} (↑) / ≤ −{CROWDED} (↓) over the data range ending at the "
                       f"as-of date; a run in progress at the range start counts once. Days crowded: "
                       f"↑ {counts['long_days']}d · ↓ {counts['short_days']}d of {counts['days']}d."))
    r2[1].metric(f"CTA book ({unit})", _fmt_unit(pos_unit, unit),
                 delta=f"{100 * (row['pos'] / prev1['pos'] - 1):+.0f}% 1d" if prev1["pos"] else None)
    r2[2].metric("Trend blend S", f"{row['S']:+.2f}", help="−1…+1, equal-weight 20/60/125/250d")
    r2[3].metric(f"Days since |index| ≥ {CROWDED}", "—" if since is None else f"{since}")
    if not pd.isna(row["K"]):
        st.caption(f"K = {row['K']:,.0f} contracts per unit pos (COT week {row['cot_week']:%d-%m-%Y}), "
                   f"OI = {row['oi']:,.0f}.")
    validity = model_validity(k, asof)
    caption = validity_caption(ticker, validity)
    if validity is not None and not validity["lots_ok"] and unit != "pos":
        st.warning(caption + f" Treat the {unit} figures as indicative.")
    else:
        st.info(caption)

    # ---- trend chart --------------------------------------------------------
    view = ix if start is None else ix[ix["valuedate"] >= start]

    def cut(data):
        return data if start is None else data[data["valuedate"] >= start]

    macd = tuple(cut(_m1(ticker, source, "macd", "macd12_26_9", c)) for c in ("histogram", "macd", "signal"))
    _chart_trend(view, cut(_m1(ticker, source, "sma", "sma20")), cut(_m1(ticker, source, "sma", "sma50")),
                 cut(_m1(ticker, source, "rsi", "rsi14")), macd,
                 f"{product_name}: price, CTA index and technicals", uom, asof)

    # ---- ladder + trigger levels (A) ----------------------------------------
    st.subheader(f"CTA ladder: flow if tomorrow settles at X (as of {asof:%d-%m-%Y})")
    if ladder is None:
        st.info("No ladder file for this combo.")
    else:
        lad = ladder[ladder["valuedate"] == asof].copy()
        lad = _with_k(lad, k)
        lad["flow"] = _in_unit(lad["dpos"], lad, unit)
        nxt = ix.loc[ix["valuedate"] > asof, "px"]
        px_next = float(nxt.iloc[0]) if len(nxt) else None
        _chart_ladder(lad, unit, row["px"], px_next,
                      f"{product_name}: 1-day CTA ladder ({unit})", uom)

        left, right = st.columns([1, 1])
        with left:
            st.markdown("**Trigger levels (A)**")
            trig = trigger_levels(lad, row["pos"])
            st.dataframe(trig, hide_index=True, width="stretch",
                         column_config={"price": st.column_config.NumberColumn(format="%.2f"),
                                        "move (σ)": st.column_config.NumberColumn(format="%+.2f")})
            if px_next is not None:
                realised = ix.loc[ix["valuedate"] > asof].iloc[0]
                st.caption(f"Realised next day {realised['valuedate']:%d-%m-%Y}: settle {px_next:.2f} "
                           f"({(px_next - row['px']) / row['sigma60']:+.2f}σ), index {realised['index']:+.0f}, "
                           f"Δpos {100 * (realised['pos'] / row['pos'] - 1):+.0f}%.")
        with right:
            st.markdown("**Ladder rungs**")
            table = lad[["k", "px_scen", "px_chg", "flow", "dpos_pct", "index_scen"]].rename(
                columns={"flow": f"flow ({unit})", "dpos_pct": "Δpos %", "index_scen": "index"})
            st.dataframe(table, hide_index=True, width="stretch", height=300,
                         column_config={
                             "k": st.column_config.NumberColumn("k (σ)", format="%+.1f"),
                             "px_scen": st.column_config.NumberColumn("price", format="%.2f"),
                             "px_chg": st.column_config.NumberColumn("chg", format="%+.2f"),
                             f"flow ({unit})": st.column_config.NumberColumn(
                                 format="%,.0f" if unit == "lots" else "%+.3f"),
                             "Δpos %": st.column_config.NumberColumn(format="%+.1f"),
                             "index": st.column_config.NumberColumn(format="%+.0f"),
                         })

    # ---- B + C ---------------------------------------------------------------
    b_col, c_col = st.columns(2)
    with b_col:
        _chart_components(view, asof)
    with c_col:
        _chart_vol(view, uom, asof)

    # ---- D --------------------------------------------------------------------
    st.subheader("Model vs COT managed money (D)")
    if k is None or k["K"].notna().sum() == 0:
        st.info("No k.parquet yet: run `python -m runners.run_models` (stage cta_k).")
        return
    kv = k.dropna(subset=["K"])
    kv = kv if start is None else kv[kv["valuedate"] >= start]
    _chart_vs_cot(kv, "% OI" if unit == "% OI" else "lots",
                  f"{product_name}: levels differ by the non-trend part of MM; weekly changes should co-move")

    # ---- E --------------------------------------------------------------------
    st.subheader("CTA share of open interest (E)")
    last_share = 100.0 * row["pos"] * row["K"] / row["oi"] if not pd.isna(row["K"]) else np.nan
    mm_row = k[k["release_date"] <= asof].dropna(subset=["mm_net_pct_oi"]).tail(1)
    now = f"{asof:%d-%m-%Y}: model CTA book {last_share:+.1f}% of OI" if not pd.isna(last_share) else ""
    if not mm_row.empty:
        now += f", managed money net {mm_row['mm_net_pct_oi'].iloc[0]:+.1f}% (COT week {mm_row['valuedate'].iloc[0]:%d-%m-%Y})"
    st.caption((now + ". " if now else "")
               + "Model line = trend-following slice estimated from pos × K (K = 104w rolling, last week's). "
               "Dotted = all managed money (CFTC/ICE COT). The gap is non-trend MM."
               + ("" if validity is None or validity["lots_ok"] else " Lots/% OI indicative only (see badge)."))
    _chart_share_oi(view.dropna(subset=["K", "oi"]), kv,
                    f"{product_name}: CTA book vs managed money, % of COT open interest", asof,
                    color=TICKER_COLORS.get(ticker, "#1f77b4"))
