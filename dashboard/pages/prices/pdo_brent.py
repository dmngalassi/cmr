import streamlit as st

from dash_utils.sections import (
    render_radj_section,
    render_shape_section,
    render_technicals_risk_section,
)


st.title("Brent PDO")

render_radj_section("B")
render_shape_section("B", "Brent")
render_technicals_risk_section("B", "Brent")