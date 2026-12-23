"""Daily RIN cost of US gasoline and diesel, USD/bbl (REFINERY_HYP.md, section 1.3).

Mental model: whoever makes gasoline or diesel for the US must hand in RINs. EPA sets four yearly
percentages. They are nested, so each layer is paid with the RIN that satisfies only that layer:
    cost per gal = cellulosic x D3 + bbd x D4
                 + (advanced - bbd - cellulosic) x min(D4, D5)
                 + (total - advanced) x D6
    cost per bbl = cost per gal x 42

RIN prices: EPA trades, average of the last `average_days` days with trades (single days are noisy).
Days after the last EPA price keep the last cost and are marked filled = True.

Example, 14-02-2025 (0.71 / 3.15 / 4.31 / 13.13 %), D3 2.65, D4 0.71, D5 0.77, D6 0.73:
    0.0071 x 2.65 + 0.0315 x 0.71 + 0.0045 x 0.71 + 0.0882 x 0.73 = 0.109 USD/gal = 4.6 USD/bbl

Input : data/rins/epa/rin_daily.parquet, dates of data/refining/final_products.parquet
Output: data/refining/rin_cost.parquet (derived, rewritten each run)

Run from the repo root:  python -m refining.rin_cost
"""

from __future__ import annotations

import pandas as pd

from refining.crude_prices import DATE_FMT, UOM
from refining.mass_balance import load_refining_cfg
from utils.paths import get_data_root
from utils.savers import save_formatted_parquet


RIN_COLUMNS = ["valuedate", "asof", "value", "uom", "D3", "D4", "D5", "D6", "filled"]
D_CODES = ["D3", "D4", "D5", "D6"]
GAL_PER_BBL = 42


def _load_rins(average_days: int) -> tuple[pd.DataFrame, pd.Timestamp]:
    """date x D-code, USD/RIN, trailing average. Second value: asof of the file."""
    raw = pd.read_parquet(get_data_root() / "rins" / "epa" / "rin_daily.parquet")
    if set(raw["uom"]) != {"USD/RIN"}:
        raise ValueError(f"RINs: expected USD/RIN, found {sorted(set(raw['uom']))}")
    raw["date"] = pd.to_datetime(raw["valuedate"], format=DATE_FMT)
    wide = raw.pivot(index="date", columns="type", values="value")[D_CODES].sort_index()
    average = pd.DataFrame({code: wide[code].dropna().rolling(average_days).mean() for code in D_CODES})
    return average.ffill(), pd.to_datetime(raw["asof"], format=DATE_FMT).max()


def _cost_per_gal(rins: pd.DataFrame, percent: dict) -> pd.Series:
    """USD/gal of gasoline or diesel. rins: date x D-code. percent: year -> four EPA percentages."""
    missing = sorted(set(rins.index.year) - set(percent))
    if missing:
        raise KeyError(f"rin_cost.percent has no EPA percentages for {missing}.")
    share = pd.DataFrame([percent[year] for year in rins.index.year], index=rins.index) / 100
    other_advanced = share["advanced"] - share["bbd"] - share["cellulosic"]
    return (share["cellulosic"] * rins["D3"] + share["bbd"] * rins["D4"]
            + other_advanced * rins[["D4", "D5"]].min(axis=1)
            + (share["total"] - share["advanced"]) * rins["D6"])


def build_rin_cost(cfg: dict, dates: pd.DatetimeIndex) -> pd.DataFrame:
    """rin_cost config block + the dates to price -> table, newest date first."""
    rins, asof = _load_rins(cfg["average_days"])
    dates = pd.DatetimeIndex(sorted(dates))
    out = rins.reindex(rins.index.union(dates)).ffill().reindex(dates)
    out["value"] = _cost_per_gal(out, cfg["percent"]) * GAL_PER_BBL
    if out["value"].isna().any():
        raise ValueError(f"No RIN price on or before {out.index[out['value'].isna()][0]:{DATE_FMT}}.")
    out["filled"] = out.index > rins.index.max()
    out["valuedate"] = out.index.strftime(DATE_FMT)
    out["asof"] = asof.strftime(DATE_FMT)
    out["uom"] = UOM
    numbers = ["value"] + D_CODES
    out[numbers] = out[numbers].round(4)
    return out.sort_index(ascending=False)[RIN_COLUMNS].reset_index(drop=True)


def run_rin_cost() -> pd.DataFrame:
    """EPA RIN prices x EPA percentages -> data/refining/rin_cost.parquet"""
    print("RIN cost")
    folder = get_data_root() / "refining"
    products = pd.read_parquet(folder / "final_products.parquet", columns=["valuedate"])
    dates = pd.to_datetime(products["valuedate"].unique(), format=DATE_FMT)
    cost = build_rin_cost(load_refining_cfg()["rin_cost"], dates)
    save_formatted_parquet(cost, folder / "rin_cost.parquet", RIN_COLUMNS)
    last = cost.iloc[0]
    print(f"  {len(cost):,} days, last {last['valuedate']}: {last['value']:.2f} {UOM} | "
          f"{cost['filled'].sum()} days after the last EPA price")
    return cost


if __name__ == "__main__":
    run_rin_cost()
