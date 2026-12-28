"""Portfolio book: size and risk-manage survivor lines (config/book.yaml).

Each line keeps its own direction and timing (its backtest trades). The book only decides
how big, day by day, with the 1-day execution lag of the engine:

  1. unit     line pnl/trades as backtested at $100k per-trade VaR (no engine re-run)
  2. weights  budget_i = budget_total * (1/vol_i) / sum(1/vol), vol_i = std of unit daily net PnL over
              vol_window days (incl. t); cap per line, excess redistributed (water-filling).
              split: line | strategy_equal | strategy_risk (strategies first, then their lines)
  3. size     book lots = min(floor(budget at decision date / (entry_var * size)), max_lots);
              fixed for the trade (engine rule), except trims
  4. net      signed lots per (ticker, mseries); lines on the same contract net out
  5. VaR      ex-ante historical simulation: net lots x last var_window radj changes,
              VaR = -quantile(var_q); component VaR per line at the same scenario(s)
  6. control  at close t, target = act_at * limit:
                existing book > target -> trim, highest component VaR first, partial
                (fewest lots that bring VaR <= target), new entries get 0 lots;
                else new entries scaled by s = (target - V0) / (V1 - V0) if V1 > target.
              Executed at settle t+1 (cost 1 tick per lot traded, same as engine).
              Then the stress limit (stress_limit in book.yaml): new entries scaled so that the worst
              past day on open + new positions costs at most the limit (zone "stress")
  7. pnl      book gross = engine gross x book/unit lots (keeps SL/TP exits at their level); costs = engine row cost x book/unit
              lots (+ trim costs); report IS / OOS / ALL
  8. tail     MONITORING ONLY (18-12-2026), never used by sizing / control:
                es975_exante  mean of the worst (1-es_q) share of the same var_window scenarios
                es975_long    same positions x every radj change from data start up to t
                stress_worst  worst book PnL over the stress_days (book.yaml) already seen at t
                              (days before the first price of a contract held are skipped)
                hist_worst    worst book PnL over every past day (hist_worst_date), same positions
                es_breach     net_pnl(t) < -es975_exante(t-1)

Approximation: the VaR at close t uses the positions held into t+1 plus the entries decided
at t; exits at settle t+1 (TP/SL hit) are not known at t.

Variants (config/book.yaml -> variants): same lines and rules, different sizing.
  budget_total   sum of line budgets (per-trade VaR allowances); the VaR limit stays `limit`
  cap            max budget per line
  cap_from_util  0 -> cap always (budgets water-filled under the cap);
                 > 0 -> no cap while book util < cap_from_util, cap on new entries above it

Output (new files): data/sst/<source>/_book/<book>/<variant>/
    weights       budget per line per day
    positions     per line per day: PnL over (t-1, t] (attribution)
    book_risk     per line at close t: lots carried into t+1, standalone and component VaR
    daily         book PnL, ex-ante / realised VaR and utilisation, control actions
    trades        book-level trades (unit vs book lots, trims, PnL)
    exposure      whole lots carried into t+1 per line and contract month: a pair and a calendar spread
                  have two rows (component VaR of a spread is all on its near month)
    report, risk_contrib
Run:  python -m strategies.book                         (all variants + comparison)
      run_book("mini_v1", "stress_cap"); compare_books("mini_v1")
"""

from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from backtest.io import DATE_FORMAT, load_px, load_strategies_config, sample_label, save_table, sst_dir
from utils.paths import get_config_root, get_data_root

COLS = {
    "weights": ["valuedate", "line", "vol", "raw_budget", "budget", "capped"],
    "positions": ["valuedate", "line", "ticker", "mseries", "matkey", "trade_id", "unit_lots",
                  "book_lots", "trimmed_lots", "budget_at_entry", "gross_pnl", "cost", "net_pnl"],
    "book_risk": ["valuedate", "line", "ticker", "mseries", "trade_id", "entry_date", "side",
                  "book_lots", "unit_lots", "trimmed_lots", "budget_at_entry", "trade_pnl_to_date",
                  "var_standalone", "var_component", "var_share", "es_component"],
    "daily": ["valuedate", "n_lines", "n_on", "gross_pnl", "cost", "net_pnl", "cum_pnl",
              "var95_pre", "var95_exante", "risk_util", "var95_realised", "realised_util",
              "var_scen_date_1", "var_scen_date_2",
              "zone", "entry_scale", "lots_trimmed", "action", "var_breach",
              "es975_exante", "es975_long", "stress_worst", "stress_name", "hist_worst", "hist_worst_date",
              "es_breach", "sample"],
    "exposure": ["valuedate", "line", "trade_id", "ticker", "matkey", "lots", "unit_lots", "var_component"],
    "trades": ["line", "ticker", "trade_id", "entry_date", "exit_date", "side", "entry_var",
               "unit_lots", "book_lots_entry", "lots_entry", "trimmed_lots", "budget_at_entry", "days_held",
               "exit_reason", "gross_pnl", "cost", "net_pnl", "sample"],
    "report": ["book", "sample", "start", "end", "n_days", "net_pnl", "sharpe", "max_dd",
               "hit_rate_days", "avg_util", "max_util", "pct_days_over_act", "n_trim_days",
               "lots_trimmed", "n_var_breach", "breach_rate", "worst_day", "worst_day_pnl",
               "avg_es", "avg_es_long", "es_var_ratio", "n_es_breach", "es_breach_rate",
               "worst_vs_var", "worst_stress"],
    "risk_contrib": ["book", "sample", "line", "net_pnl", "pnl_std", "risk_contrib", "pct_days_on"],
}


