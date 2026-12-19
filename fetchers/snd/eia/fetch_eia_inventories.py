import os
import time

import pandas as pd
import requests
from dotenv import load_dotenv
from google.oauth2 import service_account
from googleapiclient.discovery import build

from utils.paths import get_data_root, get_project_root
from utils.savers import save_guarded_parquet
from utils.google_sheets import get_sheet_id


SPREADSHEET_ID_ENV = "CMR_SND_SHEET_ID"

START_PERIOD = "2024-01"
# Rolling: the monthly release covers data up to last month.
END_PERIOD = str(pd.Timestamp.today().to_period("M") - 1)

SERIES = {
    "PASC_OECD_T3": "OECD",
    "PASC_US": "United States",
    "COSQ_DRAW": "US SPR draw",
}

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


def run_eia_stocks():
    """Pull EIA inventory and US SPR data to Parquet and Google Sheets."""

    project_root = get_project_root()
    data_root = get_data_root()
    load_dotenv(project_root / ".env")
    spreadsheet_id = get_sheet_id(SPREADSHEET_ID_ENV)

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

    # Prepare the Google Sheets inventory table.
    # Inventory levels remain in the unit returned by EIA.
    inventory_values = [
        ["name", "series_id", "unit", *month_headers]
    ]

    for series_id in ("PASC_OECD_T3", "PASC_US"):
        series = observations[series_id]
        values = [sheet_value(series.get(month, "")) for month in all_months]
        inventory_values.append(
            [SERIES[series_id], series_id, units[series_id], *values]
        )

    # Prepare the existing US_spr layout.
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

    # --------------------------------------------------------
    # Save local Parquet files
    # --------------------------------------------------------

    def make_long_table(series_ids):
        frames = []

        for series_id in series_ids:
            series_frame = (
                observations[series_id]
                .rename("value")
                .rename_axis("period")
                .reset_index()
            )

            series_frame["valuedate"] = (
                pd.to_datetime(
                    series_frame["period"],
                    format="%Y-%m",
                )
                .dt.to_period("M")
                .dt.to_timestamp()
            )
            series_frame["name"] = SERIES[series_id]
            series_frame["series_id"] = series_id
            series_frame["unit"] = units[series_id]

            frames.append(
                series_frame[
                    ["valuedate", "name", "series_id", "unit", "value"]
                ]
            )

        result = pd.concat(frames, ignore_index=True)
        result = result.sort_values(
            ["valuedate", "series_id"],
            kind="stable",
        )
        return result.set_index("valuedate")

    eia_root = data_root / "eia"

    inventory_table = make_long_table(["PASC_OECD_T3", "PASC_US"])
    inventory_table.insert(
        0,
        "product",
        "total petroleum and other liquids",
    )

    commercial_inventories_path = (
        eia_root / "monthly" / "commercial_inventories.parquet"
    )
    commercial_inventories_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    status = save_guarded_parquet(inventory_table, commercial_inventories_path)
    print(f"Commercial inventories parquet {status}: {commercial_inventories_path}")

    spr_table = make_long_table(["COSQ_DRAW"])
    spr_table.insert(0, "product", "crude oil")

    spr_path = eia_root / "monthly" / "crude_oil_us_spr_release.parquet"
    spr_path.parent.mkdir(parents=True, exist_ok=True)
    status = save_guarded_parquet(spr_table, spr_path)

    print(f"SPR parquet {status}: {spr_path}")
    # --------------------------------------------------------
    # Authenticate to Google Sheets with the service account
    # --------------------------------------------------------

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
        spreadsheetId=spreadsheet_id,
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
            spreadsheetId=spreadsheet_id,
            body={
                "requests": [
                    {"addSheet": {"properties": {"title": tab_name}}}
                    for tab_name in tabs_to_create
                ]
            },
        ).execute(num_retries=5)

    def replace_tab_values(tab_name, values):
        # Clear this tab's cell values only; other tabs and formatting are preserved.
        sheets.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id,
            range=f"'{tab_name}'!A:ZZ",
            body={},
        ).execute(num_retries=5)

        sheets.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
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