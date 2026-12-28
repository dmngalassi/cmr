"""Money Flow → Index Roll page: BCOM / S&P GSCI roll vs open interest (models/index_roll.py).

Reads data/models/index_roll/live/<T>/{daily,rolls,price_study}.parquet and config/index_roll.yaml.
Spec: models/MODELS.md §2.

Excess = OI change over business days 5-9 minus the normal pace of the same contract
(mean of business days 2-4 and 10-12, × 5). Index lots cannot be observed directly.
"""

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from dash_utils.loaders import load_index_roll
from models.index_roll import load_index_roll_config, monthly_oi, roll_pair


SOURCE = "live"
TICKERS = [("CL", "WTI"), ("B", "Brent"), ("RB", "RBOB"), ("HO", "ULSD")]
NAMES = dict(TICKERS)
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
BLUE, ORANGE, GREY = "#257de0", "#f47230", "#8a8a86"
BAND = "rgba(138, 138, 134, 0.15)"
LAST_BDAY = 15


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def load_all() -> dict[str, dict[str, pd.DataFrame]] | None:
    """{ticker: {table: data}}, or None (with a message) when the model has not run yet."""
    try:
        return {ticker: {table: load_index_roll(SOURCE, ticker, table) for table in ("daily", "rolls", "price_study")}
                for ticker, _ in TICKERS}
    except FileNotFoundError as error:
        st.info(f"{error}. Run: python -m runners.run_daily --only index_roll --force")
        return None


def _label(matkey: str) -> str:
    """'032027' -> 'Mar27'."""
    return f"{MONTHS[int(matkey[:2]) - 1]}{matkey[4:]}"


def _t_stat(values: pd.Series) -> float:
    values = values.dropna()
    return values.mean() / (values.std() / np.sqrt(len(values))) if len(values) > 2 else np.nan


def _t_diff(a: pd.Series, b: pd.Series) -> float:
    """Welch t-stat of mean(a) - mean(b)."""
    a, b = a.dropna(), b.dropna()
    if min(len(a), len(b)) < 3:
        return np.nan
    return (a.mean() - b.mean()) / np.sqrt(a.var() / len(a) + b.var() / len(b))


