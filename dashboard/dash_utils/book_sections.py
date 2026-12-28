"""Risk section: book risk metrics (single day + history) and book performance.

Reads the outputs of strategies/book.py under data/sst/<source>/_book/<book>/<variant>/:
    daily         one row per day: PnL, ex-ante / realised VaR95, utilisation, control action
    book_risk     positions carried into t+1 at close t, with standalone and component VaR
    exposure      lots carried into t+1 per contract (a pair has one row per leg)
    trades        one row per book trade (entry, exit, lots, trimmed lots, net PnL)
    positions     per line / contract / day PnL rows (used for attribution)
    weights       per line / day risk budget (inverse vol, water-filled, capped)
    report        IS / OOS / ALL summary
    risk_contrib  per line PnL and risk share

Timing (same as book.py): the row of day t in book_risk / daily.var95_exante is the risk
carried overnight into t+1. daily.net_pnl of t is what the book earned on t, and
var_breach(t) = net_pnl(t) < -var95_exante(t-1).
Tail columns (es975_exante, es975_long, stress_worst, es_breach) are monitoring only: the book
never sizes or trims on them. Older folders without them just skip the tail panels.

Every tab is one book/variant folder that has a daily.parquet. Nothing here writes to data/.
"""

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.colors import qualitative
from plotly.subplots import make_subplots

from backtest.io import load_px, load_strategies_config
from utils.paths import DEFAULT_SOURCE, get_data_root


SOURCE = DEFAULT_SOURCE                  # live
TABLES = ("daily", "book_risk", "exposure", "trades", "positions", "weights", "report", "risk_contrib")
BBL_PER_LOT = 1000.0                     # CL, HO, RB and the cracks are all 1000 bbl contracts
HISTORY_RANGES = {"3M": 3, "6M": 6, "YTD": None, "1Y": 12, "3Y": 36, "5Y": 60, "MAX": None}   # months back
JUMP_KEY = "risk_jump"                   # {"label": ..., "date": date} set by the Books page
ZONE_COLORS = {"normal": "#2ca02c", "scaled": "#ff7f0e", "trimmed": "#d62728", "stress": "#e0a3ff"}
# Dark dashboard background: no black or grey in the charts.
PALETTE = [c for c in qualitative.D3 + qualitative.Set2 if c not in ("#7F7F7F", "rgb(179,179,179)")]
LINE_COLOR = "white"                     # selected date and reference lines


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _book_root(source: str = SOURCE) -> Path:
    return get_data_root() / "sst" / source / "_book"


def list_books(source: str = SOURCE) -> list[str]:
    """Labels 'book/variant' (or 'book') of every folder holding a daily.parquet."""
    root = _book_root(source)
    if not root.exists():
        return []
    return sorted(p.parent.relative_to(root).as_posix() for p in root.rglob("daily.parquet"))


@st.cache_data(show_spinner=False)
def _read(path_str: str, mtime: float) -> pd.DataFrame:
    """Read a book parquet and parse its date columns (cached on mtime)."""
    data = pd.read_parquet(path_str)
    for column in ("valuedate", "entry_date", "exit_date"):
        if column in data.columns:
            data[column] = pd.to_datetime(data[column], format="%d-%m-%Y")
    return data


def _load(label: str, table: str, source: str = SOURCE) -> pd.DataFrame:
    path = _book_root(source) / label / f"{table}.parquet"
    if not path.exists():
        return pd.DataFrame()
    return _read(str(path), path.stat().st_mtime)


def _tables(label: str, source: str = SOURCE) -> dict[str, pd.DataFrame]:
    out = {name: _load(label, name, source) for name in TABLES}
    if not out["daily"].empty:
        out["daily"] = out["daily"][out["daily"]["n_lines"] > 0].sort_values("valuedate").reset_index(drop=True)
    return out


@st.cache_data(show_spinner=False)
def _contract_sizes() -> dict:
    return dict(load_strategies_config()["global"]["contract_size"])


@st.cache_data(show_spinner=False)
def _is_end() -> pd.Timestamp:
    return pd.to_datetime(load_strategies_config()["global"]["sample_split"]["is_end"], format="%d-%m-%Y")


@st.cache_data(show_spinner=False)
def _fixed_px(ticker: str, source: str = SOURCE, dataset: str = "outright") -> pd.DataFrame:
    """Fixed (unadjusted) settle per date / mseries, for notional."""
    try:
        px = load_px(ticker, source, "fixed", dataset)
    except FileNotFoundError:
        return pd.DataFrame(columns=["valuedate", "mseries", "px"])
    return px.rename(columns={"value": "px"})[["_date", "mseries", "px"]].rename(columns={"_date": "valuedate"})


@st.cache_data(show_spinner=False)
def _contract_px(ticker: str, source: str = SOURCE) -> pd.DataFrame:
    """Fixed settle per date / contract month (matkey)."""
    px = load_px(ticker, source, "fixed", "outright").drop_duplicates(["_date", "matkey"])
    return px[["_date", "matkey", "value"]].rename(columns={"_date": "valuedate", "value": "px"}).assign(ticker=ticker)


def _enrich_exposure(exposure: pd.DataFrame, source: str = SOURCE) -> pd.DataFrame:
    """Add price, barrels and $ notional to the exposure rows (one row per line and contract month).

    Example: pair long 12 B / short 9 RB -> two rows, +12,000 and -9,000 bbl.
    CL M1-M12 short 29 -> -29 lots 022027 and +29 lots 012028, 0 bbl in total.
    """
    if exposure.empty or "matkey" not in exposure.columns:       # older book outputs: re-run the book
        return pd.DataFrame()
    px = pd.concat([_contract_px(t, source) for t in exposure["ticker"].unique()], ignore_index=True)
    # last settle known: the book also runs on Brent-only days (US holidays)
    out = pd.merge_asof(exposure.reset_index().sort_values("valuedate", kind="stable"), px.sort_values("valuedate"),
                        on="valuedate", by=["ticker", "matkey"], tolerance=pd.Timedelta(days=5))
    out = out.sort_values("index").set_index("index").rename_axis(None)
    out["bbl"] = out["lots"] * BBL_PER_LOT
    out["notional"] = out["lots"] * out["ticker"].map(_contract_sizes()).astype(float) * out["px"]
    return out


