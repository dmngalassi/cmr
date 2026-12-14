from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json
import os
import re
import time

import pandas as pd
import yaml
from google.oauth2 import service_account
from googleapiclient.discovery import build

from utils.google_sheets import get_sheet_id


def run_jodi_closing_stocks():
    """Pull JODI primary closing stocks and write them to Google Sheets."""
    print("Starting JODI closing-stocks fetch...")
    print("-------------------------------------------------")

    api = "https://www.jodidata.org/api"
    unit = "KBBL"
    date_from = "2024-01"
    page_size = 100_000
    spreadsheet_id = get_sheet_id("CMR_SND_SHEET_ID")
    sheet_name = "jodi_inventories"
    products = {
        "CRUDEOIL": "Crude Oil",
        "TOTCRUDE": "Total",
    }
    flow = "CLOSTLV"
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    oecd_country_codes = {
        "AU", "AT", "BE", "CA", "CL", "CO", "CR", "CZ", "DK", "EE",
        "FI", "FR", "DE", "GR", "HU", "IS", "IE", "IL", "IT", "JP",
        "KR", "LV", "LT", "LU", "MX", "NL", "NZ", "NO", "PL", "PT",
        "SK", "SI", "ES", "SE", "CH", "TR", "GB", "US",
    }

    script_path = Path(__file__).resolve()
    project_root = next(
        (
            parent
            for parent in script_path.parents
            if (parent / "config" / "jodi.yaml").is_file()
            or (parent / "jodi.yaml").is_file()
        ),
        None,
    )
    if project_root is None:
        raise FileNotFoundError(
            "Could not locate jodi.yaml in a parent folder's config/ directory "
            f"or project root (searched above {script_path})."
        )

    config_path = project_root / "config" / "jodi.yaml"
    if not config_path.is_file():
        config_path = project_root / "jodi.yaml"

    env_path = project_root / ".env"
    service_account_path = project_root / "google_service_account.json"

    def read_env_file(path):
        values = {}
        if not path.is_file():
            return values

        for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            line = re.sub(r"^export\s+", "", line)
            match = re.match(r"^(JODI_EMAIL|JODI_PASSWORD)\s*=\s*(.*)$", line)
            if not match:
                continue
            value = match.group(2).strip()
            if (
                len(value) >= 2
                and value[0] == value[-1]
                and value[0] in ("'", '"')
            ):
                value = value[1:-1]
            values[match.group(1)] = value
        return values

    def get_jodi_credentials():
        file_values = read_env_file(env_path)
        email = os.environ.get("JODI_EMAIL") or file_values.get("JODI_EMAIL")
        password = os.environ.get("JODI_PASSWORD") or file_values.get(
            "JODI_PASSWORD"
        )
        if not email or not password:
            raise RuntimeError(
                "JODI credentials not found. Set JODI_EMAIL and JODI_PASSWORD "
                "in the process environment or project .env file."
            )
        return email, password

    def load_country_names():
        with config_path.open("r", encoding="utf-8") as stream:
            config = yaml.safe_load(stream)
        if not isinstance(config, dict):
            raise ValueError(f"JODI config at {config_path} is empty or invalid.")

        flow_config = config.get("flows", {}).get(flow)
        if not flow_config:
            raise ValueError(f"JODI config does not define flow {flow}.")

        flow_tables = flow_config.get("table", [])
        if isinstance(flow_tables, str):
            flow_tables = [flow_tables]
        if "primary" not in flow_tables:
            raise ValueError(
                f"JODI flow {flow} is not configured for primary data."
            )

        for code in products:
            if code not in config.get("products", {}):
                raise ValueError(f"JODI config does not define product {code}.")

        country_names = config.get("countries", {})
        if not isinstance(country_names, dict):
            raise ValueError(
                "jodi.yaml 'countries' must map country codes to names."
            )
        return country_names

    def get_last_completed_month():
        today = datetime.now(timezone.utc).date()
        year, month = today.year, today.month - 1
        if month == 0:
            year -= 1
            month = 12
        return f"{year:04d}-{month:02d}"

    def get_jodi_token(email, password):
        body = urlencode(
            {"username": email, "password": password}
        ).encode("utf-8")
        request = Request(
            api + "/token",
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=60) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise RuntimeError(
                f"JODI authentication failed (HTTP {exc.code})."
            ) from exc
        except URLError as exc:
            raise RuntimeError(
                f"Could not reach the JODI API: {exc.reason}"
            ) from exc

        token = payload.get("token")
        if not token:
            raise RuntimeError(
                "JODI authentication response did not contain a token."
            )
        return token

    def request_json(url, token, email, password):
        for attempt in range(2):
            request = Request(
                url,
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json",
                },
            )
            try:
                with urlopen(request, timeout=120) as response:
                    return json.loads(response.read().decode("utf-8")), token
            except HTTPError as exc:
                if exc.code == 401 and attempt == 0:
                    token = get_jodi_token(email, password)
                    continue
                raise RuntimeError(
                    f"JODI data request failed (HTTP {exc.code})."
                ) from exc
            except URLError as exc:
                raise RuntimeError(
                    f"JODI data request failed: {exc.reason}"
                ) from exc
        raise RuntimeError(
            "JODI data request failed after renewing authentication."
        )

    def fetch_observations(email, password):
        date_to = get_last_completed_month()
        params = {
            "dateFrom": date_from,
            "dateTo": date_to,
            "products": ",".join(products),
            "flows": flow,
            "units": unit,
            "pageSize": str(page_size),
            "pageNumber": "1",
        }
        url = api + "/oildata?" + urlencode(params)
        token = get_jodi_token(email, password)
        observations = []

        while url:
            payload, token = request_json(url, token, email, password)
            observations.extend(payload.get("data", []))
            meta = payload.get("meta", {})
            url = meta.get("next") if meta.get("hasNext") else None
            if url:
                time.sleep(0.1)

        return observations, date_to

    def prepare_sheet_values(observations, country_names):
        if not observations:
            raise RuntimeError("JODI returned no closing-stock observations.")

        frame = pd.DataFrame(observations)
        required = {
            "country", "product", "flow", "unit", "date", "quantity"
        }
        missing = required - set(frame.columns)
        if missing:
            raise RuntimeError(
                f"JODI response is missing expected fields: {sorted(missing)}"
            )

        frame["unit"] = frame["unit"].astype(str).str.upper().str.strip()
        frame = frame.loc[
            (frame["unit"] == unit)
            & (frame["flow"] == flow)
            & frame["product"].isin(products)
        ].copy()
        if frame.empty:
            raise RuntimeError(f"JODI returned no observations in {unit}.")

        frame["country_code"] = frame["country"].astype(str).str.upper()
        unmapped_codes = sorted(
            set(frame["country_code"]) - set(country_names)
        )
        if unmapped_codes:
            raise RuntimeError(
                "JODI returned country codes missing from jodi.yaml: "
                f"{unmapped_codes}. Add their names before aggregating."
            )

        frame["country_name"] = frame["country_code"].map(country_names)
        frame["product_name"] = frame["product"].map(products)
        frame["date"] = frame["date"].astype(str)
        frame["quantity"] = pd.to_numeric(
            frame["quantity"],
            errors="coerce",
        )

        # Enforce Total >= Crude Oil for each country and month.
        country_month = frame.pivot_table(
            index=["country_code", "country_name", "date"],
            columns="product",
            values="quantity",
            aggfunc="last",
        )

        for product_code in products:
            if product_code not in country_month.columns:
                country_month[product_code] = float("nan")

        crude = country_month["CRUDEOIL"]
        total = country_month["TOTCRUDE"]
        replace_total = crude.notna() & (
            total.isna() | total.eq(0) | total.lt(crude)
        )
        filled_total_count = int(replace_total.sum())
        country_month.loc[replace_total, "TOTCRUDE"] = crude.loc[replace_total]

        country_month.columns.name = "product"
        frame = (
            country_month[["CRUDEOIL", "TOTCRUDE"]]
            .stack()
            .rename("quantity")
            .reset_index()
        )
        frame["product_name"] = frame["product"].map(products)

        frame["group"] = frame["country_code"].map(
            lambda code: "OECD" if code in oecd_country_codes else "nonOECD"
        )
        
        product_names = {
            "CRUDEOIL": "crude oil",
            "TOTCRUDE": "total oil",
        }

        country_table = frame[
            ["date", "country_name", "product", "quantity"]
        ].rename(
            columns={
                "date": "valuedate",
                "country_name": "name",
                "quantity": "value",
            }
        )
        country_table["product"] = country_table["product"].map(product_names)
        country_table["unit"] = "kbbl"

        aggregate_table = (
            frame.groupby(["group", "product", "date"])["quantity"]
            .agg(lambda values: values.sum(min_count=1))
            .rename("value")
            .reset_index()
            .rename(columns={"group": "name", "date": "valuedate"})
        )
        aggregate_table["product"] = aggregate_table["product"].map(
            product_names
        )
        aggregate_table["unit"] = "kbbl"

        local_table = pd.concat(
            [country_table, aggregate_table],
            ignore_index=True,
        )
        local_table["valuedate"] = (
            pd.to_datetime(local_table["valuedate"], format="%Y-%m")
            .dt.to_period("M")
            .dt.to_timestamp()
        )

        if local_table.duplicated(["valuedate", "name", "product"]).any():
            raise ValueError(
                "Duplicate JODI inventory month/name/product observations."
            )

        local_table = local_table.sort_values(
            ["valuedate", "name", "product"],
            kind="stable",
        ).set_index("valuedate")

        last_month = max(frame["date"])
        months = [
            period.strftime("%Y-%m")
            for period in pd.period_range(date_from, last_month, freq="M")
        ]
        month_headers = [
            pd.to_datetime(month, format="%Y-%m").strftime("%b %y")
            for month in months
        ]

        pivot = frame.pivot_table(
            index=["country_name", "product_name"],
            columns="date",
            values="quantity",
            aggfunc="last",
        )
        observed_pairs = pd.MultiIndex.from_frame(
            frame[["country_name", "product_name"]].drop_duplicates()
        )
        pivot = pivot.reindex(index=observed_pairs, columns=months)
        pivot.index.names = ["country_name", "product"]

        aggregate_pivot = (
            frame.groupby(["group", "product_name", "date"])["quantity"]
            .agg(lambda values: values.sum(min_count=1))
            .unstack("date")
        )
        aggregate_pairs = pd.MultiIndex.from_product(
            [["OECD", "nonOECD"], ["Total", "Crude Oil"]],
            names=["group", "product"],
        )
        aggregate_pivot = aggregate_pivot.reindex(
            index=aggregate_pairs,
            columns=months,
        )

        values = [["country_name", "product", "unit", *month_headers]]
        for (country_name, product_name), row in pivot.iterrows():
            values.append(
                [
                    country_name,
                    product_name,
                    "kbbl",
                    *[
                        "" if pd.isna(value) else float(value)
                        for value in row
                    ],
                ]
            )

        for (group_name, product_name), row in aggregate_pivot.iterrows():
            values.append(
                [
                    group_name,
                    product_name,
                    "kbbl",
                    *[
                        "" if pd.isna(value) else float(value)
                        for value in row
                    ],
                ]
            )

        return values, months, filled_total_count, local_table

    def get_sheets_service():
        if not service_account_path.is_file():
            raise FileNotFoundError(
                "Google service account key not found: "
                f"{service_account_path}"
            )

        credentials = service_account.Credentials.from_service_account_file(
            service_account_path,
            scopes=scopes,
        )
        return build(
            "sheets",
            "v4",
            credentials=credentials,
            cache_discovery=False,
        )

    def column_letter(column_number):
        letters = ""
        while column_number:
            column_number, remainder = divmod(column_number - 1, 26)
            letters = chr(65 + remainder) + letters
        return letters

    def write_sheet(values):
        sheets = get_sheets_service()
        spreadsheet = sheets.spreadsheets().get(
            spreadsheetId=spreadsheet_id,
            fields=(
                "sheets.properties("
                "sheetId,title,gridProperties(rowCount,columnCount))"
            ),
        ).execute()

        sheet = next(
            (
                item["properties"]
                for item in spreadsheet.get("sheets", [])
                if item["properties"]["title"] == sheet_name
            ),
            None,
        )

        required_rows = len(values)
        required_columns = max(len(row) for row in values)

        if sheet is None:
            result = sheets.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={
                    "requests": [
                        {
                            "addSheet": {
                                "properties": {
                                    "title": sheet_name,
                                    "gridProperties": {
                                        "rowCount": max(1000, required_rows),
                                        "columnCount": max(
                                            26,
                                            required_columns,
                                        ),
                                    },
                                }
                            }
                        }
                    ]
                },
            ).execute()
            sheet_id = result["replies"][0]["addSheet"]["properties"][
                "sheetId"
            ]
            row_count = max(1000, required_rows)
            column_count = max(26, required_columns)
        else:
            sheet_id = sheet["sheetId"]
            grid = sheet.get("gridProperties", {})
            row_count = max(grid.get("rowCount", 1000), required_rows)
            column_count = max(
                grid.get("columnCount", 26),
                required_columns,
            )
            sheets.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={
                    "requests": [
                        {
                            "updateSheetProperties": {
                                "properties": {
                                    "sheetId": sheet_id,
                                    "gridProperties": {
                                        "rowCount": row_count,
                                        "columnCount": column_count,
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
            ).execute()

        # Clear values in this tab only; formatting and other tabs remain.
        clear_range = (
            f"'{sheet_name}'!A1:"
            f"{column_letter(column_count)}{row_count}"
        )
        sheets.spreadsheets().values().clear(
            spreadsheetId=spreadsheet_id,
            range=clear_range,
            body={},
        ).execute()
        sheets.spreadsheets().values().update(
            spreadsheetId=spreadsheet_id,
            range=f"'{sheet_name}'!A1",
            valueInputOption="RAW",
            body={"values": values},
        ).execute()

    print("Pull JODI primary closing stocks...")
    country_names = load_country_names()
    email, password = get_jodi_credentials()
    observations, date_to = fetch_observations(email, password)

    print("Prepare country/product-by-month table...")
    values, months, filled_total_count, local_table = prepare_sheet_values(
        observations,
        country_names,
    )
    write_sheet(values)

    print("-------------------------------------------------")
    print(
        f"Wrote {len(values) - 1:,} country/product rows to '{sheet_name}' "
        f"for {months[0]} through {months[-1]} "
        f"({unit}; API queried through {date_to})."
    )
    print(
        "Total-stock values raised to crude stocks when missing, zero, or "
        f"lower: {filled_total_count:,}."
    )
    print("Missing country-month observations remain blank, not zero.")
    print("JODI closing-stocks fetch completed.")

    return {
        "sheet": sheet_name,
        "first_month": months[0],
        "last_month": months[-1],
        "row_count": len(values) - 1,
        "observation_count": len(observations),
        "filled_total_count": filled_total_count,
        "unit": unit,
    }


if __name__ == "__main__":
    run_jodi_closing_stocks()