import time

import httplib2
import pandas as pd
from dotenv import load_dotenv
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.credentials import Credentials
from google_auth_httplib2 import AuthorizedHttp
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from utils.paths import get_data_root, get_project_root


def run_eia_production():
    # --------------------------------------------------------
    # Settings
    # --------------------------------------------------------

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    spreadsheet_id = "1cQ_4yhqwdVGr5W4PeI3pLleDtHPnE7JUMyb-6fwkYGY"

    country_tab = "oil_production_by_country"
    group_tab = "oil_production_aggregate"

    # --------------------------------------------------------
    # Load and prepare EIA production data
    # --------------------------------------------------------

    data = pd.read_csv(get_data_root() / "petroleum_monthly.csv")
    data.columns = data.columns.str.lower()

    data["date"] = pd.to_datetime(
        data["date"],
        format="%d-%b-%Y",
        errors="coerce",
    )
    data["datavalue_unrounded"] = pd.to_numeric(
        data["datavalue_unrounded"],
        errors="coerce",
    )

    prod_df = data.loc[
        (data["date"] >= pd.Timestamp("2024-01-01"))
        & (data["activity"].str.lower() == "production")
    ].copy()

    prod_df = prod_df.drop(
        columns=[
            "unit_description",
            "note",
            "frequency",
            "activity",
            "source_name",
        ],
        errors="ignore",
    )

    prod_df = prod_df.rename(
        columns={
            "fipscode": "country_code",
            "geography": "country_name",
            "unit": "uom",
            "datavalue_unrounded": "value",
        }
    )

    prod_df["uom"] = prod_df["uom"].replace({"MBPD": "kbd"})
    prod_df.loc[prod_df["uom"] == "kbd", "value"] *= 1000

    # --------------------------------------------------------
    # Define groups
    # --------------------------------------------------------

    opec = [
        "Algeria",
        "Congo-Brazzaville",
        "Equatorial Guinea",
        "Gabon",
        "Iran",
        "Iraq",
        "Kuwait",
        "Libya",
        "Nigeria",
        "Saudi Arabia",
        "Venezuela",
    ]

    opec_extra = [
        "Azerbaijan",
        "Bahrain",
        "Brunei",
        "Kazakhstan",
        "Malaysia",
        "Mexico",
        "Oman",
        "Russia",
        "South Sudan",
        "Sudan",
    ]

    opec_plus = opec + opec_extra

    # --------------------------------------------------------
    # Validate data and create country/product/month table
    # --------------------------------------------------------

    prod_df["date"] = pd.to_datetime(prod_df["date"], errors="coerce")

    duplicates = prod_df.duplicated(
        ["country_name", "product", "date"],
        keep=False,
    )

    if duplicates.any():
        raise ValueError(
            "Duplicate country/product/month observations found. "
            "Inspect prod_df.loc[duplicates] before continuing."
        )

    available_countries = set(prod_df["country_name"].dropna().unique())

    for group_name, members in [
        ("OPEC", opec),
        ("OPECextra", opec_extra),
    ]:
        missing = sorted(set(members) - available_countries)
        if missing:
            print(f"{group_name} countries not found in the data: {missing}")

    if "World" not in available_countries:
        raise ValueError(
            "No 'World' rows found, so nonOPEC cannot be calculated as World − OPEC."
        )

    country_table = prod_df.pivot(
        index=["country_name", "product"],
        columns="date",
        values="value",
    ).sort_index()

    # Drop countries that have reported values but are zero for all
    # products and months. Keep World for the nonOPEC calculation.
    observed = (
        country_table.notna()
        .groupby(level="country_name")
        .any()
        .any(axis=1)
    )

    all_zero = (
        country_table.fillna(0)
        .eq(0)
        .groupby(level="country_name")
        .all()
        .all(axis=1)
    )

    countries_to_drop = [
        country
        for country in all_zero[all_zero & observed].index
        if country != "World"
    ]

    country_table = country_table[
        ~country_table.index.get_level_values("country_name").isin(
            countries_to_drop
        )
    ]

    print(f"Dropped {len(countries_to_drop)} all-zero countries:")
    print(countries_to_drop)

    # --------------------------------------------------------
    # Calculate OPEC, nonOPEC, and OPEC+ by product and month
    # --------------------------------------------------------

    def sum_members(members):
        rows = country_table[
            country_table.index.get_level_values("country_name").isin(members)
        ]
        return rows.groupby(level="product").sum(min_count=1)

    opec_table = sum_members(opec)
    opec_plus_table = sum_members(opec_plus)

    world_table = country_table.xs("World", level="country_name")
    world_table = world_table.groupby(level="product").sum(min_count=1)

    nonopec_table = world_table.subtract(opec_table, fill_value=0)

    group_parts = []

    for group_name, group_data in [
        ("OPEC", opec_table),
        ("nonOPEC", nonopec_table),
        ("OPEC+", opec_plus_table),
    ]:
        part = group_data.copy()
        part.index = pd.MultiIndex.from_arrays(
            [[group_name] * len(part), part.index],
            names=["group", "product"],
        )
        group_parts.append(part)

    groups_table = pd.concat(group_parts).sort_index()

    # --------------------------------------------------------
    # Format tables for Google Sheets
    # --------------------------------------------------------

    def to_sheet_values(table, first_index_name):
        table = table.copy()
        table.columns = pd.to_datetime(table.columns).strftime("%b %y")
        table.index = table.index.set_names([first_index_name, "product"])
        table = table.reset_index()

        table = table.astype(object).where(pd.notna(table), "")
        values = [table.columns.tolist(), *table.values.tolist()]

        return [
            [
                value.item() if hasattr(value, "item") else value
                for value in row
            ]
            for row in values
        ]

    country_values = to_sheet_values(country_table, "country_name")
    group_values = to_sheet_values(groups_table, "group")

    # --------------------------------------------------------
    # Authenticate to Google Sheets
    # --------------------------------------------------------

    project_root = get_project_root()
    credentials_path = project_root / "Oauth_credentials.json"
    token_path = project_root / "Oauth_token.json"

    load_dotenv(project_root / ".env")

    creds = None
    if token_path.exists():
        creds = Credentials.from_authorized_user_file(token_path, scopes)

    if not creds or not creds.valid or not creds.has_scopes(scopes):
        if (
            creds
            and creds.expired
            and creds.refresh_token
            and creds.has_scopes(scopes)
        ):
            creds.refresh(GoogleAuthRequest())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                credentials_path,
                scopes,
            )
            creds = flow.run_local_server(port=0)

        token_path.write_text(creds.to_json(), encoding="utf-8")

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
    # Rename existing tabs and create the target tabs if needed
    # --------------------------------------------------------

    metadata = sheets_service.spreadsheets().get(
        spreadsheetId=spreadsheet_id
    ).execute(num_retries=5)

    existing_titles = {
        sheet["properties"]["title"]
        for sheet in metadata.get("sheets", [])
    }

    legacy_names = {
        "Sheet1": country_tab,
        "Groups": group_tab,
    }

    rename_requests = []
    for sheet in metadata.get("sheets", []):
        old_title = sheet["properties"]["title"]
        new_title = legacy_names.get(old_title)

        if new_title and new_title not in existing_titles:
            rename_requests.append(
                {
                    "updateSheetProperties": {
                        "properties": {
                            "sheetId": sheet["properties"]["sheetId"],
                            "title": new_title,
                        },
                        "fields": "title",
                    }
                }
            )

    if rename_requests:
        sheets_service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": rename_requests},
        ).execute(num_retries=5)

    metadata = sheets_service.spreadsheets().get(
        spreadsheetId=spreadsheet_id
    ).execute(num_retries=5)

    existing_titles = {
        sheet["properties"]["title"]
        for sheet in metadata.get("sheets", [])
    }

    add_requests = []
    for title in [country_tab, group_tab]:
        if title not in existing_titles:
            add_requests.append(
                {"addSheet": {"properties": {"title": title}}}
            )

    if add_requests:
        sheets_service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": add_requests},
        ).execute(num_retries=5)

    # --------------------------------------------------------
    # Expand tabs to fit the tables
    # --------------------------------------------------------

    tables = {
        country_tab: country_values,
        group_tab: group_values,
    }

    metadata = sheets_service.spreadsheets().get(
        spreadsheetId=spreadsheet_id
    ).execute(num_retries=5)

    resize_requests = []

    for sheet in metadata["sheets"]:
        title = sheet["properties"]["title"]
        if title not in tables:
            continue

        values = tables[title]
        grid = sheet["properties"]["gridProperties"]

        required_rows = len(values)
        required_columns = max(len(row) for row in values)

        resize_requests.append(
            {
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": sheet["properties"]["sheetId"],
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
        )

    if resize_requests:
        sheets_service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": resize_requests},
        ).execute(num_retries=5)

    # --------------------------------------------------------
    # Clear and upload both tabs in small batches
    # --------------------------------------------------------

    def execute_with_retries(request_factory, label, attempts=5):
        for attempt in range(1, attempts + 1):
            try:
                return request_factory().execute(num_retries=2)
            except Exception:
                if attempt == attempts:
                    raise

                wait_seconds = min(2**attempt, 30)
                print(
                    f"{label} failed on attempt {attempt}/{attempts}; "
                    f"retrying in {wait_seconds} seconds..."
                )
                time.sleep(wait_seconds)

    def write_sheet(tab_name, values):
        execute_with_retries(
            lambda: sheets_service.spreadsheets().values().clear(
                spreadsheetId=spreadsheet_id,
                range=f"'{tab_name}'!A:ZZ",
            ),
            f"Clearing {tab_name}",
        )

        batch_size = 25

        for start in range(0, len(values), batch_size):
            batch = values[start : start + batch_size]
            start_row = start + 1
            end_row = start_row + len(batch) - 1

            execute_with_retries(
                lambda: sheets_service.spreadsheets().values().update(
                    spreadsheetId=spreadsheet_id,
                    range=f"'{tab_name}'!A{start_row}",
                    valueInputOption="RAW",
                    body={"values": batch},
                ),
                f"Uploading {tab_name} rows {start_row}–{end_row}",
            )

            print(f"{tab_name}: uploaded through row {end_row}")
            time.sleep(0.5)

    write_sheet(country_tab, country_values)
    write_sheet(group_tab, group_values)

    print(
        f"Done. {country_tab}: {len(country_values) - 1:,} rows; "
        f"{group_tab}: {len(group_values) - 1:,} rows."
    )


if __name__ == "__main__":
    run_eia_production()