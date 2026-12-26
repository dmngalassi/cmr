# ARCHIVE (v0): reference only, not run by any runner. See strategies/STRATEGIES.md, section 1.
"""Signal generation: what position do we want at the close of day t?

Strategies: r2v (roll-to-VaR carry), tf (trend), mom (momentum), mr (mean
reversion), seas (seasonal), inv_surp / inv_lvl (EIA weekly stocks, see
strategies/inventory.py), cta (contrarian on the CTA crowding index,
models/cta.py). Signals are NOT lagged here. The one-day execution lag lives only in
backtest/engine.py. Layer rules: .claude/rules/trading.md
(levels from fixed, changes/risk from radj, join on matkey).
"""

import numpy as np
import pandas as pd

from backtest.io import (
    DATE_FORMAT,
    var_floor,
    load_px,
    resolve_params,
    save_table,
    sst_dir,
    write_params_snapshot,
)
from strategies.v0.inventory import WEEKLY_COLUMNS, build_inventory
from models.cta import _signed_pct_index, load_cta_config
from utils.paths import get_data_root


SIGNAL_COLUMNS = [
    "valuedate",
    "strategy",
    "ticker",
    "dataset",
    "mseries",
    "matkey",
    "signal_value",
    "signal",
]


def signal_r2v(
    fixed: pd.DataFrame,
    radj: pd.DataFrame,
    var: pd.DataFrame,
    x: int,
    threshold_mode: str = "fixed",
    threshold: float | None = None,
    pct: float | None = None,
    window: int | None = None,
    lookback_years: int | None = None,
    min_years: int | None = None,
    min_var: float | None = None,
) -> pd.DataFrame:
    """Roll-to-VaR carry on curve point x (trade Mx+1).

    r2v_x(t) = (fixed price of the contract just before the held one
                - fixed price of the held one) / VaR(Mx+1)(t)
    The held contract is radj mseries x+1's matkey on t (real contract).
    min_var: VaR floor (e.g. 5 ticks on ts12); VaR_eff = max(VaR60, min_var)
    is used in the denominator so tick-quantised VaR can't inflate r2v.

    threshold_mode "fixed":
        +1 if r2v > threshold, -1 if r2v < -threshold, else 0.
    threshold_mode "rolling_pct" (regime-adaptive, no look-ahead):
        hi/lo = pct / (1 - pct) quantiles of r2v over the trailing `window`
        observations up to and including t.
        +1 if r2v >= hi and r2v > 0 (top carry of the last year, backwardated)
        -1 if r2v <= lo and r2v < 0 (bottom carry, in contango)
    threshold_mode "seasonal_pct" (removes spec/seasonal curve shape, e.g. RVP):
        hi/lo = pct / (1 - pct) quantiles of the daily r2v observed while
        holding a contract of the SAME delivery month in the previous
        `lookback_years` years (needs >= `min_years` of them; no current-year
        data, so no look-ahead). Same sign rule as rolling_pct.

    Returns one row per date: _date, mseries, matkey, signal_value, signal.
    """
    traded = x + 1

    # Held contract per date (radj labels are the rolled strip).
    held = radj.loc[radj["mseries"] == traded, ["_date", "mseries", "matkey"]]

    # Fixed curve by maturity; the "near" leg is the previous listed contract.
    curve = fixed[["_date", "matkey", "value"]].copy()
    curve["_maturity"] = pd.to_datetime(curve["matkey"], format="%m%Y")
    curve = curve.sort_values(["_date", "_maturity"])
    curve["near_value"] = curve.groupby("_date")["value"].shift(1)
    curve = curve.rename(columns={"value": "far_value"})

    risk = var.loc[var["mseries"] == traded, ["_date", "value"]].rename(
        columns={"value": "var"}
    )
    if min_var is not None:
        risk["var"] = risk["var"].clip(lower=min_var)

    out = (
        held.merge(
            curve[["_date", "matkey", "near_value", "far_value"]],
            on=["_date", "matkey"],
            how="left",
        )
        .merge(risk, on="_date", how="left")
        .sort_values("_date")
        .reset_index(drop=True)
    )

    out["signal_value"] = (out["near_value"] - out["far_value"]) / out["var"]
    out.loc[out["var"] <= 0, "signal_value"] = float("nan")

    r2v = out["signal_value"]
    out["signal"] = 0
    if threshold_mode == "fixed":
        out.loc[r2v > threshold, "signal"] = 1
        out.loc[r2v < -threshold, "signal"] = -1
    elif threshold_mode == "rolling_pct":
        rolling = r2v.rolling(window=window, min_periods=window)
        hi = rolling.quantile(pct)
        lo = rolling.quantile(1 - pct)
        out.loc[(r2v >= hi) & (r2v > 0), "signal"] = 1
        out.loc[(r2v <= lo) & (r2v < 0), "signal"] = -1
    elif threshold_mode == "seasonal_pct":
        hi, lo = _seasonal_bands(out, pct, lookback_years, min_years)
        out.loc[(r2v >= hi) & (r2v > 0), "signal"] = 1
        out.loc[(r2v <= lo) & (r2v < 0), "signal"] = -1
    else:
        raise ValueError(f"Unknown threshold_mode '{threshold_mode}'.")
    out["signal_value"] = out["signal_value"].round(4)
    return out[["_date", "mseries", "matkey", "signal_value", "signal"]]


