import streamlit as st

from dash_pages import get_pages


def render_sidebar():
    st.sidebar.title("Energy Dashboard")
    st.sidebar.caption("Market prices and fundamentals")

    return st.navigation(
        get_pages(),
        position="sidebar",
    )