from time import perf_counter
#EIA
from fetchers.snd.eia.fetch_eia_demand import run_fetch_eia_demand
from fetchers.snd.eia.fetch_eia_inventories import run_fetch_eia_inventories
from fetchers.snd.eia.fetch_eia_production import run_fetch_eia_production
#JODI
from fetchers.snd.jodi.fetch_jodi_inventories import run_fetch_jodi_inventories
from fetchers.snd.jodi.fetch_jodi_production import run_fetch_jodi_production

def run_main_snd_pipeline():
    start_time = perf_counter()
    print("Starting data pipeline...")
    print("-------------------------------------------------")

    try:
        print("Fetch EIA data...")
        run_fetch_eia_demand()
        run_fetch_eia_inventories()
        run_fetch_eia_production()
        print("-------------------------------------------------")
        
        print("Fetch JODI data...")        
        run_fetch_jodi_inventories()
        run_fetch_jodi_production()
        print("-------------------------------------------------")

        print("Data pipeline completed.")

    finally:
        elapsed_seconds = perf_counter() - start_time
        print(f"Total pipeline time: {elapsed_seconds:.2f} seconds.")


if __name__ == "__main__":
    run_main_snd_pipeline()