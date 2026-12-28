"""Back up raw futures prices to Google Sheets and restore them.

Source:  data/prices/live/<root>/px/fixed/raw.parquet  (roots from config/futures.yaml)
Target:  Google Sheet whose id is in the env var CMR_BACKUP_SHEET_ID, one tab per root (raw_CL, ...)

Backup = full refresh of each tab, guarded: if any (root, contract, date) key already in the
sheet is missing from the local file, that root is skipped. So a damaged or truncated local file
can never replace a good backup. A full refresh (not append) also carries preliminary -> final
updates if the fetcher starts upgrading them. Google Sheets version history is a second safety net.

Restore writes to <repo>/restore/<root>/px/fixed/raw.parquet and refuses to write under data/.
"""
import os
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from dotenv import load_dotenv

from utils.google_sheets import get_sheets_service
from utils.paths import get_config_root, get_data_root, get_project_root, get_tickers_root
from utils.savers import save_raw_parquet

SHEET_ID_ENV = "CMR_BACKUP_SHEET_ID"
RAW_COLUMNS = [
    "root", "contract", "month", "year", "date",
    "open", "high", "low", "close", "volume", "open_interest", "status",
]
KEY_COLUMNS = ["root", "contract", "date"]
INT_COLUMNS = ["month", "year", "volume", "open_interest"]
FLOAT_COLUMNS = ["open", "high", "low", "close"]
CHUNK_ROWS = 5000  # rows per Sheets API write request


# ---------- helpers ----------

def _get_sheet_id() -> str:
    load_dotenv(get_project_root() / ".env")
    sheet_id = os.getenv(SHEET_ID_ENV)
    if not sheet_id:
        raise RuntimeError(f"{SHEET_ID_ENV} is missing from the repo's .env file.")
    return sheet_id


def _get_roots() -> list[str]:
    with open(get_config_root() / "futures.yaml", encoding="utf-8") as f:
        return list(yaml.safe_load(f)["roots"])


def _raw_path(root: str) -> Path:
    return get_tickers_root() / root / "px" / "fixed" / "raw.parquet"


def _tab_name(root: str) -> str:
    return f"raw_{root}"


