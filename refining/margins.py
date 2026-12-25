"""Daily unit and refinery margins: static balance x daily price deck.

Mental model, per unit u and day d (USD on the 100 t basis):
    gross_u  = sum(out t x USD/t) - sum(in t x USD/t)      (H2 and fuel gas at transfer prices)
             + sales adjustment (below)
    energy_u = energy_gj_t x feed_t x gas USD/GJ             (gas USD/GJ = fuel_gas USD/t / 48)
    cash_u   = gross_u - energy_u - var_opex_usd_t x feed_t
    net_u    = cash_u - fixed_u   (fixed = config USD/t crude x basis, split by Nelson x feed)

Every stream has one price, used both between units and when it is sold: the prices of
the intermediates are already market prices or are worked back from one. Only exception,
the sales adjustment: a net H2 surplus is burned as fuel (h2_fuel_gj_per_t x gas USD/GJ).
The difference (fuel - H2 price) x tonnes is booked to the producing units pro rata, so
the units still add up to the refinery (checked every run).

RIN: the prices of US gasoline and ULSD include the RIN cost, which the refinery pays back:
    net after RIN = net - RIN cost of the day x barrels of gasoline and ULSD made / barrels of crude
Example, WTI super complex, 14-02-2025: 13.64 - 4.58 x 0.650 = 13.64 - 2.98 = 10.67 USD/bbl.
Only at refinery level: it is a cost of selling, not of one unit.

Roll-adjusted margin (refinery level, after RIN): net_after_rin_usd_bbl is the real margin, on the
contract month of CL M1. When the month changes it jumps, even if the market does not move. So:
    roll day  = 3 weekdays before CL expires, everything moves to the next month together
    gap       = margin on the new month - margin on the old month, both on the roll day
    radj      = margin + all the gaps after that day     (last value = real margin of the rolled month)
    radj_chg  = daily change of radj = always the same contract month on both days
Use radj_chg for signals and volatility. The level of radj has no meaning, only its changes.

Inputs : data/refining/price_deck.parquet, data/refining/roll/price_deck.parquet
         data/refining/<config>/<mode>/<crude>/unit_balance.parquet
Outputs: data/refining/<config>/<mode>/<crude>/unit_margins.parquet
         data/refining/<config>/<mode>/<crude>/refinery_margin.parquet
"""

from __future__ import annotations

import pandas as pd

from refining.crude_prices import price_folder
from refining.mass_balance import (
    M3_PER_BBL, assay_yields, bbl, load_refining_cfg, output_dir, resolve_mode,
)
from utils.savers import save_formatted_parquet


DATE_FMT = "%d-%m-%Y"
TOL = 1e-9
UNIT_COLUMNS = ["valuedate", "asof", "unit", "feed_t", "gross", "energy", "var_opex",
                "cash", "fixed", "net", "net_usd_bbl_crude"]
REFINERY_COLUMNS = ["valuedate", "asof", "matkey", "crude_usd_bbl", "products_usd_bbl", "gross_usd_bbl",
                    "cash_usd_bbl", "net_usd_bbl", "rin_usd_bbl", "net_after_rin_usd_bbl",
                    "h2_import_t", "ng_bought_gj", "radj_usd_bbl", "radj_chg_usd_bbl", "roll_day"]
ROLL_COLUMNS = ["radj_usd_bbl", "radj_chg_usd_bbl", "roll_day"]
ROLLED_MARGIN = "net_after_rin_usd_bbl"


def _deck_wide(deck: pd.DataFrame, col: str) -> pd.DataFrame:
    d = deck.assign(date=pd.to_datetime(deck["valuedate"], format=DATE_FMT))
    return d.pivot(index="date", columns="stream", values=col)


def _to_usd_t(usd_bbl: pd.Series, usd_t: pd.Series, density: float) -> pd.Series:
    """USD/t of a stream: the deck's USD/t if given, else USD/bbl / (density x 0.158987)."""
    if usd_t.notna().any():
        return usd_t
    return usd_bbl / (density * M3_PER_BBL)


def _pick_prices(deck: pd.DataFrame, pick: dict, props: dict, crude: str, mode_cfg: dict) -> pd.DataFrame:
    """Streams with a price by crude or by mode: keep the right version and give it the stream name.
    Mars, max_gasoline: crude_mars -> crude, ar_hs -> ar, reformate_100 -> reformate."""
    chosen = {"crude": f"crude_{crude}", "reformate": f"reformate_{mode_cfg['reformer_ron']}"}
    for stream, judged_on in pick["by_sulphur"].items():
        s_wt = props.get(judged_on, {}).get("s")
        if s_wt is None:
            raise KeyError(f"{stream}: no sulphur for '{judged_on}' in the assay of {crude}.")
        chosen[stream] = f"{stream}_{'ls' if s_wt < pick['max_s'] else 'hs'}"
    missing = sorted(set(chosen.values()) - set(deck["stream"]))
    if missing:
        raise KeyError(f"Streams {missing} not in the price deck.")
    print("  prices: " + ", ".join(chosen.values()))
    return deck.replace({"stream": {version: stream for stream, version in chosen.items()}})


