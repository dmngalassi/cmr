import streamlit as st

from dash_utils.index_roll_sections import (
    load_all,
    render_calendar_section,
    render_index_roll_controls,
    render_latest_rolls,
    render_oi_section,
    render_price_section,
)


st.title("Index roll: BCOM and S&P GSCI")

tables = load_all()

if tables is not None:
    render_latest_rolls(tables)
    ticker, years = render_index_roll_controls(tables)
    oi_tab, price_tab, calendar_tab = st.tabs(["Open interest", "Price", "Calendar, weights and AUM"])
    with oi_tab:
        render_oi_section(tables, ticker, years)
    with price_tab:
        render_price_section(tables, ticker, years)
    with calendar_tab:
        render_calendar_section(tables, ticker)
