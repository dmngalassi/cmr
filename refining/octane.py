"""Daily value of one octane point of gasoline, USD/bbl (REFINERY_HYP.md, section 1.4).

Mental model: there is no free wholesale price of premium gasoline, but there is a weekly pump price.
The pump spread is wider than the wholesale one, so only a share of it is used:
    octane value = (premium - regular at the pump, USD/gal) x wholesale share / octane points x 42
price_deck.py then prices each gasoline component:
    component = GASOLINE + (AKI - 87) x octane value

Example, week of 03-02-2025: pump 3.556 and 2.721 USD/gal
    0.835 x 0.38 / (93 - 87) x 42 = 2.22 USD/bbl per point
    reformate RON 100 (AKI 94.1)  = GASOLINE + 7.1 x 2.22 = GASOLINE + 15.8

Pump prices are weekly (Mondays): the last published week is carried forward to the days after it.
filled = True when the last week is older than MAX_AGE_DAYS.

Input : data/eia/spot/raw.parquet (two weekly series), dates of data/refining/final_products.parquet
Output: data/refining/octane_value.parquet (derived, rewritten each run)

Run from the repo root, after fetch_eia_spot and final_products:  python -m refining.octane
"""

from __future__ import annotations

import pandas as pd

from refining.crude_prices import DATE_FMT, UOM
from refining.mass_balance import load_refining_cfg
from utils.paths import get_data_root
from utils.savers import save_formatted_parquet


OCTANE_COLUMNS = ["valuedate", "asof", "value", "uom", "premium_pump", "regular_pump", "filled"]
GAL_PER_BBL = 42
MAX_AGE_DAYS = 7


def _load_pump(series: dict) -> pd.DataFrame:
    """Weekly premium_pump and regular_pump, USD/gal, and asof. Index: date."""
    raw = pd.read_parquet(get_data_root() / "eia" / "spot" / "raw.parquet")
    missing = [s for s in series.values() if s not in set(raw["series_id"])]
    if missing:
        raise KeyError(f"Pump prices {missing} not in raw.parquet. Run fetchers.prices.fetch_eia_spot first.")
    raw = raw[raw["series_id"].isin(series.values())].copy()
    if set(raw["uom"]) != {"USD/gal"}:
        raise ValueError(f"Pump prices: expected USD/gal, found {sorted(set(raw['uom']))}")
    raw["date"] = pd.to_datetime(raw["valuedate"], format=DATE_FMT)
    raw["asof"] = pd.to_datetime(raw["asof"], format=DATE_FMT)
    wide = raw.pivot(index="date", columns="series_id", values="value")
    out = pd.DataFrame({f"{grade}_pump": wide[s] for grade, s in series.items()})
    out["asof"] = raw.groupby("date")["asof"].max()
    return out.dropna().sort_index()


def build_octane_value(cfg: dict, dates: pd.DatetimeIndex) -> pd.DataFrame:
    """octane_value config block + the dates to price -> table, newest date first."""
    pump = _load_pump(cfg["pump"])
    dates = pd.DatetimeIndex(sorted(dates), name="date")
    pump["week"] = pump.index
    out = pump.reindex(pump.index.union(dates)).ffill().reindex(dates)
    if out["week"].isna().any():
        raise ValueError(f"No pump price on or before {dates[0]:{DATE_FMT}}.")
    spread = out["premium_pump"] - out["regular_pump"]
    points = cfg["premium_aki"] - cfg["regular_aki"]
    out["value"] = (spread * cfg["wholesale_share"] / points * GAL_PER_BBL).round(4)
    out["filled"] = (out.index - pd.DatetimeIndex(out["week"])).days >= MAX_AGE_DAYS
    out["valuedate"] = out.index.strftime(DATE_FMT)
    out["asof"] = out["asof"].dt.strftime(DATE_FMT)
    out["uom"] = UOM
    return out.sort_index(ascending=False)[OCTANE_COLUMNS].reset_index(drop=True)


def run_octane_value() -> pd.DataFrame:
    """EIA pump prices -> data/refining/octane_value.parquet"""
    print("Octane value")
    folder = get_data_root() / "refining"
    products = pd.read_parquet(folder / "final_products.parquet", columns=["valuedate"])
    dates = pd.to_datetime(products["valuedate"].unique(), format=DATE_FMT)
    out = build_octane_value(load_refining_cfg()["octane_value"], dates)
    save_formatted_parquet(out, folder / "octane_value.parquet", OCTANE_COLUMNS)
    last = out.iloc[0]
    print(f"  {len(out):,} days, last {last['valuedate']}: {last['value']:.2f} {UOM} per octane point | "
          f"{out['filled'].sum()} days with an old pump price")
    return out


if __name__ == "__main__":
    run_octane_value()
