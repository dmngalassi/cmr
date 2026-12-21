"""Read-only overlap check: Barchart vs finzdata (live) price data.

For every ticker present in both trees, compares the standardized fixed-layer files
(px/fixed/<dataset>.parquet) on the overlapping valuedates, joined on
valuedate + matkey + mseries. Nothing under data/ is written.

Fields -> fixed datasets: settle -> outright, oi -> oi, volume -> volume.
With include_ts=True the time-spread files (ts*.parquet) are compared as well.
For root tickers the finzdata raw `status` (final / preliminary) is attached to the
mismatch rows, since preliminary settles carry oi=0 and partial volume.

Outputs:
    logs/overlap_barchart_finzdata_<date>.csv            (summary per ticker x dataset)
    logs/overlap_barchart_finzdata_mismatches_<date>.csv (rows with |diff| > 0)
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from utils.paths import get_project_root, get_px_root, get_tickers_root

FIELD_FILES = {"settle": "outright", "oi": "oi", "volume": "volume"}
KEYS = ["valuedate", "matkey", "mseries"]


def _load(ticker: str, source: str, dataset: str) -> pd.DataFrame | None:
    path = get_px_root(ticker, source) / "fixed" / f"{dataset}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path, columns=KEYS + ["value"])
    df["date"] = pd.to_datetime(df["valuedate"], format="%d-%m-%Y")
    df["value"] = df["value"].astype("float64")
    return df


def _fz_status(ticker: str) -> pd.DataFrame | None:
    """finzdata raw status per (date, matkey); only for root tickers that have raw."""
    path = get_px_root(ticker, "live") / "fixed" / "raw.parquet"
    if not path.exists():
        return None
    raw = pd.read_parquet(path, columns=["date", "month", "year", "status"])
    raw["matkey"] = raw["month"].astype(str).str.zfill(2) + raw["year"].astype(str)
    return raw[["date", "matkey", "status"]].drop_duplicates(["date", "matkey"])


def _compare(ticker: str, dataset: str, field: str, tol: float):
    bc, fz = _load(ticker, "barchart", dataset), _load(ticker, "live", dataset)
    if bc is None or fz is None:
        return None, None
    start, end = max(bc["date"].min(), fz["date"].min()), min(bc["date"].max(), fz["date"].max())
    bc = bc[bc["date"].between(start, end)]
    fz = fz[fz["date"].between(start, end)]
    m = bc.merge(fz, on=KEYS + ["date"], how="outer", suffixes=("_bc", "_fz"), indicator=True)
    both = m[m["_merge"] == "both"].copy()
    both["diff"] = both["value_fz"] - both["value_bc"]
    both["abs_diff"] = both["diff"].abs()
    row = {
        "ticker": ticker, "field": field, "dataset": dataset, "layer": "fixed (standardized)",
        "start": f"{start:%d-%m-%Y}", "end": f"{end:%d-%m-%Y}",
        "n_pts": len(both),
        "exact": int((both["abs_diff"] == 0).sum()),
        "within_tol": int((both["abs_diff"] <= tol).sum()),
        "pct_within_tol": round(100 * (both["abs_diff"] <= tol).mean(), 2) if len(both) else None,
        "max_abs_diff": both["abs_diff"].max() if len(both) else None,
        "max_diff_date": None, "max_diff_matkey": None,
        "only_barchart": int((m["_merge"] == "left_only").sum()),
        "only_finzdata": int((m["_merge"] == "right_only").sum()),
        "bc_max_mseries": int(bc["mseries"].max()) if len(bc) else None,
        "fz_max_mseries": int(fz["mseries"].max()) if len(fz) else None,
    }
    if len(both) and row["max_abs_diff"] > 0:
        top = both.loc[both["abs_diff"].idxmax()]
        row["max_diff_date"], row["max_diff_matkey"] = top["valuedate"], top["matkey"]
    mism = both[both["abs_diff"] > 0].copy()
    mism.insert(0, "dataset", dataset)
    mism.insert(0, "field", field)
    mism.insert(0, "ticker", ticker)
    return row, mism[["ticker", "field", "dataset", "date", "valuedate", "matkey", "mseries",
                      "value_bc", "value_fz", "diff", "abs_diff"]]


def run_check_overlap(tickers=None, fields=("settle", "oi", "volume"), tol: float = 0.01,
                      include_ts: bool = True) -> pd.DataFrame:
    """Compare Barchart vs finzdata fixed files on overlapping dates; save summary + mismatches."""
    bc_t = {p.name for p in get_tickers_root("barchart").iterdir() if p.is_dir()}
    fz_t = {p.name for p in get_tickers_root("live").iterdir() if p.is_dir()}
    common = sorted(bc_t & fz_t)
    print(f"Common tickers: {common}")
    print(f"Only barchart: {sorted(bc_t - fz_t)}")
    print(f"Only finzdata: {sorted(fz_t - bc_t)}")
    tickers = [t for t in (tickers or common) if t in common]

    rows, mism = [], []
    for t in tickers:
        jobs = [(FIELD_FILES[f], f) for f in fields]
        if include_ts:
            ts = sorted(p.stem for p in (get_px_root(t, "live") / "fixed").glob("ts*.parquet"))
            jobs += [(d, "settle") for d in ts]
        status = _fz_status(t)
        for dataset, field in jobs:
            row, mm = _compare(t, dataset, field, tol)
            if row is None:
                continue
            rows.append(row)
            if status is not None and len(mm):
                mm = mm.merge(status.rename(columns={"status": "fz_status"}), on=["date", "matkey"], how="left")
            mism.append(mm)
        print(f"  {t}: done")

    summary = pd.DataFrame(rows)
    details = pd.concat(mism, ignore_index=True) if mism else pd.DataFrame()
    if len(details):
        details = details.sort_values(["ticker", "field", "abs_diff"], ascending=[True, True, False])
        details["date"] = details["date"].dt.strftime("%Y-%m-%d")

    out = get_project_root() / "logs"
    out.mkdir(exist_ok=True)
    d = f"{date.today():%Y-%m-%d}"
    summary.to_csv(out / f"overlap_barchart_finzdata_{d}.csv", index=False)
    details.to_csv(out / f"overlap_barchart_finzdata_mismatches_{d}.csv", index=False)
    print(f"Saved summary ({len(summary)} rows) and mismatches ({len(details)} rows) to {out}")
    return summary


if __name__ == "__main__":
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(run_check_overlap().to_string(index=False))
