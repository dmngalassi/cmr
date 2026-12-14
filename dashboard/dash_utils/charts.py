import plotly.express as px
import streamlit as st
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots


def show_price_timeseries(data, title, y_axis_title):
    """Display an interactive price time-series chart."""
    if data.empty:
        st.info("No observations are available for this selection.")
        return

    fig = px.line(
        data,
        x="valuedate",
        y="value",
        markers=True,
        hover_data=["matkey", "mseries"],
        title=title,
    )

    fig.update_layout(
        xaxis_title="Value date",
        yaxis_title=y_axis_title,
        hovermode="x unified",
    )

    st.plotly_chart(fig, width="stretch")

def show_forward_curve(data, title, y_axis_title, as_of_date):
    """Plot forward-curve snapshots with maturity labels on the x-axis."""
    if data.empty:
        st.info("No curve observations are available for this selection.")
        return

    plot_data = data.copy()
    plot_data["matkey"] = plot_data["matkey"].astype(str).str.zfill(6)
    plot_data["_maturity_date"] = pd.to_datetime(
        plot_data["matkey"],
        format="%m%Y",
    )

    fig = px.line(
    plot_data,
    x="_maturity_date",
    y="value",
    color="snapshot",
    markers=True,
    custom_data=["mseries"],
    title=f"{title}<br><sup>As of {as_of_date:%d-%m-%Y}</sup>",
    )

    fig.update_traces(
        hovertemplate="M%{customdata[0]}<br>Value: %{y:.3f}<extra></extra>"
    )

    maturity_dates = sorted(plot_data["_maturity_date"].dropna().unique())

    fig.update_xaxes(
        title="Contract maturity",
        tickmode="array",
        tickvals=maturity_dates,
        ticktext=[
            pd.Timestamp(maturity).strftime("%b%y")
            for maturity in maturity_dates
        ],
        tickangle=45,
        automargin=True,
    )

    fig.update_layout(
        yaxis_title=y_axis_title,
        hovermode="x unified",
        legend_title="Curve date",
    )

    st.plotly_chart(fig, width="stretch")

def show_price_sma_rsi(
    price_data,
    sma_data_by_period,
    rsi_data,
    title,
    price_unit,
    rsi_period,
):
    """Plot price and SMA lines above RSI, using a shared date axis."""
    if price_data.empty:
        st.info("No price observations are available for this selection.")
        return

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        row_heights=[0.72, 0.28],
        subplot_titles=("Price and moving averages", f"RSI{rsi_period}"),
    )

    fig.add_trace(
        go.Scatter(
            x=price_data["valuedate"],
            y=price_data["value"],
            mode="lines",
            name="Roll-adjusted price",
        ),
        row=1,
        col=1,
    )

    for period, sma_data in sma_data_by_period.items():
        if sma_data.empty:
            continue

        fig.add_trace(
            go.Scatter(
                x=sma_data["valuedate"],
                y=sma_data["value"],
                mode="lines",
                name=f"SMA{period}",
                line=dict(dash="dash"),
            ),
            row=1,
            col=1,
        )

    if not rsi_data.empty:
        fig.add_trace(
            go.Scatter(
                x=rsi_data["valuedate"],
                y=rsi_data["value"],
                mode="lines",
                name=f"RSI{rsi_period}",
                showlegend=False,
            ),
            row=2,
            col=1,
        )

    fig.add_hline(
        y=70,
        line_dash="dash",
        line_color="gray",
        row=2,
        col=1,
    )
    fig.add_hline(
        y=30,
        line_dash="dash",
        line_color="gray",
        row=2,
        col=1,
    )

    fig.update_yaxes(title_text=price_unit, row=1, col=1)
    fig.update_yaxes(
        title_text="RSI",
        range=[0, 100],
        row=2,
        col=1,
    )
    fig.update_xaxes(title_text="Value date", row=2, col=1)

    fig.update_layout(
        title=title,
        hovermode="x unified",
        height=650,
        legend_title="Series",
    )

    st.plotly_chart(fig, width="stretch")



