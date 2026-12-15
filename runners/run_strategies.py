"""Run systematic strategies end to end: signals -> backtest (-> report, later).

Usage (repo root):
    python -m runners.run_strategies                 # every param_set of r2v
    python -c "from runners.run_strategies import run_strategies; run_strategies(param_set='fast10_p80')"
"""

from time import perf_counter

from backtest.engine import run_backtest
from backtest.io import load_strategies_config
from strategies.signals import run_signals


def run_strategies(
    strategy: str = "r2v",
    param_set: str | None = None,
    source: str = "eia_historical",
    tickers: list[str] | None = None,
):
    """Run one param_set, or every param_set of the strategy when None."""
    start_time = perf_counter()
    if param_set is None:
        param_sets = list(load_strategies_config()["strategies"][strategy]["param_sets"])
    else:
        param_sets = [param_set]

    try:
        for name in param_sets:
            print(f"Running {strategy}/{name} on {source}...")
            print("-------------------------------------------------")
            print("Generate signals...")
            run_signals(strategy, name, source, tickers)
            print("Backtest...")
            run_backtest(strategy, name, source, tickers)
            print("-------------------------------------------------")
    finally:
        print(f"Total time: {perf_counter() - start_time:.2f} seconds.")


if __name__ == "__main__":
    run_strategies()
