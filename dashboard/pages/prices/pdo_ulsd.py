import streamlit as st

from dash_utils.sections import (
    render_radj_section,
    render_shape_section,
    render_technicals_risk_section,
)

st.title("ULSD PDO")

render_radj_section("HO")
render_shape_section("HO", "ULSD")
render_technicals_risk_section("HO", "ULSD")