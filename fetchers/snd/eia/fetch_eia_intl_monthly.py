"""Download EIA International "Petroleum and other liquids - Monthly" bulk CSV.

Feeds fetch_eia_production (reads data/petroleum_monthly.csv). Safe to run daily:
- skips the ~77 MB download when EIA's file is not newer than the local copy (HTTP Last-Modified);
- writes to a temp file first and only replaces the local CSV if the download is valid and its
  last production month is not earlier than the stored one;
- keeps the previous version as data/petroleum_monthly.prev.csv.
"""

import os
from email.utils import parsedate_to_datetime
from pathlib import Path

import pandas as pd
import requests

from utils.paths import get_data_root

CSV_URL = "https://www.eia.gov/international/data/csv/petroleum_monthly.csv"
EXPECTED_COLUMNS = {"FIPSCODE", "GEOGRAPHY", "PRODUCT", "ACTIVITY", "DATE", "DATAVALUE_UNROUNDED"}
MIN_BYTES = 10_000_000  # the real file is ~77 MB; anything tiny is an error page


def _remote_last_modified() -> pd.Timestamp | None:
    response = requests.head(CSV_URL, timeout=60, allow_redirects=True)
    response.raise_for_status()
    header = response.headers.get("Last-Modified")
    return pd.Timestamp(parsedate_to_datetime(header)) if header else None


def _last_production_month(path: Path) -> pd.Period:
    """Last month with 'total petroleum and other liquids' production (same rule as the production fetcher)."""
    last = None
    for chunk in pd.read_csv(path, usecols=["PRODUCT", "ACTIVITY", "DATE"], dtype="string",
                             chunksize=500_000, encoding="utf-8-sig"):
        mask = (chunk["ACTIVITY"].str.strip().str.lower() == "production") & (
            chunk["PRODUCT"].str.strip().str.lower() == "total petroleum and other liquids")
        dates = pd.to_datetime(chunk.loc[mask, "DATE"], format="%d-%b-%Y", errors="coerce").dropna()
        if not dates.empty:
            month = dates.max().to_period("M")
            last = month if last is None or month > last else last
    if last is None:
        raise ValueError(f"No total-liquids production rows in {path.name}.")
    return last


def _download(destination: Path) -> None:
    with requests.get(CSV_URL, stream=True, timeout=300) as response:
        response.raise_for_status()
        with open(destination, "wb") as handle:
            for block in response.iter_content(chunk_size=1 << 20):
                handle.write(block)
    size = destination.stat().st_size
    if size < MIN_BYTES:
        raise ValueError(f"Downloaded file is only {size:,} bytes; expected ~77 MB.")
    header = set(pd.read_csv(destination, nrows=0, encoding="utf-8-sig").columns)
    missing = EXPECTED_COLUMNS - header
    if missing:
        raise ValueError(f"Downloaded CSV is missing columns: {sorted(missing)}")


def run_fetch_eia_intl_monthly(force: bool = False) -> dict:
    """Refresh data/petroleum_monthly.csv. Returns {"status": "updated"|"unchanged", "last_month": ...}."""
    path = get_data_root() / "petroleum_monthly.csv"
    previous = path.with_name("petroleum_monthly.prev.csv")

    if path.exists() and not force:
        remote = _remote_last_modified()
        local = pd.Timestamp(path.stat().st_mtime, unit="s", tz="UTC")
        if remote is not None and remote <= local:
            print(f"EIA intl monthly CSV: remote {remote:%Y-%m-%d} not newer than local {local:%Y-%m-%d}. Skipped.")
            return {"status": "unchanged", "last_month": None}

    temp = path.with_name(".petroleum_monthly.download.csv")
    try:
        print(f"Downloading {CSV_URL} ...")
        _download(temp)
        new_last = _last_production_month(temp)
        if path.exists():
            old_last = _last_production_month(path)
            if new_last < old_last:
                raise ValueError(f"Downloaded CSV ends {new_last}, stored ends {old_last}. Not replaced.")
            if new_last == old_last:
                # Same month coverage; still take it (EIA revises history) but say so.
                print(f"Same last month ({new_last}); replacing with the revised file.")
            os.replace(path, previous)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()

    print(f"EIA intl monthly CSV updated: total liquids production through {new_last}.")
    return {"status": "updated", "last_month": str(new_last)}


if __name__ == "__main__":
    run_fetch_eia_intl_monthly()
