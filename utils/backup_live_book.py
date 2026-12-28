"""Back up the live book log to Google Sheets and restore it.

Source:  data/paper/<book>/<day>/*   (strategies/live_log.py)
Target:  its own Google Sheet, CMR_LIVE_BOOK_SHEET_ID in .env, written by the service account (no sign-in, no expiry)
    live_files    exact copy of every sealed file, append only. This is the backup
    live_book     one row per day, live_trades: one row per operation. Views to read, rewritten at every run

A sealed file is written once: if the local one no longer matches its copy the run fails and names it.
Only the proofs of time (seal.json.ots) get a second copy, when they are completed on Bitcoin.
Files are stored as base64 text, cut in parts because a cell holds 50,000 characters.

Example of live_files, made-up numbers:
    book     day         file        sha256   part  parts  content
    mini_v1  2027-01-05  trades.csv  9c1f...  1     1      dHJhZGVfZGF0ZSxz...
    mini_v1  2027-01-05  state.json  44ab...  1     1      eyJwb3NpdGlvbnMi...

Usage (repo root):
    python -m utils.backup_live_book             # backup
    python -m utils.backup_live_book --restore   # rebuild the files in restore/paper/ (never in data/)
"""

import argparse
import base64
import hashlib
from pathlib import Path

import pandas as pd

from strategies.live_log import START, day_folders, load_live_config, log_root, read_log
from utils.backup_raw_prices import _ensure_tabs, _py
from utils.google_sheets import get_sheet_id, get_sheets_service
from utils.paths import get_data_root, get_project_root


SHEET_ID_ENV = "CMR_LIVE_BOOK_SHEET_ID"
FILES_TAB = "live_files"
FILE_COLUMNS = ["book", "day", "file", "sha256", "part", "parts", "content"]
PART_CHARS = 45_000            # a cell holds 50,000
REQUEST_CHARS = 1_500_000      # text sent in one request


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _local_files(book: str) -> dict[tuple, Path]:
    """{(book, day, file): path} of every file of the log."""
    folders = [p for p in [log_root(book) / START] if p.exists()] + day_folders(book)
    return {(book, folder.name, path.relative_to(folder).as_posix()): path
            for folder in folders for path in sorted(folder.rglob("*"))
            if path.is_file() and path.suffix != ".tmp"}


def _saved_versions(service, sheet_id: str) -> dict[tuple, list[str]]:
    """{(book, day, file): sha256 of the complete copies, oldest first}. The content is not downloaded."""
    rows = service.spreadsheets().values().get(
        spreadsheetId=sheet_id, range=f"'{FILES_TAB}'!A2:F", valueRenderOption="UNFORMATTED_VALUE",
    ).execute().get("values", [])
    parts: dict[tuple, set] = {}
    for book, day, file, sha, part, total in rows:
        parts.setdefault((book, day, file, sha, int(total)), set()).add(int(part))
    saved: dict[tuple, list[str]] = {}
    for (book, day, file, sha, total), seen in parts.items():
        if len(seen) == total:                    # a copy cut by a lost connection does not count
            saved.setdefault((book, day, file), []).append(sha)
    return saved


def _append(service, sheet_id: str, rows: list[list]) -> None:
    """Add rows at the end of live_files, a few at a time to keep the requests small."""
    batch, size = [], 0
    for row in rows + [None]:
        if batch and (row is None or size + len(row[-1]) > REQUEST_CHARS):
            service.spreadsheets().values().append(
                spreadsheetId=sheet_id, range=f"'{FILES_TAB}'!A1", valueInputOption="RAW",
                insertDataOption="INSERT_ROWS", body={"values": batch},
            ).execute()
            batch, size = [], 0
        if row is not None:
            batch.append(row)
            size += len(row[-1])


def _write_view(service, sheet_id: str, tab: str, table: pd.DataFrame) -> None:
    """Replace a view tab with the table."""
    values = [list(table.columns)] + [[_py(v) for v in row] for row in table.itertuples(index=False)]
    service.spreadsheets().values().clear(spreadsheetId=sheet_id, range=f"'{tab}'").execute()
    # append and not update: it adds rows to the tab when they are needed
    service.spreadsheets().values().append(
        spreadsheetId=sheet_id, range=f"'{tab}'!A1", valueInputOption="RAW", body={"values": values}).execute()


