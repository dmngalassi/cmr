# Refinery margin strategies, frozen 26-12-2026 (written before any signal or PnL was computed)

Research only: the margins use Barchart prices that stop at 18-12-2026, so this cannot be paper traded for now.

## Tests: 26
| | Idea | Trade | Combinations | Tests |
|---|---|---|---|---|
| A | Switch gap = max gasoline margin - max diesel margin. High: refiners make more gasoline, sell RB-HO. Low: buy | RB-HO | 2 margins x 2 signals (zero, extreme) x 3 entries | 12 |
| B | Margin level. Very low: run cuts, buy. Very high: more runs, sell | 3-2-1 | 2 margins (normal mode) x 3 entries, extreme only | 6 |
| C | Margin moved more than the crack over 20 days: the crack catches up, buy. Less: sell | 3-2-1 | 2 margins, early only | 2 |
| D | Benchmark of A: RB-HO own level. High: sell. Low: buy | RB-HO | 3 entries, extreme only | 3 |
| E | Benchmark of B: 3-2-1 own level. High: sell. Low: buy | 3-2-1 | 3 entries, extreme only | 3 |

Margins: WTI complex and Mars super complex, after RINs, USD/bbl of crude.

## Signals
- Levels (A, B, D, E): price of the day on the contract month of CL M1 (fixed prices), 5-day average = x.
- Extreme: z = (x - average of x over 250 days) / its standard deviation over 250 days. On beyond +-1, off when z crosses 0.
- Zero (A only): on when x is above or below 0, off when it crosses 0.
- C: residual = 20-day change of the margin - beta x 20-day change of the 3-2-1, both roll-adjusted. beta = 250-day slope of
  daily changes. z = residual / its 250-day standard deviation. On beyond +-1, off when z crosses 0.
- Zero-line tests are dropped if x is on the same side of 0 on more than 90% of in-sample days.

## Entries, any day while the signal is on
- Early: no extra condition.
- Confirmed: EIA, known on the release day (16:30 Rome, before the settle), 4-week averages, difference from the 5-year median of the same week.
  - RB-HO: gasoline share = net gasoline output / (net gasoline + distillate output). To sell, that difference rose over the last 4 weeks. To buy, it fell.
    Net gasoline output = finished gasoline production - ethanol input - blending components input.
  - 3-2-1: refinery utilization. To sell, that difference rose over the last 4 weeks. To buy, it fell.
- Late: the 5-day average of the traded price is below its 20-day average to sell, above to buy (roll-adjusted).

## Delay, measured first, no PnL (up to 31-12-2022)
- Correlation between the 4-week change of the signal (A: gap, B: margin) and the 4-week change of the EIA difference L weeks later, L = 0 to 12.
- Average of the two margins. Delay = L with the highest correlation, only if it is at least 0.2.
- Contract: M2 if the delay is up to 4 weeks or not measurable, M3 if longer. A and D use the A delay; B, C and E the B delay.

## Trading rules
- Signal at settle t, entry at settle t+1. For EIA, entry at the settle of the release day.
- Exit at the first of: +-3 VaR (90 days, fixed at entry, checked on settles), signal back to normal.
- The position is rolled, not closed. Roll = 3 weekdays before the last trade date.
- After a stop: no new trade until the signal is back to normal and comes on again. After a take profit: back in if the signal is still on.
- $100k 1-day VaR. Cost, per side: RB-HO 2 ticks (0.0084 USD/bbl), 3-2-1 one crack tick (0.01 USD/bbl). Entry skipped if the round trip costs more than 5% of VaR. Cap 250 lots of 1,000 bbl.

## Pass, in-sample only (up to 31-12-2022)
An idea = signal x entry, both margins together.
1. Average Sharpe of the two margins at least 0.3, positive on both.
2. Still positive without its best year.
3. At least 20 trades over the two margins.
4. A and B: average Sharpe above their benchmark (D, E) with the same entry.
Sharpe is computed from the first day the 250-day signals exist, same window for all tests.
Out-of-sample stays closed unless an idea passes.

## Limits
Only about 5 years in-sample, with Covid and 2022 inside. With 26 tests, one or two can look good by luck.

---

## In-sample results, 26-12-2026 (11-01-2018 to 31-12-2022, out-of-sample not simulated)
**Delay:** gasoline share follows the switch gap after about 5 weeks (correlation 0.25), so RB-HO trades M3. The peak was picked among 13 lags
and is weak. Utilization does not follow the margin (best 0.12), so the 3-2-1 trades M2.
**Zero line kept:** the gap was above 0 on 60% of days (WTI) and 51% (Mars).

