# Daily data automation

`runners/run_daily.py` runs the jobs in `config/schedule.yaml` once a day, fired by Windows Task Scheduler
(`runners/register_daily_task.ps1`, 10:00 Rome, or as soon as the PC is on). Backtests are static: run them by hand.
The live book is part of the run (`strategies/LIVE_BOOK.md`).

## How a run works
1. Loads `.env` (Task Scheduler doesn't get VS Code's `envFile`).
2. For each job, top to bottom: skip if today isn't in `days`, or if `only_if_changed` jobs brought no new data.
3. Runs the job's functions. A failure is logged and the next job still runs.
4. "New data" = a file in the job's `outputs` changed (mtime/size). Jobs without `outputs` count as changed when they run.
5. Writes everything to `logs/YYYY-MM-DD.log`, ending with one status line per job. Exit code 1 if any job failed.

## Data safety
- Append/upsert fetchers (FinzData, COT, weekly detailed balance, yields) never rewrite stored rows.
- Fetchers that rebuild a file from a fresh download (EIA demand, inventories, production, weekly balance,
  JODI production) save through `utils.savers.save_guarded_parquet`: identical data leaves the file untouched;
  a download that ends earlier or has <90% of the stored rows raises `StaleDataError` and is not saved.
- `data/petroleum_monthly.csv` is downloaded by `fetch_eia_intl_monthly` only when EIA's copy is newer
  (HTTP Last-Modified). The previous version is kept as `data/petroleum_monthly.prev.csv`.

## Commands (repo root, venv active)
```powershell
python -m runners.run_daily --dry-run                          # plan for today
python -m runners.run_daily                                    # run today's jobs
python -m runners.run_daily --only eia_intl_csv,eia_production --force
powershell -ExecutionPolicy Bypass -File runners\register_daily_task.ps1   # register the scheduled task
Start-ScheduledTask -TaskName "CMR daily data"                 # test the task now
```