def _use_exposure(risk: pd.DataFrame, expo: pd.DataFrame) -> pd.DataFrame:
    """Contract months, lots, price, bbl and notional of each risk row, from its exposure rows.

    Example: ticker B/(RB) -> contract "032027 / 022027", lots "+54 / -42", price empty (two products).
    CL M1-M12 short 29     -> contract "022027 / 012028", lots "-29 / +29", price = near - far.
    """
    if risk.empty or expo.empty:
        return risk
    keys = ["valuedate", "line", "trade_id"]
    e = expo.assign(lots_txt=expo["lots"].map("{:+d}".format), unit_txt=expo["unit_lots"].map("{:+d}".format))
    g = e.groupby(keys, sort=False)
    legs = g.agg(n=("lots", "size"), n_tickers=("ticker", "nunique"), contract=("matkey", " / ".join),
                 lots_txt=("lots_txt", " / ".join), unit_txt=("unit_txt", " / ".join),
                 near=("px", "first"), far=("px", "last"), bbl=("bbl", "sum"),
                 notional=("notional", "sum")).reset_index()
    spread = legs["near"] - legs["far"]
    legs["px"] = legs["near"].where(legs["n"] == 1, spread.where(legs["n_tickers"] == 1))
    return (risk.drop(columns=["px", "bbl", "notional"])
            .merge(legs.drop(columns=["n", "n_tickers", "near", "far"]), on=keys, how="left"))


def _exposure_table(expo_day: pd.DataFrame) -> pd.DataFrame:
    """One row per ticker: lots in each contract month (by expiry), then the ticker totals.

    Example:  Ticker  022027  032027  012028  Net lots  Gross lots  Net bbl
              B            0     105       0       105         105  105,000
              CL         -30       0      30         0          60        0
              TOTAL      -30     105      30       105         165  105,000
    """
    lots = expo_day.pivot_table(index="ticker", columns="matkey", values="lots", aggfunc="sum", fill_value=0)
    lots = lots[sorted(lots.columns, key=lambda m: (m[2:], m[:2]))]
    g = expo_day.groupby("ticker")
    table = lots.assign(**{
        "Net lots": g["lots"].sum(), "Gross lots": g["lots"].agg(lambda s: s.abs().sum()), "Net bbl": g["bbl"].sum(),
        "Net notional $": g["notional"].sum(), "Component VaR $": g["var_component"].sum()})
    table.loc["TOTAL"] = table.sum()
    return table.rename_axis("Ticker").rename_axis(None, axis=1).reset_index()


def _enrich_risk(book_risk: pd.DataFrame, source: str = SOURCE) -> pd.DataFrame:
    """Add price, barrels, $ notional and days held to book_risk rows.

    Example: CL M2 short 110 lots at 38.50 -> bbl = -110 x 1000 = -110,000;
    notional = -110 x 1000 x 38.50 = -$4.24m. HO short 50 lots at 1.20 $/gal
    -> notional = -50 x 42000 x 1.20 = -$2.52m, bbl = -50,000.
    """
    if book_risk.empty:
        return book_risk
    sizes = _contract_sizes()
    px = pd.concat([_fixed_px(t, source).assign(ticker=t) for t in book_risk["ticker"].unique() if t in sizes],
                   ignore_index=True)
    out = book_risk.merge(px, on=["valuedate", "ticker", "mseries"], how="left")
    out["bbl"] = out["book_lots"] * BBL_PER_LOT
    out["notional"] = out["book_lots"] * out["ticker"].map(sizes).astype(float) * out["px"]
    out["days_held"] = (out["valuedate"] - out["entry_date"]).dt.days.clip(lower=0)
    out["diversif"] = out["var_standalone"] - out["var_component"]
    return out


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def _fmt_usd(value: float) -> str:
    if value is None or pd.isna(value):
        return "-"
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1e6:
        return f"{sign}${value / 1e6:,.2f}m"
    if value >= 1e3:
        return f"{sign}${value / 1e3:,.0f}k"
    return f"{sign}${value:,.0f}"


def _fmt_pct(value: float, digits: int = 0) -> str:
    return "-" if value is None or pd.isna(value) else f"{value * 100:.{digits}f}%"


def _line_colors(lines) -> dict:
    return {name: PALETTE[i % len(PALETTE)] for i, name in enumerate(sorted(lines))}


def _limit(daily: pd.DataFrame) -> float:
    """Book VaR limit implied by daily (var95_exante / risk_util); 1m fallback."""
    ok = daily[(daily["risk_util"] > 0) & daily["var95_exante"].gt(0)]
    return float((ok["var95_exante"] / ok["risk_util"]).median()) if not ok.empty else 1e6


def _pnl_color(value: float) -> str:
    """Cell colour for PnL tables (no matplotlib needed): green gain, red loss."""
    if value is None or pd.isna(value) or value == 0:
        return ""
    return "background-color: rgba(44,160,44,0.25)" if value > 0 else "background-color: rgba(214,39,40,0.25)"


def _drawdown(pnl: pd.Series) -> pd.Series:
    equity = pnl.cumsum()
    return equity - equity.cummax()


# ---------------------------------------------------------------------------
# Date picker (with prev / next and the jump coming from the Books page)
# ---------------------------------------------------------------------------

def _shift_date(key: str, dates: list, step: int) -> None:
    current = pd.Timestamp(st.session_state[key])
    idx = int(np.searchsorted(dates, current, side="right")) - 1
    idx = min(max(idx + step, 0), len(dates) - 1)
    st.session_state[key] = dates[idx].date()


