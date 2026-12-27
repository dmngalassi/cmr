# CTA flow on M2 outrights, 27-12-2026

**Idea:** trend followers (CTAs) must buy and sell on rules, so their next trades are partly predictable. Go with them while they build a position (family T), against them when they are full (family R).

**Decision: both families rejected.** Family T passed in-sample only through its baseline and lost money in 2023-2026. Family R failed in-sample.

Rules agreed before any run. Inputs from `models/cta.py` (combo `vol60_lag1_sigL`), all refreshed by the daily run.

## Inputs

| Name | Column | Meaning |
|---|---|---|
| Trend | 100 x `S` | Strength of the trend, -100 to +100 |
| Size | `p97_index` | Position as % of its usual peak of the last year |
| Rank | `rank_index` | Share of days of the last year with a smaller position |
| New longs | 5-day change of radj M1 and of open interest (M1-M18), both up | Fresh money |
| Longs closing | Same, both down | Longs leaving |

Size and rank come from the same number, so they are tested as alternatives, never together.
Open interest reaches the daily run about two trading days late: both 5-day changes end two days before the signal.

### Is the price + open interest label true?
Checked against weekly managed money positions (COT), 2017-2022, 1,246 weeks over the 4 tickers. Right = that side moved more than the other.

| Price / open interest | Label | Right |
|---|---|---|
| Up / up | New longs | 63% |
| Down / down | Longs closing | 67% |
| Up / down | Short covering | 52% |
| Down / up | New shorts | 51% |

Overall 59%, against 58% for a guess without open interest. It says something about longs, nothing about shorts. So it is used only to confirm buys (T) and to sell full longs (R).

## Grid: 13 tests x 2 exits x 4 tickers (CL, B, HO, RB)

| Test | Rule for buying (selling is the mirror image) |
|---|---|
| T1a, baseline | Trend > 25 |
| T1b, baseline | Rank > 38 (active on the same share of days as trend 25: 56%) |
| T2 / T3 | Trend > 25 and size / rank below 70 |
| T4 | Trend > 25 and new longs (buys only, sells as T1a) |
| T5 / T6 | T2 / T3 plus new longs (buys only) |

| Test | Rule for selling when CTAs are full of longs |
|---|---|
| R1a / R1b, baselines | Size > 80 / rank > 89 (same share of days: 13%) |
| R2 / R3 | R1a / R1b and trend lower than 5 days ago |
| R4 / R5 | R1a / R1b and longs closing. Sells only |

R1 to R3 also buy when CTAs are full of shorts.

## Trading rules
- Hold M2. Signal at settle t, entry at the settle of t+1. No entry in the 5 weekdays before the roll.
- VaR 90 days for size, stop and target. Fast = +-1.5 VaR, swing = +-3 VaR. Held to the roll at most.
- Family R after a stop: no new trade until CTAs are no longer full and fill up again.
- $100k 1-day VaR, 1 tick per side.
- Pass: average Sharpe of the 4 tickers above 0.4, positive on at least 3, better than the best baseline with the same exit.

## Results: average Sharpe of the 4 tickers
In-sample March 2017 to 2022 (the model needs two years of data first), out-of-sample 2023 to 24-12-2026.
`report.py` starts in Nov-2014, so its in-sample Sharpe is lower.

| Test | Fast IS | Fast OOS | Swing IS | Swing OOS |
|---|---|---|---|---|
| T1a trend | 0.55 | -0.29 | 0.76 | -0.43 |
| T1b rank | 0.29 | -0.36 | 0.59 | -0.62 |
| T2 size room | 0.53 | -0.41 | 0.75 | -0.64 |
| T3 rank room | 0.37 | 0.18 | 0.66 | 0.00 |
| T4 new longs | 0.43 | -0.60 | 0.58 | -0.78 |
| T5 size + new longs | 0.51 | -0.55 | 0.71 | -0.60 |
| T6 rank + new longs | 0.33 | -0.11 | 0.64 | -0.10 |
| Always long (added after, for comparison) | 0.45 | 0.38 | 0.51 | 0.20 |
| R1a size full | -0.26 | not opened | -0.18 | not opened |
| R1b rank full | -0.39 | not opened | -0.38 | not opened |
| R2 size + weaker trend | 0.21 | not opened | 0.11 | not opened |
| R3 rank + weaker trend | 0.13 | not opened | -0.06 | not opened |
| R4 size + closing | 0.08 | 7 trades | 0.10 | 7 trades |
| R5 rank + closing | 0.13 | 9 trades | 0.26 | 9 trades |

- No filter (T2 to T6) beat the trend score alone in-sample. By the rules only T1a deserved the OOS; the other T sets, R4 and R5 were opened out of curiosity and count as information.
- T1a swing in-sample: $16.0M of the $16.8M came from longs, $13.1M from 2021-2022.
- T1a swing out-of-sample by year: -2.9, -2.6, -3.1, +2.9 $M. Shorts lost $5.3M of the $5.6M.
- R4 and R5 out-of-sample lost $0.1-0.6M. No trades on CL.
- T3 fast is positive out-of-sample (0.18) but below the bar, and one line in 18 can be positive by luck.

## Checks
- All signals and all trades (4,255 in-sample, 2,204 out-of-sample) reproduced by a second, independent script.
- The old v0 work had already shown CTA following failing in recent data, so 2023-2026 was not a fully clean test for this idea.

## What stays useful
The CTA model describes positioning: who is long, how full, what must be sold if price falls. Use it to read the market, not as an entry signal.

**Rerun 27-12-2026 with 5-decimal prices, same params:** average Sharpe per test moves by 0.05 at most in-sample and 0.01 out-of-sample. Still rejected.
The tables above are the first version, the saved backtests the new one.

## Retest 27-12-2026: SL and TP filled at the level
Until now a trade past its SL or TP was closed at the settle. Now it is closed at the level, and a stop pays 0.05 USD/bbl of slippage.
Same signals, same params. The tables above are the old version, the saved backtests the new one
(old ones in `data/_archive/sst_exit_at_settle_2026-12-27/`).

| Average Sharpe of the 4 tickers | IS old | IS new | OOS old | OOS new |
|---|---|---|---|---|
| T1a fast | 0.56 | 0.47 | -0.29 | -0.35 |
| T1a swing | 0.76 | 0.72 | -0.43 | -0.44 |
| T3 fast | 0.41 | 0.42 | 0.18 | 0.17 |

No verdict changes. No filter beats T1a with the same exit by the rules, family R still fails in-sample. Still rejected.
