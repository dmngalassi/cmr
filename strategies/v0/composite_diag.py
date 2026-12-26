# ARCHIVE (v0): reference only, not run by any runner. See strategies/STRATEGIES.md, section 1.
"""Composite diagnostics: how do the survivor lines interact? (STRATEGIES 2.4)

Read-only analysis on existing backtest outputs, no engine run, no tuning.
Answers, per ticker, for the survivor lines in config/survivors.yaml:

  1. overlap   how often two lines are in the market together, same/opposite side
  2. pnl_corr  correlation of daily net PnL (all days, both-in-market days)
  3. agree_k   if k of N families must agree, how many entries are left per year
  4. gate      X's trades split by Y's position at X's decision date
               (agree / flat / opposite): preview of a B1 gate

State = position on the book: sign(lots) from pnl (held over (t-1, t]).
Same definition for every family (state, event and hold signals alike),
and no look-ahead: at X's decision date d (settle before X's entry) we
read Y's lots on row d, i.e. what Y already held at that settle.

Default sample = IS (2015/2017-2021). OOS is already revealed for these
lines: looking is allowed, choosing a gate on it is not (STRATEGIES 1.8).

Output: data/sst/<source>/_reports/_composite/<table>_<sample>.parquet (new files)
Run:    python -m strategies.composite_diag
        run_composite_diag(tickers=["HO"], sample="ALL")
"""

from itertools import combinations, permutations

import numpy as np
import pandas as pd
import yaml

from backtest.io import (
    DATE_FORMAT,
    load_strategies_config,
    sample_label,
    save_table,
    sst_dir,
)
from utils.paths import get_config_root, get_data_root

DATASET = "outright"
MIN_TRADES = 20          # buckets with fewer trades are flagged low_n
SAMPLES = ("IS", "OOS", "ALL")

COLS = {
    "overlap": ["ticker", "x", "y", "n_days", "x_in_mkt", "y_in_mkt",
                "both_in_mkt", "same_side", "opposite_side"],
    "pnl_corr": ["ticker", "x", "y", "n_days", "corr_all", "n_both", "corr_both"],
    "agree_k": ["ticker", "k", "n_families", "families", "start", "end",
                "pct_days_on", "n_entries", "entries_per_year", "avg_days_on"],
    "gate": ["ticker", "x", "y", "y_state", "n_tr", "share", "hit_rate",
             "avg_trade", "net_pnl", "net_R", "low_n"],
}


# ---------------------------------------------------------------- loading
def load_survivors(statuses=None) -> list[dict]:
    """One dict per (strategy, param_set, ticker) from config/survivors.yaml."""
    with (get_config_root() / "survivors.yaml").open(encoding="utf-8") as file:
        entries = yaml.safe_load(file)["survivors"]
    lines = []
    for e in entries:
        if statuses and e["status"] not in statuses:
            continue
        for t in e["tickers"]:
            lines.append({"ticker": t, "strategy": e["strategy"],
                          "param_set": e["param_set"], "status": e["status"],
                          "line": f"{e['strategy']}/{e['param_set']}"})
    return lines


def _dates(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, format=DATE_FORMAT)


def load_line(source: str, line: dict, contract_size: float) -> dict:
    """Daily position, daily net PnL and trades of one line (dates from its first valid signal)."""
    folder = sst_dir(source, line["ticker"], line["strategy"], line["param_set"])

    sig = pd.read_parquet(folder / "signals" / f"{DATASET}.parquet",
                          columns=["valuedate", "signal_value"])
    sig.index = _dates(sig["valuedate"])
    start = sig["signal_value"].first_valid_index()   # cta starts Apr-2017

    pnl = pd.read_parquet(folder / "pnl" / f"{DATASET}.parquet",
                          columns=["valuedate", "lots", "net_pnl"])
    pnl.index = _dates(pnl["valuedate"])
    pnl = pnl.loc[pnl.index >= start]

    trades = pd.read_parquet(folder / "trades" / f"{DATASET}.parquet")
    trades["_entry"] = _dates(trades["entry_date"])
    trades["risk_usd"] = trades["entry_var"] * trades["lots"] * contract_size

    return {**line, "start": start,
            "pos": np.sign(pnl["lots"]).astype(int),
            "pnl": pnl["net_pnl"].astype(float),
            "trades": trades}


