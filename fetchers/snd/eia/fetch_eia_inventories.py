import os
import time

import pandas as pd
import requests
from dotenv import load_dotenv
from google.oauth2 import service_account
from googleapiclient.discovery import build

from utils.paths import get_project_root


SPREADSHEET_ID = "1cQ_4yhqwdVGr5W4PeI3pLleDtHPnE7JUMyb-6fwkYGY"

START_PERIOD = "2024-01"
END_PERIOD = "2026-10"

SERIES = {
    "PASC_OECD_T3": "OECD",
    "PASC_US": "United States",
    "COSQ_DRAW": "US SPR draw",
}

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def run_eia_stocks():
    """Pull EIA inventory and US SPR series into their existing Google Sheets tabs."""

    project_root = get_project_root()
    load_dotenv(project_root / ".env")

    api_key = os.getenv("EIA_API_KEY")
    if not api_key:
        raise ValueError("EIA_API_KEY was not found in the project .env file.")

    credentials_path = project_root / "google_service_account.json"
    if not credentials_path.exists():
        raise FileNotFoundError(
            f"Google service account key not found: {credentials_path}"
        )

    print("Pulling EIA inventory and US SPR data...")
    print(f"Date range: {START_PERIOD} to {END_PERIOD}")

    # Pull each series separately so a problem with one series is easy to identify.
    observations = {}
    units = {}

    for series_id, name in SERIES.items():
        print(f"Pulling {series_id} ({name})...")

        params = [
            ("api_key", api_key),
            ("frequency", "monthly"),
            ("data[0]", "value"),
            ("facets[seriesId][]", series_id),
            ("start", START_PERIOD),
            ("end", END_PERIOD),
            ("sort[0][column]", "period"),
            ("sort[0][direction]", "asc"),
            ("offset", "0"),
            ("length", "5000"),
        ]

        rows = None

        for attempt in range(1, 4):
            try:
                response = requests.get(
                    "https://api.eia.gov/v2/steo/data/",
                    params=params,
                    headers={"Accept": "application/json"},
                    timeout=90,
                )
                response.raise_for_status()
                payload = response.json()

                if payload.get("error"):
                    raise ValueError(
                        f"EIA API error for {series_id}: {payload['error']}"
                    )

                rows = payload.get("response", {}).get("data", [])
                if not rows:
                    raise ValueError(
                        f"EIA returned no observations for {series_id}."
                    )

                break

            except (requests.RequestException, ValueError) as exc:
                if attempt == 3:
                    raise RuntimeError(
                        f"Could not retrieve {series_id} after {attempt} attempts."
                    ) from exc

                wait_seconds = attempt * 5
                print(f"  Attempt {attempt} failed: {exc}")
                print(f"  Retrying in {wait_seconds} seconds...")
                time.sleep(wait_seconds)

        series_data = pd.DataFrame(rows)
        series_data["period"] = series_data["period"].astype(str)
        series_data["value"] = pd.to_numeric(
            series_data["value"],
            errors="coerce",
        )
        series_data = series_data.drop_duplicates("period", keep="last")

        observations[series_id] = series_data.set_index("period")["value"]

        unit_column = "units" if "units" in series_data.columns else "unit"
        units[series_id] = (
            str(series_data[unit_column].dropna().iloc[0])
            if unit_column in series_data.columns
            and not series_data[unit_column].dropna().empty
            else ""
        )

        print(f"  Received {len(series_data)} monthly observations.")

    all_months = sorted(
        set().union(*(series.index for series in observations.values()))
    )
    month_headers = [
        pd.to_datetime(month, format="%Y-%m").strftime("%b %y")
        for month in all_months
    ]

    def sheet_value(value):
        """Convert pandas/numpy values to values accepted by the Sheets API."""
        if pd.isna(value):
            return ""
        return value.item() if hasattr(value, "item") else value

    # Inventory levels stay in the unit returned by EIA (normally million barrels).
    inventory_values = [
        ["name", "series_id", "unit", *month_headers]
    ]

    for series_id in ("PASC_OECD_T3", "PASC_US"):
        series = observations[series_id]
        values = [sheet_value(series.get(month, "")) for month in all_months]
        inventory_values.append(
            [SERIES[series_id], series_id, units[series_id], *values]
        )

    # Keep the existing US_spr tab and its one-series, month-across-columns layout.
    spr_series = observations["COSQ_DRAW"]
    spr_values = [
        ["series_id", *month_headers],
        [
            "COSQ_DRAW",
            *[
                sheet_value(spr_series.get(month, ""))
                for month in all_months
            ],
        ],
    ]

    # Authenticate to Google Sheets with the service account.
    credentials = service_account.Credentials.from_service_account_file(
        credentials_path,
        scopes=SCOPES,
    )
    sheets = build(
        "sheets",
        "v4",
        credentials=credentials,
        cache_discovery=False,
    )

    # Create either target tab if it does not already exist.
    spreadsheet = sheets.spreadsheets().get(
        spreadsheetId=SPREADSHEET_ID,
        fields="sheets.properties.title",
    ).execute(num_retries=5)

    existing_tabs = {
        item["properties"]["title"]
        for item in spreadsheet.get("sheets", [])
    }

    tabs_to_create = [
        tab_name
        for tab_name in ("oecd_inventories", "US_spr")
        if tab_name not in existing_tabs
    ]

    if tabs_to_create:
        sheets.spreadsheets().batchUpdate(
            spreadsheetId=SPREADSHEET_ID,
            body={
                "requests": [
                    {"addSheet": {"properties": {"title": tab_name}}}
                    for tab_name in tabs_to_create
                ]
            },
        ).execute(num_retries=5)

    def replace_tab_values(tab_name, values):
        # Clear cell values in this tab only; other tabs and formatting are preserved.
        sheets.spreadsheets().values().clear(
            spreadsheetId=SPREADSHEET_ID,
            range=f"'{tab_name}'!A:ZZ",
            body={},
        ).execute(num_retries=5)

        sheets.spreadsheets().values().update(
            spreadsheetId=SPREADSHEET_ID,
            range=f"'{tab_name}'!A1",
            valueInputOption="RAW",
            body={"values": values},
        ).execute(num_retries=5)

        print(f"Updated {tab_name}: {len(values) - 1} data rows.")

    replace_tab_values("oecd_inventories", inventory_values)
    replace_tab_values("US_spr", spr_values)

    print(
        "Done. PASC_OECD_T3 and PASC_US are in oecd_inventories; "
        "COSQ_DRAW is in US_spr."
    )


if __name__ == "__main__":
    run_eia_stocks()