def _seasonal_bands(
    out: pd.DataFrame,
    pct: float,
    lookback_years: int,
    min_years: int,
) -> tuple[pd.Series, pd.Series]:
    """Per-row p(pct)/p(1-pct) of r2v from same-delivery-month contracts of
    the previous `lookback_years` years. NaN when fewer than `min_years`."""
    month = out["matkey"].str[:2].astype(int)
    year = out["matkey"].str[2:].astype(int)
    valid = out["signal_value"].notna()

    bands = {}
    for (m, y) in set(zip(month, year)):
        pool_mask = valid & (month == m) & (year < y) & (year >= y - lookback_years)
        if year[pool_mask].nunique() < min_years:
            bands[(m, y)] = (float("nan"), float("nan"))
            continue
        pool = out.loc[pool_mask, "signal_value"]
        bands[(m, y)] = (pool.quantile(pct), pool.quantile(1 - pct))

    keys = list(zip(month, year))
    hi = pd.Series([bands[k][0] for k in keys], index=out.index)
    lo = pd.Series([bands[k][1] for k in keys], index=out.index)
    return hi, lo


def apply_blackout(signals: pd.DataFrame, months: list[int] | None) -> pd.DataFrame:
    """Force signal = 0 when the held contract's delivery month is blacked out.

    Used for spec-driven curve kinks that are not carry, e.g. RBOB: holding
    Apr (M1 Mar winter grade / M2 Apr summer grade) or Oct (Sep summer / Oct
    winter). signal_value is kept so the chart still shows what was skipped.
    """
    if not months:
        return signals
    held_month = signals["matkey"].str[:2].astype(int)
    signals.loc[held_month.isin(months), "signal"] = 0
    return signals


def _build_r2v(ticker: str, source: str, params: dict) -> pd.DataFrame:
    p = params["params"]
    dataset = p["dataset"]
    fixed = load_px(ticker, source, "fixed", dataset)
    radj = load_px(ticker, source, "radj", dataset)
    var = load_px(ticker, source, f"var/{params['global']['var_parameter']}", dataset)

    frames = [
        signal_r2v(
            fixed,
            radj,
            var,
            x=int(x),
            threshold_mode=p.get("threshold_mode", "fixed"),
            threshold=p.get("threshold"),
            pct=p.get("pct"),
            window=p.get("window"),
            lookback_years=p.get("lookback_years"),
            min_years=p.get("min_years"),
            min_var=var_floor(params, ticker),
        )
        for x in p["x"]
    ]
    signals = pd.concat(frames, ignore_index=True)
    return apply_blackout(signals, (p.get("blackout_months") or {}).get(ticker))


