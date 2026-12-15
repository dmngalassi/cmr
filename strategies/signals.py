"""Signal generation: what position do we want at the close of day t?

Signals are NOT lagged here. The one-day execution lag lives only in
backtest/engine.py. Layer rules: .claude/rules/trading.md
(levels from fixed, changes/risk from radj, join on matkey).
"""

import pandas as pd

from backtest.io import (
    DATE_FORMAT,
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
) -> pd.DataFrame:
    """Roll-to-VaR carry on curve point x (trade Mx+1).

    r2v_x(t) = (fixed price of the contract just before the held one
                - fixed price of the held one) / VaR(Mx+1)(t)
    The held contract is radj mseries x+1's matkey on t (real contract).

    threshold_mode "fixed":
        +1 if r2v > threshold, -1 if r2v < -threshold, else 0.
    threshold_mode "rolling_pct" (regime-adaptive, no look-ahead):
        hi/lo = pct / (1 - pct) quantiles of r2v over the trailing `window`
        observations up to and including t.
        +1 if r2v >= hi and r2v > 0 (top carry of the last year, backwardated)
        -1 if r2v <= lo and r2v < 0 (bottom carry, in contango)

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
    else:
        raise ValueError(f"Unknown threshold_mode '{threshold_mode}'.")
    out["signal_value"] = out["signal_value"].round(4)
    return out[["_date", "mseries", "matkey", "signal_value", "signal"]]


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
        )
        for x in p["x"]
    ]
    return pd.concat(frames, ignore_index=True)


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
