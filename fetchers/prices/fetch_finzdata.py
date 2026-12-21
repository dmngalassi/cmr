import os
import time

import finzdata as fd
from dotenv import load_dotenv

from utils.paths import get_project_root, get_tickers_root
from utils.savers import append_new_raw_parquet


def run_fetch_finzdata():
    load_dotenv(get_project_root() / ".env")

    if not os.getenv("FINZDATA_API_KEY"):
        raise RuntimeError("FINZDATA_API_KEY is missing from the repo's .env file.")

    client = fd.Client()
    tickers_root = get_tickers_root()

    for i, ticker in enumerate(("CL", "B", "HO", "RB")):
        print(f"Pulling raw {ticker} futures data...")

        # One request returns the currently available data for this root.
        df = client.futures(ticker, continuous=False)

        output_path = (
            tickers_root
            / ticker
            / "px"
            / "fixed"
            / "raw.parquet"
        )
        # Replace stored 'preliminary' rows with 'final' ones once the provider publishes them.
        summary = append_new_raw_parquet(df, output_path, upgrade_preliminary=True)
        if summary.get("upgraded_rows"):
            print(f"{ticker}: upgraded {summary['upgraded_rows']:,} preliminary rows to final")

        if summary["added_rows"] == 0 and not summary.get("upgraded_rows"):
            print(f"{ticker}: No new data found. Existing rows left unchanged.")
        else:
            contract_counts = ", ".join(
                f"{contract}: {count:,}"
                for contract, count in summary["added_by_contract"].items()
            )
            print(
                f"{ticker}: added {summary['added_rows']:,} new observations "
                f"({contract_counts}); "
                f"{summary['total_rows']:,} total rows saved to {summary['path']}"
            )

        # Brief pause between roots to stay below the per-minute limit.
        if i < 3:
            time.sleep(1)

if __name__ == "__main__":
    run_fetch_finzdata()