import streamlit as st

from dash_utils.book_sections import render_risk_metrics_section


st.title("Risk Metrics")

render_risk_metrics_section()