# ---------------------------------------------------------------------------
# Indicator strategies: tf (trend), mom (momentum), mr (mean reversion)
# All on radj, per traded mseries. Additive back-adjustment shifts every
# point up to t by the same constant, so differences, crosses, RSI and
# MACD at t use no future information.
# ---------------------------------------------------------------------------

def _sign(values: pd.Series) -> pd.Series:
    """+1 / -1 / 0 (NaN -> 0)."""
    return np.sign(values).fillna(0).astype(int)


def signal_sma_cross(base: pd.DataFrame, fast: pd.Series, slow: pd.Series) -> pd.DataFrame:
    """tf: long while SMA(fast) > SMA(slow), short while below (always in)."""
    value = fast - slow
    return base.assign(signal_value=value, signal=_sign(value))


def signal_px_sma(base: pd.DataFrame, sma: pd.Series) -> pd.DataFrame:
    """tf: long while radj > SMA, short while below (always in)."""
    value = base["value"] - sma
    return base.assign(signal_value=value, signal=_sign(value))


def signal_tsmom(base: pd.DataFrame, lookback: int) -> pd.DataFrame:
    """tf: sign of the radj change over the last `lookback` rows (always in)."""
    value = base.groupby("mseries")["value"].diff(lookback)
    return base.assign(signal_value=value, signal=_sign(value))


def signal_roc_z(base: pd.DataFrame, var: pd.Series, lookback: int, threshold: float) -> pd.DataFrame:
    """mom: z = radj change over `lookback` / (VaR * sqrt(lookback)).

    VaR is a 1-day number, so it is scaled to the horizon. +1 if z > threshold,
    -1 if z < -threshold, else 0 (only strong moves are traded).
    """
    change = base.groupby("mseries")["value"].diff(lookback)
    value = change / (var * np.sqrt(lookback))
    value = value.where(var > 0)
    signal = pd.Series(0, index=base.index)
    signal[value > threshold] = 1
    signal[value < -threshold] = -1
    return base.assign(signal_value=value, signal=signal)


def signal_macd_cross(base: pd.DataFrame, histogram: pd.Series) -> pd.DataFrame:
    """mom: event signal on the day the MACD histogram crosses 0.

    +1 when it goes from <= 0 to > 0, -1 from >= 0 to < 0, else 0. The exit
    profile closes the trade (no flip exit needed).
    """
    prev = histogram.groupby(base["mseries"]).shift(1)
    signal = pd.Series(0, index=base.index)
    signal[(prev <= 0) & (histogram > 0)] = 1
    signal[(prev >= 0) & (histogram < 0)] = -1
    return base.assign(signal_value=histogram, signal=signal)


def signal_rsi_band(base: pd.DataFrame, rsi: pd.Series, lower: float, upper: float) -> pd.DataFrame:
    """mr: long while RSI < lower (oversold), short while RSI > upper (overbought)."""
    signal = pd.Series(0, index=base.index)
    signal[rsi < lower] = 1
    signal[rsi > upper] = -1
    return base.assign(signal_value=rsi, signal=signal)