def _in_sample(index: pd.DatetimeIndex, sample: str, is_end: str) -> np.ndarray:
    if sample == "ALL":
        return np.ones(len(index), dtype=bool)
    labels = sample_label(index.to_series(), is_end)
    return (labels == sample).to_numpy()


# ---------------------------------------------------------------- tables
def table_overlap(ticker: str, lines: list[dict]) -> pd.DataFrame:
    rows = []
    for a, b in combinations(lines, 2):
        pos = pd.concat([a["pos"], b["pos"]], axis=1, join="inner").dropna()
        x, y = pos.iloc[:, 0], pos.iloc[:, 1]
        both = (x != 0) & (y != 0)
        n_both = both.sum()
        rows.append({
            "ticker": ticker, "x": a["line"], "y": b["line"], "n_days": len(pos),
            "x_in_mkt": (x != 0).mean(), "y_in_mkt": (y != 0).mean(),
            "both_in_mkt": both.mean(),
            "same_side": (x[both] == y[both]).sum() / n_both if n_both else np.nan,
            "opposite_side": (x[both] != y[both]).sum() / n_both if n_both else np.nan,
        })
    return pd.DataFrame(rows, columns=COLS["overlap"])


def table_pnl_corr(ticker: str, lines: list[dict]) -> pd.DataFrame:
    rows = []
    for a, b in combinations(lines, 2):
        df = pd.concat([a["pnl"], b["pnl"], a["pos"], b["pos"]], axis=1,
                       join="inner", keys=["pa", "pb", "xa", "xb"]).dropna()
        both = (df["xa"] != 0) & (df["xb"] != 0)
        rows.append({
            "ticker": ticker, "x": a["line"], "y": b["line"], "n_days": len(df),
            "corr_all": df["pa"].corr(df["pb"]),
            "n_both": int(both.sum()),
            "corr_both": df.loc[both, "pa"].corr(df.loc[both, "pb"]) if both.sum() > 2 else np.nan,
        })
    return pd.DataFrame(rows, columns=COLS["pnl_corr"])


def table_agree_k(ticker: str, lines: list[dict]) -> pd.DataFrame:
    """One vote per family (first survivor line of each family), common window only.

    Composite state on day t: +1 if n_long >= k and n_short == 0, -1 mirrored, else 0.
    An entry = state turns non-zero or flips side. Episodes, not engine trades
    (TP/SL/roll would add trades), so read n_entries as a lower bound.
    """
    family = {}
    for ln in lines:
        family.setdefault(ln["strategy"], ln)
    pos = pd.concat({f: ln["pos"] for f, ln in family.items()}, axis=1, join="inner").dropna()
    if pos.empty:
        return pd.DataFrame(columns=COLS["agree_k"])

    n_long, n_short = (pos > 0).sum(axis=1), (pos < 0).sum(axis=1)
    years = (pos.index[-1] - pos.index[0]).days / 365.25
    rows = []
    for k in range(1, len(family) + 1):
        state = pd.Series(0, index=pos.index)
        state[(n_long >= k) & (n_short == 0)] = 1
        state[(n_short >= k) & (n_long == 0)] = -1
        entries = (state != 0) & (state != state.shift(fill_value=0))
        n_ent = int(entries.sum())
        rows.append({
            "ticker": ticker, "k": k, "n_families": len(family),
            "families": ",".join(f"{f}/{ln['param_set']}" for f, ln in family.items()),
            "start": pos.index[0].strftime(DATE_FORMAT),
            "end": pos.index[-1].strftime(DATE_FORMAT),
            "pct_days_on": (state != 0).mean(),
            "n_entries": n_ent,
            "entries_per_year": n_ent / years if years > 0 else np.nan,
            "avg_days_on": (state != 0).sum() / n_ent if n_ent else np.nan,
        })
    return pd.DataFrame(rows, columns=COLS["agree_k"])


