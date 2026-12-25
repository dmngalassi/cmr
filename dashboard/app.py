import sys
from pathlib import Path

import streamlit as st

# Streamlit only adds dashboard/ to the import path. The pages also need the repo root
# (utils, refining, models): VS Code adds it through .env, Streamlit Cloud does not.
ROOT = str(Path(__file__).resolve().parents[1])
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from sidebar import render_sidebar


st.set_page_config(
    page_title="Energy Dashboard",
    page_icon="🛢️",
    layout="wide",
)

selected_page = render_sidebar()
selected_page.run()