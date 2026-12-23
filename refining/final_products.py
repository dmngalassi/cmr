"""Daily final product prices for the refinery margin model (REFINERY_HYP.md, section 1.2).

Mental model: every product must be priced for the SAME month as the crude (matkey of CL M1).
    gasoline, jet         : EIA Gulf spot is a price for the current month. Move it to the CL
                            month:  price = EIA spot + shape + seasonal
    ULSD, LPG, LSFO, HSFO : swaps, read directly at the CL month. No shape needed.
    petcoke               : fixed USD/t.

shape of jet: ULSD Gulf swap at the CL month - EIA ULSD spot of the same day. It is the same as
    jet = ULSD swap + regrade of the day (EIA jet - EIA ULSD)
We do not use swap M1 as the spot: it is a monthly average, so late in the month it lags the spot.

shape of gasoline: the RB M1 stands for the spot month, so
    CL month = RB M1  -> M2 - M1   (1 month from the spot)
    CL month = RB M2  -> M3 - M1   (2 months, after CL expiry)

seasonal (gasoline only): RB changes grade between Mar and Apr and between Sep and Oct, the
Gulf spot does not change on those days. If shape crosses one of these steps, take out the
grade part = that step minus the next clean step, averaged over the last 3 years.

bridge (gasoline only): when CL is on April but the Gulf still sells winter gasoline
(until 14 March), spot + shape cannot reach the summer price. In those days
    price = RB April + usual (EIA spot - RB April) of 18-31 March, last 3 years

Missing EIA day: (EIA - RB M1) and the regrade keep their last value, RB and the swap move.
Missing swap: last value of the same contract month. All marked filled = True.

Example, 26-10-2026 (matkey 122026):
    ULSD = Gulf swap 122026           = 185.17
    JET  = 192.57 + (185.17 - 205.55) = 172.19
Example, 12-02-2025 (matkey 032025, RB M1 = 032025, so 1 month, Mar -> Apr crossed):
    GASOLINE = 87.02 + (97.15 - 87.76) - 7.70 = 88.71

Input : data/eia/spot/raw.parquet
        data/prices/<source>/{CL,RB,ULSD_USGC,C3_MB,C4_MB,FO1_NYH,HSFO_USGC}/px/fixed/outright.parquet
Output: data/refining/final_products.parquet and data/refining/roll/final_products.parquet
        (front and roll contract, see crude_prices.py; derived, rewritten each run)

Run from the repo root:  python -m refining.final_products
"""

from __future__ import annotations

import pandas as pd

from refining.crude_prices import CONTRACTS, DATE_FMT, UOM, _contract_month, _diff_same_month, price_folder
from refining.mass_balance import load_refining_cfg
from utils.paths import get_data_root, get_px_root
from utils.savers import save_formatted_parquet


# spot / shape / seasonal are filled only for rule = spot_shape, and add up to value.
# They are empty for jet on days without an EIA price.
PRODUCT_COLUMNS = ["valuedate", "asof", "product", "matkey", "value", "uom", "rule",
                   "spot", "shape", "seasonal", "assumed", "filled"]
TO_USD_BBL = {"USD/bbl": 1, "USD/gal": 42}
RULES = ("shape", "shape_swap", "swaps", "usd_t")


def _to_usd_bbl(df: pd.DataFrame, name: str) -> pd.DataFrame:
    """Parse the dates and convert value to USD/bbl. Raises on any other unit."""
    unknown = set(df["uom"]) - set(TO_USD_BBL)
    if df.empty or unknown:
        raise ValueError(f"{name}: no rows, or a unit not in {list(TO_USD_BBL)}: {sorted(unknown)}")
    out = df.dropna(subset=["value"]).copy()
    out["value"] = out["value"] * out["uom"].map(TO_USD_BBL)
    out["date"] = pd.to_datetime(out["valuedate"], format=DATE_FMT)
    out["asof"] = pd.to_datetime(out["asof"], format=DATE_FMT)
    return out


def _load_curve(ticker: str, source: str) -> pd.DataFrame:
    """date, asof, matkey, mseries, value (USD/bbl) of one ticker."""
    path = get_px_root(ticker, source) / "fixed" / "outright.parquet"
    columns = ["valuedate", "asof", "matkey", "mseries", "value", "uom"]
    return _to_usd_bbl(pd.read_parquet(path, columns=columns), ticker)


def _load_spot(series_id: str) -> pd.DataFrame:
    """EIA spot in USD/bbl, indexed by date: value, asof."""
    raw = pd.read_parquet(get_data_root() / "eia" / "spot" / "raw.parquet")
    spot = _to_usd_bbl(raw[raw["series_id"] == series_id], series_id)
    return spot.set_index("date")[["value", "asof"]].sort_index()


def _month(matkey: pd.Series) -> pd.Series:
    """matkey '032025' -> monthly period 2025-03."""
    return pd.to_datetime(matkey, format="%m%Y").dt.to_period("M")


