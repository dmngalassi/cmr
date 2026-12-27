from datetime import date

import pandas as pd
import yaml

from utils.paths import get_config_root, get_px_root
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


def run_crack_spreads(source: str = "live", spreads: list[str] | None = None):
    """Calculate configured crack spreads from the legs' fixed outrights.

    Defaults reproduce the daily pipeline. source picks the price
    tree (see utils.paths.PRICE_SOURCES); spreads restricts the yaml list.
    """
    with (get_config_root() / "spreads.yaml").open(encoding="utf-8") as file:
        spreads_config = yaml.safe_load(file)

    crack_config = spreads_config["crack_spreads"]
    if spreads is not None:
        crack_config = {name: crack_config[name] for name in spreads}

    asof = date.today().strftime("%d-%m-%Y")

    for spread_name, spread_config in crack_config.items():
        print(f"\nCalculating crack spread {spread_name}...")

        legs = spread_config["legs"]
        if len(legs) < 2:
            raise ValueError(
                f"{spread_name} needs at least two legs; found {len(legs)}."
            )

        # Join the legs on the same date and contract month (matkey).
        result = None
        for ticker in legs:
            path = get_px_root(ticker, source) / "fixed" / "outright.parquet"
            leg = pd.read_parquet(path)[["valuedate", "matkey", "value"]]
            leg["matkey"] = leg["matkey"].astype(str).str.zfill(6)
            if leg.duplicated(["valuedate", "matkey"]).any():
                raise ValueError(
                    f"{ticker} outright has duplicate valuedate/matkey rows."
                )
            leg = leg.rename(columns={"value": f"value_{ticker}"})
            result = leg if result is None else result.merge(
                leg,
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
        result["value"] = sum(
            weight * pd.to_numeric(result[f"value_{ticker}"])
            for ticker, weight in legs.items()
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
            get_px_root(spread_name, source)
            / "fixed"
            / "outright.parquet"
        )
        saved_path = save_formatted_parquet(
            result,
            output_path,
            STANDARD_COLUMNS,
        )

        formula = ", ".join(f"{ticker} {weight:+g}" for ticker, weight in legs.items())
        print(f"{spread_name}: saved {len(result):,} rows ({formula}) to {saved_path}")


if __name__ == "__main__":
    run_crack_spreads()