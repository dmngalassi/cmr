# CMR market-state models

Status: **v1.1 (21-12-2026)**: §1.10 live revalidation with Brent (ICE COT): combo kept; B, RB validated; CL lots indicative; HO index only; CFTC semi-weekly COT handled; CL/HO breakdown is on the short leg; K stays 104w rolling. v1.0 (17-12-2026): §1.9 two indices (rank_index + p97_index), chosen by backtest on IS only. v0.9: §1.7 rolling COT scale K (lots, % OI) + dashboard Money Flow → CTA. v0.8: §1.0 summary of the chosen model and why; sections reordered. v0.7: COT validation done, default combo = `vol60_lag1_sigL` (§1.5). v0.6: 12 combos computed, one folder each (`config/models.yaml` cta.combos); CFTC COT fetcher added. v0.5: COT grid = 12 combos (vol 20/60/90 × lag 0/1 × σ60/σ_L). v0.4: vol lag {0,1} added to the COT grid (ladder monotonicity). v0.3: ladder reads as flow (dpos, dpos_pct replace d_index); vol incl. today kept. v0.2: step 5 switched to the pooled signed percentile (index now directional). v0.1: §1 CTA positioning model v0 (code + first run on eia_historical).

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
- **Self-checks in every run:** σ60 vs the vol60 file (≤ 0.001, file rounded to 5 dp since 27-12-2026); ladder at the *real* next settle must reproduce the real next-day index (≤ 1e-6).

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
4. ~~Ladder in contracts~~ → done, §1.7.
5. Live price tree holds only 30 days (02-11 → 14-12-2026): the model needs ~520 days of warm-up, so the Apr-24 → Nov-26 gap must be filled (source to decide) before the model or K can run on live.

### 1.7 Rolling COT scale K (`models/cta_k.py`, 17-12-2026)
- **K = contracts per unit of pos**, so lots = pos × K, flow = dpos × K, % OI = lots / COT OI (TOTAL) × 100. % OI is the headline unit: K isn't comparable across products (pos is 1/$ for CL, 1/($/gal) for HO/RB).
- Fit per COT week T: ΔMM net (TOTAL) = a + K × Δpos, weekly changes, **trailing 104 weeks** up to and incl. T (expanding from 52; NaN before → first K 10-04-2018). K ≥ 0 (negative slope → 0). Params: `config/models.yaml` → `cta.k`.
- **Why 2y, not 1y (owner, 17-12-2026):** SE(K) ≈ K × √((1−R²)/(R²(n−2))): R² 0.35 → ±19% on 52 weeks vs ±13% on 104; HO (R² 0.2) ±29% vs ±20%. 1y noise > 1y of AUM drift. K_52 / r2_52 saved as diagnostics only, never used for lots.
- **Real release dates (27-12-2026):** `release_date` is now the day the CFTC published, not always as-of + 3: `config/cot_release_dates.csv` (100 off-schedule weeks since 2010: holidays → Monday, shutdowns 2013 / 2018-19 / 2025, ION 2023), then the API load date (`:created_at`), then the lag rule. Pre-2022 holiday weeks are inferred (rule right on 205 of 208 weeks since 08-2022); 4 of the 2013 shutdown dates are the latest possible day. K values unchanged, only the day each K starts applying (live: 169 of ~2,220 days per CFTC ticker, median 1–2%). ICE Brent: +3 (Friday); from 26-12-2026, if a later daily run finds the report missing, release = first day we got it (`data/cot/ice/fetch_log.csv`); older ICE delays not modelled. Brent swap-dealer short / spread / net were empty from 2021 (ICE renamed the columns), now filled. Weekly lots (`K_used`) now use the last K released before T instead of always K_{T−1}: 32 of ~512 weeks change (shutdowns, ION; median ~2%, max 15% HO); static R² unchanged, rolling R² moves ≤ 0.004, no lots verdict changes.
- **No look-ahead:** COT as of Tuesday is released Friday → K_T applies from release_date; daily K = latest release ≤ day (`attach_k`); weekly pos_lots on week T uses the last K released before T (normally K_{T−1}).
- Output `data/models/cta/<source>/<ticker>/<combo>/k.parquet` (one row per COT week, newest first): valuedate · release_date · asof · ticker · combo · exchange · pos · dpos · mm_net · dmm · oi · mm_net_pct_oi · n_weeks · K · a · r2 · t_nw · K_52 · r2_52 · K_used · pos_lots · pos_pct_oi.
- First run (eia_historical, vol60_lag1_sigL, last week 02-04-2024): CL K 236k (R² 0.45), HO 1,167 (0.21), RB 1,569 (0.33). **K drifts a lot**: CL year-end K 138k (2018) → 93k (2022) → 236k (2024); K_52 swings more (84k–226k). Rolling is necessary; the full-IS K (142.5k) would be wrong by ±50% in most years.
- Levels: pos × K ≠ MM net (CL 02-04-2024: 68k vs 193k). MM holds non-trend money too; only **changes** should co-move (R² 0.3–0.45).