def _past_average(yearly: pd.Series, year: int, years: int) -> float:
    """Average over the `years` years before `year`. Never uses the year itself."""
    past = yearly[(yearly.index < year) & (yearly.index >= year - years)]
    if past.empty:
        raise ValueError(f"No history before {year} for the seasonal average.")
    return float(past.mean())


def _grade_part(wide: pd.DataFrame, m1: pd.Series, step: dict) -> pd.Series:
    """Yearly average of (grade step - next clean step), USD/bbl, indexed by year.

    wide: futures by mseries. m1: month of the futures M1. step: from_month + measure_months.
    """
    parts = []
    for k in (1, 2):                                    # the grade step can be M1->M2 or M2->M3
        part = (wide[k + 1] - wide[k]) - (wide[k + 2] - wide[k + 1])
        crosses = (m1 + (k - 1)).dt.month == step["from_month"]
        parts.append(part[crosses & wide.index.month.isin(step["measure_months"])])
    part = pd.concat(parts).dropna()
    return part.groupby(part.index.year).mean()


def _seasonal(wide: pd.DataFrame, m1: pd.Series, gap: pd.Series, steps: list, years: int) -> pd.Series:
    """Minus the average grade part, on the days whose shape crosses a grade step. Else 0."""
    out = pd.Series(0.0, index=gap.index)
    for step in steps:
        yearly = _grade_part(wide, m1, step)
        first = m1.reindex(gap.index)
        # steps used by shape: M1->M2 always, M2->M3 only when the CL month is the futures M2
        crosses = (first.dt.month == step["from_month"]) | (
            ((first + 1).dt.month == step["from_month"]) & (gap == 1)
        )
        for year in sorted(set(gap.index[crosses].year)):
            days = crosses & (gap.index.year == year)
            out[days] = -_past_average(yearly, year, years)
    return out


def _bridge(out: pd.DataFrame, curve: pd.DataFrame, spot: pd.DataFrame, spec: dict, years: int) -> pd.DataFrame:
    """Reprice the days when CL is on the first summer month and the spot is still winter grade."""
    month = _month(curve["matkey"])
    summer = curve[month.dt.month == spec["target_month"]]
    summer = summer[summer["date"].dt.year == month[summer.index].dt.year].set_index("date")["value"]

    gulf = (spot["value"] - summer).dropna()            # EIA spot - RB April
    gulf = gulf[(gulf.index.strftime("%m-%d") >= spec["measure"][0])
                & (gulf.index.strftime("%m-%d") <= spec["measure"][1])]
    discount = gulf.groupby(gulf.index.year).mean()

    target = _month(out["matkey"]).dt.month == spec["target_month"]
    days = out.index[target & (out.index.strftime("%m-%d") <= spec["until"])]
    for year in sorted(set(days.year)):
        dates = days[days.year == year]
        out.loc[dates, "value"] = summer.reindex(dates) + _past_average(discount, year, years)
    out.loc[days, "rule"] = "bridge"
    out.loc[days, "filled"] = False                     # the spot of the day is not used here
    out.loc[days, ["spot", "shape", "seasonal"]] = float("nan")
    return out


def _price_spot_shape(name: str, spec: dict, front: pd.DataFrame, source: str) -> pd.DataFrame:
    """EIA spot moved to the CL month with the slope of a futures curve (gasoline)."""
    spot = _load_spot(spec["series_id"])
    curve = _load_curve(spec["shape"], source)
    wide = curve.pivot(index="date", columns="mseries", values="value")
    m1 = _month(curve[curve["mseries"] == 1].set_index("date")["matkey"]).sort_index()

    out = front.set_index("date").drop(columns="value")
    fut = wide.reindex(out.index)
    first = m1.reindex(out.index)
    target = _month(out["matkey"])
    gap = pd.Series(target.dt.year * 12 + target.dt.month - first.dt.year * 12 - first.dt.month, index=out.index)
    if not gap.isin([0, 1]).all():
        bad = gap.index[~gap.isin([0, 1])]
        raise ValueError(f"{name}: CL month is not {spec['shape']} M1 or M2 on {bad[0]:{DATE_FMT}} "
                         f"({len(bad)} days).")

    # Missing EIA day: hold (EIA - M1), let the futures move.
    quoted = spot["value"].reindex(out.index)
    out["spot"] = quoted.fillna(fut[1] + (quoted - fut[1]).ffill())
    out["shape"] = fut[2].where(gap == 0, fut[3]) - fut[1]
    out["seasonal"] = 0.0
    if "seasonal" in spec:
        out["seasonal"] = _seasonal(wide, m1, gap, spec["seasonal"]["steps"], spec["seasonal"]["years"])
    out["value"] = out["spot"] + out["shape"] + out["seasonal"]
    out["rule"] = "spot_shape"
    out["filled"] = quoted.isna()

    curve_asof = curve[curve["mseries"] == 1].set_index("date")["asof"].reindex(out.index)
    spot_asof = spot["asof"].reindex(out.index).ffill()
    out["asof"] = pd.concat([out["asof"], curve_asof, spot_asof], axis=1).max(axis=1)
    if "bridge" in spec:
        out = _bridge(out, curve, spot, spec["bridge"], spec["seasonal"]["years"])
    return out.reset_index()


