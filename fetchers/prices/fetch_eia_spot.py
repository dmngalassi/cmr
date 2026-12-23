"""EIA prices used by the refinery margin model: daily spot prices and weekly pump prices.

Series list lives in config/refining.yaml (block `eia_spot`; `frequency` is daily when not
given, weekly for the pump prices of the octane value). Values are kept
as EIA reports them (crude USD/bbl, products USD/gal, gas USD/MMBtu); the
x42 conversion and all differentials are applied later, in the margin stage.

EIA publishes spot prices once a week (Wednesday), so the last valuedate can
be up to ~1 week old. Scheduled Wed/Thu in config/schedule.yaml.

Output (whole history, rewritten through the guard):
    data/eia/spot/raw.parquet

Requires EIA_API_KEY in the project .env file.
"""

import os
import time

import pandas as pd
import requests
import yaml
from dotenv import load_dotenv

from utils.paths import get_config_root, get_data_root, get_project_root
from utils.savers import save_guarded_parquet


EIA_BASE_URL = "https://api.eia.gov/v2/{route}/data/"
SERIES_FACET = "series"
PAGE_LENGTH = 5000
SOURCE = "EIA spot"

RAW_COLUMNS = ["valuedate", "asof", "series_id", "value", "uom", "source"]


def _get_page(api_key: str, route: str, series_id: str, offset: int, frequency: str) -> dict:
    """Request one page of data for one series, with retries."""
    url = EIA_BASE_URL.format(route=route)
    params = [
        ("api_key", api_key),
        ("frequency", frequency),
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
                url, params=params, headers={"Accept": "application/json"}, timeout=90
            )
            response.raise_for_status()
            payload = response.json()
            if payload.get("error"):
                raise ValueError(f"EIA API error: {payload['error']}")
            return payload.get("response", {})

        except (requests.RequestException, ValueError) as exc:
            if attempt == 3:
                raise RuntimeError(
                    f"Could not retrieve {series_id} from {route} "
                    f"(offset {offset}) after {attempt} attempts."
                ) from exc
            wait_seconds = attempt * 5
            print(f"  Attempt {attempt} failed: {exc}")
            print(f"  Retrying in {wait_seconds} seconds...")
            time.sleep(wait_seconds)

    return {}


def _fetch_series(api_key: str, route: str, series_id: str, frequency: str = "daily") -> pd.DataFrame:
    """Return all observations for one series as period/value rows."""
    rows, offset = [], 0

    while True:
        response = _get_page(api_key, route, series_id, offset, frequency)
        page = response.get("data", [])
        rows.extend(page)
        total = int(response.get("total", len(rows)) or 0)
        offset += PAGE_LENGTH
        if not page or offset >= total:
            break

    if not rows:
        raise ValueError(
            f"EIA returned no observations for {series_id}. "
            f"Check route '{route}' and facet '{SERIES_FACET}' "
            f"(same URL without /data/ shows the route metadata)."
        )

    data = pd.DataFrame(rows)[["period", "value"]]
    data["value"] = pd.to_numeric(data["value"], errors="coerce")
    return data.dropna(subset=["value"]).drop_duplicates("period", keep="last")

def _carry_asof(result: pd.DataFrame, path, today: str) -> pd.DataFrame:
    """asof = date a value was first seen. Unchanged rows keep the stored asof;
    new rows and EIA revisions get today. So a run with no new data is identical
    to the stored file and the guard leaves it untouched."""
    result = result.assign(asof=today)
    if not path.exists():
        return result[RAW_COLUMNS]

    stored = pd.read_parquet(path, columns=["valuedate", "series_id", "value", "asof"])
    merged = result.merge(
        stored,
        on=["valuedate", "series_id"],
        how="left",
        suffixes=("", "_old"),
        validate="one_to_one",
    )
    unchanged = merged["value"].eq(merged["value_old"])
    merged.loc[unchanged, "asof"] = merged.loc[unchanged, "asof_old"]
    return merged[RAW_COLUMNS]

def run_eia_spot() -> None:
    """Pull every series in refining.yaml `eia_spot` to data/eia/spot/raw.parquet."""
    load_dotenv(get_project_root() / ".env")
    api_key = os.getenv("EIA_API_KEY")
    if not api_key:
        raise ValueError("EIA_API_KEY was not found in the project .env file.")

    with (get_config_root() / "refining.yaml").open(encoding="utf-8") as file:
        series_cfg = yaml.safe_load(file)["eia_spot"]

    frames = []
    for series_id, spec in series_cfg.items():
        print(f"  {series_id}: pulling from {spec['route']}...")
        data = _fetch_series(api_key, spec["route"], series_id, spec.get("frequency", "daily"))
        period = pd.to_datetime(data["period"], format="%Y-%m-%d")
        print(f"    {len(data):,} rows, {period.min():%d-%m-%Y} to {period.max():%d-%m-%Y}")

        frames.append(
            pd.DataFrame(
                {
                    "_sort_date": period,
                    "valuedate": period.dt.strftime("%d-%m-%Y"),
                    "series_id": series_id,
                    "value": data["value"].astype(float).round(4),
                    "uom": spec["uom"],
                    "source": SOURCE,
                }
            )
        )

    result = (
        pd.concat(frames, ignore_index=True)
        .sort_values(["_sort_date", "series_id"], ascending=[False, True])
        .drop(columns="_sort_date")
        .reset_index(drop=True)
    )

    dupes = result.duplicated(["valuedate", "series_id"]).sum()
    if dupes:
        raise ValueError(f"{dupes} duplicated (valuedate, series_id) rows. Not saved.")

    output_path = get_data_root() / "eia" / "spot" / "raw.parquet"
    today = pd.Timestamp.today().strftime("%d-%m-%Y")
    result = _carry_asof(result, output_path, today)

    status = save_guarded_parquet(result, output_path, dates="valuedate")
    print(f"EIA spot: {len(result):,} rows, {status} -> {output_path}")


if __name__ == "__main__":
    run_eia_spot()