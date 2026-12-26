"""Data browser: pick any price file on disk, read it as a table, plot one slice of it.

Read-only. The selectors mirror the disk: source / ticker / px / folder / file, so new
tickers, folders and datasets show up on their own.
"""
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from dash_utils.loaders import list_price_files, list_price_sources, list_tickers, load_price_file
from dash_utils.transforms import RANGE_OPTIONS, get_range_start


RAW_FIELDS = ["close", "open", "high", "low", "volume", "open_interest"]
STALE_DAYS = 7  # a live file not rewritten for longer than this gets a warning


def _maturity(matkey: pd.Series) -> pd.Series:
    """'012027' -> 2027-01-01, so contracts sort by date and not by text."""
    return pd.to_datetime(matkey, format="%m%Y", errors="coerce")


def _contract_label(matkey: str) -> str:
    """'012027' -> 'Jan27 (012027)'."""
    return f"{pd.to_datetime(matkey, format='%m%Y'):%b%y} ({matkey})"


def _browser_table(data: pd.DataFrame) -> pd.DataFrame:
    """Newest valuedate first, then the front of the curve first.

    Raw provider files have no valuedate, matkey or mseries: the first two are built from
    date, month and year, and rows sort by maturity instead of mseries.
    """
    table = data.copy()

    if "valuedate" not in table.columns and "date" in table.columns:
        table = table.rename(columns={"date": "valuedate"})
    if "matkey" not in table.columns and {"month", "year"} <= set(table.columns):
        matkey = table["month"].astype(str).str.zfill(2) + table["year"].astype(str)
        table["matkey"] = matkey
        first = ["valuedate", "matkey"]
        table = table[first + [column for column in table.columns if column not in first]]

    table["_maturity"] = _maturity(table["matkey"])
    curve_order = "mseries" if "mseries" in table.columns else "_maturity"
    table = table.sort_values(["valuedate", curve_order], ascending=[False, True])
    return table.drop(columns="_maturity").reset_index(drop=True)


def _select_file() -> tuple[str, str, Path] | None:
    """Source / ticker / folder / file selectors. Returns (source, ticker, path)."""
    source_col, ticker_col, folder_col, file_col = st.columns(4)

    with source_col:
        source = st.selectbox("Source", list_price_sources(), key="browser_source")
    if source is None:
        st.info("No price data found under data/prices.")
        return None

    with ticker_col:
        ticker = st.selectbox("Ticker", list_tickers(source), key="browser_ticker")
    files = list_price_files(ticker, source) if ticker else {}
    if not files:
        st.info("No parquet files for this selection.")
        return None

    folders = list(files)
    with folder_col:
        folder = st.selectbox(
            "Folder (px/...)",
            folders,
            index=folders.index("fixed") if "fixed" in folders else 0,
            key="browser_folder",
        )

    names = list(files[folder])
    with file_col:
        name = st.selectbox(
            "File",
            names,
            index=names.index("outright") if "outright" in names else 0,
            key="browser_file",
        )

    return source, ticker, files[folder][name]


def _show_lines(data: pd.DataFrame, x: str, y: str, color: str, title: str, unit: str) -> None:
    """One line per selected mseries, contract or day."""
    hover = [c for c in ("matkey", "mseries") if c in data.columns and c not in (x, color)]
    fig = px.line(
        data,
        x=x,
        y=y,
        color=color,
        markers=len(data) <= 150,
        hover_data=hover,
        title=title,
    )
    fig.update_layout(
        xaxis_title="Value date" if x == "valuedate" else "Curve position",
        yaxis_title=unit,
        hovermode="x unified",
        legend_title=None,
    )
    if x == "maturity":
        fig.update_xaxes(title="Contract maturity", tickformat="%b%y")
    st.plotly_chart(fig, width="stretch")


