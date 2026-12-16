"""Weekly detailed (bottom-up) U.S. oil balance from EIA WPSR psw02.

Reads the `weekly_detailed_balance` mapping in config/eia.yaml, extracts every
configured series from the psw02 workbook, and saves:

- local Parquet, one long file per flow, under data/eia/weekly/detailed/
- checks.parquet with parent vs sum(children) reconciliation
- Google Sheets raw_<flow> tabs (one row per series: name, series_id, parent,
  then one column per week, oldest to newest) plus a raw_checks tab with the
  latest week's reconciliation.

Window:
- local Parquet keeps every week from the last week before HISTORY_START
  (2010-01-01) onward, so strategies have a 5y seasonal base for the 2015 IS
  start. Weeks still in the EIA workbook are refreshed with the workbook
  values (EIA revisions are picked up); stored weeks no longer in the
  workbook are kept.
- Google Sheets raw_<flow> tabs show only the latest SHEET_WEEKS (260) weeks.
"""
from __future__ import annotations

from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import openpyxl
import pandas as pd
import yaml

from fetchers.snd.eia.fetch_eia_weekly_balance import (
    _column_letter,
    _download_workbook,
    _execute_with_retries,
    _find_project_root,
)
from utils.google_sheets import get_sheet_id, get_sheets_service
from utils.savers import save_formatted_parquet

HISTORY_START = pd.Timestamp("2010-01-01")  # local parquet: from the week before this date
SHEET_WEEKS = 260  # Google Sheets raw tabs: latest N weeks only
CHECK_TOLERANCE = 1.0  # EIA rounds every series to the unit, so +/-1 is noise
WEEKLY_SHEETS = {f"Data {n}" for n in range(1, 12)}  # Data 12-21 are 4-week averages
FLOWS = ["production", "runs", "stocks", "imports", "exports", "product_supplied"]
SHEET_ID_COLUMNS = ["name", "series_id", "parent"]

DATA_COLUMNS = [
    "valuedate", "name", "series_id", "value", "flow", "product", "sub_product",
    "spec_one", "spec_two", "adjusted", "producer", "stock_type", "uom",
    "source", "parent", "memo", "release_date",
]
CHECK_COLUMNS = [
    "valuedate", "flow", "check_type", "parent", "reported", "sum_children",
    "diff", "ok",
]
NODE_FIELDS = [
    "name", "series_id", "flow", "product", "sub_product", "spec_one",
    "spec_two", "adjusted", "producer", "stock_type", "uom", "source", "parent",
    "memo",
]


# --------------------------------------------------------------------------- config
def _load_detailed_config(config_path: Path) -> dict:
    with config_path.open("r", encoding="utf-8") as stream:
        config = yaml.safe_load(stream)

    nodes = config.get("weekly_detailed_balance")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("config/eia.yaml must contain a non-empty weekly_detailed_balance list.")

    for key in ("weekly_detailed_source_url",):
        if not config.get(key):
            raise ValueError(f"config/eia.yaml is missing {key}.")

    names = [node.get("name") for node in nodes]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"Duplicate node names in weekly_detailed_balance: {duplicates}")

    known = set(names)
    for node in nodes:
        if node.get("flow") not in FLOWS:
            raise ValueError(f"{node['name']}: unknown flow {node.get('flow')!r}")
        if node.get("parent") and node["parent"] not in known:
            raise ValueError(f"{node['name']}: parent {node['parent']!r} is not a configured node")
        if node.get("source", "reported") == "implied":
            if node.get("series_id") or not node.get("formula"):
                raise ValueError(f"{node['name']}: implied nodes need a formula and no series_id")
        elif not node.get("series_id"):
            raise ValueError(f"{node['name']}: reported nodes need a series_id")
    return config


def _formula_terms(formula: str) -> list[tuple[int, str]]:
    """'A - B + C' -> [(1, 'A'), (-1, 'B'), (1, 'C')]. Series IDs may contain '-'."""
    tokens = formula.split()
    if not tokens or len(tokens) % 2 == 0:
        raise ValueError(f"Cannot parse formula {formula!r}: use 'ID +/- ID ...' with spaces.")
    terms = [(1, tokens[0])]
    for operator, series_id in zip(tokens[1::2], tokens[2::2]):
        if operator not in {"+", "-"}:
            raise ValueError(f"Cannot parse formula {formula!r}: unexpected {operator!r}.")
        terms.append((1 if operator == "+" else -1, series_id))
    return terms


def _required_series_ids(nodes: list[dict]) -> set[str]:
    ids = set()
    for node in nodes:
        if node.get("series_id"):
            ids.add(node["series_id"])
        if node.get("formula"):
            ids.update(series_id for _, series_id in _formula_terms(node["formula"]))
    return ids


