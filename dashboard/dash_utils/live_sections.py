"""Live Book page: the paper book as written in its log, data/paper/<name>/ (strategies/live_log.py).

Everything shown comes from the sealed files, except the expected contract of the orders. Nothing is written.
The seals are checked every time the page is opened.
"""

import json

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from dash_utils.book_sections import _fmt_pct, _fmt_usd, _pnl_color
from strategies.live_log import (
    START,
    day_folders,
    load_live_config,
    log_root,
    proof_status,
    read_log,
    verify_log,
)
from strategies.book import load_book_config
from strategies.live_book import far_leg
from strategies.v1.carry import next_roll_dates


PRICE_FORMAT = st.column_config.NumberColumn(format="%.4f")
USD_FORMAT = st.column_config.NumberColumn(format="%,.0f")
STATUS_COLORS = {"OK": "green", "WARNING": "orange", "STOPPED": "red"}


@st.cache_data(show_spinner=False)
def _table(name: str, table: str, last_day: str, n_days: int) -> pd.DataFrame:
    """One table of the whole log; last_day and n_days refresh the cache when a day is added."""
    return read_log(name, table)


def _load(name: str, table: str) -> pd.DataFrame:
    days = day_folders(name)
    return _table(name, table, days[-1].name, len(days))


def _short(line: pd.Series) -> pd.Series:
    """'HO carry/m2_q_v30' -> 'carry/m2_q_v30': the ticker has its own column."""
    return line.str.split(" ").str[-1]


def _seal_line(name: str, book: pd.DataFrame) -> None:
    """Is the log intact, which rules wrote it, how many days have their proof of time."""
    problems = verify_log(name)
    if problems:
        st.error("The log does not match its seals: the job stops writing until this is explained.\n\n- "
                 + "\n- ".join(problems))
    start = json.loads((log_root(name) / START / "start.json").read_text(encoding="utf-8"))
    folders = [log_root(name) / START] + day_folders(name)
    proofs = pd.Series([proof_status(f) for f in folders]).value_counts()
    versions = book["rules_version"].astype(str).unique()
    changed = [v for v in versions if v != start["rules_version"]]
    last = book.iloc[-1]
    st.caption(
        ("Seals intact. " if not problems else "")
        + f"Proofs of time: {proofs.get('bitcoin', 0)} on Bitcoin, {proofs.get('waiting', 0)} waiting for a block, "
          f"{proofs.get('missing', 0)} missing. Rules {start['rules_version']}"
        + (f", changed during the book: {', '.join(changed)}. " if changed else ", never changed. ")
        + f"Last settle {last['valuedate']}, calculated {pd.Timestamp(last['calculated_at']):%d-%m-%Y %H:%M} "
          f"({int(last['days_late'])} days later)."
    )


def _kpis(book: pd.DataFrame, cfg: dict, limits: dict) -> None:
    last = book.iloc[-1]
    k = st.columns(5)
    k[0].metric("Total net PnL", _fmt_usd(last["cum_pnl"]))
    k[1].metric("Last day", _fmt_usd(last["net_pnl"]))
    k[2].metric("Drawdown from peak", _fmt_usd(last["drawdown"]),
                f"{_fmt_usd(last['drawdown'] + cfg['dd_close'])} to the close", delta_color="off")
    k[3].metric("VaR95 into next settle", _fmt_usd(last["var95"]),
                f"{_fmt_pct(last['var_util'])} of {_fmt_usd(limits['limit'])}", delta_color="off")
    k[4].metric("Worst past day", _fmt_usd(last["worst_past_day"]),
                f"entries cut at {_fmt_usd(-limits['stress_limit'])}" if limits.get("stress_limit") else None,
                delta_color="off", help="Today's positions on every past day, without stops.")
    text = {"OK": "drawdown inside the limits.",
            "WARNING": f"drawdown beyond {_fmt_usd(-cfg['dd_warn'])}: check everything, rules do not change.",
            "STOPPED": f"drawdown reached {_fmt_usd(-cfg['dd_close'])}: positions closed at the next settle, no new trades."}
    note = "" if last["zone"] == "normal" else f" New entries today cut to {_fmt_pct(last['entry_scale'])} ({last['zone']})."
    st.markdown(f":{STATUS_COLORS[last['status']]}[**{last['status']}**]: {text[last['status']]}{note}")


