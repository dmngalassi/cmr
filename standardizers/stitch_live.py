"""Stitch Barchart history + finzdata live into one fixed curve per root (prices step 2).

Inputs (standardized fixed layer, STANDARD_COLUMNS):
    historical : data/prices/historical/<T>/px/fixed/{outright,oi,volume}.parquet  (Barchart, frozen)
    live       : data/prices/live/<T>/px/fixed/{outright,oi,volume}.parquet        (finzdata, stdize_finzdata)
    live raw   : data/prices/live/<T>/px/fixed/raw.parquet  (read only: finzdata `status`)

Rules, per (valuedate, matkey):
    - Barchart wins where both sources have the row (full 4dp HO/RB, final OI/volume).
    - finzdata fills the rest (in practice: dates after Barchart's last date).
    - oi / volume: finzdata rows whose raw status is `preliminary` are dropped
      (OI=0 and partial volume until finzdata publishes final). Settles are kept.
    - Curve capped at mseries <= max_month (M19+ stay in finzdata raw only).
Idempotent: re-running on an already stitched live tree gives the same result.
No raw.parquet is ever written.

dry_run=True writes to logs/stitch_preview_<date>/<T>/<dataset>.parquet, never to data/.
Spreads (B_CL, RB_CL, HO_CL), ts*, radj, vol/var, technicals are recomputed afterwards by the
existing calculators on top of the stitched outrights.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from utils.paths import get_project_root, get_px_root
from utils.savers import save_formatted_parquet

STANDARD_COLUMNS = ["valuedate", "asof", "type", "matkey", "mseries", "value", "uom"]
DATASETS = ("outright", "oi", "volume")
KEY = ["valuedate", "matkey"]


def _read_fixed(ticker: str, source: str, dataset: str) -> pd.DataFrame:
    path = get_px_root(ticker, source) / "fixed" / f"{dataset}.parquet"
    df = pd.read_parquet(path) if path.exists() else pd.DataFrame(columns=STANDARD_COLUMNS)
    df["_date"] = pd.to_datetime(df["valuedate"], format="%d-%m-%Y")
    return df


def _preliminary_keys(ticker: str) -> pd.DataFrame:
    """(valuedate, matkey) of finzdata raw rows still marked preliminary."""
    raw = pd.read_parquet(get_px_root(ticker, "live") / "fixed" / "raw.parquet",
                          columns=["date", "month", "year", "status"])
    raw = raw[raw["status"].str.lower() == "preliminary"]
    return pd.DataFrame({
        "valuedate": pd.to_datetime(raw["date"]).dt.strftime("%d-%m-%Y"),
        "matkey": raw["month"].astype(str).str.zfill(2) + raw["year"].astype(str),
    }).drop_duplicates()


def stitch_dataset(hist: pd.DataFrame, live: pd.DataFrame, dataset: str,
                   prelim: pd.DataFrame, max_month: int) -> tuple[pd.DataFrame, dict]:
    """Barchart-wins union on (valuedate, matkey), capped at max_month."""
    hist = hist.assign(_src="barchart")
    live = live.assign(_src="finzdata")
    n_prelim = 0
    if dataset != "outright" and len(prelim):
        flag = live.merge(prelim.assign(_p=1), on=KEY, how="left")["_p"].notna().to_numpy()
        live = live[~flag]
        n_prelim = int(flag.sum())
    live_new = live.merge(hist[KEY], on=KEY, how="left", indicator=True)
    live_new = live_new[live_new["_merge"] == "left_only"].drop(columns="_merge")
    out = pd.concat([hist, live_new], ignore_index=True)
    out = out[out["mseries"] <= max_month]
    out = out.sort_values(["_date", "mseries"], ascending=[False, True]).reset_index(drop=True)
    if dataset == "outright":
        out["value"] = out["value"].astype("float64")
    else:
        out["value"] = pd.to_numeric(out["value"].astype("object"), errors="coerce").round().astype("Int64")
    out["mseries"] = out["mseries"].astype("int64")
    stats = {
        "rows_barchart": int((out["_src"] == "barchart").sum()),
        "rows_finzdata": int((out["_src"] == "finzdata").sum()),
        "prelim_excluded": n_prelim,
        "start": out["_date"].min(), "end": out["_date"].max(),
        "last_barchart": hist["_date"].max(),
    }
    return out, stats


def run_stitch_live(tickers=("B", "CL", "RB", "HO"), max_month: int = 18,
                    dry_run: bool = True) -> pd.DataFrame:
    """Stitch historical + live fixed files. dry_run -> logs/stitch_preview_<date>/ only."""
    preview_root = get_project_root() / "logs" / f"stitch_preview_{date.today():%Y-%m-%d}"
    rows, frames = [], {}
    for t in tickers:
        prelim = _preliminary_keys(t)
        for ds in DATASETS:
            hist, live = _read_fixed(t, "historical", ds), _read_fixed(t, "live", ds)
            out, st = stitch_dataset(hist, live, ds, prelim, max_month)
            frames[(t, ds)] = out
            rows.append({
                "ticker": t, "dataset": ds,
                "rows_live_before": len(live), "rows_after": len(out), **st,
            })
            target = (preview_root / t / f"{ds}.parquet") if dry_run \
                else (get_px_root(t, "live") / "fixed" / f"{ds}.parquet")
            save_formatted_parquet(out[STANDARD_COLUMNS], target, STANDARD_COLUMNS)
        print(f"  {t}: stitched -> {'preview' if dry_run else 'data/prices/live'}")

    summary = pd.DataFrame(rows)
    for c in ("start", "end", "last_barchart"):
        summary[c] = summary[c].dt.strftime("%d-%m-%Y")
    if dry_run:
        summary.to_csv(preview_root / "summary.csv", index=False)
        _join_check(frames, preview_root)
        print(f"Dry run: preview in {preview_root} (nothing written under data/)")
    return summary


def _join_check(frames: dict, out_dir: Path) -> None:
    """CL M1/M2 around the join + M1 settle change on the first finzdata day vs typical."""
    cl = frames.get(("CL", "outright"))
    if cl is None:
        return
    win = cl[(cl["_date"] >= "2026-12-15") & (cl["mseries"] <= 2)]
    win[["valuedate", "matkey", "mseries", "value", "_src"]].to_csv(out_dir / "cl_m1m2_join.csv", index=False)
    m1 = cl[cl["mseries"] == 1].sort_values("_date")
    chg = m1["value"].diff().abs()
    fz = m1[m1["_src"] == "finzdata"]
    first = fz["_date"].min() if len(fz) else None
    lines = [f"typical |dM1| last 60d median={chg.tail(60).median():.3f} p95={chg.tail(60).quantile(.95):.3f}"]
    if first is not None:
        lines.append(f"join day {first:%d-%m-%Y}: |dM1|={chg[m1['_date'] == first].iloc[0]:.3f}")
    else:
        lines.append("no finzdata-only dates yet: join not testable")
    (out_dir / "join_check.txt").write_text("\n".join(lines), encoding="utf-8")
    print("  " + " | ".join(lines))


if __name__ == "__main__":
    with pd.option_context("display.width", 250, "display.max_columns", 20):
        print(run_stitch_live(dry_run=True).to_string(index=False))
