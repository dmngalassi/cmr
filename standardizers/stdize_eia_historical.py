"""Standardize the EIA NYMEX futures backfill into the standard price format.

Input : data/tickers/{CL,RB,HO}/px/eia_historical/raw.parquet
        (from fetchers/prices/fetch_eia_historical.py)
Output: data/tickers/{CL,RB,HO}/px/eia_historical/outright.parquet
        columns: valuedate, asof, type, matkey, mseries, value, uom

EIA only gives contract numbers (1-4), so matkey is derived from the
exchange expiry rule. EIA contract 1 rolls AT expiry, like our fixed layer:
    CL    -> 3 business days before the 25th of the month before delivery
             (25th not a business day -> count from the business day before)
    RB/HO -> last business day of the month before delivery
Business day = Mon-Fri minus NYSE holidays (holidays package).
Validated 171/171 exact vs config/expiry.yaml (CL 12-2026..12-2032,
RB/HO 12-2026..12-2030) and against EIA/Yahoo rolls 2015-2024.

The data is frozen (EIA stopped after 05-04-2024): an existing
outright.parquet is never overwritten. Delete it by hand to rebuild.
"""

from datetime import date

import holidays
import numpy as np
import pandas as pd
import yaml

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

# root -> expiry rule name
EXPIRY_RULES = {
    "CL": "cl",
    "RB": "product",
    "HO": "product",
}


def _holiday_array(first_year: int, last_year: int) -> np.ndarray:
    """NYSE holidays as numpy dates, used as a stand-in for NYMEX closures."""
    return np.array(
        sorted(holidays.NYSE(years=range(first_year, last_year + 1)).keys()),
        dtype="datetime64[D]",
    )


def _cl_expiry(year: int, month: int, hols: np.ndarray) -> np.datetime64:
    """CL: 3 business days before the 25th of the month before delivery."""
    prev = pd.Period(f"{year}-{month:02d}", freq="M") - 1
    the_25th = np.datetime64(f"{prev.year}-{prev.month:02d}-25", "D")
    anchor = np.busday_offset(the_25th, 0, roll="backward", holidays=hols)
    return np.busday_offset(anchor, -3, holidays=hols)


def _product_expiry(year: int, month: int, hols: np.ndarray) -> np.datetime64:
    """RB/HO: last business day of the month before delivery."""
    first = np.datetime64(f"{year}-{month:02d}-01", "D")
    return np.busday_offset(first, -1, roll="forward", holidays=hols)


_RULE_FUNCS = {"cl": _cl_expiry, "product": _product_expiry}


def _expiry_calendar(
    rule: str, first: pd.Timestamp, last: pd.Timestamp
) -> pd.DataFrame:
    """Rule-based last trade date for every delivery month around [first, last]."""
    hols = _holiday_array(first.year - 1, last.year + 2)
    months = pd.period_range(
        first.to_period("M"), last.to_period("M") + 12, freq="M"
    )
    return pd.DataFrame(
        {
            "matkey": [f"{p.month:02d}{p.year}" for p in months],
            "expiry": [
                pd.Timestamp(_RULE_FUNCS[rule](p.year, p.month, hols))
                for p in months
            ],
        }
    ).sort_values("expiry", ignore_index=True)


def _assign_matkeys(
    dates: pd.Series, mseries: pd.Series, calendar: pd.DataFrame
) -> np.ndarray:
    """M1 = first delivery month whose expiry >= valuedate; Mn = M1 + (n-1)."""
    front_idx = np.searchsorted(
        calendar["expiry"].to_numpy(), dates.to_numpy(), side="left"
    )
    return calendar["matkey"].to_numpy()[front_idx + mseries.to_numpy() - 1]


def run_stdize_eia_historical():
    """Standardize EIA NYMEX history to px/eia_historical/outright.parquet."""
    with (get_config_root() / "futures.yaml").open(encoding="utf-8") as file:
        futures_config = yaml.safe_load(file)

    asof = date.today().strftime("%d-%m-%Y")
    tickers_root = get_tickers_root()

    for root, rule in EXPIRY_RULES.items():
        folder = tickers_root / root / "px" / "eia_historical"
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
        data["mseries"] = pd.to_numeric(data["mseries"]).astype(int)

        calendar = _expiry_calendar(
            rule, data["_date"].min(), data["_date"].max()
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
