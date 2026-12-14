# CMR — Oil-market data & analytics

Offline-first Python project for oil-market decision making. Two workstreams feed one Streamlit dashboard:

1. **Prices** — futures curves, spreads and risk/technical analytics for WTI (`CL`), Brent (`B`), ULSD (`HO`) and RBOB (`RB`).
2. **Supply & demand (S&D)** — EIA (weekly and monthly) and JODI data, building towards a global oil balance.

## Quick start (repo root, `.venv` active)

```powershell
pip install -r requirements.txt
python -m runners.run_prices_pipeline   # prices: fetch → backup → standardize → spreads → roll-adjust → vol/VaR → technicals
python -m runners.run_snd_pipeline      # S&D: EIA + JODI fetchers
streamlit run dashboard/app.py          # dashboard
```

Imports are absolute from the repo root, so run modules with `python -m` from the root.

## Repository layout

```text
.
├── analytics/        # var_vol.py (rolling vol + historical VaR), technicals.py (SMA, MACD, RSI)
├── calculators/      # time_spreads.py, geo_spreads.py (locational), crack_spreads.py, roll_adjust.py
├── config/           # futures.yaml, expiry.yaml, spreads.yaml, analytics.yaml, eia.yaml, jodi.yaml
├── dashboard/        # Streamlit app (see Dashboard)
├── fetchers/
│   ├── prices/       # fetch_finzdata.py (daily), fetch_eia_historical.py (one-off backfill, run by hand)
│   └── snd/eia|jodi/ # demand, production, inventories, weekly (detailed) balance, yields
├── standardizers/    # stdize_finzdata.py, stdize_eia_historical.py → standard columns
├── runners/          # run_prices_pipeline.py, run_snd_pipeline.py
├── utils/            # paths.py, savers.py, google_sheets.py, backup_raw_prices.py
├── useful_info/      # domain notes on EIA/JODI series and balance identities
└── data/             # git-ignored runtime data (see Data layout)
```

Every stage exposes a `run_*()` function; runners call them in dependency order.

## Prices pipeline

| Step | Module | What it does |
|---|---|---|
| Fetch | `fetch_finzdata.py` | FinzData returns a rolling window only, so new rows are **appended** to `raw.parquet` (lost rows can't be re-downloaded). |
| Backup | `utils/backup_raw_prices.py` | Copies each root's `raw.parquet` to a Google Sheet (one tab per root). Guarded: a root is skipped if the local file lost rows the sheet has. A failure only warns. |
| Standardize | `stdize_finzdata.py` | Raw → standard columns. |
| Spreads | `geo_spreads.py`, `crack_spreads.py`, `time_spreads.py` | Locational `B_CL`, cracks `RB_CL`/`HO_CL` (USD/gal ×42 → USD/bbl), time spreads `ts12`, `ts26`, `tsJJ`, `tsDD`. |
| Roll-adjust | `roll_adjust.py` | Roll 3 weekdays (Mon–Fri) before last trade date; spreads roll on the earliest-expiring leg. |
| Analytics | `var_vol.py`, `technicals.py` | Rolling vol (unannualized std of daily abs changes) and 95% 1-day historical VaR; SMA 5/10/20, MACD 12/26/9, RSI 14. Windows from `analytics.yaml`. |

**EIA historical backfill (one-off, run by hand):** `fetch_eia_historical.py` + `stdize_eia_historical.py` pull NYMEX settlements for CL/RB/HO, M1–M4 (EIA stopped publishing after 05-04-2024). Matkeys are derived from exchange expiry rules and validated against `expiry.yaml`. Output in `px/eia_historical/` is never overwritten. Note: EIA's M1 rolls at expiry, ours 3 weekdays before, so the two M1 series differ around expiries.

**Domain rules:** exchange holidays aren't handled in the roll; if a roll date lacks both legs, the calculator falls back to the latest earlier date with both prices and reports it.

## S&D pipeline

`run_snd_pipeline` pulls, in order:

- **EIA monthly:** demand, inventories, production, and **PSM refinery yields** (`fetch_eia_yields.py`: gasoline/distillate/jet, from 2021, full re-pull each run).
- **EIA weekly:** weekly balance and the **detailed WPSR balance** (stocks, demand, refining, crude balance inputs).
- **JODI:** closing stocks and production.

Results are saved locally under `data/eia/` and `data/jodi/` and pushed to Google Sheets. Provider retrieval, source-specific cleaning and balance calculations stay separate, so new providers don't touch the analysis layer.

## Dashboard

`dashboard/app.py` → `sidebar.py` → `dash_pages.py` → `pages/`. Shared code in `dash_utils/`:
`loaders.py` (cached with `st.cache_data`, refreshed when a file changes), `transforms.py` (pure pandas calcs), `charts.py`, `sections.py`, `snd_sections.py`.

| Section | Page | Content |
|---|---|---|
| PDOs | Brent, WTI, RBOB, ULSD | Curves, spreads, technicals and risk metrics |
| S&D | US Weekly | **Stocks** (levels vs ±2σ bands, 4Y seasonality, deviation, days of cover), **Demand** (4WMA, seasonal), **Refining** (runs, utilisation, yields with a proxy check vs EIA PSM), **Crude balance** (balance table, decomposition, adjustment). Trade tab: coming next. |
| S&D | Overview | Placeholder for the global balance |

## Data layout (git-ignored)

```text
data/tickers/<ticker>/px/
├── fixed/           # raw.parquet, outright, oi, volume, ts12, ts26, tsJJ, tsDD
├── radj/            # roll-adjusted outright + spreads
├── vol/ var/        # rolling risk metrics
├── sma/ macd/ rsi/  # technicals
└── eia_historical/  # CL/RB/HO only: raw + standardized EIA backfill
data/eia/{weekly,weekly/detailed,monthly}/   data/jodi/
```

Tickers: roots `CL`, `B`, `HO`, `RB` and spreads `B_CL`, `RB_CL`, `HO_CL`.
Standard columns, in order: `valuedate, asof, type, matkey, mseries, value, uom` (`valuedate` = `DD-MM-YYYY` string, `matkey` = `MMYYYY`, `mseries` = curve position). Save through `utils/savers.py`, never `df.to_parquet` directly.

## Configuration & secrets

YAML in `config/` drives roots, expiries, spreads, metrics and S&D series: add new items there, not in code.
Secrets live in the local `.env` (never committed). Variable names:

| Variable | Used for |
|---|---|
| `FINZDATA_API_KEY` | Futures prices |
| `EIA_API_KEY` | EIA S&D and EIA historical prices |
| `CMR_SND_SHEET_ID`, `CMR_EIA_WEEKLY_SHEET_ID`, `CMR_EIA_WEEKLY_DETAILED_SHEET_ID` | S&D Google Sheets |
| `CMR_BACKUP_SHEET_ID` | Raw prices backup sheet |

Google OAuth/service-account JSON files sit in the repo root and are git-ignored. Commit code, config and docs; never data or secrets.
