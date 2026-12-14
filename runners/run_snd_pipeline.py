from time import perf_counter
#EIA
from fetchers.snd.eia.fetch_eia_demand import run_eia_demand
from fetchers.snd.eia.fetch_eia_inventories import run_eia_stocks
from fetchers.snd.eia.fetch_eia_production import run_eia_production
from fetchers.snd.eia.fetch_eia_weekly_balance import run_eia_weekly_balance
from fetchers.snd.eia.fetch_eia_weekly_detailed_balance import run_eia_weekly_detailed_balance
from fetchers.snd.eia.fetch_eia_yields import run_eia_yields
#JODI
from fetchers.snd.jodi.fetch_jodi_inventories import run_jodi_closing_stocks
from fetchers.snd.jodi.fetch_jodi_production import run_jodi_production

def run_main_snd_pipeline():
    start_time = perf_counter()
    print("Starting data pipeline...")
    print("-------------------------------------------------")

    try:
        print("Fetch EIA data...")
        run_eia_demand()
        run_eia_stocks()
        run_eia_production()
        run_eia_weekly_balance()
        run_eia_weekly_detailed_balance()
        run_eia_yields()
        print("-------------------------------------------------")
        
        print("Fetch JODI data...")        
        run_jodi_closing_stocks()
        run_jodi_production()
        print("-------------------------------------------------")

        print("Data pipeline completed.")

    finally:
        elapsed_seconds = perf_counter() - start_time
        print(f"Total pipeline time: {elapsed_seconds:.2f} seconds.")


if __name__ == "__main__":
    run_main_snd_pipeline()