def run_backup_live_book(books: list[str] | None = None) -> dict[str, int]:
    """Copy the new files of every live book to the sheet. Returns {book: files added}. Only reads data/."""
    books = [b for b in books or list(load_live_config()["live_books"]) if log_root(b).exists()]
    if not books:
        print("Live book backup: no log yet.")
        return {}

    sheet_id, service = get_sheet_id(SHEET_ID_ENV), get_sheets_service()
    _ensure_tabs(service, sheet_id, [FILES_TAB, "live_book", "live_trades"])
    first = service.spreadsheets().values().get(spreadsheetId=sheet_id, range=f"'{FILES_TAB}'!A1:G1").execute()
    if not first.get("values"):
        service.spreadsheets().values().update(
            spreadsheetId=sheet_id, range=f"'{FILES_TAB}'!A1", valueInputOption="RAW",
            body={"values": [FILE_COLUMNS]}).execute()

    saved, added, changed, rows = _saved_versions(service, sheet_id), {}, [], []
    for book in books:
        files = _local_files(book)
        added[book] = 0
        for key, path in files.items():
            content = path.read_bytes()
            sha = _sha(content)
            if sha in saved.get(key, []):
                continue
            if key in saved and path.suffix != ".ots":
                changed.append("/".join(key))
                continue
            text = base64.b64encode(content).decode()
            parts = [text[i:i + PART_CHARS] for i in range(0, len(text), PART_CHARS)] or [""]
            rows += [[*key, sha, n, len(parts), part] for n, part in enumerate(parts, 1)]
            added[book] += 1
        missing = [k for k in saved if k[0] == book and k not in files]
        changed += ["/".join(k) + " (missing on the PC)" for k in missing]
        print(f"  {book}: {len(files)} files, {added[book]} new")
    _append(service, sheet_id, rows)

    if changed:                                   # the views keep the last good state
        raise RuntimeError("Live book files that do not match their backup: " + ", ".join(changed))
    for tab, table in (("live_book", "book"), ("live_trades", "trades")):
        data = [read_log(book, table).assign(live_book=book) for book in books]
        data = [d for d in data if "day" in d]
        if data:
            view = pd.concat(data, ignore_index=True).drop(columns="day")
            _write_view(service, sheet_id, tab, view[["live_book", *view.columns.drop("live_book")]])
    return added


def run_restore_live_book(output_root: Path | None = None) -> list[Path]:
    """Rebuild the log from the sheet into restore/paper/ and check every file against its sha256."""
    output_root = Path(output_root or get_project_root() / "restore" / "paper").resolve()
    if output_root.is_relative_to(get_data_root().resolve()):
        raise ValueError("Restore target must be outside data/. Copy the files back by hand.")
    service = get_sheets_service()
    rows = service.spreadsheets().values().get(
        spreadsheetId=get_sheet_id(SHEET_ID_ENV), range=f"'{FILES_TAB}'!A2:G", valueRenderOption="UNFORMATTED_VALUE",
    ).execute().get("values", [])

    copies: dict[tuple, dict] = {}
    for book, day, file, sha, part, total, content in rows:
        copies.setdefault((book, day, file, sha, int(total)), {})[int(part)] = content
    written = {}
    for (book, day, file, sha, total), parts in copies.items():   # the last complete copy wins
        if len(parts) < total:
            continue
        content = base64.b64decode("".join(parts[n] for n in range(1, total + 1)))
        if _sha(content) != sha:
            raise ValueError(f"{book}/{day}/{file}: the copy in the sheet was changed.")
        path = output_root / book / day / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        written[path] = sha
    print(f"{len(written)} files restored in {output_root}")
    return list(written)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--restore", action="store_true", help="rebuild the files in restore/paper/")
    if parser.parse_args().restore:
        run_restore_live_book()
    else:
        run_backup_live_book()
