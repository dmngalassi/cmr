"""Standardize the EIA NYMEX futures backfill into the standard price format.

Input : data/tickers/{CL,RB,HO}/px/eia_historical/fixed/raw.parquet
        (from fetchers/prices/fetch_eia_historical.py)
Output: data/tickers/{CL,RB,HO}/px/eia_historical/fixed/outright.parquet
        columns: valuedate, asof, type, matkey, mseries, value, uom

EIA only gives contract numbers (1-4), so matkey is derived from the
rule-based expiry calendar in utils/expiry_rules.py. EIA contract 1 rolls
AT expiry, like our fixed layer: M1 = first delivery month whose last trade
date is on or after the valuedate; Mn = M1 + (n-1) months.

Only valuedates from MIN_VALUEDATE are kept: that is the period where the
rule was validated against EIA/Yahoo rolls. raw.parquet keeps everything.

The data is frozen (EIA stopped after 05-04-2024): an existing
outright.parquet is never overwritten. Delete it by hand to rebuild.
"""

from datetime import date

import numpy as np
import pandas as pd
import yaml

from utils.expiry_rules import EXPIRY_RULES, expiry_calendar
from utils.paths import get_config_root, get_tickers_root
from utils.savers import save_formatted_parquet


STANDARD_COLUMNS = [
    "valuedate",
    "asof",
    "type",
    "matkey",
    "mseries",
    "value",
    "uom",
]

PX_DIR = ("px", "eia_historical", "fixed")
MIN_VALUEDATE = pd.Timestamp("2015-01-01")


def _assign_matkeys(
    dates: pd.Series, mseries: pd.Series, calendar: pd.DataFrame
) -> np.ndarray:
    """M1 = first delivery month whose expiry >= valuedate; Mn = M1 + (n-1)."""
    front_idx = np.searchsorted(
        calendar["expiry"].to_numpy(), dates.to_numpy(), side="left"
    )
    return calendar["matkey"].to_numpy()[front_idx + mseries.to_numpy() - 1]


def run_stdize_eia_historical():
    """Standardize EIA NYMEX history to px/eia_historical/fixed/outright.parquet."""
    with (get_config_root() / "futures.yaml").open(encoding="utf-8") as file:
        futures_config = yaml.safe_load(file)

    asof = date.today().strftime("%d-%m-%Y")
    tickers_root = get_tickers_root()

    for root in EXPIRY_RULES:
        folder = tickers_root.joinpath(root, *PX_DIR)
        raw_path = folder / "raw.parquet"
        output_path = folder / "outright.parquet"

        if output_path.exists():
            print(f"{root}: {output_path} already exists. Skipped.")
            continue

        if not raw_path.exists():
            print(f"{root}: no EIA raw file at {raw_path}. Skipped.")
            continue

        raw = pd.read_parquet(raw_path)
        price_uom = futures_config["roots"][root]["price_uom"]

        raw_uoms = set(raw["uom"].unique())
        if raw_uoms != {price_uom}:
            raise ValueError(
                f"{root}: raw uom {raw_uoms} does not match "
                f"futures.yaml price_uom '{price_uom}'."
            )

        data = raw.copy()
        data["_date"] = pd.to_datetime(data["valuedate"], format="%d-%m-%Y")
        data = data[data["_date"] >= MIN_VALUEDATE].copy()
        data["mseries"] = pd.to_numeric(data["mseries"]).astype(int)

        calendar = expiry_calendar(
            root, data["_date"].min(), data["_date"].max()
        )
        data["matkey"] = _assign_matkeys(
            data["_date"], data["mseries"], calendar
        )

        result = pd.DataFrame(
            {
                "valuedate": data["_date"].dt.strftime("%d-%m-%Y"),
                "asof": asof,
                "type": "outright",
                "matkey": data["matkey"],
                "mseries": data["mseries"],
                # 4 decimals keeps the 0.0001 USD/gal tick for RB/HO.
                "value": pd.to_numeric(data["value"]).astype(float).round(4),
                "uom": price_uom,
                "_sort_date": data["_date"],
            }
        )
        result = (
            result.sort_values(["_sort_date", "mseries"], ascending=[False, True])
            .drop(columns="_sort_date")
            .reset_index(drop=True)
        )

        saved_path = save_formatted_parquet(result, output_path, STANDARD_COLUMNS)
        print(
            f"{root}: saved {len(result):,} rows "
            f"({result['valuedate'].iloc[-1]} to {result['valuedate'].iloc[0]}) "
            f"to {saved_path}"
        )


if __name__ == "__main__":
    run_stdize_eia_historical()
