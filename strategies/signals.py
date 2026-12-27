"""Signal generation: what position do we want at the close of day t?

Runs the builder of a strategy and saves its signals. The strategies live in strategies/v1/.
Signals are NOT lagged here: the one-day execution lag lives only in backtest/engine.py.

To add a strategy: write a builder(ticker, source, params) in strategies/v1/ that returns
_date, mseries, matkey, signal_value, signal (+ optional hold, report), then register it below.
"""

from backtest.io import (
    DATE_FORMAT,
    resolve_params,
    save_table,
    sst_dir,
    write_params_snapshot,
)
from strategies.v1.carry import build_carry
from strategies.v1.cover import build_cover
from strategies.v1.crack_curve import build_crack_curve
from strategies.v1.cta import build_cta
from strategies.v1.curve_mom import build_curve_mom
from strategies.v1.margin import build_margin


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


# strategy name (= block in config/strategies.yaml) -> builder
SIGNAL_BUILDERS = {
    "carry": build_carry,
    "cover": build_cover,
    "margin": build_margin,
    "cta": build_cta,
    "curve_mom": build_curve_mom,
    "crack_curve": build_crack_curve,
}


def run_signals(
    strategy: str = "carry",
    param_set: str = "m2_q_v60",
    source: str = "live",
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
        columns = SIGNAL_COLUMNS + [c for c in ("hold", "report") if c in signals]
        saved = save_table(signals, path, columns)

        counts = signals["signal"].value_counts().reindex([1, 0, -1], fill_value=0)
        print(
            f"{ticker} {strategy}/{param_set} signals: {len(signals):,} rows "
            f"(long {counts[1]}, flat {counts[0]}, short {counts[-1]}) -> {saved}"
        )


if __name__ == "__main__":
    run_signals()
