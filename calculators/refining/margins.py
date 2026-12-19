"""Daily unit and refinery margins: static balance x daily price deck.

Mental model, per unit u and day d (USD on the 100 t basis):
    gross_u  = sum(out t x USD/t) - sum(in t x USD/t)      (H2 and fuel gas at transfer prices)
             + sales adjustment (below)
    energy_u = energy_gj_t x feed_t x gas USD/GJ             (gas USD/GJ = fuel_gas USD/t / 48)
    cash_u   = gross_u - energy_u - var_opex_usd_t x feed_t
    net_u    = cash_u - fixed_u   (fixed = config USD/t crude x basis, split by Nelson x feed)

Sales adjustment: a stream that leaves the refinery unprocessed is worth its
market (sale) price, not its transfer price:
  - intermediates listed in price_deck.sales (e.g. atm residue in a hydroskimmer
    -> LSFO or HSFO by sulphur, naphtha -> naphtha price);
  - a net H2 surplus -> burned as fuel (h2_fuel_gj_per_t x gas USD/GJ).
The difference (sale - transfer) x tonnes sold is booked to the producing
units pro rata, so the units still add up to the refinery (checked every run).

Inputs : data/refining/price_deck.parquet
         data/refining/<config>/<mode>/<crude>/unit_balance.parquet
Outputs: data/refining/<config>/<mode>/<crude>/unit_margins.parquet
         data/refining/<config>/<mode>/<crude>/refinery_margin.parquet
"""

from __future__ import annotations

import pandas as pd

from calculators.refining.mass_balance import (
    M3_PER_BBL, assay_yields, bbl, load_refining_cfg, output_dir, resolve_mode,
)
from utils.paths import get_data_root
from utils.savers import save_formatted_parquet


DATE_FMT = "%d-%m-%Y"
TOL = 1e-9
UNIT_COLUMNS = ["valuedate", "asof", "unit", "feed_t", "gross", "energy", "var_opex",
                "cash", "fixed", "net", "net_usd_bbl_crude"]
REFINERY_COLUMNS = ["valuedate", "asof", "crude_usd_bbl", "products_usd_bbl", "gross_usd_bbl",
                    "cash_usd_bbl", "net_usd_bbl", "h2_import_t", "ng_bought_gj"]


def _deck_wide(deck: pd.DataFrame, col: str) -> pd.DataFrame:
    d = deck.assign(date=pd.to_datetime(deck["valuedate"], format=DATE_FMT))
    return d.pivot(index="date", columns="stream", values=col)


def _to_usd_t(usd_bbl: pd.Series, usd_t: pd.Series, density: float) -> pd.Series:
    """USD/t of a stream: the deck's USD/t if given, else USD/bbl / (density x 0.158987)."""
    if usd_t.notna().any():
        return usd_t
    return usd_bbl / (density * M3_PER_BBL)


def _sale_stream(spec: dict, s_wt: float | None, stream: str) -> str:
    """Deck stream whose price applies when `stream` is sold unprocessed."""
    if "price" in spec:
        return spec["price"]
    rule = spec["by_sulphur"]
    if s_wt is None:
        print(f"  WARNING {stream}: no sulphur in assay, sold as '{rule['high']}'.")
        return rule["high"]
    return rule["low"] if s_wt < rule["max_s"] else rule["high"]


