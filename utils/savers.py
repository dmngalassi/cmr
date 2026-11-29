import os
import tempfile
from pathlib import Path
from collections.abc import Sequence

import pandas as pd


def _save_parquet(df: pd.DataFrame, location: str | Path, *, index: bool) -> Path:
    """Validate the destination and safely write a DataFrame as Parquet."""
    if not isinstance(df, pd.DataFrame):
        raise TypeError("df must be a pandas DataFrame.")

    if df.empty:
        raise ValueError("Refusing to save an empty DataFrame.")

    path = Path(location)

    if path.suffix.lower() != ".parquet":
        raise ValueError("The output location must end in '.parquet'.")

    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None

    try:
        # Put the temporary file beside the destination so replacement stays local.
        with tempfile.NamedTemporaryFile(
            dir=path.parent,
            prefix=f".{path.stem}.",
            suffix=".tmp.parquet",
            delete=False,
        ) as temp_file:
            temp_path = Path(temp_file.name)

        df.to_parquet(temp_path, index=index)
        os.replace(temp_path, path)
        return path

    finally:
        # Remove the temporary file if the write or replacement failed.
        if temp_path is not None:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass


def save_raw_parquet(df: pd.DataFrame, location: str | Path) -> Path:
    """Save a non-empty raw provider DataFrame without changing its columns."""
    return _save_parquet(df, location, index=True)


def save_formatted_parquet(
    df: pd.DataFrame,
    location: str | Path,
    expected_columns: Sequence[str],
) -> Path:
    """Check the formatted DataFrame's column names and order, then save it."""
    expected = list(expected_columns)
    actual = list(df.columns) if isinstance(df, pd.DataFrame) else []

    if actual != expected:
        raise ValueError(
            "DataFrame columns do not match the expected format.\n"
            f"Expected: {expected}\n"
            f"Received: {actual}"
        )

    return _save_parquet(df, location, index=False)