def table_gate(ticker: str, lines: list[dict], sample: str) -> pd.DataFrame:
    """X's trades bucketed by Y's position at X's decision date (settle before entry)."""
    rows = []
    for x, y in permutations(lines, 2):
        tr = x["trades"]
        if sample != "ALL":
            tr = tr[tr["sample"] == sample]
        tr = tr[tr["_entry"] > y["start"]]           # Y must exist at decision date
        if tr.empty:
            continue
        cal = x["pos"].index                          # X's trading calendar
        loc = cal.searchsorted(tr["_entry"].to_numpy()) - 1
        decision = cal[np.clip(loc, 0, len(cal) - 1)]
        y_pos = y["pos"].reindex(decision).to_numpy()
        rel = np.sign(y_pos) * tr["side"].to_numpy()
        bucket = np.select([rel > 0, rel < 0, y_pos == 0], ["agree", "opposite", "flat"], "na")
        tr = tr.assign(y_state=bucket)
        avg_risk = tr["risk_usd"].mean()

        groups = list(tr.groupby("y_state")) + [("all", tr)]
        for state, g in groups:
            rows.append({
                "ticker": ticker, "x": x["line"], "y": y["line"], "y_state": state,
                "n_tr": len(g), "share": len(g) / len(tr),
                "hit_rate": (g["net_pnl"] > 0).mean(),
                "avg_trade": g["net_pnl"].mean(),
                "net_pnl": g["net_pnl"].sum(),
                "net_R": g["net_pnl"].sum() / avg_risk if avg_risk else np.nan,
                "low_n": len(g) < MIN_TRADES,
            })
    out = pd.DataFrame(rows, columns=COLS["gate"])
    order = {"agree": 0, "flat": 1, "opposite": 2, "na": 3, "all": 4}
    return out.sort_values(["x", "y", "y_state"], key=lambda s: s.map(order) if s.name == "y_state" else s)


# ---------------------------------------------------------------- runner
def _slice(line: dict, mask_fn) -> dict:
    keep = mask_fn(line["pos"].index)
    return {**line, "pos": line["pos"][keep], "pnl": line["pnl"][keep]}


def _print(name: str, df: pd.DataFrame):
    print(f"\n=== {name} ===")
    if df.empty:
        print("(empty)")
        return
    fmt = df.copy()
    for c in fmt.select_dtypes("float").columns:
        if c in ("avg_trade", "net_pnl"):
            fmt[c] = (fmt[c] / 1e3).round(1)        # $k
        else:
            fmt[c] = fmt[c].round(2)
    print(fmt.to_string(index=False))


def run_composite_diag(tickers=("CL", "HO"), sample: str = "IS",
                       source: str = "eia_historical", statuses=None,
                       save: bool = True, show_gate: bool = True) -> dict:
    """Build the 4 diagnostic tables for the survivor lines; print and save them.

    sample: IS (default) | OOS | ALL. statuses: e.g. ["candidate"] to drop
    probation/tracking lines; None = all survivors.
    """
    if sample not in SAMPLES:
        raise ValueError(f"sample must be one of {SAMPLES}")
    if sample != "IS":
        print(f"WARNING: sample={sample}. Look, don't choose: a gate picked on OOS is in-sample.")

    config = load_strategies_config()
    is_end = config["global"]["sample_split"]["is_end"]
    sizes = config["global"]["contract_size"]

    tables = {name: [] for name in COLS}
    for ticker in tickers:
        lines = [load_line(source, ln, sizes[ticker])
                 for ln in load_survivors(statuses) if ln["ticker"] == ticker]
        if len(lines) < 2:
            print(f"{ticker}: fewer than 2 survivor lines, skipped.")
            continue
        print(f"\n##### {ticker}: " + ", ".join(f"{ln['line']} ({ln['status']})" for ln in lines))
        cut = [_slice(ln, lambda idx: _in_sample(idx, sample, is_end)) for ln in lines]
        tables["overlap"].append(table_overlap(ticker, cut))
        tables["pnl_corr"].append(table_pnl_corr(ticker, cut))
        tables["agree_k"].append(table_agree_k(ticker, cut))
        tables["gate"].append(table_gate(ticker, lines, sample))   # trades: filtered by their own sample label

    out = {}
    for name, parts in tables.items():
        parts = [p for p in parts if not p.empty]
        df = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLS[name])
        out[name] = df
        if name != "gate" or show_gate:
            _print(f"{name} ({sample})", df)
        if save and not df.empty:
            path = get_data_root() / "sst" / source / "_reports" / "_composite" / f"{name}_{sample}.parquet"
            save_table(df, path, COLS[name])
    if save:
        print(f"\nSaved to data/sst/{source}/_reports/_composite/ (*_{sample}.parquet)")
    return out


if __name__ == "__main__":
    run_composite_diag()
