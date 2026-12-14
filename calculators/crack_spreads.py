from datetime import date

import pandas as pd
import yaml

from utils.paths import get_config_root, get_tickers_root
from utils.savers import save_formatted_parquet


STANDARD_COLUMNS = [
    "valuedate",
    "asof",
    "type",
    "matkey",
    "mseries",
    "value",
    "uom",
]


def run_crack_spreads(px_dir: str = "px", spreads: list[str] | None = None):
    """Calculate configured crack spreads from the legs' fixed outrights.

    Defaults reproduce the daily pipeline. px_dir points at another price
    tree (e.g. "px/eia_historical"); spreads restricts the yaml list.
    """
    with (get_config_root() / "spreads.yaml").open(encoding="utf-8") as file:
        spreads_config = yaml.safe_load(file)

    crack_config = spreads_config["crack_spreads"]
    if spreads is not None:
        crack_config = {name: crack_config[name] for name in spreads}

    tickers_root = get_tickers_root()
    asof = date.today().strftime("%d-%m-%Y")

    for spread_name, spread_config in crack_config.items():
        print(f"\nCalculating crack spread {spread_name}...")

        legs = list(spread_config["legs"].items())
        if len(legs) != 2:
            raise ValueError(
                f"{spread_name} must have exactly two legs; found {len(legs)}."
            )

        (first_ticker, first_weight), (second_ticker, second_weight) = legs

        first_path = (
            tickers_root / first_ticker / px_dir / "fixed" / "outright.parquet"
        )
        second_path = (
            tickers_root / second_ticker / px_dir / "fixed" / "outright.parquet"
        )

        first = pd.read_parquet(first_path)[["valuedate", "matkey", "value"]]
        second = pd.read_parquet(second_path)[["valuedate", "matkey", "value"]]

        for ticker, df in ((first_ticker, first), (second_ticker, second)):
            df["matkey"] = df["matkey"].astype(str).str.zfill(6)
            if df.duplicated(["valuedate", "matkey"]).any():
                raise ValueError(
                    f"{ticker} outright has duplicate valuedate/matkey rows."
                )

        first = first.rename(columns={"value": f"value_{first_ticker}"})
        second = second.rename(columns={"value": f"value_{second_ticker}"})

        result = first.merge(
            second,
            on=["valuedate", "matkey"],
            how="inner",
            validate="one_to_one",
        )

        if result.empty:
            print(f"{spread_name}: no matching date/maturity rows; skipped.")
            continue

        result["_valuedate"] = pd.to_datetime(
            result["valuedate"], format="%d-%m-%Y"
        )
        result["_maturity"] = pd.to_datetime(result["matkey"], format="%m%Y")
        result = result.sort_values(["_valuedate", "_maturity"]).copy()

        result["mseries"] = result.groupby("valuedate").cumcount() + 1
        result["value"] = (
            first_weight * pd.to_numeric(result[f"value_{first_ticker}"])
            + second_weight * pd.to_numeric(result[f"value_{second_ticker}"])
        ).round(3)
        result["asof"] = asof
        result["type"] = "outright"
        result["uom"] = spread_config["uom"]

        result = (
            result.sort_values(
                ["_valuedate", "mseries"],
                ascending=[False, True],
            )[STANDARD_COLUMNS]
            .reset_index(drop=True)
        )

        output_path = (
            tickers_root
            / spread_name
            / px_dir
            / "fixed"
            / "outright.parquet"
        )
        saved_path = save_formatted_parquet(
            result,
            output_path,
            STANDARD_COLUMNS,
        )

        print(
            f"{spread_name}: saved {len(result):,} rows "
            f"({first_ticker} {first_weight:+g}, "
            f"{second_ticker} {second_weight:+g}) to {saved_path}"
        )


if __name__ == "__main__":
    run_crack_spreads()