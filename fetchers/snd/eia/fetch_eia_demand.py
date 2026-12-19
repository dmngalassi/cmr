import os
import time

import httplib2
import pandas as pd
import requests
from dotenv import load_dotenv
from google.oauth2 import service_account
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build

from utils.paths import get_data_root, get_project_root
from utils.savers import save_guarded_parquet
from utils.google_sheets import get_sheet_id


def run_eia_demand():
    # --------------------------------------------------------
    # Settings
    # --------------------------------------------------------

    start_period = "2024-01"
    # Rolling: the monthly release covers data up to last month.
    end_period = str(pd.Timestamp.today().to_period("M") - 1)

    spreadsheet_id = get_sheet_id("CMR_SND_SHEET_ID")
    tab_name = "oil_demand"

    series_names = {
        "PATC_WORLD": "World",
        "PATC_OECD": "OECD",
        "PATC_NON_OECD": "non-OECD",
        "PATC_R01": "North America",
        "PATC_CA": "Canada",
        "PATC_MX": "Mexico",
        "PATC_US": "United States",
        "PATC_R02": "Central and South America",
        "PATC_BR": "Brazil",
        "PATC_R03": "Europe",
        "PATC_R04": "Eurasia",
        "PATC_RS": "Russia",
        "PATC_R05": "Middle East",
        "PATC_R06": "Africa",
        "PATC_R07": "Asia and Oceania",
        "PATC_CH": "China",
        "PATC_IN": "India",
        "PATC_JA": "Japan",
    }
    series_ids = list(series_names)

    # --------------------------------------------------------
    # Load EIA API key
    # --------------------------------------------------------

    project_root = get_project_root()
    load_dotenv(project_root / ".env")

    api_key = os.getenv("EIA_API_KEY")
    if not api_key:
        raise ValueError("EIA_API_KEY was not found in the project .env file.")

    # --------------------------------------------------------
    # Pull the series in small batches with retries
    # --------------------------------------------------------

    all_rows = []
    batch_size = 3

    for start in range(0, len(series_ids), batch_size):
        batch = series_ids[start : start + batch_size]
        print(f"Pulling {batch}...")

        params = [
            ("api_key", api_key),
            ("frequency", "monthly"),
            ("data[]", "value"),
            ("start", start_period),
            ("end", end_period),
            ("sort[0][column]", "period"),
            ("sort[0][direction]", "asc"),
            ("offset", 0),
            ("length", 5000),
        ]
        params.extend(
            ("facets[seriesId][]", series_id)
            for series_id in batch
        )

        for attempt in range(1, 4):
            try:
                response = requests.get(
                    "https://api.eia.gov/v2/steo/data/",
                    params=params,
                    timeout=(15, 120),
                )
                response.raise_for_status()
                payload = response.json()

                if payload.get("error"):
                    raise RuntimeError(payload["error"])

                rows = payload.get("response", {}).get("data", [])
                if not rows:
                    raise ValueError(
                        f"The API returned no observations for {batch}."
                    )

                all_rows.extend(rows)
                print(f"  Received {len(rows)} rows.")
                break

            except (
                requests.RequestException,
                RuntimeError,
                ValueError,
            ) as exc:
                if attempt == 3:
                    raise RuntimeError(
                        f"Failed to pull {batch} after 3 attempts: {exc}"
                    ) from exc

                wait_seconds = attempt * 5
                print(
                    f"  Attempt {attempt} failed ({exc}); "
                    f"retrying in {wait_seconds}s."
                )
                time.sleep(wait_seconds)

        time.sleep(1)

    # --------------------------------------------------------
    # Prepare the demand table
    # --------------------------------------------------------

    demand_df = pd.DataFrame(all_rows)
    demand_df["seriesId"] = demand_df["seriesId"].str.upper()

    returned_series = set(demand_df["seriesId"].dropna().unique())
    missing_series = sorted(set(series_ids) - returned_series)
    if missing_series:
        raise ValueError(f"No observations returned for: {missing_series}")

    demand_df["country_name"] = demand_df["seriesId"].map(series_names)
    demand_df["period"] = pd.to_datetime(
        demand_df["period"],
        format="%Y-%m",
        errors="coerce",
    )
    demand_df["value"] = pd.to_numeric(
        demand_df["value"],
        errors="coerce",
    )

    # STEO PATC values are in million barrels per day.
    # Convert to thousand barrels per day (kbd), matching production.
    demand_df["value"] *= 1000

    duplicates = demand_df.duplicated(
        ["country_name", "period"],
        keep=False,
    )
    if duplicates.any():
        raise ValueError(
            "Duplicate series/month observations found. "
            "Inspect the pulled demand data before pivoting."
        )

    # Save the pulled demand observations in long format.
    demand_local = demand_df[
    ["period", "country_name", "seriesId", "value"]
    ].rename(
        columns={
            "period": "valuedate",
            "country_name": "name",
            "seriesId": "series_id",
        }
    )

    demand_local["product"] = "total petroleum and other liquids"
    demand_local["uom"] = "kbd"

    demand_local = demand_local[
        ["valuedate", "name", "series_id", "product", "value", "uom"]
    ].sort_values(
        ["valuedate", "name"],
        kind="stable",
    ).set_index("valuedate")

    demand_path = get_data_root() / "eia" / "monthly" / "demand.parquet"
    demand_path.parent.mkdir(parents=True, exist_ok=True)
    # Refuses to replace the stored file with an older or much shorter download.
    status = save_guarded_parquet(demand_local, demand_path)

    print(f"Demand parquet {status}: {len(demand_local):,} observations at {demand_path}.")

    demand_table = demand_df.pivot(
        index="country_name",
        columns="period",
        values="value",
    ).sort_index()

    demand_table.columns = demand_table.columns.strftime("%b %y")
    demand_table = demand_table.reset_index()
    demand_table = demand_table.astype(object).where(
        pd.notna(demand_table),
        "",
    )

    demand_values = [
        demand_table.columns.tolist(),
        *demand_table.values.tolist(),
    ]
    demand_values = [
        [
            value.item() if hasattr(value, "item") else value
            for value in row
        ]
        for row in demand_values
    ]

    print(
        f"Prepared {len(demand_table)} demand rows through "
        f"{demand_df['period'].max():%b %Y}."
    )

    # --------------------------------------------------------
    # Authenticate to Google Sheets with the service account
    # --------------------------------------------------------

    credentials_path = project_root / "google_service_account.json"
    if not credentials_path.exists():
        raise FileNotFoundError(
            f"Service account key not found: {credentials_path}"
        )

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = service_account.Credentials.from_service_account_file(
        credentials_path,
        scopes=scopes,
    )

    sheets_service = build(
        "sheets",
        "v4",
        http=AuthorizedHttp(
            creds,
            http=httplib2.Http(timeout=180),
        ),
        cache_discovery=False,
    )

    # --------------------------------------------------------
    # Create oil_demand tab if needed
    # --------------------------------------------------------

    metadata = sheets_service.spreadsheets().get(
        spreadsheetId=spreadsheet_id
    ).execute(num_retries=5)

    tab = next(
        (
            sheet
            for sheet in metadata["sheets"]
            if sheet["properties"]["title"] == tab_name
        ),
        None,
    )

    if tab is None:
        sheets_service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={
                "requests": [
                    {"addSheet": {"properties": {"title": tab_name}}}
                ]
            },
        ).execute(num_retries=5)

        metadata = sheets_service.spreadsheets().get(
            spreadsheetId=spreadsheet_id
        ).execute(num_retries=5)

        tab = next(
            sheet
            for sheet in metadata["sheets"]
            if sheet["properties"]["title"] == tab_name
        )

    # Expand the tab to fit the table.
    grid = tab["properties"]["gridProperties"]
    required_rows = len(demand_values)
    required_columns = max(len(row) for row in demand_values)

    sheets_service.spreadsheets().batchUpdate(
        spreadsheetId=spreadsheet_id,
        body={
            "requests": [
                {
                    "updateSheetProperties": {
                        "properties": {
                            "sheetId": tab["properties"]["sheetId"],
                            "gridProperties": {
                                "rowCount": max(
                                    grid["rowCount"],
                                    required_rows,
                                ),
                                "columnCount": max(
                                    grid["columnCount"],
                                    required_columns,
                                ),
                            },
                        },
                        "fields": (
                            "gridProperties.rowCount,"
                            "gridProperties.columnCount"
                        ),
                    }
                }
            ]
        },
    ).execute(num_retries=5)

    # --------------------------------------------------------
    # Clear and write the oil_demand tab
    # --------------------------------------------------------

    sheets_service.spreadsheets().values().clear(
        spreadsheetId=spreadsheet_id,
        range=f"'{tab_name}'!A:ZZ",
    ).execute(num_retries=5)

    sheets_service.spreadsheets().values().update(
        spreadsheetId=spreadsheet_id,
        range=f"'{tab_name}'!A1",
        valueInputOption="RAW",
        body={"values": demand_values},
    ).execute(num_retries=5)

    print(
        f"Done. Wrote {len(demand_table)} demand rows "
        f"to the {tab_name} tab."
    )


if __name__ == "__main__":
    run_eia_demand()