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

