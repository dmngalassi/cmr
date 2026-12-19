"""Refinery margin pipeline: price deck -> static mass balance -> daily margins, per crude.

Run from the repo root:  python -m runners.run_refining_pipeline
Needs data/eia/spot/raw.parquet (fetchers/prices/fetch_eia_spot.py) to exist.
config / mode / crudes default to margin_model.run in config/refining.yaml.
"""

from calculators.refining.margins import run_refinery_margins
from calculators.refining.mass_balance import load_refining_cfg, run_mass_balance
from calculators.refining.price_deck import run_price_deck


def run_refining_pipeline(config: str | None = None, mode: str | None = None,
                          crudes: list[str] | None = None) -> None:
    run_cfg = load_refining_cfg()["margin_model"]["run"]
    crudes = crudes or run_cfg.get("crudes") or [run_cfg["crude"]]

    run_price_deck()
    for crude in crudes:
        run_mass_balance(config, mode, crude)
        run_refinery_margins(config, mode, crude)
    print(f"Refining pipeline done ({', '.join(crudes)}).")


if __name__ == "__main__":
    run_refining_pipeline()
