"""Daily crude prices for the refinery margin model (REFINERY_HYP.md, section 1.1).

Mental model: take CL M1, find the diff for the SAME contract month (matkey), add it.
    MEH  = CL M1 + HOU_CL[same matkey]
    MARS = CL M1 + MARS_CL[same matkey]
    CLK  = CL M1 - 20 + 8.8          (fixed numbers, config/refining.yaml)

Why matkey and not mseries: CL expires a few days before the diffs. In those days CL M1
is already the next month, which is still M2 for the diffs.

Missing diff: forward filled from the last value of the same contract month, never from
another month. Those rows have filled = True.

Example, 18-12-2026 (matkey 012027): CL 81.25, HOU_CL 1.25, MARS_CL -3.32
    MEH 82.50 | MARS 77.93 | CLK 70.05

Input : data/prices/<source>/{CL,HOU_CL,MARS_CL}/px/fixed/outright.parquet
Output: data/refining/crude_prices.parquet (derived, rewritten each run)

Run from the repo root:  python -m calculators.refining.crude_prices
"""

from __future__ import annotations

import pandas as pd

from calculators.refining.mass_balance import load_refining_cfg
from utils.paths import get_data_root, get_px_root
from utils.savers import save_formatted_parquet


CRUDE_COLUMNS = ["valuedate", "asof", "crude", "matkey", "value", "uom", "assumed", "filled"]
DATE_FMT = "%d-%m-%Y"
UOM = "USD/bbl"


def _load_outright(ticker: str, source: str) -> pd.DataFrame:
    """date, asof, matkey, mseries, value of one ticker. Raises if it is not in USD/bbl."""
    path = get_px_root(ticker, source) / "fixed" / "outright.parquet"
    df = pd.read_parquet(path, columns=["valuedate", "asof", "matkey", "mseries", "value", "uom"])
    if set(df["uom"]) != {UOM}:
        raise ValueError(f"{ticker}: expected {UOM}, found {sorted(set(df['uom']))}")
    df["date"] = pd.to_datetime(df["valuedate"], format=DATE_FMT)
    df["asof"] = pd.to_datetime(df["asof"], format=DATE_FMT)
    return df.dropna(subset=["value"])


def _front_month(base: pd.DataFrame) -> pd.DataFrame:
    """M1 of the base crude, one row per date. Its matkey is the contract month of that day."""
    m1 = base.loc[base["mseries"] == 1, ["date", "asof", "matkey", "value"]]
    return m1.sort_values("date").reset_index(drop=True)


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


def _price_crude(name: str, spec: dict, front: pd.DataFrame, source: str) -> pd.DataFrame:
    """One crude: base + market diff (`diff`) or base + fixed adjustments (`add`)."""
    if ("diff" in spec) == ("add" in spec):
        raise ValueError(f"{name}: crude spec needs exactly one of diff / add.")

    if "add" in spec:
        out = front.assign(filled=False)
        out["value"] = out["value"] + sum(spec["add"].values())
        note = " ".join(f"{k} {v:+}" for k, v in spec["add"].items())
    else:
        out = _diff_same_month(front, _load_outright(spec["diff"], source))
        out["value"] = out["value"] + out["diff"]
        out["asof"] = out[["asof", "diff_asof"]].max(axis=1)
        out = out.dropna(subset=["value"])      # only days before the first quote of the diff
        filled_days = ", ".join(out.loc[out["filled"], "date"].dt.strftime(DATE_FMT))
        note = f"{spec['diff']}, {out['filled'].sum()} filled ({filled_days or 'none'})"

    print(f"  {name}: {len(out):,} days, {out['date'].min():%d-%m-%Y} to "
          f"{out['date'].max():%d-%m-%Y} | {note}")
    return out.assign(crude=name, uom=UOM, assumed=bool(spec["assumed"]))


def build_crude_prices(cfg: dict) -> pd.DataFrame:
    """crude_prices config block -> long table, newest date first."""
    source = cfg["source"]
    front = _front_month(_load_outright(cfg["base"], source))
    frames = [_price_crude(name, spec, front, source) for name, spec in cfg["crudes"].items()]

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
    """CL + diffs -> data/refining/crude_prices.parquet"""
    print("Crude prices")
    prices = build_crude_prices(load_refining_cfg()["crude_prices"])
    path = get_data_root() / "refining" / "crude_prices.parquet"
    save_formatted_parquet(prices, path, CRUDE_COLUMNS)
    print(f"  {len(prices):,} rows ({prices['crude'].nunique()} crudes) -> {path}")
    return prices


if __name__ == "__main__":
    run_crude_prices()