### 1.8 Dashboard (Money Flow → CTA, 17-12-2026)
`dashboard/pages/flow/cta.py` → `dash_utils/cta_sections.py`. Page controls: price tree (eia_historical default) + combo. Complex overview (E: CL/RB/HO index on one chart). Tabs WTI · RBOB · ULSD: KPI row (index, Δ5d, book in pos/lots/% OI, S, sizing vol vs floor, days since |index| ≥ 80) · 4-panel trend chart (radj M1 + SMA20/50 shaded when |index| ≥ 80, index, RSI14, MACD) · ladder for any date (bars = flow in the chosen unit, line = index_scen, realised next settle marked) · trigger levels (A: pivot dpos = 0, book flip, index ±80, interpolated on the rungs) · trend speeds s_L (B) · sizing vol vs floor (C) · COT MM vs pos × K with rolling R² and K (D).

### 1.9 Two indices: rank_index and p97_index (owner, 17-12-2026)
- **Problem:** the rank compresses at the extremes. CL 05-04-2024: the book moves −28% / +20% across ±3σ but the rank only 92 → 96, so the index can't show how big the book is versus its peak.
- **Alternatives rejected:** % of 1y max |pos| (one spike day sets the scale for a year: max is a median 22% and up to 40–50% above p95, and it jumps when the max rolls out); separate max long / max short (the minority side's extreme is < 25% of the majority's on 22–36% of days → a tiny first short prints −100, same flaw as the v0.2 split distributions); p99 (≈ 3rd largest day, behaves like the max).
- **Kept both** (`config/models.yaml` → `cta.size_quantile: 0.97`), same 252d window incl. today, pooled long + short:
  - `rank_index` = sign(pos) × percentile of |pos| (the v0.2 index, renamed): uniform, stable base rates.
  - `p97_index` = 100 × pos / q97(|pos|), **uncapped**: linear in the book, robust to one spike (≈ 8 days set q97). > 100 = bigger than the usual extreme of the year.
- Ladder: `rank_index_scen`, `p97_index_scen` (scenario pos included in the window); self-check covers both.
- Same crowded threshold ±80 for both. First run (06-04-2017 → 05-04-2024, % of days):

| | CL | HO | RB |
|---|---|---|---|
| rank ≥ +80 / ≤ −80 | 13.6 / 8.4 | 14.1 / 8.1 | 17.3 / 4.3 |
| p97 ≥ +80 / ≤ −80 | 8.4 / 4.7 | 9.7 / 6.4 | 9.3 / 1.8 |
| p97 \|x\| > 100 · min / max | 6.2 · −149 / +187 | 6.5 · −189 / +140 | 6.4 · −160 / +157 |
| corr(rank, p97) | 0.95 | 0.97 | 0.97 |

- CL 05-04-2024: rank 95 vs p97 79 (ladder −3σ / +3σ: rank 92 / 96, p97 57 / 94). Days since crowded: 0 on rank, 129 on p97 → the two disagree most in long one-sided trends.
- **Choice rule (pre-registered):** strategies are backtested on both indices; the index is chosen on **IS only**, OOS revealed once for the winner (STRATEGIES.md §1.8). Dashboard: page toggle rank / p97 (default rank, owner 17-12-2026).

