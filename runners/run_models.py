"""Run market-state models and their input data (see models/MODELS.md).

Edit MODELS_TO_RUN to choose what runs, then (repo root):
    python -m runners.run_models
From code:
    run_models("cta", tickers=["CL"])
    run_models("cot")                       # CFTC COT fetch only
"""

from time import perf_counter

from fetchers.cot.fetch_cftc_cot import run_fetch_cftc_cot
from models.cta import run_cta
from models.cta_k import run_cta_k, run_cta_validation
from models.index_roll import run_index_roll


MODEL_RUNNERS = {
    "cot": run_fetch_cftc_cot,   # data: COT (CFTC + ICE Brent), validation target for cta, config/cot.yaml
    "cta": run_cta,
    "cta_k": run_cta_k,  # rolling COT scale K (needs cot + cta outputs)
    "cta_validation": run_cta_validation,  # COT validation of the combo grid (needs cot only); NOT in the default run
    "index_roll": run_index_roll,  # BCOM / GSCI roll vs OI, config/index_roll.yaml
}

# Run by default, in this order.
MODELS_TO_RUN = ["cot", "cta", "cta_k", "index_roll"]


def run_models(
    models: str | list[str] | None = None,
    source: str | None = None,
    tickers: list[str] | None = None,
):
    """Run each model's run_* function. source/tickers None -> config/models.yaml."""
    start_time = perf_counter()
    if models is None:
        models = MODELS_TO_RUN
    elif isinstance(models, str):
        models = [models]
    unknown = [name for name in models if name not in MODEL_RUNNERS]
    if unknown:
        raise KeyError(f"Unknown models {unknown}. Choose from {list(MODEL_RUNNERS)}.")

    for name in models:
        print(f"Running model {name}...")
        print("-------------------------------------------------")
        MODEL_RUNNERS[name](source=source, tickers=tickers)
        print("-------------------------------------------------")

    print(f"Done in {perf_counter() - start_time:.1f}s")


if __name__ == "__main__":
    run_models()