| Idea | Signal | Entry | WTI complex | Mars super complex | Average | Benchmark | PnL without best year, $m | Trades | Pass |
|---|---|---|---|---|---|---|---|---|---|
| A | zero | early | 0.84 | 0.11 | 0.48 | -0.18 | 1.26 | 61 | **Yes** |
| A | zero | confirmed | 0.61 | 0.30 | 0.45 | -0.11 | -0.08 | 46 | No |
| A | zero | late | 0.73 | 0.37 | 0.55 | 0.41 | 0.63 | 41 | **Yes** |
| A | extreme | early | 0.52 | 0.15 | 0.33 | -0.18 | -2.59 | 35 | No |
| A | extreme | confirmed | 0.61 | 0.38 | 0.49 | -0.11 | -1.57 | 37 | No |
| A | extreme | late | 0.68 | 0.51 | 0.59 | 0.41 | -0.96 | 35 | No |
| B | extreme | early | -0.16 | -0.17 | -0.17 | -0.59 | -2.16 | 42 | No |
| B | extreme | confirmed | -0.04 | 0.16 | 0.06 | -0.10 | -1.36 | 30 | No |
| B | extreme | late | -0.66 | -0.32 | -0.49 | -1.00 | -2.81 | 34 | No |
| C | extreme | early | 0.03 | -0.36 | -0.17 | - | -2.28 | 93 | No |

**Diagnostics on the two passes, looked at after the results (they do not change the pass):**
- WTI early: five RB-HO shorts from 24-02 to 23-03-2020 made $2.5m of its $3.1m.
- Sharpe without 2020: WTI 0.61 early and 0.48 late, Mars -0.12 early and -0.20 late.
- All the profit comes from selling RB-HO. The buys lost in both. Always being short RB-HO would have had a Sharpe of 0.18.
- No position in 2021: stopped in April 2020 and the gap stayed above zero until after 2021.

**Checks:** 30,072 signal days recomputed with separate code, 0 wrong. 142 confirmed entries, 0 wrong. 540 trades walked on contract prices:
largest difference 0.06 USD/bbl, from price rounding.
**Limit:** the margin uses EIA Gulf spot prices, which EIA publishes some days later. A trader would see them in the market the same day.

## Out-of-sample rule, written before opening (26-12-2026)
Opened once, only for A zero early and A zero late, both margins, 01-01-2023 to 18-12-2026, same rules and the simulation runs on from in-sample.
Pass: positive on both margins, average Sharpe at least 0.24 (early) and 0.28 (late), still positive without the best quarter (both margins together).

## Out-of-sample results, opened 26-12-2026: both fail, strategy rejected
| Entry | WTI complex | Mars super complex | Average | Needed | Total PnL, $m | Without best quarter, $m | Trades | Pass |
|---|---|---|---|---|---|---|---|---|
| Early | -0.17 | -0.42 | -0.29 | 0.24 | -1.44 | -2.68 | 57 | No |
| Late | 0.46 | -0.35 | 0.06 | 0.28 | 0.38 | -0.34 | 41 | No |

- 2024 was the only good year in all four lines except WTI late, which was also positive in 2023 and 2025.
- WTI late looks fine alone, but Mars, almost the same margin in-sample, loses. The rule asked for both.
- Always being short RB-HO had a Sharpe of 0.55 in the same period: the direction of the market mattered more than the signal.

## In the repo
- Code: `strategies/v1/margin.py`, checks before the test: `strategies/v1/margin_checks.py`. Settings: block `margin` in `config/strategies.yaml`.
- Same daily PnL as the research version for all 26 tests in-sample, and for the 4 lines opened out-of-sample.
- Only `switch_zero_early_*` and `switch_zero_late_*` have out-of-sample revealed.
- `backtest/report.py` and the dashboard show Sharpe ratios closer to zero than here: they also count the flat days from 2014 to January 2018.
- Run again: `run_strategies("margin")`. It is not in the default run.
- Since 27-12-2026 RB_HO and CRACK_321 are built by the daily run from the fixed prices. The first version of RB_HO used RB and HO radj,
  rounded to 3 decimals in USD/gal (up to 0.08 USD/bbl a day). With the new prices the decision does not change: average in-sample Sharpe moves by
  0.02 per test (largest 0.12), the four out-of-sample lines by 0.01 at most. The tables above are the first version, the saved backtests the new one
  (prices with 5 decimals).

## Retest 27-12-2026: SL and TP filled at the level
Until now a trade past its SL or TP was closed at the settle. Now it is closed at the level, and a stop pays 0.05 USD/bbl of slippage.
Same signals, same params. The tables above are the old version, the saved backtests the new one
(old ones in `data/_archive/sst_exit_at_settle_2026-12-27/`).

| Switch zero, IS average of the two margins | Old | New | Benchmark new | Pass |
|---|---|---|---|---|
| early | 0.47 | 0.47 | 0.02 | yes, as before |
| confirmed | 0.44 | 0.36 | 0.13 | **now yes**: $0.24M without its best year (was -0.13) |
| late | 0.64 | 0.55 | 0.32 | yes, as before |

- Out-of-sample of the opened lines: early -0.04 (WTI) and -0.21 (Mars), late 0.48 and -0.21. Both still fail.
- Confirmed is the same idea with another entry, and passes by little. Its out-of-sample stays closed. Strategy still rejected.
- All the others still fail.
