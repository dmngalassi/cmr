"""SST (systematic strategies) results explorer.

Reads backtest outputs under data/sst/<source>/<T>/<strategy>/<param_set>/
(signals, pnl, trades, params.yaml) and the radj price of the traded series.
OOS rows are hidden unless the param_set has oos_revealed.yaml (written by
the report with reveal_oos=True): see strategies/STRATEGIES.md.
Default view = survivors only (config/survivors.yaml), sample ALL; the
"Show all strategies" toggle lists every run (OOS guard unchanged).
"""

from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yaml
from plotly.subplots import make_subplots

from utils.paths import get_config_root, get_data_root, get_px_root


EXIT_COLORS = {
    "TP": "#2ca02c",
    "SL": "#d62728",
    "MAXHOLD": "#7f7f7f",
    "ROLL": "#ff7f0e",
    "FLIP": "#9467bd",
    "END": "#17becf",
}


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def _sst_root() -> Path:
    return get_data_root() / "sst"


def _subdirs(path: Path) -> list[str]:
    if not path.exists():
        return []
    return sorted(p.name for p in path.iterdir() if p.is_dir() and not p.name.startswith("_"))


@st.cache_data(show_spinner=False)
def _read(path_str: str, mtime: float) -> pd.DataFrame:
    """Read an sst/px parquet and parse its date columns (cached on mtime)."""
    data = pd.read_parquet(path_str)
    for column in ("valuedate", "entry_date", "exit_date"):
        if column in data.columns:
            data[column] = pd.to_datetime(data[column], format="%d-%m-%Y")
    if "matkey" in data.columns:
        data["matkey"] = data["matkey"].astype(str).str.zfill(6)
    if "mseries" in data.columns:
        data["mseries"] = pd.to_numeric(data["mseries"]).astype(int)
    return data


def _load(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return _read(str(path), path.stat().st_mtime)


@st.cache_data(show_spinner=False)
def _read_survivors(path_str: str, mtime: float) -> list[dict]:
    with open(path_str, encoding="utf-8") as file:
        return (yaml.safe_load(file) or {}).get("survivors") or []


def _survivors() -> list[dict]:
    """Entries of config/survivors.yaml ([] if the file is missing)."""
    path = get_config_root() / "survivors.yaml"
    if not path.exists():
        return []
    return _read_survivors(str(path), path.stat().st_mtime)


def _survivor_entry(ticker: str, strategy: str, param_set: str) -> dict | None:
    for entry in _survivors():
        if (entry["strategy"] == strategy and entry["param_set"] == param_set
                and ticker in entry["tickers"]):
            return entry
    return None


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def _metrics(pnl: pd.DataFrame, trades: pd.DataFrame) -> dict:
    """Headline metrics. Sharpe on all days (flat days = 0), annualised sqrt(252)."""
    daily = pnl["net_pnl"]
    cum = daily.cumsum()
    std = daily.std(ddof=1)
    return {
        "Net PnL": daily.sum(),
        "Sharpe": (daily.mean() / std * np.sqrt(252)) if std and std > 0 else np.nan,
        "Max DD": (cum - cum.cummax()).min() if len(cum) else np.nan,
        "Hit rate": (trades["net_pnl"] > 0).mean() if len(trades) else np.nan,
        "Trades": len(trades),
        "Avg $/trade": trades["net_pnl"].mean() if len(trades) else np.nan,
        "Avg days held": trades["days_held"].mean() if len(trades) else np.nan,
        "Days in mkt": (pnl["lots"] != 0).mean() if len(pnl) else np.nan,
    }


def _fmt_usd(value) -> str:
    return "—" if pd.isna(value) else f"${value:,.0f}"


def _fmt_pct(value) -> str:
    return "—" if pd.isna(value) else f"{value:.0%}"


# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------

def _chart_equity(pnl: pd.DataFrame, title: str):
    cum = pnl["net_pnl"].cumsum()
    drawdown = cum - cum.cummax()
    fig = make_subplots(
        rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.04
    )
    fig.add_trace(
        go.Scatter(x=pnl["valuedate"], y=cum, name="Cum net PnL", line=dict(width=2)),
        row=1, col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=pnl["valuedate"], y=drawdown, name="Drawdown",
            fill="tozeroy", line=dict(width=1, color="#d62728"),
        ),
        row=2, col=1,
    )
    fig.update_yaxes(title_text="USD", row=1, col=1, tickformat=",.0f")
    fig.update_yaxes(title_text="DD USD", row=2, col=1, tickformat=",.0f")
    fig.update_layout(title=title, height=480, hovermode="x unified", showlegend=False)
    st.plotly_chart(fig, use_container_width=True)


