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


def run_technicals_calc(
    px_dir: str = "px",
    roots: list[str] | None = None,
    datasets: list[str] | None = None,
):
    """Calculate configured technical indicators for all available mseries.

    Defaults reproduce the daily pipeline. px_dir points at another price
    tree (e.g. "px/eia_historical"); roots/datasets override the yaml lists.
    """
    config_path = get_config_root() / "analytics.yaml"

    with config_path.open(encoding="utf-8") as file:
        analytics_config = yaml.safe_load(file)

    technical_config = analytics_config["technical_indicators"]
    source_layer = technical_config["source_layer"]
    if roots is None:
        roots = technical_config["roots"]
    if datasets is None:
        datasets = technical_config["datasets"]

    sma_periods = technical_config["sma"]["periods"]
    macd_fast = technical_config["macd"]["fast_period"]
    macd_slow = technical_config["macd"]["slow_period"]
    macd_signal = technical_config["macd"]["signal_period"]
    rsi_period = technical_config["rsi"]["period"]

    if macd_fast >= macd_slow:
        raise ValueError("MACD fast_period must be less than slow_period.")

    tickers_root = get_tickers_root()
    asof = date.today().strftime("%d-%m-%Y")

    for root in roots:
        for dataset in datasets:
            input_path = (
                tickers_root
                / root
                / px_dir
                / source_layer
                / f"{dataset}.parquet"
            )

            if not input_path.exists():
                raise FileNotFoundError(f"Input file not found: {input_path}")

            data = pd.read_parquet(input_path)

            missing_columns = [
                column
                for column in STANDARD_COLUMNS
                if column not in data.columns
            ]
            if missing_columns:
                raise ValueError(
                    f"{input_path} is missing columns: {missing_columns}"
                )

            data = data.copy()
            data["_date"] = pd.to_datetime(
                data["valuedate"],
                format="%d-%m-%Y",
            )
            data["_value"] = pd.to_numeric(data["value"], errors="coerce")
            data["mseries"] = pd.to_numeric(
                data["mseries"],
                errors="raise",
            ).astype(int)
            data = data.sort_values(
                ["mseries", "_date"]
            ).reset_index(drop=True)

            # SMA: one standard-format file per configured period.
            for period in sma_periods:
                result = data[STANDARD_COLUMNS].copy()
                result["asof"] = asof
                result["value"] = (
                    data.groupby("mseries")["_value"]
                    .transform(
                        lambda values: values.rolling(
                            window=period,
                            min_periods=period,
                        ).mean()
                    )
                    .round(3)
                    .to_numpy()
                )

                output_path = (
                    tickers_root
                    / root
                    / px_dir
                    / "sma"
                    / f"sma{period}"
                    / f"{dataset}.parquet"
                )
                saved_path = save_formatted_parquet(
                    result,
                    output_path,
                    STANDARD_COLUMNS,
                )
                print(f"Saved {root} {dataset} SMA{period}: {saved_path}")

            # MACD line, signal, and histogram: each gets its own standard-
            # format file under a folder named from the configured periods.
            macd_values = pd.Series(index=data.index, dtype="float64")
            signal_values = pd.Series(index=data.index, dtype="float64")
            histogram_values = pd.Series(index=data.index, dtype="float64")

            for _, group in data.groupby("mseries", sort=False):
                values = group["_value"]

                fast_ema = values.ewm(
                    span=macd_fast,
                    adjust=False,
                    min_periods=macd_fast,
                ).mean()
                slow_ema = values.ewm(
                    span=macd_slow,
                    adjust=False,
                    min_periods=macd_slow,
                ).mean()

                macd_line = fast_ema - slow_ema
                signal_line = macd_line.ewm(
                    span=macd_signal,
                    adjust=False,
                    min_periods=macd_signal,
                ).mean()

                macd_values.loc[group.index] = macd_line
                signal_values.loc[group.index] = signal_line
                histogram_values.loc[group.index] = macd_line - signal_line

            macd_folder = f"macd{macd_fast}_{macd_slow}_{macd_signal}"
            macd_outputs = {
                "macd": macd_values,
                "signal": signal_values,
                "histogram": histogram_values,
            }

            for component, values in macd_outputs.items():
                result = data[STANDARD_COLUMNS].copy()
                result["asof"] = asof
                result["value"] = values.round(3).to_numpy()

                output_path = (
                    tickers_root
                    / root
                    / px_dir
                    / "macd"
                    / macd_folder
                    / component
                    / f"{dataset}.parquet"
                )
                saved_path = save_formatted_parquet(
                    result,
                    output_path,
                    STANDARD_COLUMNS,
                )
                print(
                    f"Saved {root} {dataset} "
                    f"MACD {component}: {saved_path}"
                )

            # RSI: Wilder-style smoothing, saved in its configured period folder.
            rsi_values = pd.Series(index=data.index, dtype="float64")

            for _, group in data.groupby("mseries", sort=False):
                changes = group["_value"].diff()
                gains = changes.clip(lower=0)
                losses = -changes.clip(upper=0)

                average_gain = gains.ewm(
                    alpha=1 / rsi_period,
                    adjust=False,
                    min_periods=rsi_period,
                ).mean()
                average_loss = losses.ewm(
                    alpha=1 / rsi_period,
                    adjust=False,
                    min_periods=rsi_period,
                ).mean()

                relative_strength = average_gain / average_loss
                group_rsi = 100 - (100 / (1 + relative_strength))

                group_rsi = group_rsi.mask(
                    (average_loss == 0) & (average_gain > 0),
                    100,
                )
                group_rsi = group_rsi.mask(
                    (average_loss == 0) & (average_gain == 0),
                    50,
                )
                rsi_values.loc[group.index] = group_rsi

            result = data[STANDARD_COLUMNS].copy()
            result["asof"] = asof
            result["value"] = rsi_values.round(3).to_numpy()
            result["uom"] = "index"

            output_path = (
                tickers_root
                / root
                / px_dir
                / "rsi"
                / f"rsi{rsi_period}"
                / f"{dataset}.parquet"
            )
            saved_path = save_formatted_parquet(
                result,
                output_path,
                STANDARD_COLUMNS,
            )
            print(f"Saved {root} {dataset} RSI{rsi_period}: {saved_path}")


if __name__ == "__main__":
    run_technicals_calc()