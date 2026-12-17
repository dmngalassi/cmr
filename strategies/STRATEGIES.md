# CMR trading strategies

Status: **DRAFT v0.8 (16-12-2026)**: added 2.6 inventory strategies (`inv_surp`, `inv_lvl`) on EIA weekly stocks; OOS revealed for 4 candidates: only HO `inv_surp/dist_s8` passes (probation), crude and level signals back to idea. v0.7: full re-run with revised costs (crack 0.01) + cost filter (1.3b); OOS re-revealed for all sets, candidate verdicts identical to the first reveal.
Rules that apply everywhere: `.claude/rules/trading.md` (radj for changes, fixed for levels, join on `matkey`).

---

## 1. Framework

```
config/strategies.yaml ──► strategies/signals.py ──► backtest/engine.py ──► backtest/report.py ──► dashboard (later)
   params per strategy       run_signals()             run_backtest()          run_report()
```

Each stage does one job and stages talk only through saved tables (inspectable in pandas).

| Stage | Input | Output (new files only) |
|---|---|---|
| Signals | fixed, radj, var/vol, sma/rsi (`px/eia_historical/...` or `px/...`) | `signals/<dataset>.parquet` |
| Backtest | signals + radj + var | `pnl/<dataset>.parquet`, `trades/<dataset>.parquet` |
| Report | pnl + trades | `_reports/<strategy>/<param_set>/report.parquet` |

### 1.0 Storage layout
```
data/sst/<source>/<T>/<strategy>/<param_set>/
    params.yaml                 # snapshot of the exact params used
    signals/<dataset>.parquet
    pnl/<dataset>.parquet
    trades/<dataset>.parquet
data/sst/<source>/_reports/<strategy>/<param_set>/report.parquet
```
- `source` = `eia_historical` | `live` (never mixed; same param_set can be run on both and compared).
- `param_set` = named block in `config/strategies.yaml` (`base`, `sl25`, `all5`...). Readable names, no hashes. Iterate freely on a set while only IS has been looked at (`params.yaml` = params of the latest run). Once OOS is revealed (`oos_revealed.yaml` stamp written by the report), the set is frozen: changes need a new name or `_v2`, the runner refuses otherwise.
- `dataset` in the filename as in px (`outright`, `ts12`); `mseries` is a column inside.
- **Naming:** `strategy` = family (`r2v`, `tf`, `mom`, `mr`); `param_set` = `{signal}[_{threshold}][_{exit}]`, exit suffix only when it differs from the family default (e.g. `tf/sma_20_50`, later `tf/sma_20_50_swing`). r2v sets keep their historical names (`swing_p80`...): r2v has one signal, so its variants are exit + threshold, and the frozen sets can't be renamed.
- Example: seasonality on CL outright + ts12, one param set → 8 files (params.yaml + 3 × 2 parquet + 1 report). All 5 tickers → 5 × 7 + 1 = 36.

### 1.1 Signal table
`signal` = the position we **want** at the close of t (−1, 0, +1). **No lag in signals**: the lag lives only in the engine.

| valuedate | strategy | ticker | dataset | mseries | matkey | signal_value | signal |
|---|---|---|---|---|---|---|---|
| 04-06-2019 | r2v | CL | outright | 2 | 082019 | 1.07 | +1 |

### 1.2 Sizing (VaR budget)
- `lots = floor(budget / (VaR60_t × contract_size))`, budget = **1-day VaR per trade, per dataset: outright $100,000, ts12 $25,000** (ts12 from liquidity: ~250-lot cap × ~0.10 spread VaR × 1,000; at $100k the cap bound on ~97% of crack ts12 trades).
- `contract_size` is in the price's uom: CL 1,000 bbl (USD/bbl); RB, HO 42,000 gal (USD/gal); cracks RB_CL, HO_CL 1,000 bbl (built in USD/bbl).
- VaR = VaR60 of the exact instrument traded (same ticker, dataset, mseries), known at signal date t.
- Size fixed at entry, no daily resizing. < 1 lot → no trade.
- **VaR floor** (`global.var_floor`, per dataset/ticker): 5 ticks on ts12 (CL/cracks 0.05 USD/bbl, RB/HO 0.0005 USD/gal). VaR_eff = max(VaR60, floor) in the r2v denominator, sizing and TP/SL. Rationale (a priori, not fitted): VaR60 ≈ 3rd-worst of 60 whole-tick moves; below ~5 ticks one day changes it by >20%.
- **Lot cap** (`global.max_lots`, all datasets): CL 1,000 · RB, HO 500 · RB_CL, HO_CL 250 (desk liquidity estimate). When it binds, risk per trade is below the $100k budget, so compare sets on PnL per unit of risk, not raw PnL.
- Trades carry `var_floored` and `lots_capped` flags; report how often they bind, never tune them on PnL.
- Example: CL M2 VaR60 = 1.80 → 100,000 / 1,800 = **55 lots**.

### 1.3 Execution
- Signal at settle t → entry at settle t+1 → first PnL = radj Δ(t+1 → t+2).
- Daily PnL = lots × radj Δ × contract_size.
- Exits checked on **settles only** (no intraday data): if a settle breaches a level, exit at that settle. Gaps through stops are kept (realistic, worse than the level).
- Costs (`strategies.yaml` → `cost_per_side`, × `legs_per_dataset`): 1 tick per side per leg. CL 0.01 USD/bbl = $10/lot, RB/HO 0.0001 USD/gal = $4.20/lot. Cracks (HO_CL, RB_CL) = **0.01 USD/bbl = $10/lot**, as the CME crack spread futures trade as one instrument (1,000 bbl, tick 0.01). ts12 pays both legs (legs = 2). Round trip = 2 × side cost; with `roll_mode: same_day` each calendar roll costs another round trip (column `rolls` in trades).

### 1.3b Cost filter (`max_cost_pct_var`)
Cost as % of risk decides whether an edge can survive. Break-even hit rate ≈ 50% + cost%VaR/3 (fast exits), 50% + cost%VaR/6 (swing).
- Rule (global, all strategies and exits): **block an entry if round-trip cost / VaR_eff > `max_cost_pct_var` = 5%** (VaR_eff = floored VaR60 used for sizing). Signal stays; the engine skips the entry and counts the blocked days (console print).
- Global, not exit-dependent: a 5% tax is already +1.7pp (fast) / +0.8pp (swing) of hit rate needed; simple and one less parameter to tune.
- Example: CL ts12, VaR 0.09 → 2 × 0.02 / 0.09 = 44% → blocked. CL outright, VaR 2.00 → 0.02 / 2.00 = 1% → trades.
- Report metric `cost_pct_var` = mean(trade cost / (entry VaR × lots × size)), includes roll costs, so it can sit above 5% for trades that roll.

Median entry cost % VaR60 (M1, 2015–Apr-24):

| Instrument | outright | ts12 |
|---|---|---|
| CL | 1.0% | 44% |
| HO | 0.4% | 13% |
| RB | 0.3% | 5.7% |
| HO_CL | 2.0% | ~26% |
| RB_CL | 1.5% | ~13% |

→ ts12 trades only in vol spikes (e.g. CL ts12 rsi IS: 342 entry days blocked, 2 trades left, both Apr-2020). Outright is unaffected.
- Bias note: the 5% level was chosen after seeing ts12 losses. It does not help the outright survivors, but **no ts12 set is promoted on the strength of the filter alone**.

### 1.4 Exits
Evaluated daily at settle t in this order: **SL → TP → MAXHOLD → ROLL → FLIP (if enabled)**.
- SL/TP on the **cumulative radj change since entry** (USD/bbl, in our favour) vs mult × VaR60 at entry.
- **ROLL is always on**: when the held `matkey` changes (radj roll date, 3 weekdays before LTD of the front) the trade is closed at that settle. If the signal is still on, a new trade opens at the next settle (fresh size, levels and clock). One code path, every trade = one contract.
- FLIP uses the signal of t−1 (known before settle t).
- Consequence: max hold is effectively capped at the next roll (~20 trading days).

Exit profiles (fixed before testing; tune a profile for all its strategies, never one strategy alone):

| Profile | For | SL | TP | Max hold | Exit on signal flip |
|---|---|---|---|---|---|
| `fast` | mean reversion, short-term carry | 1.5 VaR | 1.5 VaR | 10d | no |
| `swing` | carry | 3 VaR (sweep: 2.5) | 3 VaR | none (= until roll) | no |
| `trend` | trend / momentum | 3 VaR | none | none (= until roll) | yes |

Why 3 VaR on swing: stops scale with √horizon. 1.5 × √(21/5) ≈ 3. 3 VaR ≈ 5σ daily ≈ 1σ monthly move; noise alone touches it ~28% of the time in 21d (vs ~45% for 1.5 VaR in 10d).


- **Roll mode** (param_set `roll_mode`, default `exit`): `exit` closes the trade on the roll (r2v sets, unchanged). `same_day` rolls the position into the new contract at the same settle (calendar roll): same trade and lots, TP/SL/max-hold counters carry on, cost = exit + entry; counted in the trades column `rolls`. Used by tf/mom/mr.

### 1.5 Re-entry
- One open position per (strategy, ticker, dataset, mseries) at a time.
- No entry on the same day as an exit. After any exit, if the signal is still on, **re-enter at the next settle** with fresh size and levels. Rationale: for state-based edges (e.g. carry) a stopped trade doesn't cancel the opportunity.
- Report re-entry trades separately (flag `is_reentry`) to check they don't just double losses.