def expected_contract(ticker: str, dataset: str, curve: pd.Series, day: pd.Timestamp) -> str:
    """Contract an order of `day` should be filled on, from the roll calendar: M2, or M1/M12 for ts112.

    curve: contracts (MMYYYY) with a settle on `day`. The fill is at the next settle, so a roll on that day counts.
    Example, 28-12-2026: RB Jan-27 rolls that day -> M1 Feb-27, M2 '032027'.
    """
    fill_day = day + pd.offsets.BDay(1)
    curve = curve.drop_duplicates()
    ahead = curve[next_roll_dates(ticker, curve) > fill_day]        # M2 and later on the fill day
    if ahead.empty:
        return ""
    held = pd.PeriodIndex(pd.to_datetime(ahead, format="%m%Y"), freq="M").min()
    if dataset == "outright":
        return held.strftime("%m%Y")
    near = (held - 1).strftime("%m%Y")
    return f"{near}/{far_leg(near, dataset)}"


def _orders(orders: pd.DataFrame, prices: pd.DataFrame, limits: dict, last_day: pd.Timestamp) -> None:
    st.subheader("Orders for the next settle")
    today = orders[orders["day"] == last_day] if len(orders) else orders
    if today.empty:
        st.info("No order: nothing to do at the next settle unless a stop or a target is passed.")
        return
    settles = prices[prices["valuedate"] == last_day.strftime("%d-%m-%Y")]
    datasets = {f"{ln['strategy']}/{ln['param_set']}": ln.get("dataset", limits["dataset"]) for ln in limits["lines"]}
    today = today.assign(line=_short(today["line"]))
    contracts = [expected_contract(t, datasets[ln], settles.loc[settles["ticker"] == t, "matkey"], last_day)
                 for t, ln in zip(today["ticker"], today["line"])]
    view = today.assign(contract=contracts)[
        ["action", "reason", "line", "ticker", "contract", "lots", "lots_requested", "signal_value", "entry_var",
         "line_budget"]].astype({"lots_requested": "Int64"})
    st.dataframe(view.rename(columns={
        "action": "Action", "reason": "Reason", "line": "Strategy", "ticker": "Ticker",
        "contract": "Expected contract", "lots": "Lots", "lots_requested": "Before limits",
        "signal_value": "Signal", "entry_var": "VaR (price)", "line_budget": "Budget $"}),
        width="stretch", hide_index=True,
        column_config={"Signal": PRICE_FORMAT, "VaR (price)": PRICE_FORMAT, "Budget $": USD_FORMAT})
    st.caption("Expected contract comes from the roll calendar, it is not in the sealed file. "
               "The contract really traded is written at the fill, in Open positions.")


def _positions(positions: pd.DataFrame, last_day: pd.Timestamp) -> None:
    st.subheader("Open positions")
    today = positions[positions["day"] == last_day] if len(positions) else positions
    if today.empty:
        st.info("The book is flat.")
        return
    view = today.assign(line=_short(today["line"]))[
        ["line", "ticker", "matkey", "lots", "entry_date", "days_held", "entry_price", "settle", "sl_level", "tp_level",
         "open_pnl", "var_standalone", "var_component"]]
    names = {"line": "Strategy", "ticker": "Ticker", "matkey": "Contract", "lots": "Lots", "entry_date": "Entry",
             "days_held": "Days", "entry_price": "Entry price", "settle": "Settle", "sl_level": "SL", "tp_level": "TP",
             "open_pnl": "PnL $", "var_standalone": "Standalone VaR $", "var_component": "Component VaR $"}
    st.dataframe(view.rename(columns=names).style.map(_pnl_color, subset=["PnL $"]), width="stretch", hide_index=True,
                 column_config={**{c: PRICE_FORMAT for c in ("Entry price", "Settle", "SL", "TP")},
                                **{c: USD_FORMAT for c in ("PnL $", "Standalone VaR $", "Component VaR $")}})
    st.caption("SL and TP are prices of the contract held now. A pair has them on the PnL of its two legs, "
               "written on the first row, so its price levels are empty.")


