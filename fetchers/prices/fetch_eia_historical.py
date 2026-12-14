"""One-off backfill of EIA NYMEX futures settlement history (CL, RB, HO, M1-M4).

EIA stopped publishing NYMEX futures prices after 05-04-2024, so this data
is frozen: run it once, by hand. It is NOT part of the daily prices pipeline.

Output (new file only, never overwritten):
    data/tickers/{CL,RB,HO}/px/eia_historical/fixed/raw.parquet

Requires EIA_API_KEY in the project .env file.

Contract numbering note: EIA's contract 1 rolls AT expiry (CL: 3 business
days before the 25th; RB/HO: last business day of the month before
delivery). Our radj M1 rolls 3 weekdays BEFORE the last trade date, so the
two M1 series differ around each expiry.
"""

import os
import time

import pandas as pd
import requests
from dotenv import load_dotenv

from utils.paths import get_project_root, get_tickers_root
from utils.savers import save_formatted_parquet


EIA_URL = "https://api.eia.gov/v2/petroleum/pri/fut/data/"
# Facet name for petroleum routes. If EIA returns no rows, check the route's
# metadata (same URL without /data/) and adjust here.
SERIES_FACET = "series"
PAGE_LENGTH = 5000
SOURCE = "EIA NYMEX"

# root -> (uom, {mseries: EIA series id})
EIA_SERIES = {
    "CL": (
        "USD/bbl",
        {1: "RCLC1", 2: "RCLC2", 3: "RCLC3", 4: "RCLC4"},
    ),
    "RB": (
        "USD/gal",
        {n: f"EER_EPMRR_PE{n}_Y35NY_DPG" for n in range(1, 5)},
    ),
    "HO": (
        "USD/gal",
        {n: f"EER_EPD2F_PE{n}_Y35NY_DPG" for n in range(1, 5)},
    ),
}

RAW_COLUMNS = [
    "valuedate",
    "asof",
    "mseries",
    "series_id",
    "value",
    "uom",
    "source",
]


def _get_page(api_key: str, series_id: str, offset: int) -> dict:
    """Request one page of daily data for one series, with retries."""
    params = [
        ("api_key", api_key),
        ("frequency", "daily"),
        ("data[0]", "value"),
        (f"facets[{SERIES_FACET}][]", series_id),
        ("sort[0][column]", "period"),
        ("sort[0][direction]", "asc"),
        ("offset", str(offset)),
        ("length", str(PAGE_LENGTH)),
    ]

    for attempt in range(1, 4):
        try:
            response = requests.get(
                EIA_URL,
                params=params,
                headers={"Accept": "application/json"},
                timeout=90,
            )
            response.raise_for_status()
            payload = response.json()

            if payload.get("error"):
                raise ValueError(f"EIA API error: {payload['error']}")

            return payload.get("response", {})

        except (requests.RequestException, ValueError) as exc:
            if attempt == 3:
                raise RuntimeError(
                    f"Could not retrieve {series_id} (offset {offset}) "
                    f"after {attempt} attempts."
                ) from exc

            wait_seconds = attempt * 5
            print(f"  Attempt {attempt} failed: {exc}")
            print(f"  Retrying in {wait_seconds} seconds...")
            time.sleep(wait_seconds)

    return {}


def _fetch_series(api_key: str, series_id: str) -> pd.DataFrame:
    """Return all daily observations for one series as period/value rows."""
    rows = []
    offset = 0

    while True:
        response = _get_page(api_key, series_id, offset)
        page = response.get("data", [])
        rows.extend(page)

        total = int(response.get("total", len(rows)) or 0)
        offset += PAGE_LENGTH
        if not page or offset >= total:
            break

    if not rows:
        raise ValueError(
            f"EIA returned no observations for {series_id}. "
            f"Check the route/facet ({EIA_URL}, facets[{SERIES_FACET}])."
        )

    data = pd.DataFrame(rows)[["period", "value"]]
    data["value"] = pd.to_numeric(data["value"], errors="coerce")
    data = data.dropna(subset=["value"]).drop_duplicates("period", keep="last")
    return data


def _build_root_frame(api_key: str, root: str) -> pd.DataFrame:
    """Pull M1-M4 for one root and return them in the raw long format."""
    uom, series_map = EIA_SERIES[root]
    asof = pd.Timestamp.today().strftime("%d-%m-%Y")
    frames = []

    for mseries, series_id in series_map.items():
        print(f"  {root} M{mseries}: pulling {series_id}...")
        data = _fetch_series(api_key, series_id)

        period = pd.to_datetime(data["period"], format="%Y-%m-%d")
        print(
            f"    {len(data):,} rows, "
            f"{period.min():%d-%m-%Y} to {period.max():%d-%m-%Y}"
        )

        frames.append(
            pd.DataFrame(
                {
                    "_sort_date": period,
                    "valuedate": period.dt.strftime("%d-%m-%Y"),
                    "asof": asof,
                    "mseries": mseries,
                    "series_id": series_id,
                    "value": data["value"].astype(float).round(4),
                    "uom": uom,
                    "source": SOURCE,
                }
            )
        )

    result = (
        pd.concat(frames, ignore_index=True)
        .sort_values(["_sort_date", "mseries"], ascending=[False, True])
        .drop(columns="_sort_date")
        .reset_index(drop=True)
    )
    result["mseries"] = result["mseries"].astype(int)
    return result[RAW_COLUMNS]


def run_eia_historical(roots: tuple[str, ...] = ("CL", "RB", "HO")):
    """Backfill EIA NYMEX futures history to px/eia_historical/fixed/raw.parquet."""
    load_dotenv(get_project_root() / ".env")

    api_key = os.getenv("EIA_API_KEY")
    if not api_key:
        raise ValueError("EIA_API_KEY was not found in the project .env file.")

    tickers_root = get_tickers_root()

    for root in roots:
        if root not in EIA_SERIES:
            raise ValueError(
                f"Unsupported root '{root}'. Expected one of {list(EIA_SERIES)}."
            )

        output_path = (
            tickers_root / root / "px" / "eia_historical" / "fixed" / "raw.parquet"
        )

        # Frozen history: never overwrite an existing backfill.
        if output_path.exists():
            print(f"{root}: {output_path} already exists. Skipped.")
            continue

        print(f"Pulling EIA NYMEX history for {root}...")
        result = _build_root_frame(api_key, root)

        saved_path = save_formatted_parquet(result, output_path, RAW_COLUMNS)
        print(f"{root}: saved {len(result):,} rows to {saved_path}")


if __name__ == "__main__":
    run_eia_historical()