def signal_seasonal_rank(
    base: pd.DataFrame,
    lookback: int,
    years: int,
    short_min: int,
    long_max: int,
) -> pd.DataFrame:
    """seas: rank the current `lookback`-day radj move vs the same point of
    the same contract's cycle in each of the previous `years` years.

    Contract-aligned (not calendar): for date t holding delivery month m of
    year Y with d trading days left before its roll, the past move for year
    Y-k is the `lookback` change on the day the same mseries held month m of
    year Y-k with d days to roll (nearest d if that cycle was shorter).
    Calendar dates would mix contracts near rolls (e.g. 15-Jun is Jul in one
    year, Aug in another), which matters most on ts12 around the RVP months.

    beats = number of past years the current move exceeds. Mean reversion:
    short if beats >= short_min, long if beats <= long_max, else flat.
    Needs all `years` past values. signal_value = beats (0..years).
    """
    out = base.copy()
    out["_chg"] = out.groupby("mseries")["value"].diff(lookback)
    # trading days left before the held matkey changes (0 = last day held)
    block = (out["matkey"] != out.groupby("mseries")["matkey"].shift()).cumsum()
    out["_dtr"] = out.groupby(block).cumcount(ascending=False)

    history = (
        out.loc[out["_chg"].notna(), ["mseries", "matkey", "_dtr", "_chg"]]
        .rename(columns={"_chg": "_past"})
        .sort_values("_dtr")
    )
    month = out["matkey"].str[:2]
    year = out["matkey"].str[2:].astype(int)

    beats = pd.Series(0.0, index=out.index)
    complete = pd.Series(True, index=out.index)
    for k in range(1, years + 1):
        probe = pd.DataFrame({
            "mseries": out["mseries"],
            "matkey": month + (year - k).astype(str),
            "_dtr": out["_dtr"],
        }).reset_index().sort_values("_dtr")
        matched = pd.merge_asof(
            probe, history, on="_dtr", by=["mseries", "matkey"], direction="nearest"
        ).set_index("index").reindex(out.index)
        past = matched["_past"]
        complete &= past.notna()
        beats += (out["_chg"] > past).astype(float)

    valid = complete & out["_chg"].notna()
    signal = pd.Series(0, index=out.index)
    signal[valid & (beats >= short_min)] = -1
    signal[valid & (beats <= long_max)] = 1
    return base.assign(signal_value=beats.where(valid), signal=signal)


def _layer(ticker: str, source: str, layer: str, dataset: str, base: pd.DataFrame) -> pd.Series:
    """Indicator values aligned to base rows on (_date, mseries)."""
    data = load_px(ticker, source, layer, dataset)[["_date", "mseries", "value"]]
    merged = base[["_date", "mseries"]].merge(data, on=["_date", "mseries"], how="left")
    return pd.Series(merged["value"].to_numpy(), index=base.index)