def _price_regrade(spec: dict, front: pd.DataFrame, source: str) -> pd.DataFrame:
    """EIA spot moved to the CL month with a swap of a similar product and that product's spot."""
    swap = _diff_same_month(front, _load_curve(spec["shape_swap"], source)).set_index("date")
    own, similar = _load_spot(spec["series_id"]), _load_spot(spec["shape_spot"])
    out = front.set_index("date").drop(columns="value")
    out["spot"] = own["value"].reindex(out.index)
    regrade = out["spot"] - similar["value"].reindex(out.index)
    out["value"] = swap["diff"] + regrade.ffill()
    out["shape"] = out["value"] - out["spot"]
    out["seasonal"] = out["spot"] * 0                   # 0, empty when the spot is missing
    out["rule"] = "spot_shape"
    out["filled"] = regrade.isna() | swap["filled"]
    spot_asof = own["asof"].reindex(out.index).ffill()
    out["asof"] = pd.concat([out["asof"], swap["diff_asof"], spot_asof], axis=1).max(axis=1)
    return out.reset_index()


def _price_swaps(spec: dict, front: pd.DataFrame, source: str) -> pd.DataFrame:
    """Weighted sum of swaps, each read at the CL month."""
    weights = spec["swaps"]
    if abs(sum(weights.values()) - 1) > 1e-9:
        raise ValueError(f"Swap weights must sum to 1: {weights}")
    out = front.assign(value=0.0, filled=False, rule="swap")
    for ticker, weight in weights.items():
        leg = _diff_same_month(front, _load_curve(ticker, source))
        out["value"] += weight * leg["diff"]
        out["filled"] |= leg["filled"]
        out["asof"] = out["asof"].combine(leg["diff_asof"].fillna(out["asof"]), max)
    return out


def _price_product(name: str, spec: dict, front: pd.DataFrame, source: str) -> pd.DataFrame:
    """One product with one of the four rules."""
    if sum(rule in spec for rule in RULES) != 1:
        raise ValueError(f"{name}: product spec needs exactly one of {RULES}.")
    uom = UOM
    if "shape" in spec:
        out = _price_spot_shape(name, spec, front, source)
    elif "shape_swap" in spec:
        out = _price_regrade(spec, front, source)
    elif "swaps" in spec:
        out = _price_swaps(spec, front, source)
    else:
        out, uom = front.assign(value=float(spec["usd_t"]), filled=False, rule="fixed"), "USD/t"

    out = out.dropna(subset=["value"])                  # only days before the first quote
    print(f"  {name:<9}{len(out):,} days, {out['date'].min():%d-%m-%Y} to {out['date'].max():%d-%m-%Y}"
          f" | {out['filled'].sum()} filled, last {out.sort_values('date')['value'].iloc[-1]:.2f} {uom}")
    return out.assign(product=name, uom=uom, assumed=bool(spec["assumed"]))


def build_final_products(cfg: dict, contract: str = "front") -> pd.DataFrame:
    """final_products config block -> long table, newest date first."""
    source = cfg["source"]
    front = _contract_month(_load_curve(cfg["base"], source), cfg["base"], contract)
    front = front[front["date"] >= pd.Timestamp(cfg["start"])].reset_index(drop=True)
    frames = [_price_product(name, spec, front, source) for name, spec in cfg["products"].items()]

    # Common start: the first day on which every product has a price.
    start = max(frame["date"].min() for frame in frames)
    prices = pd.concat(frames, ignore_index=True)
    prices = prices[prices["date"] >= start].sort_values(["date", "product"], ascending=[False, True])

    prices["valuedate"] = prices["date"].dt.strftime(DATE_FMT)
    prices["asof"] = prices["asof"].dt.strftime(DATE_FMT)
    numbers = ["value", "spot", "shape", "seasonal"]
    prices[numbers] = prices[numbers].astype(float).round(4)
    return prices[PRODUCT_COLUMNS].reset_index(drop=True)


def run_final_products() -> pd.DataFrame:
    """EIA spot + futures shape, swaps, fixed prices -> final_products.parquet, front and roll. Returns front."""
    tables = {}
    for contract in CONTRACTS:
        print(f"Final product prices, {contract} contract")
        prices = tables[contract] = build_final_products(load_refining_cfg()["final_products"], contract)
        path = price_folder(contract) / "final_products.parquet"
        save_formatted_parquet(prices, path, PRODUCT_COLUMNS)
        print(f"  {len(prices):,} rows ({prices['product'].nunique()} products) -> {path}")
    return tables["front"]


if __name__ == "__main__":
    run_final_products()
