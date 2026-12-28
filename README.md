# CMR — Oil-market data & analytics

Offline-first Python project for oil-market decision making. Everything feeds one Streamlit dashboard:

1. **Prices**: futures curves, spreads, risk and technical analytics for WTI (`CL`), Brent (`B`), ULSD (`HO`) and RBOB (`RB`).
2. **Supply & demand (S&D)**: EIA (weekly and monthly) and JODI data, building towards a global oil balance.
3. **Refining**: daily US Gulf Coast refinery margins, net of operating costs and RINs.
4. **Research**: market-state models (CTA positioning, index roll) and systematic strategies with IS/OOS backtests.
5. **Book**: the surviving strategies in one risk-managed book, paper traded by code from 04-01-2027 with a sealed log.

| Looking for | Read |
|---|---|
| The live paper book, and how to check that no trade was changed | [`strategies/LIVE_BOOK.md`](strategies/LIVE_BOOK.md) |
| Strategy and book rules, what was tested and rejected | [`strategies/STRATEGIES.md`](strategies/STRATEGIES.md) |
| CTA and index roll models | [`models/MODELS.md`](models/MODELS.md) |
| Refinery model assumptions | [`refining/REFINERY_HYP.md`](refining/REFINERY_HYP.md) |
| The daily job | [`useful_info/automation.md`](useful_info/automation.md) |
| PDF reports | [`reports/`](reports/) |
| Open items and decisions | [`improvements/`](improvements/) |

## How it fits together

```text
finzdata ─► data/prices/live ─► spreads, roll adjust, VaR ─┬─► models (CTA, index roll)
Barchart history ───────┘                                  ├─► strategies ─► backtests ─► survivors ─► book
                                                           └─► live book ─► data/paper (sealed)
Barchart history, EIA spot, RINs ─► refinery margins
EIA, JODI ─► supply & demand
                       everything ─► dashboard
```

The live book reads prices and rules, not the backtest files.

## Quick start (repo root, `.venv` active)

```powershell
pip install -r requirements.txt
streamlit run dashboard/app.py                     # dashboard
```

| Daily job | |
|---|---|
| `python -m runners.run_daily --dry-run` | What would run today (`config/schedule.yaml`) |
| `python -m runners.run_daily` | Run today's jobs |
| `python -m runners.run_daily --only <job> --force` | One job, e.g. `eia_demand` |
| `python -m runners.run_daily --only prices_fetch,prices_backup,prices_calcs --force` | Prices by hand |

Task Scheduler runs it every day at 10:00 Rome, or as soon as the PC is on.

| By hand | |
|---|---|
| `python -m runners.run_strategies` | Signals, backtest, IS report (edit `STRATEGIES_TO_RUN`: only `carry` by default) |
| `python -m strategies.v1.curve_mom_pairs` | Backtest of the curve momentum pair |
| `python -m runners.run_book` | Book backtest, all variants (needs the strategies first) |
| `python -m runners.run_models` | COT, CTA and index roll |
| `python -m runners.run_refining_pipeline` | Refinery margins |
| `python -m runners.run_live_book` | Bring the live book up to date (the daily job does it) |
| `python -m runners.run_live_book --verify` | Check the seals of the live book, writes nothing |

Imports are absolute from the repo root, so run modules with `python -m` from the root.

## Repository layout

```text
.
├── analytics/        # var_vol.py (rolling vol + historical VaR), technicals.py (SMA, MACD, RSI)
├── backtest/         # engine.py, report.py, io.py
├── calculators/      # time_spreads.py, geo_spreads.py (locational), crack_spreads.py, roll_adjust.py
├── config/           # prices: futures, expiry, spreads, analytics, barchart · S&D: eia, jodi · refining
│                     # research: cot, models, index_roll, strategies, survivors, book, live_book · schedule (daily job)
├── dashboard/        # Streamlit app (see Dashboard)
├── fetchers/
│   ├── prices/       # fetch_finzdata.py (daily), load_barchart.py (one-off CSV load), fetch_eia_spot.py
│   ├── snd/eia|jodi/ # demand, production, inventories, weekly (detailed) balance, yields
│   ├── cot/          # fetch_cftc_cot.py (CFTC, plus ICE for Brent)
│   └── rins/         # fetch_epa_rins.py (EPA RIN prices)
├── improvements/     # BACKLOG.md, LOG.md
├── models/           # cta.py, cta_k.py, index_roll.py, MODELS.md
├── refining/         # refinery margin model, REFINERY_HYP.md
├── reports/          # PDF reports: strategies and book, refining, CTA
├── runners/          # daily, live_book, strategies, book, models, refining_pipeline, barchart_calcs
├── standardizers/    # raw files → standard columns (finzdata, Barchart, RINs), stitch_live.py
├── strategies/       # signals.py, book.py, live_book.py, live_log.py · v1/ current strategies + reports · v0/ archive
├── useful_info/      # daily job, notes on EIA/JODI series and balance identities
├── utils/            # paths, savers, google_sheets, backups, expiry rules
└── data/             # git-ignored (see Where the data go)
```

