import streamlit as st

from dash_utils.refining_sections import (
    render_refining_attribution,
    render_refining_compare,
    render_refining_controls,
    render_refining_eia_check,
    render_refining_header,
    render_refining_margin,
    render_refining_mode_switch,
    render_refining_plant,
    render_refining_scorecard,
)


st.title("US Refining")
render_refining_header()

setup = render_refining_controls()

if setup is not None:
    render_refining_scorecard(setup)

    sections = {
        "Margin": render_refining_margin,
        "Why it moved": render_refining_attribution,
        "Diesel or gasoline": render_refining_mode_switch,
        "Compare setups": render_refining_compare,
        "Inside the plant": render_refining_plant,
        "Model vs EIA": render_refining_eia_check,
    }
    for tab, render in zip(st.tabs(list(sections)), sections.values()):
        with tab:
            render(setup)
