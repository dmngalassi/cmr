"""Curve momentum: buy the market whose front month has gained on the second one, sell the one that lost.

    front gain = daily change of M1 - daily change of M2, each on its own contract (no roll jump)
    signal     = 100 * average front gain over the window / M2 settle      (% of price per day)

RB only: when M1/M2 is Mar/Apr or Sep/Oct the two contracts are different gasoline grades. Those days
do not count in the average and there are no new RB trades while the pair is on the curve.

Rules (`rule` in config/strategies.yaml):
    own   each market alone: long M2 if signal > 0, short if < 0
    long  benchmark: always long on the same allowed days
The relative version (long the strongest, short the weakest) is in strategies/v1/curve_mom_pairs.py.

Example with made-up numbers, HO over 63 days: M1 +0.20, M2 +0.14 -> front gain +0.06 $/gal
    average = 0.06 / 63 = 0.00095 per day, M2 = 2.50 -> signal = +0.038 -> long

Output, one row per trading day (made-up numbers):
    _date       mseries  matkey  signal_value  signal
    2021-03-03  2        052021  0.038         1
"""

import numpy as np
import pandas as pd

from backtest.io import DATE_FORMAT, load_px
from strategies.v1.carry import next_roll_dates


HELD_MSERIES = 2


def front_gain(ticker: str, source: str, shadow_months: list[int]) -> pd.DataFrame:
    """One row per day: _date, mseries, matkey (of M2), gain (NaN on shadow days), shadow (M2 today)."""
    radj = load_px(ticker, source, "radj", "outright").sort_values("_date")
    m1 = radj[radj["mseries"] == 1].set_index("_date")["value"]
    out = radj.loc[radj["mseries"] == HELD_MSERIES, ["_date", "mseries", "matkey", "value"]]
    out = out.drop_duplicates("_date").reset_index(drop=True)

    out["shadow"] = out["matkey"].str[:2].astype(int).isin(shadow_months)
    # On a roll day the radj change still belongs to the old contracts: use yesterday's pair.
    pair_was_shadow = out["shadow"].shift(fill_value=False)
    gain = m1.reindex(out["_date"]).diff().to_numpy() - out["value"].diff()
    out["gain"] = gain.mask(pair_was_shadow)
    return out.drop(columns="value")


def curve_momentum(ticker: str, source: str, p: dict) -> pd.DataFrame:
    """Daily signal of one ticker: _date, mseries, matkey, momentum, can_enter."""
    out = front_gain(ticker, source, (p.get("shadow_months") or {}).get(ticker, []))
    fixed = load_px(ticker, source, "fixed", "outright")[["_date", "matkey", "value"]]
    out = out.merge(fixed.drop_duplicates(["_date", "matkey"]), on=["_date", "matkey"], how="left")

    window = int(p["window"])
    average = out["gain"].rolling(window, min_periods=1).mean()
    average[out.index < window] = np.nan                     # the first row has no change
    out["momentum"] = (100 * average / out["value"]).where(out["value"] > 0)

    # Entry is the settle after the signal: it must fall before the last n weekdays and the roll day.
    days_to_roll = np.busday_count(
        out["_date"].to_numpy().astype("datetime64[D]"),
        next_roll_dates(ticker, out["matkey"]).to_numpy().astype("datetime64[D]"),
    )
    start = pd.to_datetime(p["start"], format=DATE_FORMAT)   # same first day for every window
    out["can_enter"] = (
        (days_to_roll > int(p["no_entry_days"]) + 1) & ~out["shadow"] & (out["_date"] >= start)
    )
    return out[["_date", "mseries", "matkey", "momentum", "shadow", "can_enter"]]


def build_curve_mom(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """Signals of the single-market rules: _date, mseries, matkey, signal_value, signal."""
    p = params["params"]
    out = curve_momentum(ticker, source, p)
    if p["rule"] == "own":
        side = np.sign(out["momentum"]).fillna(0)
    elif p["rule"] == "long":
        side = pd.Series(1, index=out.index)
    else:
        raise ValueError(f"Unknown rule '{p['rule']}' (own | long).")
    out["signal"] = side.where(out["can_enter"], 0).astype(int)
    out["signal_value"] = out["momentum"].round(5)
    return out[["_date", "mseries", "matkey", "signal_value", "signal"]]
