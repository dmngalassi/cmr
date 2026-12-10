from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import re
import time

import pandas as pd
import yaml
from googleapiclient.errors import HttpError
from utils.google_sheets import get_sheets_service


EIA_TABLE_1_XLSX = "https://ir.eia.gov/wpsr/psw01.2.xlsx"
OBSERVATION_COUNT = 260
RETRYABLE_HTTP_STATUS = {429, 500, 502, 503, 504}


def _find_project_root() -> Path:
    script_path = Path(__file__).resolve()
    for parent in script_path.parents:
        if (parent / "config" / "eia.yaml").is_file():
            return parent
    raise FileNotFoundError(
        f"Could not find config/eia.yaml above {script_path}."
    )


def _load_config(config_path: Path) -> dict:
    with config_path.open("r", encoding="utf-8") as stream:
        config = yaml.safe_load(stream)

    if not isinstance(config, dict):
        raise ValueError(f"EIA config is empty or invalid: {config_path}")

    series = config.get("weekly_data")
    if not isinstance(series, list) or not series:
        raise ValueError("config/eia.yaml must contain a non-empty weekly_data list.")

    required = {"original_series_name", "series_id", "name", "dataset", "balances"}
    for index, item in enumerate(series, start=1):
        missing = required - set(item or {})
        if missing:
            raise ValueError(
                f"weekly_data item {index} is missing config fields: "
                f"{sorted(missing)}"
            )
    return config


def _download_workbook(url: str, destination: Path, attempts: int = 4) -> None:
    request = Request(
        url,
        headers={
            "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "User-Agent": "CMR-oil-balance/1.0",
        },
    )

    for attempt in range(1, attempts + 1):
        try:
            with urlopen(request, timeout=90) as response:
                destination.write_bytes(response.read())
            if destination.stat().st_size < 10_000:
                raise ValueError(
                    "EIA workbook download is unexpectedly small; the response "
                    "may not be an Excel file."
                )
            return
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            if attempt == attempts:
                raise RuntimeError(
                    f"Could not download EIA Table 1 workbook from {url}: {exc}"
                ) from exc
            delay = 2**attempt
            print(f"EIA download attempt {attempt} failed; retrying in {delay}s.")
            time.sleep(delay)


def _normalise_text(value) -> str:
    if value is None or pd.isna(value):
        return ""
    text = str(value).lower().replace("u.s.", "us").replace("u.s", "us")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _parse_date(value):
    if value is None or pd.isna(value):
        return None

    parsed = None
    if isinstance(value, (pd.Timestamp, datetime, date)):
        parsed = pd.Timestamp(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        # Excel serial dates; exclude ordinary petroleum values that may also
        # be numeric but are nowhere near a modern Excel date serial.
        if 30_000 <= float(value) <= 70_000:
            parsed = pd.to_datetime(value, unit="D", origin="1899-12-30")
    elif isinstance(value, str):
        text = value.strip()
        if text:
            date_match = re.search(
                r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4})",
                text,
            )
            parsed = pd.to_datetime(
                date_match.group(1) if date_match else text,
                errors="coerce",
            )

    if parsed is None or pd.isna(parsed):
        return None
    parsed = pd.Timestamp(parsed).normalize()
    if parsed.year < 1990 or parsed.year > date.today().year + 1:
        return None
    return parsed


def _number(value):
    if value is None or pd.isna(value):
        return float("nan")
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if cleaned.lower() in {"", "-", "--", "—", ".", "na", "n/a"}:
            return float("nan")
        value = cleaned
    return pd.to_numeric(value, errors="coerce")