# ---------------------------------------------------------------------------
# Generic level / seasonal charts (S&D and any [valuedate, value] series)
# ---------------------------------------------------------------------------

CURRENT_YEAR_COLOR = "#d62728"
MONTH_LABELS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
AVERAGE_COLOR = "#7f7f7f"
BAND_FILL = "rgba(127, 127, 127, 0.18)"
HISTORY_COLORS = ["#c6dbef", "#9ecae1", "#6baed6", "#3182bd", "#08519c",
                  "#08306b", "#4a1486", "#6a51a3", "#807dba", "#9e9ac8"]


def _add_month_axis(fig, week_range):
    """Add a top x-axis with month labels over a week-of-year bottom axis.

    Month ticks sit at the ISO week in which each month starts (approx.:
    (day of year of the 1st − 1) / 7 + 1, using a non-leap year).
    """
    tickvals = [
        (pd.Timestamp(year=2023, month=month, day=1).dayofyear - 1) / 7 + 1
        for month in range(1, 13)
    ]
    # Invisible trace so the second axis is drawn.
    fig.add_trace(go.Scatter(
        x=list(week_range), y=[None, None], xaxis="x2",
        showlegend=False, hoverinfo="skip",
    ))
    fig.update_layout(
        xaxis2=dict(
            overlaying="x",
            side="top",
            range=list(week_range),
            tickmode="array",
            tickvals=tickvals,
            ticktext=MONTH_LABELS,
            showgrid=False,
        ),
        margin=dict(t=90),
    )


def show_level_with_bands(
    data,
    title,
    y_axis_title,
    band_label="±2σ",
    value_label="Level",
):
    """Plot a level series with its moving average and volatility bands.

    `data` columns: valuedate, value, ma, upper, lower.
    """
    if data.empty:
        st.info("No observations are available for this selection.")
        return

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=data["valuedate"], y=data["upper"],
        mode="lines", line=dict(width=0),
        name=f"Upper {band_label}", showlegend=False,
    ))
    fig.add_trace(go.Scatter(
        x=data["valuedate"], y=data["lower"],
        mode="lines", line=dict(width=0),
        fill="tonexty", fillcolor=BAND_FILL,
        name=f"MA {band_label}",
    ))
    fig.add_trace(go.Scatter(
        x=data["valuedate"], y=data["ma"],
        mode="lines", line=dict(color=AVERAGE_COLOR, dash="dash"),
        name="Moving average",
    ))
    fig.add_trace(go.Scatter(
        x=data["valuedate"], y=data["value"],
        mode="lines", line=dict(color=CURRENT_YEAR_COLOR, width=2),
        name=value_label,
    ))

    fig.update_layout(
        title=title,
        xaxis_title="Value date",
        yaxis_title=y_axis_title,
        hovermode="x unified",
        legend=dict(orientation="h", y=-0.2),
    )
    st.plotly_chart(fig, width="stretch")


