from datetime import date

import pandas as pd
import yaml
from dotenv import load_dotenv

from utils.paths import get_config_root, get_project_root, get_tickers_root
from utils.savers import save_formatted_parquet
from standardizers.stitch_live import run_stitch_live


def run_stdize_finzdata():
    load_dotenv(get_project_root() / ".env")

    with (get_config_root() / "futures.yaml").open(encoding="utf-8") as file:
        futures_config = yaml.safe_load(file)

    month_codes = futures_config["contract_month_codes"]
    measure_uom = futures_config["measure_uom"]

    expected_columns = [
        "valuedate",
        "asof",
        "type",
        "matkey",
        "mseries",
        "value",
        "uom",
    ]

    asof = date.today().strftime("%d-%m-%Y")
    tickers_root = get_tickers_root()

    for root, root_config in futures_config["roots"].items():
        print(f"\nStandardizing {root}...")

        raw_path = tickers_root / root / "px" / "fixed" / "raw.parquet"
        raw = pd.read_parquet(raw_path)

        # Derive month and year from each contract code, using futures.yaml.
        month_code = raw["contract"].str[-3]
        raw["_month"] = month_code.map(month_codes)
        raw["_year"] = ("20" + raw["contract"].str[-2:]).astype(int)
        raw["_date"] = pd.to_datetime(raw["date"]).dt.normalize()

        if raw["_month"].isna().any():
            unknown_codes = sorted(month_code[raw["_month"].isna()].unique())
            raise ValueError(
                f"{root}: month codes missing from futures.yaml: {unknown_codes}"
            )

        price_parts = []
        oi_parts = []
        volume_parts = []

        for valuedate, day in raw.groupby("_date", sort=False):
            day = (
                day.sort_values(["_year", "_month"])
                .drop_duplicates("contract")
                .head(24)
                .reset_index(drop=True)
                .copy()
            )

            day["mseries"] = range(1, len(day) + 1)
            day["matkey"] = (
                day["_month"].astype(int).astype(str).str.zfill(2)
                + day["_year"].astype(int).astype(str)
            )

            base = pd.DataFrame(
                {
                    "valuedate": valuedate.strftime("%d-%m-%Y"),
                    "asof": asof,
                    "type": "outright",
                    "matkey": day["matkey"].to_numpy(),
                    "mseries": day["mseries"].to_numpy(),
                }
            )

            price = base.copy()
            price["value"] = (
                pd.to_numeric(day["close"]).astype(float).round(4).to_numpy()
            )
            price["uom"] = root_config["price_uom"]
            price_parts.append(price[expected_columns])

            oi = base.copy()
            oi["value"] = (
                pd.to_numeric(day["open_interest"]).astype("Int64").to_numpy()
            )
            oi["uom"] = measure_uom["oi"]
            oi_parts.append(oi[expected_columns])

            volume = base.copy()
            volume["value"] = (
                pd.to_numeric(day["volume"]).astype("Int64").to_numpy()
            )
            volume["uom"] = measure_uom["volume"]
            volume_parts.append(volume[expected_columns])

        price_df = pd.concat(price_parts, ignore_index=True)
        oi_df = pd.concat(oi_parts, ignore_index=True)
        volume_df = pd.concat(volume_parts, ignore_index=True)

        for df in (price_df, oi_df, volume_df):
            df["_sort_date"] = pd.to_datetime(
                df["valuedate"], format="%d-%m-%Y"
            )
            df.sort_values(
                ["_sort_date", "mseries"],
                ascending=[False, True],
                inplace=True,
            )
            df.drop(columns="_sort_date", inplace=True)
            df.reset_index(drop=True, inplace=True)

        fixed_path = tickers_root / root / "px" / "fixed"

        save_formatted_parquet(
            price_df,
            fixed_path / "outright.parquet",
            expected_columns,
        )
        save_formatted_parquet(
            oi_df,
            fixed_path / "oi.parquet",
            expected_columns,
        )
        save_formatted_parquet(
            volume_df,
            fixed_path / "volume.parquet",
            expected_columns,
        )

        print(
            f"{root}: saved {len(price_df):,} rows per measure "
            f"to {fixed_path}"
        )

    # Prices step 2: overlay Barchart history (Barchart wins on overlap, M1-M18,
    # preliminary OI/volume dropped). Rewrites live fixed outright/oi/volume.
    print("\nStitching Barchart history into live...")
    run_stitch_live(tickers=tuple(futures_config["roots"]), dry_run=False)


if __name__ == "__main__":
    run_stdize_finzdata()