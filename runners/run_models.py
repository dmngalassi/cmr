"""Run market-state models (see models/MODELS.md).

Edit MODELS_TO_RUN to choose what runs, then (repo root):
    python -m runners.run_models
From code:
    run_models("cta", tickers=["CL"])
"""

from time import perf_counter

from models.cta import run_cta


MODEL_RUNNERS = {
    "cta": run_cta,
}

# Models run by default.
MODELS_TO_RUN = ["cta"]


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