# ------------------------------------------------------------------ config / loading
def load_book_config(book: str, variant: str | None = None) -> dict:
    """Book params merged with one variant's overrides (variants: budget_total, cap, cap_from_util)."""
    with (get_config_root() / "book.yaml").open(encoding="utf-8") as file:
        books = yaml.safe_load(file)["books"]
    if book not in books:
        raise KeyError(f"config/book.yaml has no book '{book}'.")
    cfg = {k: v for k, v in books[book].items() if k != "variants"}
    variants = books[book].get("variants") or {}
    if variant is not None:
        if variant not in variants:
            raise KeyError(f"Book '{book}' has no variant '{variant}' ({list(variants)}).")
        cfg.update(variants[variant])
    cfg.setdefault("budget_total", cfg["limit"])
    cfg.setdefault("cap_from_util", 0.0)
    return cfg


def book_variants(book: str) -> list[str]:
    with (get_config_root() / "book.yaml").open(encoding="utf-8") as file:
        return list((yaml.safe_load(file)["books"][book].get("variants") or {}))


def _dates(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, format=DATE_FORMAT)


PAIR_LOTS, PAIR_SIZE = 100, 1000.0        # a pair is sized in percent of the unit trade: 100 = $100k VaR per leg


def load_line(source: str, spec: dict, dataset: str) -> dict:
    """Unit pnl rows and trades of one line (as backtested at $100k). spec `dataset` overrides the book's.

    Pair lines (ticker PAIR) hold two tickers, so their "lots" are percent of the unit trade.
    Example: budget $30k -> 30 "lots" -> 30% of the unit trade, long 27 B / short 21 RB -> 8 / 6 real lots.
    """
    dataset = spec.get("dataset", dataset)
    folder = sst_dir(source, spec["ticker"], spec["strategy"], spec["param_set"])
    pnl = pd.read_parquet(folder / "pnl" / f"{dataset}.parquet")
    pnl["_date"] = _dates(pnl["valuedate"])
    pnl = pnl.sort_values("_date").reset_index(drop=True)
    trades = pd.read_parquet(folder / "trades" / f"{dataset}.parquet")
    if spec["ticker"] == "PAIR":
        trades = trades.assign(ticker="PAIR", side=1, lots=PAIR_LOTS, entry_var=1e5 / PAIR_LOTS / PAIR_SIZE)
        pnl["lots"] = pnl["lots"] * PAIR_LOTS
        pnl["matkey"] = pnl["long"].fillna("") + "/" + pnl["short"].fillna("")
    trades["_entry"] = _dates(trades["entry_date"])
    trades["_exit"] = _dates(trades["exit_date"])
    trades = trades.sort_values("_entry").reset_index(drop=True)

    cal = pnl["_date"]
    loc = cal.searchsorted(trades["_entry"]) - 1                 # settle before entry = decision
    trades["_decision"] = cal.iloc[np.clip(loc, 0, len(cal) - 1)].to_numpy()
    trades.loc[loc < 0, "_decision"] = pd.NaT

    # row -> trade: entry cost on entry_date row, gross on (entry, exit], exit cost on exit row
    tid = np.full(len(pnl), -1)
    for i, tr in trades.iterrows():
        tid[((pnl["_date"] >= tr["_entry"]) & (pnl["_date"] <= tr["_exit"])).to_numpy()] = i
    pnl["_tid"] = tid
    name = f"{spec['strategy']}/{spec['param_set']}"
    if spec["ticker"] != "PAIR":                                  # the tickers of a pair change trade by trade
        name = f"{spec['ticker']} {name}"
    pair_legs = [] if spec["ticker"] != "PAIR" else [
        ((tr.long, int(tr.lots_long)), (tr.short, int(tr.lots_short))) for tr in trades.itertuples()]
    return {**spec, "dataset": dataset, "line": name, "pnl": pnl, "trades": trades, "rows": trades.to_dict("records"), "pair_legs": pair_legs,
            "mseries": int(pnl["mseries"].iloc[0])}


def trade_legs(ln: dict, k: int, lots: int) -> list[tuple]:
    """Whole lots per price series for `lots` book lots of trade k: [((ticker, dataset, mseries), signed lots)].

    Example: pair unit trade long 27 B / short 21 RB, 190 book lots (= 190%) -> 51.3 / -39.9 -> 51 / -40.
    """
    if ln["ticker"] != "PAIR":
        return [((ln["ticker"], ln["dataset"], ln["mseries"]), lots)]
    legs = []
    for ticker, unit in ln["pair_legs"][k]:
        x = unit * lots / PAIR_LOTS
        legs.append(((ticker, ln["dataset"], ln["mseries"]), int(abs(x) + 0.5) * (1 if x > 0 else -1)))
    return legs


def trade_ticker(ln: dict, k: int) -> str:
    """Ticker shown for trade k; a pair is long/(short), e.g. 'B/(RB)'."""
    if ln["ticker"] != "PAIR":
        return ln["ticker"]
    (long, _), (short, _) = ln["pair_legs"][k]
    return f"{long}/({short})"


def lots_text(ln: dict, k: int, lots: int) -> str:
    """Signed lots shown for trade k: '-9', or both legs of a pair: '+54 / -42'."""
    return " / ".join(f"{n:+d}" for _, n in trade_legs(ln, k, lots))


