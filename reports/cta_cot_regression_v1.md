# CTA model vs managed money: live revalidation report v1 (21-12-2026)

**Bottom line:** on the live price tree, the trend model still explains **31–40% of weekly managed-money flows in sample** (2017–24) in CL, B, HO and RB. Out of sample (2025–26, the Hormuz regime) it holds for **Brent and RB** but fails for **CL and HO**. The combo stays **`vol60_lag1_sigL`** and K stays the **104-week simple rolling regression**. The CL/HO breakdown sits almost entirely on the **short side**: managed money stopped adding trend shorts in WTI and diesel.

## Setup (pre-registered 21-12-2026)
- **Prices:** live tree (Barchart 2014 → 18-12-2026 + finzdata), radj M1. The 12 combos (vol 20/60/90 × lag 0/1 × σ60/σL) are rebuilt in memory.
- **COT:** CFTC disaggregated futures-only (CL = NYMEX + ICE WTI, HO and RB = NYMEX) and, new, **ICE Futures Europe Brent** (2011 →, same layout), merged into `data/cot/cftc/disagg_fut.parquet`.
- **y** = weekly ΔMM net, **x** = weekly Δpos, **one regression per ticker against its own report**, so crude isn't counted twice.
- **Windows:** IS 02-01-2017 → 31-12-2024 (~418 weeks), OOS 01-01-2025 → 16-12-2026 (~102 weeks).
- **Rule:** rank on mean IS R² over the 4 tickers. Every ticker must keep OOS ≥ ½ IS. The incumbent is replaced only if a challenger beats it by more than 0.03.
- **Metrics:** static R² (signal quality), **strict OOS** R² (IS a and K applied to OOS, as in v0), and **rolling-K R²** (Δpos × K_{T−1}, with K from the trailing 104 weeks and no intercept, exactly as the dashboard builds lots).

## 1. Data checks
- **Live vs EIA:** CL IS R² is 0.396 on live vs 0.40 on EIA, so the two price trees agree.
- **ICE Brent:** 52–53 weeks every year, OI on 06-01-2026 matches ICE (3,221,926). The 53-week years are holiday-shifted Mondays, not duplicates.
- **CL TOTAL:** ICE WTI reports continuously (OI 570k → 860k) and ICE + NYMEX = TOTAL every quarter.
- **The CFTC went twice-weekly from 14-12-2026** (Monday as-of released Wednesday, Wednesday as-of released Friday, 2-day lag; CFTC release 9336-26). Both reports are stored. Release lag is +2 from 14-12-2026, and the models use the **Wednesday** report, so K keeps its Friday timing.

## 2. Ranking (static R², mean over CL/B/HO/RB)
- Top 8 combos sit within 0.02 IS R² (0.318–0.339). **They're tied.** Only vol20 is clearly worse (0.28–0.29).
- **No combo passes OOS.** All vol60/vol90 combos fail on CL and HO, and all vol20 combos fail on HO. When every parameter set fails on the same tickers, the cause is the regime, not the parameters.
- **Verdict: keep `vol60_lag1_sigL`.**

## 3. Incumbent by ticker (`vol60_lag1_sigL`)

| ticker | R² IS | strict OOS | bar (½ IS) | rolling-K R² IS / OOS | sign hit IS / OOS | status |
|---|---|---|---|---|---|---|
| CL | 0.396 | 0.068 | 0.198 | 0.37 / 0.07 | 72% / 61% | ❌ index OK, **lots indicative** |
| B | 0.311 | 0.308 | 0.156 | 0.32 / 0.32 | 70% / 69% | ✅ index, ladder, lots |
| HO | 0.281 | 0.112 | 0.141 | 0.29 / 0.08 | 64% / 60% | ❌ **index only** |
| RB | 0.337 | 0.242 | 0.169 | 0.33 / 0.24 | 66% / 68% | ✅ index, ladder, lots |

**Lots rule (made formal):** lots count only if the rolling-K R² OOS is ≥ 0.2.

## 4. Why CL and HO broke

### Rolling K, 2024 → 2026 (104w K, end of quarter)

