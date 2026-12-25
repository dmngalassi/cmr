"""Split the refinery margin into quantity x price terms (read-only, nothing is saved).

Mental model: the margin after RIN is a sum of terms, each one = quantity x price
    products, crude    barrels per barrel of crude x USD/bbl   (tonnes x USD/t if the price is in USD/t)
    energy, hydrogen   GJ or tonnes per barrel of crude x price of the day
    RIN                - barrels of gasoline and ULSD x RIN cost
    opex               fixed, USD per barrel of crude
The quantities come from the mass balance, so for one setup (config x mode x crude) they never change.

1. In time, one setup: only prices move
    change = quantity x (price today - price before), always on the same contract month
2. Between two setups A and B on the same prices of the day:
    yield effect = (qty B - qty A) x average of the two prices
    price effect = (price B - price A) x average of the two quantities
    yield + price = margin B - margin A, with nothing left over
   Prices differ between setups only for crude, residue, slurry (sulphur) and reformate (RON).

Example, WTI super complex normal: 0.247 bbl of ULSD per bbl of crude, so ULSD +2.00 USD/bbl -> margin +0.49.

Used by dashboard/dash_utils/refining_sections.py.
"""

from __future__ import annotations

import pandas as pd

from refining.margins import DATE_FMT, _deck_wide, _pick_prices
from refining.mass_balance import assay_yields, bbl, resolve_mode


TOL = 1e-9
# Order = order in the charts.
GROUPS = {
    "Crude": ["crude"],
    "Gasoline": ["isomerate", "reformate", "fcc_gasoline", "alkylate", "hc_light_naphtha"],
    "Diesel": ["ulsd_dht", "ulsd_hc"],
    "Jet": ["jet_kht", "jet_hc"],
    "LPG and naphtha": ["lpg", "fcc_c4", "lsr", "hsr", "treated_naphtha", "coker_naphtha",
                        "hc_heavy_naphtha", "wild_naphtha"],
    "Raw distillates": ["kero", "sr_gasoil", "lco", "vgo", "coker_gasoil", "uco"],
    "Fuel oil and residue": ["ar", "vr", "slurry"],
    "Petcoke": ["petcoke"],
    "Gas and hydrogen": ["fuel_gas", "hydrogen", "energy"],
    "RIN": ["rin"],
    "Opex": ["opex"],
}
NO_VALUE = ["fcc_coke", "h2s"]
GROUP_OF = {term: group for group, terms in GROUPS.items() for term in terms}


def net_streams(balance: pd.DataFrame) -> pd.Series:
    """Tonnes made minus used per stream, on the basis of the balance (crude is negative)."""
    signed = balance["t"].where(balance["direction"] == "out", -balance["t"])
    net = signed.groupby(balance["stream"]).sum()
    return net[net.abs() > 1e-5]          # the balance file is rounded to 6 decimals