def build_margins(balance: pd.DataFrame, deck: pd.DataFrame, cfg: dict,
                  config: str, mode: str, crude: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    mm = cfg["margin_model"]
    mode_cfg = resolve_mode(mm, mode)
    _, _, _, props = assay_yields(mm["assays"][crude], mode_cfg)
    deck = _pick_prices(deck, cfg["price_deck"]["pick"], props, crude, mode_cfg)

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

    # sales adjustment: surplus H2 is burned as fuel
    ref_net_t = net_t.sum(axis=0)
    sales_adj = pd.Series(0.0, index=prices.index)
    if ref_net_t.get("hydrogen", 0.0) > TOL:
        fuel_value = mm["h2_fuel_gj_per_t"] * gas_usd_gj
        sales_adj = ref_net_t["hydrogen"] * (fuel_value - prices["hydrogen"])   # USD per day
        share = out_t["hydrogen"] / out_t["hydrogen"].sum()
        gross = gross + sales_adj.values[:, None] * share.values[None, :]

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
    rin_streams = [s for s in cfg["price_deck"]["rin_streams"] if s in ref_net_t]
    rin_bbl = sum(bbl(ref_net_t[s], densities[s]) for s in rin_streams)
    ref["rin_usd_bbl"] = usd_bbl["rin_cost"].reindex(prices.index) * rin_bbl / crude_bbl
    ref["net_after_rin_usd_bbl"] = ref["net_usd_bbl"] - ref["rin_usd_bbl"]
    ref["h2_import_t"] = -ref_net_t.get("hydrogen", 0.0)
    ref["ng_bought_gj"] = energy_gj.sum() - fg_made_t * mm["fuel_gas_gj_per_t"]
    ref["asof"] = asof
    ref["matkey"] = (deck.assign(date=pd.to_datetime(deck["valuedate"], format=DATE_FMT))
                     .drop_duplicates("date").set_index("date")["matkey"].reindex(prices.index))
    ref = ref.sort_index(ascending=False).reset_index()
    ref = ref.rename(columns={ref.columns[0]: "date"})

    for tbl in (unit_tbl, ref):
        tbl["valuedate"] = tbl["date"].dt.strftime(DATE_FMT)
    num_u = [c for c in UNIT_COLUMNS if c not in ("valuedate", "asof", "unit")]
    columns = [c for c in REFINERY_COLUMNS if c not in ROLL_COLUMNS]
    num_r = [c for c in columns if c not in ("valuedate", "asof", "matkey")]
    unit_tbl[num_u] = unit_tbl[num_u].astype(float).round(4)
    ref[num_r] = ref[num_r].astype(float).round(4)
    return (unit_tbl[UNIT_COLUMNS].reset_index(drop=True),
            ref[columns].reset_index(drop=True))


def _add_roll_adjusted(front: pd.DataFrame, roll: pd.DataFrame) -> pd.DataFrame:
    """front (margins on CL M1) + the roll-adjusted columns. roll: same margins on the roll contract.
    Example, WTI super complex, roll day 17-03-2026: April 26.2, May 17.1,
    so the gap of -9.1 is added to all earlier days."""
    if not front["valuedate"].equals(roll["valuedate"]):
        raise ValueError("Front and roll margins have different dates. Run the price scripts again.")
    old, new = front.iloc[::-1], roll.iloc[::-1]                # oldest date first
    contract = new["matkey"]
    roll_day = contract.ne(contract.shift()) & contract.shift().notna()
    if (old.loc[roll_day, "matkey"] != contract.shift()[roll_day]).any():
        raise ValueError("On a roll day the front contract is not the one we roll out of.")
    gap = (new[ROLLED_MARGIN] - old[ROLLED_MARGIN]).where(roll_day, 0.0)
    gaps_after = gap.sum() - gap.cumsum()
    radj = new[ROLLED_MARGIN] + gaps_after
    return front.assign(radj_usd_bbl=radj.round(4), radj_chg_usd_bbl=radj.diff().round(4),
                        roll_day=roll_day)[REFINERY_COLUMNS]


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
    front, roll = (pd.read_parquet(price_folder(c) / "price_deck.parquet") for c in ("front", "roll"))
    unit_tbl, ref = build_margins(balance, front, cfg, config, mode, crude)
    _, ref_roll = build_margins(balance, roll, cfg, config, mode, crude)
    ref = _add_roll_adjusted(ref, ref_roll)

    save_formatted_parquet(unit_tbl, folder / "unit_margins.parquet", UNIT_COLUMNS)
    save_formatted_parquet(ref, folder / "refinery_margin.parquet", REFINERY_COLUMNS)
    last = ref.iloc[0]
    print(f"  {len(ref):,} days, last {last['valuedate']}: gross {last['gross_usd_bbl']:.2f} | "
          f"cash {last['cash_usd_bbl']:.2f} | net {last['net_usd_bbl']:.2f} | "
          f"net after RIN {last['net_after_rin_usd_bbl']:.2f} USD/bbl crude")
    return ref


if __name__ == "__main__":
    run_refinery_margins()