| | Q2-24 | Q1-25 | Q3-25 | Q1-26 | Q4-26 | 1y fit R² Q1-25 → Q4-26 |
|---|---|---|---|---|---|---|
| CL | 236k | 216k | 186k | 144k | **91k** | 0.40 → **0.10** |
| B | 239k | 234k | 225k | 213k | 187k | 0.42 → 0.30 |
| HO | 1,166 | 1,211 | 783 | 932 | 716 | 0.26 → 0.01 (Q4-25) → **0.39** |
| RB | 1,567 | 1,409 | 1,283 | 1,090 | 964 | 0.30 → 0.26 |

- **CL:** a slow decay, not a single shock. WTI OI grew ~30% (2.16M → 2.9M) while NYMEX MM net fell from 254k to −17k. Non-trend players grew, so MM's response per unit of trend shrank. The 104-week K always lags a falling sensitivity, so it over-sizes flows.
- **HO:** an episode. The fit collapsed in Q3-25 and is recovering now. It's discretionary MM trading distillate fundamentals, not hedgers (producers and swap dealers are not in y).

### The short side broke (two-leg diagnostic, static K)

| | K long IS → OOS | K short IS → OOS |
|---|---|---|
| CL | 97k → 73k | **140k → 44k (−69%)** |
| HO | 500 → 814 | **746 → ≈0** (R² 0.00) |
| B | 102k → 129k | 91k → 92k |
| RB | 1,000 → 995 | 790 → 530 |

In 2025–26, managed money **stopped adding trend shorts in WTI and diesel**. Longs kept responding. That's consistent with Hormuz tail risk: nobody wants to be mechanically short crude or diesel into a possible supply shock.

### Commercials (Δ producer + swap net on Δpos)
The slope is negative on every ticker (IS t −10 to −13, OOS t −2 to −4.5). Commercials absorb trend flow. Part of this is accounting, since COT nets sum to zero across categories, but commercials, not the other reportables, take the other side. The CL link weakened OOS (R² 0.24 → 0.04).

## 5. Tests rejected (bars fixed before running)

| test | result | verdict |
|---|---|---|
| K in % of OI | cv higher on every ticker, rolling R² lower | ❌ keep K in lots |
| Faster K (EW 13w / 26w, 52w box) | CL OOS 0.07 → 0.23 / 0.18 / 0.20, but RB, B and HO fall | ❌ globally, CL-only candidate |
| Two-leg K (long / short) | mean +0.012 (bar +0.03), CL +0.12, 3 tickers fall | ❌ net is the right target |
| CL + ΔMM Brent ("spread book") | ΔR² IS +0.036, **OOS +0.001** | ❌ story retired |
| HO + Δcrack | ΔR² OOS +0.029, t 2.5 (bar 0.05) | ❌ partial driver only |

## 6. Desk takeaways
1. In 2025–26, **read the crude CTA story from Brent** first. CL lots are secondary.
2. **The ladder's downside forced selling is overstated for CL and HO** right now, because the short leg barely responds. Long-side crowding is still real.
3. Brent MM went 160k → 128k → 89k in December while the ICE WTI MM short was covered (−66k in Q3-25 → −4.5k). Worth watching on the Brent–WTI spread.

## 7. Decisions
1. Combo `vol60_lag1_sigL` kept for all 4 tickers.
2. K = 104-week simple rolling regression for all 4 tickers, K ≥ 0, K_{T−1}.
3. Status: B and RB validated · CL lots indicative · HO index only.
4. **Pre-registered for end-2027, judged on 2027 data only:** CL 52-week K (pass if 2027 rolling R² is at least 0.2 and above box104), CL/HO two-leg K, and strict OOS as the official metric.

## 8. Caveats
- OOS is about 102 weeks, so the sampling error on R² is about ±0.07. CL's failure is clear on the strict metric (0.068), HO's is moderate.
- Every alternative K was evaluated after seeing 2025–26, which is why nothing was adopted today.
- Managed money is not the same as CTAs. 30–40% explained leaves room for discretionary and macro flows, and those flows are what changed in 2025–26.
