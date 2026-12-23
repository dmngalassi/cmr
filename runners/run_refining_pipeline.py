"""Refinery margin pipeline: prices -> price deck -> static mass balance -> daily margins,
for every config x mode x crude in margin_model.run (config/refining.yaml).

Run from the repo root:  python -m runners.run_refining_pipeline
Needs: data/eia/spot/raw.parquet (fetchers/prices/fetch_eia_spot.py, with the weekly pump prices),
       data/prices/historical and data/rins/epa/rin_daily.parquet.
"""

import pandas as pd

from refining.crude_prices import run_crude_prices
from refining.final_products import run_final_products
from refining.intermediates import run_intermediates
from refining.margins import run_refinery_margins
from refining.mass_balance import load_refining_cfg, run_mass_balance
from refining.octane import run_octane_value
from refining.price_deck import run_price_deck
from refining.rin_cost import run_rin_cost


def run_refining_pipeline(configs: list[str] | None = None, modes: list[str] | None = None,
                          crudes: list[str] | None = None) -> pd.DataFrame:
    run_cfg = load_refining_cfg()["margin_model"]["run"]
    configs = configs or run_cfg.get("configs") or [run_cfg["config"]]
    modes = modes or run_cfg.get("modes") or [run_cfg["mode"]]
    crudes = crudes or run_cfg.get("crudes") or [run_cfg["crude"]]

    # order matters: each step reads the files of the ones before
    for step in (run_crude_prices, run_final_products, run_rin_cost, run_intermediates,
                 run_octane_value, run_price_deck):
        step()
    rows = []
    for config in configs:
        for mode in modes:
            for crude in crudes:
                run_mass_balance(config, mode, crude)
                last = run_refinery_margins(config, mode, crude).iloc[0]
                rows.append({"config": config, "mode": mode, "crude": crude,
                             "valuedate": last["valuedate"], "gross": last["gross_usd_bbl"],
                             "cash": last["cash_usd_bbl"], "net": last["net_usd_bbl"],
                             "net_after_rin": last["net_after_rin_usd_bbl"]})

    summary = pd.DataFrame(rows)
    for column, title in (("net", "Net margin"), ("net_after_rin", "Net margin after RIN")):
        print(f"\n{title}, last day, USD/bbl crude:")
        print(summary.pivot_table(index=["config", "mode"], columns="crude", values=column,
                                  sort=False).round(2).to_string())
    print(f"Refining pipeline done ({len(rows)} runs).")
    return summary


if __name__ == "__main__":
    run_refining_pipeline()
