import os
import time
from pathlib import Path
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


def run_eia_production(force_save: bool = False):
    """CSV history up to its last month, then STEO only up to last month (no forecasts).

    force_save: skip the stale-data guard once (e.g. after trimming old forecast months).
    """
    # --------------------------------------------------------
    # Settings
    # --------------------------------------------------------

    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    spreadsheet_id = get_sheet_id("CMR_SND_SHEET_ID")

    country_tab = "oil_production_by_country"
    group_tab = "oil_production_aggregate"
    steo_tab = "total_oil_production_STEO"

    # --------------------------------------------------------
    # Load CSV and determine the last available total-liquids
    # production month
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

    production_activity = (
        data["activity"].astype("string").str.strip().str.lower()
        == "production"
    )
    total_liquids_product = (
        data["product"].astype("string").str.strip().str.lower()
        == "total petroleum and other liquids"
    )

    total_liquids_csv_dates = data.loc[
        production_activity & total_liquids_product,
        "date",
    ].dropna()

    if total_liquids_csv_dates.empty:
        raise ValueError(
            "No production rows found for 'total petroleum and other liquids' "
            "in petroleum_monthly.csv."
        )

    last_csv_month = total_liquids_csv_dates.dt.to_period("M").max()
    steo_start_period = str(last_csv_month)
    # STEO only fills the gap up to last month: never keep forecast months.
    steo_end_month = pd.Timestamp.today().to_period("M") - 1

    print(
        "Last CSV month for total petroleum and other liquids: "
        f"{last_csv_month.strftime('%b %Y')}"
    )
    print(
        "STEO pull starts in that same month for an overlap comparison: "
        f"{steo_start_period}"
    )

    # --------------------------------------------------------
    # Prepare International CSV production data
    # --------------------------------------------------------

    prod_df = data.loc[
        (data["date"] >= pd.Timestamp("2024-01-01"))
        & production_activity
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

    # EIA International CSV MBPD values are already thousand barrels per day.
    # Relabel for consistency; do not multiply values by 1,000.
    prod_df["uom"] = prod_df["uom"].replace({"MBPD": "kbd"})

    # --------------------------------------------------------
    # Define groups for the International CSV aggregates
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
    # Pivot International CSV country/product/month data
    # --------------------------------------------------------

    duplicates = prod_df.duplicated(
        ["country_name", "product", "date"],
        keep=False,
    )
    if duplicates.any():
        raise ValueError(
            "Duplicate country/product/month observations found in the CSV. "
            "Inspect prod_df.loc[duplicates] before continuing."
        )

    available_countries = set(prod_df["country_name"].dropna().unique())

    for group_name, members in [
        ("OPEC", opec),
        ("OPECextra", opec_extra),
    ]:
        missing = sorted(set(members) - available_countries)
        if missing:
            print(f"{group_name} countries absent from the CSV: {missing}")

    if "World" not in available_countries:
        raise ValueError(
            "No 'World' rows found in the CSV; cannot calculate nonOPEC."
        )

    country_table = prod_df.pivot(
        index=["country_name", "product"],
        columns="date",
        values="value",
    ).sort_index()

    # Drop countries whose reported product/month values are all zero.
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

    print(f"Dropped {len(countries_to_drop)} all-zero CSV countries.")

    # --------------------------------------------------------
    # Calculate International CSV aggregates
    # --------------------------------------------------------

    def sum_csv_members(members):
        rows = country_table[
            country_table.index.get_level_values("country_name").isin(members)
        ]
        return rows.groupby(level="product").sum(min_count=1)

    opec_csv = sum_csv_members(opec)
    opec_plus_csv = sum_csv_members(opec_plus)

    world_csv = country_table.xs("World", level="country_name")
    world_csv = world_csv.groupby(level="product").sum(min_count=1)

    nonopec_csv = world_csv.subtract(opec_csv, fill_value=0)

    csv_group_parts = []
    for group_name, group_data in [
        ("OPEC", opec_csv),
        ("nonOPEC", nonopec_csv),
        ("OPEC+", opec_plus_csv),
    ]:
        part = group_data.copy()
        part.index = pd.MultiIndex.from_arrays(
            [[group_name] * len(part), part.index],
            names=["group", "product"],
        )
        csv_group_parts.append(part)

    csv_groups_table = pd.concat(csv_group_parts).sort_index()

    # --------------------------------------------------------
    # Define STEO PAPR series
    # --------------------------------------------------------

    country_code_names = {
        "CA": "Canada",
        "MX": "Mexico",
        "US": "United States",
        "AR": "Argentina",
        "BR": "Brazil",
        "CO": "Colombia",
        "GY": "Guyana",
        "NO": "Norway",
        "UK": "United Kingdom",
        "AJ": "Azerbaijan",
        "KZ": "Kazakhstan",
        "RS": "Russia",
        "MU": "Oman",
        "QA": "Qatar",
        "TC": "United Arab Emirates",
        "AO": "Angola",
        "EG": "Egypt",
        "CH": "China",
        "IN": "India",
        "ID": "Indonesia",
        "MY": "Malaysia",
        "AG": "Algeria",
        "CF": "Congo-Brazzaville",
        "EK": "Equatorial Guinea",
        "GB": "Gabon",
        "IR": "Iran",
        "IZ": "Iraq",
        "KU": "Kuwait",
        "LY": "Libya",
        "NI": "Nigeria",
        "SA": "Saudi Arabia",
        "VE": "Venezuela",
        "BA": "Bahrain",
        "BX": "Brunei",
        "OD": "South Sudan",
        "SU": "Sudan",
    }

    requested_country_codes = [
        "CA", "MX", "US", "AR", "BR", "CO", "GY", "NO", "UK",
        "AJ", "KZ", "RS", "MU", "QA", "TC", "AO", "EG", "CH",
        "IN", "ID", "MY", "AG", "CF", "EK", "GB", "IR", "IZ",
        "KU", "LY", "NI", "SA", "VE", "AJ", "BA", "BX", "KZ",
        "MY", "MX", "MU", "RS", "OD", "SU",
    ]

    # Deduplicate while preserving the requested order.
    country_codes = list(dict.fromkeys(requested_country_codes))

    country_series_names = {
        f"PAPR_{code}": country_code_names[code]
        for code in country_codes
    }

    region_series_names = {
        "T3B_PAPR_R01": "North America",
        "T3B_PAPR_R02": "LATAM",
        "T3B_PAPR_R03": "Europe",
        "T3B_PAPR_R04": "Eurasia",
        "T3B_PAPR_R05": "Middle East",
        "T3B_PAPR_R06": "Africa",
        "T3B_PAPR_R07": "Asia",
    }

    aggregate_series_names = {
        "PAPR_NONOPEC": "nonOPEC",
        "PAPR_OPEC": "OPEC",
    }

    series_names = {
        **country_series_names,
        **region_series_names,
        **aggregate_series_names,
    }
    series_ids = list(series_names)

    # --------------------------------------------------------
    # Load API key and pull STEO series in batches
    # --------------------------------------------------------

    project_root = get_project_root()
    load_dotenv(project_root / ".env")

    api_key = os.getenv("EIA_API_KEY")
    if not api_key:
        raise ValueError("EIA_API_KEY was not found in the project .env file.")

    all_steo_rows = []
    batch_size = 3

    for start in range(0, len(series_ids), batch_size):
        batch = series_ids[start : start + batch_size]
        print(f"Pulling STEO series: {batch}")

        params = [
            ("api_key", api_key),
            ("frequency", "monthly"),
            ("data[]", "value"),
            ("start", steo_start_period),
            ("end", str(steo_end_month)),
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
                        f"No STEO observations returned for {batch}."
                    )

                all_steo_rows.extend(rows)
                print(f"  Received {len(rows)} rows.")
                break

            except (
                requests.RequestException,
                RuntimeError,
                ValueError,
            ) as exc:
                if attempt == 3:
                    raise RuntimeError(
                        f"Failed to pull STEO batch {batch}: {exc}"
                    ) from exc

                wait_seconds = attempt * 5
                print(
                    f"  Attempt {attempt} failed ({exc}); "
                    f"retrying in {wait_seconds}s."
                )
                time.sleep(wait_seconds)

        time.sleep(1)

    steo_df = pd.DataFrame(all_steo_rows)
    if steo_df.empty:
        raise ValueError("The STEO API returned no observations.")

    steo_df["seriesId"] = steo_df["seriesId"].astype(str).str.upper()
    steo_df["period"] = pd.to_datetime(
        steo_df["period"],
        format="%Y-%m",
        errors="coerce",
    )
    steo_df["value"] = pd.to_numeric(
        steo_df["value"],
        errors="coerce",
    )

    steo_df = steo_df.dropna(subset=["period", "value"])
    steo_df = steo_df.loc[
        (steo_df["period"].dt.to_period("M") >= last_csv_month)
        & (steo_df["period"].dt.to_period("M") <= steo_end_month)
    ].copy()

    returned_series = set(steo_df["seriesId"].unique())
    missing_series = sorted(set(series_ids) - returned_series)
    if missing_series:
        raise ValueError(
            "No STEO observations were returned for these requested series: "
            f"{missing_series}"
        )

    duplicate_steo = steo_df.duplicated(
        ["seriesId", "period"],
        keep=False,
    )
    if duplicate_steo.any():
        raise ValueError(
            "Duplicate STEO series/month observations returned. "
            "Inspect steo_df.loc[duplicate_steo]."
        )

    # STEO PAPR values are million barrels per day. Convert to kbd.
    steo_df["value"] *= 1000

    last_steo_month = steo_df["period"].max().to_period("M")
    print(
        f"STEO data range: {last_csv_month.strftime('%b %Y')} to "
        f"{last_steo_month.strftime('%b %Y')} "
        "(latest period returned by the API)."
    )

    # --------------------------------------------------------
    # Calculate OPEC+ from the defined member-country series
    # --------------------------------------------------------

    opec_plus_codes = [
        "AG", "CF", "EK", "GB", "IR", "IZ", "KU", "LY", "NI", "SA", "VE",
        "AJ", "BA", "BX", "KZ", "MY", "MX", "MU", "RS", "OD", "SU",
    ]
    opec_plus_series = [f"PAPR_{code}" for code in opec_plus_codes]

    steo_wide = steo_df.pivot(
        index="seriesId",
        columns="period",
        values="value",
    ).sort_index(axis=1)

    missing_opec_plus_series = sorted(
        set(opec_plus_series) - set(steo_wide.index)
    )
    if missing_opec_plus_series:
        raise ValueError(
            "Cannot calculate OPEC+: member-country series are missing: "
            f"{missing_opec_plus_series}"
        )

    opec_plus_member_data = steo_wide.reindex(opec_plus_series)
    member_counts = opec_plus_member_data.notna().sum(axis=0)
    incomplete_months = member_counts[member_counts < len(opec_plus_series)]

    if not incomplete_months.empty:
        print(
            "OPEC+ will be blank for months with missing member data: "
            f"{[period.strftime('%b %Y') for period in incomplete_months.index]}"
        )

    opec_plus_values = opec_plus_member_data.sum(
        axis=0,
        min_count=len(opec_plus_series),
    )

    steo_wide.index = steo_wide.index.map(series_names)
    steo_wide.loc["OPEC+"] = opec_plus_values

    steo_row_order = (
        [country_series_names[series_id] for series_id in country_series_names]
        + list(region_series_names.values())
        + ["OPEC", "nonOPEC", "OPEC+"]
    )
    steo_wide = steo_wide.reindex(steo_row_order)

    # --------------------------------------------------------
    # Prepare and save the combined local production dataset
    # --------------------------------------------------------

    def wide_table_to_long(table, entity_column, source):
        """Convert an entity/product-by-month table to observation rows."""
        frame = table.copy()
        frame.columns.name = "valuedate"
        frame = frame.reset_index()

        long = frame.melt(
            id_vars=[entity_column, "product"],
            var_name="valuedate",
            value_name="value",
        )
        long["valuedate"] = (
            pd.to_datetime(long["valuedate"])
            .dt.to_period("M")
            .dt.to_timestamp()
        )
        long = long.rename(columns={entity_column: "country_group"})
        long["uom"] = "kbd"
        long["source"] = source
        return long[
            ["valuedate", "country_group", "product", "value", "uom", "source"]
        ]

    # Keep the International CSV through its last available total-oil month.
    csv_month_columns = [
        column
        for column in country_table.columns
        if column.to_period("M") <= last_csv_month
    ]
    csv_country_long = wide_table_to_long(
        country_table.loc[:, csv_month_columns],
        "country_name",
        "EIA International",
    )

    csv_group_month_columns = [
        column
        for column in csv_groups_table.columns
        if column.to_period("M") <= last_csv_month
    ]
    csv_group_long = wide_table_to_long(
        csv_groups_table.loc[:, csv_group_month_columns],
        "group",
        "EIA International",
    )

    # STEO starts with the CSV's last month for comparison. Exclude that
    # overlap from the combined file so each month/entity/product is unique.
    steo_local_wide = steo_wide.copy()
    steo_local_wide.index.name = "country_group"
    steo_local_wide.columns.name = "valuedate"
    steo_local = steo_local_wide.reset_index()

    steo_long = steo_local.melt(
        id_vars=["country_group"],
        var_name="valuedate",
        value_name="value",
    )
    steo_long["valuedate"] = (
        pd.to_datetime(steo_long["valuedate"])
        .dt.to_period("M")
        .dt.to_timestamp()
    )
    steo_long["product"] = "total petroleum and other liquids"
    steo_long["uom"] = "kbd"
    steo_long["source"] = "EIA STEO"
    steo_long = steo_long.loc[
        steo_long["valuedate"].dt.to_period("M") > last_csv_month
    ]

    production_long = pd.concat(
        [csv_country_long, csv_group_long, steo_long],
        ignore_index=True,
    )

    duplicate_keys = production_long.duplicated(
        ["valuedate", "country_group", "product"],
        keep=False,
    )
    if duplicate_keys.any():
        raise ValueError(
            "Duplicate month/country_group/product observations found in "
            "the combined production dataset."
        )

    production_long["value"] = pd.to_numeric(
        production_long["value"],
        errors="coerce",
    )
    production_long = production_long.sort_values(
        ["valuedate", "country_group", "product"],
        kind="stable",
    )
    production_long = production_long.set_index("valuedate")

    production_path = get_data_root() / "eia" / "monthly" / "production.parquet"
    production_path.parent.mkdir(parents=True, exist_ok=True)
    status = save_guarded_parquet(production_long, production_path, force=force_save)
    print(f"Production parquet {status}.")

    print(
        f"Saved {len(production_long):,} combined production observations "
        f"to {production_path}."
    )

    steo_wide.columns = pd.to_datetime(steo_wide.columns).strftime("%b %y")
    steo_wide.index.name = "name"

    steo_table = steo_wide.reset_index()
    steo_table.insert(
        1,
        "product",
        "total petroleum and other liquids",
    )

    # --------------------------------------------------------
    # Format tables for Google Sheets
    # --------------------------------------------------------

    def dataframe_to_values(frame):
        frame = frame.copy()
        frame = frame.astype(object).where(pd.notna(frame), "")
        values = [frame.columns.tolist(), *frame.values.tolist()]

        return [
            [
                value.item() if hasattr(value, "item") else value
                for value in row
            ]
            for row in values
        ]

    def indexed_table_to_values(table, first_index_name):
        frame = table.copy()
        frame.columns = pd.to_datetime(frame.columns).strftime("%b %y")
        frame.index = frame.index.set_names([first_index_name, "product"])
        frame = frame.reset_index()
        return dataframe_to_values(frame)

    country_values = indexed_table_to_values(country_table, "country_name")
    group_values = indexed_table_to_values(csv_groups_table, "group")
    steo_values = dataframe_to_values(steo_table)

    # --------------------------------------------------------
    # Authenticate to Google Sheets with the service account
    # --------------------------------------------------------

    credentials_path = project_root / "google_service_account.json"
    if not credentials_path.exists():
        raise FileNotFoundError(
            f"Google service account key not found: {credentials_path}"
        )

    credentials = service_account.Credentials.from_service_account_file(
        credentials_path,
        scopes=scopes,
    )

    sheets_service = build(
        "sheets",
        "v4",
        http=AuthorizedHttp(
            credentials,
            http=httplib2.Http(timeout=180),
        ),
        cache_discovery=False,
    )

    # --------------------------------------------------------
    # Rename legacy tabs and create any missing target tabs
    # --------------------------------------------------------

    tab_names = [country_tab, group_tab, steo_tab]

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

    add_requests = [
        {"addSheet": {"properties": {"title": title}}}
        for title in tab_names
        if title not in existing_titles
    ]

    if add_requests:
        sheets_service.spreadsheets().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"requests": add_requests},
        ).execute(num_retries=5)

    # --------------------------------------------------------
    # Expand tabs to fit each table
    # --------------------------------------------------------

    tables = {
        country_tab: country_values,
        group_tab: group_values,
        steo_tab: steo_values,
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
    # Clear and upload each target tab in batches
    # --------------------------------------------------------

    def execute_with_retries(request_factory, label, attempts=5):
        for attempt in range(1, attempts + 1):
            try:
                return request_factory().execute(num_retries=2)
            except Exception as exc:
                if attempt == attempts:
                    raise

                wait_seconds = min(2**attempt, 30)
                print(
                    f"{label} failed on attempt {attempt}/{attempts} "
                    f"({exc}); retrying in {wait_seconds}s."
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

        batch_size = 50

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
    write_sheet(steo_tab, steo_values)

    print(
        f"Done. CSV tabs: {country_tab} "
        f"({len(country_values) - 1:,} rows), {group_tab} "
        f"({len(group_values) - 1:,} rows). "
        f"STEO tab: {steo_tab} ({len(steo_values) - 1:,} rows), "
        f"from {last_csv_month.strftime('%b %Y')} through "
        f"{last_steo_month.strftime('%b %Y')}."
    )


if __name__ == "__main__":
    run_eia_production()