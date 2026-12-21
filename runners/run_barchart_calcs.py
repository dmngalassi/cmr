"""One-off: Barchart backfill pipeline (IMP-012). Not part of the daily run.

Reads/writes data/barchart/tickers/<ticker>/px/{fixed,radj,vol,var,...}
using the same calculators as the live pipeline, with source="barchart"
and roll calendars from config/expiry_barchart.yaml.

    1. load      : CSVs -> raw.parquet (append-only)     all roots in barchart.yaml
    2. stdize    : raw -> fixed outright/oi/volume       all roots in barchart.yaml
    3. expiries  : build config/expiry_barchart.yaml     all roots in barchart.yaml
    4. calcs     : spreads, time spreads, roll adjust, vol/VaR, technicals
                   ONLY on TICKERS below (main contracts + their spreads).
                   Swaps/diffs stay fixed-only (refining model aligns on matkey).

Steps 1-3 can be skipped (e.g. to re-run calcs only): run_barchart_calcs(load=False, ...).
"""

from time import perf_counter

from analytics.technicals import run_technicals_calc
from analytics.var_vol import run_rolling_var_vol_calc
from calculators.crack_spreads import run_crack_spreads
from calculators.geo_spreads import run_geo_spreads
from calculators.roll_adjust import run_roll_adjust
from calculators.time_spreads import run_time_spreads
from fetchers.prices.load_barchart import run_load_barchart
from standardizers.stdize_barchart import run_stdize_barchart
from utils.barchart_expiries import load_barchart_expiries, run_build_barchart_expiries


SOURCE = "barchart"
ROOTS = ["CL", "B", "RB", "HO"]
GEO = ["B_CL"]
CRACKS = ["RB_CL", "HO_CL"]
TICKERS = ROOTS + GEO + CRACKS
TIME_SPREADS = ["ts12", "ts14", "ts26", "tsJJ", "tsDD"]
DATASETS = ["outright", "ts12", "ts14", "ts26"]


def _step(title: str, func, **kwargs):
    print(title)
    result = func(**kwargs)
    print("-------------------------------------------------")
    return result


def run_barchart_calcs(load: bool = True, stdize: bool = True, expiries: bool = True):
    """Run the Barchart backfill: load -> stdize -> expiries -> calcs on TICKERS."""
    start_time = perf_counter()
    print("Starting Barchart pipeline...")
    print("-------------------------------------------------")

    try:
        if load:
            _step("Load Barchart CSVs to raw...", run_load_barchart)
        if stdize:
            _step("Standardize Barchart contracts...", run_stdize_barchart)
        if expiries:
            _step("Build Barchart roll calendars...", run_build_barchart_expiries)

        _step("Calculate locational spreads...", run_geo_spreads,
              source=SOURCE, spreads=GEO)
        _step("Calculate crack spreads...", run_crack_spreads,
              source=SOURCE, spreads=CRACKS)
        _step("Calculate time spreads...", run_time_spreads,
              source=SOURCE, tickers=TICKERS, spreads=TIME_SPREADS)
        _step("Adjust for roll...", run_roll_adjust,
              source=SOURCE, tickers=TICKERS, files=DATASETS,
              expiries=load_barchart_expiries())
        _step("Calculate rolling volatility and historical VaR...", run_rolling_var_vol_calc,
              source=SOURCE, roots=TICKERS, datasets=DATASETS)
        _step("Calculate technical indicators...", run_technicals_calc,
              source=SOURCE, roots=TICKERS, datasets=DATASETS)
        print("Barchart pipeline completed.")

    finally:
        print(f"Total time: {perf_counter() - start_time:.2f} seconds.")


if __name__ == "__main__":
    run_barchart_calcs()