Every stage exposes a `run_*()` function; runners call them in dependency order.

## Prices pipeline

| Step | Module | What it does |
|---|---|---|
| Fetch | `fetch_finzdata.py` | FinzData returns a rolling window only (free key: last 30 days), so new rows are **appended** to `raw.parquet` (lost rows can't be re-downloaded). A stored `preliminary` row is replaced once the provider publishes it as `final`; nothing else is ever rewritten. |
| Backup | `utils/backup_raw_prices.py` | Raw finzdata rows to Google Sheets (see Backup and restore). |
| Standardize + stitch | `stdize_finzdata.py`, `stitch_live.py` | Raw → standard columns (4 decimals), then Barchart history is stitched in: Barchart wins where both exist, finzdata after 18-12-2026, curve capped at M18, `preliminary` OI/volume rows dropped. |
| Spreads | `geo_spreads.py`, `crack_spreads.py`, `time_spreads.py` | Locational `B_CL`, cracks `RB_CL`/`HO_CL`/`CRACK_321` and `RB_HO` (USD/gal ×42 → USD/bbl), time spreads `ts12`, `ts14`, `ts26`, `ts112`, `tsJJ`, `tsDD`. |
| Roll-adjust | `roll_adjust.py` | Roll 3 weekdays (Mon–Fri) before last trade date; spreads roll on the earliest-expiring leg. |
| Analytics | `var_vol.py`, `technicals.py` | Rolling vol (unannualized std of daily abs changes) and 95% 1-day historical VaR (vol 10/60/90 days, VaR 10/30/60/90); SMA 5/10/20/50, MACD 12/26/9, RSI 14. All from `analytics.yaml`. |

**Price sources** (`utils/paths.py` `PRICE_SOURCES`): `live` = `data/prices/live` (B, CL, RB, HO + B_CL, RB_CL, HO_CL, RB_HO, CRACK_321; Barchart history ≤ 18-12-2026 stitched with daily finzdata, from 2014); `historical` = `data/prices/historical` (all 33 Barchart tickers = 30 roots + 3 spreads, frozen at 18-12-2026; `barchart` is an alias of it until the rename). Roll calendars: `expiry.yaml` (official) filled back to 2014 from the generated `expiry_barchart.yaml`.

**Domain rules:** exchange holidays aren't handled in the roll; if a roll date lacks both legs, the calculator falls back to the latest earlier date with both prices and reports it.

## S&D pipeline

The daily run pulls EIA monthly (demand, inventories, production, PSM refinery yields), EIA weekly (balance + detailed WPSR tables; full history kept locally, last 260 weeks pushed to Google Sheets) and JODI (closing stocks, production). Output: `data/eia/`, `data/jodi/`. Retrieval, source cleaning and balance calculations stay separate.

## Refining

`runners/run_refining_pipeline.py`: crude and product prices → octane, RIN cost and intermediates → mass balance → daily gross, cash and net margin in USD per barrel of crude, for each plant type, mode and crude in `config/refining.yaml`. Run by hand. Barchart prices end on 18-12-2026, so margins stop there until there is a new daily source for the products. Output: `data/refining/`.

## Research: models, strategies, book

- **Models** (estimate a market state, not traded). CTA positioning (`models/cta.py`, `cta_k.py`), checked against COT managed-money positions. Index roll (`models/index_roll.py`): lots that BCOM and S&P GSCI should move against the change in open interest. Output: `data/models/`.
- **Strategies:** `config/strategies.yaml` → signals → `backtest/engine.py` → `backtest/report.py`. VaR-budget sizing, 1-tick costs, stops and targets filled at their level. Output: `data/sst/`.
- **IS/OOS discipline:** tuned in-sample only (up to 31-12-2022), out-of-sample revealed once. Those that pass go to `config/survivors.yaml`, with a dated note in their report (`strategies/v1/reports/`).

| Strategy (v1, since 26-12-2026) | Outcome |
|---|---|
| `carry` | In the book: HO and B |
| `crack_curve` | In the book: M1-M12 on CL and B |
| `curve_mom` | In the book: 3-month pair, two exits |
| `cover`, `margin`, `cta` | Rejected |

- **Book** (`strategies/book.py`, `config/book.yaml`, `mini_v1/stress_cap`): $1M of 1-day VaR split between strategies and then between their lines, a limit on book VaR and one on the worst past day. Expected shortfall and the named stress days are monitoring only.
- **Live paper book** (`strategies/live_book.py`, `live_log.py`, `config/live_book.yaml`): the same rules run forward one settle at a time. Each day is written once in `data/paper/` and sealed. Warm-up from 28-12-2026, track record from 04-01-2027.

## Dashboard

`dashboard/app.py` → `sidebar.py` → `dash_pages.py` → `pages/`. Shared code in `dash_utils/`: `loaders.py` (cached, refreshed when a file changes), `transforms.py` (pure pandas), `charts.py`, and one `*_sections.py` per area.

| Section | Pages |
|---|---|
| PDOs | Brent, WTI, RBOB, ULSD, Cracks, Brent-WTI: curves, spreads, technicals, risk |
| Supply & Demand | US Weekly (stocks, demand, refining, crude), US Refining (margins, what moved them, model vs EIA) |
| Money Flow | CTA positioning vs COT, Index Roll |
| SST | Backtest results (survivors by default, toggle for all) |
| Risk | Live Book, Risk Metrics, Books |
| Data | Data Browser |

## Where the data go

| Folder | Content | Written by |
|---|---|---|
| `data/prices/live/<ticker>/px/` | CL, B, HO, RB and their spreads: `fixed`, `radj`, `vol`, `var`, `sma`, `macd`, `rsi` | Daily job |
| `data/prices/historical/<ticker>/px/` | 33 Barchart tickers, frozen at 18-12-2026 | One-off |
| `data/paper/<book>/<day>/` | Live book log. **Never edit, not even by opening and saving** | Daily job |
| `data/sst/` | Backtests of strategies and books | By hand |
| `data/models/` | CTA, index roll | Daily job |
| `data/refining/` | Refinery margins | By hand |
| `data/eia/`, `data/jodi/`, `data/cot/`, `data/rins/` | Supply & demand, positioning, RINs | Daily job |

`data/_archive/` holds old outputs. Logs of the daily job: `logs/YYYY-MM-DD.log`.

## Backup and restore

| What | Where | How to get it back |
|---|---|---|
| Code, config, reports | GitHub | `git clone` |
| Raw finzdata prices | Google Sheet `CMR_BACKUP_SHEET_ID`, daily | `python -c "from utils.backup_raw_prices import run_restore_raw_prices as r; r()"` |
| Live book log | Google Sheet `CMR_LIVE_BOOK_SHEET_ID`, daily | `python -m utils.backup_live_book --restore` |
| Barchart history | Google Drive `CMR_backup/barchart`, uploaded once | Download by hand |
| EIA, JODI, COT, RINs | Not backed up | Downloaded again by their jobs |
| Spreads, VaR, backtests, models | Not backed up | Calculated again |
| `.env`, service account file, `CLAUDE.md`, `.claude/`, `qc/` | Not in git: copied by hand, keys only encrypted | Copy back |

Both restores write in `restore/`, never in `data/`. The finzdata backup skips a root if rows in the sheet are missing on the PC. A full rebuild from zero has not been tried yet.

## Data conventions

Standard columns, in order: `valuedate, asof, type, matkey, mseries, value, uom` (`valuedate` = `DD-MM-YYYY` string, `matkey` = `MMYYYY`, `mseries` = curve position). Save through `utils/savers.py`, never `df.to_parquet` directly.

## Configuration & secrets

YAML in `config/` drives everything: add new items there, not in code. Secrets live in the local `.env` (never committed):

| Variable | Used for |
|---|---|
| `FINZDATA_API_KEY` | Futures prices |
| `EIA_API_KEY` | EIA S&D and spot prices |
| `CMR_SND_SHEET_ID`, `CMR_EIA_WEEKLY_SHEET_ID`, `CMR_EIA_WEEKLY_DETAILED_SHEET_ID` | S&D Google Sheets |
| `GDRIVE_BACKUP_FOLDER_ID` | Drive folder of the Barchart history, not used by the daily job |
| `CMR_BACKUP_SHEET_ID` | Backup of the raw finzdata prices |
| `CMR_LIVE_BOOK_SHEET_ID` | Backup of the live book log |

COT and RINs need no key. The backups use the Google service account; each sheet must be shared with it as Editor. Google OAuth/service-account JSON files are git-ignored. Commit code, config and docs; never data or secrets.

---
_Last synced with commit: `ad7e98a` (28-12-2026)_
