import streamlit as st


def get_pages():
    return {
        "Brief": [
            st.Page(
                "pages/brief/morning_brief.py",
                title="Morning Brief",
                icon=":material/wb_sunny:",
            ),
        ],
        "PDOs": [
            st.Page(
                "pages/prices/pdo_brent.py",
                title="Brent",
                icon=":material/euro:",
            ),
            st.Page(
                "pages/prices/pdo_wti.py",
                title="WTI",
                icon=":material/attach_money:",
                default=True,
            ),
            st.Page(
                "pages/prices/pdo_rbob.py",
                title="RBOB",
                icon=":material/local_gas_station:",
            ),
            st.Page(
                "pages/prices/pdo_ulsd.py",
                title="ULSD",
                icon=":material/delivery_truck_speed:",
            ),
            st.Page(
                "pages/prices/pdo_cracks.py",
                title="Cracks",
                icon=":material/factory:",
            ),
            st.Page(
                "pages/prices/pdo_brent_wti.py",
                title="Brent-WTI",
                icon=":material/compare_arrows:",
            ),
        ],
        "Supply & Demand": [
            st.Page(
                "pages/snd/us_weekly.py",
                title="US Weekly",
                icon=":material/flag:",
            ),
            st.Page(
                "pages/snd/us_refining.py",
                title="US Refining",
                icon=":material/factory:",
            ),
        ],
        "Money Flow": [
            st.Page(
                "pages/flow/cta.py",
                title="CTA",
                icon=":material/trending_up:",
            ),
            st.Page(
                "pages/flow/index_roll.py",
                title="Index Roll",
                icon=":material/autorenew:",
            ),
        ],
        "SST": [
            st.Page(
                "pages/sst/sst_results.py",
                title="BT Results",
                icon=":material/query_stats:",
            ),
        ],
        "Risk": [
            st.Page(
                "pages/risk/live_book.py",
                title="Live Book",
                icon=":material/play_circle:",
            ),
            st.Page(
                "pages/risk/risk_metrics.py",
                title="Risk Metrics",
                icon=":material/shield:",
            ),
            st.Page(
                "pages/risk/books.py",
                title="Books",
                icon=":material/account_balance_wallet:",
            ),
        ],
        "Data": [
            st.Page(
                "pages/browser/data_browser.py",
                title="Data Browser",
                icon=":material/table_view:",
            ),
        ],
    }
