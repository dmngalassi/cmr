import streamlit as st

from dash_utils.snd_sections import render_us_stocks_section


st.title("US Weekly Balance")
st.caption("Source: EIA Weekly Petroleum Status Report (detailed tables)")

stocks_tab, demand_tab, refining_tab, crude_tab, trade_tab = st.tabs(
    ["Stocks", "Demand", "Refining", "Crude balance", "Trade"]
)

with stocks_tab:
    render_us_stocks_section()

for tab in (demand_tab, refining_tab, crude_tab, trade_tab):
    with tab:
        st.info("Coming next.")