### 1.10 Live revalidation (21-12-2026, `models/cta_k.py` run_cta_validation, params `cta.validation`)
- **Why:** price tree moved to `live` (Barchart 2014 → + finzdata), 2.7 new years (Apr-24 → Dec-26, Hormuz regime), Brent added with its own COT (ICE Futures Europe, 2011 →, merged into `data/cot/cftc/disagg_fut.parquet`).
- **Design (pre-registered before the run):** each ticker vs its OWN COT TOTAL (CL: CFTC NYMEX + ICE WTI · B: ICE Europe · HO, RB: CFTC NYMEX), weekly Δ, same 12-combo grid. **IS 02-01-2017 → 31-12-2024, OOS 01-01-2025 → 16-12-2026** (103 weeks). Select on mean IS R² over the 4 tickers; pass = every ticker OOS R² ≥ ½ IS; switch only if a passing challenger beats the incumbent by > 0.03.
- **Rule outcome:** no combo passes (all fail CL and/or HO; vol20 fails HO only). Ranking IS: vol90 ≈ vol60 (0.339–0.331) > vol20 (0.29). **Incumbent `vol60_lag1_sigL` kept**, no post-hoc change.
- **Data check:** CL IS R² 0.396 on live vs 0.40 on EIA (v1.0) → live tree consistent with EIA.

| vol60_lag1_sigL | IS r2 | OOS r2 (refit) | OOS r2_strict (IS a, K) | OOS rolling-K R² (104w, K_{T−1}) | OOS sign hit |
|---|---|---|---|---|---|
| CL | 0.396 | 0.194 (fail, threshold 0.198) | 0.068 | 0.074 | 61% |
| HO | 0.281 | 0.114 (fail) | 0.112 | 0.079 | 60% |
| RB | 0.337 | 0.248 | 0.242 | 0.235 | 68% |
| B | 0.311 | 0.336 | 0.308 | 0.324 | 69% |

- **Status (21-12-2026):** **B, RB validated** (index, ladder, lots). **CL: index + ladder direction OK, lots indicative only** (rolling-K R² 0.07, 2y R² 0.18 < 0.2). **HO: index only.** Lots rule made formal: lots are used only if rolling-K R² OOS ≥ 0.2.
- **CL diagnosis:** the signal still co-moves (refit 0.19) but MM's response per unit pos fell ~60% (K 236k 2024Q2 → 91k 2026Q4, from 2025Q3), while B's K held (187–243k). Strict OOS 0.07 = the IS scale no longer applies. Data checked: ICE WTI reports throughout (OI 0.57 → 0.86M), CL TOTAL OI +30% (2.16 → 2.9M) with K falling.
- **HO diagnosis:** y is ΔMM only, so this is **discretionary managed money, not hedgers**: trend share of MM flow fell in 2025Q3–2026Q2 (1y R² 0.01–0.11), recovering (0.39 in 2026Q4).
- **Tests run on the incumbent, none adopted:**
  - *K in % of OI* (test A): K_oi drifts more (cv higher on all 4) and rolling R² lower → **rejected**, K stays in lots.
  - *Faster K:* OOS rolling R², box104 / EW13 / EW26 / box52 (K_52): CL 0.074 / 0.225 / 0.180 / 0.202 · HO 0.079 / 0.085 / 0.079 / 0.031 · RB 0.235 / 0.219 / 0.229 / 0.235 · B 0.324 / 0.322 / 0.322 / 0.309. Mean gain EW13 +0.035 but RB falls; EW26 +0.025 → **not adopted** (rule: > +0.03 and B, RB not worse). Faster K helps **CL only** (K lag in a shrinking K), at ~2× the K noise.
  - *Drivers* (static, OOS dr2 > 0.05 and |t| > 2 to support): CL + ΔMM_B: IS +0.036 (t 3.8), OOS +0.001 (t 0.3) → **spread-book story rejected** for 2025–26. HO + Δ(HO×42 − CL): OOS +0.029 (t 2.5) → below the bar, **partial driver** (crack/fundamental MM flow).
