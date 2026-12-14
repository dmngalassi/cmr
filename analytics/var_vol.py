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

VAR_CONFIDENCE_LEVEL = 0.95

METRIC_OUTPUT_FOLDERS = {
    "volatility": "vol",
    "historical_var": "var",
}


def run_rolling_var_vol_calc(
    px_dir: str = "px",
    roots: list[str] | None = None,
    datasets: list[str] | None = None,
):
    """Calculate rolling volatility and historical VaR for configured datasets.

    Defaults reproduce the daily pipeline. px_dir points at another price
    tree (e.g. "px/eia_historical"); roots/datasets override the yaml lists.
    """
    with (get_config_root() / "analytics.yaml").open(
        encoding="utf-8"
    ) as file:
        analytics_config = yaml.safe_load(file)

    metrics_config = analytics_config["metrics"]
    tickers_root = get_tickers_root()

    for metric_name, metric_config in metrics_config.items():
        if metric_name not in METRIC_OUTPUT_FOLDERS:
            raise ValueError(
                f"Unsupported metric '{metric_name}'. "
                f"Expected one of {list(METRIC_OUTPUT_FOLDERS)}."
            )

        source_layer = metric_config["source_layer"]
        output_folder = METRIC_OUTPUT_FOLDERS[metric_name]
        metric_roots = roots if roots is not None else metric_config["roots"]
        metric_datasets = (
            datasets if datasets is not None else metric_config["datasets"]
        )
        # Rolling window comes from config/analytics.yaml so the numbers
        # and the dashboard labels always use the same period.
        window = int(metric_config["window"])
        if window < 2:
            raise ValueError(
                f"metrics.{metric_name}.window must be >= 2, got {window}."
            )

        for root in metric_roots:
            for dataset in metric_datasets:
                input_path = (
                    tickers_root
                    / root
                    / px_dir
                    / source_layer
                    / f"{dataset}.parquet"
                )

                if not input_path.exists():
                    raise FileNotFoundError(
                        f"Input file for {root} {dataset} not found: "
                        f"{input_path}"
                    )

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
                data["_value"] = pd.to_numeric(
                    data["value"],
                    errors="coerce",
                )
                data["_mseries"] = pd.to_numeric(
                    data["mseries"],
                    errors="raise",
                ).astype(int)

                data = data.sort_values(
                    ["_mseries", "_date"]
                ).reset_index(drop=True)

                # Calculate one-day absolute price changes separately for
                # each continuous maturity series.
                data["_daily_change"] = (
                    data.groupby("_mseries")["_value"].diff()
                )

                rolling_changes = data.groupby(
                    "_mseries"
                )["_daily_change"]

                if metric_name == "volatility":
                    # Unannualized rolling standard deviation of daily
                    # absolute price changes.
                    data["_metric_value"] = rolling_changes.transform(
                        lambda values: values.rolling(
                            window=window,
                            min_periods=window,
                        ).std(ddof=1)
                    )

                else:
                    # Historical one-day VaR: negate the lower-tail
                    # percentile so losses are shown as positive values.
                    data["_metric_value"] = rolling_changes.transform(
                        lambda values: (
                            -values
                            .rolling(
                                window=window,
                                min_periods=window,
                            )
                            .quantile(1 - VAR_CONFIDENCE_LEVEL)
                        )
                    ).clip(lower=0)

                result = data.loc[
                    data["_metric_value"].notna(),
                    STANDARD_COLUMNS,
                ].copy()

                # Replace input prices with the calculated risk measure.
                result["asof"] = pd.Timestamp.today().strftime("%d-%m-%Y")
                result["value"] = data.loc[
                    data["_metric_value"].notna(),
                    "_metric_value",
                ].round(3).to_numpy()

                result["mseries"] = result["mseries"].astype(int)
                result["value"] = result["value"].astype(float)

                result["_sort_date"] = pd.to_datetime(
                    result["valuedate"],
                    format="%d-%m-%Y",
                )
                result = (
                    result.sort_values(
                        ["_sort_date", "mseries"],
                        ascending=[False, True],
                    )
                    .drop(columns="_sort_date")
                    .reset_index(drop=True)
                )

                output_path = (
                    tickers_root
                    / root
                    / px_dir
                    / output_folder
                    / f"{dataset}.parquet"
                )

                saved_path = save_formatted_parquet(
                    result,
                    output_path,
                    STANDARD_COLUMNS,
                )

                print(
                    f"{root} {dataset} {metric_name}: saved "
                    f"{len(result):,} rows from {source_layer} "
                    f"to {saved_path}"
                )


if __name__ == "__main__":
    run_rolling_var_vol_calc()