@st.cache_data(show_spinner=False)
def _monthly(daily: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Excess per month x contract. bcom_month = BCOM rolls this product in that month."""
    out = monthly_oi(daily, cfg)
    out["year"] = out["month"].dt.year
    out["roll_month"] = out["month"].astype(str)
    out["bcom_month"] = out.groupby("roll_month")["bcom_role"].transform(lambda role: (role != "none").any())
    return out.drop(columns="month")


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------

def render_latest_rolls(tables: dict) -> None:
    """Latest roll of each index for the four products."""
    rows = []
    for ticker, name in TICKERS:
        for index, group in tables[ticker]["rolls"].groupby("index"):
            last = group.iloc[-1]
            rows.append({
                "Product": name, "Index": index, "Month": last["roll_month"], "Status": last["status"],
                "Sold": _label(last["sold_matkey"]), "Bought": _label(last["bought_matkey"]),
                "Expected net (k lots)": last["exp_lots_net"] / 1e3,
                "OI excess sold (k lots)": last["excess_sold"] / 1e3,
                "OI excess bought (k lots)": last["excess_bought"] / 1e3,
                "M4-M7 (k lots)": last["control_m4_m7"] / 1e3,
            })
    st.subheader("Latest roll")
    st.dataframe(pd.DataFrame(rows).style.format(precision=1, na_rep="n/a"), hide_index=True, width="stretch")
    st.caption("OI excess = OI change on business days 5-9 minus the normal pace of the same contract. "
               "A roll stays provisional until business day 12.")


def render_index_roll_controls(tables: dict) -> tuple[str, tuple[int, int]]:
    """Product and year range, shared by the tabs."""
    years = tables["CL"]["daily"]["valuedate"].dt.year
    left, right = st.columns([1, 2])
    ticker = left.radio("Product", [t for t, _ in TICKERS], format_func=NAMES.get, horizontal=True,
                        key="index_roll_ticker")
    chosen = right.slider("Years", int(years.min()), int(years.max()), (int(years.min()), int(years.max())),
                          key="index_roll_years")
    return ticker, chosen


# ---------------------------------------------------------------------------
# Open interest
# ---------------------------------------------------------------------------

def _bday_profile(daily: pd.DataFrame, bcom_months: set[str], unit: str) -> go.Figure:
    """Mean daily OI change by business day, same M position, BCOM roll months vs the others."""
    data = daily[daily["bday"] <= LAST_BDAY].copy()
    data["value"] = (data["oi_chg"] / 1e3 if unit == "k lots"
                     else 100 * data["oi_chg"] / (data["oi"] - data["oi_chg"]).where(lambda x: x > 0))
    rolls = data["valuedate"].dt.strftime("%Y-%m").isin(bcom_months)
    control = data[data["mseries"] >= 4].groupby("bday")["value"].mean()
    fig = make_subplots(rows=1, cols=3, shared_yaxes=True, horizontal_spacing=0.03,
                        subplot_titles=["M1 (sold)", "M2 (GSCI buys, every month)", "M3 (BCOM buys)"])
    for col in (1, 2, 3):
        position = data["mseries"] == col
        for name, series, color, dash in (
            ("BCOM roll months", data[position & rolls].groupby("bday")["value"].mean(), BLUE, "solid"),
            ("Other months", data[position & ~rolls].groupby("bday")["value"].mean(), ORANGE, "solid"),
            ("M4-M7, all months", control, GREY, "dot"),
        ):
            fig.add_trace(go.Scatter(x=series.index, y=series, name=name, legendgroup=name, showlegend=col == 1,
                                     mode="lines", line=dict(color=color, width=2, dash=dash),
                                     hovertemplate="%{y:.2f}"), 1, col)
        fig.add_vrect(x0=4.5, x1=9.5, fillcolor=BAND, line_width=0, layer="below", row=1, col=col)
        fig.add_hline(y=0, line_color=GREY, line_width=1, row=1, col=col)
    fig.update_xaxes(title_text="Business day", dtick=2, showgrid=False)
    fig.update_yaxes(title_text=f"Daily OI change ({unit})", col=1)
    fig.update_layout(height=400, hovermode="x unified", margin=dict(t=60, b=40),
                      legend=dict(orientation="h", y=-0.22))
    return fig


def _excess_table(tables: dict, years: tuple[int, int], cfg: dict) -> pd.DataFrame:
    """Mean excess per roll (k lots), BCOM roll months vs the others, on the same M position."""
    rows = []
    for ticker, name in TICKERS:
        data = _monthly(tables[ticker]["daily"], cfg)
        data = data[data["year"].between(*years)].assign(excess=lambda d: d["excess"] / 1e3)
        control = data[data["mseries"] >= 4].groupby(["roll_month", "bcom_month"], as_index=False)["excess"].mean()
        groups = [(f"M{m}", data[data["mseries"] == m]) for m in (1, 2, 3)] + [("M4-M7", control)]
        for label, group in groups:
            roll, other = group.loc[group["bcom_month"], "excess"], group.loc[~group["bcom_month"], "excess"]
            rows.append({"Product": name, "Contract": label, "BCOM roll months": roll.mean(), "t (roll)": _t_stat(roll),
                         "Other months": other.mean(), "t (other)": _t_stat(other),
                         "Difference": roll.mean() - other.mean(), "t (difference)": _t_diff(roll, other)})
    return pd.DataFrame(rows)


def _expected_vs_observed(rolls: pd.DataFrame) -> go.Figure:
    fig = go.Figure()
    for column, name, color in (("excess_sold", "OI excess, sold contract", ORANGE),
                                ("excess_bought", "OI excess, bought contract", BLUE)):
        fig.add_trace(go.Bar(x=rolls["roll_month"], y=rolls[column] / 1e3, name=name, marker_color=color,
                             hovertemplate="%{y:.1f}"))
    for sign, show in ((1, True), (-1, False)):
        fig.add_trace(go.Scatter(x=rolls["roll_month"], y=sign * rolls["exp_lots_net"] / 1e3, mode="markers",
                                 name="Expected net lots (±)", legendgroup="exp", showlegend=show,
                                 marker=dict(color=GREY, size=8, symbol="line-ew", line=dict(width=2, color=GREY)),
                                 hovertemplate="%{y:.1f}"))
    fig.update_xaxes(type="category", nticks=16, showgrid=False)
    fig.update_yaxes(title_text="k lots per roll")
    fig.update_layout(height=400, barmode="group", bargap=0.2, hovermode="x unified",
                      margin=dict(t=20, b=40), legend=dict(orientation="h", y=-0.22))
    return fig


def render_oi_section(tables: dict, ticker: str, years: tuple[int, int]) -> None:
    cfg = load_index_roll_config()
    daily = tables[ticker]["daily"]
    daily = daily[daily["valuedate"].dt.year.between(*years)]
    rolls = tables[ticker]["rolls"]
    rolls = rolls[rolls["roll_month"].str[:4].astype(int).between(*years)]
    bcom_months = set(rolls.loc[rolls["index"] == "BCOM", "roll_month"])

    st.subheader(f"{NAMES[ticker]}: OI change by business day")
    unit = st.radio("Unit", ["k lots", "% of OI"], horizontal=True, key="index_roll_unit")
    st.plotly_chart(_bday_profile(daily, bcom_months, unit), width="stretch")
    st.caption("Shaded = business days 5-9. Contracts are fixed at the start of the month, so M3 stays the same contract "
               "through the roll. BCOM sells M1 and buys M3 in its roll months; GSCI sells M1 and buys M2 every month.")

    st.subheader("OI excess per roll, all products (k lots)")
    table = _excess_table(tables, years, cfg)
    st.dataframe(table.style.format(precision=1, na_rep="n/a"), hide_index=True, width="stretch",
                 height=35 * (len(table) + 1) + 3)
    st.caption("Same M position in both columns, so the comparison is not distorted by the shape of the curve. "
               "|t| above 2 = unlikely to be noise. M4-M7 are the contracts neither index trades.")

    st.subheader(f"{NAMES[ticker]}: expected vs observed")
    index = st.radio("Index", ["BCOM", "GSCI"], horizontal=True, key="index_roll_index")
    chosen = rolls[rolls["index"] == index]
    st.plotly_chart(_expected_vs_observed(chosen), width="stretch")
    st.caption(f"Expected net lots = AUM × weight / contract value × {cfg['net_share']:.0%} (net share of index exposure, "
               "CFTC 2014-15, an assumption). Empty where no AUM figure was published. "
               "Observed OI includes everyone who rolls on the same days.")


# ---------------------------------------------------------------------------
# Price
# ---------------------------------------------------------------------------

def _price_table(study: pd.DataFrame) -> pd.DataFrame:
    rows = []
    groups = [("M1-M2", "GSCI rolls (every month)", study[study["spread"] == "M1-M2"]),
              ("M1-M3", "BCOM rolls", study[(study["spread"] == "M1-M3") & study["bcom_rolls"]]),
              ("M1-M3", "BCOM does not roll", study[(study["spread"] == "M1-M3") & ~study["bcom_rolls"]])]
    for spread, months, group in groups:
        row = {"Spread": spread, "Months": months, "Rolls": len(group)}
        for phase in ("before", "during", "after"):
            row[f"{phase.capitalize()} (c/bbl)"] = 100 * group[phase].mean()
            row[f"t ({phase})"] = _t_stat(group[phase])
        pattern = (group["before"] < 0) & (group["during"] < 0) & (group["after"] > 0)
        row["Weakens then recovers (%)"] = 100 * pattern.mean() if len(group) else np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def render_price_section(tables: dict, ticker: str, years: tuple[int, int]) -> None:
    cfg = load_index_roll_config()
    end = cfg["price_study"]["end"]
    study = tables[ticker]["price_study"]
    study = study[study["roll_month"].str[:4].astype(int).between(*years)]
    if study.empty:
        st.info(f"No price data in this range: the price study stops at {end}.")
        return

    st.subheader(f"{NAMES[ticker]}: spread before, during and after the roll")
    st.dataframe(_price_table(study).style.format(precision=1, na_rep="n/a"), hide_index=True, width="stretch")
    st.caption(f"Mean change of the spread (near minus far, same contracts). Before = {cfg['price_study']['before_days']} "
               "trading days to business day 4, during = business days 5-9, after = next 5 trading days (3 for WTI). "
               f"Prices stop at {end} on purpose: later years are kept unseen for future tests.")

    st.subheader(f"{NAMES[ticker]}: does a bigger OI shift move the spread more?")
    label = st.radio("Roll", ["M1-M3 (BCOM)", "M1-M2 (GSCI)"], horizontal=True, key="index_roll_spread")
    spread, index = label[:5], label[7:-1]
    rolls = tables[ticker]["rolls"]
    rolls = rolls[rolls["index"] == index].assign(shift=lambda d: (d["excess_bought"] - d["excess_sold"]) / 2e3)
    data = study[study["spread"] == spread].merge(rolls[["roll_month", "shift"]], on="roll_month").dropna()
    fig = go.Figure(go.Scatter(x=data["shift"], y=100 * data["during"], mode="markers", text=data["roll_month"],
                               marker=dict(color=BLUE, size=9, line=dict(width=1, color="white")),
                               hovertemplate="%{text}<br>OI shift %{x:.1f}k lots<br>Spread %{y:.0f} c/bbl<extra></extra>"))
    fig.add_hline(y=0, line_color=GREY, line_width=1)
    fig.add_vline(x=0, line_color=GREY, line_width=1)
    fig.update_xaxes(title_text="OI shifted from the sold to the bought contract (k lots)", showgrid=False)
    fig.update_yaxes(title_text=f"{spread} change, business days 5-9 (c/bbl)")
    fig.update_layout(height=420, margin=dict(t=20, b=40), showlegend=False)
    st.plotly_chart(fig, width="stretch")
    rank_corr = data["shift"].rank().corr(data["during"].rank())
    limit = 2 / np.sqrt(max(len(data), 1))
    verdict = ("larger than noise alone would give: rolls with a bigger OI shift came with a "
               + ("weaker" if rank_corr < 0 else "stronger") + " spread"
               if abs(rank_corr) > limit else "too small to be told apart from zero")
    st.caption(f"Rank correlation {rank_corr:.2f} on {len(data)} rolls (noise band about ±{limit:.2f}): {verdict}. "
               "The OI shift is only known on business day 12, after the move, so this is not a signal by itself.")

    st.info("**No trading edge found (test of 28-12-2026, in-sample 2016-22, all four products).** "
            "Trading the reversal after the roll gave a Sharpe of 0.30, and -0.32 without 2020. "
            "Random calendars reach 0.58 by luck (95th percentile). This box is a fixed record, it does not update.")


# ---------------------------------------------------------------------------
# Calendar, weights, AUM
# ---------------------------------------------------------------------------

def _calendar_table(ticker: str, year: int, cfg: dict) -> pd.DataFrame:
    rows = []
    for index, index_cfg in cfg["indices"].items():
        first, last = index_cfg["roll_days"]
        row = {"Index": index, "Business days": f"{first}-{last}"}
        for month in range(1, 13):
            pair = roll_pair(index_cfg["held"][ticker], year, month)
            row[MONTHS[month - 1]] = f"{_label(pair[0])[:3]} > {_label(pair[1])[:3]}" if pair else "-"
        rows.append(row)
    return pd.DataFrame(rows)


def render_calendar_section(tables: dict, ticker: str) -> None:
    cfg = load_index_roll_config()
    last_year = int(tables["CL"]["daily"]["valuedate"].dt.year.max())
    years = list(range(last_year + 1, cfg["first_year"] - 1, -1))

    st.subheader(f"{NAMES[ticker]}: roll calendar")
    year = st.selectbox("Year", years, index=1, key="index_roll_year")
    st.dataframe(_calendar_table(ticker, year, cfg), hide_index=True, width="stretch")
    st.caption("Sold > bought contract in each month, 20% per day over the official business days.")

    st.subheader(f"{NAMES[ticker]}: weight in the index (%)")
    weights = {index: pd.Series({y: w.get(ticker) for y, w in index_cfg["weights"].items()}, dtype=float)
               for index, index_cfg in cfg["indices"].items()}
    fig = go.Figure()
    for (index, series), color in zip(weights.items(), (BLUE, ORANGE)):
        fig.add_trace(go.Scatter(x=series.index, y=series, name=index, mode="lines+markers",
                                 line=dict(color=color, width=2), marker=dict(size=8), hovertemplate="%{y:.2f}%"))
    fig.update_xaxes(dtick=1, showgrid=False)
    fig.update_yaxes(title_text="% of index", rangemode="tozero")
    fig.update_layout(height=360, hovermode="x unified", margin=dict(t=20, b=40), legend=dict(orientation="h", y=-0.18))
    st.plotly_chart(fig, width="stretch")
    st.caption("GSCI 2017 is an estimate (mean of 2016 and 2018).")

    st.subheader("Published AUM (USD bn)")
    aum = pd.DataFrame([{"Index": index, "Date": date, "AUM (USD bn)": value}
                        for index, index_cfg in cfg["indices"].items() for date, value in index_cfg["aum"].items()])
    st.dataframe(aum.style.format({"AUM (USD bn)": "{:.1f}"}), hide_index=True)
    st.caption("BCOM counts long plus short exposure, swaps included. Between two figures the model interpolates; "
               "after the last BCOM figure it keeps it constant. GSCI has one published figure. "
               "Sources are in config/index_roll.yaml.")

    missing = [f"{index} {y}" for index, index_cfg in cfg["indices"].items()
               for y in (last_year, last_year + 1) if ticker not in (index_cfg["weights"].get(y) or {})]
    if missing:
        st.warning(f"Weights missing in config/index_roll.yaml: {', '.join(missing)}. Expected lots stay empty.")