- **CFTC semi-weekly COT (from the report as of Mon 14-12-2026, release 9336-26):** as of Monday → released Wednesday, as of Wednesday → released Friday (+2 days). Raw and clean keep both; `cot.yaml cftc.semiweekly_from` sets release_date = as-of + 2. Models use **one report per week** (`cta.k.semiweekly_from`, `semiweekly_keep_dow: 2` = Wednesday, released Friday → same K timing as before). ICE Brent stays weekly (Tuesday, +3 assumed).
- **Two-leg K (owner idea, same day; read-only test, incumbent, not in code):** pos⁺ = max(pos, 0), pos⁻ = max(−pos, 0); ΔMM_long ~ Δpos⁺ (K_L), ΔMM_short ~ Δpos⁻ (K_S); implied net = K_L·Δpos⁺ − K_S·Δpos⁻ (rolling 104w, K_{T−1}).
  - OOS rolling R² of the implied net vs single K: CL 0.193 vs 0.073 · B 0.301 vs 0.324 · HO 0.065 vs 0.080 · RB 0.202 vs 0.236 → mean +0.012, 3 tickers worse → **not adopted**. Legs alone fit worse than net (R² 0.00–0.32 vs 0.11–0.40): gross positions carry more discretionary noise, netting removes it → **ΔMM net stays the target**.
  - **Finding: the CL / HO breakdown is on the SHORT side.** Static K, IS → OOS: CL K_L 97k → 73k, **K_S 140k → 44k**; HO K_L 500 → 814, **K_S 746 → ≈0 (R² 0.00)**; B K_L 102k → 129k, K_S 91k → 92k; RB K_L 1,000 → 995, K_S 790 → 530. In 2025–26 MM stopped adding trend shorts in WTI and diesel (plausibly Hormuz tail risk: no one wants to be mechanically short crude / diesel into a supply shock); longs still respond.
  - **Desk implication:** for CL and HO, downside forced selling on the ladder (lots) is likely **overstated**; long-side crowding still valid. Two-leg K only helps CL (lets the dead short leg drop out).
- **Commercials vs trend (Δ(pm_net + sd_net) ~ Δpos, static):** slope negative on all 4, IS R² 0.22–0.27, t −10 to −13; OOS still negative (B, HO, RB R² 0.21–0.25, t ≈ −4; CL weaker, R² 0.04, t −2.1). Producers / swap dealers take the other side of trend flows. Partly accounting (net positions sum to zero across categories); the information is that commercials, not other reportables, absorb it. Hedgers are not in y, so they don't explain the low MM R² directly.
- **Data checks:** live vs EIA CL IS R² 0.396 vs 0.40. ICE Brent: 52 weeks / year 2011–2025 (53 = holiday-shifted Monday as-of 24-12-2012, 31-12-2018, or 53 Tuesdays in 2024), OI 06-01-2026 = 3,221,926 matches ICE. CL TOTAL: ICE WTI reports continuously (OI 0.57 → 0.86M). CFTC semi-weekly from 14-12-2026, Wednesday report used (above).
- **Rolling K path (104w K, end of quarter; last col = 1y fit R², Q1-25 → Q4-26):**

| | Q2-24 | Q1-25 | Q3-25 | Q1-26 | Q4-26 | 1y R² |
|---|---|---|---|---|---|---|
| CL | 236k | 216k | 186k | 144k | 91k | 0.40 → 0.10 |
| B | 239k | 234k | 225k | 213k | 187k | 0.42 → 0.30 |
| HO | 1,166 | 1,211 | 783 | 932 | 716 | 0.26 → 0.07 (Q3-25) → 0.39 |
| RB | 1,567 | 1,409 | 1,283 | 1,090 | 964 | 0.30 → 0.26 |

  - CL = slow decay: NYMEX MM net 254k (Q1-25) → 25k (Q1-26) → 54k (Q4-26) with WTI OI higher; the 104w K lags a falling sensitivity (hence the CL gain from faster K). HO = an episode (discretionary MM in distillates), now recovering.
- **Static vs rolling:** static R² = signal quality (index, ladder direction); rolling-K R² = signal + scaling as used for lots. Lots count only if rolling-K R² OOS ≥ 0.2.
- **Desk takeaways (2025–26):** 1) read the crude CTA story from Brent first, CL lots secondary; 2) ladder downside forced selling overstated for CL / HO (short leg barely responds), long-side crowding real; 3) ICE WTI MM short covered (−66k Q3-25 → −4.5k Q4-26) while Brent MM fell 128k → 89k (08 → 15-12-2026): watch on the Brent–WTI spread.
- **Caveats:** OOS ≈ 102 weeks → R² sampling error ≈ ±0.07; every alternative K was evaluated after seeing 2025–26, so none adopted (pre-registered for 2027 instead); MM ≠ CTAs (MM also holds discretionary / fundamental funds).
- **Kept:** K = 2-year (104w) simple rolling OLS ΔMM_net = a + K·Δpos, K ≥ 0, K_{T−1} (released Friday), one per ticker vs its own COT. Every alternative tested on 21-12-2026 failed its pre-registered rule.
- **Pre-registered for the next review (end-2027, judged on 2027 data only):**
  1. CL lots with a **52-week box K**: adopt for CL if its 2027 rolling-K R² ≥ 0.2 and > box104.
  2. CL / HO **two-leg K** (K_L, K_S): adopt for a ticker if its 2027 rolling R² of the implied net is ≥ 0.2 and > single K by > 0.03.
  3. **r2_strict** (IS fit applied to OOS) becomes the official OOS metric of the pass rule.
