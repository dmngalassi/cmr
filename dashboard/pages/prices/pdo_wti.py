import streamlit as st

from dash_utils.sections import (
    render_radj_section,
    render_shape_section,
)


st.title("WTI PDO")

render_radj_section("CL")
render_shape_section("CL", "WTI")