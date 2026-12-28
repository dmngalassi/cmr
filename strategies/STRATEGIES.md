# CMR trading strategies

Rules that apply everywhere: `.claude/rules/trading.md` (changes from radj, levels from fixed, join on `matkey`).

## 1. Versions

| Version | Folder | Data | Status |
|---|---|---|---|
| v0 | `strategies/v0/` | EIA M1-M4, 2015 to 05-04-2024, no Brent | Archive. Not run by anything |
| **v1** | `strategies/v1/` | `live`: Barchart + finzdata, M1-M18, Nov-2014 to today, with Brent | **Current** |

### Why we restarted (26-12-2026)
1. **The data changed.** v0 was built on EIA settlements: four contract months, no Brent, and nothing after
   April 2024. The live tree has 18 months of curve, Brent, and is refreshed by the daily run.
2. **v0 did not hold up on the new data** (08-04-2024 to 24-12-2026, frozen params):
   - only 4 of the 10 book lines passed: HO r2v fast and swing, HO distillate stocks, CL sma (barely);
   - of all 124 lines with a positive in-sample result, 41 passed, against about 49 expected by chance;
   - past Sharpe said nothing about new Sharpe (rank correlation 0.03);
   - Sharpe of the 10 lines together: 0.79 in-sample, 1.06 old OOS, 0.37 on the new data. CTA failed on all 4 tickers.
3. **Design problems found on the way:** exits came from shared profiles instead of each strategy's own logic,
   and VaR60 reacts late to a shock and then stays high for too long.
4. **Too many tests, done too fast.** We preferred to restart without attachment to the old winners.

Kept from v0: engine, report, books, dashboard, CTA model. Everything else is in `strategies/v0/`:
code, `config/` (old yaml files), `reports/STRATEGIES_v0.md` (full decision log) and two PDFs.
Old backtest outputs: `data/_archive/strategies_2026-12-26/sst/`.

## 2. Layout

```
strategies/
    STRATEGIES.md       this file: rules and versions
    signals.py          runs a strategy's builder and saves its signals
    book.py             portfolio book (config/book.yaml)
    v1/                 current strategies
        carry.py        carry signals
        cover.py        days of cover signals on cracks
        margin.py       refinery margin signals on RB-HO and the 3-2-1
        margin_checks.py  correlation with cracks and reaction delay of refiners
        cta.py          CTA flow signals on outrights
        curve_mom.py    curve momentum signals on outrights
        curve_mom_pairs.py  relative version: long the strongest market, short the weakest
        crack_curve.py  3-2-1 crack signals on crude calendar spreads (M1-M6, M1-M12)
        stocks.py       EIA weekly series: seasonal norm, release dates
        reports/        one .md per strategy: idea, frozen rules, results, decision
    v0/                 archive
```

| Strategy | Code | Report | Survivors (`config/survivors.yaml`) |
|---|---|---|---|
| `carry` | `v1/carry.py` | `v1/reports/CARRY.md` | HO and B (candidate) |
| `cover` | `v1/cover.py` | `v1/reports/COVER.md` | none, rejected in-sample (26-12-2026) |
| `margin` | `v1/margin.py` | `v1/reports/MARGIN.md` | none, rejected out-of-sample (26-12-2026) |
| `cta` | `v1/cta.py` | `v1/reports/CTA.md` | none, rejected (27-12-2026) |
| `curve_mom` | `v1/curve_mom.py`, `v1/curve_mom_pairs.py` | `v1/reports/CURVE_MOM.md` | 3-month pair, `PAIR`, two exits with half the risk each (candidate) |
| `crack_curve` | `v1/crack_curve.py` | `v1/reports/CRACK_CURVE.md` | M1-M12 on CL and B (candidate) |

**Add a strategy:** report in `v1/reports/` with the frozen rules, builder in `v1/`, one line in
`signals.py`, a block in `config/strategies.yaml`, then its name in `runners/run_strategies.py`.

## 3. How a backtest runs

```
config/strategies.yaml -> strategies/signals.py -> backtest/engine.py -> backtest/report.py -> dashboard
```

Outputs: `data/sst/<source>/<T>/<strategy>/<param_set>/{signals,pnl,trades}/<dataset>.parquet` + `params.yaml`
(settings of the latest run), and `data/sst/<source>/_reports/<strategy>/<param_set>/report.parquet`.

### Timing
- `signal` = the position we want at settle t (-1, 0, +1). Entry at settle t+1, first PnL t+1 -> t+2.
- The lag lives only in the engine, never in the signals.
- Daily PnL = lots x radj change x contract size.

### Size
- `lots = floor(budget / (VaR x contract size))`, fixed at entry. Budget = 1-day VaR per trade, by dataset.
- VaR = that of the instrument traded, day before entry. Each param_set can pick its window (`var_parameter`).
- VaR floor of 5 ticks on spreads, and a cap on lots per ticker (`max_lots`).
- Example: M2 VaR 1.80 on CL, budget $100,000 -> 100,000 / 1,800 = 55 lots.