def show_seasonal(seasonal, title, y_axis_title, show_band=True):
    """Plot one line per year by ISO week, history average dashed, min–max band.

    `seasonal` is the output of transforms.build_seasonal_frame.
    """
    current_year = seasonal.attrs.get("current_year")
    hist_years = seasonal.attrs.get("history_years", [])

    if current_year is None or seasonal.drop(columns=["avg", "min", "max"]).dropna(how="all").empty:
        st.info("No observations are available for this selection.")
        return

    weeks = seasonal.index
    n_hist = len(hist_years)
    fig = go.Figure()

    if show_band and n_hist:
        fig.add_trace(go.Scatter(
            x=weeks, y=seasonal["max"],
            mode="lines", line=dict(width=0),
            name=f"{n_hist}Y max", showlegend=False,
        ))
        fig.add_trace(go.Scatter(
            x=weeks, y=seasonal["min"],
            mode="lines", line=dict(width=0),
            fill="tonexty", fillcolor=BAND_FILL,
            name=f"{n_hist}Y range",
        ))

    for index, year in enumerate(hist_years):
        fig.add_trace(go.Scatter(
            x=weeks, y=seasonal[year],
            mode="lines",
            line=dict(width=1.2, color=HISTORY_COLORS[index % len(HISTORY_COLORS)]),
            name=str(year),
        ))

    if n_hist:
        fig.add_trace(go.Scatter(
            x=weeks, y=seasonal["avg"],
            mode="lines", line=dict(color=AVERAGE_COLOR, dash="dash", width=2),
            name=f"{n_hist}Y avg",
        ))

    fig.add_trace(go.Scatter(
        x=weeks, y=seasonal[current_year],
        mode="lines+markers", line=dict(color=CURRENT_YEAR_COLOR, width=3),
        marker=dict(size=4),
        name=str(current_year),
    ))

    fig.update_layout(
        title=title,
        xaxis_title="Week of year",
        yaxis_title=y_axis_title,
        hovermode="x unified",
        legend=dict(orientation="h", y=-0.2),
    )
    fig.update_xaxes(range=[1, 52])
    _add_month_axis(fig, (1, 52))
    st.plotly_chart(fig, width="stretch")


def show_deviation(deviation, title, y_axis_title, bullish_when="below"):
    """Bar chart of current-year deviation from the seasonal average.

    `deviation` columns: week, value. Bars are green when bullish for price:
    below zero for stocks (bullish_when="below"), above zero for demand
    (bullish_when="above").
    """
    if deviation.empty:
        st.info("No observations are available for this selection.")
        return

    bullish_sign = 1 if bullish_when == "above" else -1
    colors = [
        "#2ca02c" if value * bullish_sign > 0 else CURRENT_YEAR_COLOR
        for value in deviation["value"]
    ]
    fig = go.Figure(go.Bar(
        x=deviation["week"], y=deviation["value"],
        marker_color=colors,
        name="Deviation",
        hovertemplate="Week %{x}<br>%{y:,.1f}<extra></extra>",
    ))
    fig.add_hline(y=0, line_color=AVERAGE_COLOR)
    fig.update_layout(
        title=title,
        xaxis_title="Week of year",
        yaxis_title=y_axis_title,
        showlegend=False,
    )
    fig.update_xaxes(range=[0.5, 52.5])
    _add_month_axis(fig, (0.5, 52.5))
    st.plotly_chart(fig, width="stretch")


def show_surprise(surprise, title, y_axis_title):
    """Actual weekly change (bars) vs seasonal-average change (line).

    `surprise` columns: week, actual, avg, surprise.
    """
    data = surprise.dropna(subset=["actual"])
    if data.empty:
        st.info("No observations are available for this selection.")
        return

    n_hist = len(surprise.attrs.get("history_years", []))
    current_year = surprise.attrs.get("current_year", "")

    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=data["week"], y=data["actual"],
        marker_color=CURRENT_YEAR_COLOR, opacity=0.75,
        customdata=data[["surprise"]],
        name=f"{current_year} change",
        hovertemplate=(
            "Actual: %{y:,.1f}<br>Surprise: %{customdata[0]:+,.1f}<extra></extra>"
        ),
    ))
    fig.add_trace(go.Scatter(
        x=surprise["week"], y=surprise["avg"],
        mode="lines+markers", line=dict(color=AVERAGE_COLOR, dash="dash"),
        marker=dict(size=4),
        name=f"{n_hist}Y avg change",
        hovertemplate="Avg: %{y:,.1f}<extra></extra>",
    ))
    fig.add_hline(y=0, line_color=AVERAGE_COLOR)
    fig.update_layout(
        title=title,
        xaxis_title="Week of year",
        yaxis_title=y_axis_title,
        hovermode="x unified",
        legend=dict(orientation="h", y=-0.2),
    )
    fig.update_xaxes(range=[0.5, 52.5])
    _add_month_axis(fig, (0.5, 52.5))
    st.plotly_chart(fig, width="stretch")


