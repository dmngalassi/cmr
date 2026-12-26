"""Refinery margin signals on RB-HO and on the 3-2-1 crack. Research only: the margins stop at 18-12-2026.

    switch    max gasoline margin - max diesel margin. High -> more gasoline -> sell RB-HO
    level     refinery margin. High -> more runs -> sell the 3-2-1
    catchup   20-day change of the margin not explained by the 3-2-1. High -> buy the 3-2-1
    own       benchmark: level of the traded spread itself. High -> sell

    x = 5-day average, z = (x - 250-day average) / 250-day standard deviation
    signal "zero"     on when x is above / below 0,   off when x crosses 0
    signal "extreme"  on when z is beyond +-1,        off when z crosses 0
    timing "early"      any day the signal is on
           "confirmed"  only if EIA yields (RB-HO) or utilization (3-2-1) moved the same way over 4 weeks
           "late"       only if the 5-day average of the price is already on the right side of the 20-day

Example with made-up numbers: max gasoline 12.0, max diesel 11.2 -> switch gap +0.8 -> sell RB-HO.

Output, one row per trading day (made-up numbers):
    _date       mseries  matkey  signal_value  signal  hold  report
    2024-04-16  3        072024  0.80          -1      -1    17
`hold` = side while the signal is on (its end closes the trade), `signal` = days when we can enter,
`report` = number of the episode: after a stop the engine waits for the next one.

The spreads traded are not in the daily run: build_traded_prices() writes their radj and VaR layers to
data/prices/live/{RB_HO,CRACK_321}/, rebuilt from the live prices every time the signals run.
"""

import numpy as np
import pandas as pd

from backtest.io import DATE_FORMAT, load_px, save_table
from strategies.v1.stocks import load_weekly, seasonal_median, stamp_on_trading_days
from utils.paths import get_data_root, get_px_root


PX_COLUMNS = ["valuedate", "asof", "type", "matkey", "mseries", "value", "uom"]
# Traded spread, USD/bbl = sum of weight x leg (all legs roll on the same day within a spread).
SPREADS = {
    "RB_HO": {"RB": 42.0, "HO": -42.0},
    "CRACK_321": {"RB_CL": 2 / 3, "HO_CL": 1 / 3},
}
VAR_WINDOW = 90


# ---------------------------------------------------------------------------
# Prices of the traded spreads
# ---------------------------------------------------------------------------

def build_traded_prices(ticker: str, source: str = "live"):
    """Write radj and var90 of one spread, same format as the daily price layers."""
    legs = [
        load_px(leg, source, "radj", "outright").set_index(["_date", "mseries"])[["matkey", "value"]]
        for leg in SPREADS[ticker]
    ]
    first, second = legs
    weight_1, weight_2 = SPREADS[ticker].values()
    both = first.join(second, rsuffix="_2", how="inner").dropna()
    if (both["matkey"] != both["matkey_2"]).any():
        raise ValueError(f"{ticker}: the legs hold different contracts on the same day.")
    both["value"] = weight_1 * both["value"] + weight_2 * both["value_2"]

    data = both.reset_index().sort_values(["mseries", "_date"])
    change = data.groupby("mseries")["value"].diff()
    var = change.groupby(data["mseries"]).transform(lambda s: -s.rolling(VAR_WINDOW).quantile(0.05))
    data = data.assign(
        valuedate=data["_date"].dt.strftime(DATE_FORMAT),
        asof=pd.Timestamp.today().strftime(DATE_FORMAT), type="spread", uom="USD/bbl",
        var=var.clip(lower=0).round(3),
    )
    root = get_px_root(ticker, source)
    save_table(data, root / "radj" / "outright.parquet", PX_COLUMNS)
    risk = data.dropna(subset=["var"]).drop(columns="value").rename(columns={"var": "value"})
    save_table(risk, root / "var" / f"var{VAR_WINDOW}" / "outright.parquet", PX_COLUMNS)


# ---------------------------------------------------------------------------
# Signal inputs
# ---------------------------------------------------------------------------

def load_margin(plant: dict, mode: str) -> pd.DataFrame:
    """Daily margin after RINs of one refinery: level, chg (roll-adjusted), matkey. Index = date."""
    path = (get_data_root() / "refining" / plant["config"] / mode / plant["crude"]
            / "refinery_margin.parquet")
    data = pd.read_parquet(path)
    data.index = pd.to_datetime(data["valuedate"], format=DATE_FORMAT)
    data = data.sort_index()
    return pd.DataFrame({
        "level": data["net_after_rin_usd_bbl"],
        "chg": data["radj_chg_usd_bbl"],
        "matkey": data["matkey"].astype(str).str.zfill(6),
    })


def own_level(ticker: str, source: str, contracts: pd.Series) -> pd.Series:
    """Fixed price of the spread on the contract month of `contracts` (that of the margin)."""
    cracks = [load_px(t, source, "fixed", "outright").set_index(["_date", "matkey"])["value"]
              for t in ("RB_CL", "HO_CL")]
    rb, ho = cracks
    spread = rb - ho if ticker == "RB_HO" else (2 * rb + ho) / 3
    keys = pd.DataFrame({"_date": contracts.index, "matkey": contracts.to_numpy()})
    merged = keys.merge(spread.rename("value").reset_index(), on=["_date", "matkey"], how="left")
    return merged.set_index("_date")["value"]


