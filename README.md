# CMR — Oil-market data & analytics

Offline-first Python project for oil-market decision making. Three layers feed one Streamlit dashboard:

1. **Prices** — futures curves, spreads and risk/technical analytics for WTI (`CL`), Brent (`B`), ULSD (`HO`) and RBOB (`RB`).
2. **Supply & demand (S&D)** — EIA (weekly and monthly) and JODI data, building towards a global oil balance.
3. **Research** — market-state models (CTA positioning vs CFTC COT), systematic strategies with IS/OOS backtests, and a risk-managed portfolio book.

## Quick start (repo root, `.venv` active)

```powershell
pip install -r requirements.txt
python -m runners.run_prices_pipeline   # daily prices: fetch → backup → standardize → spreads → roll-adjust → vol/VaR → technicals
python -m runners.run_snd_pipeline      # S&D: EIA + JODI fetchers
python -m runners.run_models            # COT fetch + CTA models (edit MODELS_TO_RUN)
python -m runners.run_strategies        # signals → backtest → IS report (edit STRATEGIES_TO_RUN)
python -m runners.run_book              # portfolio book: all variants + comparison (edit BOOKS_TO_RUN; needs run_strategies first)
streamlit run dashboard/app.py          # dashboard
```

Imports are absolute from the repo root, so run modules with `python -m` from the root.

## Repository layout

```text
.
├── analytics/        # var_vol.py (rolling vol + historical VaR), technicals.py (SMA, MACD, RSI)
├── calculators/      # time_spreads.py, geo_spreads.py (locational), crack_spreads.py, roll_adjust.py
├── config/           # prices: futures, expiry, spreads, analytics · S&D: eia, jodi
│                     # research: cot, models, strategies, survivors, book
├── fetchers/
│   ├── prices/       # fetch_finzdata.py (daily), fetch_eia_historical.py (one-off backfill)
│   ├── snd/eia|jodi/ # demand, production, inventories, weekly (detailed) balance, yields
│   └── cot/          # fetch_cftc_cot.py (CFTC disaggregated COT)
├── standardizers/    # stdize_finzdata.py, stdize_eia_historical.py → standard columns
├── models/           # cta.py, cta_k.py + MODELS.md (spec and decision log)
├── strategies/       # signals.py, inventory.py, book.py, composite_diag.py + STRATEGIES.md
├── backtest/         # engine.py, report.py, io.py
├── runners/          # prices, snd, models, strategies, book, eia_historical_calcs
├── dashboard/        # Streamlit app (see Dashboard)
├── utils/            # paths, savers, google_sheets, backup_raw_prices, expiry_rules
├── useful_info/      # domain notes on EIA/JODI series and balance identities
└── data/             # git-ignored runtime data
```

Every stage exposes a `run_*()` function; runners call them in dependency order.

## Prices pipeline

