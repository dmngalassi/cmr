# CMR — Oil-market data & analytics

Offline-first Python project for oil-market decision making. Three layers feed one Streamlit dashboard:

1. **Prices** — futures curves, spreads and risk/technical analytics for WTI (`CL`), Brent (`B`), ULSD (`HO`) and RBOB (`RB`).
2. **Supply & demand (S&D)** — EIA (weekly and monthly) and JODI data, building towards a global oil balance.
3. **Research** — market-state models (CTA positioning vs CFTC COT), systematic strategies with IS/OOS backtests, and a risk-managed portfolio book.

## Quick start (repo root, `.venv` active)

```powershell
pip install -r requirements.txt
python -m runners.run_daily --only prices_fetch,prices_backup,prices_calcs --force   # prices by hand
python -m runners.run_daily --dry-run    # scheduled daily jobs (config/schedule.yaml; Task Scheduler runs it at 22:30)
python -m runners.run_daily --only <job> --force   # any single job, e.g. eia_demand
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
│   ├── prices/       # fetch_finzdata.py (daily), load_barchart.py (one-off Barchart CSV load), fetch_eia_spot.py
│   ├── snd/eia|jodi/ # demand, production, inventories, weekly (detailed) balance, yields
│   └── cot/          # fetch_cftc_cot.py (CFTC disaggregated COT)
├── standardizers/    # stdize_finzdata.py (+ stitch_live.py), stdize_barchart.py → standard columns
├── models/           # cta.py, cta_k.py + MODELS.md (spec and decision log)
├── strategies/       # signals.py, book.py, STRATEGIES.md · v1/ current strategies + reports · v0/ archive
├── backtest/         # engine.py, report.py, io.py
├── runners/          # daily (scheduler), barchart_calcs, models, strategies, book, refining
├── dashboard/        # Streamlit app (see Dashboard)
├── utils/            # paths, savers, google_sheets, backup_raw_prices, backup_live_book, backup_drive, expiry_rules, barchart_expiries, check_overlap, migrate_tickers
├── useful_info/      # domain notes on EIA/JODI series and balance identities
└── data/             # git-ignored runtime data
```

Every stage exposes a `run_*()` function; runners call them in dependency order.

## Prices pipeline

