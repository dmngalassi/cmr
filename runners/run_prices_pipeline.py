from fetchers.prices.fetch_finzdata import run_fetch_finzdata
from standardizers.stdize_finzdata import run_stdize_finzdata
from calculators.time_spreads import run_time_spreads
from calculators.roll_adjust import run_roll_adjust


def run_main_pipeline():
    print("Starting data pipeline...")
    print("-------------------------------------------------")
    
    print("Fetch data...")
    run_fetch_finzdata()
    print("-------------------------------------------------")
    
    print("Standardize data...")
    run_stdize_finzdata()
    print("-------------------------------------------------")

    print("Calculate time spreads...")
    run_time_spreads()
    print("-------------------------------------------------")

    print("Adjust for roll...")
    run_roll_adjust()
    print("-------------------------------------------------")

    print("Data pipeline completed.")


if __name__ == "__main__":
    run_main_pipeline()