| Step | Module | What it does |
|---|---|---|
| Fetch | `fetch_finzdata.py` | FinzData returns a rolling window only, so new rows are **appended** to `raw.parquet` (lost rows can't be re-downloaded). |
| Backup | `utils/backup_raw_prices.py` | Copies each root's `raw.parquet` to a Google Sheet (one tab per root). Guarded: a root is skipped if the local file lost rows the sheet has. A failure only warns. |
| Standardize | `stdize_finzdata.py` | Raw → standard columns. |
| Spreads | `geo_spreads.py`, `crack_spreads.py`, `time_spreads.py` | Locational `B_CL`, cracks `RB_CL`/`HO_CL` (USD/gal ×42 → USD/bbl), time spreads `ts12`, `ts14`, `ts26`, `tsJJ`, `tsDD`. |
| Roll-adjust | `roll_adjust.py` | Roll 3 weekdays (Mon–Fri) before last trade date; spreads roll on the earliest-expiring leg. |
| Analytics | `var_vol.py`, `technicals.py` | Rolling vol (unannualized std of daily abs changes) and 95% 1-day historical VaR on 10/60/90-day windows (first = dashboard default); SMA 5/10/20/50, MACD 12/26/9, RSI 14. All from `analytics.yaml`. |

**EIA historical backfill (one-off, run by hand):** `fetch_eia_historical` + `stdize_eia_historical` pull NYMEX settlements for CL/RB/HO, M1–M4, up to 05-04-2024 (EIA stopped publishing). `runners/run_eia_historical_calcs.py` then runs the same calculators on it (cracks, `ts12`/`ts14`, roll-adjust, vol/VaR) into `px/eia_historical/`. Expiries come from `utils/expiry_rules.py` (exchange rule, validated 171/171 vs `expiry.yaml`). This long history is what the research layer backtests on.

**Domain rules:** exchange holidays aren't handled in the roll; if a roll date lacks both legs, the calculator falls back to the latest earlier date with both prices and reports it.

## S&D pipeline

`run_snd_pipeline` pulls EIA monthly (demand, inventories, production, PSM refinery yields), EIA weekly (balance + detailed WPSR tables; full history kept locally, last 260 weeks pushed to Google Sheets) and JODI (closing stocks, production). Output: `data/eia/`, `data/jodi/`. Retrieval, source cleaning and balance calculations stay separate.

## Research: models, strategies, book

The detailed specs and decision logs live in **`models/MODELS.md`** and **`strategies/STRATEGIES.md`**. Read them before changing anything here.

- **Models** (estimate a market state, calibrated, not traded): CTA positioning model (`models/cta.py`) validated by regression against CFTC COT managed-money positioning; rolling COT scale (`cta_k.py`). Two indices: rank index (dashboard default) and % vs 97th percentile. Output: `data/models/`.
- **Strategies:** `config/strategies.yaml` → signals → `backtest/engine.py` → `backtest/report.py`. Families: roll-to-VaR carry (`r2v`), seasonal MR (`seas`), trend/momentum/MR (`tf`, `mom`, `mr`), inventory surprise/level (`inv_surp`, `inv_lvl`), CTA crowding (`cta`). VaR-budget sizing, 1-tick costs, cost filter. Output: `data/sst/`.
- **IS/OOS discipline:** strategies are tuned in-sample only; OOS is revealed once. Those that pass go to `config/survivors.yaml` (candidate / probation / tracking), with a dated note in STRATEGIES.md.
- **Book** (`strategies/book.py`, `config/book.yaml`): sizes survivor lines by inverse vol under a book VaR limit, nets same-contract lots and trims by component VaR. Expected shortfall and stress tests are monitoring only.

## Dashboard

`dashboard/app.py` → `sidebar.py` → `dash_pages.py` → `pages/`. Shared code in `dash_utils/`: `loaders.py` (cached, refreshed when a file changes), `transforms.py` (pure pandas), `charts.py`, and one `*_sections.py` per area (prices, snd, cta, sst, book).

| Section | Pages |
|---|---|
| PDOs | Brent, WTI, RBOB, ULSD, Cracks, Brent-WTI: curves, spreads, technicals, risk |
| Supply & Demand | US Weekly (Stocks, Demand, Refining, Crude balance; Trade coming), Overview (placeholder) |
| Money Flow | CTA positioning index vs COT |
| SST | Backtest results (survivors by default, toggle for all) |
| Risk | Risk metrics, Books |

## Data conventions

Prices: `data/tickers/<ticker>/px/{fixed,radj,vol,var,sma,macd,rsi,eia_historical}/`. Tickers: `CL`, `B`, `HO`, `RB` and spreads `B_CL`, `RB_CL`, `HO_CL`. Other data: `data/{eia,jodi,cot,models,sst}/`.
Standard columns, in order: `valuedate, asof, type, matkey, mseries, value, uom` (`valuedate` = `DD-MM-YYYY` string, `matkey` = `MMYYYY`, `mseries` = curve position). Save through `utils/savers.py`, never `df.to_parquet` directly.

## Configuration & secrets

YAML in `config/` drives everything: add new items there, not in code. Secrets live in the local `.env` (never committed):

| Variable | Used for |
|---|---|
| `FINZDATA_API_KEY` | Futures prices |
| `EIA_API_KEY` | EIA S&D and EIA historical prices |
| `CMR_SND_SHEET_ID`, `CMR_EIA_WEEKLY_SHEET_ID`, `CMR_EIA_WEEKLY_DETAILED_SHEET_ID` | S&D Google Sheets |
| `CMR_BACKUP_SHEET_ID` | Raw prices backup sheet |

CFTC COT needs no key. Google OAuth/service-account JSON files are git-ignored. Commit code, config and docs; never data or secrets.

---
_Last synced with commit: `f1458de` (18-12-2026)_
