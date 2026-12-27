"""Crack to curve: when refining margins jump, refiners want prompt barrels, so the front of the crude curve gains on the back.

    crack change = change of the WTI 3-2-1 crack over `change_days` trading days, always on the M2 contract held (no roll jump)
    signal value = crack change / standard deviation of the same change over the last `sigma_days` days
    > +threshold: buy the spread (long near leg, short far leg) | < -threshold: sell it

The spread is `dataset` in config/strategies.yaml: ts112 (M1-M12) comes from the price pipeline, ts16 (M1-M6) is
built by backtest.io.load_traded. The same WTI crack drives WTI and Brent. The one-day lag is in the engine.

Example with made-up numbers, 5 days and 252 days of sigma:
    the crack goes from 18.0 to 21.0 $/bbl in 5 days -> change +3.0
    standard deviation of the last 252 five-day changes = 1.9 -> +1.58 -> buy at the next settle

Output, one row per trading day (made-up numbers):
    _date       mseries  matkey  signal_value  signal
    2021-03-03  1        042021  1.5789        1
"""

import numpy as np
import pandas as pd

from backtest.io import DATE_FORMAT, load_px, load_traded


CRACK_WEIGHTS = {"CL": -1.0, "RB": 42 * 2 / 3, "HO": 42 / 3}   # 3-2-1 per barrel of crude, products in USD/gal
CRACK_MSERIES = 2
HELD_MSERIES = 1          # spreads are labelled by their near leg: 1 = M1-M12 or M1-M6


def crack_changes(source: str) -> pd.Series:
    """Daily change of the 3-2-1 crack, all legs on the delivery month of the WTI M2 held the day before."""
    radj = load_px("CL", source, "radj", "outright")
    held = radj[radj["mseries"] == CRACK_MSERIES].drop_duplicates("_date").set_index("_date")["matkey"].sort_index()

    legs = {}
    for ticker in CRACK_WEIGHTS:
        fixed = load_px(ticker, source, "fixed", "outright").drop_duplicates(["_date", "matkey"])
        legs[ticker] = fixed.set_index(["_date", "matkey"])["value"]
        held = held[held.index.isin(fixed["_date"])]           # days with all three settles

    contract = held.to_numpy()[:-1]                            # held since yesterday
    today = pd.MultiIndex.from_arrays([held.index[1:], contract])
    yesterday = pd.MultiIndex.from_arrays([held.index[:-1], contract])
    change = sum(
        weight * (legs[ticker].reindex(today).to_numpy() - legs[ticker].reindex(yesterday).to_numpy())
        for ticker, weight in CRACK_WEIGHTS.items()
    )
    return pd.Series(change, index=held.index[1:], name="crack_change")


def build_crack_curve(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """Daily signal on the calendar spread of one crude: _date, mseries, matkey, signal_value, signal."""
    p = params["params"]
    change = crack_changes(source).rolling(int(p["change_days"])).sum()
    sigma = change.rolling(int(p["sigma_days"]), min_periods=int(p["sigma_days"])).std()
    value = change / sigma

    spread, _ = load_traded(ticker, source, params)
    out = spread.loc[spread["mseries"] == HELD_MSERIES, ["_date", "mseries", "matkey"]]
    out = out.sort_values("_date").reset_index(drop=True)
    value = value.reindex(pd.DatetimeIndex(out["_date"]), method="ffill").to_numpy()   # Brent trades on US holidays

    start = pd.to_datetime(p["start"], format=DATE_FORMAT)     # same first day for every test
    side = np.where(value > p["threshold"], 1, np.where(value < -p["threshold"], -1, 0))
    out["signal"] = np.where(out["_date"] >= start, side, 0)
    out["signal_value"] = np.round(value, 4)
    return out[["_date", "mseries", "matkey", "signal_value", "signal"]]
