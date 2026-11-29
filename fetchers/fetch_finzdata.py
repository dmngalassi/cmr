import os
import time

import finzdata as fd
from dotenv import load_dotenv

from utils.paths import get_project_root, get_tickers_root
from utils.savers import save_raw_parquet


# Load .env from the repository root.
load_dotenv(get_project_root() / ".env")

if not os.getenv("FINZDATA_API_KEY"):
    raise RuntimeError("FINZDATA_API_KEY is missing from the repo's .env file.")

client = fd.Client()
tickers_root = get_tickers_root()

raw_data = {}

for i, ticker in enumerate(("CL", "B", "HO", "RB")):
    print(f"Pulling raw {ticker} futures data...")

    # One request returns the available contracts for this root.
    df = client.futures(ticker, continuous=False)
    raw_data[ticker] = df

    output_path = (
        tickers_root
        / ticker
        / "px"
        / "fixed"
        / "raw.parquet"
    )
    saved_path = save_raw_parquet(df, output_path)

    print(
        f"{ticker}: saved {len(df):,} rows, "
        f"{df['contract'].nunique()} contracts to {saved_path}"
    )

    # Brief pause between roots to stay comfortably below the per-minute limit.
    if i < 3:
        time.sleep(1)
