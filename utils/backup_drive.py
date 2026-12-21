"""Back up raw price parquet files to Google Drive (upload only).

Source files (via utils.paths, so they follow PRICE_SOURCES):
    barchart : <historical px root>/<T>/px/fixed/raw.parquet   -> CMR_backup/barchart/<T>/raw.parquet
    finzdata : <live px root>/<T>/px/fixed/raw.parquet         -> CMR_backup/finzdata/<T>/raw.parquet

Rules:
  - Upload only. Never deletes anything, locally or in Drive.
  - raw.parquet in Drive is overwritten on each run (Drive keeps old revisions ~30 days).
  - weekly=True also writes a dated copy raw_YYYY-MM-DD.parquet on `weekly_day` (Monday default),
    created once, never overwritten.
  - Guard: each upload stores the row count in the Drive file's appProperties. If the local file has
    fewer rows than the copy in Drive, that ticker is skipped (a truncated local file never replaces
    a good backup).

Auth: OAuth as the user, scope drive.file (the app sees only files it created itself).
    client file : Oauth_credentials.json      (existing, repo root, git-ignored)
    token file  : Oauth_drive_token.json      (new, created on first run, git-ignored)
First sign-in: run `python -m utils.backup_drive` by hand (interactive=True opens a browser).
The scheduler calls run_backup_raw() with interactive=False: it fails fast instead of waiting on a browser.

Root folder: env var GDRIVE_BACKUP_FOLDER_ID if set. With scope drive.file the app cannot see a folder
you created by hand in the Drive UI, so leave it unset on the first run: the script then finds or
creates "CMR_backup" in My Drive and prints its id; put that id in .env afterwards.

Usage:
    python -m utils.backup_drive                        # finzdata, daily mode (what the scheduler runs)
    from utils.backup_drive import run_backup_raw
    run_backup_raw("barchart", weekly=False, interactive=True)   # one-off: Barchart history is frozen
"""
from __future__ import annotations

import os
from datetime import date

import pyarrow.parquet as pq
from dotenv import load_dotenv
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from utils.paths import get_project_root, get_tickers_root

SCOPES = ["https://www.googleapis.com/auth/drive.file"]
CLIENT_FILE = "Oauth_credentials.json"
TOKEN_FILE = "Oauth_drive_token.json"
FOLDER_ENV = "GDRIVE_BACKUP_FOLDER_ID"
ROOT_NAME = "CMR_backup"
FOLDER_MIME = "application/vnd.google-apps.folder"
SOURCES = {"barchart": "historical", "finzdata": "live"}   # backup name -> PRICE_SOURCES key


# ---------- Drive helpers ----------

def get_drive_service(interactive: bool = False):
    """Drive v3 client authorised as the user (drive.file).

    interactive=False (scheduler): never opens a browser, raises if there is no usable token.
    """
    root = get_project_root()
    token_path = root / TOKEN_FILE
    creds = Credentials.from_authorized_user_file(token_path, SCOPES) if token_path.exists() else None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        elif not interactive:
            raise RuntimeError(f"No valid {TOKEN_FILE}. Sign in once: python -m utils.backup_drive")
        else:
            flow = InstalledAppFlow.from_client_secrets_file(root / CLIENT_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _find(service, name: str, parent: str, folder: bool) -> dict | None:
    q = [f"name = '{name}'", f"'{parent}' in parents", "trashed = false"]
    q.append(f"mimeType {'=' if folder else '!='} '{FOLDER_MIME}'")
    res = service.files().list(q=" and ".join(q), fields="files(id, name, appProperties)",
                               spaces="drive").execute()
    files = res.get("files", [])
    return files[0] if files else None


def _folder(service, name: str, parent: str) -> str:
    """Id of folder `name` under `parent`, created if missing."""
    found = _find(service, name, parent, folder=True)
    if found:
        return found["id"]
    meta = {"name": name, "mimeType": FOLDER_MIME, "parents": [parent]}
    return service.files().create(body=meta, fields="id").execute()["id"]


def _root_folder(service) -> str:
    load_dotenv(get_project_root() / ".env")
    folder_id = os.getenv(FOLDER_ENV)
    if folder_id:
        return folder_id
    folder_id = _folder(service, ROOT_NAME, "root")
    print(f"{FOLDER_ENV} not set: using '{ROOT_NAME}' in My Drive, id {folder_id}. Add it to .env.")
    return folder_id


def _upload(service, local, name: str, parent: str, rows: int, overwrite: bool) -> str:
    """Create or overwrite one file. Returns the action taken."""
    existing = _find(service, name, parent, folder=False)
    props = {"rows": str(rows), "local_mtime": str(int(local.stat().st_mtime))}
    media = MediaFileUpload(str(local), mimetype="application/octet-stream", resumable=True)
    if existing is None:
        meta = {"name": name, "parents": [parent], "appProperties": props}
        service.files().create(body=meta, media_body=media, fields="id").execute()
        return "created"
    if not overwrite:
        return "exists, kept"
    remote_rows = int((existing.get("appProperties") or {}).get("rows", 0))
    if rows < remote_rows:
        return f"SKIPPED: local {rows} rows < Drive {remote_rows} rows"
    service.files().update(fileId=existing["id"], body={"appProperties": props},
                           media_body=media).execute()
    return "updated"


# ---------- runner ----------

def run_backup_raw(source: str = "finzdata", weekly: bool = True, weekly_day: int = 0,
                   tickers: list[str] | None = None, interactive: bool = False) -> list[dict]:
    """Upload every <source> raw.parquet to CMR_backup/<source>/<T>/ in Google Drive."""
    if source not in SOURCES:
        raise ValueError(f"Unknown source '{source}'. Choose from {list(SOURCES)}.")
    tickers_root = get_tickers_root(SOURCES[source])
    files = sorted(tickers_root.glob("*/px/fixed/raw.parquet"))
    files = [f for f in files if tickers is None or f.parents[2].name in tickers]
    if not files:
        raise FileNotFoundError(f"No raw.parquet under {tickers_root}.")

    service = get_drive_service(interactive)
    source_folder = _folder(service, source, _root_folder(service))
    dated = weekly and date.today().weekday() == weekly_day
    report = []
    for local in files:
        ticker = local.parents[2].name
        rows = pq.read_metadata(local).num_rows
        folder = _folder(service, ticker, source_folder)
        actions = [_upload(service, local, "raw.parquet", folder, rows, overwrite=True)]
        if dated:
            name = f"raw_{date.today():%Y-%m-%d}.parquet"
            actions.append(_upload(service, local, name, folder, rows, overwrite=False))
        report.append({"source": source, "ticker": ticker, "rows": rows, "actions": actions})
        print(f"  {source}/{ticker}: {rows} rows -> {', '.join(actions)}")

    skipped = [r["ticker"] for r in report if any(a.startswith("SKIPPED") for a in r["actions"])]
    print(f"Drive backup {source}: {len(report)} files{', SKIPPED: ' + str(skipped) if skipped else ''}")
    return report


if __name__ == "__main__":
    run_backup_raw("finzdata", interactive=True)   # first run: browser sign-in