def far_matkey(near: str, dataset: str) -> str:
    """Far contract of a calendar spread: ts112 = M1 minus M12, 11 months later. '022027' -> '012028'."""
    month = int(near[2:]) * 12 + int(near[:2]) - 1 + int(dataset[3:]) - int(dataset[2])
    return f"{month % 12 + 1:02d}{month // 12}"


def line_tickers(ln: dict) -> list[str]:
    return sorted(set(ln["trades"]["long"]) | set(ln["trades"]["short"])) if ln["ticker"] == "PAIR" else [ln["ticker"]]


# ------------------------------------------------------------------ step 2: weights
def water_fill(inv_vol: pd.Series, total: float, cap: float) -> tuple[pd.Series, pd.Series]:
    """Budgets proportional to inv_vol summing to total, none above cap (excess redistributed).

    Example: inv_vol 1, 1, 8, total 1m, cap 200k -> raw 100k/100k/800k -> 800k capped at
    200k, 600k left over the two others -> 400k, 400k... capped -> all 200k (sum 600k < 1m:
    the book can't use more than n x cap).
    """
    budget = pd.Series(0.0, index=inv_vol.index)
    capped = pd.Series(False, index=inv_vol.index)
    free, left = inv_vol.index, total
    while len(free) and left > 1e-9:
        share = left * inv_vol[free] / inv_vol[free].sum()
        over = share > cap
        if not over.any():
            budget[free] = share
            break
        budget[share.index[over]] = cap
        capped[share.index[over]] = True
        left -= cap * over.sum()
        free = share.index[~over]
    return budget, capped


def compute_weights(lines: list[dict], cal: pd.DatetimeIndex, cfg: dict) -> pd.DataFrame:
    """Daily budget per line from inverse rolling vol of its unit net PnL (incl. t).

    Warm-up rule (17-12-2026): a line's vol history starts at its first non-zero PnL day (its first
    trade), not at the first row of its pnl file (signal warm-up rows are all 0). A line is
    *eligible* once it has vol_window days of history, at least min_active_days days with PnL
    != 0 inside the window (default 20) and vol > 0. A line flat for most of the year has a
    near-zero vol that says nothing about its trade risk (CL r2v on 30-08-2017: vol $47 from
    a handful of live days -> $2.4m budget in util50 before this rule). A non-eligible line gets the
    median inverse vol of the eligible lines (= a typical budget), never 1/0.
    Example: CTA lines start trading Apr-2017 -> until Apr-2018 they get the median line budget
    (~$100k) instead of the $200k cap they got from a zero vol.
    Weights start on the first day with at least one eligible line.
    """
    unit = pd.DataFrame({ln["line"]: ln["pnl"].set_index("_date")["net_pnl"] for ln in lines})
    unit = unit.reindex(cal)
    for ln in lines:                       # history starts at the first trade; holidays after it = 0
        nz = ln["pnl"].loc[ln["pnl"]["net_pnl"] != 0, "_date"]
        start = nz.iloc[0] if len(nz) else cal[-1] + pd.Timedelta(days=1)
        unit.loc[unit.index < start, ln["line"]] = np.nan
        unit.loc[unit.index >= start, ln["line"]] = unit.loc[unit.index >= start, ln["line"]].fillna(0.0)
    w = int(cfg["vol_window"])
    vol = unit.rolling(w, min_periods=w).std()
    active = (unit.fillna(0.0) != 0).rolling(w, min_periods=1).sum()
    vol = vol.where(active >= int(cfg.get("min_active_days", 20)))   # too few live days = no history
    names = [ln["line"] for ln in lines]
    total = float(cfg["budget_total"])
    cap = float(cfg["cap"]) if float(cfg["cap_from_util"]) <= 0 else np.inf

    split = cfg.get("split", "line")
    if split not in ("line", "strategy_equal", "strategy_risk"):
        raise ValueError(f"book split must be line, strategy_equal or strategy_risk, not '{split}'.")
    groups = None if split == "line" else pd.Series({ln["line"]: ln["strategy"] for ln in lines})
    filled = unit[names].fillna(0.0).to_numpy()

    rows = []
    for i, (date, v) in enumerate(vol.iterrows()):
        eligible = v[(v > 0) & v.notna()]
        if eligible.empty:
            continue
        inv = pd.Series(np.nan, index=names)
        inv[eligible.index] = 1.0 / eligible
        inv = inv.fillna(float(inv[eligible.index].median()))
        if groups is None:
            budget, capped = water_fill(inv, total, cap)
            raw = total * inv / inv.sum()
        else:                              # budget to the strategies first, then inverse vol inside each
            share = inv / inv.groupby(groups).transform("sum")
            if split == "strategy_risk":   # strategies weighted by 1 / vol of their own P&L (lines together)
                past = pd.DataFrame(filled[max(0, i - w + 1):i + 1] * share.to_numpy(), columns=names)
                g_inv = 1.0 / past.T.groupby(groups).sum().T.std()
                g_inv = g_inv.where(np.isfinite(g_inv)).pipe(lambda x: x.fillna(x.median()))
                share = share * groups.map(g_inv / g_inv.sum())
            else:
                share = share / groups.nunique()
            budget, capped = water_fill(share, total, cap)
            raw = total * share
        for name in names:
            rows.append((date, name, v.get(name, np.nan), raw[name], budget[name], bool(capped[name])))
    return pd.DataFrame(rows, columns=["_date", "line", "vol", "raw_budget", "budget", "capped"])


