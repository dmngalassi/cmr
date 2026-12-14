from time import perf_counter

from fetchers.prices.fetch_finzdata import run_fetch_finzdata
from standardizers.stdize_finzdata import run_stdize_finzdata
from calculators.time_spreads import run_time_spreads
from calculators.geo_spreads import run_geo_spreads
from calculators.crack_spreads import run_crack_spreads
from calculators.roll_adjust import run_roll_adjust
from analytics.var_vol import run_rolling_var_vol_calc
from analytics.technicals import run_technicals_calc
from utils.backup_raw_prices import run_backup_raw_prices


def run_main_prices_pipeline():
    start_time = perf_counter()
    print("Starting data pipeline...")
    print("-------------------------------------------------")

    try:
        print("Fetch data...")
        run_fetch_finzdata()
        print("-------------------------------------------------")

        # Back up the only irreplaceable files. A failure here must not stop the pipeline.
        print("Back up raw prices to Google Sheets...")
        try:
            run_backup_raw_prices()
        except Exception as exc:
            print(f"WARNING: raw price backup failed: {exc}")
        print("-------------------------------------------------")

        print("Standardize data...")
        run_stdize_finzdata()
        print("-------------------------------------------------")

        print("Calculate locational spreads...")
        run_geo_spreads()
        print("-------------------------------------------------")

        print("Calculate crack spreads...")
        run_crack_spreads()
        print("-------------------------------------------------")
        
        print("Calculate time spreads...")
        run_time_spreads()
        print("-------------------------------------------------")

        print("Adjust for roll...")
        run_roll_adjust()
        print("-------------------------------------------------")

        print("Calculate rolling volatility and historical VaR...")
        run_rolling_var_vol_calc()
        print("-------------------------------------------------")

        print("Calculate technical indicators...")
        run_technicals_calc()
        print("-------------------------------------------------")

        print("Data pipeline completed.")

    finally:
        elapsed_seconds = perf_counter() - start_time
        print(f"Total pipeline time: {elapsed_seconds:.2f} seconds.")


if __name__ == "__main__":
    run_main_prices_pipeline()