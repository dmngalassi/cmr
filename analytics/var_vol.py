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

    One file per configured window: px/vol/vol<w>/<dataset>.parquet and
    px/var/var<w>/<dataset>.parquet.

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
        # Rolling windows come from config/analytics.yaml so the numbers
        # and the dashboard labels always use the same periods.
        windows = [int(window) for window in metric_config["windows"]]
        bad_windows = [window for window in windows if window < 2]
        if bad_windows:
            raise ValueError(
                f"metrics.{metric_name}.windows must all be >= 2, "
                f"got {bad_windows}."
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

                for window in windows:
                    _save_metric_for_window(
                        data=data,
                        metric_name=metric_name,
                        window=window,
                        output_path=(
                            tickers_root
                            / root
                            / px_dir
                            / output_folder
                            / f"{output_folder}{window}"
                            / f"{dataset}.parquet"
                        ),
                        label=f"{root} {dataset} {metric_name} {window}D",
                        source_layer=source_layer,
                    )


def _save_metric_for_window(
    data: pd.DataFrame,
    metric_name: str,
    window: int,
    output_path,
    label: str,
    source_layer: str,
):
    """Compute one rolling metric for one window and save it.

    Skips (no file written) when no mseries has `window` daily changes yet,
    e.g. a 90D window on a short live history.
    """
    rolling_changes = data.groupby("_mseries")["_daily_change"]

    if metric_name == "volatility":
        # Unannualized rolling standard deviation of daily
        # absolute price changes.
        metric_values = rolling_changes.transform(
            lambda values: values.rolling(
                window=window,
                min_periods=window,
            ).std(ddof=1)
        )

    else:
        # Historical one-day VaR: negate the lower-tail
        # percentile so losses are shown as positive values.
        metric_values = rolling_changes.transform(
            lambda values: (
                -values
                .rolling(
                    window=window,
                    min_periods=window,
                )
                .quantile(1 - VAR_CONFIDENCE_LEVEL)
            )
        ).clip(lower=0)

    valid = metric_values.notna()
    if not valid.any():
        print(
            f"{label}: skipped, fewer than {window} daily changes "
            "in every mseries (no file written)."
        )
        return

    result = data.loc[valid, STANDARD_COLUMNS].copy()

    # Replace input prices with the calculated risk measure.
    result["asof"] = pd.Timestamp.today().strftime("%d-%m-%Y")
    result["value"] = metric_values[valid].round(3).to_numpy()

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

    saved_path = save_formatted_parquet(
        result,
        output_path,
        STANDARD_COLUMNS,
    )

    print(
        f"{label}: saved {len(result):,} rows from {source_layer} "
        f"to {saved_path}"
    )


if __name__ == "__main__":
    run_rolling_var_vol_calc()