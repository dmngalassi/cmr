# Days of cover on cracks, frozen 26-12-2026 (written before any run)

**Idea:** when a product covers fewer days of demand than normal for the season, its crack should rise. The opposite when it covers more.

| Trade | Stocks | Demand + exports |
|---|---|---|
| HO-CL, M2 | Distillate | Distillate product supplied + distillate exports |
| RB-CL, M2 | Total gasoline | Finished gasoline product supplied + total gasoline exports |

## Calculations (weekly, EIA)
1. cover (days) = stocks / 4-week average of (demand + exports)
2. normal = median cover of the same week in the previous 5 years
3. gap = cover / normal - 1
4. level score = gap / standard deviation of the gap over the last 52 weeks
5. change score = (gap - gap 4 weeks ago) / standard deviation of that 4-week change over the last 52 weeks

Example with made-up numbers: stocks 110,000 kb, demand + exports 5,000 kb/d, so cover = 22.0 days.
Normal 27.0, gap = -18.5%. Standard deviation 12%, level score = -1.54: tight, buy.
Four weeks ago the gap was -10%, so the change is -8.5 points. Standard deviation 6 points, change score = -1.42: getting tighter, buy.

## Grid: 2 cracks x 3 signals x 3 versions = 18 tests

| Signal | Buy | Sell |
|---|---|---|
| Tight | level score < -1 | level score > +1 |
| Getting tighter | change score < -1 | change score > +1 |
| Both | level score < -1 and 4-week change < 0 | level score > +1 and 4-week change > 0 |

| Version | Extra condition |
|---|---|
| A | None |
| B, price check | No buy if the M2 crack (roll-adjusted) is above the 75th percentile of its last 90 trading days. No sell if below the 25th |
| C, runs check | Buy only if 4-week average refinery utilization is below its 5-year median for the week. Sell only if above |

## Trading rules
- The signal is known at the settle of the EIA release day and stays valid until the next release. Entry at the next day's settle.
- The price check (B) is updated every day.
- Exit at the first of: +3 VaR, -3 VaR, roll. No maximum number of days, no exit when the signal fades.
- VaR 90 days for size, take profit and stop, fixed at entry, checked on settles.
- Roll = our roll date for the crack. M2 becomes M1, so a trade lasts about one month at most.
- As in carry: no entry in the 5 weekdays before the roll nor on the roll date; after a take profit or a roll, back in from the next settle if the signal is still on.
- After a stop loss: no new entry until the next EIA report. The first possible signal is the settle of that release day, entry the day after.
- As in carry: $100k 1-day VaR, 1 tick per side ($0.01/bbl, listed crack), entry skipped if the round trip costs more than 5% of VaR. Cap of 250 lots.

## Periods
- In-sample: mid-2016 (first signals) to 31-12-2022.
- Out-of-sample: 2023 to 24-12-2026. Paper trading from January 2027.

## How we judge
An idea = signal x version, both cracks together (9 ideas).

**In-sample pass, all of these:**
- average Sharpe of the two cracks at least 0.3
- positive on both cracks
- still positive without its best year
- at least 30 trades over the two cracks
- C is kept only if its average Sharpe beats A on the same signal. B is judged on its own, like A
- if A and B both pass on the same signal, they are mostly the same trades, so they share one risk budget (half each)

Buys and sells are also shown separately, for information only.

**Out-of-sample:** opened once, only for ideas that pass. Pass = positive, Sharpe at least half the in-sample one, and still positive without the best quarter.
These rules are stricter than carry, where 7 of 8 ideas passed and one quarter made 92% of the out-of-sample profit.

## Known bias and limits
- In the old tests we already saw distillate stocks work on HO, and cracks were traded too. HO-CL starts with an advantage. The clean test is paper trading.
- EIA history is the version published today, so it can include later revisions.
- Release dates are estimated from the holiday calendar, approximate in some Christmas and New Year weeks.

---