def _series_label_score(cell_value, item: dict) -> int:
    cell = _normalise_text(cell_value)
    if not cell:
        return 0

    candidates = [
        _normalise_text(item.get("series_id")),
        _normalise_text(item.get("original_series_name")),
        _normalise_text(item.get("name")),
    ]
    candidates = [candidate for candidate in candidates if candidate]

    if cell in candidates:
        return 100
    if any(candidate in cell for candidate in candidates if len(candidate) > 12):
        return 90

    # The workbook may shorten the long EIA label. Only allow a token match
    # when it is distinctive enough to avoid matching generic labels such as
    # "Imports" or "Production".
    original = _normalise_text(item.get("original_series_name"))
    original_tokens = {
        token
        for token in original.split()
        if token not in {"weekly", "us", "thousand", "barrels", "per", "day"}
    }
    cell_tokens = set(cell.split())
    if len(original_tokens) >= 4:
        overlap = original_tokens & cell_tokens
        if len(overlap) >= 4 and len(overlap) / len(original_tokens) >= 0.7:
            return 60 + len(overlap)
    return 0


def _long_table_series(frame: pd.DataFrame, item: dict):
    """Extract a long-form Date/Series/Value table, when the workbook has one."""
    for header_row in range(min(len(frame), 60)):
        headers = [_normalise_text(value) for value in frame.iloc[header_row].tolist()]
        date_columns = [
            index
            for index, header in enumerate(headers)
            if header in {"date", "period", "week ending", "week ended", "valuedate"}
        ]
        value_columns = [
            index
            for index, header in enumerate(headers)
            if header in {"value", "data value", "observation", "actual value"}
        ]
        label_columns = [
            index
            for index, header in enumerate(headers)
            if header
            in {
                "series",
                "series id",
                "series name",
                "description",
                "original series name",
            }
        ]
        if not date_columns or not value_columns or not label_columns:
            continue

        date_column = date_columns[0]
        value_column = value_columns[0]
        label_column = label_columns[0]
        records = []
        for row_index in range(header_row + 1, len(frame)):
            label_value = frame.iat[row_index, label_column]
            if _series_label_score(label_value, item) == 0:
                continue
            week = _parse_date(frame.iat[row_index, date_column])
            if week is None:
                continue
            records.append((week, _number(frame.iat[row_index, value_column])))
        if records:
            return pd.Series(
                [value for _, value in records],
                index=pd.DatetimeIndex([week for week, _ in records]),
                dtype="float64",
            )
    return None


def _wide_series_candidates(frame: pd.DataFrame, item: dict):
    """Extract a series from either a row-oriented or column-oriented sheet."""
    candidates = []
    positions = []
    for row_index in range(len(frame)):
        for column_index in range(frame.shape[1]):
            score = _series_label_score(frame.iat[row_index, column_index], item)
            if score:
                positions.append((score, row_index, column_index))

    if not positions:
        return candidates

    # A row of week-ending dates is the header for series stored in rows.
    date_rows = []
    for row_index in range(len(frame)):
        row_dates = {
            column_index: _parse_date(frame.iat[row_index, column_index])
            for column_index in range(frame.shape[1])
        }
        row_dates = {column: value for column, value in row_dates.items() if value is not None}
        if len(row_dates) >= 20:
            date_rows.append((row_index, row_dates))

    # A column of week-ending dates is the index for series stored in columns.
    date_columns = []
    for column_index in range(frame.shape[1]):
        column_dates = {
            row_index: _parse_date(frame.iat[row_index, column_index])
            for row_index in range(len(frame))
        }
        column_dates = {
            row: value for row, value in column_dates.items() if value is not None
        }
        if len(column_dates) >= 20:
            date_columns.append((column_index, column_dates))

    for label_score, label_row, label_column in positions:
        for date_row, dates in date_rows:
            if date_row > label_row or label_row - date_row > 12:
                continue
            observations = [
                (week, _number(frame.iat[label_row, column]))
                for column, week in dates.items()
                if column != label_column
            ]
            valid_count = sum(pd.notna(value) for _, value in observations)
            if valid_count >= 20:
                candidates.append(
                    (label_score + valid_count, observations, "dates-across-columns")
                )

        for date_column, dates in date_columns:
            if date_column == label_column:
                continue
            observations = [
                (week, _number(frame.iat[row, label_column]))
                for row, week in dates.items()
                if row > label_row
            ]
            valid_count = sum(pd.notna(value) for _, value in observations)
            if valid_count >= 20:
                candidates.append(
                    (label_score + valid_count, observations, "dates-down-rows")
                )

    return candidates


