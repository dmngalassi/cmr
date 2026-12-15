"""One-off: run the price calculation chain on the EIA NYMEX history.

Not part of the daily pipeline: EIA data is frozen (last print 05-04-2024).
Run once after fetch_eia_historical + stdize_eia_historical.

Reads/writes data/tickers/<ticker>/px/eia_historical/{fixed,radj,vol,var,...}
using the same calculators as the live pipeline, restricted to what M1-M4
EIA data supports:
    tickers      : CL, RB, HO + cracks RB_CL, HO_CL   (no Brent at EIA)
    time spreads : ts12, ts14 (single M1-M4 series)  (ts26/JJ/DD need > M4)
    roll adjust  : outright, ts12 (not ts14: no M5); calendars from the expiry rule
                   (utils/expiry_rules.py), same 3-weekday roll convention
Step 0 checks the rule against expiry.yaml and stops on any mismatch.
"""

from time import perf_counter

import pandas as pd

from analytics.technicals import run_technicals_calc
from analytics.var_vol import run_rolling_var_vol_calc
from calculators.crack_spreads import run_crack_spreads
from calculators.roll_adjust import run_roll_adjust
from calculators.time_spreads import run_time_spreads
from utils.expiry_rules import (
    EXPIRY_RULES,
    check_rule_against_expiry_yaml,
    expiries_for_matkeys,
)
from utils.paths import get_tickers_root


PX_DIR = "px/eia_historical"
ROOTS = list(EXPIRY_RULES)            # CL, RB, HO
CRACKS = ["RB_CL", "HO_CL"]
TICKERS = ROOTS + CRACKS
TIME_SPREADS = ["ts12", "ts14"]
DATASETS = ["outright", "ts12"]  # ts14 out: no M5 to roll into


def _rule_expiries() -> dict:
    """Rule-based {root: {matkey: LTD}} for every matkey in the EIA outrights."""
    tickers_root = get_tickers_root()
    expiries = {}
    for root in ROOTS:
        path = tickers_root / root / PX_DIR / "fixed" / "outright.parquet"
        matkeys = pd.read_parquet(path, columns=["matkey"])["matkey"]
        expiries[root] = expiries_for_matkeys(root, matkeys)
    return expiries


def _step(title: str, func, **kwargs):
    print(title)
    func(**kwargs)
    print("-------------------------------------------------")


def run_eia_historical_calcs():
    """Run cracks, time spreads, roll adjust, vol/VaR and technicals on EIA data."""
    start_time = perf_counter()
    print("Starting EIA historical calculations...")
    print("-------------------------------------------------")

    try:
        print("Check expiry rule against expiry.yaml...")
        mismatches = check_rule_against_expiry_yaml(ROOTS)
        if not mismatches.empty:
            print(mismatches.to_string())
            raise ValueError(
                "Expiry rule disagrees with expiry.yaml; fix the rule first."
            )
        print("-------------------------------------------------")

        _step(
            "Calculate crack spreads...",
            run_crack_spreads,
            px_dir=PX_DIR,
            spreads=CRACKS,
        )
        _step(
            "Calculate time spreads...",
            run_time_spreads,
            px_dir=PX_DIR,
            tickers=TICKERS,
            spreads=TIME_SPREADS,
        )
        _step(
            "Adjust for roll...",
            run_roll_adjust,
            px_dir=PX_DIR,
            tickers=TICKERS,
            files=DATASETS,
            expiries=_rule_expiries(),
        )
        _step(
            "Calculate rolling volatility and historical VaR...",
            run_rolling_var_vol_calc,
            px_dir=PX_DIR,
            roots=TICKERS,
            datasets=DATASETS,
        )
        _step(
            "Calculate technical indicators...",
            run_technicals_calc,
            px_dir=PX_DIR,
            roots=TICKERS,
            datasets=DATASETS,
        )
        print("EIA historical calculations completed.")

    finally:
        print(f"Total time: {perf_counter() - start_time:.2f} seconds.")


if __name__ == "__main__":
    run_eia_historical_calcs()
