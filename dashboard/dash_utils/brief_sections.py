"""Morning Brief page, read top to bottom in five minutes: one question per block.

  1. What moved?             oil moves, largest first, and the macro strip
  2. Why?                    a few headlines by theme
  3. Do fundamentals agree?  last EIA weekly data
  4. What about my book?     estimate of the open paper trades
  5. What is next?           next events
  6. What do I think?        the note of the day

Yahoo prices and headlines are shown and never saved. The only file written is data/brief/views.jsonl, one line per
note, append only: a note is never changed or deleted from here.
"""

import json
from datetime import datetime

import pandas as pd
import streamlit as st

from analytics.brief import load_brief_config, run_brief
from analytics.brief_agenda import ROME, run_agenda
from analytics.brief_book import load_open_trades, run_book_estimate
from dash_utils.loaders import load_eia_weekly
from dash_utils.transforms import to_series, weekly_metrics
from fetchers.brief.fetch_news import run_fetch_news
from utils.paths import get_data_root

UNITS = {"pct": "%", "bp": " bp", "abs": ""}
GREEN, RED = "color: #2ca02c", "color: #d62728"
TTL = 60 * load_brief_config()["cache_minutes"]


@st.cache_data(show_spinner="Reading Yahoo...", ttl=TTL)
def _brief(symbols: tuple) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    return run_brief(list(symbols))


@st.cache_data(show_spinner="Reading headlines...", ttl=TTL)
def _news() -> tuple[pd.DataFrame, list[str]]:
    return run_fetch_news(load_brief_config()["news"])


# ------------------------------------------------------------------ formats
def _fmt(value: float, decimals: int, signed: bool = False, unit: str = "") -> str:
    if pd.isna(value):
        return ""
    return f"{value:{'+' if signed else ''},.{decimals}f}{unit}"


def _fmt_change(value: float, row: pd.Series) -> str:
    decimals = {"pct": 2, "bp": 0}.get(row["change"], row["decimals"])
    return _fmt(value, decimals, signed=True, unit=UNITS[row["change"]])


def _fmt_usd(value: float, signed: bool = False) -> str:
    """-119042 -> '-$119k'."""
    if pd.isna(value):
        return "n/a"
    sign = "-" if value < 0 else "+" if signed else ""
    return f"{sign}${abs(value) / 1000:,.0f}k"


def _color(text: str) -> str:
    return GREEN if text.startswith("+") else RED if text.startswith("-") else ""


def _show(view: pd.DataFrame, colored: list[str]) -> None:
    st.dataframe(view.style.map(_color, subset=colored), width="stretch", hide_index=True)


# ------------------------------------------------------------------ 1. what moved
def _oil_table(data: pd.DataFrame, threshold: float) -> None:
    names = [f"{r['name']} M1-M2" if r["group"] == "Curve M1-M2" else r["name"] for _, r in data.iterrows()]
    big = data[["chg_1d_sigma", "since_settle_sigma"]].abs().max(axis=1) >= threshold
    view = pd.DataFrame({
        "Market": [f"● {n}" if b else n for n, b in zip(names, big)],
        "Contract": data["contract"].to_numpy(),
        "Settle": [_fmt(r["settle"], r["decimals"]) for _, r in data.iterrows()],
        "1d": [_fmt_change(r["chg_1d"], r) for _, r in data.iterrows()],
        "1d in σ": [_fmt(v, 1, signed=True) for v in data["chg_1d_sigma"]],
        "5d": [_fmt_change(r["chg_5d"], r) for _, r in data.iterrows()],
        "Delayed price": [_fmt(r["now"], r["decimals"]) for _, r in data.iterrows()],
        "Since settle": [_fmt_change(r["since_settle"], r) for _, r in data.iterrows()],
    })
    if data["now"].isna().all():
        view = view.drop(columns=["Delayed price", "Since settle"])
    _show(view, [c for c in ("1d", "1d in σ", "5d", "Since settle") if c in view])


