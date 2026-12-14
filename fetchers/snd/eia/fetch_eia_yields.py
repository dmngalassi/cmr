"""EIA Petroleum Supply Monthly: U.S. refinery yields (percent).

Pulls the series listed under `monthly_yields` in config/eia.yaml from the EIA
API v2 and stores them in long format at data/eia/monthly/yields.parquet.

Yield = product output / (crude oil input + net input of unfinished oils), %.
The API returns the full history, so each run re-pulls from `start_period`.
Stored months are kept; months present in the new download replace the stored
ones (EIA revises recent PSM months).

Output columns: valuedate, name, series_id, product, value, uom, source
    valuedate  first day of the month (datetime)
    value      percent (e.g. 45.8)

Requires EIA_API_KEY in the project .env file.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pandas as pd
import requests
import yaml
from dotenv import load_dotenv

from utils.paths import get_config_root, get_data_root, get_project_root
from utils.savers import save_formatted_parquet


EIA_API_BASE = "https://api.eia.gov/v2"
OUTPUT_COLUMNS = [
    "valuedate",
    "name",
    "series_id",
    "product",
    "value",
    "uom",
    "source",
]
ATTEMPTS = 3


def _load_yield_config() -> dict:
    """Read the monthly_yields block from config/eia.yaml."""
    config_path = get_config_root() / "eia.yaml"
    with config_path.open("r", encoding="utf-8") as stream:
        config = yaml.safe_load(stream) or {}

    yields = config.get("monthly_yields")
    if not isinstance(yields, dict) or not yields.get("series"):
        raise ValueError(
            "config/eia.yaml must contain a monthly_yields block with a "
            "non-empty series list."
        )

    required = {"series_id", "name", "product"}
    for index, item in enumerate(yields["series"], start=1):
        missing = required - set(item or {})
        if missing:
            raise ValueError(
                f"monthly_yields series {index} is missing fields: {sorted(missing)}"
            )
    return yields


def _fetch_series(
    api_key: str,
    api_route: str,
    series_id: str,
    start_period: str,
) -> pd.DataFrame:
    """Download one monthly series from EIA API v2 as [period, value, units]."""
    url = f"{EIA_API_BASE}/{api_route}/data/"
    params = [
        ("api_key", api_key),
        ("frequency", "monthly"),
        ("data[0]", "value"),
        ("facets[series][]", series_id),
        ("start", start_period),
        ("sort[0][column]", "period"),
        ("sort[0][direction]", "asc"),
        ("offset", "0"),
        ("length", "5000"),
    ]

    for attempt in range(1, ATTEMPTS + 1):
        try:
            response = requests.get(
                url,
                params=params,
                headers={"Accept": "application/json"},
                timeout=90,
            )
            response.raise_for_status()
            payload = response.json()

            if payload.get("error"):
                raise ValueError(f"EIA API error for {series_id}: {payload['error']}")

            rows = payload.get("response", {}).get("data", [])
            if not rows:
                raise ValueError(
                    f"EIA returned no observations for {series_id} on route "
                    f"'{api_route}'. Check the series ID and route."
                )
            return pd.DataFrame(rows)

        except (requests.RequestException, ValueError) as exc:
            if attempt == ATTEMPTS:
                raise RuntimeError(
                    f"Could not retrieve {series_id} after {attempt} attempts."
                ) from exc
            wait_seconds = attempt * 5
            print(f"  Attempt {attempt} failed: {exc}")
            print(f"  Retrying in {wait_seconds} seconds...")
            time.sleep(wait_seconds)

    raise RuntimeError(f"Could not retrieve {series_id}.")  # unreachable


def _to_long(raw: pd.DataFrame, item: dict) -> pd.DataFrame:
    """Format one raw API frame into the standard output columns."""
    frame = pd.DataFrame({
        "valuedate": pd.to_datetime(raw["period"].astype(str), format="%Y-%m"),
        "value": pd.to_numeric(raw["value"], errors="coerce"),
    })
    frame = frame.dropna(subset=["value"]).drop_duplicates("valuedate", keep="last")
    frame["name"] = item["name"]
    frame["series_id"] = item["series_id"]
    frame["product"] = item["product"]
    frame["uom"] = "pct"
    frame["source"] = "EIA PSM"
    return frame[OUTPUT_COLUMNS]


def _merge_with_stored(fresh: pd.DataFrame, output_path: Path) -> pd.DataFrame:
    """Keep stored rows; the fresh download wins on (series_id, valuedate)."""
    if not output_path.exists():
        return fresh

    stored = pd.read_parquet(output_path)
    stored["valuedate"] = pd.to_datetime(stored["valuedate"])
    keys = ["series_id", "valuedate"]

    fresh_keys = pd.MultiIndex.from_frame(fresh[keys])
    stored_keys = pd.MultiIndex.from_frame(stored[keys])
    kept = stored.loc[~stored_keys.isin(fresh_keys), OUTPUT_COLUMNS]

    return pd.concat([kept, fresh], ignore_index=True)


def run_eia_yields() -> dict:
    """Fetch EIA monthly U.S. refinery yields and save them to Parquet."""
    load_dotenv(get_project_root() / ".env")
    api_key = os.getenv("EIA_API_KEY")
    if not api_key:
        raise ValueError("EIA_API_KEY was not found in the project .env file.")

    config = _load_yield_config()
    api_route = config.get("api_route", "petroleum/pnp/pct")
    start_period = str(config.get("start_period", "2021-01"))

    print("Pulling EIA monthly refinery yields...")
    print(f"Route: {api_route} | start: {start_period}")

    frames = []
    for item in config["series"]:
        series_id = item["series_id"]
        print(f"Pulling {series_id} ({item['name']})...")
        raw = _fetch_series(api_key, api_route, series_id, start_period)
        frame = _to_long(raw, item)
        print(
            f"  {len(frame)} months: "
            f"{frame['valuedate'].min():%Y-%m} to {frame['valuedate'].max():%Y-%m}, "
            f"latest {frame['value'].iloc[-1]:.1f}%"
        )
        frames.append(frame)

    fresh = pd.concat(frames, ignore_index=True)

    output_path = get_data_root() / "eia" / "monthly" / "yields.parquet"
    merged = _merge_with_stored(fresh, output_path)
    merged = merged.sort_values(["series_id", "valuedate"]).reset_index(drop=True)

    save_formatted_parquet(merged, output_path, OUTPUT_COLUMNS)
    print(f"Saved {len(merged)} rows to {output_path}")

    return {
        "path": output_path,
        "rows": len(merged),
        "series": merged["series_id"].nunique(),
        "latest_month": merged["valuedate"].max(),
    }


if __name__ == "__main__":
    run_eia_yields()
