"""Run systematic strategies end to end: signals -> backtest (-> report, later).

Usage (repo root):  python -m runners.run_strategies
"""

from time import perf_counter

from backtest.engine import run_backtest
from strategies.signals import run_signals


def run_strategies(
    strategy: str = "r2v",
    param_set: str = "fast10",
    source: str = "eia_historical",
    tickers: list[str] | None = None,
):
    start_time = perf_counter()
    print(f"Running {strategy}/{param_set} on {source}...")
    print("-------------------------------------------------")
    try:
        print("Generate signals...")
        run_signals(strategy, param_set, source, tickers)
        print("-------------------------------------------------")

        print("Backtest...")
        run_backtest(strategy, param_set, source, tickers)
        print("-------------------------------------------------")
    finally:
        print(f"Total time: {perf_counter() - start_time:.2f} seconds.")


if __name__ == "__main__":
    run_strategies()
