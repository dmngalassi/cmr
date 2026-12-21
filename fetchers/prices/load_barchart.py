"""Load Barchart CSV downloads into the barchart raw layer (IMP-012).

Input : <BARCHART_SRC_DIR>/<BARCHART_ROOT>/*.csv  (Multiple Symbol Download, daily)
Output: data/barchart/tickers/<ticker>/px/fixed/raw.parquet  (append-only)

Raw columns mirror the finzdata raw file (first 12) plus lineage:
    root, contract, month, year, date, open, high, low, close, volume,
    open_interest, status, bc_symbol, src_file
- root / contract use OUR ticker (config/barchart.yaml): CBF27 -> B / BF27.
- close = Barchart "Latest" (= settlement once the day has closed).
- status = "final" if date < download date (CSV footer), else "live".
- Contracts before first_contract and rows before valid_from are dropped
  (DS root was SGX Eurodollar before V22).
- Duplicate (contract, date) rows: the most recent download wins; rows that
  disagree on price are written to logs/barchart_conflicts_<date>.csv.
"""

import io
import os
import re
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import yaml
from dotenv import load_dotenv

from utils.paths import get_config_root, get_project_root, get_px_root
from utils.savers import append_new_raw_parquet


SOURCE = "barchart"
RAW_COLUMNS = [
    "root", "contract", "month", "year", "date", "open", "high", "low",
    "close", "volume", "open_interest", "status", "bc_symbol", "src_file",
]
RENAME = {
    "Symbol": "bc_symbol", "Time": "date", "Open": "open", "High": "high",
    "Low": "low", "Latest": "close", "Volume": "volume", "Open Int": "open_interest",
}
FOOTER_RE = re.compile(r"as of (\d{2}-\d{2}-\d{4})")


def _load_config() -> tuple[dict, dict]:
    """Return (barchart.yaml, month-code map from futures.yaml)."""
    with (get_config_root() / "barchart.yaml").open(encoding="utf-8") as file:
        config = yaml.safe_load(file)
    with (get_config_root() / "futures.yaml").open(encoding="utf-8") as file:
        month_codes = yaml.safe_load(file)["contract_month_codes"]
    return config, month_codes