def _extract_data2_series(frame: pd.DataFrame, item: dict):
    """Read a series from the exact EIA sourcekey column in Table 1 Data 2."""
    sourcekey_row = next(
        (
            row_index
            for row_index in range(len(frame))
            if any(
                _normalise_text(value) == "sourcekey"
                for value in frame.iloc[row_index].tolist()
            )
        ),
        None,
    )
    if sourcekey_row is None:
        return None

    series_id = str(item["series_id"]).strip()
    series_columns = [
        column_index
        for column_index, value in enumerate(frame.iloc[sourcekey_row].tolist())
        if str(value).strip() == series_id
    ]
    if not series_columns:
        return None
    if len(series_columns) > 1:
        raise ValueError(
            f"Series ID {series_id} appears multiple times in EIA Data 2."
        )

    date_header = next(
        (
            (row_index, column_index)
            for row_index in range(sourcekey_row + 1, min(sourcekey_row + 5, len(frame)))
            for column_index, value in enumerate(frame.iloc[row_index].tolist())
            if _normalise_text(value) == "date"
        ),
        None,
    )
    if date_header is None:
        raise ValueError("Could not find the Date header in EIA Table 1 Data 2.")

    date_row, date_column = date_header
    value_column = series_columns[0]
    records = []
    for row_index in range(date_row + 1, len(frame)):
        week = _parse_date(frame.iat[row_index, date_column])
        if week is None:
            continue
        records.append((week, _number(frame.iat[row_index, value_column])))

    if not records:
        raise ValueError(f"No dated Data 2 observations found for {series_id}.")

    values = pd.Series(
        [value for _, value in records],
        index=pd.DatetimeIndex([week for week, _ in records]),
        dtype="float64",
    )
    return values.groupby(level=0).last().sort_index()


def _extract_series_from_workbook(workbook_path: Path, config_series: list[dict]):
    with pd.ExcelFile(workbook_path) as excel:
        sheet_names = list(excel.sheet_names)
    sheets = {
        sheet_name: pd.read_excel(
            workbook_path,
            sheet_name=sheet_name,
            header=None,
            dtype=object,
        )
        for sheet_name in sheet_names
    }

    data2 = sheets.get("Data 2")
    extracted = {}
    for item in config_series:
        # Prefer exact source keys in Data 2; fuzzy label matching can confuse
        # similarly named series such as product imports and exports.
        values = _extract_data2_series(data2, item) if data2 is not None else None
        source = "Data 2:series-id"

        if values is None:
            candidates = []
            for sheet_name, frame in sheets.items():
                long_series = _long_table_series(frame, item)
                if long_series is not None and not long_series.empty:
                    candidates.append(
                        (
                            100 + long_series.notna().sum(),
                            list(zip(long_series.index, long_series.to_numpy())),
                            f"{sheet_name}:long",
                        )
                    )
                for score, observations, orientation in _wide_series_candidates(
                    frame, item
                ):
                    candidates.append(
                        (score, observations, f"{sheet_name}:{orientation}")
                    )

            if not candidates:
                raise ValueError(
                    "Could not locate configured series in the EIA Table 1 workbook. "
                    f"Series: {item['series_id']} ({item['original_series_name']}). "
                    f"Workbook sheets: {sheet_names}."
                )

            _, observations, source = max(candidates, key=lambda candidate: candidate[0])
            values = pd.Series(
                [_number(value) for _, value in observations],
                index=pd.DatetimeIndex([week for week, _ in observations]),
                dtype="float64",
            )
            values = values[~values.index.isna()].groupby(level=0).last().sort_index()

        if values.empty:
            raise ValueError(f"No dated observations found for {item['series_id']}.")
        extracted[item["series_id"]] = values
        print(
            f"{item['series_id']}: extracted {values.notna().sum():,} observations "
            f"from {source}."
        )

    return extracted


