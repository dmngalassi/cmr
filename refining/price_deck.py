"""Daily price deck of the refinery margin model: one price per stream (REFINERY_HYP.md, section 1).

Mental model: the prices are built by the scripts before this one. The deck only says which price
each stream of the mass balance uses (price_deck block in config/refining.yaml):
    price              crude, products and intermediates, USD/bbl (NAPHTHA and PETCOKE in USD/t)
    price + aki        gasoline component = price + (AKI - 87) x octane value of the day
    usd_t              fixed USD/t (streams without a market price)
    hh_mmbtu_per_t     utilities, USD/t = Henry Hub x MMBtu per t + add_usd_t

Some streams have a different price by crude or by mode (ar_ls / ar_hs, reformate_96 / reformate_100).
All the versions are in the deck, margins.py picks one (price_deck.pick).
USD/bbl -> USD/t needs the density of the stream, which depends on the crude: also in margins.py.

Example, 14-02-2025: GASOLINE 89.60, octane value 2.22
    alkylate = 89.60 + (93.8 - 87) x 2.22 = 104.7 USD/bbl

Input : data/refining/{crude_prices,final_products,intermediates,rin_cost,octane_value}.parquet
        data/eia/spot/raw.parquet (Henry Hub)
Output: data/refining/price_deck.parquet and data/refining/roll/price_deck.parquet
        (front and roll contract, see crude_prices.py; derived, rewritten each run)

Run from the repo root, after the five price scripts:  python -m refining.price_deck
"""

from __future__ import annotations

import pandas as pd

from refining.crude_prices import CONTRACTS, DATE_FMT, UOM, price_folder
from refining.intermediates import _load_henry_hub
from refining.mass_balance import load_refining_cfg
from utils.savers import save_formatted_parquet


DECK_COLUMNS = ["valuedate", "asof", "matkey", "stream", "usd_bbl", "usd_t", "assumed", "filled"]
# table -> column with the name of the price
PRICE_TABLES = {"crude_prices": "crude", "final_products": "product", "intermediates": "stream"}
# Every priced item inside this module: date index, columns value, asof (datetime), assumed, filled.


def _load(table: str, contract: str = "front") -> pd.DataFrame:
    df = pd.read_parquet(price_folder(contract) / f"{table}.parquet")
    df["date"] = pd.to_datetime(df["valuedate"], format=DATE_FMT)
    df["asof"] = pd.to_datetime(df["asof"], format=DATE_FMT)
    return df


def _load_prices(contract: str) -> tuple[dict[str, tuple[pd.DataFrame, str]], pd.Series]:
    """name -> (priced item, uom) of every crude, product and intermediate, and matkey by date.
    Stops if two tables use a different contract month on the same day."""
    items, months = {}, []
    for table, key in PRICE_TABLES.items():
        df = _load(table, contract)
        months.append(df[["date", "matkey"]].drop_duplicates())
        for name, rows in df.groupby(key):
            if name in items:
                raise ValueError(f"'{name}' is in two price tables.")
            items[name] = (rows.set_index("date")[["value", "asof", "assumed", "filled"]].sort_index(),
                           rows["uom"].iloc[0])
    months = pd.concat(months).drop_duplicates()
    if months["date"].duplicated().any():
        day = months.loc[months["date"].duplicated(), "date"].min()
        raise ValueError(f"The price tables have different contract months on {day:{DATE_FMT}}. Run them all again.")
    return items, months.set_index("date")["matkey"]


def _stream_price(name: str, spec: dict, prices: dict, octane: pd.DataFrame, gas: pd.DataFrame,
                  regular_aki: float) -> tuple[pd.DataFrame, str]:
    """(priced item, uom) of one stream of the deck."""
    if "price" in spec:
        if spec["price"] not in prices:
            raise KeyError(f"{name}: price '{spec['price']}' not found. Available: {sorted(prices)}")
        item, uom = prices[spec["price"]]
        if "aki" not in spec:
            return item, uom
        if uom != UOM:
            raise ValueError(f"{name}: the octane value needs a price in {UOM}.")
        oct_day = octane.reindex(item.index)
        return pd.DataFrame({
            "value": item["value"] + (spec["aki"] - regular_aki) * oct_day["value"],
            "asof": pd.concat([item["asof"], oct_day["asof"]], axis=1).max(axis=1),
            "assumed": True,
            "filled": item["filled"] | oct_day["filled"],
        }), uom
    if "usd_t" in spec:
        return pd.DataFrame({"value": float(spec["usd_t"]), "asof": gas["asof"], "assumed": True,
                             "filled": False}, index=gas.index), "USD/t"
    if "hh_mmbtu_per_t" in spec:
        value = gas["value"] * spec["hh_mmbtu_per_t"] + spec.get("add_usd_t", 0)
        return gas.assign(value=value, assumed=True), "USD/t"
    raise ValueError(f"{name}: price spec needs one of price / usd_t / hh_mmbtu_per_t.")


def build_price_deck(cfg: dict, contract: str = "front") -> pd.DataFrame:
    """Full refining config -> long table, newest date first."""
    block = cfg["price_deck"]
    prices, matkey = _load_prices(contract)
    rin, octane = (_load(t).set_index("date").sort_index() for t in ("rin_cost", "octane_value"))
    prices["RIN"] = (rin.assign(assumed=False)[["value", "asof", "assumed", "filled"]], UOM)
    dates = pd.DatetimeIndex(prices["GASOLINE"][0].index, name="date")
    gas = _load_henry_hub(block["henry_hub"], dates)

    frames = []
    for name, spec in block["streams"].items():
        item, uom = _stream_price(name, spec, prices, octane, gas, cfg["octane_value"]["regular_aki"])
        item = item.reindex(dates)
        if item["value"].isna().any():
            raise ValueError(f"{name}: no price on {item.index[item['value'].isna()][0]:{DATE_FMT}}.")
        column, other = ("usd_bbl", "usd_t") if uom == UOM else ("usd_t", "usd_bbl")
        frames.append(item.rename(columns={"value": column}).assign(**{other: float("nan")}, stream=name).reset_index())

    deck = pd.concat(frames, ignore_index=True).sort_values(["date", "stream"], ascending=[False, True])
    deck["matkey"] = deck["date"].map(matkey)
    deck["valuedate"] = deck["date"].dt.strftime(DATE_FMT)
    deck["asof"] = deck["asof"].dt.strftime(DATE_FMT)
    deck[["usd_bbl", "usd_t"]] = deck[["usd_bbl", "usd_t"]].round(4)
    deck[["assumed", "filled"]] = deck[["assumed", "filled"]].astype(bool)
    print(f"  {len(dates):,} days, {dates.min():{DATE_FMT}} to {dates.max():{DATE_FMT}}")
    return deck[DECK_COLUMNS].reset_index(drop=True)


def run_price_deck() -> pd.DataFrame:
    """Price tables of the refinery model -> price_deck.parquet, front and roll. Returns front."""
    tables = {}
    for contract in CONTRACTS:
        print(f"Price deck, {contract} contract")
        deck = tables[contract] = build_price_deck(load_refining_cfg(), contract)
        path = price_folder(contract) / "price_deck.parquet"
        save_formatted_parquet(deck, path, DECK_COLUMNS)
        print(f"  {len(deck):,} rows ({deck['stream'].nunique()} streams) -> {path}")
    return tables["front"]


if __name__ == "__main__":
    run_price_deck()