# ------------------------------------------------------------------ step 5: VaR
def var_and_components(scen: np.ndarray, q: float, with_idx: bool = False):
    """scen: (n_lines, n_scenarios) PnL. VaR = -quantile(1-q) of the book; components at the
    same (interpolated) scenario sum exactly to VaR.

    Example: 90 scenarios, q 0.95 -> position 0.05 x 89 = 4.45 between the 5th and 6th worst
    (0-based 4 and 5): VaR = -(0.55 x 5th + 0.45 x 6th worst book PnL).
    """
    book = scen.sum(axis=0)
    order = np.argsort(book)
    pos = (1 - q) * (len(book) - 1)
    lo, frac = int(np.floor(pos)), pos - np.floor(pos)
    hi = min(lo + 1, len(book) - 1)
    a, b = order[lo], order[hi]
    var = -((1 - frac) * book[a] + frac * book[b])
    comp = -((1 - frac) * scen[:, a] + frac * scen[:, b])
    if with_idx:
        return float(var), comp, int(a), int(b)
    return float(var), comp


def es_and_components(scen: np.ndarray, q: float) -> tuple[float, np.ndarray]:
    """Expected shortfall: mean loss of the worst (1-q) share of scenarios; components (each
    line's mean PnL in the same tail) sum exactly to ES.

    Example: 90 scenarios, q 0.975 -> tail = 0.025 x 90 = 2.25 scenarios: worst book PnLs
    -1.2m, -0.9m, -0.6m -> ES = (1.2 + 0.9 + 0.25 x 0.6) / 2.25 = 1.0m.
    """
    book = scen.sum(axis=0)
    n_tail = max((1 - q) * len(book), 1.0)
    order = np.argsort(book)
    k = int(np.floor(n_tail))
    w = np.zeros(len(book))
    w[order[:k]] = 1.0
    if k < len(book) and n_tail > k:
        w[order[k]] = n_tail - k
    w /= n_tail
    return float(-(book @ w)), -(scen @ w)


def stress_scale(pnl_open: np.ndarray, pnl_new: np.ndarray, limit: float, scale: float) -> float:
    """Largest share of the new entries (<= scale) that keeps the worst scenario loss within limit.

    Example: limit 4m, one shock costs 3m on open trades and 2m on the new ones -> share 0.5.
    Open trades already beyond the limit -> new ones enter only if they lower the worst loss.
    """
    ok = ~np.isnan(pnl_open + pnl_new)
    o, n = pnl_open[ok], pnl_new[ok]
    if not len(o) or (o + scale * n).min() >= -limit:
        return scale
    if o.min() < -limit:
        return scale if (o + scale * n).min() >= o.min() else 0.0
    hurt = n < 0
    return float(max(0.0, min(scale, ((o[hurt] + limit) / -n[hurt]).min())))


