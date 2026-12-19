"""Daily price deck for the refinery margin model.
 
Mental model: every stream price is a formula on one EIA spot series
(price_deck block in config/refining.yaml). Liquids get USD/bbl; solids and
utilities get USD/t. USD/bbl -> USD/t needs the stream density, which depends
on the crude, so that conversion happens in margins.py.
 
No forward fill: a valuedate is kept only if ALL series used by the deck have
a value that day. The deck stops where the shortest EIA series stops.
 
Input : data/eia/spot/raw.parquet  (valuedate, asof, series_id, value, uom, source)
Output: data/refining/price_deck.parquet (rewritten each run, derived)
"""
 
from __future__ import annotations
 
import pandas as pd
 
from calculators.refining.mass_balance import load_refining_cfg
from utils.paths import get_data_root
from utils.savers import save_formatted_parquet
 
 
DECK_COLUMNS = ["valuedate", "asof", "stream", "usd_bbl", "usd_t", "assumed"]
DATE_FMT = "%d-%m-%Y"
 
 
def _series_wide(raw: pd.DataFrame, series_cfg: dict) -> tuple[pd.DataFrame, pd.Series]:
    """Pivot raw to date x alias (already x mult), keep only complete dates. Also returns asof per date."""
    wanted = {spec["series_id"]: alias for alias, spec in series_cfg.items()}
    missing = sorted(set(wanted) - set(raw["series_id"].unique()))
    if missing:
        raise KeyError(
            f"Series {missing} not in raw.parquet. Available: {sorted(raw['series_id'].unique())}"
        )
 
    raw = raw[raw["series_id"].isin(wanted)].copy()
    raw["date"] = pd.to_datetime(raw["valuedate"], format=DATE_FMT)
    raw["asof_dt"] = pd.to_datetime(raw["asof"], format=DATE_FMT)
    raw["alias"] = raw["series_id"].map(wanted)
 
    wide = raw.pivot(index="date", columns="alias", values="value")
    for alias, spec in series_cfg.items():
        wide[alias] = wide[alias] * spec.get("mult", 1)
 
    last = wide.apply(lambda col: col.last_valid_index())
    complete = wide.dropna()
    print(f"  {len(wide):,} dates in raw, {len(complete):,} with all {len(series_cfg)} series "
          f"({len(wide) - len(complete):,} dropped, no forward fill)")
    print("  last date per series: " + ", ".join(f"{a} {d:%d-%m-%Y}" for a, d in last.items()))
    print(f"  deck: {complete.index.min():%d-%m-%Y} to {complete.index.max():%d-%m-%Y}")
 
    asof = raw.groupby("date")["asof_dt"].max().reindex(complete.index)
    return complete, asof
 
 
def _stream_price(wide: pd.DataFrame, name: str, spec: dict) -> tuple[pd.Series, pd.Series]:
    """Return (usd_bbl, usd_t) for one stream; the one that does not apply is NaN."""
    nan = pd.Series(float("nan"), index=wide.index)
    if "base" in spec:
        if spec["base"] not in wide:
            raise KeyError(f"{name}: base '{spec['base']}' is not a price_deck series alias.")
        return wide[spec["base"]] * spec.get("mult", 1) + spec.get("add", 0), nan
    if "usd_t" in spec:
        return nan, pd.Series(float(spec["usd_t"]), index=wide.index)
    if "hh_mmbtu_per_t" in spec:
        return nan, wide["henry_hub"] * spec["hh_mmbtu_per_t"] + spec.get("add_usd_t", 0)
    raise ValueError(f"{name}: price spec needs one of base / usd_t / hh_mmbtu_per_t.")
 
 
def build_price_deck(raw: pd.DataFrame, deck_cfg: dict) -> pd.DataFrame:
    wide, asof = _series_wide(raw, deck_cfg["series"])
    frames = []
    for name, spec in deck_cfg["streams"].items():
        usd_bbl, usd_t = _stream_price(wide, name, spec)
        frames.append(
            pd.DataFrame(
                {
                    "date": wide.index,
                    "asof": asof.dt.strftime(DATE_FMT).values,
                    "stream": name,
                    "usd_bbl": usd_bbl.values,
                    "usd_t": usd_t.values,
                    "assumed": bool(spec.get("assumed", True)),
                }
            )
        )
    deck = pd.concat(frames, ignore_index=True)
    deck = deck.sort_values(["date", "stream"], ascending=[False, True])
    deck["valuedate"] = deck["date"].dt.strftime(DATE_FMT)
    deck[["usd_bbl", "usd_t"]] = deck[["usd_bbl", "usd_t"]].round(4)
    return deck[DECK_COLUMNS].reset_index(drop=True)
 
 
def run_price_deck() -> pd.DataFrame:
    """raw EIA spot -> data/refining/price_deck.parquet"""
    print("Price deck")
    cfg = load_refining_cfg()
    raw = pd.read_parquet(
        get_data_root() / "eia" / "spot" / "raw.parquet",
        columns=["valuedate", "asof", "series_id", "value"],
    )
    deck = build_price_deck(raw, cfg["price_deck"])
 
    path = get_data_root() / "refining" / "price_deck.parquet"
    save_formatted_parquet(deck, path, DECK_COLUMNS)
    print(f"  {len(deck):,} rows ({deck['stream'].nunique()} streams) -> {path}")
    return deck
 
 
if __name__ == "__main__":
    run_price_deck()
 