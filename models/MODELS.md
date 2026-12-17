# CMR market-state models

Status: **DRAFT v0.8 (17-12-2026)**: §1.0 summary of the chosen model and why; sections reordered. v0.7: COT validation done, default combo = `vol60_lag1_sigL` (§1.5). v0.6: 12 combos computed, one folder each (`config/models.yaml` cta.combos); CFTC COT fetcher added. v0.5: COT grid = 12 combos (vol 20/60/90 × lag 0/1 × σ60/σ_L). v0.4: vol lag {0,1} added to the COT grid (ladder monotonicity). v0.3: ladder reads as flow (dpos, dpos_pct replace d_index); vol incl. today kept. v0.2: step 5 switched to the pooled signed percentile (index now directional). v0.1: §1 CTA positioning model v0 (code + first run on eia_historical).

A **model** estimates a market state (who holds what, fair value, balance...). It is calibrated (e.g. vs COT), not traded. **Strategies** that trade on a model live in `strategies/STRATEGIES.md` and follow the IS/OOS freeze rules there.

```
config/models.yaml ──► models/<model>.py ──► data/models/<model>/<source>/<ticker>/*.parquet
   params                 run_<model>()          wide diagnostic tables
runners/run_models.py  (python -m runners.run_models)
```

---

## 1. CTA positioning (`models/cta.py`, spec v0 16-12-2026, validated 17-12-2026)

### 1.0 Summary: the model we use and why (17-12-2026)

**Default combo: `vol60_lag1_sigL`** (folder `data/models/cta/<source>/<ticker>/vol60_lag1_sigL/`). It is the only combo left in `config/models.yaml` → `cta.combos`; the other 11 are listed there as retired (uncomment to re-run).

| Step | Chosen setting |
|---|---|
| 1. Trend strength | t_L = (P_t − P_{t−L}) / (σ_L × √L), σ_L = std of daily $ changes over the lookback's own window, L = 20/60/125/250 |
| 2. Squash | s_L = tanh(t_L / 2) |
| 3. Aggregate | S = equal-weight mean of the 4 s_L |
| 4. Vol target | pos = S / vol_used, vol = 60d std of daily changes **up to yesterday** (lag 1), floor ½ × 252d median |
| 5. Index | signed percentile of \|pos\| vs the last 252 days → −100…+100 |
| Ladder | tomorrow's settle = P_t + k × σ60, k = −3…+3; read as flow (dpos) |

**What we did (16–17-12-2026)**
1. Chose the scope: a **positioning estimator** (what trend followers hold and where they must trade), not another trend strategy. Trend inputs only, so the ladder and washout logic stay mechanical.
2. Built v0 (vol20, lag 0, σ60) and fixed two design flaws found on real data: the index wasn't directional (→ signed percentile, §1.3), and the index can't show flow (→ the ladder reports Δpos, §1.3).
3. Found that the ladder isn't monotonic with same-day vol (big up moves buy less than small ones). The owner's desk ladder was monotonic → vol lag added to the grid (§1.4).
4. Ran 12 combos (vol 20/60/90 × lag 0/1 × σ60/σ_L) and fetched CFTC COT (managed money, NYMEX + ICE for CL).
5. Regressed weekly Δ managed money on weekly Δpos, choosing on 2017–21 and checking on 2022 → Apr-24 (§1.5).

**Why this model**
| Choice | Evidence | Reason |
|---|---|---|
| The model itself | R² on weekly flows ≈ 0.38 IS / 0.27 OOS (CL 0.40 / 0.37), t ≈ 10–12, sign hit ≈ 67% | It explains a large, stable share of speculative positioning changes, better than expected (0.10–0.30) |
| **vol60** | Best IS on all 3 tickers (mean 0.373 vs vol90 0.354, vol20 0.339); OOS equal | The only setting COT can partly separate |
| **lag 1** | COT can't separate lag 0 / 1 (0.354 vs 0.357 IS) | Tiebreak on behaviour: lag 1 gives a monotonic ladder on 100% of days (bigger move → bigger flow), like the owner's desk model. Real CTAs plausibly size on vol known at yesterday's close |
| **σ_L** | Rule winner on σ by +0.005 (noise) | Kept as the rule says; no economic reason against |
| Equal lookback weights | Blend beats every single lookback by +0.07–0.11; free weights add nothing OOS | The industry is a mix of speeds; fitted weights would be noise |
| CL = NYMEX + ICE | TOTAL ≥ NYMEX only (+0.01–0.02 IS) | Some trend money trades ICE WTI |

