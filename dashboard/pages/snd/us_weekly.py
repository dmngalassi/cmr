import streamlit as st

from dash_utils.snd_sections import (
    render_us_crude_balance_section,
    render_us_demand_section,
    render_us_refining_section,
    render_us_stocks_section,
)


st.title("US Weekly Balance")
st.caption("Source: EIA Weekly Petroleum Status Report (detailed tables)")

stocks_tab, demand_tab, refining_tab, crude_tab, trade_tab = st.tabs(
    ["Stocks", "Demand", "Refining", "Crude balance", "Trade"]
)

with stocks_tab:
    render_us_stocks_section()

with demand_tab:
    render_us_demand_section()

with refining_tab:
    render_us_refining_section()

with crude_tab:
    render_us_crude_balance_section()

for tab in (trade_tab,):
    with tab:
        st.info("Coming next.")