### Costs
- 1 tick per leg per side. CL and B 0.01 USD/bbl = $10 a lot, HO and RB 0.0001 USD/gal = $4.20 a lot.
- An entry is skipped if the round-trip cost is above 5% of VaR (`max_cost_pct_var`).
- Watch out on spreads: CL M2-M6 costs 4 ticks, so it only trades when VaR is above 0.80. In 2015-2022 that
  blocks about 85% of days.

### Exits
- Each param_set defines its own `exit` block with all four keys (null = off): `sl_var`, `tp_var`,
  `max_hold`, `exit_on_flip`. There are no shared profiles.
- Checked on settles, in this order: SL, TP, MAXHOLD, ROLL, FLIP. 
- When the settle is beyond SL or TP, the trade is closed at the level itself and a stop pays 0.05 USD/bbl of slippage
  (`stop_fill`, `stop_slippage`, since 27-12-2026). Two limits: a gap through the stop overnight is not charged, and
  a level touched during the day and lost before the settle is not seen. Before, exits were at the settle.
- ROLL: the trade closes when the held contract changes, 3 weekdays before the last trade date of the front.
  With `roll_mode: same_day` the position is rolled instead.
- No entry on the day of an exit. From the next settle we go back in if the signal is still on.
- If the signals carry a `report` column (`cover`), after an SL we wait for the next report.

### Book (`config/book.yaml`, `mini_v1/stress_cap`, 28-12-2026)
- All ten survivor lines. Total 1-day VaR budget $1m, split by inverse vol (252 days): first between the three
  strategies, then between their lines. Max $200k per line. Carry alone has 6 lines, almost the same trade:
  a split by line would give it 72% of the risk.
- Book VaR on 90 days, limit $1m. Above 70% new entries are scaled down, then open trades are trimmed.
- P&L comes from the engine, so SL and TP are closed at their level. Pair lines are sized in % of the unit trade,
  then each leg is rounded to whole lots.
- Stress limit $4m: new entries are cut so that the worst past day, applied to today's positions without stops, costs
  at most $4m. VaR alone does not see it: in February 2025 VaR was $697k, a repeat of 09-03-2022 would have cost $9m.
- Sharpe IS 1.29, OOS 1.19 (0.86 without Q1-26), max drawdown -$3.3m, worst day -$1.5m (09-03-2022). Without the stress
  limit (`capital_cap`, kept to compare): 1.28, 1.14, 0.80. In-sample the limit acted on 6 days only, so it is a
  protection and not a proven improvement.
- Rejected: split by line (IS 1.23) and `util50`, same split by line with larger budgets (IS 1.08, max drawdown -$4.9m).

### Live book (`live_book.py`, `live_log.py`, `config/live_book.yaml`)
- `mini_v1/stress_cap` from 04-01-2027, fully systematic, rules frozen until 30-06-2027. Warm-up 28-12-2026 to 03-01-2027
  in its own folder (`mini_v1_warmup`): not part of the track record, no position is carried over.
- Same timing as the backtest: signal at settle t, entry at settle t+1, also when the prices reach the file later.
  `calculated_at` and `days_late` in `book.csv` show the delay.
- Starts empty: a trade the backtest already holds on the first day is skipped, the line enters on the next one.
- Drawdown from the P&L peak: -$2.3m warning, -$4m everything out at the next settle and the book stops.
- Log in `data/paper/<book>/`, one folder per market day, written once. Every folder is sealed (SHA-256, chained to the day
  before) and the seal is time-stamped on the Bitcoin blockchain (OpenTimestamps). Errors are only corrected forward.
- A settle revised after we used it: the past day stays as it is, the difference is an `ADJUST` row on the next new day.
- Editing a file listed under `rules` in `live_book.yaml`, or a parameter of the book, changes `rules_version` for good.
- Backup: daily job `live_book_backup`, every sealed file copied once to the Google Sheet `CMR_LIVE_BOOK_SHEET_ID`.
- Daily job `live_book`. By hand: `python -m runners.run_live_book`, check only: `--verify`.
- Replayed on 2016-2026 it gives the same 1,610 trades as the backtest, same lots cut and VaR; P&L differs by 0.004%
  (cost of a pair on whole lots, and holidays when only Brent settles).

### IS / OOS discipline
- IS up to 31-12-2022, OOS 2023 to 24-12-2026, paper trading from January 2027 (the only clean test).
1. Write the idea, the grid and the pass rule in `v1/reports/` **before** running.
2. Look at IS only. Judge ideas (groups of lines), not the single best line.
3. Open OOS once, for ideas chosen in advance: `run_report("carry", "<param_set>", reveal_oos=True)`.
   This freezes the set: a change needs a new name.
4. Survivors go in `config/survivors.yaml` with a dated note in their report.
- The pnl and trades files still contain OOS rows. The guard is discipline, not security.

## 4. Open questions
1. M2-M6: what is the real bid/ask when traded as one spread? It decides the cost and the 5% rule.
2. SL and TP in live trading are resting orders: they also fill when the price only touches the level during the day.
   The backtest does not see it (no highs and lows). Paper trading records both P&Ls.