# --------------------------------------------------------------------------- retrieval
def _read_workbook(workbook_path: Path, series_ids: set[str]) -> tuple[pd.DataFrame, pd.Timestamp]:
    """Return (wide frame: valuedate x series_id, release date) for the weekly sheets."""
    workbook = openpyxl.load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        release_date = _read_release_date(workbook)
        columns = {}
        for sheet in workbook.worksheets:
            if sheet.title not in WEEKLY_SHEETS:
                continue
            rows = list(sheet.iter_rows(values_only=True))
            source_keys = rows[1]  # row 2 holds the EIA Sourcekey
            wanted = [
                (index, key) for index, key in enumerate(source_keys)
                if index > 0 and key in series_ids and key not in columns
            ]
            if not wanted:
                continue
            dates = pd.to_datetime([row[0] for row in rows[3:]], errors="coerce")
            for index, key in wanted:
                values = [row[index] if index < len(row) else None for row in rows[3:]]
                series = pd.Series(pd.to_numeric(values, errors="coerce"), index=dates)
                columns[key] = series[series.index.notna()]
    finally:
        workbook.close()

    missing = sorted(series_ids - set(columns))
    if missing:
        raise ValueError(f"Series not found in the weekly sheets of the workbook: {missing}")

    wide = pd.DataFrame(columns).sort_index()
    wide.index.name = "valuedate"
    return wide, release_date


def _read_release_date(workbook) -> pd.Timestamp:
    if "Contents" not in workbook.sheetnames:
        return pd.NaT
    for row in workbook["Contents"].iter_rows(values_only=True):
        cells = [cell for cell in row if cell is not None]
        if len(cells) >= 2 and str(cells[0]).strip() == "Release Date:":
            return pd.to_datetime(cells[1], format="%m/%d/%Y", errors="coerce")
    return pd.NaT


# --------------------------------------------------------------------------- cleaning
def _node_values(node: dict, wide: pd.DataFrame) -> pd.Series:
    if node.get("series_id"):
        return wide[node["series_id"]]
    total = None
    for sign, series_id in _formula_terms(node["formula"]):
        term = sign * wide[series_id]
        total = term if total is None else total + term
    return total


def _build_long_frame(nodes: list[dict], wide: pd.DataFrame, release_date) -> pd.DataFrame:
    frames = []
    for node in nodes:
        values = _node_values(node, wide)
        frame = pd.DataFrame({"valuedate": values.index, "value": values.to_numpy()})
        for field in NODE_FIELDS:
            frame[field] = node.get(field)
        frame["source"] = node.get("source", "reported")
        frame["memo"] = bool(node.get("memo", False))
        frame["release_date"] = release_date
        frames.append(frame)

    long_frame = pd.concat(frames, ignore_index=True)
    long_frame["valuedate"] = pd.to_datetime(long_frame["valuedate"])
    long_frame["release_date"] = pd.to_datetime(long_frame["release_date"])
    long_frame["value"] = long_frame["value"].astype(float)
    return long_frame[DATA_COLUMNS]


def _history_cutoff(weeks: pd.Series) -> pd.Timestamp:
    """Last week strictly before HISTORY_START (the 'week preceding' 01-01-2010)."""
    before = weeks[weeks < HISTORY_START]
    return before.max() if not before.empty else weeks.min()


def _merge_with_stored(new: pd.DataFrame, path: Path) -> pd.DataFrame:
    """Workbook weeks from the history cutoff + stored weeks not in the workbook; workbook wins."""
    cutoff = _history_cutoff(new["valuedate"])
    fresh = new[new["valuedate"] >= cutoff]
    if path.exists():
        stored = pd.read_parquet(path)
        stored["valuedate"] = pd.to_datetime(stored["valuedate"])
        kept = stored[
            (stored["valuedate"] >= cutoff)
            & ~stored["valuedate"].isin(fresh["valuedate"].unique())
        ]
        merged = pd.concat([kept, fresh], ignore_index=True)
    else:
        merged = fresh

    merged = merged.sort_values(["valuedate", "name"], kind="stable").reset_index(drop=True)
    return merged[DATA_COLUMNS]