def _date_picker(label: str, dates: pd.DatetimeIndex, default: pd.Timestamp | None = None) -> pd.Timestamp:
    key = f"rm_date_{label}"
    jump = st.session_state.get(JUMP_KEY)
    if jump and jump.get("label") == label:
        st.session_state[key] = jump["date"]
        st.session_state.pop(JUMP_KEY)
    if key not in st.session_state:
        st.session_state[key] = (default if default is not None else dates[-1]).date()

    c1, c2, c3 = st.columns([1, 4, 1], vertical_alignment="bottom")
    c1.button("◀ prev", key=f"{key}_prev", on_click=_shift_date, args=(key, dates, -1), width="stretch")
    c2.date_input("Close of", min_value=dates[0].date(), max_value=dates[-1].date(),
                  key=key, format="DD-MM-YYYY")
    c3.button("next ▶", key=f"{key}_next", on_click=_shift_date, args=(key, dates, 1), width="stretch")

    picked = pd.Timestamp(st.session_state[key])
    idx = int(np.searchsorted(dates, picked, side="right")) - 1
    day = dates[max(idx, 0)]
    if day != picked:
        st.caption(f"{picked:%d-%m-%Y} is not a book day: showing close of {day:%d-%m-%Y}.")
    return day


# ---------------------------------------------------------------------------
# Risk Metrics page
# ---------------------------------------------------------------------------

def _risk_kpis(daily: pd.DataFrame, day: pd.Timestamp, limit: float) -> None:
    row = daily.loc[daily["valuedate"] == day].iloc[0]
    prev = daily[daily["valuedate"] < day].tail(1)
    p = prev.iloc[0] if not prev.empty else None

    k = st.columns(6)
    k[0].metric("Ex-ante VaR95 (into t+1)", _fmt_usd(row["var95_exante"]),
                None if p is None else _fmt_usd(row["var95_exante"] - p["var95_exante"]), delta_color="inverse")
    k[1].metric("Risk utilisation", _fmt_pct(row["risk_util"], 1),
                None if p is None else f"{(row['risk_util'] - p['risk_util']) * 100:+.1f} pp", delta_color="inverse")
    k[2].metric("Realised VaR95 / util", _fmt_usd(row["var95_realised"]), _fmt_pct(row["realised_util"], 1),
                delta_color="off")
    k[3].metric("Day net PnL", _fmt_usd(row["net_pnl"]),
                f"VaR(t-1) {_fmt_usd(-p['var95_exante'])}" if p is not None else None, delta_color="off")
    k[4].metric("Cum PnL", _fmt_usd(row["cum_pnl"]))
    k[5].metric("Lines on / with budget", f"{int(row['n_on'])} / {int(row['n_lines'])}")

    zone = row["zone"]
    breach = " **VaR BREACH** (loss bigger than yesterday's VaR)." if row["var_breach"] else ""
    action = f" Action at settle t+1: {row['action']}." if row["action"] else ""
    scen = [s for s in (row.get("var_scen_date_1"), row.get("var_scen_date_2")) if isinstance(s, str) and s]
    scen_txt = f" VaR quantile sits between the scenarios of {' and '.join(scen)}." if scen else ""
    st.markdown(f":{'green' if zone == 'normal' else 'orange' if zone == 'scaled' else 'red'}[**Zone: {zone}**]"
                f" (limit {_fmt_usd(limit)}, act at 70%).{action}{breach}{scen_txt}")
    st.progress(float(min(max(row["risk_util"], 0.0), 1.0)),
                text=f"VaR used {_fmt_pct(row['risk_util'], 1)} of limit")
    if "es975_exante" in row.index:
        k = st.columns(5)
        var = row["var95_exante"]
        k[0].metric("ES97.5 (90d scen.)", _fmt_usd(row["es975_exante"]),
                    f"{row['es975_exante'] / var:.1f}x VaR" if var > 0 else None, delta_color="off")
        k[1].metric("ES97.5 (full history)", _fmt_usd(row["es975_long"]),
                    f"{row['es975_long'] / var:.1f}x VaR" if var > 0 else None, delta_color="off")
        k[2].metric("Worst stress day", _fmt_usd(row["stress_worst"]),
                    row["stress_name"] or None, delta_color="off")
        if "hist_worst" in row.index:
            k[3].metric("Worst past day", _fmt_usd(row["hist_worst"]), row["hist_worst_date"] or None, delta_color="off")
        k[4].metric("ES breach today", "YES" if row["es_breach"] else "no")
        st.caption("ES and stress days are monitoring only. Worst past day = today's positions on every past day, no stops: "
                   "books with a stress limit cut new entries on it (zone 'stress').")