def _select_latest_weeks(series_map: dict[str, pd.Series], count: int):
    all_weeks = sorted(
        set().union(*(set(series.index) for series in series_map.values()))
    )
    if not all_weeks:
        raise ValueError("No weekly dates were found in the EIA workbook.")
    if len(all_weeks) < count:
        print(
            f"Only {len(all_weeks)} distinct weekly dates are available; "
            f"using all of them instead of {count}."
        )
    selected_weeks = pd.DatetimeIndex(all_weeks[-count:])
    last_week = selected_weeks[-1].strftime("%d-%m-%Y")
    first_week = selected_weeks[0].strftime("%d-%m-%Y")
    print(
        f"Selected {len(selected_weeks)} latest weekly observations "
        f"from {first_week} through {last_week}."
    )
    return selected_weeks


def _write_parquet_files(
    data_root: Path,
    config_series: list[dict],
    series_map: dict[str, pd.Series],
    weeks: pd.DatetimeIndex,
):
    weekly_root = data_root / "eia" / "weekly"
    weekly_root.mkdir(parents=True, exist_ok=True)
    grouped_rows = {}

    for item in config_series:
        values = series_map[item["series_id"]].reindex(weeks)
        for week, value in values.items():
            record = {
                "valuedate": week,
                "name": item["name"],
                "series_id": item["series_id"],
                "value": value,
                "product": item.get("product"),
                "from_product": item.get("from_product"),
                "to_product": item.get("to_product"),
            }
            grouped_rows.setdefault(item["dataset"], []).append(record)

    for dataset, rows in grouped_rows.items():
        frame = pd.DataFrame(rows)
        frame = frame.sort_values(["valuedate", "name"])
        frame = frame.set_index("valuedate")
        path = weekly_root / f"{dataset}.parquet"
        frame.to_parquet(path)
        print(f"Saved {len(frame):,} rows to {path}")


def _execute_with_retries(request, label: str, attempts: int = 5):
    for attempt in range(1, attempts + 1):
        try:
            return request.execute()
        except HttpError as exc:
            if exc.resp.status not in RETRYABLE_HTTP_STATUS or attempt == attempts:
                raise
        delay = min(2**attempt, 30)
        print(f"{label} failed; retrying in {delay}s (attempt {attempt}/{attempts}).")
        time.sleep(delay)


