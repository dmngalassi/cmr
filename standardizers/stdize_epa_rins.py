# standardizers/stdize_epa_rins.py
"""EPA RIN raw rows -> daily RIN price per D-code in standard columns (IMP-022).

Input : data/rins/epa/raw.parquet (fetchers/rins/fetch_epa_rins.py)
Output: data/rins/epa/rin_daily.parquet
        valuedate (DD-MM-YYYY), asof, type (D3/D4/D5/D6), matkey, mseries, value (USD/RIN), uom

Per transfer date and D-code: value = sum(vwa_price × total_rins) / sum(total_rins), across
RIN vintages and QAP types (spot-like price of the RINs that traded that day).
Calendar: every weekday (Mon-Fri) from the first price to the last; a weekday without trades
takes the last available price (forward fill, never interpolation: no look-ahead).
Weekend trades are not kept as rows, but they still feed the forward fill into Monday.
matkey = "000000", mseries = 0: aggregated spot series, no contract month.
"""

from datetime import date

import pandas as pd

from fetchers.rins.fetch_epa_rins import get_epa_rin_raw_path
from utils.savers import save_formatted_parquet

STANDARD_COLUMNS = ["valuedate", "asof", "type", "matkey", "mseries", "value", "uom"]
D_CODES = [3, 4, 5, 6]


def get_epa_rin_daily_path():
    return get_epa_rin_raw_path().with_name("rin_daily.parquet")


def daily_rin_prices(raw: pd.DataFrame) -> pd.DataFrame:
    """Wide table: index = weekday, columns D3..D6, VWAP with forward fill; plus filled mask."""
    raw = raw.reset_index() if "transfer_date" not in raw.columns else raw
    raw = raw[raw["d_code"].isin(D_CODES)].copy()
    raw["px_x"] = raw["vwa_price"] * raw["total_rins"]
    g = raw.groupby(["transfer_date", "d_code"])[["px_x", "total_rins"]].sum()
    vwap = (g["px_x"] / g["total_rins"]).unstack("d_code")
    vwap.columns = [f"D{c}" for c in vwap.columns]

    all_days = pd.date_range(vwap.index.min(), vwap.index.max(), freq="D")
    wide = vwap.reindex(all_days)
    filled = wide.isna()
    wide = wide.ffill()
    weekdays = wide.index.dayofweek < 5
    return wide[weekdays], filled[weekdays]


def run_stdize_epa_rins() -> pd.DataFrame:
    """Build data/rins/epa/rin_daily.parquet from raw; returns the long frame."""
    raw = pd.read_parquet(get_epa_rin_raw_path())
    wide, filled = daily_rin_prices(raw)
    long = (wide.rename_axis("day").reset_index()
            .melt(id_vars="day", var_name="type", value_name="value").dropna(subset=["value"]))
    long = long.assign(
        valuedate=long["day"].dt.strftime("%d-%m-%Y"),
        asof=date.today().strftime("%d-%m-%Y"),
        matkey="000000", mseries=0, value=long["value"].round(4), uom="USD/RIN",
    )[STANDARD_COLUMNS]
    save_formatted_parquet(long, get_epa_rin_daily_path(), STANDARD_COLUMNS)

    share = (100 * filled.mean()).round(1).to_dict()
    print(f"EPA RINs daily: {wide.index.min():%d-%m-%Y} → {wide.index.max():%d-%m-%Y}, "
          f"{len(long):,} rows | forward-filled weekdays %: {share}")
    return long


if __name__ == "__main__":
    run_stdize_epa_rins()