def _read_csv(path: Path, expected_columns: list[str]) -> tuple[pd.DataFrame, pd.Timestamp]:
    """Read one Barchart CSV; return (rows, download date from the footer)."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    match = FOOTER_RE.search(lines[-1]) if lines else None
    if match is None:
        raise ValueError(f"{path}: Barchart footer not found on the last line.")
    downloaded = pd.Timestamp(datetime.strptime(match.group(1), "%m-%d-%Y"))

    data = pd.read_csv(io.StringIO("\n".join(lines[:-1])))
    if list(data.columns) != expected_columns:
        raise ValueError(f"{path}: unexpected columns {list(data.columns)}")
    return data, downloaded


def _parse_symbols(symbols: pd.Series, bc_root: str, month_codes: dict) -> pd.DataFrame:
    """CLU26 -> month 9, year 2026, code 'U26'. Raises on anything unexpected."""
    tail = symbols.str[len(bc_root):]
    bad = ~symbols.str.startswith(bc_root) | ~tail.str.fullmatch(r"[FGHJKMNQUVXZ]\d{2}")
    if bad.any():
        raise ValueError(f"{bc_root}: unexpected symbols {sorted(symbols[bad].unique())[:10]}")
    return pd.DataFrame({
        "code": tail,
        "month": tail.str[0].map(month_codes).astype(int),
        "year": 2000 + tail.str[1:].astype(int),
    }, index=symbols.index)


def _build_root(bc_root: str, cfg: dict, src_dir: Path, csv_columns: list[str],
                month_codes: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """All CSVs of one Barchart root -> (raw rows, price conflicts)."""
    files = sorted((src_dir / bc_root).glob("*.csv"))
    if not files:
        raise FileNotFoundError(f"No CSVs in {src_dir / bc_root}")

    parts = []
    for path in files:
        data, downloaded = _read_csv(path, csv_columns)
        data = data.rename(columns=RENAME)[list(RENAME.values())]
        data["date"] = pd.to_datetime(data["date"], format="%Y-%m-%d")
        data["src_file"] = f"{bc_root}/{path.name}"
        data["_downloaded"] = downloaded
        parts.append(data)
    data = pd.concat(parts, ignore_index=True)

    symbols = _parse_symbols(data["bc_symbol"].astype(str), bc_root, month_codes)
    data = data.join(symbols)
    ticker = cfg["ticker"]
    data["root"] = ticker
    data["contract"] = ticker + data["code"]

    for column in ("open", "high", "low", "close"):
        data[column] = pd.to_numeric(data[column], errors="coerce")
    for column in ("volume", "open_interest"):
        data[column] = pd.to_numeric(data[column], errors="coerce").astype("Int64")

    # Root reuse / coverage start.
    first = cfg.get("first_contract")
    if first:
        first_key = (2000 + int(first[1:])) * 100 + month_codes[first[0]]
        data = data[data["year"] * 100 + data["month"] >= first_key]
    if cfg.get("valid_from"):
        data = data[data["date"] >= pd.Timestamp(cfg["valid_from"])]

    data["status"] = (data["date"] < data["_downloaded"].dt.normalize()).map(
        {True: "final", False: "live"}
    )

    # Same contract/date in several files: flag price disagreements, keep latest download.
    keys = ["contract", "date"]
    dupes = data[data.duplicated(keys, keep=False)]
    conflicts = (
        dupes.groupby(keys).filter(lambda g: g["close"].nunique(dropna=False) > 1)
        if not dupes.empty else dupes
    )
    data = (
        data.sort_values(["_downloaded", "src_file"])
        .drop_duplicates(keys, keep="last")
        .sort_values(["date", "year", "month"], ascending=[False, True, True])
    )
    return data[RAW_COLUMNS].reset_index(drop=True), conflicts


def run_load_barchart(roots: list[str] | None = None, src_dir: str | Path | None = None,
                      dry_run: bool = False) -> pd.DataFrame:
    """Append Barchart CSVs to data/barchart/tickers/<ticker>/px/fixed/raw.parquet.

    roots   : Barchart roots to load (default: all in config/barchart.yaml)
    src_dir : CSV folder (default: env var BARCHART_SRC_DIR)
    dry_run : parse and report only, write nothing
    """
    load_dotenv(get_project_root() / ".env")
    src_dir = src_dir or os.getenv("BARCHART_SRC_DIR")
    if not src_dir:
        raise ValueError("BARCHART_SRC_DIR is not set in .env (or pass src_dir=...).")
    src_dir = Path(src_dir)
    if not src_dir.is_dir():
        raise FileNotFoundError(
            f"Barchart folder not found: '{src_dir}'. Set BARCHART_SRC_DIR in .env."
        )

    config, month_codes = _load_config()
    csv_columns = config["defaults"]["csv"]["columns"]
    roots = roots or list(config["roots"])

    summary, all_conflicts = [], []
    for bc_root in roots:
        cfg = config["roots"][bc_root]
        raw, conflicts = _build_root(bc_root, cfg, src_dir, csv_columns, month_codes)
        if not conflicts.empty:
            all_conflicts.append(conflicts)

        row = {
            "bc_root": bc_root, "ticker": cfg["ticker"], "rows": len(raw),
            "contracts": raw["contract"].nunique(),
            "first_date": raw["date"].min().date(), "last_date": raw["date"].max().date(),
            "live_rows": int((raw["status"] == "live").sum()),
            "conflicts": len(conflicts), "added_rows": None,
        }
        if not dry_run:
            output = get_px_root(cfg["ticker"], SOURCE) / "fixed" / "raw.parquet"
            row["added_rows"] = append_new_raw_parquet(raw, output)["added_rows"]
        summary.append(row)
        print(f"{bc_root:>4} -> {cfg['ticker']:<10} {row['rows']:>7,} rows "
              f"{row['contracts']:>4} contracts  {row['first_date']}..{row['last_date']}  "
              f"conflicts={row['conflicts']}  added={row['added_rows']}")

    if all_conflicts:
        path = get_project_root() / "logs" / f"barchart_conflicts_{date.today():%Y-%m-%d}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.concat(all_conflicts).to_csv(path, index=False)
        print(f"Price conflicts written to {path}")

    return pd.DataFrame(summary)


if __name__ == "__main__":
    run_load_barchart(dry_run=True)
