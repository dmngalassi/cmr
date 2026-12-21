# Log (newest first)

## 21-12-2026
- Overlap check Barchart vs finzdata (`utils/check_overlap.py`, 02-11 → 18-12-2026): settles identical; finzdata OI = 0 and partial volume on `preliminary` days; HO/RB rounded to 3dp by our standardizer; Barchart M18 vs finzdata M24.
- Prices step 1: copied to `data/prices/historical` (Barchart, 20 tickers) and `data/prices/live` (finzdata, 7 tickers), verified; `PRICE_SOURCES` flipped (`barchart` kept as alias of `historical`). Old trees untouched.
- Raw backup moved from Google Sheets to Google Drive (`utils/backup_drive.py`): Barchart once, finzdata daily (`prices_backup_drive`); Sheets job removed, sheet kept as archive.
- Prices step 2: `standardizers/stitch_live.py` stitches Barchart history into live (Barchart wins, M18 cap, preliminary OI/volume excluded); called at the end of `stdize_finzdata`. All calcs rebuilt from 2014.
- Fetcher: `append_new_raw_parquet(upgrade_preliminary=True)` replaces preliminary rows with final (1,196 rows upgraded on first run). `stdize_finzdata` now rounds to 4dp.
- `roll_adjust`: maturities missing from `expiry.yaml` filled from `expiry_barchart.yaml`.
- `schedule.yaml`: `prices_fetch` output path fixed (was the stale `data/tickers`, which silently skipped calcs/CTA).

## 20-12-2026
- Free daily crude diffs not available (EIA Table 19 stops Jun-2025). Started Barchart Premier 30-day trial; download list = IMP-012. Separate thread: "Barchart Data".
- Report v1 reviewed. Backlog created (IMP-001 to IMP-011).
- Agreed priority: market prices first (crude diffs, fuel oil, intermediates), then VGO characterisation and quality pricing.

## 19-12-2026
- Report v1 published: `reports/04_refinery_margin_model.pdf` (22 pages).
- Engine v1: 4 configs × 3 modes × 3 crudes, 14-06-2006 to 15-12-2026.

## 20-12-2026
- Found new data on barchart - got premium sub trial and pulling as many data as possible
- define the restructuring of prices data. From data/tickers to data/{provider_name}/tickers