## In-sample results, 26-12-2026: all 9 ideas fail, strategy rejected
Sharpe from 15-06-2016 to 31-12-2022. PnL net in $ million. Out-of-sample was not opened and stays closed.

| Idea | HO-CL Sharpe | RB-CL Sharpe | Average | PnL without best year | Trades | Pass |
|---|---|---|---|---|---|---|
| tight | 0.41 | -0.47 | -0.03 | -2.27 | 127 | No |
| tight_price | 0.29 | -0.66 | -0.18 | -2.65 | 83 | No |
| tight_runs | 0.32 | -0.45 | -0.07 | -0.41 | 63 | No |
| tighter | -0.41 | 0.01 | -0.20 | -2.33 | 106 | No |
| tighter_price | -0.04 | 0.06 | 0.01 | -0.84 | 80 | No |
| tighter_runs | -0.55 | 0.43 | -0.06 | -0.80 | 59 | No |
| both | 0.33 | -0.52 | -0.10 | -1.98 | 102 | No |
| both_price | 0.21 | -0.67 | -0.23 | -2.93 | 65 | No |
| both_runs | 0.46 | -0.60 | -0.07 | -0.62 | 51 | No |

- HO-CL tight made 2.81, but 2022 alone made 4.08. The other years together lost 1.27.
- RB-CL loses with every tight and both version. Selling the gasoline crack when cover is high did most of the damage.
- No version works on both cracks.

**Checks:** signals recomputed from the raw EIA files with separate code: 29 differences on 47,142 days, all one-day
differences when the roll falls on a US holiday, or weeks when utilization is exactly at its norm. 1,177 trades
rechecked on contract prices, 0 wrong. After 246 stops, no entry before the next report. Carry results are
unchanged by the engine edit (HO, two param sets).

`backtest/report.py` shows slightly lower Sharpe ratios: it also counts the flat days from 2014 to mid-2016.

## Correction, same evening: enter on the release day
The report is out at 16:30 Rome and the settle is at 20:30, so waiting for the next day's settle was one day too late.
Changed after seeing the results above, for a timing reason. Everything else, pass rule included, is the same.
`entry: release_day` in config/strategies.yaml (`next_day` reproduces the first run).

| Idea | HO-CL Sharpe | RB-CL Sharpe | Average | Average with next-day entry | Trades | Pass |
|---|---|---|---|---|---|---|
| tight | 0.34 | -0.56 | -0.11 | -0.03 | 132 | No |
| tight_price | 0.28 | -0.75 | -0.23 | -0.18 | 83 | No |
| tight_runs | 0.38 | -0.49 | -0.05 | -0.07 | 65 | No |
| tighter | -0.48 | -0.13 | -0.31 | -0.20 | 106 | No |
| tighter_price | -0.41 | -0.17 | -0.29 | 0.01 | 79 | No |
| tighter_runs | -0.55 | 0.17 | -0.19 | -0.06 | 59 | No |
| both | 0.30 | -0.56 | -0.13 | -0.10 | 105 | No |
| both_price | 0.24 | -0.72 | -0.24 | -0.23 | 67 | No |
| both_runs | 0.54 | -0.55 | -0.01 | -0.07 | 52 | No |

Still rejected, out-of-sample still closed. Checked: no entry before its report is out (1,210 entries), and no entry
after a stop without a new report (239 stops). Daily settles cannot test an entry right at 16:30.

**Rerun 27-12-2026 with 5-decimal prices, same params:** no Sharpe moves by more than 0.002. Still rejected.

## Retest 27-12-2026: SL and TP filled at the level
Until now a trade past its SL or TP was closed at the settle. Now it is closed at the level, and a stop pays 0.05 USD/bbl of slippage.
Same signals, same params. The tables above are the old version, the saved backtests the new one
(old ones in `data/_archive/sst_exit_at_settle_2026-12-27/`).

All 9 ideas still fail: average Sharpe between -0.25 and -0.05, RB-CL negative in 8 of 9. Out-of-sample still closed.
