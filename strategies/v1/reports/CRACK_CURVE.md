# Crack to curve, 27-12-2026

**Idea:** when refining margins jump, refiners want prompt barrels, so the front of the crude curve gains on the back.
Buy M1-M12 (or M1-M6) after a jump of the crack, sell it after a fall.

**Decision:** M1-M12 with 5-day change, 252-day sigma, +-3 VaR and 20 days at most (`m12_5d_s252_swing_h20`) goes to
paper trading on WTI and Brent, as **probation**. M1-M6 with the same settings is **not** a survivor.

## Rules
- Signal at settle t: change of the WTI 3-2-1 crack over 5, 10 or 20 days / standard deviation of that same change over
  the last 126 or 252 days. Above +1 buy, below -1 sell. The same WTI crack is used for WTI and Brent.
- Entry at the settle of t+1. One position at a time. The position rolls with the contract.
- Exit: +-1.5 VaR (fast) or +-3 VaR (swing), VaR 90 days of the spread itself, or after 5, 10, 20 days.
- SL and TP are filled at the level, a stop pays 0.05 $/bbl of slippage (assumption).
- $100k 1-day VaR per trade, 1 tick per leg per side. The 5% cost filter is off: it would block most entries.
- First day 01-04-2016. `report.py` starts in Nov-2014, so its in-sample Sharpe is slightly lower (0.49 instead of 0.54 on CL).

## In-sample, all 144 lines (72 sets x CL and B)

| Family | Median Sharpe | Positive lines | Worst | Best |
|---|---|---|---|---|
| M1-M6 fast | -0.17 | 6% | -0.56 | 0.10 |
| M1-M6 swing | 0.27 | 86% | -0.36 | 0.53 |
| M1-M12 fast | 0.08 | 69% | -0.39 | 0.44 |
| **M1-M12 swing** | **0.32** | **97%** | -0.09 | 0.93 |

The first run of the grid had exits at the settle. M1-M12 swing was the only family that beat both the same rule on the
spread itself and random signals.

## Out-of-sample, 2023 to 24-12-2026: only 5 days, sigma 252, swing, 20 days

| | IS | OOS | OOS without Q1-26 | OOS net, $M | Max drawdown, $M | Trades | Winners |
|---|---|---|---|---|---|---|---|
| **M1-M12 CL** | 0.49 | **0.64** | 0.47 | 2.45 | -1.14 | 48 | 58% |
| **M1-M12 B** | 0.56 | **0.99** | 0.40 | 3.82 | -1.72 | 50 | 62% |
| M1-M6 CL | 0.44 | 0.08 | 0.17 | 0.34 | -1.81 | 49 | 51% |
| M1-M6 B | 0.08 | 0.67 | 0.19 | 2.74 | -2.04 | 50 | 60% |

| Net, $k | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|
| M1-M12 CL | 779 | 733 | -686 | 1,625 |
| M1-M12 B | 675 | 1,146 | -1,101 | 3,104 |
| M1-M6 CL | 535 | 648 | -625 | -218 |
| M1-M6 B | 934 | 979 | -1,538 | 2,368 |

M1-M6: CL fails out-of-sample (less than half of in-sample), B had almost nothing in-sample.

## Why we do not trust it yet
- Q1 2026 made $1.1M of the $2.5M on CL and $2.6M of the $3.8M on B.
- The parameters are fragile. With sigma 126 and 252 averaged, in-sample (2016-22): threshold 1.25 instead of 1
  takes the Sharpe from 0.76 to 0.08, +-2 VaR to 0.19, a 7-day change to 0.25. Expect about 0.4-0.5, not 0.64-0.99.
- It is not a clean OOS: 2023-26 had been looked at for this grid before the final choice. The clean test starts in January 2027.
- CL and B use the same crack signal, so they are not two independent bets (weekly P&L correlation 0.46).
- 2025 lost money on both: longs stopped in January and June (CL and B) and in April (B), one B short stopped in March.
- Levels touched during the day and lost before the settle are not seen by the backtest.

## Reproduce (repo root)
    python -c "from runners.run_strategies import run_strategies; run_strategies('crack_curve')"
    python -c "from backtest.report import run_report; run_report('crack_curve', 'm12_5d_s252_swing_h20', reveal_oos=True)"
    python -c "from backtest.report import run_report; run_report('crack_curve', 'm6_5d_s252_swing_h20', reveal_oos=True)"
