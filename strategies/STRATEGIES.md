# CMR trading strategies

Status: **DRAFT v0.4 (15-12-2026)**: r2v coded and backtested on all 5 tickers (outright + ts12); IS reviewed, OOS reveal pending (see 2.1).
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
- Costs: 1 tick per leg per side on entry/exit (CL 0.01 USD/bbl = $10, RB/HO 0.0001 USD/gal = $4.20 per lot; cracks pay both legs = $14.20; ts12 = 2× outright) Positions never carry through a roll (see 1.4), so roll costs are simply the exit + re-entry costs.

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
Output `data/sst/<source>/_reports/<strategy>/<param_set>/report.parquet`, one row per group. Metrics: net_pnl · sharpe (all days, √252) · max_dd · pct_in_mkt · n_trades · hit_rate · avg_trade · avg_days_held · avg_risk_usd (entry VaR × lots × size) · **net_R** (net PnL / avg risk per trade, comparable across budgets and caps) · pct_capped.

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
  - **IS Sharpe / net_R by param set × ticker** (`python -m backtest.report`, 15-12-2026; – = not run on that ticker or 0 trades (HO fixed ±1)):

    | param_set | CL | HO | HO_CL | RB | RB_CL |
    |---|---|---|---|---|---|
    | fast10 | −0.40 / −6.0 | – | 0.05 / 1.4 | −0.15 / −4.8 | −0.02 / −0.8 |
    | swing | −0.45 / −8.0 | – | 0.15 / 5.7 | −0.19 / −7.1 | 0.16 / 8.5 |
    | **fast10_p80** | **0.57 / 28.0** | **0.37 / 16.7** | −0.08 / −4.0 | – | – |
    | **swing_p80** | **0.77 / 43.1** | **0.28 / 14.9** | −0.24 / −13.5 | – | – |
    | fast10_p80_bo | – | – | – | 0.31 / 10.2 | −0.07 / −2.8 |
    | swing_p80_bo | – | – | – | −0.29 / −11.4 | 0.10 / 4.5 |
    | fast10_ts12 | −0.71 / −55.5 | −0.50 / −35.8 | −0.94 / −62.3 | −0.02 / −1.6 | −0.47 / −33.9 |
    | swing_ts12 | −0.31 / −25.6 | −0.43 / −34.8 | −0.20 / −15.0 | 0.13 / 11.2 | 0.06 / 5.0 |
    | fast10_p80_ts12 | −0.64 / −43.8 | −0.66 / −46.7 | −0.62 / −36.0 | – | – |
    | swing_p80_ts12 | −0.29 / −20.2 | −0.56 / −43.0 | −0.01 / −0.9 | – | – |
    | fast10_p80_bo_ts12 | – | – | – | 0.17 / 5.0 | −0.19 / −6.0 |
    | swing_p80_bo_ts12 | – | – | – | 0.19 / 7.3 | 0.07 / 3.3 |

  - **Multiple testing:** ~40 set × ticker combos; null Sharpe SE ≈ 0.38 over 7y, so best-of-40 by luck ≈ 0.8. CL swing_p80 (0.77) is not significant on its own; only consistency + OOS can argue otherwise.
  - **Weak on IS, not candidates (tested 15-12-2026):** all `*_ts12` on CL/HO/HO_CL (−0.3 … −0.9 Sharpe, −20R … −62R); fixed ±1 `fast10`/`swing` (CL negative, too few trades); RB/RB_CL `*_bo` and `*_bo_ts12` (fast vs swing disagree, e.g. RB bo +0.31 vs −0.29 → noise); HO_CL p80 (negative on both profiles). Kept in yaml for the record, not revealed. ts12 mean reversion (flipping the sign) logged as hypothesis only, not a strategy (would be data-mining).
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
  - **Carry vs beta:** both present and share one cause (tight inventories → backwardation and rising prices). Hypothesis: outright PnL is mostly beta selected by curve regime, little pure roll yield, because the beta-reduced ts12 version loses and outright PnL is top-trade driven. Treat as a directional curve-regime trade; size/stress like trend-following.
  - **trend_p80 IS (15-12-2026):** CL net_R +41.5 (swing_p80 +43.1, fast10_p80 +28.0); HO +12.2 (swing +14.9, fast +16.7). Same winning/losing years (CL 2018/20/21; HO 2018 −6.1R on 25 trades of 2.7 days avg = whipsaw on flips). **No improvement → not a candidate**, not revealed. Useful result: CL is positive on all 3 exit profiles (+28 / +43 / +41R), so the edge sits in the entry signal, not in the exit tuning.
  - **Expectation for OOS (2022–Apr-24):** CL swing_p80 most likely to hold; HO likely to fail. 2022 (extreme backwardation, vol spike, Mar-22 reversal) is the stress test.
  - **Hypotheses, not tested (no tuning before reveal):** (1) `trend` profile (no TP, exit on flip) may suit the regime nature better; (2) same-day roll (`roll_mode: reenter_same_day`) to remove the 1-day flat gap; (3) roll-down vs beta decomposition per trade: expected roll-down ≈ (M1−M2) at entry × days_held / days to roll, rest = beta.
