import streamlit as st

from dash_utils.cta_sections import (
    CTA_TICKERS,
    render_cta_controls,
    render_cta_cross_section,
    render_cta_section,
)


st.title("CTA positioning")

source, combo, index_kind = render_cta_controls()

if combo is not None:
    render_cta_cross_section(source, combo, index_kind)

    for tab, (ticker, product_name) in zip(st.tabs([name for _, name in CTA_TICKERS]), CTA_TICKERS):
        with tab:
            render_cta_section(ticker, product_name, source, combo, index_kind)
