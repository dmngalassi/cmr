# Curve momentum on M2 outrights, 27-12-2026

**Idea:** if M1 has gained on M2, someone needs barrels now and the market is tightening: buy M2. If it has lost, sell M2.
Carry looks at how backward the curve is today, this looks at whether it became more or less so.

**Decision:** alone on each market (ideas 1, 2) and relative over 12 months (idea 4): **rejected in-sample**.
Relative over 3 months with the +-3 VaR exit (`pair_3m_swing`): **passed in-sample and out-of-sample, but weak and thin**.
It is in `config/survivors.yaml` as probation: paper trading only from January 2027, no real risk.

## Rules, frozen before any run
- Signal at settle t: average daily change of (M1 - M2), same contracts, / M2 settle. Windows 63 and 252 trading days.
- RB: days with M1/M2 on Mar/Apr or Sep/Oct (gasoline grade change) do not count in the signal, and no RB entry then.
- Entry at the settle of t+1. No entry in the 5 weekdays before the roll. Hold M2 to the roll at most.
- VaR 90 days. Fast = +-1.5 VaR, swing = +-3 VaR. $100k 1-day VaR per leg, 1 tick per side.
- Ideas 1 (3 months) and 2 (12 months): CL, B, HO, RB alone, long if signal > 0, short if < 0.
- Ideas 3 (3 months) and 4 (12 months): long M2 of the strongest, short M2 of the weakest. Both legs close together:
  +-1.5 or +-3 times the budget of one leg, or the first roll of the two.
- Pass, ideas 1 and 2: average Sharpe > 0.4, 3 of 4 markets positive, better than always long.
- Pass, ideas 3 and 4: Sharpe > 0.4, positive without the best year. All: correlation with the HO carry < 0.7.
- OOS pass (written before opening it): net P&L > 0 and Sharpe >= half of in-sample.

## In-sample, 14-12-2015 to 2022
`report.py` starts in Nov-2014, so its Sharpe is slightly lower.

| Set | CL | B | HO | RB | Average |
|---|---|---|---|---|---|
| own_3m_fast | -0.33 | 0.16 | 0.22 | 0.41 | 0.11 |
| own_3m_swing | -0.25 | 0.07 | 0.36 | 0.36 | 0.14 |
| own_12m_fast | -0.52 | 0.25 | 0.40 | -0.38 | -0.06 |
| own_12m_swing | -0.42 | 0.45 | 0.63 | -0.54 | 0.03 |
| always long, fast | 0.41 | 0.34 | 0.55 | 0.15 | 0.36 |
| always long, swing | 0.35 | 0.36 | 0.56 | 0.50 | 0.44 |

| Pair | Sharpe | Without best year | Correlation with HO carry | Trades | Pass |
|---|---|---|---|---|---|
| pair_3m_fast | 0.38 | 0.30 | 0.06 | 139 | no, just below 0.4 |
| **pair_3m_swing** | **0.45** | **0.38** | **0.07** | 125 | **yes** |
| pair_12m_fast | 0.02 | -0.15 | 0.03 | 152 | no |
| pair_12m_swing | 0.00 | -0.43 | 0.03 | 142 | no |

Other windows for the swing pair, looked at afterwards, information only:
21 days 0.38, 42 days 0.37, 84 days 0.48, 126 days 0.33, 189 days 0.71, 252 days 0.00.

## Out-of-sample, 2023 to 24-12-2026: only pair_3m_swing opened
Sharpe **0.46** (bar 0.22), net +$1.08M, 62 trades, 52% winners, max drawdown -$0.72M, correlation with the HO carry 0.06.

| | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|
| Net, $k | -115 | +364 | +36 | +794 |
| Sharpe | -0.18 | 0.82 | 0.07 | 1.11 |

## Why we do not trust it yet
- 2026 made 74% of the OOS profit. Without 2026 the Sharpe is 0.18, without Q1 2026 it is 0.29.
- 5 trades long HO / short RB made $0.88M of the $1.08M. In-sample the same pair lost $0.55M.
- One set out of 8 passed, just above the bar. Over 11 years a Sharpe of 0.45 is about 1.5 standard errors from zero.
- 2023-26 had already been seen with other strategies. The clean test starts in January 2027.
- With equal risk next to the HO carry it adds little: about 1.10 together against 1.14 for carry alone (OOS, estimate
  from the two Sharpes and their correlation).

## Notes
- Exits are nearly all at the roll (119 of 125 in-sample): the +-3 VaR levels rarely matter.
- Days when one of the four markets is closed are skipped, so a roll on such a day is seen one day late.
  One in-sample trade affected, $4k.
- On the results page and in `config/survivors.yaml` the pair is the ticker `PAIR`. The other three pairs are saved in-sample only.
- Not in the daily run, like every backtest: run the second command below to refresh it.

## Reproduce (repo root)
    python -c "from runners.run_strategies import run_strategies; run_strategies('curve_mom')"
    python -m strategies.v1.curve_mom_pairs
The second one runs `pair_3m_swing` to the latest settle (OOS revealed 27-12-2026) and the others in-sample only.

## Retest 27-12-2026: SL and TP filled at the level
Until now a trade past its SL or TP was closed at the settle. Now it is closed at the level, and a stop pays 0.05 USD/bbl of slippage.
Same signals, same params. The tables above are the old version, the saved backtests the new one
(old ones in `data/_archive/sst_exit_at_settle_2026-12-27/`).

| | IS old | IS new | Without best year | OOS old | OOS new |
|---|---|---|---|---|---|
| **pair_3m_swing** | 0.45 | **0.57** | 0.57 | 0.46 | **0.42** |
| pair_3m_fast | 0.38 | **0.54** | 0.48 | closed | closed |
| pair_12m_fast | 0.02 | 0.25 | -0.03 | closed | closed |
| pair_12m_swing | 0.00 | 0.05 | -0.34 | closed | closed |

- pair_3m_swing still passes and stays probation. OOS net +$0.98M, 71% from 2026, Sharpe 0.29 without Q1 2026.
- **pair_3m_fast now passes in-sample** (bar 0.4). Same signal as the swing pair, only the exit differs. Out-of-sample opened, see below.
- Single markets still fail: averages between -0.07 and 0.13, always long 0.39 (fast) and 0.53 (swing).

## Out-of-sample of pair_3m_fast, opened 27-12-2026
**Pass:** Sharpe **0.48** (bar 0.27), net +$0.99M, 68 trades, 51% winners, max drawdown -$0.58M.

| | 2023 | 2024 | 2025 | 2026 | Sharpe without Q1-26 |
|---|---|---|---|---|---|
| pair_3m_fast, net $k | 178 | 447 | 67 | 300 | 0.48 |
| pair_3m_swing, net $k | -111 | 364 | 36 | 691 | 0.29 |

- Positive every year and it does not depend on Q1 2026. But it made it into the test only after the change of the SL/TP fill.
- Weekly correlation with pair_3m_swing 0.89: it is one strategy with two exits, not two. They must share one risk budget.
- Decision: both in `config/survivors.yaml` as probation, half the risk each, so we do not pick the exit after seeing the OOS.
- HO/CL and HO/RB made $0.98M of the $0.99M, RB/HO lost $0.45M.