def _equity(book: pd.DataFrame, cfg: dict, name: str) -> None:
    st.subheader("PnL and drawdown")
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.6, 0.4], vertical_spacing=0.06)
    mode = "lines+markers" if len(book) < 60 else "lines"
    fig.add_scatter(x=book["day"], y=book["cum_pnl"], name="Net PnL", mode=mode, line=dict(color="#1f77b4"), row=1, col=1)
    fig.add_scatter(x=book["day"], y=book["drawdown"], name="Drawdown", mode=mode, fill="tozeroy",
                    line=dict(color="#d62728"), row=2, col=1)
    for level, color, text in ((-cfg["dd_warn"], "#ff7f0e", "warning"), (-cfg["dd_close"], "#e0a3ff", "book closed")):
        fig.add_hline(y=level, line=dict(color=color, dash="dash", width=1.5), annotation_text=text,
                      annotation_position="top left", row=2, col=1)
    fig.update_yaxes(tickformat="$,.0f")
    fig.update_yaxes(range=[-1.1 * cfg["dd_close"], 0.05 * cfg["dd_close"]], row=2, col=1)
    fig.update_xaxes(tickformat="%d %b %Y")
    if len(book) < 10:                       # one tick per day, no hours
        fig.update_xaxes(tickvals=book["day"])
    fig.update_layout(height=460, margin=dict(l=10, r=10, t=20, b=10), hovermode="x unified", showlegend=False)
    st.plotly_chart(fig, width="stretch", key=f"live_equity_{name}")


def _trades(trades: pd.DataFrame, name: str) -> None:
    st.subheader("Log of the operations")
    if trades.empty:
        st.info("No operation yet.")
        return
    actions = st.pills("Show", sorted(trades["action"].unique()), selection_mode="multi", key=f"live_actions_{name}",
                       label_visibility="collapsed")
    view = trades[trades["action"].isin(actions)] if actions else trades
    view = view.iloc[::-1][["trade_date", "signal_date", "line", "trade_id", "action", "reason", "ticker", "matkey", "lots",
                            "price", "net_pnl", "cost", "sl_level", "tp_level", "lots_requested", "signal_value",
                            "entry_var", "adj_pnl"]].astype({"lots_requested": "Int64"})
    money = ("cost", "net_pnl", "adj_pnl")
    st.dataframe(view.style.map(_pnl_color, subset=["net_pnl"]), width="stretch", hide_index=True,
                 column_config={**{c: USD_FORMAT for c in money},
                                **{c: PRICE_FORMAT for c in ("price", "signal_value", "entry_var", "sl_level", "tp_level")}})
    st.caption("Newest first. net_pnl is the result of the whole trade after costs, on the row that closes it. "
               "adj_pnl: revised settles, or the step from settle to SL / TP level of a pair.")


def _days(name: str, book: pd.DataFrame) -> None:
    with st.expander("Days, delays and proofs"):
        proofs = {f.name: proof_status(f) for f in day_folders(name)}
        view = book.assign(proof=book["day"].dt.strftime("%Y-%m-%d").map(proofs))[
            ["valuedate", "net_pnl", "adjust_pnl", "cum_pnl", "drawdown", "var95", "zone", "status", "price_status",
             "calculated_at", "days_late", "rules_version", "proof"]].iloc[::-1]
        st.dataframe(view, width="stretch", hide_index=True, column_config={
            c: USD_FORMAT for c in ("net_pnl", "adjust_pnl", "cum_pnl", "drawdown", "var95")})
        st.caption(f"Files: data/paper/{name}/. To check a day without this code, drop its seal.json and seal.json.ots "
                   "on opentimestamps.org.")


def _book_tab(name: str, cfg: dict) -> None:
    if not day_folders(name):
        st.info(f"The first settle of this book is {cfg['start']}. The daily job writes it as soon as the prices are in.")
        return
    book = _load(name, "book")
    last_day = book["day"].iloc[-1]
    _seal_line(name, book)
    limits = load_book_config(cfg["book"], cfg["variant"])
    _kpis(book, cfg, limits)
    _orders(_load(name, "orders"), _load(name, "prices"), limits, last_day)
    _positions(_load(name, "positions"), last_day)
    _equity(book, cfg, name)
    _trades(_load(name, "trades"), name)
    _days(name, book)


def render_live_book_section() -> None:
    books = load_live_config()["live_books"]
    names = sorted(books, key=lambda n: "warmup" in n)          # the track record first
    for tab, name in zip(st.tabs(names), names):
        with tab:
            _book_tab(name, books[name])