**Honest limits:** the 12 combos are statistically tied (spread ≈ 0.05 ≈ noise), so the choice is "good enough and well-behaved", not "proven best". Managed money ≠ CTAs (≈ 60% of weekly flow is unexplained). HO holds up least OOS (0.35 → 0.19). Validation ends 05-04-2024, so the 2025–26 regime (Hormuz) is untested.


**Goal:** estimate what systematic trend followers (CTAs) hold in oil: a daily positioning index (−100…+100) and a 1-day **CTA ladder** (index if tomorrow's settle = X).

**Scope decision:** trend inputs only (price + vol). COT is used to choose among trend settings and to scale to lots, **never** to add non-trend inputs (carry, inventories, macro) to chase R². Rationale: ladder and washout logic only hold for mechanical trend followers. An own multi-signal CTA strategy is parked (overlaps `tf`).

### 1.1 Steps, v0 base design (radj M1, daily; params in `config/models.yaml` → `cta`; chosen combo settings in §1.0)

| Step | What | Formula / parameter |
|---|---|---|
| Input | CL, HO, RB radj M1 (`eia_historical`; live later). Brent later (ICE COT) | |
| 1. Trend strength | t_L = (P_t − P_{t−L}) / (σ60 × √L) | L = 20/60/125/250d; σ60 = std (ddof 1) of daily $ changes, 60d, same definition as the `vol60` file (recomputed in the module, checked vs the file) |
| 2. Squash | s_L = tanh(t_L / 2) | divisor 2 fixed a priori |
| 3. Aggregate | S = mean(s_L) | equal weight |
| 4. Vol target | pos = S / vol_used | vol_used = max(vol20, ½ × median vol20 over 252d incl. today) → 2× leverage cap; vol20 computed in the module |
| 5. Index | **signed percentile**: sign(pos_t) × share of the previous 251 \|pos\| smaller than \|pos_t\| (ties half) × 100 → −100…+100 | one pooled distribution for long and short sizes; AUM not needed (a constant budget K doesn't change ranks) |
| Ladder | append P_t + k × σ60_t as tomorrow's settle, rerun 1–5 (σ, vol20, floor, lookback anchors and percentile window all roll one day) | k = −3…+3, step 0.5 (13 rows), every day |

- **Why it washes out:** a vol spike hits twice (smaller t in step 1, smaller size in step 4), so CTAs sell without changing view.
- **Ladder k = 0 ≠ 0 change:** an unchanged price still moves the index (lookback anchors and windows roll forward).
- **Warm-up:** 250d lookback + 252d floor median + 252d percentile → first index **07-02-2017** (data from 02-01-2015).
- **Self-checks in every run:** σ60 vs the vol60 file (≤ 0.001, file rounded to 3 dp); ladder at the *real* next settle must reproduce the real next-day index (≤ 1e-6).

### 1.2 Outputs (`data/models/cta/<source>/<ticker>/<combo>/`, overwritten on re-run)
- **Combos** (17-12-2026): `vol{20|60|90}_lag{0|1}_sig{60|L}`, listed one per line in `config/models.yaml` → `cta.combos` (delete a line to drop a failed combo). Base model = `vol20_lag0_sig60` (identical to the v0 outputs). sigL = step-1 noise σ_L over the lookback's own window. Ladder price grid = k × σ60 for **every** combo (same scenario prices, so combos compare like for like). Vol floor = ½ × median of the combo's own (lagged) vol.
- Warm-up: vol20 → 07/08-02-2017, vol60 → 05/06-04-2017, vol90 → 18/19-05-2017 (lag 1 = one day later); sigL adds none.
- `index.parquet`: valuedate · asof · ticker · combo · matkey · px · sigma60 · t_20…t_250 · s_20…s_250 · S · vol (combo window, lagged) · vol_floor · vol_used · pos · index (rows from the first valid index, newest first).
- `ladder.parquet`: valuedate · asof · ticker · combo · matkey · k · px_scen · px_chg · S_scen · vol_used_scen · pos_scen · dpos · dpos_pct · index_scen (13 rows per date). `sigma_scen` dropped (only meaningful for sig60). **Read the ladder as flow:** dpos = pos_scen − pos_t (→ lots once COT gives K); dpos_pct = dpos / pos_t, unstable when pos_t ≈ 0 (|dpos_pct| > 200% on 9.6% of CL rows, |pos| < 0.02 on 6.5% of days) → use dpos for analysis.

### 1.3 First run (16-12-2026, eia_historical, 07-02-2017 → 05-04-2024)
- Rows: CL 1,815 · HO 1,803 · RB 1,803 (ladder × 13). Checks: σ diff 0.0005, ladder self-check exact.
- **Index v0.1 (rejected): percentile of signed pos, stretched to −100…+100.** Not directional: in trending years the window holds only longs, so percentile 0 = "least long". Mar-2022 CL: S +0.55…+0.82, pos +0.06 → index −80 while CTAs were long.
- **Two separate long/short distributions (rejected):** the minority side is too thin. Rolling 252d, minority side < 25 obs on 21% (CL) / 31% (HO) / 24% (RB) of days, < 10 obs on 5% / 25% / 18%, min 0–1. A tiny first short after a bull year would print ≈ −90.
- **Index v0.2 (current, pooled signed):** sign agrees with pos on 99.5% of days (the rest = 0, smallest size of the year).

| | CL | HO | RB |
|---|---|---|---|
| days ≥ +80 | 14% | 14% | 17% |
| days ≤ −80 | 8% | 9% | 3% |
| mean run at ≥ +80 / ≤ −80 | 9.2d / 6.1d | 9.6d / 7.7d | 8.8d / 6.9d |

- CL check dates: 24-12-2018 −75 · 17-03-2020 −76 · 26-10-2021 +95 · 15-03-2022 +10 (long, small after the vol washout) · 17-03-2023 −99 · 05-04-2024 +95.
- **Index vs ladder (decided 16-12-2026):** the index is a rank, so it compresses at the extremes: CL 05-04-2024 −3σ moves it only 95 → 90 while **pos falls 43%**. One number can't be both gauge and flow: **index = gauge** (crowding vs history, ±80), **ladder = Δpos** (flow).

| CL 05-04-2024, 1-day | −3σ | −2σ | −1σ | 0 | +1σ | +2σ | +3σ |
|---|---|---|---|---|---|---|---|
| px | 83.58 | 84.69 | 85.80 | 86.91 | 88.02 | 89.13 | 90.24 |
| dpos_pct | −43% | −25% | −6% | +10% | +17% | +15% | +6% |

- Asymmetry = the washout: −3σ sells 43%, +3σ buys 6%, because a big move raises vol20 (0.95 → 1.27 / 1.14) faster than tanh conviction grows. Vol incl. today kept (CTAs rebalance at the close with today in their vol). Tested alternatives: vol up to t−1 → monotonic but symmetric (−22% / +27%), the vol effect just arrives a day later; vol60 in step 4 → +3σ +15%, hump gone (vol20 vs 60 is in the COT grid). k = 0 ≠ 0 (+10%) = windows roll.
- Linear index (pos / theoretical max at the 2× cap) rejected as gauge: max 70, median 10, never ±80.
- Trade-off accepted: after a one-sided year, the other side needs a comparably big size to reach ±80. If it bothers us, lengthen the window (2–3y), don't split distributions.

### 1.4 COT validation design (pre-registered 16/17-12-2026)
- Data: CFTC disaggregated futures-only, managed money net, weekly as of Tuesday close (released Friday).
- Regress **weekly changes**, not levels (levels of two slow series give spurious R²): ΔMM = a + Σ K_L × Δ(s_L / vol_used), K_L ≥ 0. K_L = implied lookback mix and scale (lots per unit of pos).
- Grid (12 combos, 17-12-2026): vol window step 4 {20, 60, 90} × **vol lag step 4 {0, 1}** × σ in step 1 {σ60, σ_L}. vol90 added after a desk tip that CTAs tend to size on 90d vol (ladder monotonic at lag 0: CL/HO/RB 89/83/88% of days). Fixed: tanh divisor, floor, index. Choose on IS 2017–21, check R² holds on OOS 2022–Apr-24; collapse = overfit.
- **Vol lag (added 16-12-2026):** lag 0 = vol incl. today's move (current v0); lag 1 = vol up to yesterday's close. Only lag 1 makes the 1-day ladder monotonic on every day (pos monotonic across k: CL vol20/60/90 = 46/83/89% of days, HO 40/75/83%, RB 44/79/88%; S alone 100%). Owner's desk ladder was monotonic, which suggests lag 1; COT decides. Lag 1 shifts the vol washout one day later (CL 05-04-2024 −3σ/+3σ: −43%/+6% → −22%/+27%). Code: `vol_lag` param in `config/models.yaml`, added when the COT stage is built.
- Rolling 2y fit only for stability (rolling R², K) and for today's lot scaling; never to pick parameters.
- Expectation (judgment): R² ≈ 0.3+ on weekly changes is good, since MM includes discretionary funds. R² itself = share of spec positioning that is trend-driven.

### 1.5 COT validation result (17-12-2026, report: project file `cta-model/reports/cta_cot_regression_v0.md`)
- Weekly Δ managed-money net (TOTAL; CL = NYMEX + ICE) vs Δpos, Tuesday to Tuesday. IS 2017–21, OOS 2022 → 05-04-2024 (118 weeks).
- R² on changes, all 12 combos: CL 0.36–0.40 IS / 0.32–0.37 OOS; HO 0.29–0.35 / 0.16–0.21; RB 0.32–0.39 / 0.27–0.31. Newey-West t 8–13, sign hit ≈ 67%. Prediction on record was 0.10–0.30.
- Rule winner (mean IS R²): `vol60_lag0_sigL` 0.380 / OOS 0.284, passes ½ IS on all 3. Combos are statistically tied (spread ≈ 0.05 ≈ noise). Only the vol window matters IS (vol60 > vol90 > vol20); OOS equal. Lag 0 vs 1 invisible in weekly data; sig60 vs sigL +0.005.
- Lookbacks: equal-weight blend beats every single lookback by +0.07–0.11 IS (best single = L20); free NNLS weights add nothing OOS → equal weights kept.
- Scale (vol60_lag0_sigL): K ≈ CL 142.5k · HO 804 · RB 1,157 contracts per unit pos.
- **Decision (owner, 17-12-2026): default combo = `vol60_lag1_sigL`** (vol60 from COT; lag 1 because COT can't separate lags and lag 1 gives the monotonic ladder the owner's desk model had; sigL = rule winner on σ). IS 0.379 / OOS 0.274.

### 1.6 Open
1. Ladder extensions: split dpos into trend part + vol part (proposed, not decided). 5-day horizon dropped (owner, 17-12-2026).
2. 2026 washouts (Hormuz) are not in eia_historical (ends 05-04-2024): need live or Bloomberg history joined.
3. Later trading uses (in STRATEGIES.md once defined): fade ±80 (touch vs cross-back), crowding filter for `tf`/`mom`, trigger-level flow signal.
4. Ladder in contracts: dpos × K from a rolling 2-year COT fit (to discuss).