def _what_moved(table: pd.DataFrame | None, notes: list[str], cfg: dict) -> None:
    st.subheader("1. What moved?")
    if table is None:
        st.info("No prices.")
        return
    settles, times = table["settle_date"].dropna(), table["now_time"].dropna()
    st.caption((f"Last settle {settles.max():%d-%m-%Y}. " if len(settles) else "")
               + (f"Delayed prices up to {max(times).tz_convert(ROME):%d-%m-%Y %H:%M} Rome time. " if len(times)
                  else "No trade after the last settle. ")
               + "Source: Yahoo, for reading only.")
    if notes:
        st.warning("Check before you trust these numbers:\n\n- " + "\n- ".join(notes))

    oil, macro = table[table["group"] != "Macro"], table[table["group"] == "Macro"]
    size = oil[["chg_1d_sigma", "since_settle_sigma"]].abs().max(axis=1)
    oil = oil.loc[size.sort_values(ascending=False, na_position="last").index]
    top, threshold = int(cfg["top_moves"]), float(cfg["alert_sigma"])
    _oil_table(oil.head(top), threshold)
    with st.expander(f"Other {len(oil) - top} oil markets"):
        _oil_table(oil.iloc[top:], threshold)
    st.caption(f"Largest move first. ● = {threshold:g}σ or more, σ = std of the last {cfg['sigma_days']} daily changes. "
               "Changes are on the same contract, so a roll is never a move. RBOB and ULSD in USD/gal, the rest in USD/bbl.")

    for column, (_, r) in zip(st.columns(len(macro)), macro.iterrows()):
        live = pd.notna(r["now"])
        column.metric(r["name"], _fmt(r["now"] if live else r["settle"], r["decimals"]) or "n/a",
                      _fmt_change(r["since_settle"] if live else r["chg_1d"], r) or None, delta_color="off",
                      help="Change since the last close." if live else "Change of the last session.")


# ------------------------------------------------------------------ 2. why
def _why(cfg: dict) -> None:
    st.subheader("2. Why?")
    news, failed = _news()
    if failed:
        st.caption("Not read: " + ", ".join(failed))
    if news.empty:
        st.info("No oil headline in the last hours.")
        return
    for theme, rows in news.groupby("theme", sort=False):
        st.markdown(f"**{theme}**\n" + "\n".join(
            f"- [{_plain(r.title)}]({r.link.replace(')', '%29').replace(' ', '%20')}) "
            f":gray[{r.source}, {r.time.tz_convert(ROME):%d-%m %H:%M}]" for r in rows.itertuples()))


def _plain(title: str) -> str:
    """Escape the characters that Streamlit markdown would read as formatting ($ starts a formula)."""
    for mark in "\\[]$*_`:~":
        title = title.replace(mark, "\\" + mark)
    return title


# ------------------------------------------------------------------ 3. fundamentals
def _fundamentals(cfg: dict) -> None:
    st.subheader("3. Do US fundamentals agree?")
    spec = cfg["us_fundamentals"]
    years, rows, weeks = int(spec["years"]), [], []
    for row in spec["rows"]:
        try:
            series = to_series(load_eia_weekly(row["flow"]), row["series"], row["scale"]).dropna(subset=["value"])
        except FileNotFoundError as error:
            st.info(str(error))
            return
        if series.empty:
            continue
        m, d = weekly_metrics(series, years=years, trend_weeks=4), row["decimals"]
        weeks.append(series["valuedate"].max())
        rows.append({"US weekly": row["name"], "Level": _fmt(m["latest"], d, unit=f" {row['unit']}"),
                     "Week change": _fmt(m["ww"], d, signed=True), f"vs {years}y average": _fmt(m["vs_avg"], d, signed=True)})
    if not rows:
        st.info("No EIA weekly data.")
        return
    path = get_data_root() / "eia" / "weekly" / "detailed" / "stocks.parquet"
    age = (datetime.now() - datetime.fromtimestamp(path.stat().st_mtime)).days
    badge = ":green[**New.**] " if age < int(spec["new_days"]) and (datetime.now() - min(weeks)).days < 9 else ""
    st.caption(f"{badge}EIA, week ending {min(weeks):%d-%m-%Y}. Detail in US Weekly.")
    _show(pd.DataFrame(rows), ["Week change", f"vs {years}y average"])


