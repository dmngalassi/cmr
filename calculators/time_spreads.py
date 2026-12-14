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


def calculate_time_spreads(
    outright_df: pd.DataFrame,
    spread_name: str,
    spread_config: dict,
    asof: str | None = None,
) -> pd.DataFrame:
    """Calculate one spread ladder from a ticker's standardized outright data."""
    required_columns = STANDARD_COLUMNS
    missing = [column for column in required_columns if column not in outright_df.columns]
    if missing:
        raise ValueError(f"Outright dataframe is missing columns: {missing}")

    if asof is None:
        asof = date.today().strftime("%d-%m-%Y")

    data = outright_df.copy()
    data["_date"] = pd.to_datetime(data["valuedate"], format="%d-%m-%Y")
    data["_value"] = pd.to_numeric(data["value"], errors="coerce")

    records = []
    method = spread_config["method"]

    for valuedate, day in data.groupby("_date", sort=False):
        pairs = []

        if method == "sliding_mseries":
            day["_source_mseries"] = pd.to_numeric(
                day["mseries"], errors="raise"
            ).astype(int)

            if day["_source_mseries"].duplicated().any():
                raise ValueError(
                    f"{spread_name}: duplicate mseries for {valuedate:%d-%m-%Y}."
                )

            day = day.set_index("_source_mseries", drop=False)

            near_start = int(spread_config["near_start"])
            far_start = int(spread_config["far_start"])

            if near_start >= far_start:
                raise ValueError(
                    f"{spread_name}: near_start must be less than far_start."
                )

            last_shift = int(day["_source_mseries"].max()) - far_start

            for shift in range(max(0, last_shift + 1)):
                near_series = near_start + shift
                far_series = far_start + shift

                if near_series in day.index and far_series in day.index:
                    pairs.append(
                        (
                            shift + 1,
                            day.loc[near_series],
                            day.loc[far_series],
                        )
                    )

        elif method == "calendar_month":
            month = int(spread_config["month"])

            day["_matkey"] = day["matkey"].astype(str).str.zfill(6)
            day["_maturity_month"] = day["_matkey"].str[:2].astype(int)
            day["_maturity_year"] = day["_matkey"].str[2:].astype(int)

            eligible = day.loc[day["_maturity_month"] == month].sort_values(
                "_maturity_year"
            )

            if eligible["_matkey"].duplicated().any():
                raise ValueError(
                    f"{spread_name}: duplicate maturity for {valuedate:%d-%m-%Y}."
                )

            # Pair adjacent available contracts; output mseries restarts at 1.
            for index in range(len(eligible) - 1):
                pairs.append(
                    (
                        index + 1,
                        eligible.iloc[index],
                        eligible.iloc[index + 1],
                    )
                )

        else:
            raise ValueError(
                f"{spread_name}: unsupported method {method!r} in spreads.yaml."
            )

        for spread_mseries, near, far in pairs:
            near_value = near["_value"]
            far_value = far["_value"]

            if pd.isna(near_value) or pd.isna(far_value):
                continue

            if near["uom"] != far["uom"]:
                raise ValueError(
                    f"{spread_name}: leg units differ for {valuedate:%d-%m-%Y}."
                )

            near_matkey = str(near["matkey"]).zfill(6)

            records.append(
                {
                    "valuedate": valuedate.strftime("%d-%m-%Y"),
                    "asof": asof,
                    "type": spread_name,
                    "matkey": near_matkey,
                    "mseries": spread_mseries,
                    "value": round(float(near_value) - float(far_value), 3),
                    "uom": near["uom"],
                }
            )

    result = pd.DataFrame(records, columns=STANDARD_COLUMNS)

    if not result.empty:
        result["mseries"] = result["mseries"].astype(int)
        result["value"] = result["value"].astype(float)

        result = (
            result.assign(
                _sort_date=pd.to_datetime(
                    result["valuedate"],
                    format="%d-%m-%Y",
                )
            )
            .sort_values(
                ["_sort_date", "mseries"],
                ascending=[False, True],
            )
            .drop(columns="_sort_date")
            .reset_index(drop=True)
        )

    return result


def run_time_spreads(
    px_dir: str = "px",
    tickers: list[str] | None = None,
    spreads: list[str] | None = None,
):
    """Calculate configured time spreads from each ticker's fixed outright.

    Defaults reproduce the daily pipeline. px_dir points at another price
    tree (e.g. "px/eia_historical"); tickers/spreads restrict the yaml lists.
    """
    with (get_config_root() / "spreads.yaml").open(
        encoding="utf-8"
    ) as file:
        spreads_config = yaml.safe_load(file)["time_spreads"]

    if spreads is not None:
        spreads_config = {name: spreads_config[name] for name in spreads}

    tickers_root = get_tickers_root()
    asof = date.today().strftime("%d-%m-%Y")

    configured_tickers = list(
        dict.fromkeys(
            ticker
            for spread_config in spreads_config.values()
            for ticker in spread_config["tickers"]
        )
    )
    if tickers is not None:
        configured_tickers = [t for t in configured_tickers if t in tickers]

    for ticker in configured_tickers:
        outright_path = (
            tickers_root / ticker / px_dir / "fixed" / "outright.parquet"
        )

        if not outright_path.exists():
            raise FileNotFoundError(
                f"Outright file not found for {ticker}: {outright_path}"
            )

        outright_df = pd.read_parquet(outright_path)
        fixed_path = tickers_root / ticker / px_dir / "fixed"

        for spread_name, spread_config in spreads_config.items():
            if ticker not in spread_config["tickers"]:
                continue

            spread_df = calculate_time_spreads(
                outright_df=outright_df,
                spread_name=spread_name,
                spread_config=spread_config,
                asof=asof,
            )

            if spread_df.empty:
                print(f"{ticker} {spread_name}: no spread observations produced.")
                continue

            output_path = fixed_path / f"{spread_name}.parquet"
            saved_path = save_formatted_parquet(
                spread_df,
                output_path,
                STANDARD_COLUMNS,
            )

            print(
                f"{ticker} {spread_name}: saved {len(spread_df):,} rows "
                f"to {saved_path}"
            )


if __name__ == "__main__":
    run_time_spreads()