"""Carry signals: what a position earns in one month if the curve does not move, per unit of risk.

    outright (hold M2):     carry = M1 - M2                    risk = VaR of M2
    ts26     (hold M2-M6):  carry = (M1 - M5) - (M2 - M6)      risk = VaR of M2-M6
    ratio = carry / VaR

Prices come from the fixed curve looked up by contract (matkey), never by mseries: between our
roll date and the last trade date, fixed M1 is still the expiring contract.

Example, Brent 24-12-2026: M1 90.80, M2 88.22, M5 82.96, M6 81.58
    outright: 90.80 - 88.22 = 2.58, VaR60 5.13 -> 0.50 (no trade with threshold 1)
    ts26:     (90.80 - 82.96) - (88.22 - 81.58) = 1.20
"""

import numpy as np
import pandas as pd
import yaml

from backtest.io import load_px, var_floor
from calculators.roll_adjust import ROLL_BUSINESS_DAYS_BEFORE_LTD
from strategies.v1.stocks import load_weekly_stocks, seasonal_base, stamp_on_trading_days
from utils.paths import get_config_root


# Series held per dataset. ts26 rows are labelled by their near leg, so mseries 1 = M2-M6.
HELD_MSERIES = {"outright": 2, "ts26": 1}


def carry_by_contract(fixed: pd.DataFrame, dataset: str) -> pd.DataFrame:
    """One-month carry of every contract on every date: _date, matkey, carry.

    Contracts are monthly, so the contract one month closer is the previous row of the curve.
    """
    curve = fixed[["_date", "matkey", "value"]].copy()
    curve["_maturity"] = pd.to_datetime(curve["matkey"], format="%m%Y")
    curve = curve.sort_values(["_date", "_maturity"])
    price = curve.groupby("_date")["value"]

    if dataset == "outright":
        curve["carry"] = price.shift(1) - curve["value"]
    elif dataset == "ts26":
        spread_now = curve["value"] - price.shift(-4)          # M2 - M6
        spread_next = price.shift(1) - price.shift(-3)         # M1 - M5
        curve["carry"] = spread_next - spread_now
    else:
        raise ValueError(f"No carry rule for dataset '{dataset}' (outright | ts26).")
    return curve[["_date", "matkey", "carry"]]


def next_roll_dates(ticker: str, matkeys: pd.Series) -> pd.Series:
    """Scheduled date on which a held M2 contract becomes M1 (= roll of the contract before it).

    Same rule as calculators/roll_adjust.py: 3 weekdays before the last trade date. The calendar
    is published in advance, so using it is not look-ahead.
    """
    calendar = {}
    for name in ("expiry_barchart.yaml", "expiry.yaml"):       # official dates win
        path = get_config_root() / name
        if path.exists():
            with path.open(encoding="utf-8") as file:
                config = yaml.safe_load(file) or {}
            calendar.update({str(k).zfill(6): v for k, v in (config.get(ticker) or {}).items()})

    rolls = {}
    for matkey in matkeys.unique():
        previous = pd.Period(f"{matkey[2:]}-{matkey[:2]}", freq="M") - 1
        key = f"{previous.month:02d}{previous.year}"
        if key not in calendar:
            raise KeyError(f"{ticker}: no last trade date for {key} in the expiry calendars.")
        last_trade = np.datetime64(pd.Timestamp(calendar[key]).date())
        rolls[matkey] = pd.Timestamp(np.busday_offset(last_trade, -ROLL_BUSINESS_DAYS_BEFORE_LTD))
    return matkeys.map(rolls)


def stocks_surprise(series: str, weeks: int, trading_days: pd.DatetimeIndex) -> pd.DataFrame:
    """Stock change over `weeks` weeks minus its 5-year seasonal norm, dated on the release day."""
    weekly = seasonal_base(load_weekly_stocks(series))
    weekly["stocks_surprise"] = weekly["surprise"].rolling(weeks, min_periods=weeks).sum()
    weekly = stamp_on_trading_days(weekly, trading_days, "next_day")
    out = weekly.dropna(subset=["stamp_date"])[["stamp_date", "stocks_surprise"]]
    out = out.sort_values("stamp_date").drop_duplicates("stamp_date", keep="last")
    return out.astype({"stamp_date": "datetime64[ns]"})


def build_carry(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """Daily carry signal for one ticker: _date, mseries, matkey, signal_value, signal."""
    p = params["params"]
    dataset = p["dataset"]
    held_mseries = HELD_MSERIES[dataset]

    radj = load_px(ticker, source, "radj", dataset)
    var = load_px(ticker, source, f"var/{params['global']['var_parameter']}", dataset)
    held = radj.loc[radj["mseries"] == held_mseries, ["_date", "mseries", "matkey"]]
    risk = var.loc[var["mseries"] == held_mseries, ["_date", "value"]]
    out = (
        held.merge(carry_by_contract(load_px(ticker, source, "fixed", "outright"), dataset),
                   on=["_date", "matkey"], how="left")
        .merge(risk.rename(columns={"value": "var"}), on="_date", how="left")
        .sort_values("_date")
        .reset_index(drop=True)
    )
    out["_date"] = out["_date"].astype("datetime64[ns]")

    floor = var_floor(params, ticker)
    if floor is not None:
        out["var"] = out["var"].clip(lower=floor)
    ratio = (out["carry"] / out["var"]).where(out["var"] > 0)

    if p["threshold_mode"] == "fixed":
        long_on, short_on = ratio > p["threshold"], ratio < -p["threshold"]
    elif p["threshold_mode"] == "rolling_pct":
        rolling = ratio.rolling(p["window"], min_periods=p["window"])
        long_on = (ratio > rolling.quantile(p["pct"])) & (ratio > 0)
        short_on = (ratio < rolling.quantile(1 - p["pct"])) & (ratio < 0)
    else:
        raise ValueError(f"Unknown threshold_mode '{p['threshold_mode']}' (fixed | rolling_pct).")

    if p.get("stocks"):
        surprise = stocks_surprise(
            p["stocks"][ticker], int(p["stocks_weeks"]), pd.DatetimeIndex(out["_date"])
        )
        out = pd.merge_asof(out, surprise, left_on="_date", right_on="stamp_date")
        long_on &= out["stocks_surprise"] < 0      # stocks falling more than normal
        short_on &= out["stocks_surprise"] > 0

    # Entry is the settle after the signal: it must fall before the last n weekdays and the roll day.
    days_to_roll = np.busday_count(
        out["_date"].to_numpy().astype("datetime64[D]"),
        next_roll_dates(ticker, out["matkey"]).to_numpy().astype("datetime64[D]"),
    )
    can_enter = days_to_roll > int(p["no_entry_days"]) + 1

    out["signal"] = 0
    out.loc[long_on & can_enter, "signal"] = 1
    out.loc[short_on & can_enter, "signal"] = -1
    out["signal_value"] = ratio.round(4)
    return out[["_date", "mseries", "matkey", "signal_value", "signal"]]