- Open: why CL's MM response shrank (trend AUM moving to Brent? test with B vs CL K ratio); does the short-leg recovery lead a CL/HO fit recovery; HO crack term as a second regressor for HO lots; dashboard flags ("lots indicative" when rolling R² < 0.2, K_L / K_S note next to the CL/HO ladder).

## 2. Index roll: BCOM and S&P GSCI vs open interest (`models/index_roll.py`, v1 28-12-2026)

**Question:** do the monthly index rolls move OI, and does that give a trading edge? **Answer:** they move OI, no edge found.

### 2.1 Definitions (params, weights, AUM and sources in `config/index_roll.yaml`)
- **Contracts:** GSCI sells M1 and buys M2 every month (business days 5-9). BCOM sells M1 and buys M3 every second month (days 6-10; CL/HO/RB even months, Brent odd). M positions are fixed at the start of the month. Business days are counted on the CL calendar.
- **OI excess** = OI change on days 5-9 minus 5 × the mean daily change on days 2-4 and 10-12, same contract. One window for both indices because BCOM's flow also shows on days 5-9.
- **Expected lots** = AUM × weight / (price × 1,000 bbl), price = settle of the sold contract on day 4. Net = 60% of gross (CFTC 2014-15, assumption).
- **AUM quality:** `published` (within 45 days), `interpolated`, `held` (after the last figure), `missing`. BCOM starts in mid-2020; GSCI has one figure (2017).
- **Limits:** index lots cannot be observed; the excess includes everyone who rolls on the same days. In BCOM months the M1 excess is BCOM and GSCI together. GSCI 2017 weights are estimated.

### 2.2 Outputs (`data/models/index_roll/live/<ticker>/`, rebuilt on every run)
| File | One row per | Content |
|---|---|---|
| `daily` | date × contract (M1-M7) | business day, phase, role in each index, OI, OI change |
| `rolls` | month × index | contracts, weight, AUM, expected lots, OI change and excess (sold, bought), M4-M7 control. `provisional` until day 12 |
| `price_study` | month × spread (M1-M2, M1-M3) | change before / during / after, USD/bbl. **Stops at `price_study.end` (31-12-2022)** to keep later prices unseen |

### 2.3 Results
- **OI excess, k lots per roll, 2015-26, BCOM roll months vs other months (t of the difference):** M3: CL 20.5 vs 4.3 (4.5), B 18.6 vs 1.1 (6.3), RB 3.5 vs 1.4 (2.7), HO 3.7 vs 1.0 (3.1). M4-M7 between 0.3 and 0.9 in both.
- **Price 2015-22, days 5-9, M1-M2:** CL -8.9 c/bbl (t -2.0), B -5.1 (-1.6), RB -8.7 (-1.3), HO -4.0 (-0.4).
- **OI shift (both legs) vs M1-M3 change in the same days, rank correlation:** CL -0.40, RB -0.29, B -0.13, HO 0.00 (noise band ±0.29, 48 rolls). The CL link is real in-sample but the shift is known only on day 12.
- **Trading test (reversal after the roll, in-sample 2016-22, 4 products):** Sharpe 0.30, -0.32 without 2020; random calendars reach 0.58 (95th percentile). Fails. Out-of-sample 2023-26 not opened.

### 2.4 Upkeep
- Daily job `index_roll` in `config/schedule.yaml` (after `prices_calcs`). Dashboard: Money Flow → Index Roll.
- **By hand, once a year (November):** add next year's weights, check the contract tables, add new AUM figures. Missing weights only print a warning and leave expected lots empty.