def _build_indicator(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """Shared builder for tf / mom / mr; p['signal'] picks the rule."""
    p = params["params"]
    dataset = p["dataset"]
    radj = load_px(ticker, source, "radj", dataset)
    base = (
        radj.loc[radj["mseries"].isin([int(m) for m in p["mseries"]]),
                 ["_date", "mseries", "matkey", "value"]]
        .sort_values(["mseries", "_date"])
        .reset_index(drop=True)
    )

    rule = p["signal"]
    if rule == "sma_cross":
        out = signal_sma_cross(
            base,
            _layer(ticker, source, f"sma/sma{p['fast']}", dataset, base),
            _layer(ticker, source, f"sma/sma{p['slow']}", dataset, base),
        )
    elif rule == "px_sma":
        out = signal_px_sma(base, _layer(ticker, source, f"sma/sma{p['period']}", dataset, base))
    elif rule == "tsmom":
        out = signal_tsmom(base, int(p["lookback"]))
    elif rule == "roc_z":
        var = _layer(ticker, source, f"var/{params['global']['var_parameter']}", dataset, base)
        out = signal_roc_z(base, var, int(p["lookback"]), float(p["threshold"]))
    elif rule == "macd_cross":
        out = signal_macd_cross(
            base, _layer(ticker, source, f"macd/{p['macd']}/histogram", dataset, base)
        )
    elif rule == "rsi_band":
        out = signal_rsi_band(
            base,
            _layer(ticker, source, f"rsi/rsi{p['period']}", dataset, base),
            float(p["lower"]),
            float(p["upper"]),
        )
    elif rule == "seasonal_rank":
        out = signal_seasonal_rank(
            base,
            int(p["lookback"]),
            int(p["years"]),
            int(p["short_min"]),
            int(p["long_max"]),
        )
    else:
        raise ValueError(f"Unknown signal rule '{rule}'.")

    out["signal_value"] = out["signal_value"].round(4)
    return out[["_date", "mseries", "matkey", "signal_value", "signal"]]


def _build_inv(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """inv_surp / inv_lvl: daily signal for the engine; also saves the weekly
    table (stocks, 5y base, surprise, z / dev_pct, thresholds, release and
    stamp dates) to signals/weekly_<dataset>.parquet for review."""
    daily, weekly = build_inventory(ticker, source, params)

    weekly = weekly.reset_index()
    for column in ("valuedate", "release_date", "stamp_date"):
        weekly[column] = pd.to_datetime(weekly[column]).dt.strftime(DATE_FORMAT)
    for column in WEEKLY_COLUMNS[3:-1]:
        weekly[column] = pd.to_numeric(weekly[column], errors="coerce").round(4)
    weekly["signal"] = weekly["signal"].astype(int)

    folder = sst_dir(source, ticker, params["strategy"], params["param_set"]) / "signals"
    save_table(weekly, folder / f"weekly_{params['params']['dataset']}.parquet", WEEKLY_COLUMNS)
    return daily


# ---------------------------------------------------------------------------
# cta: contrarian on the CTA positioning index (models/cta.py, MODELS.md §1)
# ---------------------------------------------------------------------------

def load_cta_index(ticker: str, source: str, combo: str, column: str) -> pd.DataFrame:
    """CTA index column per date: _date, cta_index (sorted oldest first).

    File: data/models/cta/<source>/<ticker>/<combo>/index.parquet (newest first).
    The index at t uses the settle of t (lag 1 is on vol only) -> known at t.
    """
    path = get_data_root() / "models" / "cta" / source / ticker / combo / "index.parquet"
    if not path.exists():
        raise FileNotFoundError(f"Missing CTA index: {path} (run runners.run_models first).")
    data = pd.read_parquet(path, columns=["valuedate", column])
    data["_date"] = pd.to_datetime(data["valuedate"], format=DATE_FORMAT)
    data = data.rename(columns={column: "cta_index"})
    return data[["_date", "cta_index"]].sort_values("_date").reset_index(drop=True)


def load_cta_gap_index(ticker: str, source: str, combo: str, column: str = "rank_index") -> pd.DataFrame:
    """CTA crack index from the legs: _date, cta_index (STRATEGIES 2.7g).

    CTAs trade the outrights, not the crack, so crack pressure = crowding of the
    product leg minus crowding of crude. ticker "RB_CL" -> gap = rank_RB - rank_CL
    (-200..+200), re-ranked with the same signed percentile as the outright index
    (models/cta.py step 5, previous index_window - 1 |gap|) -> -100..+100.
    Example: rank_RB +88, rank_CL +5 -> gap +83; 228 of the previous 251 |gap|
    smaller -> +91 (crack crowded long by CTA flow -> fade = short the crack).
    """
    legs = ticker.split("_")
    if len(legs) != 2:
        raise ValueError(f"rank_gap needs a crack ticker like RB_CL, got '{ticker}'.")
    product = load_cta_index(legs[0], source, combo, column).rename(columns={"cta_index": "a"})
    crude = load_cta_index(legs[1], source, combo, column).rename(columns={"cta_index": "b"})
    both = product.merge(crude, on="_date", how="inner").dropna().reset_index(drop=True)
    gap = (both["a"] - both["b"]).to_numpy()

    window = int(load_cta_config()["index_window"])
    index = np.full(len(gap), np.nan)
    for i in range(window - 1, len(gap)):
        index[i] = _signed_pct_index(gap[i - window + 1:i], gap[i:i + 1])[0]
    return pd.DataFrame({"_date": both["_date"], "cta_index": index})


def signal_cta(base: pd.DataFrame, index: pd.Series, entry: str, threshold: float) -> pd.DataFrame:
    """cta: fade CTA crowding.

    entry "touch" (state):  -1 while index >= +threshold, +1 while <= -threshold.
    entry "unwind" (event): -1 on the day the index closes below +threshold after
        a close >= +threshold the day before; +1 on the day it closes above
        -threshold after <= -threshold. Exits come from the exit profile.
    NaN index (warm-up, missing days) -> 0. signal_value = index at t.
    """
    signal = pd.Series(0, index=base.index)
    if entry == "touch":
        signal[index >= threshold] = -1
        signal[index <= -threshold] = 1
    elif entry == "unwind":
        prev = index.groupby(base["mseries"]).shift(1)
        signal[(prev >= threshold) & (index < threshold)] = -1
        signal[(prev <= -threshold) & (index > -threshold)] = 1
    else:
        raise ValueError(f"Unknown cta entry '{entry}' (touch | unwind).")
    return base.assign(signal_value=index, signal=signal)


def signal_cta_band(
    base: pd.DataFrame,
    index: pd.Series,
    enter: float,
    exit_at: float | None,
    exit_back: bool = False,
) -> pd.DataFrame:
    """cta band: follow the CTA build-up, step out before the crowd is full.

    signal (entry event): +1 on the day the index crosses up through +enter
        (prev < enter, today >= enter and < exit_at); -1 mirror at -enter.
    hold (state the engine keeps): set by an entry event, back to 0 when the
        index reaches +exit_at (long) / -exit_at (short), or flipped by an
        opposite entry event. Falling back below enter does NOT end it:
        the trade then ends on TP / SL / MAXHOLD (exit profile).
    Re-arm: a new entry needs a fresh cross, so 90 -> 70 or an SL with the
    index still at 70 does not re-enter; 70 -> 45 -> 55 does.
    exit_at None: no upper exit. exit_back True: hold also ends when the
    index falls back below +enter (long) / above -enter (short), e.g.
    45 -> 50 enter, 47 exit (variant "cross"; band = exit_back False).
    """
    hi = np.inf if exit_at is None else float(exit_at)
    signal = np.zeros(len(base), dtype=int)
    hold = np.zeros(len(base), dtype=int)
    values = index.to_numpy(dtype=float)
    for _, rows in base.groupby("mseries").indices.items():
        state, prev = 0, np.nan
        for i in rows:
            x = values[i]
            if np.isnan(x):
                state, prev = 0, np.nan
                continue
            if not np.isnan(prev) and prev < enter <= x < hi:
                state = signal[i] = 1
            elif not np.isnan(prev) and prev > -enter >= x > -hi:
                state = signal[i] = -1
            elif state == 1 and (x >= hi or (exit_back and x < enter)):
                state = 0
            elif state == -1 and (x <= -hi or (exit_back and x > -enter)):
                state = 0
            hold[i] = state
            prev = x
    return base.assign(signal_value=index, signal=signal, hold=hold)


def load_cta_flow(ticker: str, source: str, combo: str, kind: str, lookback: int = 3) -> pd.DataFrame:
    """CTA flow per date: _date, flow (pos units).

    kind "ladder0": dpos of the ladder row k = 0 = pos tomorrow at an unchanged
        settle minus pos today (anchors / vol windows rolling). Known at the
        close of t, about tomorrow -> forward-looking.
    kind "past": pos_t - pos_{t-lookback} from index.parquet (what CTAs
        already did; ~ price momentum). Control for "ladder0".
    """
    folder = get_data_root() / "models" / "cta" / source / ticker / combo
    if kind == "ladder0":
        path = folder / "ladder.parquet"
        if not path.exists():
            raise FileNotFoundError(f"Missing CTA ladder: {path} (run runners.run_models first).")
        data = pd.read_parquet(path, columns=["valuedate", "k", "dpos"])
        data = data.loc[np.isclose(data["k"].astype(float), 0.0)].rename(columns={"dpos": "flow"})
    elif kind == "past":
        path = folder / "index.parquet"
        data = pd.read_parquet(path, columns=["valuedate", "pos"])
        data["_date"] = pd.to_datetime(data["valuedate"], format=DATE_FORMAT)
        data = data.sort_values("_date")
        data["flow"] = data["pos"] - data["pos"].shift(lookback)
    else:
        raise ValueError(f"Unknown flow kind '{kind}' (ladder0 | past).")
    data["_date"] = pd.to_datetime(data["valuedate"], format=DATE_FORMAT)
    return data[["_date", "flow"]].sort_values("_date").reset_index(drop=True)


def signal_cta_flow(base: pd.DataFrame, flow: pd.Series, z: float, window: int) -> pd.DataFrame:
    """cta flow: trade with the CTA flow when it is unusually large.

    z_t = flow_t / std(flow over the trailing `window` rows incl. t, full window
    required) -> no look-ahead. +1 if z > z, -1 if z < -z, else 0 (state).
    signal_value = z.
    """
    std = flow.groupby(base["mseries"]).transform(
        lambda x: x.rolling(window, min_periods=window).std()
    )
    value = (flow / std).where(std > 0)
    signal = pd.Series(0, index=base.index)
    signal[value > z] = 1
    signal[value < -z] = -1
    return base.assign(signal_value=value, signal=signal)


def signal_cta_persist(base: pd.DataFrame, pos: pd.Series, n: int, k: int) -> pd.DataFrame:
    """cta persist: CTAs keep adding on the same side as their book.

    dpos_t = pos_t - pos_{t-1}. Long condition: dpos > 0 on >= k of the last
    n days (incl. t) AND pos_t > 0 (new longs, not short covering); short:
    dpos < 0 on >= k of n AND pos_t < 0. signal = entry EVENT on the first
    day the condition turns on (off -> on); exits come from the exit profile
    only, and there is no re-entry until the condition turns off and on again.
    signal_value = count of same-side days in the window (+ long / - short).
    """
    by = base["mseries"]
    dpos = pos.groupby(by).diff()
    ups = (dpos > 0).astype(float).where(dpos.notna())
    downs = (dpos < 0).astype(float).where(dpos.notna())
    n_up = ups.groupby(by).transform(lambda x: x.rolling(n, min_periods=n).sum())
    n_dn = downs.groupby(by).transform(lambda x: x.rolling(n, min_periods=n).sum())
    long_on = (n_up >= k) & (pos > 0)
    short_on = (n_dn >= k) & (pos < 0)
    long_prev = long_on.groupby(by).shift(1, fill_value=False)
    short_prev = short_on.groupby(by).shift(1, fill_value=False)
    signal = pd.Series(0, index=base.index)
    signal[long_on & ~long_prev] = 1
    signal[short_on & ~short_prev] = -1
    value = n_up.where(pos > 0, -n_dn)
    return base.assign(signal_value=value, signal=signal)


def _build_cta(ticker: str, source: str, params: dict) -> pd.DataFrame:
    """cta: radj base rows (traded mseries) + CTA index joined on date."""
    p = params["params"]
    radj = load_px(ticker, source, "radj", p["dataset"])
    base = (
        radj.loc[radj["mseries"].isin([int(m) for m in p["mseries"]]),
                 ["_date", "mseries", "matkey", "value"]]
        .sort_values(["mseries", "_date"])
        .reset_index(drop=True)
    )
    if p["entry"] == "flow":
        flow = load_cta_flow(ticker, source, p["combo"], p["flow"], int(p.get("lookback", 3)))
        series = base[["_date"]].merge(flow, on="_date", how="left")["flow"]
        series.index = base.index
        out = signal_cta_flow(base, series, float(p["z"]), int(p["window"]))
        out["signal_value"] = out["signal_value"].round(4)
        return out[["_date", "mseries", "matkey", "signal_value", "signal"]]

    if p["entry"] == "persist":
        pos = load_cta_index(ticker, source, p["combo"], "pos")
        series = base[["_date"]].merge(pos, on="_date", how="left")["cta_index"]
        series.index = base.index
        out = signal_cta_persist(base, series, int(p["n"]), int(p["k"]))
        out["signal_value"] = out["signal_value"].round(4)
        return out[["_date", "mseries", "matkey", "signal_value", "signal"]]

    if p["index"] == "rank_gap":            # crack: product leg minus crude (2.7g)
        cta = load_cta_gap_index(ticker, source, p["combo"])
    else:
        cta = load_cta_index(ticker, source, p["combo"], p["index"])
    index = base[["_date"]].merge(cta, on="_date", how="left")["cta_index"]
    index.index = base.index
    if p["entry"] == "sign":
        # Trend with the CTA book: +1 while index > 0, -1 while < 0 (always in).
        signal = np.sign(index).fillna(0).astype(int)
        out = base.assign(signal_value=index, signal=signal)
        out["signal_value"] = out["signal_value"].round(4)
        return out[["_date", "mseries", "matkey", "signal_value", "signal"]]
    if p["entry"] == "band":
        out = signal_cta_band(
            base,
            index,
            float(p["enter"]),
            None if p.get("exit_at") is None else float(p["exit_at"]),
            bool(p.get("exit_back", False)),
        )
    else:
        out = signal_cta(base, index, p["entry"], float(p["threshold"]))
    out["signal_value"] = out["signal_value"].round(4)
    extra = ["hold"] if "hold" in out else []
    return out[["_date", "mseries", "matkey", "signal_value", "signal"] + extra]


# strategy name -> builder(ticker, source, params) -> signal frame
SIGNAL_BUILDERS = {
    "r2v": _build_r2v,
    "tf": _build_indicator,
    "mom": _build_indicator,
    "mr": _build_indicator,
    "seas": _build_indicator,
    "inv_surp": _build_inv,
    "inv_lvl": _build_inv,
    "cta": _build_cta,
}


def run_signals(
    strategy: str = "r2v",
    param_set: str = "fast10",
    source: str = "eia_historical",
    tickers: list[str] | None = None,
):
    """Build and save signals for one strategy/param_set.

    Writes data/sst/<source>/<T>/<strategy>/<param_set>/signals/<dataset>.parquet
    and params.yaml (blocked only if OOS was revealed and params changed).
    """
    if strategy not in SIGNAL_BUILDERS:
        raise ValueError(f"No signal builder for '{strategy}'.")

    params = resolve_params(strategy, param_set)
    dataset = params["params"]["dataset"]
    tickers = tickers or params["params"]["tickers"]

    for ticker in tickers:
        write_params_snapshot(params, source, ticker)
        signals = SIGNAL_BUILDERS[strategy](ticker, source, params)

        signals["valuedate"] = signals["_date"].dt.strftime(DATE_FORMAT)
        signals["strategy"] = strategy
        signals["ticker"] = ticker
        signals["dataset"] = dataset
        signals = signals.sort_values(["_date", "mseries"])

        path = sst_dir(source, ticker, strategy, param_set) / "signals" / f"{dataset}.parquet"
        columns = SIGNAL_COLUMNS + (["hold"] if "hold" in signals else [])
        saved = save_table(signals, path, columns)

        counts = signals["signal"].value_counts().reindex([1, 0, -1], fill_value=0)
        print(
            f"{ticker} {strategy}/{param_set} signals: {len(signals):,} rows "
            f"(long {counts[1]}, flat {counts[0]}, short {counts[-1]}) -> {saved}"
        )


if __name__ == "__main__":
    run_signals()