def _chart_trades(
    price: pd.DataFrame,
    trades: pd.DataFrame,
    signals: pd.DataFrame,
    levels: list,
    title: str,
    unit: str,
):
    """radj price with entries/exits, and the signal value underneath."""
    has_signal = not signals.empty and signals["signal_value"].notna().any()
    fig = make_subplots(
        rows=2 if has_signal else 1, cols=1, shared_xaxes=True,
        row_heights=[0.7, 0.3] if has_signal else [1.0], vertical_spacing=0.04,
    )
    fig.add_trace(
        go.Scatter(
            x=price["valuedate"], y=price["value"], name="radj price",
            line=dict(width=1.2, color="#1f77b4"),
            customdata=price["matkey"], hovertemplate="%{y:.2f} (%{customdata})",
        ),
        row=1, col=1,
    )

    px_lookup = price.set_index("valuedate")["value"]

    # Shade holding periods: green long, red short.
    for _, trade in trades.iterrows():
        fig.add_vrect(
            x0=trade["entry_date"], x1=trade["exit_date"],
            fillcolor="#2ca02c" if trade["side"] > 0 else "#d62728",
            opacity=0.08, line_width=0, row=1, col=1,
        )

    for side, symbol, color, label in ((1, "triangle-up", "#2ca02c", "Entry long"),
                                       (-1, "triangle-down", "#d62728", "Entry short")):
        entries = trades[trades["side"] == side]
        if entries.empty:
            continue
        fig.add_trace(
            go.Scatter(
                x=entries["entry_date"],
                y=entries["entry_date"].map(px_lookup),
                mode="markers", name=label,
                marker=dict(symbol=symbol, size=11, color=color, line=dict(width=1, color="black")),
                customdata=np.stack([entries["trade_id"], entries["lots"], entries["entry_var"]], axis=-1),
                hovertemplate="trade %{customdata[0]}<br>lots %{customdata[1]}<br>VaR %{customdata[2]:.3f}",
            ),
            row=1, col=1,
        )

    for reason, group in trades.groupby("exit_reason"):
        fig.add_trace(
            go.Scatter(
                x=group["exit_date"],
                y=group["exit_date"].map(px_lookup),
                mode="markers", name=f"Exit {reason}",
                marker=dict(symbol="x", size=9, color=EXIT_COLORS.get(reason, "black")),
                customdata=np.stack([group["trade_id"], group["net_pnl"]], axis=-1),
                hovertemplate="trade %{customdata[0]}<br>net $%{customdata[1]:,.0f}",
            ),
            row=1, col=1,
        )

    if has_signal:
        fig.add_trace(
            go.Scatter(
                x=signals["valuedate"], y=signals["signal_value"], name="signal value",
                line=dict(width=1, color="#555"),
            ),
            row=2, col=1,
        )
        for level in levels:
            fig.add_hline(y=level, line_dash="dash", line_color="#999", row=2, col=1)
        fig.update_yaxes(title_text="signal", row=2, col=1)

    fig.update_yaxes(title_text=unit, row=1, col=1)
    fig.update_layout(title=title, height=620, hovermode="closest",
                      legend=dict(orientation="h", y=-0.12))
    st.plotly_chart(fig, use_container_width=True)


def _signal_levels(p: dict) -> list:
    """Reference lines for the signal panel, from the param_set."""
    if p.get("threshold") is not None:                    # r2v fixed, mom roc_z
        return [p["threshold"], -p["threshold"]]
    if p.get("lower") is not None and p.get("upper") is not None:   # mr rsi_band
        return [p["lower"], p["upper"]]
    if p.get("short_min") is not None:                    # seas seasonal_rank (beats)
        return [p["long_max"], p["short_min"]]
    if p.get("signal") in ("sma_cross", "px_sma", "tsmom", "macd_cross"):
        return [0]                                        # sign of the value
    return []


SEASONS = {12: "Winter", 1: "Winter", 2: "Winter", 3: "Spring", 4: "Spring", 5: "Spring",
           6: "Summer", 7: "Summer", 8: "Summer", 9: "Autumn", 10: "Autumn", 11: "Autumn"}


