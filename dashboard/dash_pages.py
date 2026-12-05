import streamlit as st


def get_pages():
    return {
        "Prices": [
            st.Page(
                "pages/prices/px_ovw.py",
                title="Overview",
                icon=":material/monitoring:",
                default=True,
            ),
        ],
        "Supply & Demand": [
            st.Page(
                "pages/snd/snd_ovw.py",
                title="Overview",
                icon=":material/oil_barrel:",
            ),
        ],
    }