# ------------------------------------------------------------------ runner
def run_book(book: str = "mini_v1", variant: str | None = None,
             source: str = "live", save: bool = True) -> dict:
    """Simulate one book variant day by day; print the report; save the tables."""
    cfg = load_book_config(book, variant)
    label = f"{book}/{variant}" if variant else book
    cap, cap_from = float(cfg["cap"]), float(cfg["cap_from_util"])
    scfg = load_strategies_config()["global"]
    is_end = scfg["sample_split"]["is_end"]
    dataset = cfg.get("dataset", "outright")
    limit, target, q = float(cfg["limit"]), float(cfg["act_at"]) * float(cfg["limit"]), float(cfg["var_q"])
    var_w = int(cfg["var_window"])
    es_q = float(cfg.get("es_q", 0.975))
    stress_limit = cfg.get("stress_limit")            # None = off

    lines = [load_line(source, spec, dataset) for spec in cfg["lines"]]
    names = [ln["line"] for ln in lines]
    cal = pd.DatetimeIndex(sorted(set().union(*[set(ln["pnl"]["_date"]) for ln in lines])))

    # scenario price changes per line contract (radj, same mseries), aligned on the book calendar
    dp, full, months = {}, {}, {}          # months: contract held after the settle of t (radj roll)
    for ln in lines:
        for ticker in line_tickers(ln):
            key = (ticker, ln["dataset"], ln["mseries"])
            if key not in dp:
                px = load_px(ticker, source, "radj", ln["dataset"])
                s = px[px["mseries"] == ln["mseries"]].drop_duplicates("_date").set_index("_date")["value"].sort_index()
                dp[key] = s.diff().reindex(cal).fillna(0.0).to_numpy()
                full[key] = s.diff().dropna()
                m = px[px["mseries"] == ln["mseries"]].drop_duplicates("_date").set_index("_date")["matkey"]
                months[key] = m.sort_index().reindex(cal, method="ffill").to_numpy()
    by_name = {ln["line"]: ln for ln in lines}

    usd = {t: float(v) for t, v in scfg["contract_size"].items()}

    def move(name, k, lots, prices):       # USD of `lots` book lots of trade k, for each move in `prices`
        return sum(n * usd[key[0]] * prices[key] for key, n in trade_legs(by_name[name], k, lots))

    # step 8 (monitoring only): full-history scenarios and named stress days
    hcal = pd.DatetimeIndex(sorted(set().union(*[set(x.index) for x in full.values()])))
    dp_long = {k: x.reindex(hcal).fillna(0.0).to_numpy() for k, x in full.items()}
    hpos = hcal.searchsorted(cal, side="right")              # long scenarios use dates <= t
    stress = {str(n): pd.to_datetime(d, format=DATE_FORMAT) for n, d in (cfg.get("stress_days") or {}).items()}
    s_names = np.array(list(stress), dtype=object)
    s_dates = np.array([stress[n] for n in s_names], dtype="datetime64[ns]")
    # a stress day before a contract's first price is unknown (nan), not a zero move
    shock = {k: np.array([float(x.get(stress[n], 0.0)) if stress[n] >= x.index[0] else np.nan for n in s_names])
             for k, x in full.items()}
    hstart = {k: int(hcal.searchsorted(x.index[0])) for k, x in full.items()}
    for n in s_names:
        if stress[n] not in hcal:
            print(f"  ! stress day {n} ({stress[n]:%d-%m-%Y}) not in the price history: shock = 0")
    print(f"  long-ES scenarios from {hcal[0]:%d-%m-%Y} ({len(hcal)} days); {len(s_names)} stress days")
    pair = {ln["line"]: ln["ticker"] == "PAIR" for ln in lines}
    size = {ln["line"]: PAIR_SIZE if pair[ln["line"]] else float(scfg["contract_size"][ln["ticker"]]) for ln in lines}
    max_lots = {ln["line"]: 10 ** 9 if pair[ln["line"]] else int(scfg["max_lots"][ln["ticker"]]) for ln in lines}

    def trim_cost(name, k, lots):          # 1 tick per leg
        ln = by_name[name]
        n_legs = 2 if ln["dataset"].startswith("ts") else 1
        return sum(abs(n) * usd[key[0]] * float(scfg["cost_per_side"][key[0]]) * n_legs
                   for key, n in trade_legs(ln, k, lots))

    weights = compute_weights(lines, cal, cfg)
    wmap = weights.set_index(["_date", "line"])["budget"].to_dict()
    with_budget = weights.groupby("_date")["line"].nunique().to_dict()

    # per-line row lookup by date, trade state
    # (plain dicts: thousands of pandas filters inside the day loop took most of the run time)
    rows_by_date = {ln["line"]: dict(zip(ln["pnl"]["_date"], ln["pnl"].to_dict("records"))) for ln in lines}
    open_on, decided_on = {}, {}           # line -> date -> trades open into t+1 / decided at t
    for ln in lines:
        opened, decided = {}, {}
        for k, tr in enumerate(ln["rows"]):
            # open into t+1: entry_date <= t < exit_date (END = still open on the last day, stays in the book)
            still = (cal < tr["_exit"]) | ((cal == tr["_exit"]) & (tr["exit_reason"] == "END"))
            for d in cal[(cal >= tr["_entry"]) & still]:
                opened.setdefault(d, []).append(k)
            if pd.notna(tr["_decision"]):
                decided.setdefault(tr["_decision"], []).append(k)
        open_on[ln["line"]], decided_on[ln["line"]] = opened, decided
    state = {ln["line"]: {} for ln in lines}     # trade_id -> dict(book, unit, budget, trimmed, pending)
    cal_idx = {d: i for i, d in enumerate(cal)}

    pos_rows, daily_rows, risk_rows, expo_rows = [], [], [], []
    cum = 0.0
    book_hist = []
    prev_es = np.nan
    for i, t in enumerate(cal):
        # ---------- step 7: PnL of day t (positions held over (t-1, t], trades at settle t)
        gross_t = cost_t = 0.0
        n_on = 0
        for ln in lines:
            name = ln["line"]
            if t not in rows_by_date[name]:
                continue
            row = rows_by_date[name][t]
            k = int(row["_tid"])
            if k < 0:
                continue
            tr = ln["rows"][k]
            st = state[name].get(k)
            if st is None:                      # trade decided before the book had a weight
                continue
            unit_abs = abs(int(tr["lots"]))
            held = st["book"]
            gross = 0.0
            if t > tr["_entry"]:
                # unit P&L scaled by size: keeps the exits at the TP/SL level of the engine
                gross = float(row["gross_pnl"]) * held / unit_abs
                if pair[name]:                  # legs are whole lots, not exactly held / unit
                    gross += move(name, k, held, dp)[i] - move(name, k, unit_abs, dp)[i] * held / unit_abs
            cost = float(row["cost"]) * (held / unit_abs if unit_abs else 0.0)
            trimmed_today = 0
            if st["pending"] is not None and t >= st["pending"][0]:
                new = st["pending"][1]
                trimmed_today = held - new
                cost += trim_cost(name, k, trimmed_today)
                st["book"], st["trimmed"], st["pending"] = new, st["trimmed"] + trimmed_today, None
            st["gross"] += gross
            st["cost"] += cost
            gross_t += gross
            cost_t += cost
            if held:
                n_on += 1
            pos_rows.append((t, name, trade_ticker(ln, k), ln["mseries"], row["matkey"], k,
                             int(row["lots"]), int(np.sign(row["lots"]) * held) if t > tr["_entry"] else 0,
                             st["trimmed"], st["budget"], gross, cost, gross - cost))
        net_t = gross_t - cost_t
        cum += net_t
        book_hist.append(net_t)

        # ---------- steps 3-6 at close t
        lo = max(0, i - var_w + 1)
        open_vec, open_ref, new_vec, new_ref = [], [], [], []
        for ln in lines:
            name = ln["line"]
            for k in open_on[name].get(t, []):
                tr = ln["rows"][k]
                st = state[name].get(k)
                if st and st["book"] > 0:
                    lots = st["pending"][1] if st["pending"] else st["book"]
                    open_vec.append((name, int(tr["side"]) * lots, k))
                    open_ref.append((name, k))
            # new entries decided at t (sized below, once the book VaR is known)
            for k in decided_on[name].get(t, []):
                tr = ln["rows"][k]
                budget = wmap.get((t, name))
                if budget is None or np.isnan(budget):
                    continue
                new_ref.append((name, k, budget, int(tr["side"]), float(tr["entry_var"])))

        window = {key: x[lo:i + 1] for key, x in dp.items()}

        def scen_matrix(vec):
            if not vec:
                return np.zeros((0, i + 1 - lo))
            mats = []
            for item in vec:
                name, lots, k = item[0], item[1], item[2]
                mats.append(move(name, k, lots, window))
            return np.vstack(mats)

        s_open = scen_matrix(open_vec)
        have = i + 1 >= var_w
        v0 = var_and_components(s_open, q)[0] if have and len(s_open) else 0.0
        cap_on = cap_from > 0 and v0 / limit >= cap_from      # util-triggered cap on new entries
        for name, k, budget, side, evar in new_ref:
            b = min(budget, cap) if cap_on else budget
            full = min(int(np.floor(b / (evar * size[name]))), max_lots[name])
            new_vec.append((name, side * full, k, b))
        s_new = scen_matrix(new_vec)
        v1 = var_and_components(np.vstack([s_open, s_new]), q)[0] if have and (len(s_open) or len(s_new)) else 0.0
        var_pre, zone, scale, trimmed_lots, action = v1, "normal", 1.0, 0, ""

        if have and v0 > target:
            zone, scale = "trimmed", 0.0
            lots_now = [v for _, v, _ in open_vec]
            scen = s_open.copy()
            unit_scen = np.vstack([s_open[j] / lots_now[j] if lots_now[j] else s_open[j] * 0
                                   for j in range(len(lots_now))])
            done = set()
            var_now, comp = var_and_components(scen, q)
            while var_now > target and len(done) < len(lots_now):
                cand = [j for j in np.argsort(-comp) if j not in done and comp[j] > 0 and lots_now[j] != 0]
                if not cand:
                    break
                j = cand[0]
                sign, n = int(np.sign(lots_now[j])), abs(lots_now[j])

                def var_with(cut):
                    s2 = scen.copy()
                    s2[j] = unit_scen[j] * sign * (n - cut)
                    return var_and_components(s2, q)[0]

                if var_with(n) > target:
                    cut = n
                else:                           # fewest lots that bring VaR <= target
                    a, b = 0, n
                    while b - a > 1:
                        m = (a + b) // 2
                        a, b = (m, b) if var_with(m) > target else (a, m)
                    cut = b
                lots_now[j] = sign * (n - cut)
                scen[j] = unit_scen[j] * lots_now[j]
                trimmed_lots += cut
                name, k = open_ref[j]
                st = state[name][k]
                nxt = cal[i + 1] if i + 1 < len(cal) else t
                st["pending"] = (nxt, abs(lots_now[j]))
                action += f"trim {name} -{cut}; "
                done.add(j)
                var_now, comp = var_and_components(scen, q)
            var_post = var_now
        elif have and v1 > target and len(s_new):
            zone = "scaled"
            scale = max(0.0, min(1.0, (target - v0) / (v1 - v0))) if v1 > v0 else 0.0
            var_post = None
        else:
            var_post = None

        # stress limit: worst one-day loss of open + new on past shocks; only new entries are cut
        if stress_limit and new_vec and scale > 0:
            held = [(n_, (lots_now[j] if zone == "trimmed" else open_vec[j][1]), k_) for j, (n_, k_) in enumerate(open_ref)]
            new = [(n_, l_, k_) for n_, l_, k_, _ in new_vec]
            keys = {key for n_, l_, k_ in held + new for key, _ in trade_legs(by_name[n_], k_, l_)}
            if cfg.get("stress_scope", "history") == "named":
                rows_, prices = s_dates <= t.to_datetime64(), shock
            else:
                rows_, prices = slice(max(hstart[key] for key in keys), hpos[i]), dp_long
            pnl_open = sum((move(n_, k_, l_, prices)[rows_] for n_, l_, k_ in held), np.zeros(1))
            pnl_new = sum(move(n_, k_, l_, prices)[rows_] for n_, l_, k_ in new)
            capped = stress_scale(pnl_open + 0 * pnl_new, pnl_new, stress_limit, scale)
            if capped < scale:
                scale, zone = capped, "stress"

        for name, lots, k, budget in new_vec:
            book_lots = int(np.floor(abs(lots) * scale))
            state[name][k] = {"book": book_lots, "book0": book_lots, "budget": budget, "trimmed": 0,
                              "pending": None, "gross": 0.0, "cost": 0.0}
        # book carried into t+1 (after trims / scaling): VaR, components, scenario dates
        carried = [(n_, k_, (lots_now[j] if zone == "trimmed" else open_vec[j][1]))
                   for j, (n_, k_) in enumerate(open_ref)]
        carried += [(n_, k_, int(np.sign(l_) * np.floor(abs(l_) * scale))) for n_, l_, k_, _ in new_vec]
        carried = [c for c in carried if c[2] != 0]
        scen_dates = (None, None)
        es_ex = es_long = stress_worst = 0.0
        stress_name = hist_worst_date = ""
        hist_worst = 0.0
        if have and carried:
            S = scen_matrix([(n_, l_, k_) for n_, k_, l_ in carried])
            var_post, comp, a, b = var_and_components(S, q, with_idx=True)
            scen_dates = (cal[lo + a].strftime(DATE_FORMAT), cal[lo + b].strftime(DATE_FORMAT))
            # step 8: tail monitoring (no effect on sizing / control)
            es_ex, es_comp = es_and_components(S, es_q)
            held_keys = {key for n_, k_, l_ in carried for key, _ in trade_legs(by_name[n_], k_, l_)}
            h0 = max(hstart[key] for key in held_keys)        # first day with a price for every contract held
            L = np.vstack([move(n_, k_, l_, dp_long)[h0:hpos[i]] for n_, k_, l_ in carried])
            es_long = es_and_components(L, es_q)[0]
            j_worst = int(np.argmin(L.sum(axis=0)))
            hist_worst = float(L.sum(axis=0)[j_worst])
            hist_worst_date = hcal[h0 + j_worst].strftime(DATE_FORMAT)
            seen = s_dates <= t.to_datetime64()
            if seen.any():
                sp = sum(move(n_, k_, l_, shock)[seen] for n_, k_, l_ in carried)
                if not np.isnan(sp).all():
                    js = int(np.nanargmin(sp))
                    stress_worst, stress_name = float(sp[js]), str(s_names[seen][js])
            frac = (1 - q) * (S.shape[1] - 1) % 1             # same scenarios as the book VaR
            for n_, k_, l_ in carried:
                unit = int(by_name[n_]["rows"][k_]["lots"]) * int(np.sign(l_))
                units = trade_legs(by_name[n_], k_, unit)
                for (key, n), (_, u) in zip(trade_legs(by_name[n_], k_, l_), units):
                    chg, near = window[key], months[key][i]
                    v = float(-n * usd[key[0]] * ((1 - frac) * chg[a] + frac * chg[b]))
                    expo_rows.append((t, n_, k_, key[0], near, n, u, v))
                    if key[1] != "outright":                 # spread: opposite lots on the far month
                        expo_rows.append((t, n_, k_, key[0], far_matkey(near, key[1]), -n, -u, 0.0))
            for j, (n_, k_, l_) in enumerate(carried):
                st = state[n_][k_]
                tr = by_name[n_]["rows"][k_]
                risk_rows.append((t, n_, trade_ticker(by_name[n_], k_), int(tr["mseries"]), k_, tr["entry_date"],
                                  int(np.sign(l_)), int(l_), int(tr["lots"]) * int(np.sign(l_)),
                                  st["trimmed"], st["budget"], st["gross"] - st["cost"],
                                  float(-np.quantile(S[j], 1 - q)), float(comp[j]),
                                  float(comp[j] / var_post) if var_post else np.nan,
                                  float(es_comp[j])))
        else:
            var_post = 0.0
        if zone in ("scaled", "stress"):
            action = f"new entries x{scale:.2f}"

        hist = np.array(book_hist[-var_w:])
        realised = float(-np.quantile(hist, 1 - q)) if len(hist) >= var_w else np.nan
        prev_var = daily_rows[-1][8] if daily_rows else np.nan
        daily_rows.append((t, with_budget.get(t, 0), n_on, gross_t, cost_t,
                           net_t, cum, var_pre, var_post, var_post / limit, realised,
                           realised / limit if realised == realised else np.nan,
                           scen_dates[0], scen_dates[1], zone, scale, trimmed_lots, action.strip(),
                           bool(prev_var == prev_var and net_t < -prev_var),
                           es_ex, es_long, stress_worst, stress_name, hist_worst, hist_worst_date,
                           bool(prev_es == prev_es and prev_es > 0 and net_t < -prev_es)))
        prev_es = es_ex

    # ---------- tables
    dates = lambda s: s.dt.strftime(DATE_FORMAT)
    weights_out = weights.assign(valuedate=dates(weights["_date"]))[COLS["weights"]]
    positions = pd.DataFrame(pos_rows, columns=["_date"] + COLS["positions"][1:])
    positions.insert(0, "valuedate", dates(positions["_date"]))
    positions = positions[COLS["positions"]]
    book_risk = pd.DataFrame(risk_rows, columns=["_date"] + COLS["book_risk"][1:])
    book_risk.insert(0, "valuedate", dates(book_risk["_date"]))
    exposure = pd.DataFrame(expo_rows, columns=["_date"] + COLS["exposure"][1:])
    exposure.insert(0, "valuedate", dates(pd.to_datetime(exposure["_date"])))
    trade_rows = []
    for ln in lines:
        for k, st in state[ln["line"]].items():
            tr = ln["rows"][k]
            trade_rows.append((ln["line"], trade_ticker(ln, k), k, tr["entry_date"], tr["exit_date"],
                               int(tr["side"]), float(tr["entry_var"]), abs(int(tr["lots"])), st["book0"],
                               lots_text(ln, k, int(tr["side"]) * st["book0"]),
                               st["trimmed"], st["budget"], int(tr["days_held"]), tr["exit_reason"],
                               st["gross"], st["cost"], st["gross"] - st["cost"], tr["sample"]))
    trades_out = pd.DataFrame(trade_rows, columns=COLS["trades"])
    trades_out = trades_out[trades_out["book_lots_entry"] > 0].reset_index(drop=True)
    daily = pd.DataFrame(daily_rows, columns=["_date"] + COLS["daily"][1:-1])
    daily["sample"] = sample_label(daily["_date"], is_end).to_numpy()
    daily.insert(0, "valuedate", dates(daily["_date"]))
    daily["_var_prev"] = daily["var95_exante"].shift(1)

    active = daily[daily["n_lines"] > 0]
    reports, contribs = [], []
    line_pnl = (pd.DataFrame(pos_rows, columns=["_date"] + COLS["positions"][1:])
                .pivot_table(index="_date", columns="line", values="net_pnl", aggfunc="sum")
                .reindex(active["_date"]).fillna(0.0))
    line_on = (pd.DataFrame(pos_rows, columns=["_date"] + COLS["positions"][1:])
               .assign(on=lambda x: x["book_lots"] != 0)
               .pivot_table(index="_date", columns="line", values="on", aggfunc="max")
               .reindex(active["_date"]).fillna(False))
    for smp in ("IS", "OOS", "ALL"):
        d = active if smp == "ALL" else active[active["sample"] == smp]
        if d.empty:
            continue
        pnl = d["net_pnl"]
        eq = pnl.cumsum()
        worst = d.loc[pnl.idxmin()]
        on = d[d["var95_exante"] > 0]
        reports.append((label, smp, d["valuedate"].iloc[0], d["valuedate"].iloc[-1], len(d),
                        pnl.sum(), pnl.mean() / pnl.std() * np.sqrt(252) if pnl.std() > 0 else np.nan,
                        (eq - eq.cummax()).min(), (pnl[d["n_on"] > 0] > 0).mean(),
                        d["risk_util"].mean(), d["risk_util"].max(),
                        (d["var95_pre"] > target).mean(), (d["zone"] == "trimmed").sum(),
                        int(d["lots_trimmed"].sum()), int(d["var_breach"].sum()),
                        d["var_breach"].mean(), worst["valuedate"], worst["net_pnl"],
                        on["es975_exante"].mean(), on["es975_long"].mean(),
                        (on["es975_exante"] / on["var95_exante"]).mean(),
                        int(d["es_breach"].sum()), d["es_breach"].mean(),
                        -worst["net_pnl"] / worst["_var_prev"] if worst["_var_prev"] > 0 else np.nan,
                        d["stress_worst"].min()))
        lp = line_pnl.loc[d["_date"]]
        bk = lp.sum(axis=1)
        for name in lp.columns:
            contribs.append((label, smp, name, lp[name].sum(), lp[name].std(),
                             lp[name].cov(bk) / bk.var() if bk.var() > 0 else np.nan,
                             line_on.loc[d["_date"], name].mean()))
    out = {
        "weights": weights_out,
        "positions": positions,
        "book_risk": book_risk[COLS["book_risk"]],
        "daily": daily[COLS["daily"]],
        "exposure": exposure[COLS["exposure"]],
        "trades": trades_out,
        "report": pd.DataFrame(reports, columns=COLS["report"]),
        "risk_contrib": pd.DataFrame(contribs, columns=COLS["risk_contrib"]),
    }

    _print_summary(label, out)
    if save:
        folder = get_data_root() / "sst" / source / "_book" / label
        for name, df in out.items():
            save_table(df, folder / f"{name}.parquet", COLS[name])
        print(f"\nSaved to data/sst/{source}/_book/{label}/")
    return out