def _column_letter(column_number: int) -> str:
    letters = ""
    while column_number:
        column_number, remainder = divmod(column_number - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters


def _prepare_sheet_values(
    balance_name: str,
    config_series: list[dict],
    series_map: dict[str, pd.Series],
    weeks: pd.DatetimeIndex,
):
    rows = [["name", "series_id", *[week.strftime("%d-%m-%Y") for week in weeks]]]
    for item in config_series:
        if balance_name not in item.get("balances", []):
            continue

        sign = float(item.get("balance_signs", {}).get(balance_name, 1))
        values = series_map[item["series_id"]].reindex(weeks)
        row_values = [
            None if pd.isna(value) else float(value) * sign
            for value in values
        ]
        rows.append([item["name"], item["series_id"], *row_values])
    return rows


def _write_google_sheets(
    spreadsheet_id: str,
    config_series: list[dict],
    series_map: dict[str, pd.Series],
    weeks: pd.DatetimeIndex,
):
    sheets = get_sheets_service()
    spreadsheet_api = sheets.spreadsheets()
    metadata = _execute_with_retries(
        spreadsheet_api.get(
            spreadsheetId=spreadsheet_id,
            fields="sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)))",
        ),
        "Reading spreadsheet metadata",
    )
    sheet_properties = {
        sheet["properties"]["title"]: sheet["properties"]
        for sheet in metadata.get("sheets", [])
    }

    target_tabs = ["crude", "total_products"]
    missing_tabs = [tab for tab in target_tabs if tab not in sheet_properties]
    if missing_tabs:
        _execute_with_retries(
            spreadsheet_api.batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={
                    "requests": [
                        {"addSheet": {"properties": {"title": tab}}}
                        for tab in missing_tabs
                    ]
                },
            ),
            "Creating balance tabs",
        )
        metadata = _execute_with_retries(
            spreadsheet_api.get(
                spreadsheetId=spreadsheet_id,
                fields="sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)))",
            ),
            "Reading balance tab metadata",
        )
        sheet_properties = {
            sheet["properties"]["title"]: sheet["properties"]
            for sheet in metadata.get("sheets", [])
        }

    sheet_values = {
        tab: _prepare_sheet_values(tab, config_series, series_map, weeks)
        for tab in target_tabs
    }
    required_columns = 2 + len(weeks)
    grid_requests = []
    for tab in target_tabs:
        properties = sheet_properties[tab]
        grid = properties.get("gridProperties", {})
        required_rows = len(sheet_values[tab])
        if (
            grid.get("rowCount", 0) < required_rows
            or grid.get("columnCount", 0) < required_columns
        ):
            grid_requests.append(
                {
                    "updateSheetProperties": {
                        "properties": {
                            "sheetId": properties["sheetId"],
                            "gridProperties": {
                                "rowCount": max(grid.get("rowCount", 0), required_rows),
                                "columnCount": max(
                                    grid.get("columnCount", 0), required_columns
                                ),
                            },
                        },
                        "fields": "gridProperties.rowCount,gridProperties.columnCount",
                    }
                }
            )
    if grid_requests:
        _execute_with_retries(
            spreadsheet_api.batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"requests": grid_requests},
            ),
            "Resizing balance tabs",
        )

    end_column = _column_letter(required_columns)
    for tab in target_tabs:
        properties = sheet_properties[tab]
        old_rows = properties.get("gridProperties", {}).get("rowCount", 1000)
        clear_range = f"'{tab}'!A1:{end_column}{max(old_rows, len(sheet_values[tab]))}"
        _execute_with_retries(
            spreadsheet_api.values().clear(
                spreadsheetId=spreadsheet_id,
                range=clear_range,
                body={},
            ),
            f"Clearing {tab} tab",
        )
        _execute_with_retries(
            spreadsheet_api.values().update(
                spreadsheetId=spreadsheet_id,
                range=f"'{tab}'!A1",
                valueInputOption="RAW",
                body={"values": sheet_values[tab]},
            ),
            f"Writing {tab} tab",
        )
        print(
            f"Wrote {len(sheet_values[tab]) - 1} series and {len(weeks)} weeks "
            f"to {tab}."
        )


def run_eia_weekly_balance():
    """Fetch the latest 260 EIA Table 1 observations and save both outputs."""
    print("Starting EIA weekly U.S. balance fetch...")
    print("-------------------------------------------------")

    project_root = _find_project_root()
    config = _load_config(project_root / "config" / "eia.yaml")
    config_series = config["weekly_data"]
    spreadsheet_id = config.get("google_spreadsheet_id")
    if not spreadsheet_id:
        raise ValueError("config/eia.yaml is missing google_spreadsheet_id.")

    with NamedTemporaryFile(suffix=".xlsx", delete=False) as temp_file:
        workbook_path = Path(temp_file.name)

    try:
        print("Downloading EIA Table 1 workbook...")
        _download_workbook(EIA_TABLE_1_XLSX, workbook_path)
        series_map = _extract_series_from_workbook(workbook_path, config_series)
    finally:
        workbook_path.unlink(missing_ok=True)

    weeks = _select_latest_weeks(series_map, OBSERVATION_COUNT)
    _write_parquet_files(
        project_root / "data",
        config_series,
        series_map,
        weeks,
    )
    _write_google_sheets(
        spreadsheet_id,
        config_series,
        series_map,
        weeks,
    )

    print("EIA weekly balance fetch completed.")
    return {
        "first_week": weeks[0].strftime("%d-%m-%Y"),
        "last_week": weeks[-1].strftime("%d-%m-%Y"),
        "weeks": len(weeks),
        "series": len(config_series),
    }


if __name__ == "__main__":
    run_eia_weekly_balance()
