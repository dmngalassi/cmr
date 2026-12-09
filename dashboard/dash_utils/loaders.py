from pathlib import Path

import pandas as pd

from utils.paths import get_tickers_root


def load_price_data(
    ticker: str,
    layer: str,
    dataset: str,
) -> pd.DataFrame:
    """Load a fixed or roll-adjusted price dataset."""
    file_path = (
        get_tickers_root()
        / ticker
        / "px"
        / layer
        / f"{dataset}.parquet"
    )

    if not file_path.exists():
        raise FileNotFoundError(f"Price data file not found: {file_path}")

    data = pd.read_parquet(file_path)

    if "valuedate" in data.columns:
        data["valuedate"] = pd.to_datetime(
            data["valuedate"],
            format="%d-%m-%Y",
        )

    if "matkey" in data.columns:
        data["matkey"] = data["matkey"].astype(str).str.zfill(6)

    if "mseries" in data.columns:
        data["mseries"] = pd.to_numeric(data["mseries"], errors="raise").astype(int)

    if "value" in data.columns:
        data["value"] = pd.to_numeric(data["value"], errors="coerce")

    sort_columns = [
        column for column in ("valuedate", "mseries")
        if column in data.columns
    ]
    if sort_columns:
        data = data.sort_values(sort_columns).reset_index(drop=True)

    return data


def load_indicator_data(
    ticker: str,
    indicator: str,
    dataset: str,
    parameter: str | None = None,
    component: str | None = None,
) -> pd.DataFrame:
    """Load a volatility, VaR, SMA, RSI, or MACD dataset.

    Examples:
        load_indicator_data("CL", "vol", "outright")
        load_indicator_data("CL", "sma", "outright", parameter="sma20")
        load_indicator_data("CL", "macd", "outright",
                            parameter="macd12_26_9", component="signal")
    """
    indicator = indicator.lower()
    indicator_folders = {
        "vol": "vol",
        "var": "var",
        "sma": "sma",
        "rsi": "rsi",
        "macd": "macd",
    }

    if indicator not in indicator_folders:
        raise ValueError(
            f"Unknown indicator '{indicator}'. "
            f"Choose from {list(indicator_folders)}."
        )

    file_path: Path = get_tickers_root() / ticker / "px" / indicator_folders[indicator]

    if indicator in {"sma", "rsi", "macd"}:
        if not parameter:
            raise ValueError(
                f"'{indicator}' requires a parameter folder, "
                "for example 'sma20' or 'rsi14'."
            )
        file_path = file_path / parameter

    if indicator == "macd":
        if not component:
            raise ValueError(
                "MACD data requires a component: "
                "'macd', 'signal', or 'histogram'."
            )
        if component not in {"macd", "signal", "histogram"}:
            raise ValueError(
                "MACD component must be 'macd', 'signal', or 'histogram'."
            )
        file_path = file_path / component

    file_path = file_path / f"{dataset}.parquet"

    if not file_path.exists():
        raise FileNotFoundError(f"Indicator data file not found: {file_path}")

    data = pd.read_parquet(file_path)

    if "valuedate" in data.columns:
        data["valuedate"] = pd.to_datetime(
            data["valuedate"],
            format="%d-%m-%Y",
        )

    if "matkey" in data.columns:
        data["matkey"] = data["matkey"].astype(str).str.zfill(6)

    if "mseries" in data.columns:
        data["mseries"] = pd.to_numeric(data["mseries"], errors="raise").astype(int)

    if "value" in data.columns:
        data["value"] = pd.to_numeric(data["value"], errors="coerce")

    sort_columns = [
        column for column in ("valuedate", "mseries")
        if column in data.columns
    ]
    if sort_columns:
        data = data.sort_values(sort_columns).reset_index(drop=True)

    return data