# --------------------------------------------------------------------------- checks
def _build_checks(data: pd.DataFrame) -> pd.DataFrame:
    values = data.pivot_table(index="valuedate", columns="name", values="value", aggfunc="first")
    nodes = data.drop_duplicates("name").set_index("name")
    rows = []

    def add(check_type, flow, parent, children):
        children = [child for child in children if child in values.columns]
        if parent not in values.columns or not children:
            return
        reported = values[parent]
        summed = values[children].sum(axis=1, min_count=len(children))
        frame = pd.DataFrame({
            "valuedate": values.index, "flow": flow, "check_type": check_type,
            "parent": parent, "reported": reported.to_numpy(),
            "sum_children": summed.to_numpy(),
        })
        rows.append(frame.dropna(subset=["reported", "sum_children"]))

    # 1) tree: parent = sum of its non-memo children
    tree_children = nodes[(nodes["parent"].notna()) & (~nodes["memo"])]
    for parent, group in tree_children.groupby("parent"):
        add("tree", nodes.loc[parent, "flow"], parent, list(group.index))

    # 2) production: total = refiner + blender for the same path
    for name in nodes.index[nodes["producer"].eq("total") & nodes["flow"].eq("production")]:
        path = name.removeprefix("production_total_")
        refiner = f"production_refiner_{path}"
        blender = next(
            (b for b in (f"production_blender_{path}", f"production_blender_{path}_implied")
             if b in nodes.index),
            None,
        )
        if refiner in nodes.index and blender:
            add("producer", "production", name, [refiner, blender])

    if not rows:
        return pd.DataFrame(columns=CHECK_COLUMNS)
    checks = pd.concat(rows, ignore_index=True)
    checks["diff"] = checks["reported"] - checks["sum_children"]
    checks["ok"] = checks["diff"].abs() <= CHECK_TOLERANCE
    checks = checks.sort_values(["valuedate", "flow", "check_type", "parent"]).reset_index(drop=True)
    return checks[CHECK_COLUMNS]