def _chart_pnl_by_season(pnl: pd.DataFrame):
    """Net PnL (in-market days) by delivery season of the matkey held."""
    held = pnl[pnl["lots"] != 0].copy()
    if held.empty:
        st.info("No days in the market for this selection.")
        return
    held["season"] = held["matkey"].str[:2].astype(int).map(SEASONS)
    grouped = (
        held.groupby("season")
        .agg(net_pnl=("net_pnl", "sum"), days=("net_pnl", "size"))
        .reindex(["Winter", "Spring", "Summer", "Autumn"])
        .fillna(0)
    )
    fig = go.Figure(go.Bar(
        x=grouped.index, y=grouped["net_pnl"],
        marker_color=["#2ca02c" if v >= 0 else "#d62728" for v in grouped["net_pnl"]],
        customdata=grouped["days"],
        hovertemplate="%{x}: $%{y:,.0f}<br>%{customdata:.0f} days in market<extra></extra>",
    ))
    fig.update_layout(height=320, yaxis_tickformat=",.0f", margin=dict(t=20))
    st.plotly_chart(fig, use_container_width=True)


SIDE_LABELS = {1: "Long", -1: "Short"}
SIDE_COLORS = {"Long": "#1f77b4", "Short": "#ff7f0e"}


def _chart_pnl_by_year_side(pnl: pd.DataFrame):
    """Net PnL (in-market days) by year, long vs short bars side by side."""
    held = pnl[pnl["lots"] != 0].copy()
    if held.empty:
        st.info("No days in the market for this selection.")
        return
    held["side"] = np.sign(held["lots"]).astype(int).map(SIDE_LABELS)
    held["year"] = held["valuedate"].dt.year.astype(str)
    grouped = held.pivot_table(index="year", columns="side", values="net_pnl",
                               aggfunc="sum", fill_value=0)
    fig = go.Figure()
    for side in ("Long", "Short"):
        if side in grouped.columns:
            fig.add_trace(go.Bar(
                x=grouped.index, y=grouped[side], name=side,
                marker_color=SIDE_COLORS[side],
                hovertemplate=f"{side} %{{x}}: $%{{y:,.0f}}<extra></extra>",
            ))
    fig.update_layout(barmode="group", height=320, yaxis_tickformat=",.0f",
                      margin=dict(t=20), legend=dict(orientation="h", y=1.1))
    st.plotly_chart(fig, use_container_width=True)


def _render_pair_breakdown(pnl: pd.DataFrame, trades: pd.DataFrame):
    """Pairs (long one market, short another): by exit reason, by year and by pair."""
    aggregates = dict(trades=("trade_id", "count"), net_pnl=("net_pnl", "sum"),
                      hit_rate=("net_pnl", lambda s: (s > 0).mean()), avg_days=("days_held", "mean"))
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("By pair")
        names = "long " + trades["long"] + " / short " + trades["short"]
        by_pair = trades.groupby(names.rename("pair")).agg(**aggregates).round(2)
        st.dataframe(by_pair.sort_values("net_pnl", ascending=False), use_container_width=True)
    with c2:
        st.subheader("By exit reason")
        st.dataframe(trades.groupby("exit_reason").agg(**aggregates).round(2), use_container_width=True)

    st.subheader("Net PnL by year")
    by_year = pnl.groupby(pnl["valuedate"].dt.year)["net_pnl"].sum()
    fig = go.Figure(go.Bar(
        x=by_year.index.astype(str), y=by_year.values,
        marker_color=["#2ca02c" if v >= 0 else "#d62728" for v in by_year.values],
    ))
    fig.update_layout(height=320, yaxis_tickformat=",.0f", margin=dict(t=20))
    st.plotly_chart(fig, use_container_width=True)

    st.subheader("Trades")
    show = trades.copy()
    for column in ("entry_date", "exit_date"):
        show[column] = show[column].dt.strftime("%d-%m-%Y")
    st.dataframe(show, use_container_width=True, hide_index=True)


# ---------------------------------------------------------------------------
# Section
# ---------------------------------------------------------------------------

