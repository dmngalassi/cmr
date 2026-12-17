# CMR market-state models

Status: **DRAFT v0.5 (17-12-2026)**: COT grid = 12 combos (vol 20/60/90 × lag 0/1 × σ60/σ_L). v0.4: vol lag {0,1} added to the COT grid (ladder monotonicity). v0.3: ladder reads as flow (dpos, dpos_pct replace d_index); vol incl. today kept. v0.2: step 5 switched to the pooled signed percentile (index now directional). v0.1: §1 CTA positioning model v0 (code + first run on eia_historical).

A **model** estimates a market state (who holds what, fair value, balance...). It is calibrated (e.g. vs COT), not traded. **Strategies** that trade on a model live in `strategies/STRATEGIES.md` and follow the IS/OOS freeze rules there.

```
config/models.yaml ──► models/<model>.py ──► data/models/<model>/<source>/<ticker>/*.parquet
   params                 run_<model>()          wide diagnostic tables
runners/run_models.py  (python -m runners.run_models)
```

---

## 1. CTA positioning (`models/cta.py`, spec v0, 16-12-2026)

**Goal:** estimate what systematic trend followers (CTAs) hold in oil: a daily positioning index (−100…+100) and a 1-day **CTA ladder** (index if tomorrow's settle = X).

**Scope decision:** trend inputs only (price + vol). COT is used to choose among trend settings and to scale to lots, **never** to add non-trend inputs (carry, inventories, macro) to chase R². Rationale: ladder and washout logic only hold for mechanical trend followers. An own multi-signal CTA strategy is parked (overlaps `tf`).

### 1.1 Steps (radj M1, daily; params in `config/models.yaml` → `cta`)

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

### 1.2 Outputs (`data/models/cta/<source>/<ticker>/`, overwritten on re-run)
- `index.parquet`: valuedate · asof · ticker · matkey · px · sigma60 · t_20…t_250 · s_20…s_250 · S · vol20 · vol_floor · vol_used · pos · index (rows from the first valid index, newest first).
- `ladder.parquet`: valuedate · asof · ticker · matkey · k · px_scen · px_chg · sigma_scen · S_scen · vol_used_scen · pos_scen · dpos · dpos_pct · index_scen (13 rows per date). **Read the ladder as flow:** dpos = pos_scen − pos_t (→ lots once COT gives K); dpos_pct = dpos / pos_t, unstable when pos_t ≈ 0 (|dpos_pct| > 200% on 9.6% of CL rows, |pos| < 0.02 on 6.5% of days) → use dpos for analysis.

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

### 1.4 COT validation / calibration (phase 2, not built)
- Data: CFTC disaggregated futures-only, managed money net, weekly as of Tuesday close (released Friday).
- Regress **weekly changes**, not levels (levels of two slow series give spurious R²): ΔMM = a + Σ K_L × Δ(s_L / vol_used), K_L ≥ 0. K_L = implied lookback mix and scale (lots per unit of pos).
- Grid (12 combos, 17-12-2026): vol window step 4 {20, 60, 90} × **vol lag step 4 {0, 1}** × σ in step 1 {σ60, σ_L}. vol90 added after a desk tip that CTAs tend to size on 90d vol (ladder monotonic at lag 0: CL/HO/RB 89/83/88% of days). Fixed: tanh divisor, floor, index. Choose on IS 2017–21, check R² holds on OOS 2022–Apr-24; collapse = overfit.
- **Vol lag (added 16-12-2026):** lag 0 = vol incl. today's move (current v0); lag 1 = vol up to yesterday's close. Only lag 1 makes the 1-day ladder monotonic on every day (pos monotonic across k: CL vol20/60/90 = 46/83/89% of days, HO 40/75/83%, RB 44/79/88%; S alone 100%). Owner's desk ladder was monotonic, which suggests lag 1; COT decides. Lag 1 shifts the vol washout one day later (CL 05-04-2024 −3σ/+3σ: −43%/+6% → −22%/+27%). Code: `vol_lag` param in `config/models.yaml`, added when the COT stage is built.
- Rolling 2y fit only for stability (rolling R², K) and for today's lot scaling; never to pick parameters.
- Expectation (judgment): R² ≈ 0.3+ on weekly changes is good, since MM includes discretionary funds. R² itself = share of spec positioning that is trend-driven.

### 1.5 Open
1. Ladder extensions (proposed, not decided): split dpos into trend part (conviction at unchanged vol) + vol part (de-risking); 5-day horizon with a linear price path.
2. 2026 washouts (Hormuz) are not in eia_historical (ends 05-04-2024): need live or Bloomberg history joined.
3. Later trading uses (in STRATEGIES.md once defined): fade ±80 (touch vs cross-back), crowding filter for `tf`/`mom`, trigger-level flow signal.