def _positions_block(risk_day: pd.DataFrame, colors: dict, expo_day: pd.DataFrame, label: str) -> None:
    if risk_day.empty:
        st.info("Flat: no position carried overnight on this date.")
        return
    tot_var = risk_day["var_component"].sum()
    detailed = "lots_txt" in risk_day.columns
    is_pair = _is_pair(risk_day)
    view = risk_day.assign(
        strategy=risk_day["line"].str.split(" ").str[-1],
        side=_side_text(risk_day),
        contract=risk_day["contract"] if detailed else "M" + risk_day["mseries"].astype(str),
        lots_txt=risk_day["lots_txt"] if detailed else risk_day["book_lots"].astype(str),
        unit_txt=risk_day["unit_txt"] if detailed else risk_day["unit_lots"].astype(str),
        trimmed_txt=risk_day["trimmed_lots"].astype(str) + np.where(is_pair, "%", ""),
    ).sort_values("var_component", ascending=False)
    cols = {"strategy": "Strategy", "ticker": "Ticker", "contract": "Contract", "side": "Side", "lots_txt": "Book lots",
            "unit_txt": "Unit lots", "trimmed_txt": "Trimmed", "entry_date": "Entry",
            "days_held": "Days", "px": "Price", "notional": "Notional $", "budget_at_entry": "Budget $",
            "trade_pnl_to_date": "Trade PnL $", "var_standalone": "Standalone VaR $",
            "var_component": "Component VaR $", "var_share": "VaR share"}
    st.dataframe(
        view[list(cols)].rename(columns=cols), width="stretch", hide_index=True,
        column_config={
            "Entry": st.column_config.DateColumn(format="DD-MM-YYYY"),
            "Price": st.column_config.NumberColumn(format="%.4f"),
            **{c: st.column_config.NumberColumn(format="%,.0f") for c in
               ("Notional $", "Budget $", "Trade PnL $", "Standalone VaR $", "Component VaR $")},
            "VaR share": st.column_config.ProgressColumn(format="percent", min_value=-0.5, max_value=1.0),
        },
    )
    sa = risk_day["var_standalone"].sum()
    st.caption(f"Sum of standalone VaR {_fmt_usd(sa)} vs book VaR {_fmt_usd(tot_var)}: diversification "
               f"saves {_fmt_usd(sa - tot_var)} ({_fmt_pct((sa - tot_var) / sa if sa else np.nan)}). "
               "Component VaR sums exactly to book VaR; a negative component is a hedge.")

    st.markdown("**Net exposure: lots by ticker and contract month**")
    if expo_day is None or expo_day.empty:
        st.info("exposure table missing or old: re-run `python -m runners.run_book`.")
    else:
        table = _exposure_table(expo_day)
        st.dataframe(table, width="stretch", hide_index=True,
                     column_config={c: st.column_config.NumberColumn(format="%,.0f") for c in table.columns[1:]})
        st.caption("Net lots = longs minus shorts, gross lots = all contracts held. 1 lot = 1,000 bbl for every ticker "
                   "(HO/RB 42,000 gal). A calendar spread nets to 0 lots but still has curve risk.")

    bars = view.sort_values("var_component")
    fig = go.Figure()
    fig.add_bar(y=bars["line"], x=bars["var_standalone"], orientation="h", name="Standalone",
                marker_color="#aec7e8")
    fig.add_bar(y=bars["line"], x=bars["var_component"], orientation="h", name="Component",
                marker_color=[colors.get(n, "#1f77b4") for n in bars["line"]])
    fig.update_layout(barmode="group", height=360, title="VaR by line: standalone vs component",
                      margin=dict(l=10, r=10, t=40, b=10), xaxis_tickformat="$,.0f",
                      legend=dict(orientation="h", y=-0.15))
    st.plotly_chart(fig, width="stretch", key=f"rm_lines_{label}")     # one per tab: needs its own key


def _is_pair(rows: pd.DataFrame) -> pd.Series:
    """True for rows on two products, ticker like B/(RB)."""
    return rows["ticker"].str.contains("/", regex=False)


def _side_text(rows: pd.DataFrame) -> np.ndarray:
    return np.where(_is_pair(rows), "LONG/SHORT", np.where(rows["side"] > 0, "LONG", "SHORT"))


def _trade_events(trades: pd.DataFrame, day: pd.Timestamp) -> None:
    if trades.empty:
        return
    opened = trades[trades["entry_date"] == day]
    closed = trades[(trades["exit_date"] == day) & (trades["exit_reason"] != "END")]   # END = still open
    if opened.empty and closed.empty:
        st.caption("No entry or exit settled on this date.")
        return
    lots = "lots_entry" if "lots_entry" in trades.columns else "book_lots_entry"
    cols = ["line", "ticker", "side", "entry_date", "exit_date", lots, "trimmed_lots", "budget_at_entry",
            "days_held", "exit_reason", "net_pnl"]
    show = pd.concat([opened.assign(event="ENTRY"), closed.assign(event="EXIT")])[["event"] + cols]
    show["side"] = _side_text(show)
    st.markdown("**Trades entering / exiting at this settle**")
    st.dataframe(show, width="stretch", hide_index=True, column_config={
        "entry_date": st.column_config.DateColumn(format="DD-MM-YYYY"),
        "exit_date": st.column_config.DateColumn(format="DD-MM-YYYY"),
        "budget_at_entry": st.column_config.NumberColumn(format="%,.0f"),
        "net_pnl": st.column_config.NumberColumn("trade net PnL (whole life)", format="%,.0f"),
    })


def _util_history(daily: pd.DataFrame, act: float = 0.70) -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.65, 0.35], vertical_spacing=0.05,
                        subplot_titles=("Risk utilisation (VaR / limit)", "Book net exposure by ticker (bbl)"))
    fig.add_scatter(x=daily["valuedate"], y=daily["risk_util"], name="Ex-ante util", line=dict(color="#1f77b4"),
                    row=1, col=1)
    fig.add_scatter(x=daily["valuedate"], y=daily["realised_util"], name="Realised util (90d)",
                    line=dict(color="#17becf", dash="dot"), row=1, col=1)
    for zone in ("scaled", "trimmed", "stress"):
        z = daily[daily["zone"] == zone]
        if not z.empty:
            fig.add_scatter(x=z["valuedate"], y=z["risk_util"], mode="markers", name=f"{zone} day",
                            marker=dict(color=ZONE_COLORS[zone], size=6), row=1, col=1)
    fig.add_hline(y=act, line=dict(color="orange", dash="dash"), row=1, col=1)
    fig.add_hline(y=1.0, line=dict(color="red", dash="dash"), row=1, col=1)
    fig.update_yaxes(tickformat=".0%", row=1, col=1)
    return fig


def _add_exposure_history(fig, risk: pd.DataFrame) -> None:
    if risk.empty:
        return
    risk = risk[risk["bbl"] != 0]
    expo = risk.pivot_table(index="valuedate", columns="ticker", values="bbl", aggfunc="sum").fillna(0.0)
    for i, ticker in enumerate(expo.columns):
        fig.add_bar(x=expo.index, y=expo[ticker], name=f"{ticker} bbl", marker_color=PALETTE[i + 3],
                    row=2, col=1)
    fig.update_layout(barmode="relative")


def _history_window(option: str, day: pd.Timestamp, dates: pd.DatetimeIndex) -> tuple[pd.Timestamp, pd.Timestamp]:
    """First and last day of the history charts: ranges end on the selected close, MAX shows every date.

    Example: close of 24-12-2026 -> 3M from 24-09-2026, YTD from 01-01-2026.
    """
    if option == "MAX":
        return dates[0], dates[-1]
    start = pd.Timestamp(day.year, 1, 1) if option == "YTD" else day - pd.DateOffset(months=HISTORY_RANGES[option])
    return max(start, dates[0]), day


