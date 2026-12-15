"""Signal generation: what position do we want at the close of day t?

Signals are NOT lagged here. The one-day execution lag lives only in
backtest/engine.py. Layer rules: .claude/rules/trading.md
(levels from fixed, changes/risk from radj, join on matkey).
"""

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


# strategy name -> builder(ticker, source, params) -> signal frame
SIGNAL_BUILDERS = {
    "r2v": _build_r2v,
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
        saved = save_table(signals, path, SIGNAL_COLUMNS)

        counts = signals["signal"].value_counts().reindex([1, 0, -1], fill_value=0)
        print(
            f"{ticker} {strategy}/{param_set} signals: {len(signals):,} rows "
            f"(long {counts[1]}, flat {counts[0]}, short {counts[-1]}) -> {saved}"
        )


if __name__ == "__main__":
    run_signals()