| Step | Module | What it does |
|---|---|---|
| Fetch | `fetch_finzdata.py` | FinzData returns a rolling window only (free key: last 30 days), so new rows are **appended** to `raw.parquet` (lost rows can't be re-downloaded). A stored `preliminary` row is replaced once the provider publishes it as `final`; nothing else is ever rewritten. |
| Backup | `utils/backup_raw_prices.py`, `utils/backup_live_book.py` | Two Google Sheets written by the service account. `CMR_BACKUP_SHEET_ID`: one tab per root (`raw_CL`...), skipped if rows in the sheet are missing locally. `CMR_LIVE_BOOK_SHEET_ID`: every file of the live book log, copied once. Both have a restore into `restore/`. Barchart raw was uploaded once to Google Drive (`utils/backup_drive.py`, by hand only: its sign-in expires). |
| Standardize + stitch | `stdize_finzdata.py`, `stitch_live.py` | Raw → standard columns (4 decimals), then Barchart history is stitched in: Barchart wins where both exist, finzdata after 18-12-2026, curve capped at M18, `preliminary` OI/volume rows dropped. |
| Spreads | `geo_spreads.py`, `crack_spreads.py`, `time_spreads.py` | Locational `B_CL`, cracks `RB_CL`/`HO_CL`/`CRACK_321` and `RB_HO` (USD/gal ×42 → USD/bbl), time spreads `ts12`, `ts14`, `ts26`, `ts112`, `tsJJ`, `tsDD`. |
| Roll-adjust | `roll_adjust.py` | Roll 3 weekdays (Mon–Fri) before last trade date; spreads roll on the earliest-expiring leg. |
| Analytics | `var_vol.py`, `technicals.py` | Rolling vol (unannualized std of daily abs changes) and 95% 1-day historical VaR (vol 10/60/90 days, VaR 10/30/60/90); SMA 5/10/20/50, MACD 12/26/9, RSI 14. All from `analytics.yaml`. |

**Price sources** (`utils/paths.py` `PRICE_SOURCES`): `live` = `data/prices/live` (B, CL, RB, HO + B_CL, RB_CL, HO_CL, RB_HO, CRACK_321; Barchart history ≤ 18-12-2026 stitched with daily finzdata, from 2014); `historical` = `data/prices/historical` (all 33 Barchart tickers = 30 roots + 3 spreads, frozen at 18-12-2026; `barchart` is an alias of it until the rename). Roll calendars: `expiry.yaml` (official) filled back to 2014 from the generated `expiry_barchart.yaml`.

**Domain rules:** exchange holidays aren't handled in the roll; if a roll date lacks both legs, the calculator falls back to the latest earlier date with both prices and reports it.

## S&D pipeline

The daily run pulls EIA monthly (demand, inventories, production, PSM refinery yields), EIA weekly (balance + detailed WPSR tables; full history kept locally, last 260 weeks pushed to Google Sheets) and JODI (closing stocks, production). Output: `data/eia/`, `data/jodi/`. Retrieval, source cleaning and balance calculations stay separate.

## Research: models, strategies, book

The detailed specs and decision logs live in **`models/MODELS.md`** and **`strategies/STRATEGIES.md`**. Read them before changing anything here.

**Live paper book:** how it works and how to check that no trade was changed: [`strategies/LIVE_BOOK.md`](strategies/LIVE_BOOK.md).

- **Models** (estimate a market state, calibrated, not traded): CTA positioning model (`models/cta.py`) validated by regression against CFTC COT managed-money positioning; rolling COT scale (`cta_k.py`). Two indices: rank index (dashboard default) and % vs 97th percentile. Output: `data/models/`.
- **Strategies:** `config/strategies.yaml` → signals → `backtest/engine.py` → `backtest/report.py`. v1 (since 26-12-2026): `carry`. The v0 families are archived in `strategies/v0/`. VaR-budget sizing, 1-tick costs, cost filter. Output: `data/sst/`.
- **IS/OOS discipline:** strategies are tuned in-sample only; OOS is revealed once. Those that pass go to `config/survivors.yaml` (candidate / probation / tracking), with a dated note in the strategy's report (`strategies/v1/reports/`).
- **Book** (`strategies/book.py`, `config/book.yaml`): splits the book VaR between strategies and then between their lines (inverse vol) under a VaR limit, nets same-contract lots and trims by component VaR. Expected shortfall and stress tests are monitoring only.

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

Prices: `data/prices/{live,historical}/<ticker>/px/{fixed,radj,vol,var,sma,macd,rsi}/`. Live tickers: `CL`, `B`, `HO`, `RB` and spreads `B_CL`, `RB_CL`, `HO_CL`, `RB_HO`, `CRACK_321`. Old trees `data/tickers`, `data/finzdata/tickers`, `data/barchart/tickers` are no longer written (delete by hand later). Other data: `data/{eia,jodi,cot,models,sst}/`.
Standard columns, in order: `valuedate, asof, type, matkey, mseries, value, uom` (`valuedate` = `DD-MM-YYYY` string, `matkey` = `MMYYYY`, `mseries` = curve position). Save through `utils/savers.py`, never `df.to_parquet` directly.

## Configuration & secrets

YAML in `config/` drives everything: add new items there, not in code. Secrets live in the local `.env` (never committed):

| Variable | Used for |
|---|---|
| `FINZDATA_API_KEY` | Futures prices |
| `EIA_API_KEY` | EIA S&D and spot prices |
| `CMR_SND_SHEET_ID`, `CMR_EIA_WEEKLY_SHEET_ID`, `CMR_EIA_WEEKLY_DETAILED_SHEET_ID` | S&D Google Sheets |
| `GDRIVE_BACKUP_FOLDER_ID` | Drive folder of the Barchart raw upload, not used by the daily job (`Oauth_credentials.json` + `Oauth_drive_token.json`, git-ignored) |
| `CMR_BACKUP_SHEET_ID` | Backup of the raw finzdata prices |
| `CMR_LIVE_BOOK_SHEET_ID` | Backup of the live book log |

CFTC COT needs no key. Google OAuth/service-account JSON files are git-ignored. Commit code, config and docs; never data or secrets.

---
_Last synced with commit: `2d08c8c` (21-12-2026)_