def build_margins(balance: pd.DataFrame, deck: pd.DataFrame, cfg: dict,
                  config: str, mode: str, crude: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    mm = cfg["margin_model"]
    # crude-specific price if the deck has one (stream crude_<name>), else the generic crude
    if f"crude_{crude}" in set(deck["stream"]):
        deck = deck[deck["stream"] != "crude"].replace({"stream": {f"crude_{crude}": "crude"}})
        print(f"  crude priced as crude_{crude}")

    densities = balance.groupby("stream")["density"].first()
    streams = sorted(balance["stream"].unique())
    units = list(dict.fromkeys(balance["unit"]))          # process order

    unpriced = sorted(set(streams) - set(deck["stream"]))
    if unpriced:
        raise KeyError(f"Streams with no price_deck entry: {unpriced}")

    usd_bbl, usd_t = _deck_wide(deck, "usd_bbl"), _deck_wide(deck, "usd_t")
    prices = pd.DataFrame({s: _to_usd_t(usd_bbl[s], usd_t[s], densities[s]) for s in streams})
    no_density = [s for s in streams if prices[s].isna().all()]
    if no_density:
        raise ValueError(f"Priced in USD/bbl but no density in the balance: {no_density}")

    # static side: net tonnes (out +, in -), feed (excl. H2), energy, opex
    signed = balance["t"].where(balance["direction"] == "out", -balance["t"])
    net_t = (balance.assign(net=signed)
             .pivot_table(index="unit", columns="stream", values="net", aggfunc="sum", fill_value=0.0)
             .reindex(index=units, columns=streams, fill_value=0.0))
    out_t = (balance[balance["direction"] == "out"]
             .pivot_table(index="unit", columns="stream", values="t", aggfunc="sum", fill_value=0.0)
             .reindex(index=units, columns=streams, fill_value=0.0))
    is_feed = (balance["direction"] == "in") & (balance["stream"] != "hydrogen")
    feed_t = balance[is_feed].groupby("unit")["t"].sum().reindex(units)

    ucfg = pd.DataFrame(mm["units"]).T.reindex(units)
    energy_gj = ucfg["energy_gj_t"].astype(float) * feed_t
    var_opex = ucfg["var_opex_usd_t"].astype(float) * feed_t
    weight = ucfg["nelson"].astype(float) * feed_t
    fixed_rate = mm["configs"][config].get("fixed_opex_usd_per_t_crude", mm["fixed_opex_usd_per_t_crude"])
    fixed = fixed_rate * mm["basis_t"] * weight / weight.sum()

    crude_t = mm["basis_t"]
    crude_bbl = bbl(crude_t, densities["crude"])
    gas_usd_gj = usd_t["fuel_gas"].reindex(prices.index) / mm["fuel_gas_gj_per_t"]   # also when no FG is made

    # daily gross at transfer prices: date x unit
    gross = prices @ net_t.T

    # sales adjustment for streams leaving the refinery unprocessed
    ref_net_t = net_t.sum(axis=0)
    _, _, _, props = assay_yields(mm["assays"][crude], resolve_mode(mm, mode))
    sales_cfg = cfg["price_deck"].get("sales", {})
    sale_prices = {}
    for stream, spec in sales_cfg.items():
        if stream in ref_net_t and ref_net_t[stream] > TOL:
            target = _sale_stream(spec, props.get(stream, {}).get("s"), stream)
            sale_prices[stream] = _to_usd_t(usd_bbl[target], usd_t[target], densities[stream])
            print(f"  {stream} sold unprocessed ({ref_net_t[stream]:.2f} t) at '{target}'")
    if "hydrogen" in ref_net_t and ref_net_t["hydrogen"] > TOL:
        sale_prices["hydrogen"] = mm["h2_fuel_gj_per_t"] * gas_usd_gj    # surplus H2 burned as fuel

    sales_adj = pd.Series(0.0, index=prices.index)
    for stream, sale_p in sale_prices.items():
        adj = ref_net_t[stream] * (sale_p - prices[stream])                 # USD per day
        share = out_t[stream] / out_t[stream].sum()
        gross = gross + adj.values[:, None] * share.values[None, :]
        sales_adj = sales_adj + adj

    energy = pd.DataFrame(gas_usd_gj.values[:, None] * energy_gj.values[None, :],
                          index=prices.index, columns=units)
    cash = gross - energy - var_opex
    net = cash - fixed

    asof = (deck.assign(date=pd.to_datetime(deck["valuedate"], format=DATE_FMT))
            .groupby("date")["asof"].first().reindex(prices.index))

    unit_tbl = pd.concat(
        {"gross": gross, "energy": energy, "cash": cash, "net": net}, axis=1
    ).stack(level=1, future_stack=True).reset_index()
    unit_tbl.columns = ["date", "unit"] + list(unit_tbl.columns[2:])
    unit_tbl["feed_t"] = unit_tbl["unit"].map(feed_t)
    unit_tbl["var_opex"] = unit_tbl["unit"].map(var_opex)
    unit_tbl["fixed"] = unit_tbl["unit"].map(fixed)
    unit_tbl["net_usd_bbl_crude"] = unit_tbl["net"] / crude_bbl
    unit_tbl["asof"] = unit_tbl["date"].map(asof)
    unit_tbl["_order"] = unit_tbl["unit"].map({u: i for i, u in enumerate(units)})
    unit_tbl = unit_tbl.sort_values(["date", "_order"], ascending=[False, True])

    # refinery level, computed directly from net streams as a reconciliation check
    direct_gross = prices @ ref_net_t + sales_adj
    if (direct_gross - gross.sum(axis=1)).abs().max() > 1e-6:
        raise ValueError("Unit gross margins do not add up to the refinery gross margin.")

    fg_made_t = balance.loc[(balance["stream"] == "fuel_gas") & (balance["direction"] == "out"), "t"].sum()
    ref = pd.DataFrame(index=prices.index)
    ref["crude_usd_bbl"] = prices["crude"] * crude_t / crude_bbl
    ref["products_usd_bbl"] = (direct_gross + prices["crude"] * crude_t) / crude_bbl
    ref["gross_usd_bbl"] = gross.sum(axis=1) / crude_bbl
    ref["cash_usd_bbl"] = cash.sum(axis=1) / crude_bbl
    ref["net_usd_bbl"] = net.sum(axis=1) / crude_bbl
    ref["h2_import_t"] = -ref_net_t.get("hydrogen", 0.0)
    ref["ng_bought_gj"] = energy_gj.sum() - fg_made_t * mm["fuel_gas_gj_per_t"]
    ref["asof"] = asof
    ref = ref.sort_index(ascending=False).reset_index()
    ref = ref.rename(columns={ref.columns[0]: "date"})

    for tbl in (unit_tbl, ref):
        tbl["valuedate"] = tbl["date"].dt.strftime(DATE_FMT)
    num_u = [c for c in UNIT_COLUMNS if c not in ("valuedate", "asof", "unit")]
    num_r = [c for c in REFINERY_COLUMNS if c not in ("valuedate", "asof")]
    unit_tbl[num_u] = unit_tbl[num_u].astype(float).round(4)
    ref[num_r] = ref[num_r].astype(float).round(4)
    return (unit_tbl[UNIT_COLUMNS].reset_index(drop=True),
            ref[REFINERY_COLUMNS].reset_index(drop=True))


def run_refinery_margins(config: str | None = None, mode: str | None = None,
                         crude: str | None = None) -> pd.DataFrame:
    """balance x deck -> unit_margins.parquet + refinery_margin.parquet. Returns the refinery table."""
    cfg = load_refining_cfg()
    mm = cfg["margin_model"]
    config = config or mm["run"]["config"]
    mode = mode or mm["run"]["mode"]
    crude = crude or mm["run"]["crude"]
    print(f"Refinery margins: {config} / {mode} / {crude}")

    folder = output_dir(config, mode, crude)
    balance = pd.read_parquet(folder / "unit_balance.parquet")
    deck = pd.read_parquet(get_data_root() / "refining" / "price_deck.parquet")
    unit_tbl, ref = build_margins(balance, deck, cfg, config, mode, crude)

    save_formatted_parquet(unit_tbl, folder / "unit_margins.parquet", UNIT_COLUMNS)
    save_formatted_parquet(ref, folder / "refinery_margin.parquet", REFINERY_COLUMNS)
    last = ref.iloc[0]
    print(f"  {len(ref):,} days, last {last['valuedate']}: gross {last['gross_usd_bbl']:.2f} | "
          f"cash {last['cash_usd_bbl']:.2f} | net {last['net_usd_bbl']:.2f} USD/bbl crude")
    return ref


if __name__ == "__main__":
    run_refinery_margins()