def _custom_window(label: str, day: pd.Timestamp, dates: pd.DatetimeIndex) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Two date inputs, From / To (first proposal: the year up to the selected close). Swapped if inverted."""
    limits = {"min_value": dates[0].date(), "max_value": dates[-1].date(), "format": "DD-MM-YYYY"}
    c1, c2, _ = st.columns([1, 1, 3])
    start = c1.date_input("From", value=_history_window("1Y", day, dates)[0].date(), key=f"rm_from_{label}", **limits)
    end = c2.date_input("To", value=day.date(), key=f"rm_to_{label}", **limits)
    return pd.Timestamp(min(start, end)), pd.Timestamp(max(start, end))


def _cut(rows: pd.DataFrame, window: tuple[pd.Timestamp, pd.Timestamp]) -> pd.DataFrame:
    return rows if rows.empty else rows[rows["valuedate"].between(*window)]


def _var_backtest(daily: pd.DataFrame, day: pd.Timestamp, window: tuple[pd.Timestamp, pd.Timestamp]) -> go.Figure:
    d = daily.assign(var_prev=daily["var95_exante"].shift(1))
    d["breach_rate_250"] = d["var_breach"].astype(float).rolling(250, min_periods=60).mean()
    d = _cut(d, window)                           # after the rolling, so the first days keep their history
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.05,
                        subplot_titles=("Daily net PnL vs - VaR95 (t-1)", "Rolling 250d breach rate (target 5%)"))
    fig.add_bar(x=d["valuedate"], y=d["net_pnl"], name="Net PnL",
                marker_color=np.where(d["var_breach"], "#d62728", "#9ecae1"), row=1, col=1)
    fig.add_scatter(x=d["valuedate"], y=-d["var_prev"], name="- VaR95 (t-1)", line=dict(color="#ffef42", width=1),
                    row=1, col=1)
    fig.add_scatter(x=d["valuedate"], y=d["breach_rate_250"], name="Breach rate", line=dict(color="#d62728"),
                    row=2, col=1)
    fig.add_hline(y=0.05, line=dict(color="orange", dash="dash"), row=2, col=1)
    fig.update_yaxes(tickformat="$,.0f", row=1, col=1)
    fig.update_yaxes(tickformat=".1%", row=2, col=1)
    _finish(fig, day, height=520)
    return fig


def _tail_history(daily: pd.DataFrame, day: pd.Timestamp) -> go.Figure:
    """Ex-ante VaR vs the tail measures, as loss amounts (higher = more risk)."""
    fig = go.Figure()
    for col, name, style in (("var95_exante", "VaR95 90d", dict(color="#1f77b4", width=1)),
                             ("es975_exante", "ES97.5 90d", dict(color="#ff7f0e", width=1)),
                             ("es975_long", "ES97.5 full history", dict(color="#d62728", width=1))):
        fig.add_scatter(x=daily["valuedate"], y=daily[col], name=name, line=style)
    fig.add_scatter(x=daily["valuedate"], y=-daily["stress_worst"], name="Worst stress-day loss",
                    line=dict(color="#e0a3ff", width=1, dash="dot"), customdata=daily["stress_name"],
                    hovertemplate="%{y:$,.0f} (%{customdata})")
    loss = -daily["net_pnl"].where(daily["es_breach"])
    fig.add_scatter(x=daily["valuedate"], y=loss, mode="markers", name="ES breach (loss)",
                    marker=dict(color="#d62728", size=7, symbol="x"))
    fig.update_layout(title="Tail risk of the book carried overnight (monitoring only)", yaxis_tickformat="$,.0f")
    _finish(fig, day, height=420)
    return fig


def _risk_composition(risk: pd.DataFrame, colors: dict, day: pd.Timestamp) -> go.Figure:
    comp = risk.pivot_table(index="valuedate", columns="line", values="var_component", aggfunc="sum")
    comp = comp.reindex(pd.bdate_range(comp.index.min(), comp.index.max())).fillna(0.0)
    weekly = len(comp) > 270                      # daily is unreadable over many years
    if weekly:
        comp = comp.resample("W-FRI").mean()
    fig = go.Figure()
    for line in comp.columns:
        fig.add_scatter(x=comp.index, y=comp[line].clip(lower=0), name=line, stackgroup="var", mode="lines",
                        line=dict(width=0.5, color=colors.get(line)))
    fig.update_layout(title=f"Component VaR by line{', weekly average' if weekly else ''} (stack = book VaR; hedges below 0 omitted)",
                      yaxis_tickformat="$,.0f")
    _finish(fig, day, height=420)
    return fig


def _finish(fig: go.Figure, day: pd.Timestamp | None = None, height: int = 450) -> None:
    if day is not None:
        fig.add_vline(x=day, line=dict(color=LINE_COLOR, width=1, dash="dot"))
    fig.add_vline(x=_is_end(), line=dict(color="#e0a3ff", width=1.5, dash="dash"))
    fig.update_layout(height=height, margin=dict(l=10, r=10, t=50, b=10), hovermode="x unified",
                      legend=dict(orientation="h", y=-0.12))


def _risk_tab(label: str, source: str) -> None:
    t = _tables(label, source)
    daily = t["daily"]
    if daily.empty:
        st.warning("No daily.parquet with active days for this book.")
        return
    if t["book_risk"].empty or t["trades"].empty:
        st.warning("book_risk / trades tables missing: re-run `python -m strategies.book` to create them. "
                   "Showing utilisation and VaR backtest only.")
    expo = _enrich_exposure(t["exposure"], source)
    risk = _use_exposure(_enrich_risk(t["book_risk"], source), expo)
    colors = _line_colors(set(t["weights"]["line"]) if not t["weights"].empty else set(risk.get("line", [])))
    limit = _limit(daily)
    dates = pd.DatetimeIndex(daily["valuedate"])

    live = daily.loc[daily["var95_exante"] > 0, "valuedate"]
    day = _date_picker(label, dates, live.iloc[-1] if not live.empty else None)
    _risk_kpis(daily, day, limit)

    st.subheader("Positions carried overnight")
    if not risk.empty:
        _positions_block(risk[risk["valuedate"] == day], colors, expo if expo.empty else expo[expo["valuedate"] == day], label)
        _trade_events(t["trades"], day)

    st.subheader("History")
    option = st.radio("Data range", [*HISTORY_RANGES, "Custom"], index=list(HISTORY_RANGES).index("1Y"), horizontal=True,
                      key=f"rm_range_{label}", help="Ranges end on the selected close. MAX shows every date, Custom the dates you pick.")
    window = _custom_window(label, day, dates) if option == "Custom" else _history_window(option, day, dates)
    d, r, e = _cut(daily, window), _cut(risk, window), _cut(expo, window)
    if d.empty:
        st.info("No trading day between these dates.")
        return
    fig = _util_history(d)
    _add_exposure_history(fig, r if e.empty else e)
    _finish(fig, day, height=560)
    fig.update_yaxes(tickformat=",.0f", row=2, col=1)
    charts = {"util": fig, "bt": _var_backtest(daily, day, window)}
    if "es975_exante" in daily.columns:
        charts["tail"] = _tail_history(d, day)
    if not r.empty:
        charts["comp"] = _risk_composition(r, colors, day)
    for name, chart in charts.items():
        chart.update_xaxes(range=[window[0], window[1] + pd.Timedelta(days=1)])   # hides date lines outside the range
        st.plotly_chart(chart, width="stretch", key=f"rm_{name}_{label}")
    st.caption("White dotted line = selected date; purple dashed = end of IS (OOS after).")


def _no_books_info(source: str) -> None:
    st.info(f"No book outputs under data/sst/{source}/_book/ yet. "
            f"Run `python -m runners.run_book` with source='{source}'.")


def render_risk_metrics_section(source: str | None = None) -> None:
    source = source or SOURCE
    labels = list_books(source)
    if not labels:
        _no_books_info(source)
        return
    jump = st.session_state.get(JUMP_KEY)
    if jump:
        st.info(f"Jumped from Books: open the **{jump['label']}** tab ({jump['date']:%d-%m-%Y}).")
    for tab, label in zip(st.tabs(labels), labels):
        with tab:
            _risk_tab(label, source)


# ---------------------------------------------------------------------------
# Books page
# ---------------------------------------------------------------------------

def _line_daily(positions: pd.DataFrame) -> pd.DataFrame:
    """valuedate x line net PnL (positions rows summed)."""
    if positions.empty:
        return pd.DataFrame()
    return positions.pivot_table(index="valuedate", columns="line", values="net_pnl", aggfunc="sum").fillna(0.0)


def _filter_sample(df: pd.DataFrame, sample: str, column: str = "valuedate") -> pd.DataFrame:
    if sample == "ALL" or df.empty:
        return df
    is_end = _is_end()
    return df[df[column] <= is_end] if sample == "IS" else df[df[column] > is_end]


def _book_kpis(report: pd.DataFrame, daily: pd.DataFrame, trades: pd.DataFrame, sample: str) -> None:
    rep = report[report["sample"] == sample]
    if rep.empty:
        return
    r = rep.iloc[0]
    dd = _drawdown(daily["net_pnl"])
    k = st.columns(4)                      # two rows of 4: 8 cards in one row get truncated
    k[0].metric("Net PnL", _fmt_usd(r["net_pnl"]))
    k[1].metric("Sharpe (ann.)", f"{r['sharpe']:.2f}")
    k[2].metric("Max DD", _fmt_usd(r["max_dd"]))
    k[3].metric("DD at end", _fmt_usd(dd.iloc[-1]) if not dd.empty else "-")
    k = st.columns(4)
    k[0].metric("Hit rate (days on)", _fmt_pct(r["hit_rate_days"]))
    k[1].metric("Avg / max util", f"{_fmt_pct(r['avg_util'])} / {_fmt_pct(r['max_util'])}")
    k[2].metric("VaR breaches", f"{int(r['n_var_breach'])} ({_fmt_pct(r['breach_rate'], 1)})")
    k[3].metric("Trades / lots trimmed", f"{len(trades)} / {int(r['lots_trimmed'])}")
    st.caption(f"{r['start']} to {r['end']}, {int(r['n_days'])} days. Worst day {r['worst_day']} "
               f"{_fmt_usd(r['worst_day_pnl'])}. Breach rate should be about 5% if VaR95 is calibrated.")
    if "worst_vs_var" in r.index:
        st.caption(f"Tail (monitoring only): worst day = {r['worst_vs_var']:.1f}x VaR(t-1); "
                   f"avg ES97.5 {_fmt_usd(r['avg_es'])} ({r['es_var_ratio']:.1f}x VaR), full-history ES "
                   f"{_fmt_usd(r['avg_es_long'])}; ES breaches {int(r['n_es_breach'])} "
                   f"({_fmt_pct(r['es_breach_rate'], 1)}); worst stress-day loss {_fmt_usd(r['worst_stress'])}.")


def _equity_chart(daily: pd.DataFrame, title: str = "Equity and drawdown") -> go.Figure:
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.05,
                        subplot_titles=(title, "Underwater"))
    eq = daily["net_pnl"].cumsum()
    fig.add_scatter(x=daily["valuedate"], y=eq, name="Cum net PnL", line=dict(color="#1f77b4"), row=1, col=1)
    fig.add_scatter(x=daily["valuedate"], y=eq - eq.cummax(), name="Drawdown", fill="tozeroy",
                    line=dict(color="#d62728"), row=2, col=1)
    fig.update_yaxes(tickformat="$,.0f")
    _finish(fig, height=520)
    return fig


def _attribution(line_pnl: pd.DataFrame, colors: dict) -> tuple[go.Figure, pd.DataFrame]:
    cum = line_pnl.cumsum()
    fig = go.Figure()
    for line in cum.columns:
        fig.add_scatter(x=cum.index, y=cum[line], name=line, line=dict(color=colors.get(line)))
    fig.update_layout(title="Cumulative net PnL by line", yaxis_tickformat="$,.0f")
    _finish(fig, height=450)
    yearly = line_pnl.groupby(line_pnl.index.year).sum().T
    yearly["TOTAL"] = yearly.sum(axis=1)
    yearly.loc["BOOK"] = yearly.sum()
    return fig, yearly


def _monthly_heatmap(daily: pd.DataFrame) -> go.Figure:
    m = daily.set_index("valuedate")["net_pnl"].resample("ME").sum()
    tab = pd.DataFrame({"y": m.index.year, "m": m.index.month, "v": m.values}).pivot(index="y", columns="m", values="v")
    lim = float(np.nanmax(np.abs(tab.values))) if tab.size else 1.0
    fig = go.Figure(go.Heatmap(
        z=tab.values, x=[date(2000, c, 1).strftime("%b") for c in tab.columns], y=tab.index.astype(str),
        colorscale="RdYlGn", zmid=0, zmin=-lim, zmax=lim,
        text=[[_fmt_usd(v) if pd.notna(v) else "" for v in row] for row in tab.values], texttemplate="%{text}",
        hovertemplate="%{y} %{x}: %{text}<extra></extra>", showscale=False))
    fig.update_layout(title="Monthly net PnL", height=60 + 32 * len(tab), margin=dict(l=10, r=10, t=40, b=10),
                      yaxis_autorange="reversed")
    return fig


def _risk_vs_pnl(contrib: pd.DataFrame, colors: dict) -> go.Figure:
    c = contrib.assign(pnl_share=contrib["net_pnl"] / contrib["net_pnl"].sum())
    fig = go.Figure()
    for _, r in c.iterrows():
        fig.add_scatter(x=[r["risk_contrib"]], y=[r["pnl_share"]], mode="markers+text", text=[r["line"]],
                        textposition="top center", marker=dict(size=10 + 30 * r["pct_days_on"],
                                                               color=colors.get(r["line"])),
                        name=r["line"], showlegend=False)
    top = float(max(c["risk_contrib"].max(), c["pnl_share"].max(), 0.1)) * 1.1
    fig.add_scatter(x=[min(0, c["pnl_share"].min()), top], y=[min(0, c["pnl_share"].min()), top], mode="lines",
                    line=dict(color=LINE_COLOR, dash="dash"), showlegend=False)
    fig.update_layout(title="PnL share vs risk share (above diagonal = earns more than its risk)",
                      xaxis_title="Risk share", yaxis_title="PnL share", xaxis_tickformat=".0%",
                      yaxis_tickformat=".0%", height=450, margin=dict(l=10, r=10, t=50, b=10))
    return fig


def _trade_stats(trades: pd.DataFrame) -> pd.DataFrame:
    if trades.empty:
        return pd.DataFrame()
    g = trades.groupby("line")
    win = trades[trades["net_pnl"] > 0].groupby("line")["net_pnl"].sum()
    loss = -trades[trades["net_pnl"] < 0].groupby("line")["net_pnl"].sum()
    out = pd.DataFrame({
        "trades": g.size(),
        "hit_rate": g["net_pnl"].apply(lambda s: (s > 0).mean()),
        "net_pnl": g["net_pnl"].sum(),
        "avg_net": g["net_pnl"].mean(),
        "profit_factor": win.reindex(g.size().index).fillna(0) / loss.reindex(g.size().index).replace(0, np.nan),
        "avg_days": g["days_held"].mean(),
        "avg_lots": g["book_lots_entry"].mean(),
        "avg_budget": g["budget_at_entry"].mean(),
        "trimmed_lots": g["trimmed_lots"].sum(),
        "cost": g["cost"].sum(),
    }).sort_values("net_pnl", ascending=False)
    return out.reset_index()


def _extreme_days(label: str, daily: pd.DataFrame, line_pnl: pd.DataFrame) -> None:
    cols = st.columns(2)
    picks = []
    for col, (title, asc) in zip(cols, (("Worst 10 days", True), ("Best 10 days", False))):
        top = daily.sort_values("net_pnl", ascending=asc).head(10)
        rows = []
        for _, r in top.iterrows():
            lp = line_pnl.loc[r["valuedate"]] if r["valuedate"] in line_pnl.index else pd.Series(dtype=float)
            lp = lp[lp.abs() > 0].sort_values(ascending=asc).head(3)
            rows.append({"date": r["valuedate"], "net_pnl": r["net_pnl"],
                         "VaR(t-1)": daily["var95_exante"].shift(1).loc[r.name],
                         "breach": r["var_breach"],
                         "top lines": ", ".join(f"{k} {_fmt_usd(v)}" for k, v in lp.items())})
            picks.append(r["valuedate"])
        with col:
            st.markdown(f"**{title}**")
            st.dataframe(pd.DataFrame(rows), width="stretch", hide_index=True, column_config={
                "date": st.column_config.DateColumn(format="DD-MM-YYYY"),
                "net_pnl": st.column_config.NumberColumn(format="%,.0f"),
                "VaR(t-1)": st.column_config.NumberColumn(format="%,.0f")})
    c1, c2 = st.columns([3, 1], vertical_alignment="bottom")
    pick = c1.selectbox("Inspect a day in Risk Metrics", sorted(set(picks)), key=f"bk_pick_{label}",
                        format_func=lambda d: f"{d:%d-%m-%Y}")
    if c2.button("Open in Risk Metrics", key=f"bk_jump_{label}", width="stretch"):
        # the positions behind a day's PnL were carried from the previous close
        prev = daily[daily["valuedate"] < pick]["valuedate"].max()
        st.session_state[JUMP_KEY] = {"label": label, "date": (prev if pd.notna(prev) else pick).date()}
        st.switch_page("pages/risk/risk_metrics.py")
    st.caption("Open in Risk Metrics goes to the previous close: the book that produced that day's PnL.")


def _book_tab(label: str, source: str) -> None:
    t = _tables(label, source)
    daily_all = t["daily"]
    if daily_all.empty:
        st.warning("No daily.parquet with active days for this book.")
        return
    sample = st.radio("Sample", ["ALL", "IS", "OOS"], horizontal=True, key=f"bk_sample_{label}")
    daily = _filter_sample(daily_all, sample)
    trades = _filter_sample(t["trades"], sample, "entry_date") if not t["trades"].empty else t["trades"]
    line_pnl = _filter_sample(_line_daily(t["positions"]).reset_index(), sample).set_index("valuedate") \
        if not t["positions"].empty else pd.DataFrame()
    colors = _line_colors(line_pnl.columns if not line_pnl.empty else [])

    _book_kpis(t["report"], daily, trades, sample)
    st.plotly_chart(_equity_chart(daily), width="stretch", key=f"bk_eq_{label}")

    st.subheader("Attribution")
    if not line_pnl.empty:
        fig, yearly = _attribution(line_pnl, colors)
        st.plotly_chart(fig, width="stretch", key=f"bk_attr_{label}")
        st.dataframe(yearly.style.format("{:,.0f}").map(_pnl_color, subset=list(yearly.columns[:-1])),
                     width="stretch")
    c1, c2 = st.columns(2)
    with c1:
        contrib = t["risk_contrib"][t["risk_contrib"]["sample"] == sample]
        if not contrib.empty:
            st.plotly_chart(_risk_vs_pnl(contrib, colors), width="stretch", key=f"bk_rvp_{label}")
            st.caption("Risk share = line contribution to book PnL variance; bubble size = % of days on.")
    with c2:
        st.plotly_chart(_monthly_heatmap(daily), width="stretch", key=f"bk_heat_{label}")

    st.subheader("Trades by line")
    stats = _trade_stats(trades)
    if stats.empty:
        st.info("trades.parquet missing: re-run `python -m strategies.book`.")
    else:
        st.dataframe(stats, width="stretch", hide_index=True, column_config={
            "hit_rate": st.column_config.NumberColumn(format="percent"),
            **{c: st.column_config.NumberColumn(format="%,.0f")
               for c in ("net_pnl", "avg_net", "avg_budget", "cost")},
            "profit_factor": st.column_config.NumberColumn(format="%.2f"),
            "avg_days": st.column_config.NumberColumn(format="%.1f"),
            "avg_lots": st.column_config.NumberColumn(format="%.0f")})
        st.caption("Pairs are sized in % of the $100k unit trade: their avg_lots, trimmed_lots and book_lots_entry are %. "
                   "Real lots are in lots_entry in the blotter.")
        with st.expander("Trade blotter"):
            show = trades.assign(side=_side_text(trades)).sort_values("entry_date")
            st.dataframe(show, width="stretch", hide_index=True, column_config={
                "entry_date": st.column_config.DateColumn(format="DD-MM-YYYY"),
                "exit_date": st.column_config.DateColumn(format="DD-MM-YYYY"),
                **{c: st.column_config.NumberColumn(format="%,.0f")
                   for c in ("budget_at_entry", "gross_pnl", "cost", "net_pnl")}})

    st.subheader("Extreme days")
    _extreme_days(label, daily, line_pnl if not line_pnl.empty else pd.DataFrame())


def _compare_tab(labels: list[str], source: str) -> None:
    sample = st.radio("Sample", ["ALL", "IS", "OOS"], horizontal=True, key="bk_cmp_sample")
    fig = make_subplots(rows=3, cols=1, shared_xaxes=True, row_heights=[0.45, 0.25, 0.3], vertical_spacing=0.05,
                        subplot_titles=("Cum net PnL", "Drawdown", "Risk utilisation"))
    reports = []
    for i, label in enumerate(labels):
        t = _tables(label, source)
        d = _filter_sample(t["daily"], sample)
        if d.empty:
            continue
        color = PALETTE[i % len(PALETTE)]
        eq = d["net_pnl"].cumsum()
        fig.add_scatter(x=d["valuedate"], y=eq, name=label, line=dict(color=color), legendgroup=label,
                        row=1, col=1)
        fig.add_scatter(x=d["valuedate"], y=eq - eq.cummax(), name=label, line=dict(color=color),
                        legendgroup=label, showlegend=False, row=2, col=1)
        fig.add_scatter(x=d["valuedate"], y=d["risk_util"], name=label, line=dict(color=color, width=1),
                        legendgroup=label, showlegend=False, row=3, col=1)
        rep = t["report"][t["report"]["sample"] == sample]
        if not rep.empty:
            reports.append(rep.iloc[0].rename(label))
    fig.add_hline(y=0.7, line=dict(color="orange", dash="dash"), row=3, col=1)
    fig.update_yaxes(tickformat="$,.0f", row=1, col=1)
    fig.update_yaxes(tickformat="$,.0f", row=2, col=1)
    fig.update_yaxes(tickformat=".0%", row=3, col=1)
    _finish(fig, height=750)
    st.plotly_chart(fig, width="stretch", key="bk_cmp_fig")
    if reports:
        table = pd.DataFrame(reports).drop(columns=["book", "sample"])
        fmt = {"net_pnl": _fmt_usd, "max_dd": _fmt_usd, "worst_day_pnl": _fmt_usd,
               "sharpe": lambda v: f"{v:.2f}", "hit_rate_days": _fmt_pct, "avg_util": _fmt_pct,
               "max_util": _fmt_pct, "pct_days_over_act": lambda v: _fmt_pct(v, 1),
               "breach_rate": lambda v: _fmt_pct(v, 1)}
        for col, f in fmt.items():
            if col in table:
                table[col] = table[col].map(f)
        st.dataframe(table.T.astype(str), width="stretch")


def render_books_section(source: str | None = None) -> None:
    source = source or SOURCE
    labels = list_books(source)
    if not labels:
        _no_books_info(source)
        return
    tabs = st.tabs(labels + (["Compare"] if len(labels) > 1 else []))
    for tab, label in zip(tabs, labels):
        with tab:
            _book_tab(label, source)
    if len(labels) > 1:
        with tabs[-1]:
            _compare_tab(labels, source)
