# CMR trading strategies

Status: **DRAFT v0.3 (15-12-2026)**: first slice coded (r2v CL x=1 `fast10`): framework agreed in discussion, no code yet.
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
- `lots = floor(budget / (VaR60_t × contract_size))`, budget = **$100,000 1-day VaR per trade**.
- `contract_size` is in the price's uom: CL 1,000 bbl (USD/bbl); RB, HO 42,000 gal (USD/gal); cracks RB_CL, HO_CL 1,000 bbl (built in USD/bbl).
- VaR = VaR60 of the exact instrument traded (same ticker, dataset, mseries), known at signal date t.
- Size fixed at entry, no daily resizing. < 1 lot → no trade.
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
  - `fast10_p80_bo`, `swing_p80_bo`: the p80 sets + `blackout_months: {RB: [4, 10], RB_CL: [4, 10]}` → no signal while holding an Apr or Oct RBOB contract as M2 (M1/M2 straddles the RVP switch: Mar/Apr winter→summer ≈ −0.21 USD/gal, Sep/Oct summer→winter ≈ +0.19, curve of 11-12-2026). Defined from the **spec calendar, not from PnL**. HO/HO_CL: no blackout (same spec all year; winter shape is demand, i.e. real information).
  - Tried and removed (15-12-2026): `fast10_seas`/`swing_seas` (`threshold_mode: seasonal_pct`, bands from same delivery month in previous 5y). Underperformed on IS and only starts on 2018 contracts. Code mode kept in `signals.py`.
- **IS finding (CL 2015–2021):** median r2v −0.10; contango dominates (2015, 2016, 2020), backwardation in 2018 and 2021, so carry rules are short-biased on this sample. Check PnL isn't just 2015/2020 (a directional bet wearing a carry label).
- **Risks:** curve can flip fast (2020 contango, 2022 squeeze); threshold ±1 to be checked against the r2v distribution.
- **Extension (later):** curve-carry ranking: each day hold the x with the highest |r2v|.
- **Status:** spec agreed.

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
