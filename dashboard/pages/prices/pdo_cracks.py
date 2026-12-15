import streamlit as st

from dash_utils.sections import (
    render_radj_section,
    render_shape_section,
    render_technicals_risk_section,
)


st.title("Cracks PDO")

rbob_tab, ulsd_tab = st.tabs(["RBOB crack (RB_CL)", "ULSD crack (HO_CL)"])

with rbob_tab:
    render_radj_section("RB_CL")
    render_shape_section("RB_CL", "RBOB crack")
    render_technicals_risk_section("RB_CL", "RBOB crack")

with ulsd_tab:
    render_radj_section("HO_CL")
    render_shape_section("HO_CL", "ULSD crack")
    render_technicals_risk_section("HO_CL", "ULSD crack")