def build_terms(balance: pd.DataFrame, deck: pd.DataFrame, cfg: dict,
                config: str, mode: str, crude: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(terms, prices). terms: index term, columns group, qty (per bbl of crude), unit.
    prices: index date, one column per term. (prices x qty).sum(axis=1) = net margin after RIN."""
    mm = cfg["margin_model"]
    mode_cfg = resolve_mode(mm, mode)
    _, _, _, props = assay_yields(mm["assays"][crude], mode_cfg)
    deck = _pick_prices(deck, cfg["price_deck"]["pick"], props, crude, mode_cfg)
    usd_bbl, usd_t = _deck_wide(deck, "usd_bbl"), _deck_wide(deck, "usd_t")

    density = balance.groupby("stream")["density"].first()
    net_t = net_streams(balance)
    crude_bbl = bbl(mm["basis_t"], density["crude"])
    gas_usd_gj = usd_t["fuel_gas"] / mm["fuel_gas_gj_per_t"]

    qty, prices, units = {}, {}, {}
    for stream, tonnes in net_t.items():
        if stream in NO_VALUE:
            continue
        if stream not in GROUP_OF:
            raise KeyError(f"'{stream}' has no group in refining/attribution.py.")
        if stream == "hydrogen" and tonnes > 0:          # surplus: burned as fuel, as in margins.py
            price, unit = mm["h2_fuel_gj_per_t"] * gas_usd_gj, "t"
        elif usd_t[stream].notna().any():
            price, unit = usd_t[stream], "t"
        else:
            price, unit = usd_bbl[stream], "bbl"
        amount = bbl(tonnes, density[stream]) if unit == "bbl" else tonnes
        qty[stream], prices[stream], units[stream] = amount / crude_bbl, price, unit

    is_feed = (balance["direction"] == "in") & (balance["stream"] != "hydrogen")
    feed_t = balance[is_feed].groupby("unit")["t"].sum()
    unit_cfg = pd.DataFrame(mm["units"]).T.astype(float).reindex(feed_t.index)
    fixed = mm["configs"][config].get("fixed_opex_usd_per_t_crude", mm["fixed_opex_usd_per_t_crude"])
    qty["energy"] = -(unit_cfg["energy_gj_t"] * feed_t).sum() / crude_bbl
    prices["energy"], units["energy"] = gas_usd_gj, "GJ"
    qty["opex"] = -((unit_cfg["var_opex_usd_t"] * feed_t).sum() + fixed * mm["basis_t"]) / crude_bbl
    prices["opex"], units["opex"] = pd.Series(1.0, index=usd_t.index), "USD"
    rin_bbl = sum(bbl(net_t[s], density[s]) for s in cfg["price_deck"]["rin_streams"] if s in net_t)
    if rin_bbl > TOL:
        qty["rin"], prices["rin"], units["rin"] = -rin_bbl / crude_bbl, usd_bbl["rin_cost"], "bbl"

    terms = pd.DataFrame({"qty": pd.Series(qty), "unit": pd.Series(units)})
    terms.insert(0, "group", terms.index.map(GROUP_OF))
    terms.index.name = "term"
    return terms, pd.DataFrame(prices)[terms.index].sort_index()


def group_values(terms: pd.DataFrame, values: pd.DataFrame) -> pd.DataFrame:
    """Sum the columns of `values` (one per term) by group, in the order of GROUPS."""
    grouped = values.T.groupby(terms["group"]).sum().T
    return grouped[[g for g in GROUPS if g in grouped.columns]]


def roll_days(roll_deck: pd.DataFrame) -> pd.Series:
    """True on the days when the rolled contract changes. Index: date."""
    contract = roll_deck.drop_duplicates("valuedate").set_index("valuedate")["matkey"]
    contract.index = pd.to_datetime(contract.index, format=DATE_FMT)
    contract = contract.sort_index()
    return contract.ne(contract.shift()) & contract.shift().notna()


def same_contract_changes(front: pd.DataFrame, roll: pd.DataFrame, is_roll: pd.Series) -> pd.DataFrame:
    """Daily change of each price on one contract month. On a roll day the old contract is
    still in the front prices, so today = front and yesterday = roll. Same rule as radj_chg_usd_bbl."""
    today = roll.where(~is_roll.reindex(roll.index), front)
    return today - roll.shift()


def compare_setups(terms_a: pd.DataFrame, price_a: pd.Series,
                   terms_b: pd.DataFrame, price_b: pd.Series) -> pd.DataFrame:
    """Margin B - margin A by group: columns yield_effect, price_effect, total (USD/bbl of crude).
    A stream made by only one setup has the same price on both sides, so it is all yield effect."""
    names = terms_a.index.union(terms_b.index)
    qa, qb = terms_a["qty"].reindex(names, fill_value=0.0), terms_b["qty"].reindex(names, fill_value=0.0)
    pa, pb = price_a.reindex(names), price_b.reindex(names)
    pa, pb = pa.fillna(pb), pb.fillna(pa)
    out = pd.DataFrame({"yield_effect": (qb - qa) * (pa + pb) / 2,
                        "price_effect": (pb - pa) * (qa + qb) / 2})
    out = out.groupby(names.map(GROUP_OF)).sum()
    out = out.reindex([g for g in GROUPS if g in out.index])
    return out.assign(total=out.sum(axis=1))