def compare_books(book: str = "mini_v1", variants: list[str] | None = None,
                  source: str = "live") -> pd.DataFrame:
    """Side-by-side report of saved variants (one row per variant x sample)."""
    variants = variants or book_variants(book)
    rows = []
    for v in variants:
        folder = get_data_root() / "sst" / source / "_book" / book / v
        rep_ = pd.read_parquet(folder / "report.parquet")
        daily = pd.read_parquet(folder / "daily.parquet")
        for _, r in rep_.iterrows():
            d = daily if r["sample"] == "ALL" else daily[daily["sample"] == r["sample"]]
            rows.append({"variant": v, "sample": r["sample"], "net_pnl_m": r["net_pnl"] / 1e6,
                         "sharpe": r["sharpe"], "max_dd_m": r["max_dd"] / 1e6,
                         "pnl_per_dd": r["net_pnl"] / -r["max_dd"] if r["max_dd"] < 0 else np.nan,
                         "avg_util": r["avg_util"], "max_util": r["max_util"],
                         "pct_scaled": (d["zone"] == "scaled").mean(),
                         "pct_trimmed": (d["zone"] == "trimmed").mean(),
                         "lots_trimmed": r["lots_trimmed"], "breach_rate": r["breach_rate"],
                         "es_breach_rate": r.get("es_breach_rate", np.nan),
                         "worst_vs_var": r.get("worst_vs_var", np.nan),
                         "worst_day": r["worst_day"], "worst_day_m": r["worst_day_pnl"] / 1e6})
    out = pd.DataFrame(rows)
    print(f"\n=== {book}: variants compared ===")
    print(out.round(2).to_string(index=False))
    return out


def _print_summary(book: str, out: dict):
    pd.set_option("display.width", 220)
    rep = out["report"].copy()
    for c in ("net_pnl", "max_dd", "worst_day_pnl"):
        rep[c] = (rep[c] / 1e6).round(2)
    print(f"\n=== book {book} (PnL / DD in $m) ===")
    print(rep.drop(columns=["book"]).round(2).to_string(index=False))
    rc = out["risk_contrib"].query("sample == 'ALL'").copy()
    rc["net_pnl"] = (rc["net_pnl"] / 1e6).round(2)
    print("\n=== risk contribution (ALL) ===")
    print(rc.drop(columns=["book", "sample"]).round(3).sort_values("risk_contrib", ascending=False).to_string(index=False))


if __name__ == "__main__":
    for v in book_variants("mini_v1"):
        run_book("mini_v1", v)
    compare_books("mini_v1")