def _render_time_series(table: pd.DataFrame, by: str, value: str, title: str, unit: str) -> None:
    """History of one or more curve positions (mseries) or contracts (matkey)."""
    pick_col, range_col = st.columns(2)

    with pick_col:
        if by == "mseries":
            options = sorted(table["mseries"].unique())
            picked = st.multiselect(
                "mseries",
                options,
                default=options[:1],
                format_func=lambda m: f"M{m}",
                key="browser_mseries",
            )
        else:
            options = sorted(table["matkey"].unique(), key=lambda k: (k[2:], k[:2]))
            picked = st.multiselect(
                "matkey",
                options,
                default=[table["matkey"].iloc[0]],  # front contract on the latest day
                format_func=_contract_label,
                key="browser_matkey",
            )

    with range_col:
        range_label = st.radio(
            "Data range",
            RANGE_OPTIONS,
            index=RANGE_OPTIONS.index("1Y"),
            horizontal=True,
            key="browser_range",
        )

    if not picked:
        st.info(f"Pick at least one {by}.")
        return

    data = table[table[by].isin(picked)].dropna(subset=[value]).sort_values("valuedate")
    if data.empty:
        st.info("No observations for this selection.")
        return

    # The range counts back from the last day of the selection, so expired contracts still show.
    start = get_range_start(data["valuedate"].max(), range_label)
    if start is not None:
        data = data[data["valuedate"] >= start]

    label = (lambda m: f"M{m}") if by == "mseries" else _contract_label
    data = data.assign(line=data[by].map(label))
    _show_lines(data, "valuedate", value, "line", title, unit)


def _render_curve(table: pd.DataFrame, value: str, title: str, unit: str) -> None:
    """Whole curve on one or more days."""
    days = list(table["valuedate"].drop_duplicates())  # already newest first
    picked = st.multiselect(
        "Day",
        days,
        default=days[:1],
        format_func=lambda d: f"{d:%d-%m-%Y}",
        key="browser_day",
    )
    if not picked:
        st.info("Pick at least one day.")
        return

    data = table[table["valuedate"].isin(picked)].dropna(subset=[value])
    data = data.assign(
        line=data["valuedate"].dt.strftime("%d-%m-%Y"),
        maturity=_maturity(data["matkey"]),
    )
    _show_lines(data, "maturity", value, "line", title, unit)


def render_data_browser_section() -> None:
    """File selectors, then the table next to a chart of the same file."""
    selection = _select_file()
    if selection is None:
        return
    source, ticker, path = selection

    data = load_price_file(path)
    if data.empty:
        st.info("This file is empty.")
        return
    table = _browser_table(data)

    # A selection that does not exist in this file (e.g. M18 on a M1-M12 file) goes back to its default.
    for key, column in (("mseries", "mseries"), ("matkey", "matkey"), ("day", "valuedate")):
        state_key = f"browser_{key}"
        if state_key in st.session_state and column in table.columns:
            if not set(st.session_state[state_key]) <= set(table[column]):
                del st.session_state[state_key]

    first_day, last_day = table["valuedate"].min(), table["valuedate"].max()
    relative_path = "/".join(path.parts[path.parts.index("data"):])
    st.caption(
        f"`{relative_path}` · {len(table):,} rows · {first_day:%d-%m-%Y} to {last_day:%d-%m-%Y}"
    )
    # File time, not last valuedate: tsDD and tsJJ stop for months every year by design.
    written = pd.Timestamp(path.stat().st_mtime, unit="s")
    if source == "live" and (pd.Timestamp.now() - written).days > STALE_DAYS:
        st.warning(f"The daily run has not updated this file since {written:%d-%m-%Y}: old leftover?")

    table_col, chart_col = st.columns(2)

    with table_col:
        st.dataframe(
            table,
            hide_index=True,
            width="stretch",
            height=560,
            column_config={
                "valuedate": st.column_config.DateColumn("valuedate", format="DD-MM-YYYY"),
                "year": st.column_config.NumberColumn("year", format="%d"),
            },
        )

    with chart_col:
        views = ["mseries", "matkey", "day"] if "mseries" in table.columns else ["matkey", "day"]
        view_col, field_col = st.columns(2)
        with view_col:
            view = st.radio("View by", views, horizontal=True, key="browser_view")

        if "value" in table.columns:
            value = "value"
        else:  # raw provider file: one column per field
            fields = [field for field in RAW_FIELDS if field in table.columns]
            with field_col:
                value = st.selectbox("Field", fields, key="browser_field")

        unit = str(table["uom"].iloc[0]) if "uom" in table.columns else value
        title = f"{ticker} {path.parent.name}/{path.stem} ({source})"

        if view == "day":
            _render_curve(table, value, title, unit)
        else:
            _render_time_series(table, view, value, title, unit)
