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

Outlier filter (OUTLIER_TOL, None = off): before the VWAP, a row is dropped when its price is
more than ±OUTLIER_TOL away from the trailing median of the daily VWAP (last OUTLIER_WINDOW
transfer dates, this day excluded: no look-ahead). Targets term/contract deliveries reported at
off-market prices (e.g. 28-08-2026: 117M 2025 D6 at $1.01 vs market ~$2.15). raw.parquet is
never changed; dropped rows go to logs/epa_rin_outliers_<date>.csv. A day where all trades are
outside the band is kept (a real move: the market re-priced).
"""

from datetime import date

import pandas as pd

from fetchers.rins.fetch_epa_rins import get_epa_rin_raw_path
from utils.paths import get_project_root
from utils.savers import save_formatted_parquet

STANDARD_COLUMNS = ["valuedate", "asof", "type", "matkey", "mseries", "value", "uom"]
D_CODES = [3, 4, 5, 6]
OUTLIER_TOL = 0.20         # None switches the filter off
OUTLIER_WINDOW = 10        # transfer dates in the trailing median


def get_epa_rin_daily_path():
    return get_epa_rin_raw_path().with_name("rin_daily.parquet")


def _vwap(rows: pd.DataFrame) -> pd.Series:
    g = rows.groupby(["transfer_date", "d_code"])[["px_x", "total_rins"]].sum()
    return g["px_x"] / g["total_rins"]


def drop_outliers(raw: pd.DataFrame, tol: float | None = OUTLIER_TOL,
                  window: int = OUTLIER_WINDOW) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split rows into (kept, dropped) by distance from the trailing median VWAP of the same D-code."""
    if tol is None:
        return raw, raw.iloc[0:0]
    vwap = _vwap(raw).rename("vwap").reset_index()
    vwap["ref"] = (vwap.groupby("d_code")["vwap"]
                   .transform(lambda s: s.rolling(window, min_periods=3).median().shift(1)))
    out = raw.merge(vwap[["transfer_date", "d_code", "ref"]], on=["transfer_date", "d_code"], how="left")
    bad = out["ref"].notna() & ((out["vwa_price"] / out["ref"] - 1).abs() > tol)
    # a day where every trade is outside the band is a market move, not an outlier: keep it
    any_ok = (~bad).groupby([out["transfer_date"], out["d_code"]]).transform("any")
    bad &= any_ok
    return out.loc[~bad].drop(columns="ref"), out.loc[bad]


def daily_rin_prices(raw: pd.DataFrame, tol: float | None = OUTLIER_TOL):
    """Wide table (index = weekday, columns D3..D6, VWAP, forward fill), filled mask, dropped rows."""
    raw = raw.reset_index() if "transfer_date" not in raw.columns else raw
    raw = raw[raw["d_code"].isin(D_CODES)].copy()
    raw["px_x"] = raw["vwa_price"] * raw["total_rins"]
    raw, dropped = drop_outliers(raw, tol)
    g = raw.groupby(["transfer_date", "d_code"])[["px_x", "total_rins"]].sum()
    vwap = (g["px_x"] / g["total_rins"]).unstack("d_code")
    vwap.columns = [f"D{c}" for c in vwap.columns]

    all_days = pd.date_range(vwap.index.min(), vwap.index.max(), freq="D")
    wide = vwap.reindex(all_days)
    filled = wide.isna()
    wide = wide.ffill()
    weekdays = wide.index.dayofweek < 5
    return wide[weekdays], filled[weekdays], dropped


def run_stdize_epa_rins() -> pd.DataFrame:
    """Build data/rins/epa/rin_daily.parquet from raw; returns the long frame."""
    raw = pd.read_parquet(get_epa_rin_raw_path())
    wide, filled, dropped = daily_rin_prices(raw)
    long = (wide.rename_axis("day").reset_index()
            .melt(id_vars="day", var_name="type", value_name="value").dropna(subset=["value"]))
    long = long.assign(
        valuedate=long["day"].dt.strftime("%d-%m-%Y"),
        asof=date.today().strftime("%d-%m-%Y"),
        matkey="000000", mseries=0, value=long["value"].round(4), uom="USD/RIN",
    )[STANDARD_COLUMNS]
    save_formatted_parquet(long, get_epa_rin_daily_path(), STANDARD_COLUMNS)

    log_path = get_project_root() / "logs" / f"epa_rin_outliers_{date.today():%Y-%m-%d}.csv"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    dropped.drop(columns="px_x").to_csv(log_path, index=False)
    vol_share = (100 * dropped.groupby("d_code")["total_rins"].sum()
                 / raw.reset_index().groupby("d_code")["total_rins"].sum()).round(1).fillna(0).to_dict()
    print(f"Outlier filter ±{OUTLIER_TOL}: dropped {len(dropped):,} rows, volume % by D-code {vol_share} -> {log_path.name}")
    share = (100 * filled.mean()).round(1).to_dict()
    print(f"EPA RINs daily: {wide.index.min():%d-%m-%Y} → {wide.index.max():%d-%m-%Y}, "
          f"{len(long):,} rows | forward-filled weekdays %: {share}")
    return long


if __name__ == "__main__":
    run_stdize_epa_rins()