### 1.6 Trade & PnL tables
`pnl` (daily, one row per date × mseries): valuedate · strategy · ticker · dataset · mseries · matkey (contract the day's PnL was earned on) · lots (signed, held over (t−1, t]) · radj_chg · gross_pnl · cost · net_pnl · cum_pnl · sample
`trades`: trade_id · strategy · ticker · dataset · mseries · matkey · entry_date · exit_date · side · lots · entry_signal_value · entry_var · days_held · exit_reason (SL/TP/MAXHOLD/ROLL/FLIP/END) · is_reentry · gross_pnl · cost · net_pnl · sample
END = still open at the end of the data, marked to market without exit cost.

### 1.7 Report
Group by any of: strategy · ticker · dataset · mseries · matkey · year · sample.
Metrics: net PnL $, Sharpe (daily, annualised √252), max drawdown $, hit rate, n trades, avg $/trade, avg days held, % days in market, PnL by exit_reason.
Samples: in-sample 2015–2021, out-of-sample 2022–Apr-2024. Live (Nov-2026 →) is a separate OOS; never spliced.
Split date defined once: `strategies.yaml` → `sample_split: {is_end: 31-12-2021}`.

| File | `sample` column | Labeled by |
|---|---|---|
| signals | no | evaluation concept, not data |
| pnl | yes | `valuedate` |
| trades | yes | `entry_date` (trade belongs to the period it was decided in) |
| report | yes | grouping column (IS / OOS / ALL) |

Boundary trades (entered IS, closed OOS) make "IS PnL from pnl" ≠ "IS PnL from trades" by a few trades. Daily metrics (Sharpe, DD) use `pnl`; trade metrics (hit rate, $/trade) use `trades`.
**Implementation** (`backtest/report.py`):
```
python -m backtest.report                                  # all param sets, IS only, console pivots
run_report("r2v", "fast10_p80", group_by=["season"])       # extra dims: year, season, matkey
run_report("r2v", "fast10_p80", reveal_oos=True)           # IS + OOS + ALL, writes oos_revealed.yaml -> frozen
```
Output `data/sst/<source>/_reports/<strategy>/<param_set>/report.parquet`, one row per group. Metrics: net_pnl · sharpe (all days, √252) · max_dd · pct_in_mkt · n_trades · hit_rate · avg_trade · avg_days_held · avg_risk_usd (entry VaR × lots × size) · cost_pct_var · **net_R** (net PnL / avg risk per trade, comparable across budgets and caps) · pct_capped.

### 1.8 Tuning workflow (IS/OOS discipline)
1. **Tune on IS only**: compare param sets on IS metrics. Never look at OOS while tuning (it would become in-sample).
2. **Robust over best**: prefer plateaus (neighbouring params perform similarly) over isolated peaks; IS PnL should be spread across years, not one (e.g. 2020).
3. **Freeze**: log the chosen set in the strategy section (date, what, why).
4. **Reveal OOS once**, for the frozen set only. Accept if OOS is positive and OOS Sharpe ≥ ~½ IS Sharpe; otherwise status back to "idea". No re-tuning on OOS results.
- Code guard: `run_report(..., reveal_oos=False)` by default shows IS rows only. `reveal_oos=True` shows OOS and writes `oos_revealed.yaml` (date + params) in the param_set folder → from then on the param_set is frozen.
- Soft lock: `pnl`/`trades` files still contain OOS rows, so looking at them in pandas bypasses the guard. Discipline, not security.

---

## 2. Strategies

Template per strategy: thesis · instrument · signal · layers · params · exit profile · invalidation & risks · status.

### 2.1 Roll-to-VaR carry (`r2v`)
- **Thesis:** in backwardation, a long Mx+1 rolls up toward Mx as time passes (carry). Normalising carry by risk tells us when the carry pays enough for the volatility we take.
- **Instrument:** long/short **Mx+1 outright**. Start: x = 1 (trade M2), CL only. Later x = 1..3 (EIA history has M1–M4 only) and RB, HO, RB_CL, HO_CL. x is reported, never tuned.
- **Signal:** r2v_x = (Mx − Mx+1)_fixed / VaR60(Mx+1). +1 if r2v > 1, −1 if r2v < −1, else 0.
- **Layers:** roll from **fixed** outright (joined on `matkey`); VaR from `var/var60` (radj); PnL radj `mseries = x+1`.
- **Param sets:**
  - `fast10` (fixed ±1.0, profile `fast`): only 9 IS trades. ±1 sits outside the IS 5–95% range of r2v (−0.70 … +0.35). Kept for the record.
  - `fast10_p80` (`threshold_mode: rolling_pct`, pct 0.8, window 252, profile `fast`): long if r2v ≥ trailing-1y p80 **and** > 0; short if ≤ p20 **and** < 0. Regime-adaptive, no look-ahead, 1y warm-up.
  - `swing`, `swing_p80` (profile `swing`): 3 VaR TP/SL, no max hold → held until the roll unless a 3-VaR move. Purest carry test.
  - `trend_p80` (CL, HO outright; profile `trend`): same entry as `swing_p80`; 3 VaR SL, no TP, exit when the signal is no longer our side (incl. back to 0), else until roll. Added 15-12-2026 **before** the OOS reveal, from the IS review (regime persistence on CL; TP may cut winners).
  - `fast10_p80_bo`, `swing_p80_bo`: the p80 sets + `blackout_months: {RB: [4, 10], RB_CL: [4, 10]}` → no signal while holding an Apr or Oct RBOB contract as M2 (M1/M2 straddles the RVP switch: Mar/Apr winter→summer ≈ −0.21 USD/gal, Sep/Oct summer→winter ≈ +0.19, curve of 11-12-2026). Defined from the **spec calendar, not from PnL**. HO/HO_CL: no blackout (same spec all year; winter shape is demand, i.e. real information).
  - Tried and removed (15-12-2026): `fast10_seas`/`swing_seas` (`threshold_mode: seasonal_pct`, bands from same delivery month in previous 5y). Underperformed on IS and only starts on 2018 contracts. Code mode kept in `signals.py`.
  - ts12 sets (`*_ts12`): r2v = fly (M1−2·M2+M3) / VaR_eff(M2−M3); trade ts12 M2 (the M2−M3 spread), betting it rolls up/down into the M1−M2 level. Same layout as outright: `fast10_ts12`, `swing_ts12` (all 5 tickers, fixed ±1), `fast10_p80_ts12`, `swing_p80_ts12` (CL, HO, HO_CL), `fast10_p80_bo_ts12`, `swing_p80_bo_ts12` (RB, RB_CL, blackout held near-leg months **3, 4, 9, 10**: the fly spans two adjacent pairs, so it touches the RVP kink one month earlier than the outright).
  - Sandbox check on real HO_CL IS (15-12-2026): ts12 r2v is much wider than outright (std ≈ 2.5, range −12…+23), so fixed ±1 fires often on spreads; floor never bound (median VaR 0.105); **250-lot cap bound on ~97% of ts12 trades** (~$26k risk vs $100k budget).
- **IS finding (CL 2015–2021):** median r2v −0.10; contango dominates (2015, 2016, 2020), backwardation in 2018 and 2021, so carry rules are short-biased on this sample. Check PnL isn't just 2015/2020 (a directional bet wearing a carry label).
- **IS review (15-12-2026, before OOS reveal; IS 2015–2021 only, R = net PnL / entry risk):**
  - **IS Sharpe / net_R by param set × ticker** (re-run 16-12-2026 with cost filter; – = not run on that ticker or 0 trades (HO fixed ±1); "0 tr" = all entries blocked by the cost filter; (n tr) = fewer than 15 trades):

    | param_set | CL | HO | HO_CL | RB | RB_CL |
    |---|---|---|---|---|---|
    | fast10 | −0.40 / −6.0 | – | 0.09 / 2.5 | −0.15 / −4.8 | 0.01 / 0.5 |
    | swing | −0.45 / −8.0 | – | 0.14 / 4.7 | −0.19 / −7.1 | 0.17 / 9.1 |
    | **fast10_p80** | **0.57 / 28.0** | **0.37 / 16.7** | 0.04 / 1.7 | – | – |
    | **swing_p80** | **0.77 / 43.1** | **0.28 / 14.9** | −0.15 / −8.1 | – | – |
    | fast10_p80_bo | – | – | – | 0.31 / 10.2 | −0.05 / −1.9 |
    | swing_p80_bo | – | – | – | −0.29 / −11.4 | 0.11 / 4.9 |
    | fast10_ts12 | 0 tr | 0 tr | 0 tr | −0.30 / −3.2 (9 tr) | 0 tr |
    | swing_ts12 | 0 tr | 0 tr | 0 tr | −0.42 / −4.5 (6 tr) | 0 tr |
    | fast10_p80_ts12 | 0 tr | 0 tr | 0 tr | – | – |
    | swing_p80_ts12 | 0 tr | 0 tr | 0 tr | – | – |
    | fast10_p80_bo_ts12 | – | – | – | −0.42 / −1.1 (1 tr) | 0 tr |
    | swing_p80_bo_ts12 | – | – | – | −0.32 / −1.1 (1 tr) | 0 tr |

  - **Cost change impact:** CL/HO/RB outright identical to the previous run (cost 0.3–1% of VaR, filter never binds). Cracks move by ≤ 0.12 Sharpe (cheaper cost, a few low-VaR entries blocked). ts12 is no longer tradable: 0 trades on CL/HO/HO_CL/RB_CL, a handful on RB. Previous ts12 losses (−20 … −62R) were mostly a cost artefact of 2 legs × 1 tick on a small spread VaR.
  - **Multiple testing:** ~40 set × ticker combos; null Sharpe SE ≈ 0.38 over 7y, so best-of-40 by luck ≈ 0.8. CL swing_p80 (0.77) is not significant on its own; only consistency + OOS can argue otherwise.
  - **Weak on IS, not candidates (tested 15-12-2026, confirmed on re-run):** all `*_ts12` (untradable at our cost: blocked by the filter); fixed ±1 `fast10`/`swing` (CL negative, too few trades); RB/RB_CL `*_bo` and `*_bo_ts12` (fast vs swing disagree, e.g. RB bo +0.31 vs −0.29 → noise); HO_CL p80 (negative on both profiles). Kept in yaml for the record, not revealed. ts12 mean reversion (flipping the sign) logged as hypothesis only, not a strategy (would be data-mining).
  - **Candidates:** `swing_p80`, `fast10_p80` on CL and HO outright. 2015 = 0 trades (252d warm-up). CL profit from 2018, 2020, 2021; HO more spread out but 2018/2020 negative. fast and swing win/lose in the same years → one signal, not two confirmations.
  - **By side (sum R):**

    | set | Long | Short | note |
    |---|---|---|---|
    | CL fast10_p80 | +13.4 | +14.3 | short R only in 2018 (+8.8) and 2020 (+13.1) |
    | CL swing_p80 | +26.2 | +16.8 | short R only in 2018 (+8.4) and 2020 (+16.8) |
    | HO fast10_p80 | +17.8 | +1.7 | short side adds ~nothing |
    | HO swing_p80 | +8.7 | +9.9 | short mostly 2020 (+7.5) |

    Shorts = contango-glut trade: pay in crash years, bleed otherwise. Longs steadier, 2021 backwardation carries them.
  - **Concentration (sum R excluding best N trades):** CL fast 27.7 → 10.4 (ex-top5) → −3.8 (ex-top10); CL swing 42.9 → **18.1** → 1.1; HO fast 19.5 → 4.7 → −7.2; HO swing 18.6 → **−1.4** → −18.7. CL swing is the most robust; HO swing hangs on 5 trades.
  - **Re-entries:** most R comes from re-entries, but a re-entry after a ROLL exit is the same position rolled (1 day flat, costs ×2). R of re-entries after ROLL: CL swing +14.2, HO swing −0.5, CL fast −6.3 → regime persistence pays on CL only. Shorts exiting on ROLL lose in all 4 sets (still underwater at cycle end).
  - **Holding:** no trade survives the roll of its contract out of M2 → max ~1 roll cycle (max days_held 23 CL swing, 22 HO swing, 10 fast).
  - **Lot cap never bound** (0% capped) on outright.
  - **Carry vs beta:** both present and share one cause (tight inventories → backwardation and rising prices). Hypothesis: outright PnL is mostly beta selected by curve regime, little pure roll yield, because outright PnL is top-trade driven. (The old argument "the beta-reduced ts12 version loses" no longer holds: ts12 losses were mostly costs, and ts12 can't be tested at our cost → carry vs beta stays open; use the per-trade roll-down decomposition below.) Treat as a directional curve-regime trade; size/stress like trend-following.
  - **trend_p80 IS (15-12-2026):** CL net_R +41.5 (swing_p80 +43.1, fast10_p80 +28.0); HO +12.2 (swing +14.9, fast +16.7). Same winning/losing years (CL 2018/20/21; HO 2018 −6.1R on 25 trades of 2.7 days avg = whipsaw on flips). **No improvement → not a candidate**, not revealed. Useful result: CL is positive on all 3 exit profiles (+28 / +43 / +41R), so the edge sits in the entry signal, not in the exit tuning.
  - **Expectation for OOS (2022–Apr-24):** CL swing_p80 most likely to hold; HO likely to fail. 2022 (extreme backwardation, vol spike, Mar-22 reversal) is the stress test.
  - **Hypotheses, not tested (no tuning before reveal):** (1) `trend` profile (no TP, exit on flip) may suit the regime nature better; (2) same-day roll (`roll_mode: reenter_same_day`) to remove the 1-day flat gap; (3) roll-down vs beta decomposition per trade: expected roll-down ≈ (M1−M2) at entry × days_held / days to roll, rest = beta.
- **OOS verdict (revealed 15-12-2026, 2022 – Apr-24; sets now frozen; re-revealed 16-12-2026 after the cost re-run: identical numbers).** Rule fixed before reveal: OOS net_R > 0 and OOS Sharpe ≥ ½ IS.

    | set × ticker | IS Sharpe / net_R | OOS Sharpe / net_R | bar | result |
    |---|---|---|---|---|
    | CL swing_p80 | 0.77 / 43.1 | 0.13 / 3.1 | 0.39 | **FAIL** (positive, below bar) |
    | CL fast10_p80 | 0.57 / 28.0 | 0.84 / 16.5 | 0.29 | PASS |
    | HO fast10_p80 | 0.37 / 16.7 | 1.03 / 22.6 | 0.19 | PASS |
    | HO swing_p80 | 0.28 / 14.9 | 0.95 / 21.6 | 0.14 | PASS |

  - **Pre-reveal expectation was wrong** (expected CL swing pass, HO fail). With ~2.3y OOS the Sharpe SE ≈ 0.65, so the ranking between sets is noise; ALL-period Sharpe 0.47–0.64 on all four.
  - **OOS PnL is one episode:** 2022 Q1 (invasion squeeze, extreme backwardation, long side) = CL fast +17.6R, HO fast +22.9R, HO swing +26.5R of the OOS total. Outside Q1-22 all four are flat to slightly negative (2023 −0.4 … −4.0R). Shorts ≈ 0 OOS (no glut episode). Same pattern as IS (2018, 2020, 2021).
  - **What r2v p80 really is:** an episodic regime-capture trade (long in squeezes, short in gluts) with a small bleed in between; positive skew, trend-like. Not a steady carry harvest. Sizing/expectations must reflect long flat periods.
  - **Status after OOS:** CL fast10_p80, HO fast10_p80, HO swing_p80 → not rejected; candidates for live paper tracking (live data from Nov-26). CL swing_p80 → failed the rule; kept for reference. No promotion from curiosity reveals of other sets.
- **ts12 after the cost filter (OOS, curiosity):** 0–9 IS trades but 24–54 OOS trades on HO (2022 vol lifts spread VaR, so cost drops below 5%). Results mixed to negative (HO fast10_p80_ts12 +3.4R, swing_ts12 −13.4R, swing_p80_ts12 −7.0R). The filter lets ts12 trade only in high-vol regimes, and those trades don't show an edge either.
- **Risks:** curve can flip fast (2020 contango, 2022 squeeze); threshold ±1 to be checked against the r2v distribution.
- **Extension (later):** curve-carry ranking: each day hold the x with the highest |r2v|.
- **Status:** IS reviewed 15-12-2026; OOS revealed 15-12-2026: CL fast10_p80, HO fast10_p80, HO swing_p80 pass; CL swing_p80 fails. Next: live paper tracking.

### 2.2 Seasonal mean reversion (`seas`)
- **Thesis:** when a window's move is extreme vs the same window in past years, the seasonal is over/under-priced and tends to revert.
- **Data constraint (16-12-2026):** EIA layers start 2015. `raw.parquet` goes back further (CL 1985, HO 1994, RB 2005) but pre-2015 is a different market: WTI under the export ban (lifted Dec-2015, Cushing glut, big Brent discount) and HO = heating oil until May-2013. Decision: no pre-2015 data → **4-year lookback, first signal Jan-2019, IS = 2019–2021 (3 years)**, OOS 2022–Apr-24 as usual.
- **Signal (`seasonal_rank`, contract-aligned):** Δ10 = radj(t) − radj(10 trading days earlier). For t holding delivery month m of year Y with d trading days left before its roll, the past move for year Y−k (k = 1..4) is Δ10 on the day the same mseries held month m of Y−k with d days to roll (nearest d if that cycle was shorter). beats = years the current move exceeds. Mean reversion: short if beats ≥ `short_min`, long if beats ≤ `long_max`, else flat.
  - **Why not calendar dates:** the radj roll date moves by a few days each year (3 weekdays before LTD), so the same calendar date can be a different contract or point in the roll cycle. Example CL 15-Jun: M1 = Jul in 2020/2019 but already Aug in 2018/2017 (Jul-18 LTD 20-Jun vs Jul-20 22-Jun). Aligned 2018 reference = 13-Jun-2018 (Jul-18, 1 day to roll, Δ10 −1.57) vs calendar 15-Jun-2018 (Aug-18 roll day, Δ10 −0.75). Minor on outright, material on ts12 around the RVP months (Mar/Apr vs Apr/May are different spreads).
- **Param sets (both fixed before any run):** `seas_10d_3of4` (short ≥3/4, long ≤1/4; owner's choice) and `seas_10d_4of4` (short 4/4, long 0/4; strict extreme), each on outright and ts12 (`_ts12`) for CL, HO, RB, HO_CL, RB_CL → 20 combos. Exit `fast`, `roll_mode: same_day`.
- **Flag raised:** under no seasonality, ≥3/4 fires by luck 5/16 ≈ 31% per side (in market ~62% of days) → close to noise trading; 4/4 ≈ 6% per side. Sandbox CL: beats distribution is fat at the extremes (beats = 4 on ~25% of days) because moves are autocorrelated and vol regimes differ across years.
- **Risks:** 3 IS years incl. 2020 (Sharpe SE ≈ 0.6); 4-year sample → coarse ranks; regime breaks.
- **IS results (2019–21, Sharpe / net_R; re-run 16-12-2026 with cost filter; (n tr) = fewer than 30 trades):**

    | set | CL | HO | HO_CL | RB | RB_CL |
    |---|---|---|---|---|---|
    | seas_10d_3of4 | −0.09 / −4.2 | −0.68 / −30.9 | −0.14 / −6.2 | −0.38 / −18.0 | −0.62 / −32.4 |
    | seas_10d_3of4_ts12 | −0.16 / −1.6 (8 tr) | 0.15 / 1.2 (8 tr) | −0.80 / −5.1 (8 tr) | −0.35 / −10.5 (25 tr) | 0 tr |
    | seas_10d_4of4 | 0.21 / 8.2 | −0.57 / −21.1 | −0.58 / −20.8 | −0.51 / −19.3 | −0.31 / −14.0 |
    | seas_10d_4of4_ts12 | −0.16 / −1.6 (7 tr) | 0.53 / 4.1 (8 tr) | −0.85 / −5.4 (7 tr) | −0.20 / −5.6 (19 tr) | 0 tr |

  - **Verdict: rejected on IS.** Outright: 9/10 negative; the only positive is CL 4/4, the control with the weakest seasonality. ts12: 7–25 trades per combo after the cost filter → not testable; HO ts12 positives (0.15 / 0.53 on 8 trades) are noise and can't be promoted via the filter (rule 1.3b). Extreme moves vs past years tend to continue, not revert, consistent with tf/macd (moves persist).
  - **Caveat:** 3 IS years incl. 2020 (worst possible regime for fading extremes).
  - **Hypothesis only (not a strategy):** "seasonal momentum" (go with the extreme move). Flipping now would be data-mining; needs pre-registration and ideally live data.
  - **ts12 (old run −40 … −137R)** was a cost artefact; with the filter most entries are blocked. ts12 cost kept at 2 legs/side (owner's decision 16-12-2026).
  - **OOS (curiosity, 16-12-2026, pre-cost-change run, no promotion):** 7/20 positive, no pattern. Outright gasoline side mildly positive (RB 0.37 / 0.19, RB_CL 0.19 / 0.99, HO_CL 3of4 0.27); CL, HO and all ts12 except RB 3of4 negative (ts12 −0.4 … −2.3). Mixed signs across thresholds and datasets = noise; RB_CL 4of4 0.99 would be cherry-picking. Verdict stands: seasonal mean reversion rejected.
- **Status:** rejected on IS 16-12-2026; OOS revealed for curiosity.

### 2.3 Indicator strategies: `tf` (trend), `mom` (momentum), `mr` (mean reversion)
Added 16-12-2026. All on **radj M1**, textbook parameters fixed a priori (not tuned), `roll_mode: same_day`. Tickers/datasets chosen from economics, not results (26 combos).

| strategy | param_set | rule (signal at t, entry t+1) | tickers × dataset | exit |
|---|---|---|---|---|
| `tf` | `sma_20_50` | long SMA20 > SMA50, short below (always in) | CL, HO, RB, HO_CL, RB_CL × outright | trend |
| `tf` | `px_sma50` | long radj > SMA50, short below | same | trend |
| `tf` | `tsmom_60` | sign of the 60-day radj change | same | trend |
| `mom` | `roc20_z` | z = Δ20 radj / (VaR60·√20); long z > 1, short z < −1, else flat | CL, HO, RB × outright | fast |
| `mom` | `macd_hist` | event: MACD(12,26,9) histogram crosses 0 (up → long, down → short) | CL, HO, RB × outright | fast |
| `mr` | `rsi_30_70` | long RSI14 < 30, short RSI14 > 70 | HO_CL, RB_CL × outright; CL = control vs tf | fast |
| `mr` | `rsi_30_70_ts12` | same on the M1–M2 spread | CL, HO × ts12 | fast |

- **Why these markets:** trend from slow physical adjustment (flat price and cracks); fast momentum from flows (CTAs trade flat price, not cracks); mean reversion needs a restoring force (refinery run cuts/increases bound cracks, storage cost bounds time spreads). CL outright in `mr` is a counter-test: if trend works on CL, RSI-contrarian should lose there.
- **No look-ahead:** additive back-adjustment shifts all points up to t by the same constant, so differences, crosses, RSI and MACD at t only use data up to t.
- **Known caveats:** RB_CL `mr` may lose for a seasonal reason (spring crack build-up), not because mean reversion fails; MACD/SMA files are rounded to 3 dp (coarse for RB/HO in USD/gal); ts12 costs use 2 legs per side (owner's decision); with the 5% cost filter ts12 barely trades (1.3b).
- **Excluded for now:** ts12 for tf/mom (only if outright tf works), mom on cracks, breakout (`brk20`, overlaps roc20_z/px_sma50), parameter grids.
- **IS results (re-run 16-12-2026 with cost filter, Sharpe / net_R):**

    | set | CL | HO | RB | HO_CL | RB_CL |
    |---|---|---|---|---|---|
    | tf sma_20_50 | 0.22 / 16 | 0.41 / 29 | 0.32 / 23 | −0.61 / −44 | −0.66 / −50 |
    | tf px_sma50 | 0.14 / 12 | 0.72 / 52 | 0.07 / 5 | −0.31 / −22 | −0.51 / −44 |
    | tf tsmom_60 | 0.08 / 6 | 0.25 / 19 | 0.10 / 8 | −0.60 / −42 | −0.34 / −28 |
    | mom macd_hist | 0.34 / 15 | 0.39 / 17 | 0.17 / 8 | – | – |
    | mom roc20_z | −0.11 / −4 | 0.24 / 8 | 0.64 / 21 | – | – |
    | mr rsi_30_70 | 0.18 / 6 (control) | – | – | −0.50 / −18 | 0.22 / 7 |
    | mr rsi_30_70_ts12 | −0.08 / −0.7 (2 tr) | 0.66 / 3.3 (2 tr) | – | – | – |

  - **Cost change impact:** flat-price sets identical. Crack tf sets ~0.02 Sharpe better (cheaper cost). mr HO_CL worse (−0.38 → −0.50): the filter blocks entries when crack VaR is low (cost > 5%), which changes the trade path; not investigated, set was already rejected. rsi ts12: 2 trades each (CL both Apr-20 vol spike), untestable; HO 0.66 not promotable (1.3b).
  - **Trend works on flat price, fails on cracks:** 9/9 flat-price tf combos positive, 6/6 crack combos negative. Consistent with economics: refinery run changes pull cracks back, they don't trend.
  - **mr did not confirm "cracks mean-revert":** HO_CL −0.50, RB_CL +0.22 (mixed). tf failing on cracks ≠ RSI working; flipping tf on cracks would be data-mining.
  - **HO px_sma50 0.72** sits on the luck bar (~0.7 for 26 combos) with CL/RB siblings near 0 → not trusted alone.
  - **CL ts12 RSI (old run −107R):** mostly costs (44% of VaR per round trip). Resolved by the cost filter (1.3b): now 2 trades.
  - **Candidates (consistent, not highest):** `tf/sma_20_50` and `mom/macd_hist` on CL/HO/RB. CL/HO/RB trend together, so 3/3 ≠ 3 independent confirmations.
  - **IS deep-dive (sum R by entry year):**

    | | 2015 | 2016 | 2017 | 2018 | 2019 | 2020 | 2021 |
    |---|---|---|---|---|---|---|---|
    | sma CL | 8.1 | −4.8 | 11.7 | −8.1 | −6.1 | 22.4 | −9.0 |
    | sma HO | 10.3 | 0.5 | 4.5 | 3.8 | −12.3 | 28.1 | −9.3 |
    | sma RB | 6.3 | 1.2 | 3.7 | −4.2 | −7.7 | 28.6 | −5.2 |
    | macd CL | −4.9 | −1.6 | 13.4 | 5.8 | 1.4 | 0.0 | 0.9 |
    | macd HO | −4.8 | 16.9 | 11.1 | −7.0 | −0.6 | 1.4 | −0.3 |
    | macd RB | −2.8 | −6.2 | 10.0 | −4.0 | −5.1 | 14.8 | 1.4 |

    - `sma_20_50`: ex-2020 negative on all three (CL −8, HO −3, RB −6R). Classic trend skew: top 5 trades ≈ +45R, the rest −31 … −37R; avg win ≈ 4R vs loss ≈ −2R, hit 39–43%. 2021 negative on all three despite the rally (3-VaR SL hit on pullbacks).
    - `macd_hist`: no tail dependence (ex-top5 ≈ 0), symmetric ±1.6R, hit 54–56% on ~95 trades (SE ≈ 5% → within 1 SE of a coin flip). Gains in 2016–17, 2018–21 flat. RB short side −15R.
    - **Portfolio note:** sma_20_50 and r2v earn in the same episodes (2015 crash, 2020) → one regime-break bet expressed twice, little diversification.
  - **Pre-reveal prediction (on record):** sma_20_50 passes OOS thanks to 2022 trends (same one-episode caveat as r2v); macd_hist fails. Same rule: OOS net_R > 0 and Sharpe ≥ ½ IS. Bars: sma CL 0.11, HO 0.21, RB 0.16; macd CL 0.17, HO 0.20, RB 0.09.
  - **Not revealed (weak on IS):** px_sma50, tsmom_60, roc20_z, all crack tf sets, rsi_30_70, rsi_30_70_ts12.
- **OOS verdict (revealed 16-12-2026, 2022 – Apr-24; sets frozen; re-revealed 16-12-2026 after the cost re-run: identical numbers).** Rule: OOS net_R > 0 and Sharpe ≥ ½ IS.

    | set × ticker | IS Sharpe / net_R | OOS Sharpe / net_R | bar | result |
    |---|---|---|---|---|
    | sma_20_50 CL | 0.22 / 16.4 | 0.20 / 5.0 | 0.11 | PASS |
    | sma_20_50 HO | 0.41 / 28.9 | 0.53 / 21.8 | 0.21 | PASS |
    | sma_20_50 RB | 0.32 / 23.3 | −0.02 / −0.5 | 0.16 | FAIL |
    | macd_hist CL | 0.34 / 15.2 | 0.34 / 5.1 | 0.17 | PASS |
    | macd_hist HO | 0.39 / 16.6 | 0.40 / 6.3 | 0.20 | PASS |
    | macd_hist RB | 0.17 / 8.0 | −0.86 / −12.3 | 0.09 | FAIL |

  - **Prediction half wrong:** sma passed as expected (on CL/HO); macd was expected to fail and passed on CL/HO.
  - **sma_20_50 = again the Q1-22 episode:** HO one trade +31.5R (ex-top3 −19.6R), CL ex-top3 −7.7R; Q1-22 = CL +7.9, HO +31.5, RB +11.9, the rest mostly negative. Shorts lose OOS on all three. Same regime-break bet as r2v.
  - **macd_hist CL/HO = the only result so far NOT driven by Q1-22:** OOS Sharpe ≈ IS (0.34/0.34, 0.39/0.40); Q1-22 negative on CL (−4.6R) and HO (−2.4R), gains spread over 2022Q2–2023Q3; both sides positive. Small in size (≈ +5…6R over 2.3y), hit 50% OOS → modest, but the one candidate that could diversify r2v/sma.
  - **RB fails both** (and was the weakest IS on macd). Hypothesis (untested): RB M1 carries the summer/winter grade regime, which breaks indicator signals around the RVP switch.
  - **Curiosity side-effect (pre-cost-change run, rejected sets, no promotion):** sma_20_50 on cracks, negative IS (−0.63 / −0.67), was strongly positive OOS (HO_CL +0.62 / +45.8R, RB_CL +0.52 / +16.2R): the 2022 refining shortage was a crack super-trend. "Cracks don't trend" holds 2015–21 but not in a refining-capacity shock → regime-dependent; logged as hypothesis only.
  - **Full curiosity reveal (re-run 16-12-2026, no promotion):** every tf set is positive OOS on every ticker except CL px_sma50 (0.02) and RB sma (−0.02): tsmom_60 0.34–0.67 on all 5, px_sma50 HO 0.67 (IS 0.72, the one IS result on the luck bar that held). 2022–23 was a trend regime for flat price **and** cracks, so trend passing broadly is the regime, not 13 independent confirmations. Hypothesis to pre-register (not promoted): a trend basket (sma/px_sma/tsmom) on HO as a candidate for live tracking.
  - **ts12 OOS:** mr rsi_30_70_ts12 HO 2 IS trades → 23 OOS trades, −1.25 / −32R; seas ts12 HO −21 / −34R. In high-vol regimes the filter opens and ts12 mean reversion loses.
  - **Status after OOS:** sma_20_50 CL/HO and macd_hist CL/HO → not rejected, candidates for live paper tracking with r2v survivors. macd_hist is the diversifier; sma_20_50 overlaps r2v.
- **Discussion notes:** "momentum" in the first draft was really trend; desk distinction used here: trend = direction, slow, always in; momentum = speed/acceleration, fast, only strong moves. tsmom rationale: slow physical adjustment, slow information diffusion/herding, CTA flows (Moskowitz–Ooi–Pedersen 2012). `brk20` dropped (overlaps roc20_z/px_sma50), RSI added as the mean-reversion counter-test.
- **Status:** OOS revealed 16-12-2026: sma_20_50 and macd_hist pass on CL/HO, fail on RB. Next: live paper tracking.

### 2.4 Composite: seasonality + momentum (later)
Seasonal reversion says "stretched", momentum says "still running, wait". Combine step between signals and engine.
- **Gate study (17-12-2026, `strategies/composite_diag.py`, IS only):** survivor lines X gated by Y's position at X's decision date (agree-only / not-opposite), all 42 ordered pairs within CL and HO. Findings: r2v, tf and cta are one long trend/carry bet (same side 69–85% when both on); macd is the only diversifier (PnL corr −0.15/−0.27 vs tf). k-of-N voting leaves ≤ 5–9 entries/yr at k ≥ 3 → dropped. 11/40 gates lift Sharpe > 0.1 with ≥ 20 trades, but ~80 tests → no gate promoted. Vol-regime sizing of trend lines also rejected on IS pre-check (high-vol entries are the worst for tf/macd, opposite of the hypothesis).

### 2.6 Inventory / fundamentals: `inv_surp`, `inv_lvl` (16-12-2026)
Code: `strategies/inventory.py` (registered in `signals.py`). Data: `data/eia/weekly/detailed/stocks.parquet` (WPSR psw02, local history from 25-12-2009; Google Sheets keeps 260 weeks only). Trade radj M1, `roll_mode: same_day`. Low stocks / tighter than normal = **long**.

| Series (`series`) | Prefix | Ticker |
|---|---|---|
| `stocks_crude_commercial_cushing` | `cush` | CL |
| `stocks_crude_commercial` (ex-SPR) | `crude` | CL |
| `stocks_gasoline_total` | `gaso` | RB |
| `stocks_distillate` | `dist` | HO |

- **Seasonal base:** for week t and k = 1..5, the stored week nearest to t − k years (±3 days). `avg5y` = mean level, `d_exp` = mean weekly change. Needs all 5 → first values Jan-2015.
- **`inv_surp`** (profile `fast`): surprise = Δstocks − d_exp; z = Σ last n surprises / (sd × √n), sd = rolling std of the weekly surprise (156w, min 52, incl. t). Long z ≤ −1.0, short z ≥ +1.0 (fixed, no fitting). n = 1 (control), 4, 8 → `{prefix}_s1/s4/s8`. Live from Dec-2015.
- **`inv_lvl`** (profile `trend`): dev_pct = stocks / avg5y − 1 vs its rolling p20/p80 (156w, min 52, incl. t). Long dev ≤ p20 **and** < 0; short dev ≥ p80 **and** > 0 (r2v sign rule). `{prefix}_p80`.
- **Timing:** release = week ending (Fri) + 5 days, +1 day per US federal holiday Mon–Wed of that week (approximate on a few Christmas/New Year weeks). WPSR 10:30 ET is before the settle, so `entry: release_day` stamps the weekly signal on the last trading day **before** the release → engine entry at the release-day settle (TAS). Stamp = timing convention, no post-release data used. `entry: next_day` = Thursday-settle robustness. Releases after the last price date are not stamped.
- **Output:** besides the daily `signals/outright.parquet`, each set writes `signals/weekly_outright.parquet` (valuedate, release_date, stamp_date, stocks, avg5y, d_act, d_exp, surprise, cum, sd, dev_pct, lo, hi, signal_value, signal).
- **No consensus data:** the surprise is vs the seasonal norm, not vs analysts, so this tests post-release drift of the cumulated imbalance. Nowcast (own expectation) parked.

**IS results (16-12-2026, Sharpe / net_R, IS 2016–21):**

| param_set | CL | HO | RB | Thu entry (`next_day`) |
|---|---|---|---|---|
| cush_s1 | 0.36 / 15.6 | – | – | 0.19 |
| cush_s4 | 0.06 / 3.2 | – | – | – |
| cush_s8 | −0.07 / −3.7 | – | – | – |
| crude_s1 | 0.32 / 15.4 | – | – | 0.26 |
| **crude_s4** | **0.55 / 27.8** | – | – | 0.61 |
| crude_s8 | 0.28 / 14.0 | – | – | 0.07 |
| dist_s1 | – | 0.00 / 0.1 | – | – |
| **dist_s4** | – | **0.44 / 19.6** | – | 0.63 |
| **dist_s8** | – | **0.51 / 23.8** | – | 0.73 |
| gaso_s1 | – | – | 0.45 / 20.7 | 0.31 |
| gaso_s4 | – | – | −0.41 / −19.8 | – |
| gaso_s8 | – | – | −0.48 / −20.7 | – |
| inv_lvl `*_p80` | crude −0.38, cush −0.01 | −0.09 | −0.16 | – |

- Level (`inv_lvl`) fails everywhere: 11–30 trades, the slow state is already in the curve (r2v).
- Flow (`inv_surp`) works on crude (total > Cushing) and distillate at 4–8 weeks; gasoline only at 1 week and flips sign at 4–8 (seasonal norm too crude for gasoline: spec/blending swings).
- Thursday entry does not kill the edge (crude_s4, dist_s4/s8 even better) → drift, not only the release-day reaction.
- Concentration: crude_s4 earns on shorts, 2018–19 and 2021, loses 2020. dist_s4/s8 earn on longs, mostly 2021 (HO bull year: beta risk).
- **Overlap with survivors (IS 2016–21, daily net PnL):** corr +0.2–0.3 with r2v (same side 70–90% when both on, but both on only ~15–20% of days), ~0 with tf, −0.1/−0.2 with mom macd; corr with the M1 move 0.05–0.13 (not beta). 50/50 VaR pairs lift Sharpe in every pairing for crude_s4 / dist_s4 / dist_s8 (e.g. CL r2v fast10_p80 0.61 → 0.75, HO mom macd 0.53 → 0.80). Cushing ≈ r2v (92% same side as trend_p80), adds nothing → dropped.

**"Tight and tightening" (`level_filter`, 16-12-2026, IS survivors only).** Keep the `inv_surp` signal only if the level agrees: `sign` → long needs dev_pct < 0, short dev_pct > 0; `pct` → dev_pct beyond its rolling p20/p80 (inv_lvl bands). Sets `{crude_s4, dist_s4, dist_s8}_tt / _tt80`.

| param_set | Sharpe | net_R | IS trades | hit | avg/trade |
|---|---|---|---|---|---|
| crude_s4 | 0.55 | 27.8 | 120 | 0.57 | 23k |
| **crude_s4_tt** | **0.94** | **36.8** | 60 | 0.65 | 61k |
| crude_s4_tt80 | 0.26 | 8.5 | 52 | 0.56 | 16k |
| dist_s4 | 0.44 | 19.6 | 100 | 0.52 | 20k |
| dist_s4_tt / _tt80 | 0.19 / 0.14 | 6.2 / 4.0 | 55 / 42 | 0.45 / 0.48 | 11k / 10k |
| dist_s8 | 0.51 | 23.8 | 112 | 0.52 | 21k |
| dist_s8_tt / _tt80 | 0.23 / 0.00 | 8.2 / 0.0 | 62 / 52 | 0.48 / 0.46 | 13k / 0k |

- Crude: the sign filter removes the bad half (hit 0.57 → 0.65, avg/trade ×2.6, 2020 loss halved, longs turn positive). Strict pct filter is too tight.
- Distillate: the filter hurts. Tightening from loose levels (turning points) is where distillate earns.
- Inconsistent across products → treat crude_s4_tt with suspicion (22 sets tested on IS so far).
- **OOS candidates (decided before reveal):** CL crude_s4, CL crude_s4_tt, HO dist_s4, HO dist_s8.

**OOS revealed 16-12-2026** (rule 1.8: OOS > 0 and OOS Sharpe ≥ ½ IS):

| param_set | IS Sharpe / net_R | OOS Sharpe / net_R | OOS trades | Verdict |
|---|---|---|---|---|
| CL crude_s4 | 0.55 / 27.8 | −0.13 / −1.7 | 31 | fail → idea |
| CL crude_s4_tt | 0.94 / 36.8 | −0.07 / −0.8 | 22 | fail → idea |
| HO dist_s4 | 0.44 / 19.6 | −0.36 / −4.6 | 30 | fail → idea |
| **HO dist_s8** | 0.51 / 23.8 | **0.49 / 7.2** | 32 | **pass** (caveat: OOS PnL all 2022, longs; 2023–24 negative) |

- **Status:** HO dist_s8 joins the survivors on probation (live paper tracking); crude inventory signals back to "idea" (the tt filter did not survive: IS-fitted, as suspected).

#### 2.6b Crack versions: `{dist,gaso}_s{1,4,8}_crack` (17-12-2026)
- **Thesis:** a product stock surprise is a crack story; the outright also carries crude beta the signal can't explain. Same signal and params as the outright sets, traded on HO_CL / RB_CL radj M1 (1,000 bbl, cost 0.01 = ~3% of VaR).
- **Pre-check (before building):** HO dist_s8 outright IS gross PnL split at the same lots: crude part 1.67m (Sharpe 0.66), crack part 0.74m (Sharpe 0.57, positive 4/6 years; 2021 = crude beta: crude 2.04m vs crack 0.05m). OOS crack part (0.26) was also printed → HO_CL OOS partly seen. RB_CL clean (gasoline OOS never revealed).
- **Grid** = outright grid (n = 1/4/8, threshold 1.0, `fast`), fixed before running. Predictions written before the run: HO_CL s4/s8 IS Sharpe > 0.3, longs doing the work (hit); RB_CL s1 > 0, s4/s8 < 0 (miss: all ≈ 0).
- **IS results (2016–21):**

| param_set | Sharpe | hit | net_R | trades | max DD $m | longs R (n) | shorts R (n) | vs outright Sharpe |
|---|---|---|---|---|---|---|---|---|
| dist_s1_crack | 0.07 | 0.52 | 2.9 | 97 | −1.42 | +8.0 (50) | −2.7 (47) | 0.00 |
| **dist_s4_crack** | **0.87** | **0.59** | **37.9** | 103 | −1.15 | +24.9 (59) | **+13.0 (44)** | 0.44 |
| **dist_s8_crack** | **0.51** | 0.55 | 25.7 | 113 | −1.68 | +28.9 (72) | −3.3 (41) | 0.51 |
| gaso_s1_crack | 0.11 | 0.55 | 4.9 | 98 | −1.71 | −0.6 (48) | +5.5 (50) | 0.45 |
| gaso_s4_crack | −0.20 | 0.50 | −10.9 | 111 | −2.33 | −13.5 (57) | +2.6 (54) | −0.41 |
| gaso_s8_crack | 0.13 | 0.52 | 6.4 | 91 | −2.09 | +8.4 (54) | −2.0 (37) | −0.48 |

- net_R by year: dist_s4_crack −0.4 / 3.5 / −4.9 / 8.6 / 16.6 / 14.5 (2016→21); dist_s8_crack −9.5 / 8.6 / −6.4 / 1.7 / 22.4 / 8.8 → concentrated in 2020–21.
- Distillate: crack ≥ outright, shorts work on the crack at n = 4 (crude beta removed). Gasoline: nothing on the crack either → seasonal norm too crude for gasoline, RB_CL back to idea.
- **Caveat:** outright dist_s4 failed OOS (−0.36). If s4_crack passes, "outright s4 failed on crude beta in 2022–24" is a hypothesis to check, not a conclusion.
- **OOS candidates (decided before reveal, both, no pick on IS rank):** HO_CL dist_s4_crack, HO_CL dist_s8_crack.
- **Predictions (17-12-2026, before reveal):** dist_s4_crack OOS > 0 and Sharpe ≥ 0.43 (½ IS); dist_s8_crack OOS > 0 (lower confidence: OOS crack part 0.26 already seen). Rule 1.8 applies.

**OOS revealed 17-12-2026** (rule 1.8: OOS > 0 and OOS Sharpe ≥ ½ IS):

| param_set | IS Sharpe / net_R | OOS Sharpe / net_R | OOS trades / hit | OOS by year (R) 2022 / 23 / 24 | Prediction | Verdict |
|---|---|---|---|---|---|---|
| HO_CL dist_s4_crack | 0.87 / 37.9 | **−0.66 / −10.4** | 35 / 0.43 | +0.9 / −3.6 / −7.7 | miss | fail → idea |
| HO_CL dist_s8_crack | 0.51 / 25.7 | 0.16 / 2.3 | 32 / 0.47 | +11.1 / −1.7 / −7.2 | OOS > 0 hit | fail (0.16 < 0.26) → idea |

- OOS shorts lose on both (−10.9R / −8.2R, hit 0.39); s8 longs +10.5R. 2023–24 negative like the outright. s4_crack ex-top-3 trades −17.8R.
- "Outright dist_s4 failed on crude beta" → **rejected**: the crack s4 fails too. The IS short-side improvement on the crack did not carry over.
- **Status:** both back to idea. HO dist_s8 outright stays on probation (OOS 0.49 > crack 0.16): stripping crude did not help out of sample.

---

### 2.7 CTA crowding: `cta` (17-12-2026)
- **Thesis:** when the trend-follower book (CTA index, `models/MODELS.md` §1) is crowded, price has run ahead and CTAs must sell/buy back on any pullback. Fade the crowd: short crowded longs, buy crowded shorts.
- **Instrument:** CL, HO, RB radj M1 outright, `roll_mode: same_day`. Index file: `data/models/cta/<source>/<T>/vol60_lag1_sigL/index.parquet`. The index at t uses the settle of t (lag 1 is on vol only), so signal at t → entry t+1 (engine).
- **Grid (owner, fixed a priori, 8 sets × 3 tickers = 24 IS combos, threshold 80 not swept):**

    | axis | values |
    |---|---|
    | entry | `touch`: −1 while index ≥ +80, +1 while ≤ −80 (state, re-enters after exits) · `unwind`: −1 on the first close below +80 after ≥ +80, +1 on the first close above −80 after ≤ −80 (event) |
    | index | `rank_index` · `p97_index` (§1.9 of MODELS.md; choose on IS only) |
    | exit | `fast` (1.5/1.5 VaR, 10d) · `swing` (3/3 VaR, no max hold; same_day roll → until TP/SL) |
- **IS = Apr-2017 → 2021** (index warm-up); Sharpe counts the flat 2015 – Mar-2017 days, so compare cta sets on net_R / within the family.
- **Pre-run prediction (on record):** `touch` loses (crowded trends keep running: CL tf IS entries made while crowded same side = +16.7R); `unwind` is the one with a flow story.
- **Crowding filter on tf/mom (idea B): dropped as a strategy.** IS pre-check CL: binds on 2/29 sma_20_50 trades (rank; both winners, +16.7R) and 6/69 macd_hist; p97 0/29 and 4/69. tf enters at flips when CTA positioning ≈ 0, so the filter is near no-op and cuts the trend tail; tf/mom OOS is already revealed anyway.
- **Luck bar:** ~0.7 IS Sharpe for 24 combos, few events (unwind ≈ 15–35 per ticker IS) → judge pooled across tickers, not one cell.
- **IS results (net_R, 17-12-2026):** touch loses on 11/12 combos (prediction held). Best: `unwind80_rank_fast` CL 9.8 / HO 6.7 / RB 6.8 (Sharpe 0.44 / 0.27 / 0.29); rank beats p97 → index choice = rank.
  - IS deep-dive (pooled): 79 trades = 49 episodes (19 hit 2–3 tickers the same week), +23.4R, hit 56%, t ≈ 1.5; 2017 = 16.5R of it; shorts +20.6R, longs +2.8R.
  - Pre-reveal prediction: CL passes, HO/RB fail.
- **OOS verdict (revealed 17-12-2026, 2022 – Apr-24; `unwind80_rank_fast` frozen).** Rule: OOS net_R > 0 and Sharpe ≥ ½ IS.

    | ticker | IS Sharpe / net_R | OOS Sharpe / net_R | OOS trades | bar | result |
    |---|---|---|---|---|---|
    | CL | 0.44 / 9.8 | −0.91 / −8.4 | 11 | 0.22 | FAIL |
    | HO | 0.27 / 6.7 | 0.54 / 2.0 | 2 | 0.14 | pass on 2 trades → untestable |
    | RB | 0.29 / 6.8 | 0.03 / 0.2 | 8 | 0.15 | FAIL |

  - Pooled OOS: 21 trades, −6.2R, hit 48%; ex-top3 −12.4R. CL shorts −9.0R on 4 trades (2022–24 crowded longs kept running). Prediction wrong on CL.
  - Few OOS events (21 vs 79 IS over ~half the time): cause not checked.
- **Full curiosity reveal (17-12-2026, other 7 sets, NO promotion agreed before the run).** Prediction on record: touch worse OOS, other unwind sets ≈ 0 or negative → **wrong**.

    | set | IS net_R CL / HO / RB | OOS net_R CL / HO / RB | OOS sum R (trades) |
    |---|---|---|---|
    | touch80_rank_fast | 2.9 / −13.5 / −15.8 | −0.5 / −7.7 / 0.6 | −7.6 (51) |
    | touch80_rank_swing | −10.2 / −10.1 / −15.2 | 0.4 / −4.5 / −3.5 | −7.6 (18) |
    | touch80_p97_fast | −3.4 / −12.3 / −18.1 | 2.2 / −0.9 / 11.0 | +12.3 (33) |
    | touch80_p97_swing | −10.5 / 1.6 / −18.8 | 5.0 / −1.1 / 5.7 | +9.7 (14) |
    | unwind80_rank_fast | 9.8 / 6.7 / 6.8 | −8.4 / 2.0 / 0.2 | −6.3 (21) |
    | unwind80_rank_swing | −10.1 / 13.3 / 3.2 | −13.5 / 6.5 / 4.6 | −2.4 (14) |
    | unwind80_p97_fast | 2.3 / 8.6 / −3.9 | 7.2 / 4.8 / 5.9 | +17.9 (16) |
    | unwind80_p97_swing | −7.2 / 6.8 / −8.5 | 6.1 / 2.7 / 1.0 | +9.9 (9) |

  - **The index ranking flips:** IS rank > p97, OOS p97 > rank (all 4 p97 sets positive, all 4 rank sets negative). A choice that flips out of sample = the rank/p97 difference is noise at these sample sizes, not an edge.
  - unwind80_p97_fast positive on all 3 OOS (Sharpe 1.11 / 0.84 / 1.10) but 16 trades, and IS was weak (RB −3.9R). Choosing it now = choosing on OOS.
  - Hypothesis (not promoted): `unwind80_p97_fast` as a live paper-tracking candidate (Nov-2026 →), the only clean test left.
  - **Why the flip (17-12-2026, diagnosis after the reveal, hypothesis only):** rank and p97 unwinds are mostly *different trades* (IS 12 shared of 127, OOS 1 of 36), so the IS/OOS gap is two small separate samples (IS gap ≈ 0.9σ = noise, OOS ≈ 2σ before the 8-set / correlated-ticker haircut). Mechanics: p97 = 80 sits at rank ≈ 85, so p97 fires **early** in an unwind (median signal: book −28…−35% from 20d peak, rank 83–86); rank fires **late** (IS −26%, OOS **−43%** from peak, −20% in 5d → most forced flow already done). 2022–24 vol made unwinds faster (vol targeting cuts size quicker; CL |rank| ≥ 80 on 1% of 2022 days vs 38–47% in 2017/2021), so "late" = too late. Testable ex ante: a trigger on book drawdown from peak / ladder flow (idea C), pre-registered on a new set.
- **Status:** back to **idea**. Not promoted. No re-tuning on OOS; any variant (e.g. short-only, ladder trigger C) = new pre-registered set.

#### 2.7b CTA band trend: `cta/band50_90_rank_{fast,swing}` (owner, 17-12-2026)
- **Thesis:** ride the CTA build-up, step out before the crowd is full (mirror of the fade).
- **Rule:** enter on the cross up through +50 (prev < 50 ≤ today < 90; mirror −50). Hold until rank ≥ +90 (FLIP) or TP / SL / MAXHOLD. **No exit** when rank falls back below 50. Re-arm only on a fresh cross (90 → 70 or an SL at 70: no re-entry; 70 → 45 → 55: entry). Rank only (rank vs p97 = noise, 2.7). Exits: `fast` and `swing`.
- **Engine:** signals carry `signal` = entry event and `hold` = state; with `hold` present the engine FLIP-exits on hold and never re-enters without a new event (`backtest/engine.py`; strategies without `hold` unchanged, regression checked on cta/unwind80_rank_fast).
- **Caveats on record:** designed after the 2022–24 reveal of this family → **OOS not clean**, live tracking is the real test. Overlaps `tf` (sign of the index = sign of a 20–250d tsmom blend); the new part is the exit before crowding.
- **IS (Apr-2017 – 2021), pooled CL/HO/RB:**

    | set | net_R CL / HO / RB | Sharpe CL / HO / RB | trades | sum R | hit | t |
    |---|---|---|---|---|---|---|
    | band50_90_rank_fast | 14.2 / 17.0 / 6.4 | 0.57 / 0.72 / 0.21 | 99 | +37.6 | 63% | 2.1 |
    | band50_90_rank_swing | 9.8 / 27.4 / −5.1 | 0.28 / 0.78 / −0.12 | 71 | +32.0 | 61% | 1.2 |
  - fast by entry year: 2017 20.3 · 2018 8.5 · 2019 4.7 · 2020 0.1 · 2021 4.1 (not 2020-driven, unlike tf; 2017 = 54%). Both sides positive (long +20.8R / 61, short +16.8R / 38). Ex-top5 +19.6R. Only 4/99 exits at 90 (FLIP): with fast, the 10d max hold ends most trades before 90.
  - swing: 2019 −17.0R, ex-top5 +10.2R → weaker, lumpier.
- **Cross variant `cross50_rank_{fast,swing}` (owner, 17-12-2026, added before the band run on the owner's side):** same ±50 cross entry, no ±90 exit, exit when the index falls back through ±50 (45 → 50 enter, 47 exit) or TP / SL / MAXHOLD. Config: `exit_at: null, exit_back: true`.

    | set | net_R CL / HO / RB | trades | sum R | hit | t | avg days | ex-top5 | by year 17 / 18 / 19 / 20 / 21 |
    |---|---|---|---|---|---|---|---|---|
    | band50_90_rank_fast | 14.2 / 17.0 / 6.4 | 99 | +37.6 | 63% | 2.1 | 6.5 | +19.6 | 20.3 / 8.5 / 4.7 / 0.1 / 4.1 |
    | band50_90_rank_swing | 9.8 / 27.4 / −5.1 | 71 | +32.0 | 61% | 1.2 | 18.2 | +10.2 | 28.3 / 20.1 / −17.0 / 3.7 / −3.0 |
    | cross50_rank_fast | 4.0 / 23.5 / 8.9 | 147 | +36.2 | 54% | 2.2 | 3.8 | +19.5 | 30.5 / 3.8 / −5.8 / −1.3 / 9.0 |
    | cross50_rank_swing | 9.4 / 30.7 / 14.4 | 147 | +54.3 | 46% | 2.5 | 6.4 | +33.5 | 29.5 / 7.2 / −6.5 / 9.7 / 14.4 |
  - All 4 positive pooled; 11/12 ticker cells positive. 2017 (Apr–Dec) carries 30–80% of every set. HO strongest everywhere.
  - Multiple testing: 4 band/cross sets on top of the 8 fade sets, all designed after the family's OOS reveal → treat t ≈ 2–2.5 as "interesting", not proven.
- **Entry level check (17-12-2026, IS only, diagnostic runs on copies, not saved as sets):**
  - Response curve: signed move (CTA side) from the t+1 settle over 10d, VaR units, by |rank| bucket, pooled: 0–20 +0.16 · 20–40 +0.14 · 40–60 +0.32 · 60–80 +0.21 · 80–100 +0.17. **Every bucket positive** → the edge is mostly the *sign* of the CTA book (trend), not its level. Per ticker the best bucket differs (CL 80–100, HO 40–60, RB 80–100) → no common shape.
  - Entry grid (sum R pooled / t):

    | enter | cross fast | cross swing | band fast | band swing |
    |---|---|---|---|---|
    | 30 | 36.9 / 2.1 | 34.1 / 1.4 | 12.6 / 0.7 | 29.7 / 1.2 |
    | 40 | 26.0 / 1.4 | 29.7 / 1.3 | 21.0 / 1.2 | 24.8 / 1.0 |
    | 50 | 36.2 / 2.2 | **54.3 / 2.5** | 37.6 / 2.1 | 32.0 / 1.2 |
    | 60 | 35.4 / 2.2 | 37.9 / 1.9 | 31.3 / 1.8 | 24.3 / 0.9 |
    | 70 | 33.6 / 2.2 | 29.1 / 1.5 | 0.3 / 0.0 | −5.6 / −0.2 |
  - **cross fast = plateau** (26–37R at every level): the level barely matters → robust. **cross swing 50 = a peak** (neighbours 30–38R): expect ~35R, not 54. band needs room to 90: dies at 70.
  - Decision: keep **50** as an a-priori anchor (rank is a percentile → 50 = "book above its median size of the last year"), not as an optimum. No walk-forward threshold: with per-ticker shapes this different it would chase noise.
- **Status:** IS done, OOS not revealed (owner's call). Most robust candidate: `cross50_rank_fast`.

#### 2.7c CTA flow: `cta/flow0_z1_fast`, `cta/flowpast3_z1_fast` (owner, 17-12-2026)
- **Thesis:** ride the CTA flow. Main: **ladder k = 0 flow** = pos tomorrow at an unchanged settle − pos today (anchors and vol windows rolling), known at the close of t. Control: **past flow** pos_t − pos_{t−3} (≈ momentum; CL Δpos vs same-day move corr 0.70).
- **Why it looked promising:** CL IS, k = 0 flow vs the real next-day Δpos corr 0.50, median |k0| / |actual| = 0.54 → about half of tomorrow's CTA flow is mechanical and known tonight.
- **Rule:** z = flow / trailing 252d std (incl. t, full window); +1 if z > 1, −1 if z < −1, else 0 (state). Entry next settle, `fast` exit. Config `entry: flow, flow: ladder0 | past`.
- **IS (Apr-2017 – 2021):**

    | set | net_R CL / HO / RB | Sharpe CL / HO / RB | trades |
    |---|---|---|---|
    | flow0_z1_fast | −20.0 / −11.0 / −16.4 | −0.47 / −0.23 / −0.36 | 270 |
    | flowpast3_z1_fast | −1.1 / 6.9 / 6.5 | −0.03 / 0.15 / 0.14 | 263 |
  - **Not a timing problem:** mean signed move in VaR units when |z| > 1 is ≈ 0 already on the flow day itself (t → t+1: CL −0.03, HO 0.00, RB 0.00) and slightly negative after (t+1 → t+2: −0.06 / −0.02 / −0.04). The predictable flow does not show up in settle-to-settle prices: either priced in (everyone runs the same model) or too small vs other flows.
  - The negative sign is consistent on 3/3 but small; flipping it now would be choosing on IS results → not done.
- **Status:** rejected on IS (main). Control ≈ weak momentum, not pursued.

#### 2.7d CTA persistence: `cta/persist{3of3,4of5,7of10}_{fast,swing}` (owner, 17-12-2026)
- **Thesis:** follow CTAs while they *keep adding* on their side (consistency of flow, not size).
- **Rule:** dpos = pos_t − pos_{t−1}. Long when dpos > 0 on ≥ k of the last n days **and pos > 0** (new longs, not short covering); short mirror. Entry event when the condition turns on; exits = profile only; no re-entry until it turns off and on. (n, k) fixed a priori: 3/3, 4/5, 7/10.
- **IS (Apr-2017 – 2021), sum R pooled:**

    | set | CL / HO / RB | sum R | trades | hit | t | ex-top5 | long / short | by year 17 / 18 / 19 / 20 / 21 |
    |---|---|---|---|---|---|---|---|---|
    | persist3of3_fast | 20.0 / −12.6 / 5.1 | +12.6 | 227 | 55% | 0.5 | −3.8 | 9.5 / 3.1 | 19.3 / 9.6 / −14.9 / −2.3 / 0.9 |
    | persist4of5_fast | 8.6 / −7.1 / 17.8 | +19.4 | 208 | 57% | 0.8 | +2.4 | 20.2 / −0.8 | 24.5 / 1.8 / −21.5 / 11.9 / 2.7 |
    | persist7of10_fast | 21.1 / −7.0 / 13.5 | +27.6 | 159 | 60% | 1.2 | +13.1 | 22.4 / 5.1 | 18.5 / −12.8 / −0.9 / 10.8 / 12.0 |
    | persist3of3_swing | 6.0 / −23.5 / −3.4 | −20.9 | 109 | 49% | −0.6 | −44.8 | −3.8 / −17.1 | 6.3 / −12.2 / −23.9 / 7.6 / 1.3 |
    | persist4of5_swing | 37.3 / 0.6 / 31.8 | +69.7 | 99 | 61% | 2.0 | +46.0 | 52.1 / 17.6 | 27.2 / −8.4 / −9.9 / 30.3 / 30.5 |
    | persist7of10_swing | 20.2 / 8.5 / 44.1 | +72.8 | 84 | 63% | 2.3 | +48.7 | 71.7 / 1.1 | 13.7 / 12.1 / −7.1 / 21.3 / 32.7 |
  - Longer windows better on both exits (3/3 noise; 4/5 ≈ 7/10 on swing → plateau). Swing beats fast. Not tail-driven (ex-top5 ≈ +46–49R).
  - Caveats: long side carries it (2020 rebound, 2021 bull); 2019 negative; HO weak here although strongest in band/cross.
  - Not yet split into "price momentum" vs "vol compression" (dpos rises with both).
- **Status:** IS done; candidates `persist4of5_swing`, `persist7of10_swing`. OOS not revealed.

#### 2.7e CTA sign trend: `cta/sign_trend` (17-12-2026)
- **Rule:** +1 while rank > 0, −1 while < 0 (always in), `trend` exit. = our own blended CTA trend signal (20/60/125/250d, vol-scaled), the "own CTA" option parked in MODELS.md §1.
- **IS (Apr-2017 – 2021):** CL +35.5 / HO +48.8 / RB +27.1 = **+111.4R**, 153 trades, t ≈ 1.9; same window tf sma_20_50 +34.2R, tsmom_60 +57.3R. By year 16 / 19 / −39 / 50 / 65; hit 37%; **ex-top5 +6.3R**; longs +108.6R / shorts +2.8R → classic trend skew, same regime bet as tf/r2v. Treat as a replacement for the tf trend basket, not an addition.
- **Status:** IS done, OOS not revealed.

#### 2.7f Candidate list (17-12-2026)
`cross50_rank_fast`, `cross50_rank_swing`, `sign_trend`, `persist4of5_swing`, `persist7of10_swing`. All designed after the 2022–24 reveal of this family → an OOS reveal is labelled contaminated; live paper tracking decides.
- **Pre-reveal predictions (17-12-2026):** sign_trend passes on all 3; cross fast mixed (CL ≈ 0, HO below its 0.52 bar); cross swing positive, HO below bar; persist 4of5 positive, CL below bar; persist 7of10 positive, RB below bar. **Ticker pattern (owner's observation, IS: cross best on HO, persist best on CL; gaps ≈ 1.3σ):** predicted to hold OOS only if real: cross > persist on HO and persist > cross on CL.
- **OOS verdict (revealed 17-12-2026, 2022 – Apr-24; 5 sets frozen). Rule: OOS net_R > 0 and Sharpe ≥ ½ IS.**

    | set | OOS Sharpe CL / HO / RB | OOS net_R CL / HO / RB | pass | sum R of trades entered OOS (ex-top3) |
    |---|---|---|---|---|
    | cross50_rank_fast | 0.19 / 0.60 / −0.30 | 1.8 / 5.2 / −2.6 | CL, HO | +4.3 (−5.1) |
    | cross50_rank_swing | 0.50 / 0.42 / −0.52 | 6.5 / 4.4 / −5.2 | CL | +5.6 (−7.6) |
    | sign_trend | −0.07 / 0.60 / 0.41 | −2.0 / 25.7 / 14.3 | HO, RB* | **−22.1** (−32.7) |
    | persist4of5_swing | 0.13 / −0.48 / 0.57 | 2.1 / −10.1 / 9.2 | RB | −2.8 (−17.3) |
    | persist7of10_swing | −0.82 / 0.18 / −0.56 | −16.5 / 3.0 / −10.7 | HO | **−31.3** (−43.8) |
  - *sign_trend HO/RB "pass" = one boundary trade each: long entered Dec-21 / Aug-21 (IS), held through the 2022 rally (HO +34R to Sep-22, RB +22R to Aug-22); the report books its 2022 PnL as OOS (pnl by valuedate). Trades **decided** OOS: −22R, shorts −19.6R.
  - Predictions: sign_trend passes all 3 → **wrong**; persist positive → **wrong** (7of10 −31R). Ticker pattern: cross > persist on HO held, persist > cross on CL **failed** → noise.
  - Even in the 2022–24 trend regime (all tf sets positive OOS), CTA-index trend rules made ≈ 0 on OOS decisions; cross sets small positive but ex-top3 negative.
- **Status (17-12-2026):** no CTA-index strategy promoted. `cross50_rank_fast` (IS plateau, OOS slightly positive on CL/HO) = the only one worth live paper tracking. The CTA model stays as a **positioning gauge** (dashboard, morning note), not a signal.

#### 2.7g CTA crack gap: `cta/{touch,unwind}80_gap_{fast,swing}` (17-12-2026)
- **Thesis:** CTAs trade the outrights, not the crack. HO/RB = CL + crack, so CTA buying in the product leg lifts the crack and buying in CL compresses it: crack pressure ≈ crowding(product) − crowding(CL). When the gap is extreme the crack is inflated / depressed by flow → fade it. Relative-value MR (none tested so far: all MR tests were outrights).
- **Index (`index: rank_gap`, `signals.load_cta_gap_index`):** gap = rank_index(product) − rank_index(CL) (−200..+200), re-ranked with the outright step 5 (`models/cta.py` `_signed_pct_index`, previous 251 |gap|) → −100..+100. Linear /2 rejected: legs co-move (corr 0.83 HO/CL, 0.76 RB/CL) → ±80 on 0% of days. Re-rank base rates (≥ +80 / ≤ −80): RB_CL 18.7% / 4.7%, HO_CL 11.6% / 12.6%. Warm-up → **IS = Apr-2018..2021 (~3.7y)**.
- **Option rejected:** running the CTA model on the crack price (= trend on the crack, not positioning).
- **Pre-check (IS, fwd crack move in VaR60 units, entry t+1):** RB_CL monotonic over 5 buckets at 10d: ≤ −80 +0.90 (63 days) … middle +0.33 (drift) … ≥ +80 −0.88 (113 days, 62% down); unwind from top −2.09 (21 events). HO_CL flat (≤ −80 −0.18, wrong sign; ≥ +80 only 10 days). Overlapping 10d windows → ~10–20 independent episodes per side; RB ≥ +80 side mostly 2020.
- **Grid (fixed a priori = outright cta grid):** touch / unwind × fast / swing at ±80, RB_CL + HO_CL (HO_CL for the record, owner). OOS clean: new signal, new instrument.
- **Predictions (before the run):** RB_CL all 4 sets net_R > 0; unwind > touch per trade; ≥ +80 side earns mostly 2020. HO_CL ≈ 0 / negative.
- **IS results (Apr-2018..2021; report Sharpe includes the flat 2015–Mar-2018 days):**

| set | ticker | Sharpe | hit | net_R | trades | R/trade | longs R (n) | shorts R (n) | ex-top3 R |
|---|---|---|---|---|---|---|---|---|---|
| **touch80_gap_fast** | **RB_CL** | **0.61** | 0.57 | **15.6** | 37 | 0.42 | +6.3 (13) | +9.4 (24) | **+8.4** |
| touch80_gap_swing | RB_CL | 0.36 | 0.67 | 13.2 | 12 | 1.10 | +7.5 (4) | +7.5 (8) | +3.7 |
| unwind80_gap_fast | RB_CL | 0.20 | 0.54 | 4.4 | 24 | 0.19 | +4.0 (8) | +0.5 (16) | −3.8 |
| unwind80_gap_swing | RB_CL | 0.16 | 0.58 | 5.3 | 12 | 0.44 | +3.2 (3) | +3.8 (9) | −5.6 |
| touch80_gap_fast | HO_CL | −0.21 | 0.45 | −5.1 | 31 | −0.16 | −6.9 (26) | +1.8 (5) | −11.7 |
| touch80_gap_swing | HO_CL | 0.02 | 0.60 | 0.7 | 10 | 0.07 | | | −8.1 |
| unwind80_gap_fast | HO_CL | 0.04 | 0.45 | 0.8 | 20 | 0.04 | | | −4.8 |
| unwind80_gap_swing | HO_CL | 0.33 | 0.70 | 10.4 | 10 | 1.04 | +6.1 (6) | +4.3 (4) | −1.4 |

  - RB_CL touch80_gap_fast net_R by year 2018–21: +1.4 / +3.4 / +4.7 / +6.2. unwind80_gap_fast: +0.4 / −10.2 / +11.1 / +3.2.
  - Predictions scored: RB_CL all > 0 **hit**; unwind > touch **miss** (on the crack the crowding state pays, waiting for the unwind gives it back); ≥ +80 mostly 2020 **miss** (touch_fast positive every year, both sides); HO_CL ≈ 0 **hit** (unwind_swing +10R on 10 trades = noise).
- **OOS candidates (decided before reveal, 17-12-2026):** RB_CL `touch80_gap_fast`: OOS net_R > 0 and Sharpe ≥ **0.42** (IS Sharpe on the live window Apr-2018+ ≈ 0.84, the report's 0.61 is diluted by warm-up days; OOS has none), both sides > 0. RB_CL `touch80_gap_swing` (sibling, 12 IS trades): OOS > 0.
- **Reveal scope (owner, 17-12-2026):** OOS revealed for all 8 combos out of curiosity. Verdicts apply to the 2 candidates only; the other 6 cannot be promoted on their OOS (would be choosing on OOS).

**OOS revealed 17-12-2026** (2022 → Apr-2024):

| set | ticker | IS Sharpe / net_R | OOS Sharpe / net_R | OOS trades / hit | longs R (n) / shorts R (n) | ex-top3 | Verdict |
|---|---|---|---|---|---|---|---|
| **touch80_gap_fast** | **RB_CL** | 0.61 / 15.6 | **−0.35 / −4.4** | 30 / 0.43 | +0.6 (5) / −5.0 (25) | −11.1 | **fail → idea** |
| **touch80_gap_swing** | **RB_CL** | 0.36 / 13.2 | 0.02 / 0.3 | 6 / 0.50 | +2.2 (3) / −3.7 (3) | −10.7 | **fail** (> 0 hit, Sharpe ≪ ½ IS) |
| unwind80_gap_fast | RB_CL | 0.20 / 4.4 | −0.28 / −2.6 | 17 / 0.41 | | −8.8 | record only |
| unwind80_gap_swing | RB_CL | 0.16 / 5.3 | 0.07 / 1.0 | 6 / 0.50 | | −10.3 | record only |
| touch80_gap_fast | HO_CL | −0.21 / −5.1 | 0.76 / 26.8 | 50 / 0.56 | +24.2 (14) / +2.6 (36) | +0.5 | record only (IS negative) |
| touch80_gap_swing | HO_CL | 0.02 / 0.7 | 1.17 / 43.1 | 18 / 0.72 | +39.5 (9) / +1.7 (9) | +10.1 | record only (IS ≈ 0) |
| unwind80_gap_fast | HO_CL | 0.04 / 0.8 | 0.25 / 5.0 | 29 / 0.48 | | −11.0 | record only |
| unwind80_gap_swing | HO_CL | 0.33 / 10.4 | −0.13 / −2.3 | 12 / 0.50 | | −14.8 | record only |

- RB_CL: the crowded-short side (24 IS trades, +9.4R) flips to −5.0R on 25 OOS trades; no RB_CL trade in 2024.
- HO_CL OOS = 2022 longs (+24R fast / +40R swing): CTAs crowded long crude vs diesel while the post-invasion diesel crack exploded. A war regime the touch rule happened to be long, not a CTA effect; IS was ≤ 0 → **not promotable** (choosing on OOS). Textbook example of why non-candidates are revealed "for curiosity" only.
- **Status:** no crack-gap set promoted. The crack index stays as a gauge (dashboard idea), not a signal.

## 3. Open questions
1. Seasonality: ≥4/5 vs 5/5 → test both, pick on in-sample only.
2. Liquidity check for 55+ lots in deep months (M5–M6) and cracks; may cap lots per mseries.
3. Portfolio-level limits (total VaR across open trades): later.
