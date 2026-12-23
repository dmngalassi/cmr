"""Daily prices of the intermediate streams of the refinery model (REFINERY_HYP.md, section 1.3).

Mental model: use a market price when there is one, otherwise work back from the product the
stream becomes. All prices are for the contract month of CL M1 (matkey), like the final products.
    swap   : LSR, NAPHTHA, FCC_C4       price of a swap at the CL month
    mix    : all the others             sum of weight x price of other products or streams, then
        - RIN cost      (minus_rin)     when the starting price is US gasoline or ULSD
        - treating cost (treat)         what a hydrotreater spends to clean the stream
        cutter          (cutter)        VR is too thick: (fuel oil - share x gasoil) / (1 - share)

Treating cost, USD/t = hydrogen + energy + chemicals of the unit, read from margin_model. It depends
only on Henry Hub and fixed numbers, never on product prices, so prices cannot feed back into it.

LS / HS = below / above 0.5 % sulphur. WTI residues are LS, Mars and Cold Lake HS.

Example, 18-12-2026 (matkey 012027): ULSD 134.84, RIN 12.7, Henry Hub 3.29
    GASOIL = 134.84 - 12.7 - 1.5                 = 120.6
    VR_HS  = (HSFO 65.65 - 0.25 x 120.6) / 0.75  = 47.3

Input : data/refining/{final_products,rin_cost}.parquet, data/eia/spot/raw.parquet (Henry Hub)
        data/prices/<source>/{C5_MB,NAP_NWE,IC4_MB}/px/fixed/outright.parquet
Output: data/refining/intermediates.parquet and data/refining/roll/intermediates.parquet
        (front and roll contract, see crude_prices.py; derived, rewritten each run)

Run from the repo root, after final_products and rin_cost:  python -m refining.intermediates
"""

from __future__ import annotations

import pandas as pd

from refining.crude_prices import CONTRACTS, DATE_FMT, UOM, _diff_same_month, price_folder
from refining.mass_balance import M3_PER_BBL, load_refining_cfg
from utils.paths import get_data_root, get_px_root
from utils.savers import save_formatted_parquet


INTERMEDIATE_COLUMNS = ["valuedate", "asof", "stream", "matkey", "value", "uom", "assumed", "filled"]
GAL_PER_BBL = 42
# Every priced item inside this module: date index, columns value, filled, asof (datetime).


def _load_final_products(contract: str) -> tuple[dict, pd.DataFrame]:
    """product -> priced item, and front = one row per date with the CL contract month."""
    df = pd.read_parquet(price_folder(contract) / "final_products.parquet")
    df["date"] = pd.to_datetime(df["valuedate"], format=DATE_FMT)
    df["asof"] = pd.to_datetime(df["asof"], format=DATE_FMT)
    df = df.sort_values("date")
    items = {name: rows.set_index("date")[["value", "filled", "asof"]]
             for name, rows in df[df["uom"] == UOM].groupby("product")}
    front = df.drop_duplicates("date")[["date", "asof", "matkey"]].reset_index(drop=True)
    return items, front


def _load_rin_cost() -> pd.DataFrame:
    """RIN cost, USD/bbl, as a priced item."""
    df = pd.read_parquet(get_data_root() / "refining" / "rin_cost.parquet")
    df["asof"] = pd.to_datetime(df["asof"], format=DATE_FMT)
    df.index = pd.DatetimeIndex(pd.to_datetime(df["valuedate"], format=DATE_FMT), name="date")
    return df[["value", "filled", "asof"]].sort_index()


def _load_henry_hub(series_id: str, dates: pd.DatetimeIndex) -> pd.DataFrame:
    """Henry Hub spot, USD/MMBtu, forward filled on days without an EIA price."""
    raw = pd.read_parquet(get_data_root() / "eia" / "spot" / "raw.parquet")
    raw = raw[raw["series_id"] == series_id]
    raw.index = pd.DatetimeIndex(pd.to_datetime(raw["valuedate"], format=DATE_FMT), name="date")
    out = pd.DataFrame({"value": raw["value"], "asof": pd.to_datetime(raw["asof"], format=DATE_FMT)}).sort_index()
    full = out.reindex(out.index.union(dates)).ffill().reindex(dates)
    full["filled"] = ~dates.isin(out.index)
    return full


def _treating_cost(unit: str, gas: pd.Series, cfg: dict) -> pd.Series:
    """USD per t of feed: hydrogen + energy + chemicals. gas: Henry Hub, USD/MMBtu."""
    model, streams = cfg["margin_model"], cfg["price_deck"]["streams"]
    h2_usd_t = gas * streams["hydrogen"]["hh_mmbtu_per_t"] + streams["hydrogen"]["add_usd_t"]
    fuel_usd_gj = (gas * streams["fuel_gas"]["hh_mmbtu_per_t"] + streams["fuel_gas"]["add_usd_t"]) / model["fuel_gas_gj_per_t"]
    h2_share = model["modes"]["normal"]["yields"][unit]["h2_wt"] / 100
    return h2_share * h2_usd_t + model["units"][unit]["energy_gj_t"] * fuel_usd_gj + model["units"][unit]["var_opex_usd_t"]