# ------------------------------------------------------------------ 4. my book
def _book(legs: pd.DataFrame, orders: dict, prices: pd.DataFrame | None) -> None:
    st.subheader("4. What about my book?")
    waiting = {name: n for name, n in orders.items() if n}
    if waiting:
        st.markdown("Orders for the next settle: " + ", ".join(f"**{n}** in {name}" for name, n in waiting.items()))
    if legs.empty:
        st.info("No open trade.")
        return
    if prices is None:
        st.info("No prices: see Live Book for the last sealed day.")
        return
    table = run_book_estimate(legs, prices)
    for name, rows in table.groupby("book", sort=False):
        sealed = legs.loc[legs["book"] == name, "sealed"].iloc[0]
        st.markdown(f"**{name}**: {_fmt_usd(rows['change'].sum(min_count=len(rows)), signed=True)} since the settle of {sealed:%d-%m-%Y}")
        _show(pd.DataFrame({
            "Trade": rows["trade"],
            "Change": [_fmt_usd(v, signed=True) for v in rows["change"]],
            "To the stop": ["passed" if v <= 0 else _fmt_usd(v) for v in rows["to_stop"]],
            "To the target": ["passed" if v <= 0 else _fmt_usd(v) for v in rows["to_target"]],
        }), ["Change"])
    st.caption("Estimate at the newest Yahoo price. It leaves out exits, rolls and costs after the sealed day: "
               "the official number is in Live Book.")


# ------------------------------------------------------------------ 5. agenda
def _agenda(cfg: dict) -> None:
    st.subheader("5. What is next?")
    events, finished = run_agenda(cfg["agenda"])
    st.markdown("\n".join(
        f"- **{r.when.tz_convert(ROME):%a %d-%m}**" + (f", {r.when.tz_convert(ROME):%H:%M}" if r.has_time else "") + f": {r.name_}"
        for r in events.rename(columns={"name": "name_"}).itertuples()))
    st.caption("Rome time." + (f" No dates left for {', '.join(finished)}: update config/brief.yaml." if finished else ""))


# ------------------------------------------------------------------ 6. my view
def _views_path():
    return get_data_root() / "brief" / "views.jsonl"


def read_views() -> pd.DataFrame:
    path = _views_path()
    if not path.exists():
        return pd.DataFrame()
    return pd.DataFrame([json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()])


def add_view(text: str, table: pd.DataFrame | None) -> None:
    """Append one note with the outright prices seen when it was written."""
    prices = {}
    if table is not None:
        for _, r in table[table["group"] == "Oil"].iterrows():
            price = r["now"] if pd.notna(r["now"]) else r["settle"]
            if pd.notna(price):
                prices[f"{r['name']} {r['contract']}"] = round(float(price), 4)
    path = _views_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"written_at": f"{datetime.now():%Y-%m-%d %H:%M}", "view": text, "prices": prices},
                      ensure_ascii=False)
    with path.open("a", encoding="utf-8") as file:
        file.write(line + "\n")


def _view(table: pd.DataFrame | None) -> None:
    st.subheader("6. What do I think?")
    with st.form("brief_view", clear_on_submit=True):
        text = st.text_area("What I expect, and what would prove me wrong", height=100, key="brief_view_text")
        if st.form_submit_button("Save") and text.strip():
            add_view(text.strip(), table)
            st.success("Saved.")
    views = read_views()
    if views.empty:
        return
    with st.expander(f"Past views ({len(views)})"):
        for _, note in views.iloc[::-1].head(20).iterrows():
            with st.container(border=True):
                st.caption(f"{pd.Timestamp(note['written_at']):%d-%m-%Y %H:%M}. "
                           + ", ".join(f"{k} {v:g}" for k, v in note["prices"].items()))
                st.text(note["view"])


def render_morning_brief_section() -> None:
    cfg = load_brief_config()
    if st.button("Refresh", icon=":material/refresh:", key="brief_refresh"):
        _brief.clear()
        _news.clear()
    legs, orders = load_open_trades()
    table, prices, notes = None, None, []
    try:
        table, prices, notes = _brief(tuple(sorted(set(legs["symbol"]))) if len(legs) else ())
    except Exception as error:                       # Yahoo is not official: the rest of the page must still work
        st.error(f"Yahoo prices are not available now: {error}")

    _what_moved(table, notes, cfg)
    _why(cfg)
    left, right = st.columns(2, gap="large")
    with left:
        _fundamentals(cfg)
    with right:
        _book(legs, orders, prices)
    _agenda(cfg)
    _view(table)
