import streamlit as st

from sidebar import render_sidebar


st.set_page_config(
    page_title="Energy Dashboard",
    page_icon="🛢️",
    layout="wide",
)

selected_page = render_sidebar()
selected_page.run()