- **OOS verdict (revealed 15-12-2026, 2022 – Apr-24; sets now frozen).** Rule fixed before reveal: OOS net_R > 0 and OOS Sharpe ≥ ½ IS.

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
- **Risks:** curve can flip fast (2020 contango, 2022 squeeze); threshold ±1 to be checked against the r2v distribution.
- **Extension (later):** curve-carry ranking: each day hold the x with the highest |r2v|.
- **Status:** IS reviewed 15-12-2026; OOS revealed 15-12-2026: CL fast10_p80, HO fast10_p80, HO swing_p80 pass; CL swing_p80 fails. Next: live paper tracking.

### 2.2 Seasonal mean reversion (`seas`)
- **Thesis:** when a window's move is extreme vs the same window in past years, the seasonal is over/under-priced and tends to revert.
- **Instrument:** M1 outright and ts12 for the 5 tickers (radj).
- **Signal:** trailing 10-day radj change ending t vs the same calendar window in each of the previous 5 years.
  - Short if current beats **≥ 4 of 5** past years (too strong); long if it beats **≤ 1 of 5** (too weak). Variant to test: beats all 5 / none.
  - 2020 inside the 5-year window: test with and without.
- **Layers:** radj (changes).
- **Exit profile:** `fast` (max hold 10d).
- **Risks:** 5-year sample → coarse percentiles; regime breaks (2020, 2022).
- **Status:** spec agreed; open: ≥4/5 vs 5/5 (test both).

### 2.3 Technicals (`sma_x`, `rsi`): baseline
- **Thesis:** trend persistence (SMA cross) and short-term exhaustion (RSI). Mainly a **baseline to beat**, per trading.md technicals are timing tools.
- **Signals:** SMA cross 20/50 (long when SMA20 > SMA50, short otherwise); RSI14 < 30 long, > 70 short.
- **Layers:** radj (`sma/sma20`, `sma/sma50`, `rsi/rsi14`).
- **Exit profile:** SMA cross → `trend`; RSI → `fast`.
- **Status:** spec agreed.

### 2.4 Composite: seasonality + momentum (later)
Seasonal reversion says "stretched", momentum says "still running, wait". Combine step between signals and engine.

### 2.5 CTA positioning (phase 2)
Replicate CTA trend models (multi-lookback 20–250d, vol-targeted) to estimate positioning and trigger levels; validate vs CFTC COT managed money. Needs deeper design.

---

## 3. Open questions
1. Seasonality: ≥4/5 vs 5/5 → test both, pick on in-sample only.
2. Liquidity check for 55+ lots in deep months (M5–M6) and cracks; may cap lots per mseries.
3. Portfolio-level limits (total VaR across open trades): later.