def _price_swap(ticker: str, front: pd.DataFrame, source: str) -> tuple[pd.DataFrame, str]:
    """Swap at the CL month, in USD/bbl, or in USD/t if that is how it is quoted."""
    path = get_px_root(ticker, source) / "fixed" / "outright.parquet"
    df = pd.read_parquet(path, columns=["valuedate", "asof", "matkey", "value", "uom"]).dropna(subset=["value"])
    factors = {"USD/gal": GAL_PER_BBL, "USD/bbl": 1, "USD/t": 1}
    uoms = set(df["uom"])
    if len(uoms) != 1 or not uoms <= set(factors):
        raise ValueError(f"{ticker}: expected one unit of {list(factors)}, found {sorted(uoms)}")
    quoted = uoms.pop()
    df["value"] = df["value"] * factors[quoted]
    df["date"] = pd.to_datetime(df["valuedate"], format=DATE_FMT)
    df["asof"] = pd.to_datetime(df["asof"], format=DATE_FMT)
    leg = _diff_same_month(front, df).set_index("date")
    out = pd.DataFrame({"value": leg["diff"], "filled": leg["filled"], "asof": leg["diff_asof"]})
    return out, "USD/t" if quoted == "USD/t" else UOM


def _price_mix(name: str, spec: dict, items: dict, rin: pd.DataFrame, gas: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Weighted sum of priced items, minus RIN and treating cost, corrected for the cutter stock."""
    cutter = spec.get("cutter")
    needed = list(spec["mix"]) + ([cutter["stream"]] if cutter else [])
    unknown = [item for item in needed if item not in items]
    if unknown:
        raise KeyError(f"{name}: {unknown} not priced in USD/bbl yet. Put them above {name} in the yaml.")

    inputs = [items[item] for item in needed]
    value = sum(weight * items[item]["value"] for item, weight in spec["mix"].items())
    if spec.get("minus_rin", False):
        value = value - rin["value"]
        inputs.append(rin)
    if "treat" in spec:
        cost_usd_t = _treating_cost(spec["treat"]["unit"], gas["value"], cfg)
        value = value - cost_usd_t * spec["treat"]["density"] * M3_PER_BBL
        inputs.append(gas)
    if cutter:
        value = (value - cutter["share"] * items[cutter["stream"]]["value"]) / (1 - cutter["share"])

    return pd.DataFrame({
        "value": value,
        "filled": pd.concat([item["filled"] for item in inputs], axis=1).any(axis=1),
        "asof": pd.concat([item["asof"] for item in inputs], axis=1).max(axis=1),
    })


def build_intermediates(cfg: dict, contract: str = "front") -> pd.DataFrame:
    """Full refining config -> long table, newest date first."""
    block = cfg["intermediates"]
    items, front = _load_final_products(contract)
    dates = pd.DatetimeIndex(front["date"], name="date")
    rin = _load_rin_cost().reindex(dates)
    if rin["value"].isna().any():
        raise ValueError("rin_cost.parquet does not cover all dates. Run refining.rin_cost again.")
    gas = _load_henry_hub(cfg["price_deck"]["henry_hub"], dates)

    frames = []
    for name, spec in block["streams"].items():
        if ("swap" in spec) == ("mix" in spec):
            raise ValueError(f"{name}: stream spec needs exactly one of swap / mix.")
        if "swap" in spec:
            out, uom = _price_swap(spec["swap"], front, block["source"])
        else:
            out, uom = _price_mix(name, spec, items, rin, gas, cfg), UOM
        if uom == UOM:
            items[name] = out                           # later streams can use it
        print(f"  {name:<13}{out['value'].notna().sum():,} days | {int(out['filled'].sum())} filled, "
              f"last {out['value'].iloc[-1]:.2f} {uom}")
        frames.append(out.reset_index().assign(stream=name, uom=uom, assumed=bool(spec["assumed"])))

    prices = pd.concat(frames, ignore_index=True).dropna(subset=["value"])
    prices = prices.merge(front[["date", "matkey"]], on="date")
    prices = prices.sort_values(["date", "stream"], ascending=[False, True])
    prices["valuedate"] = prices["date"].dt.strftime(DATE_FMT)
    prices["asof"] = prices["asof"].dt.strftime(DATE_FMT)
    prices["value"] = prices["value"].round(4)
    return prices[INTERMEDIATE_COLUMNS].reset_index(drop=True)


def run_intermediates() -> pd.DataFrame:
    """Final products + RIN cost + swaps -> intermediates.parquet, front and roll. Returns front."""
    tables = {}
    for contract in CONTRACTS:
        print(f"Intermediate prices, {contract} contract")
        prices = tables[contract] = build_intermediates(load_refining_cfg(), contract)
        path = price_folder(contract) / "intermediates.parquet"
        save_formatted_parquet(prices, path, INTERMEDIATE_COLUMNS)
        print(f"  {len(prices):,} rows ({prices['stream'].nunique()} streams) -> {path}")
    return tables["front"]


if __name__ == "__main__":
    run_intermediates()
