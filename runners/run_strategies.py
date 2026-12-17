"""Run systematic strategies end to end: signals -> backtest -> IS report.
 
Edit STRATEGIES_TO_RUN to choose what runs, then (repo root):
    python -m runners.run_strategies
One strategy / param set from code:
    run_strategies("tf")                    # every param set of tf
    run_strategies("r2v", "trend_p80")      # one param set
"""
 
from time import perf_counter
 
from backtest.engine import run_backtest
from backtest.io import load_strategies_config
from backtest.report import run_report
from strategies.signals import run_signals
 
 
# Strategy families run by default (names = blocks in config/strategies.yaml).
# r2v is left out: its candidate sets are frozen after the OOS reveal.
STRATEGIES_TO_RUN = ["r2v", "tf", "mom", "mr", "seas", "inv_surp", "inv_lvl", "cta"]
 
 
def run_strategies(
    strategies: str | list[str] | None = None,
    param_set: str | None = None,
    source: str = "eia_historical",
    tickers: list[str] | None = None,
    report: bool = True,
):
    """Run signals + backtest (+ IS report) for each strategy.
 
    strategies: one name, a list, or None -> STRATEGIES_TO_RUN.
    param_set:  one named set (only with a single strategy), or None -> all sets.
    report:     print the IS Sharpe / net_R tables per strategy at the end.
    """
    start_time = perf_counter()
    if strategies is None:
        strategies = STRATEGIES_TO_RUN
    elif isinstance(strategies, str):
        strategies = [strategies]
    if param_set is not None and len(strategies) != 1:
        raise ValueError("param_set needs exactly one strategy.")
 
    config = load_strategies_config()["strategies"]
    unknown = [name for name in strategies if name not in config]
    if unknown:
        raise KeyError(f"Not in config/strategies.yaml: {unknown}")
 
    try:
        for strategy in strategies:
            param_sets = [param_set] if param_set else list(config[strategy]["param_sets"])
            for name in param_sets:
                print(f"Running {strategy}/{name} on {source}...")
                print("-------------------------------------------------")
                print("Generate signals...")
                run_signals(strategy, name, source, tickers)
                print("Backtest...")
                run_backtest(strategy, name, source, tickers)
                print("-------------------------------------------------")
            if report:
                print(f"IS report: {strategy}")
                run_report(strategy, param_set, source)
                print("=================================================")
    finally:
        print(f"Total time: {perf_counter() - start_time:.2f} seconds.")
 
 
if __name__ == "__main__":
    run_strategies()
 