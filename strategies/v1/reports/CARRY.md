# Carry grid, frozen 26-12-2026 (written before any run)

**Idea:** what I earn in one month if the curve does not move, divided by my risk.

| Trade | Signal (fixed prices, by contract) | Risk (VaR) | Closes at the roll when |
|---|---|---|---|
| M2 outright | (M1 - M2) / VaR(M2) | VaR of M2 | M2 becomes M1 |
| M2-M6 spread | [(M1 - M5) - (M2 - M6)] / VaR(M2-M6) | VaR of M2-M6 | M2-M6 becomes M1-M5 |

**Grid: 112 tests**
- VaR window z: 10, 30, 60, 90 days (same z in the signal, the size and TP/SL).
- Threshold `fix`: long if ratio > +1, short if ratio < -1.
- Threshold `q`: long if ratio > 75th percentile of its last 90 days and > 0; short if < 25th and < 0.
- Tickers: CL, B, HO, RB without filter (64 tests); CL, HO, RB with the stocks filter (48).
- Stocks filter: 4-week stock change minus its 5-year seasonal norm. Long only if < 0, short only if > 0.
  CL = Cushing, HO = distillate, RB = total gasoline. Known at the settle of the release day.

**Rules**
- Signal at settle t, entry at settle t+1.
- Exit at the first of: -1.5 VaR, +1.5 VaR (VaR fixed at entry, checked on settles), roll.
- Roll = our roll date, 3 weekdays before the last trade date of M1.
- No entry in the 5 weekdays before the roll, nor on the roll date itself.
- After any exit, back in from the next settle if the signal is still on.
- Sizing: 1-day VaR budget $100k (M2), $25k (M2-M6). Cost 1 tick per leg per side.

**Kept from the existing global config (not discussed again)**
- An entry is skipped if the round-trip cost is above 5% of VaR. VaR floor of 5 ticks on spreads. Lot caps.
- Declared now: the 5% rule may block many M2-M6 entries, so M2-M6 is also run once without it as a
  sensitivity check. It is not part of the 112 and cannot promote anything.

**Periods:** IS up to 31-12-2022 (first signals in 2015), OOS 2023 to 24-12-2026, paper trading from January 2027.

**How we judge**
- By idea, not by single line. An idea = trade x threshold x filter (8 ideas).
- IS pass: median Sharpe over its VaR windows and tickers > 0, AND a positive average Sharpe on at least
  3 of 4 tickers (2 of 3 with the filter).
- The filter helps only if it beats the unfiltered idea on the same tickers (CL, HO, RB).
- OOS is opened once, only for ideas that pass IS. OOS pass: net PnL > 0 and Sharpe >= half the IS Sharpe.

**Known bias:** old r2v results up to December 2026 were already seen, M2-M6 included.
The only clean test is the paper trading from January 2027.

## OOS opened 26-12-2026: M2 quartiles, no filter (m2_q_v10/30/60/90)
Rule written before opening: idea as a whole (16 lines) net PnL > 0 and Sharpe >= 0.31 (half of IS 0.63).
Result: **pass, 0.44**, but Q1 2026 made 92% of the profit (Sharpe 0.04 without it). All other ideas stay closed.

| OOS Sharpe 2023-26 | v10 | v30 | v60 | v90 |
|---|---|---|---|---|
| HO | 0.93 | 1.07 | 1.06 | 0.93 |
| B | 0.65 | 0.45 | 0.25 | 0.46 |
| CL | 0.09 | -0.68 | -0.62 | -0.78 |
| RB | -0.27 | 0.12 | 0.17 | 0.26 |

**Kept for paper trading from January 2027** (config/survivors.yaml), rules unchanged:
- HO, candidate: positive every year 2023-26, Sharpe 0.90 without Q1 2026 (all windows, v10 included).
- B, tracking: almost all the profit comes from Q1 2026.
- VaR 30/60/90 together, 1/3 of the ticker's risk each. They are the same trade measured three ways
  (PnL correlation 0.7-0.8), so together they avoid picking one window after seeing the results.

**Dropped:** CL and RB (weak or negative), VaR10 (after a rally it falls close to zero and the size
explodes: RB lost 22 VaR in one trade, twice).

Bias: HO and B were chosen after seeing OOS, so expect less than these numbers live.

## Rerun 27-12-2026: prices with 5 decimals, same params
Roll-adjusted prices, time spreads, VaR and indicators were rounded to 3 decimals, too coarse for RB and HO (tick 0.0001 USD/gal): average
error 1% of a daily move on outrights, 8% on M1-M2, 4% on M2-M6. Now 5 decimals. The tables above are the first version, the saved backtests the new one.

| OOS Sharpe 2023-26, new (old) | v10 | v30 | v60 | v90 |
|---|---|---|---|---|
| HO | 0.87 (0.94) | 1.11 (1.09) | 1.07 (1.07) | 1.02 (0.94) |
| B | 0.65 (0.65) | 0.45 (0.45) | **0.04 (0.25)** | 0.46 (0.46) |
| CL | 0.09 (0.09) | -0.68 (-0.68) | -0.63 (-0.63) | -0.79 (-0.79) |
| RB | -0.12 (-0.27) | 0.14 (0.12) | 0.31 (0.17) | 0.29 (0.26) |

- Verdicts do not change: the same 7 of 8 ideas pass in-sample (M2-M6 quartiles still fails), HO stays candidate, B stays tracking.
- VaR 30/60/90 together: HO OOS 1.14 (was 1.10), B OOS 0.34 (was 0.43). Without Q1 2026 B is at -0.08 in both.
- B v60 fell because of one take profit. Entry 03-03-2026, VaR 1.7735 instead of 1.773: target 2.66025 instead of 2.6595 USD/bbl, the move on
  05-03 was 2.66. The trade closed a day later and the next entries shifted by a day, one into a stop. Do not trust small Sharpe differences on B.

## Retest 27-12-2026: SL and TP filled at the level
Until now a trade past its SL or TP was closed at the settle. Now it is closed at the level, and a stop pays 0.05 USD/bbl of slippage.
Same signals, same params. The tables above are the old version, the saved backtests the new one
(old ones in `data/_archive/sst_exit_at_settle_2026-12-27/`).

| | IS old | IS new | OOS old | OOS new | OOS new without Q1-26 |
|---|---|---|---|---|---|
| HO, VaR 30/60/90 together | 0.92 | **0.71** | 1.14 | **0.73** | 0.68 |
| B, VaR 30/60/90 together | 0.92 | **0.95** | 0.34 | **0.26** | -0.08 |
| CL, VaR 30/60/90 together | 0.24 | 0.11 | -0.74 | -0.64 | -0.73 |
| RB, VaR 30/60/90 together | -0.45 | -0.38 | 0.26 | 0.24 | 0.34 |

- HO stays candidate: positive every year (+118, +520, +153, +901 $k), but 2023 and 2025 are now thin. B stays tracking.
- M2 quartiles, all 16 lines together: IS 0.47, OOS 0.37 (was 0.60 and 0.47). Still passes.
- In-sample two ideas that passed now fail: M2 fixed with stocks and M2-M6 quartiles with stocks. 5 of 8 pass. None becomes a new pass.
- Median in-sample Sharpe by idea is lower everywhere: 0.22 for M2 quartiles, 0.04 or less for the others.