def render_sst_results_section():
    """Explore one strategy/param_set run: KPIs, equity, trades on price."""
    root = _sst_root()
    sources = _subdirs(root)
    if not sources:
        st.info("No strategy results yet. Run `python -m runners.run_strategies`.")
        return

    show_all = st.toggle(
        "Show all strategies", value=False, key="sst_show_all",
        help="Off: only survivors (config/survivors.yaml). On: every backtested run.",
    )
    survivors = [] if show_all else _survivors()

    def keep(ticker_, strategy_=None, param_set_=None) -> bool:
        """True if the selection matches at least one survivor (always True in show-all)."""
        if show_all:
            return True
        return any(
            ticker_ in e["tickers"]
            and (strategy_ is None or e["strategy"] == strategy_)
            and (param_set_ is None or e["param_set"] == param_set_)
            for e in survivors
        )

    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        source = st.selectbox("Source", sources, key="sst_source")
    tickers = [t for t in _subdirs(root / source) if keep(t)]
    if not tickers:
        st.info("No survivor results for this source yet. Switch on 'Show all strategies' "
                "or run the survivors' backtests.")
        return
    with c2:
        ticker = st.selectbox("Ticker", tickers, key="sst_ticker")
    strategies = [s for s in _subdirs(root / source / ticker) if keep(ticker, s)]
    with c3:
        strategy = st.selectbox("Strategy", strategies, key="sst_strategy")
    param_sets = (
        [p for p in _subdirs(root / source / ticker / strategy) if keep(ticker, strategy, p)]
        if strategy else []
    )
    with c4:
        param_set = st.selectbox("Param set", param_sets, key="sst_param_set")
    if not param_set:
        st.info("No param set found.")
        return

    entry = _survivor_entry(ticker, strategy, param_set)
    if entry:
        note = f" · {entry['note']}" if entry.get("note") else ""
        st.caption(
            f"Survivor: **{entry['status']}** since {entry['since']} · {entry['ref']}{note}"
        )

    run_dir = root / source / ticker / strategy / param_set
    datasets = sorted(p.stem for p in (run_dir / "pnl").glob("*.parquet"))
    with c5:
        dataset = st.selectbox("Dataset", datasets, key="sst_dataset")
    if not dataset and datasets:   # stale empty state after visiting a run with no files
        dataset = datasets[0]
    if not dataset:
        st.info("No PnL file for this run yet.")
        return

    pnl = _load(run_dir / "pnl" / f"{dataset}.parquet")
    trades = _load(run_dir / "trades" / f"{dataset}.parquet")
    signals = _load(run_dir / "signals" / f"{dataset}.parquet")
    if trades.empty:
        trades = pd.DataFrame(columns=["trade_id", "mseries", "entry_date", "exit_date", "side",
                                       "lots", "entry_var", "exit_reason", "net_pnl", "days_held",
                                       "sample", "is_reentry", "matkey"])

    params = {}
    if (run_dir / "params.yaml").exists():
        params = yaml.safe_load((run_dir / "params.yaml").read_text(encoding="utf-8"))

    # OOS guard: only selectable once revealed through the report.
    revealed = (run_dir / "oos_revealed.yaml").exists()
    m1, m2 = st.columns([1, 3])
    with m1:
        mseries_options = sorted(pnl["mseries"].unique())
        mseries = st.selectbox(
            "Traded series", mseries_options, format_func=lambda v: f"M{v}", key="sst_mseries"
        )
    with m2:
        sample_options = ["IS", "OOS", "ALL"] if revealed else ["IS"]
        default = "ALL" if (revealed and not show_all) else "IS"
        sample = st.radio(
            "Sample", sample_options, index=sample_options.index(default),
            horizontal=True, key=f"sst_sample_{'all' if show_all else 'surv'}",
        )
        if not revealed:
            st.caption("OOS hidden: not revealed yet (report with `reveal_oos=True` freezes this param set).")

    pnl = pnl[pnl["mseries"] == mseries].sort_values("valuedate")
    trades = trades[trades["mseries"] == mseries].sort_values("entry_date")
    signals = signals[signals["mseries"] == mseries].sort_values("valuedate") if not signals.empty else signals
    if sample != "ALL":
        last_day = pnl.loc[pnl["sample"] == sample, "valuedate"].max()
        first_day = pnl.loc[pnl["sample"] == sample, "valuedate"].min()
        pnl = pnl[pnl["sample"] == sample]
        trades = trades[trades["sample"] == sample]
        if not signals.empty:
            signals = signals[signals["valuedate"].between(first_day, last_day)]

    if pnl.empty:
        st.info("No PnL rows for this selection.")
        return

    with st.expander("Parameters (params.yaml)"):
        st.json(params)

    # --- KPIs
    metrics = _metrics(pnl, trades)
    # Two rows of 4: performance on top, trading activity below.
    top = st.columns(4)
    top[0].metric("Net PnL", _fmt_usd(metrics["Net PnL"]))
    top[1].metric("Sharpe", "—" if pd.isna(metrics["Sharpe"]) else f"{metrics['Sharpe']:.2f}")
    top[2].metric("Max DD", _fmt_usd(metrics["Max DD"]))
    top[3].metric("Hit rate", _fmt_pct(metrics["Hit rate"]))
    bottom = st.columns(4)
    bottom[0].metric("Trades", f"{metrics['Trades']:,}")
    bottom[1].metric("Avg $/trade", _fmt_usd(metrics["Avg $/trade"]))
    bottom[2].metric("Avg days held", "—" if pd.isna(metrics["Avg days held"]) else f"{metrics['Avg days held']:.1f}")
    bottom[3].metric("Days in mkt", _fmt_pct(metrics["Days in mkt"]))
    st.caption("Sharpe on all days (flat days = 0), daily net PnL × √252. Costs included.")

    # --- Equity
    _chart_equity(pnl, f"{ticker} {strategy}/{param_set} {dataset} M{mseries} — equity ({sample})")

    # A pair has two legs in two markets: no single price, season or side to show.
    if "long" in trades.columns:
        _render_pair_breakdown(pnl, trades)
        return

    # --- Trades on price
    price_path = get_px_root(ticker, source) / "radj" / f"{dataset}.parquet"
    price = _load(price_path)
    if price.empty:
        st.info(f"radj price not found: {price_path}")
    else:
        price = price[(price["mseries"] == mseries)
                      & price["valuedate"].between(pnl["valuedate"].min(), pnl["valuedate"].max())]
        levels = _signal_levels(params.get("params", {}))
        unit = price["uom"].iloc[0] if "uom" in price.columns and len(price) else ""
        _chart_trades(price, trades, signals, levels,
                      f"{ticker} {dataset} M{mseries} radj — entries ▲▼, exits ✕", unit)

    # --- Breakdown: tables on top, charts below
    t1, t2 = st.columns(2)
    with t1:
        st.subheader("By exit reason")
        if len(trades):
            by_reason = trades.groupby("exit_reason").agg(
                trades=("trade_id", "count"),
                net_pnl=("net_pnl", "sum"),
                avg_pnl=("net_pnl", "mean"),
                avg_days=("days_held", "mean"),
            ).round(1)
            st.dataframe(by_reason, use_container_width=True)
    with t2:
        st.subheader("Re-entries vs first entries")
        if len(trades):
            by_reentry = trades.groupby("is_reentry").agg(
                trades=("trade_id", "count"),
                net_pnl=("net_pnl", "sum"),
                hit_rate=("net_pnl", lambda s: (s > 0).mean()),
            ).round(2)
            st.dataframe(by_reentry, use_container_width=True)

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Net PnL by year")
        by_year = pnl.groupby(pnl["valuedate"].dt.year)["net_pnl"].sum()
        fig = go.Figure(go.Bar(
            x=by_year.index.astype(str), y=by_year.values,
            marker_color=["#2ca02c" if v >= 0 else "#d62728" for v in by_year.values],
        ))
        fig.update_layout(height=320, yaxis_tickformat=",.0f", margin=dict(t=20))
        st.plotly_chart(fig, use_container_width=True)
    with c2:
        st.subheader("Net PnL by season")
        _chart_pnl_by_season(pnl)
        st.caption(
            "By delivery month of the contract held (matkey), not trade date. "
            "Winter Dec–Feb, Spring Mar–May, Summer Jun–Aug, Autumn Sep–Nov."
        )

    # --- Long vs short
    s1, s2 = st.columns(2)
    with s1:
        st.subheader("By side")
        if len(trades):
            by_side = trades.assign(side=trades["side"].map(SIDE_LABELS)).groupby("side").agg(
                trades=("trade_id", "count"),
                net_pnl=("net_pnl", "sum"),
                avg_pnl=("net_pnl", "mean"),
                hit_rate=("net_pnl", lambda s: (s > 0).mean()),
                avg_days=("days_held", "mean"),
            ).round(2)
            st.dataframe(by_side, use_container_width=True)
    with s2:
        st.subheader("Net PnL by year and side")
        _chart_pnl_by_year_side(pnl)
        st.caption("Side from the sign of lots held on each day.")

    # --- Trades table
    st.subheader("Trades")
    show = trades.copy()
    for column in ("entry_date", "exit_date"):
        show[column] = pd.to_datetime(show[column]).dt.strftime("%d-%m-%Y")
    st.dataframe(show, use_container_width=True, hide_index=True)
