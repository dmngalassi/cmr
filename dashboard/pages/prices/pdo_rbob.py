import streamlit as st

from dash_utils.sections import (
    render_radj_section,
    render_shape_section,
)


st.title("RBOB PDO")

render_radj_section("RB")
render_shape_section("RB", "RBOB")