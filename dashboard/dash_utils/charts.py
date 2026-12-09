import plotly.express as px
import streamlit as st
import pandas as pd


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