def _to_sheet_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Keep the raw columns in a fixed order, dates as YYYY-MM-DD strings, sorted."""
    missing = [c for c in RAW_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Raw file is missing columns: {missing}")
    extra = [c for c in df.columns if c not in RAW_COLUMNS]
    if extra:
        print(f"  warning: columns not backed up: {extra}")

    out = df[RAW_COLUMNS].copy()
    out["date"] = pd.to_datetime(out["date"]).dt.strftime("%Y-%m-%d")
    return out.sort_values(["date", "contract"]).reset_index(drop=True)


def _py(value):
    """Convert numpy scalars / NaN into JSON-safe Python values."""
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and np.isnan(value):
        return ""
    return value


def _keys(df: pd.DataFrame) -> set[tuple]:
    if df.empty:
        return set()
    return set(map(tuple, df[KEY_COLUMNS].astype(str).to_numpy()))


def _sheet_props(service, sheet_id: str) -> dict[str, int]:
    """Return {tab title: internal sheetId}."""
    meta = service.spreadsheets().get(
        spreadsheetId=sheet_id, fields="sheets.properties(title,sheetId)"
    ).execute()
    return {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}


def _ensure_tabs(service, sheet_id: str, tabs: list[str]) -> dict[str, int]:
    props = _sheet_props(service, sheet_id)
    requests = [{"addSheet": {"properties": {"title": t}}} for t in tabs if t not in props]
    if requests:
        service.spreadsheets().batchUpdate(
            spreadsheetId=sheet_id, body={"requests": requests}
        ).execute()
        props = _sheet_props(service, sheet_id)
    return props


def _read_tab(service, sheet_id: str, tab: str) -> pd.DataFrame:
    result = service.spreadsheets().values().get(
        spreadsheetId=sheet_id,
        range=f"'{tab}'",
        valueRenderOption="UNFORMATTED_VALUE",
    ).execute()
    values = result.get("values", [])
    if len(values) < 2:
        return pd.DataFrame(columns=RAW_COLUMNS)

    header, rows = values[0], values[1:]
    rows = [r + [""] * (len(header) - len(r)) for r in rows]  # Sheets drops trailing blanks
    return pd.DataFrame(rows, columns=header)


def _write_tab(service, sheet_id: str, tab_id: int, tab: str, df: pd.DataFrame) -> None:
    values = [RAW_COLUMNS] + [[_py(v) for v in row] for row in df.itertuples(index=False)]

    # Make the grid big enough (values.update does not grow it). Never shrink: the guard
    # guarantees the local file has at least as many rows as the sheet.
    service.spreadsheets().batchUpdate(
        spreadsheetId=sheet_id,
        body={"requests": [{
            "updateSheetProperties": {
                "properties": {
                    "sheetId": tab_id,
                    "gridProperties": {"rowCount": len(values) + 100,
                                       "columnCount": len(RAW_COLUMNS)},
                },
                "fields": "gridProperties(rowCount,columnCount)",
            }
        }]},
    ).execute()

    for start in range(0, len(values), CHUNK_ROWS):
        service.spreadsheets().values().update(
            spreadsheetId=sheet_id,
            range=f"'{tab}'!A{start + 1}",
            valueInputOption="RAW",
            body={"values": values[start:start + CHUNK_ROWS]},
        ).execute()


# ---------- runners ----------

def run_backup_raw_prices() -> list[dict]:
    """Copy every root's raw.parquet into its own tab of the backup sheet. Reads data/ only."""
    sheet_id = _get_sheet_id()
    service = get_sheets_service()
    roots = _get_roots()
    tab_ids = _ensure_tabs(service, sheet_id, [_tab_name(r) for r in roots])

    summaries = []
    for root in roots:
        tab = _tab_name(root)
        path = _raw_path(root)

        if not path.exists():
            print(f"  {root}: no raw file at {path}, skipped")
            summaries.append({"root": root, "status": "missing_local"})
            continue

        local = _to_sheet_frame(pd.read_parquet(path))
        if local.empty:
            print(f"  {root}: local raw file is empty, skipped")
            summaries.append({"root": root, "status": "empty_local"})
            continue

        sheet = _read_tab(service, sheet_id, tab)
        local_keys, sheet_keys = _keys(local), _keys(sheet)

        lost = sheet_keys - local_keys
        if lost:
            print(f"  {root}: {len(lost):,} backed-up rows are missing locally, SKIPPED "
                  f"(backup left untouched)")
            summaries.append({"root": root, "status": "skipped_lost_rows", "lost": len(lost)})
            continue

        new = len(local_keys - sheet_keys)
        _write_tab(service, sheet_id, tab_ids[tab], tab, local)
        print(f"  {root}: {len(local):,} rows (+{new:,} new) -> tab {tab}  OK")
        summaries.append({"root": root, "status": "ok", "rows": len(local), "new": new})

    return summaries


def run_restore_raw_prices(output_root: Path | None = None) -> list[Path]:
    """Rebuild raw.parquet files from the backup sheet into restore/ (never into data/)."""
    output_root = Path(output_root or get_project_root() / "restore").resolve()
    if output_root.is_relative_to(get_data_root().resolve()):
        raise ValueError("Restore target must be outside data/. Copy files back by hand.")

    sheet_id = _get_sheet_id()
    service = get_sheets_service()

    written = []
    for root in _get_roots():
        df = _read_tab(service, sheet_id, _tab_name(root))
        if df.empty:
            print(f"  {root}: tab is empty, nothing restored")
            continue

        df = df[RAW_COLUMNS].copy()
        df["date"] = pd.to_datetime(df["date"])
        df[INT_COLUMNS] = df[INT_COLUMNS].astype("int64")
        df[FLOAT_COLUMNS] = df[FLOAT_COLUMNS].astype("float64")

        path = save_raw_parquet(df, output_root / root / "px" / "fixed" / "raw.parquet")
        print(f"  {root}: {len(df):,} rows restored -> {path}")
        written.append(path)

    return written


if __name__ == "__main__":
    run_backup_raw_prices()