# ---------------------------------------------------------------------------
# Scorecard table
# ---------------------------------------------------------------------------

BULLISH_RGB = (44, 160, 44)
BEARISH_RGB = (214, 39, 40)


def _price_impact_color(value, center, scale, bullish_when="below"):
    """Colour a cell by price impact relative to `center`.

    bullish_when="below": below center is green (e.g. stocks).
    bullish_when="above": above center is green (e.g. demand).
    Opacity grows with distance from center, capped at 0.6.
    """
    if pd.isna(value) or not scale:
        return ""
    distance = value - center
    alpha = min(abs(distance) / scale, 1.0) * 0.6
    is_bullish = distance > 0 if bullish_when == "above" else distance < 0
    red, green, blue = BULLISH_RGB if is_bullish else BEARISH_RGB
    return f"background-color: rgba({red}, {green}, {blue}, {alpha:.2f})"


def show_scorecard(
    table,
    formats,
    centers,
    neutral_rows=(),
    caption=None,
    bullish_when="below",
    scale_group_column=None,
    row_bullish_when=None,
    height="auto",
):
    """Display a coloured summary table.

    table: DataFrame indexed by row label (e.g. product).
    formats: {column: format string}, e.g. {"w/w": "{:+,.1f}"}.
    centers: {column: neutral value} for coloured columns. Columns not in
        `centers` are left uncoloured.
    bullish_when: "below" (default, stocks) colours values below the center
        green; "above" (demand) colours values above the center green.
    neutral_rows: row labels never coloured (e.g. SPR, where a draw is bearish).
    height: "auto" sizes the table to show every row without scrolling;
        pass an int (pixels) or None for Streamlit's default.
    row_bullish_when: optional {row: "above" | "below"} overriding
        `bullish_when` for specific rows (e.g. a balance table where more
        supply is bearish but more runs is bullish).
    scale_group_column: optional column (e.g. "Unit") whose values group rows;
        colour intensity is then scaled within each group, so rows in % are
        not washed out by rows in kb/d.
    """
    if table.empty:
        st.info("No observations are available for this selection.")
        return

    colored_rows = [row for row in table.index if row not in neutral_rows]

    def color_column(column):
        center = centers[column.name]
        if scale_group_column is None:
            groups = {row: "all" for row in table.index}
        else:
            groups = table[scale_group_column].to_dict()

        scales = {}
        for group in set(groups.values()):
            group_rows = [
                row for row in colored_rows if groups[row] == group
            ]
            reference = table.loc[group_rows, column.name]
            scales[group] = (reference - center).abs().max()

        return [
            _price_impact_color(
                value,
                center,
                scales[groups[row]],
                (row_bullish_when or {}).get(row, bullish_when),
            )
            if row in colored_rows
            else ""
            for row, value in column.items()
        ]

    styler = table.style.format(formats, na_rep="—")
    colored_columns = [column for column in centers if column in table.columns]
    if colored_columns:
        styler = styler.apply(color_column, subset=colored_columns, axis=0)

    if height == "auto":
        height = 35 * (len(table) + 1) + 3  # header + rows, no scroll
    if height is None:
        st.dataframe(styler, width="stretch")
    else:
        st.dataframe(styler, width="stretch", height=height)
    if caption:
        st.caption(caption)


def show_raw_and_ma(data, title, y_axis_title, ma_label="4WMA"):
    """Plot a noisy raw series (thin) with its moving average (bold).

    `data` columns: valuedate, value, ma.
    """
    if data.empty:
        st.info("No observations are available for this selection.")
        return

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=data["valuedate"], y=data["value"],
        mode="lines", line=dict(color=AVERAGE_COLOR, width=1),
        opacity=0.6, name="Weekly",
    ))
    fig.add_trace(go.Scatter(
        x=data["valuedate"], y=data["ma"],
        mode="lines", line=dict(color=CURRENT_YEAR_COLOR, width=2.5),
        name=ma_label,
    ))
    fig.update_layout(
        title=title,
        xaxis_title="Value date",
        yaxis_title=y_axis_title,
        hovermode="x unified",
        legend=dict(orientation="h", y=-0.2),
    )
    st.plotly_chart(fig, width="stretch")