def catchup_z(margin: pd.DataFrame, source: str, days: int, window: int) -> pd.Series:
    """20-day change of the margin minus beta x that of the 3-2-1, in standard deviations."""
    front = [
        load_px(t, source, "radj", "outright").query("mseries == 1").set_index("_date")["value"].sort_index()
        for t in ("RB_CL", "HO_CL")
    ]
    crack = ((2 * front[0] + front[1]) / 3).diff()
    both = pd.DataFrame({"margin": margin["chg"], "crack": crack.reindex(margin.index)}).dropna()
    beta = both["margin"].rolling(window).cov(both["crack"]) / both["crack"].rolling(window).var()
    residual = both["margin"].rolling(days).sum() - beta * both["crack"].rolling(days).sum()
    return residual / residual.rolling(window).std()


def gasoline_share() -> pd.Series:
    """Net gasoline / (net gasoline + distillate) of US refiners, weekly, %."""
    gasoline = (
        load_weekly("production", "production_total_gasoline_finished")
        - load_weekly("runs", "runs_ethanol_net_input")
        - load_weekly("runs", "runs_gasoline_blending_components_net_input")
    )
    distillate = load_weekly("production", "production_total_distillate")
    return (gasoline / (gasoline + distillate)).dropna() * 100


def refiners_moved(ticker: str, weeks: int = 4) -> pd.Series:
    """4-week change of the gap to the seasonal norm: gasoline share (RB-HO) or utilization (3-2-1)."""
    weekly = gasoline_share() if ticker == "RB_HO" else load_weekly("runs", "runs_utilization")
    average = weekly.rolling(weeks).mean().dropna()
    return (average - seasonal_median(average)).diff(weeks).dropna()


def signal_states(value: pd.Series, limit: float) -> tuple[np.ndarray, np.ndarray]:
    """Per day: sign of the signal while it is on (else 0), and number of the episode.

    On beyond +-limit, off when the value crosses 0 or is missing.
    """
    state, episode, states, episodes = 0, 0, [], []
    for v in value:
        if np.isnan(v) or v * state <= 0:
            state = 0
        if state == 0 and abs(v) > limit:
            state = 1 if v > 0 else -1
            episode += 1
        states.append(state)
        episodes.append(episode if state else 0)
    return np.array(states), np.array(episodes)


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------

def build_margin(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """Daily signal of one test: _date, mseries, matkey, signal_value, signal, hold, report."""
    p = params["params"]
    window = int(p["window"])
    build_traded_prices(ticker, source)
    out = (
        load_px(ticker, source, "radj", "outright")
        .query("mseries == @p['mseries']")[["_date", "mseries", "matkey", "value"]]
        .sort_values("_date").reset_index(drop=True)
    )
    days = pd.DatetimeIndex(out["_date"])

    # 1. Signal value on the days of the margin.
    margin = load_margin(p["plant"], "normal")
    if p["idea"] == "switch":
        x = load_margin(p["plant"], "max_gasoline")["level"] - load_margin(p["plant"], "max_diesel")["level"]
    elif p["idea"] == "own":
        x = own_level(ticker, source, margin["matkey"])
    elif p["idea"] in ("level", "catchup"):
        x = margin["level"]
    else:
        raise ValueError(f"Unknown idea '{p['idea']}' (switch | level | catchup | own).")
    x = x.rolling(int(p["average_days"])).mean()
    z = (x - x.rolling(window).mean()) / x.rolling(window).std()
    start = z.first_valid_index()                       # same first day for every test
    if p["idea"] == "catchup":
        z = catchup_z(margin, source, int(p["change_days"]), window)
    value = x if p["signal"] == "zero" else z
    value = value[value.index >= start].reindex(days, method="ffill", limit=3).to_numpy(copy=True)
    value[days < start] = np.nan

    # 2. Side while the signal is on.
    state, episode = signal_states(value, 0.0 if p["signal"] == "zero" else float(p["threshold"]))
    side = state if p["idea"] == "catchup" else -state

    # 3. Days when we can enter.
    if p["timing"] == "early":
        can_enter = np.full(len(out), True)
    elif p["timing"] == "confirmed":
        moved = refiners_moved(ticker).rename("moved").to_frame()
        moved = stamp_on_trading_days(moved, days, "release_day").dropna(subset=["stamp_date"])
        moved = moved.drop_duplicates("stamp_date", keep="last").set_index("stamp_date")["moved"]
        can_enter = np.sign(moved.reindex(days, method="ffill").to_numpy()) == -side
    elif p["timing"] == "late":
        trend = out["value"].rolling(5).mean() - out["value"].rolling(20).mean()
        can_enter = np.sign(trend.to_numpy()) == side
    else:
        raise ValueError(f"Unknown timing '{p['timing']}' (early | confirmed | late).")

    out["hold"] = side
    out["signal"] = np.where(can_enter, side, 0)
    out["signal_value"] = np.round(value, 4)
    out["report"] = episode
    return out[["_date", "mseries", "matkey", "signal_value", "signal", "hold", "report"]]
