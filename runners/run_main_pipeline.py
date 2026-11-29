from fetchers.fetch_finzdata import run_fetch_finzdata
from standardize.stdize_finzdata import run_stdize_finzdata


def run_main_pipeline():
    print("Starting data pipeline...")
    print("-------------------------------------------------")
    
    print("Fetch data...")
    run_fetch_finzdata()
    print("-------------------------------------------------")
    
    print("Standardize data...")
    run_stdize_finzdata()
    print("-------------------------------------------------")

    print("Data pipeline completed.")


if __name__ == "__main__":
    run_main_pipeline()