def show_inputs_vs_capacity(data, title, y_axis_title):
    """Plot gross inputs against capacity, shading the spare capacity.

    `data` columns: valuedate, inputs, capacity.
    """
    if data.empty:
        st.info("No observations are available for this selection.")
        return

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=data["valuedate"], y=data["capacity"],
        mode="lines", line=dict(color=AVERAGE_COLOR, dash="dash"),
        name="Capacity",
    ))
    fig.add_trace(go.Scatter(
        x=data["valuedate"], y=data["inputs"],
        mode="lines", line=dict(color=CURRENT_YEAR_COLOR, width=2),
        fill="tonexty", fillcolor=BAND_FILL,
        name="Gross inputs",
    ))
    fig.update_layout(
        title=title,
        xaxis_title="Value date",
        yaxis_title=y_axis_title,
        hovermode="x unified",
        legend=dict(orientation="h", y=-0.2),
    )
    st.plotly_chart(fig, width="stretch")


def show_proxy_check(comparison, title, y_axis_title):
    """Plot an official monthly series against our proxy.

    `comparison` columns: valuedate, proxy, official, diff.
    """
    if comparison.empty:
        st.info("No overlapping months between the proxy and the official data.")
        return

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=comparison["valuedate"], y=comparison["official"],
        mode="lines+markers", line=dict(color=AVERAGE_COLOR, width=2),
        marker=dict(size=4),
        name="EIA PSM (official)",
    ))
    fig.add_trace(go.Scatter(
        x=comparison["valuedate"], y=comparison["proxy"],
        mode="lines+markers", line=dict(color=CURRENT_YEAR_COLOR, dash="dash"),
        marker=dict(size=4),
        customdata=comparison[["diff"]],
        name="Weekly proxy (monthly avg)",
        hovertemplate="%{y:.1f}<br>Diff: %{customdata[0]:+.2f} pp<extra></extra>",
    ))
    fig.update_layout(
        title=title,
        xaxis_title="Month",
        yaxis_title=y_axis_title,
        hovermode="x unified",
        legend=dict(orientation="h", y=-0.2),
    )
    st.plotly_chart(fig, width="stretch")


def show_contributions(contributions, total, title, y_axis_title, total_label="Total"):
    """Stacked bars of signed contributions with the total as a line.

    contributions: DataFrame indexed by date, one column per component.
    total: Series indexed by date (the sum the bars explain).
    """
    if contributions.empty:
        st.info("No observations are available for this selection.")
        return

    fig = go.Figure()
    for index, column in enumerate(contributions.columns):
        fig.add_trace(go.Bar(
            x=contributions.index, y=contributions[column],
            name=column,
            marker_color=HISTORY_COLORS[(index * 2 + 2) % len(HISTORY_COLORS)],
            hovertemplate=f"{column}: %{{y:+,.0f}}<extra></extra>",
        ))
    fig.add_trace(go.Scatter(
        x=total.index, y=total.values,
        mode="lines+markers",
        line=dict(color=CURRENT_YEAR_COLOR, width=2),
        name=total_label,
        hovertemplate=f"{total_label}: %{{y:+,.0f}}<extra></extra>",
    ))
    fig.add_hline(y=0, line_color=AVERAGE_COLOR)
    fig.update_layout(
        title=title,
        barmode="relative",
        xaxis_title="Week ending",
        yaxis_title=y_axis_title,
        hovermode="x unified",
        legend=dict(orientation="h", y=-0.2),
    )
    st.plotly_chart(fig, width="stretch")
