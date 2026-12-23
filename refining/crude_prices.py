"""Daily crude prices for the refinery margin model (REFINERY_HYP.md, section 1.1).

Mental model: take CL M1, find the diff for the SAME contract month (matkey), add it.
    MEH  = CL M1 + HOU_CL[same matkey]
    MARS = CL M1 + MARS_CL[same matkey]
    CLK_HARDISTY = CL M1 + WCS discount + b1 x change in (HSFO - CL) + b2 x change in MARS_CL
    CLK          = CLK_HARDISTY + pipeline cost      (Cold Lake at the US Gulf)

WCS discount = Alberta monthly WCS - WTI. Alberta's delivery month M is priced in month M-1,
so the October figure belongs to September trading days. Months Alberta has not published yet
use the last known discount (forward fill).
"change" = today's value minus its average over the month the WCS discount belongs to. In a
published month the changes average to zero: WCS sets the level, HSFO and Mars the daily shape.

Why matkey and not mseries: CL expires a few days before the diffs. In those days CL M1
is already the next month, which is still M2 for the diffs.

Missing diff: forward filled from the last value of the same contract month, never from
another month. Those rows have filled = True, and so do CLK rows on a forward filled WCS month.

Example, 18-12-2026 (matkey 012027): CL 81.25, HOU_CL 1.25, MARS_CL -3.32, HSFO 65.65
    MEH = 82.50 | MARS = 77.93
    CLK_HARDISTY = 81.25 - 17.24 + 0.21 x (-15.60 + 19.41) + 0.47 x (-3.32 - 2.61) = 62.02
    CLK          = 62.02 + 8.80 = 70.82

Two versions of every price table (crudes, products, intermediates, price deck):
    front : contract month of CL M1, until CL expires. This is the price of the day.
    roll  : same, but it moves to the next month 3 weekdays before CL expires, the rule of
            calculators/roll_adjust.py. margins.py needs it for the roll-adjusted margin.
Every other contract expires after CL, so both months are quoted on the roll day.

Input : data/prices/<source>/{CL,HOU_CL,MARS_CL,HSFO_USGC}/px/fixed/outright.parquet
        refining/extra_data/wcs_hardisty_monthly.csv, config/expiry_barchart.yaml
Output: data/refining/crude_prices.parquet and data/refining/roll/crude_prices.parquet
        (derived, rewritten each run)

Run from the repo root:  python -m refining.crude_prices
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from calculators.roll_adjust import ROLL_BUSINESS_DAYS_BEFORE_LTD
from refining.mass_balance import load_refining_cfg
from utils.barchart_expiries import load_barchart_expiries
from utils.paths import get_data_root, get_project_root, get_px_root
from utils.savers import save_formatted_parquet


CRUDE_COLUMNS = ["valuedate", "asof", "crude", "matkey", "value", "uom", "assumed", "filled",
                 "low_confidence"]
DATE_FMT = "%d-%m-%Y"
UOM = "USD/bbl"
CONTRACTS = ("front", "roll")


def price_folder(contract: str) -> Path:
    """Where the price tables of this version are saved."""
    folders = {"front": get_data_root() / "refining", "roll": get_data_root() / "refining" / "roll"}
    return folders[contract]


def _load_outright(ticker: str, source: str) -> pd.DataFrame:
    """date, asof, matkey, mseries, value of one ticker. Raises if it is not in USD/bbl."""
    path = get_px_root(ticker, source) / "fixed" / "outright.parquet"
    df = pd.read_parquet(path, columns=["valuedate", "asof", "matkey", "mseries", "value", "uom"])
    if set(df["uom"]) != {UOM}:
        raise ValueError(f"{ticker}: expected {UOM}, found {sorted(set(df['uom']))}")
    df["date"] = pd.to_datetime(df["valuedate"], format=DATE_FMT)
    df["asof"] = pd.to_datetime(df["asof"], format=DATE_FMT)
    return df.dropna(subset=["value"])


def _contract_month(base: pd.DataFrame, ticker: str, contract: str) -> pd.DataFrame:
    """Base crude, one row per date: date, asof, matkey, value. Its matkey is the contract month
    of that day: M1 (front), or M2 from 3 weekdays before M1 expires (roll)."""
    m1, m2 = (base.loc[base["mseries"] == k, ["date", "asof", "matkey", "value"]]
              .sort_values("date").reset_index(drop=True) for k in (1, 2))
    if contract == "front":
        return m1

    expiry = m1["matkey"].map(load_barchart_expiries()[ticker])
    if expiry.isna().any():
        raise KeyError(f"{ticker}: no expiry date for {sorted(set(m1.loc[expiry.isna(), 'matkey']))}.")
    scheduled = np.busday_offset(expiry.astype("datetime64[ns]").to_numpy().astype("datetime64[D]"),
                                 -ROLL_BUSINESS_DAYS_BEFORE_LTD, roll="backward")
    # roll day = that day, or the last trading day before it
    dates = m1["date"].to_numpy()
    position = np.searchsorted(dates, scheduled.astype("datetime64[ns]"), side="right") - 1
    rolled = dates >= dates[np.clip(position, 0, None)]
    later = m1[["date"]].merge(m2, on="date", how="left", validate="one_to_one")
    if later.loc[rolled, "value"].isna().any():
        raise ValueError(f"{ticker}: no M2 price on {later.loc[rolled & later['value'].isna(), 'date'].iloc[0]:{DATE_FMT}}.")
    return m1.where(~pd.Series(rolled), later)


def _diff_same_month(front: pd.DataFrame, diff: pd.DataFrame) -> pd.DataFrame:
    """front + columns diff, diff_asof, filled. Forward fill stays inside one contract month."""
    quotes = diff[["date", "matkey", "value", "asof"]].rename(
        columns={"value": "diff", "asof": "diff_asof"}
    )
    quotes["diff_date"] = quotes["date"]
    # last quote on or before the date, looked up separately for each matkey
    out = pd.merge_asof(front, quotes.sort_values("date"), on="date", by="matkey")
    out["filled"] = out["diff"].notna() & (out["diff_date"] < out["date"])
    return out


def _load_wcs_discount(file_name: str) -> pd.Series:
    """Monthly WCS Hardisty - WTI, USD/bbl, indexed by TRADING month (delivery month - 1)."""
    df = pd.read_csv(get_project_root() / "refining" / "extra_data" / file_name, dtype={"delivery_month": str})
    if set(df["uom"]) != {UOM}:
        raise ValueError(f"{file_name}: expected {UOM}, found {sorted(set(df['uom']))}")
    delivery = pd.PeriodIndex(pd.to_datetime(df["delivery_month"], format="%m%Y"), freq="M")
    return pd.Series((df["wcs_hardisty"] - df["wti"]).values, index=delivery - 1).sort_index()


def _daily_drivers(spec: dict, front: pd.DataFrame, source: str) -> pd.DataFrame:
    """front + one column per driver, USD/bbl vs the base, same contract month."""
    out = front.copy()
    for ticker, driver in spec["drivers"].items():
        leg = _diff_same_month(front, _load_outright(ticker, source))
        value = leg["diff"] - front["value"] if driver["minus_base"] else leg["diff"]
        # A base price <= 0 (20-04-2020) makes the spread meaningless: keep the previous one.
        out[ticker] = value.where(front["value"] > 0).ffill()
        out["asof"] = out["asof"].combine(leg["diff_asof"].fillna(out["asof"]), max)
    return out


def _price_wcs_proxy(name: str, spec: dict, front: pd.DataFrame, m1: pd.DataFrame, source: str) -> pd.DataFrame:
    """Base + WCS discount + beta x (driver - driver average over the WCS month) + add.
    The averages always come from CL M1 (m1), so front and roll share the same ones."""
    discount = _load_wcs_discount(spec["wcs_file"])
    out, on_m1 = (_daily_drivers(spec, f, source).dropna(subset=list(spec["drivers"])) for f in (front, m1))
    month = out["date"].dt.to_period("M")
    out = out[month >= discount.index.min()]
    month = month[out.index]

    # WCS month used on each day: its own trading month, else the last published one.
    known = pd.Series(discount.index, index=discount.index)
    anchor = month.map(known.reindex(pd.period_range(month.min(), month.max(), freq="M")).ffill())

    out["value"] = out["value"] + anchor.map(discount).astype(float)
    for ticker, driver in spec["drivers"].items():
        average = on_m1[ticker].groupby(on_m1["date"].dt.to_period("M")).mean()
        out["value"] += driver["beta"] * (out[ticker] - anchor.map(average).astype(float))
    out["value"] += sum(spec.get("add", {}).values())
    out["filled"] = anchor != month
    out["low_confidence"] = out["date"] < pd.Timestamp(spec["low_confidence_before"])

    print(f"  {name}: {len(out):,} days, {out['date'].min():%d-%m-%Y} to "
          f"{out['date'].max():%d-%m-%Y} | WCS known to trading month {discount.index.max().strftime('%m-%Y')}, "
          f"{out['filled'].sum()} days forward filled")
    return out.assign(crude=name, uom=UOM, assumed=bool(spec["assumed"]))


def _price_crude(name: str, spec: dict, front: pd.DataFrame, m1: pd.DataFrame, source: str) -> pd.DataFrame:
    """One crude: base + market diff (`diff`) or the WCS proxy (`wcs_file`)."""
    if ("diff" in spec) == ("wcs_file" in spec):
        raise ValueError(f"{name}: crude spec needs exactly one of diff / wcs_file.")
    if "wcs_file" in spec:
        return _price_wcs_proxy(name, spec, front, m1, source)

    out = _diff_same_month(front, _load_outright(spec["diff"], source))
    out["value"] = out["value"] + out["diff"]
    out["asof"] = out[["asof", "diff_asof"]].max(axis=1)
    out = out.dropna(subset=["value"])      # only days before the first quote of the diff
    filled_days = ", ".join(out.loc[out["filled"], "date"].dt.strftime(DATE_FMT))
    print(f"  {name}: {len(out):,} days, {out['date'].min():%d-%m-%Y} to "
          f"{out['date'].max():%d-%m-%Y} | {spec['diff']}, {out['filled'].sum()} filled "
          f"({filled_days or 'none'})")
    return out.assign(crude=name, uom=UOM, assumed=bool(spec["assumed"]), low_confidence=False)


def build_crude_prices(cfg: dict, contract: str = "front") -> pd.DataFrame:
    """crude_prices config block -> long table, newest date first."""
    source = cfg["source"]
    base = _load_outright(cfg["base"], source)
    front, m1 = (_contract_month(base, cfg["base"], c) for c in (contract, "front"))
    frames = [_price_crude(name, spec, front, m1, source) for name, spec in cfg["crudes"].items()]

    # Common start: the first day on which every crude has a price.
    start = max(frame["date"].min() for frame in frames)
    prices = pd.concat(frames, ignore_index=True)
    prices = prices[prices["date"] >= start]
    prices = prices.sort_values(["date", "crude"], ascending=[False, True])

    prices["valuedate"] = prices["date"].dt.strftime(DATE_FMT)
    prices["asof"] = prices["asof"].dt.strftime(DATE_FMT)
    prices["value"] = prices["value"].round(4)
    return prices[CRUDE_COLUMNS].reset_index(drop=True)


def run_crude_prices() -> pd.DataFrame:
    """CL + diffs + WCS proxy -> crude_prices.parquet, front and roll. Returns front."""
    tables = {}
    for contract in CONTRACTS:
        print(f"Crude prices, {contract} contract")
        prices = tables[contract] = build_crude_prices(load_refining_cfg()["crude_prices"], contract)
        path = price_folder(contract) / "crude_prices.parquet"
        save_formatted_parquet(prices, path, CRUDE_COLUMNS)
        print(f"  {len(prices):,} rows ({prices['crude'].nunique()} crudes) -> {path}")
    return tables["front"]


if __name__ == "__main__":
    run_crude_prices()