# --------------------------------------------------------------------------- outputs
def _save_parquet_files(data_root: Path, new: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    output_root = data_root / "eia" / "weekly" / "detailed"
    saved = []
    for flow in FLOWS:
        path = output_root / f"{flow}.parquet"
        merged = _merge_with_stored(new[new["flow"] == flow], path)
        save_formatted_parquet(merged, path, DATA_COLUMNS)
        weeks = merged["valuedate"].nunique()
        print(f"Saved {len(merged):,} rows ({weeks} weeks) to {path}")
        saved.append(merged)

    all_data = pd.concat(saved, ignore_index=True)
    checks = _build_checks(all_data)
    checks_path = output_root / "checks.parquet"
    save_formatted_parquet(checks, checks_path, CHECK_COLUMNS)
    print(f"Saved {len(checks):,} check rows to {checks_path}")
    return all_data, checks


def _cell(value):
    """Convert a pandas/numpy value into something the Sheets API accepts (JSON)."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    if isinstance(value, (bool, np.bool_)):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float, np.integer, np.floating)):
        return float(value)
    return str(value)


def _flow_sheet_values(flow_data: pd.DataFrame, node_order: list[str]) -> list[list]:
    """One row per series (name, series_id, parent), one column per week, oldest to newest."""
    names = [name for name in node_order if name in set(flow_data["name"])]
    meta = flow_data.drop_duplicates("name").set_index("name")
    wide = flow_data.pivot_table(index="name", columns="valuedate", values="value", aggfunc="first")
    wide = wide.reindex(index=names).sort_index(axis=1)

    rows = [[*SHEET_ID_COLUMNS, *[week.strftime("%Y-%m-%d") for week in wide.columns]]]
    for name, values in wide.iterrows():
        rows.append([
            name,
            _cell(meta.loc[name, "series_id"]),
            _cell(meta.loc[name, "parent"]),
            *[_cell(value) for value in values],
        ])
    return rows


def _checks_sheet_values(checks: pd.DataFrame) -> list[list]:
    latest = checks[checks["valuedate"] == checks["valuedate"].max()]
    rows = [CHECK_COLUMNS]
    for record in latest.itertuples(index=False):
        rows.append([
            record.valuedate.strftime("%Y-%m-%d"), record.flow, record.check_type,
            record.parent, _cell(record.reported), _cell(record.sum_children),
            _cell(record.diff), _cell(bool(record.ok)),
        ])
    return rows


def _write_google_sheets(spreadsheet_id: str, tab_values: dict[str, list[list]]) -> None:
    spreadsheet_api = get_sheets_service().spreadsheets()
    fields = "sheets(properties(sheetId,title,gridProperties(rowCount,columnCount)))"

    def read_properties():
        metadata = _execute_with_retries(
            spreadsheet_api.get(spreadsheetId=spreadsheet_id, fields=fields),
            "Reading spreadsheet metadata",
        )
        return {sheet["properties"]["title"]: sheet["properties"] for sheet in metadata.get("sheets", [])}

    properties = read_properties()
    missing = [tab for tab in tab_values if tab not in properties]
    if missing:
        _execute_with_retries(
            spreadsheet_api.batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"requests": [{"addSheet": {"properties": {"title": tab}}} for tab in missing]},
            ),
            "Creating raw tabs",
        )
        properties = read_properties()

    resize = []
    for tab, values in tab_values.items():
        grid = properties[tab].get("gridProperties", {})
        rows_needed = len(values)
        columns_needed = max(len(row) for row in values)
        if grid.get("rowCount", 0) < rows_needed or grid.get("columnCount", 0) < columns_needed:
            resize.append({
                "updateSheetProperties": {
                    "properties": {
                        "sheetId": properties[tab]["sheetId"],
                        "gridProperties": {
                            "rowCount": max(grid.get("rowCount", 0), rows_needed),
                            "columnCount": max(grid.get("columnCount", 0), columns_needed),
                        },
                    },
                    "fields": "gridProperties.rowCount,gridProperties.columnCount",
                }
            })
    if resize:
        _execute_with_retries(
            spreadsheet_api.batchUpdate(spreadsheetId=spreadsheet_id, body={"requests": resize}),
            "Resizing raw tabs",
        )
        properties = read_properties()

    for tab, values in tab_values.items():
        grid = properties[tab]["gridProperties"]
        clear_range = f"'{tab}'!A1:{_column_letter(grid['columnCount'])}{grid['rowCount']}"
        _execute_with_retries(
            spreadsheet_api.values().clear(spreadsheetId=spreadsheet_id, range=clear_range, body={}),
            f"Clearing {tab}",
        )
        _execute_with_retries(
            spreadsheet_api.values().update(
                spreadsheetId=spreadsheet_id,
                range=f"'{tab}'!A1",
                valueInputOption="USER_ENTERED",  # dates become real Sheets dates
                body={"values": values},
            ),
            f"Writing {tab}",
        )
        print(f"Wrote {len(values) - 1} rows to {tab}.")


# --------------------------------------------------------------------------- runner
def run_eia_weekly_detailed_balance(workbook_path: str | Path | None = None) -> dict:
    """Fetch EIA psw02, save the detailed weekly balance parquet files and raw Sheets tabs.

    workbook_path: optional local psw02 file (skips the download, useful for testing).
    """
    print("Starting EIA weekly detailed balance fetch...")
    print("-------------------------------------------------")

    project_root = _find_project_root()
    config = _load_detailed_config(project_root / "config" / "eia.yaml")
    nodes = config["weekly_detailed_balance"]
    series_ids = _required_series_ids(nodes)

    if workbook_path is not None:
        wide, release_date = _read_workbook(Path(workbook_path), series_ids)
    else:
        with NamedTemporaryFile(suffix=".xlsx", delete=False) as temp_file:
            temp_path = Path(temp_file.name)
        try:
            print("Downloading EIA psw02 workbook...")
            _download_workbook(config["weekly_detailed_source_url"], temp_path)
            wide, release_date = _read_workbook(temp_path, series_ids)
        finally:
            temp_path.unlink(missing_ok=True)

    new = _build_long_frame(nodes, wide, release_date)
    all_data, checks = _save_parquet_files(project_root / "data", new)

    latest = checks[checks["valuedate"] == checks["valuedate"].max()]
    broken = latest[~latest["ok"]]
    print(f"Latest-week checks: {len(latest) - len(broken)}/{len(latest)} ok.")
    for record in broken.itertuples(index=False):
        print(f"  BREAK {record.flow} {record.parent}: reported {record.reported:,.0f} "
              f"vs children {record.sum_children:,.0f} (diff {record.diff:,.0f})")

    node_order = [node["name"] for node in nodes]
    sheet_weeks = sorted(all_data["valuedate"].unique())[-SHEET_WEEKS:]
    sheet_data = all_data[all_data["valuedate"].isin(sheet_weeks)]
    tab_values = {
        f"raw_{flow}": _flow_sheet_values(sheet_data[sheet_data["flow"] == flow], node_order)
        for flow in FLOWS
    }
    tab_values["raw_checks"] = _checks_sheet_values(checks)
    _write_google_sheets(get_sheet_id("CMR_EIA_WEEKLY_DETAILED_SHEET_ID"), tab_values)

    print("EIA weekly detailed balance fetch completed.")
    return {
        "first_week": all_data["valuedate"].min().strftime("%d-%m-%Y"),
        "last_week": all_data["valuedate"].max().strftime("%d-%m-%Y"),
        "weeks": int(all_data["valuedate"].nunique()),
        "sheet_first_week": pd.Timestamp(sheet_weeks[0]).strftime("%d-%m-%Y"),
        "sheet_weeks": len(sheet_weeks),
        "series": len(nodes),
        "release_date": None if pd.isna(release_date) else release_date.strftime("%d-%m-%Y"),
        "latest_checks_broken": int(len(broken)),
    }


if __name__ == "__main__":
    run_eia_weekly_detailed_balance()
