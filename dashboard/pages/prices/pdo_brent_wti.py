import streamlit as st

from dash_utils.sections import (
    render_radj_section,
    render_shape_section,
    render_technicals_risk_section,
)


st.title("Brent-WTI PDO")

render_radj_section("B_CL")
render_shape_section("B_CL", "Brent-WTI")
render_technicals_risk_section("B_CL", "Brent-WTI")
