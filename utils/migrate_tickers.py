"""One-off: copy a price source's ticker tree to its new home (IMP-012).

COPY ONLY. Never deletes, never overwrites: if any destination file already
exists the run stops before copying anything. The old tree stays untouched;
delete it by hand once the pipeline runs clean on the new paths.

    eia_historical : data/tickers/<T>/px/eia_historical/** -> data/eia/tickers/<T>/px/**
    live           : data/tickers/<T>/px/** (minus eia_historical/) -> data/finzdata/tickers/<T>/px/**

Verification per file: parquet -> same row count and same columns (metadata);
other files -> same size. Report saved to logs/migrate_<source>_<date>.csv.

After a clean run, flip the source's entry in utils.paths.PRICE_SOURCES.

Usage:
    python -m utils.migrate_tickers                 # dry run, eia_historical
    from utils.migrate_tickers import run_migrate_tickers
    run_migrate_tickers("eia_historical", dry_run=False)
"""

import shutil
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from utils.paths import get_data_root, get_project_root


# source -> (old ticker root, old px sub-path, new ticker root, new px sub-path, excluded sub-dirs)
MIGRATIONS = {
    "eia_historical": (("tickers",), ("px", "eia_historical"), ("eia", "tickers"), ("px",), ()),
    "live": (("tickers",), ("px",), ("finzdata", "tickers"), ("px",), ("eia_historical",)),
}


def _plan(source: str) -> pd.DataFrame:
    """One row per file to copy: ticker, src, dst."""
    old_root, old_px, new_root, new_px, excluded = MIGRATIONS[source]
    data_root = get_data_root()
    rows = []
    for ticker_dir in sorted(p for p in data_root.joinpath(*old_root).iterdir() if p.is_dir()):
        src_px = ticker_dir.joinpath(*old_px)
        if not src_px.is_dir():
            continue
        dst_px = data_root.joinpath(*new_root, ticker_dir.name, *new_px)
        for src in sorted(p for p in src_px.rglob("*") if p.is_file()):
            rel = src.relative_to(src_px)
            if rel.parts and rel.parts[0] in excluded:
                continue
            rows.append({"ticker": ticker_dir.name, "src": src, "dst": dst_px / rel})
    return pd.DataFrame(rows, columns=["ticker", "src", "dst"])


def _fingerprint(path: Path) -> tuple:
    """(rows, columns) for parquet, (bytes,) otherwise."""
    if path.suffix == ".parquet":
        meta = pq.read_metadata(path)
        return meta.num_rows, tuple(meta.schema.names)
    return (path.stat().st_size,)


def run_migrate_tickers(source: str = "eia_historical", dry_run: bool = True) -> pd.DataFrame:
    """Copy one source's ticker tree to its new root and verify every file."""
    if source not in MIGRATIONS:
        raise ValueError(f"Unknown source '{source}'. Choose from {list(MIGRATIONS)}.")

    plan = _plan(source)
    if plan.empty:
        raise FileNotFoundError(f"No files found for source '{source}'.")

    print(f"{source}: {len(plan)} files across {plan['ticker'].nunique()} tickers")
    print(plan.groupby("ticker").size().to_string())

    clashes = plan[plan["dst"].map(Path.exists)]
    if not clashes.empty:
        print(clashes[["src", "dst"]].head(10).to_string())
        raise FileExistsError(
            f"{len(clashes)} destination files already exist. Nothing copied."
        )

    if dry_run:
        print(f"Dry run. Example: {plan['src'].iloc[0]} -> {plan['dst'].iloc[0]}")
        return plan

    for src, dst in zip(plan["src"], plan["dst"]):
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    plan["src_fp"] = plan["src"].map(_fingerprint)
    plan["dst_fp"] = plan["dst"].map(_fingerprint)
    plan["ok"] = plan["src_fp"] == plan["dst_fp"]

    report_path = get_project_root() / "logs" / f"migrate_{source}_{date.today():%Y-%m-%d}.csv"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    plan.astype(str).to_csv(report_path, index=False)

    bad = plan[~plan["ok"]]
    print(f"Copied {len(plan)} files, {len(bad)} mismatches. Report: {report_path}")
    if not bad.empty:
        print(bad[["src", "src_fp", "dst_fp"]].to_string())
        raise ValueError("Verification failed: do NOT flip utils.paths yet.")
    print(f"OK. Next: set PRICE_SOURCES['{source}'] to the new root in utils/paths.py.")
    return plan


if __name__ == "__main__":
    run_migrate_tickers("eia_historical", dry_run=True)
