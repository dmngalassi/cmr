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

from pathlib import Path

import pandas as pd


def append_new_raw_parquet(
    df: pd.DataFrame, output_path: Path, upgrade_preliminary: bool = False
) -> dict:
    """Append only unseen root/contract/date observations to a raw Parquet file.

    upgrade_preliminary=True (finzdata): a stored row with status 'preliminary' is replaced
    by a downloaded row with the same key and status 'final'. Nothing else is ever replaced
    (final is never downgraded) and no row is ever dropped.
    """
    output_path = Path(output_path)
    date_key = "__comparison_date__"
    keys = ["root", "contract", date_key]
    required = ["root", "contract", "date"]

    if date_key in df.columns:
        raise ValueError(f"Raw data contains reserved column {date_key!r}.")

    missing = [column for column in required if column not in df.columns]
    if missing:
        raise ValueError(f"Raw dataframe is missing key columns: {missing}")

    if df.empty and not output_path.exists():
        raise ValueError(
            f"No rows to save and {output_path} does not exist."
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)

    new_data = df.copy()
    new_data[date_key] = pd.to_datetime(new_data["date"]).dt.normalize()

    # Remove duplicate keys within this download.
    new_data = new_data.drop_duplicates(subset=keys, keep="last")
    upgraded = 0

    if output_path.exists():
        existing = pd.read_parquet(output_path)

        missing = [column for column in required if column not in existing.columns]
        if missing:
            raise ValueError(f"Existing raw file is missing key columns: {missing}")

        if date_key in existing.columns:
            raise ValueError(
                f"Existing raw file already contains reserved column {date_key!r}."
            )

        existing[date_key] = pd.to_datetime(existing["date"]).dt.normalize()

        existing_keys = pd.MultiIndex.from_frame(existing[keys])
        downloaded_keys = pd.MultiIndex.from_frame(new_data[keys])
        is_new = ~downloaded_keys.isin(existing_keys)

        new_rows = new_data.loc[is_new].drop(columns=date_key)

        if upgrade_preliminary and "status" in existing.columns and "status" in new_data.columns:
            finals = new_data.loc[~is_new & (new_data["status"].str.lower() == "final")]
            finals = finals.set_index(keys)
            ex_idx = existing.set_index(keys).index
            is_prelim = existing["status"].str.lower().eq("preliminary").to_numpy()
            hit = is_prelim & ex_idx.isin(finals.index)
            upgraded = int(hit.sum())
            if upgraded:
                repl = finals.loc[ex_idx[hit]].reset_index()
                repl = repl.reindex(columns=existing.columns)
                existing = pd.concat(
                    [existing.loc[~hit], repl], ignore_index=True, sort=False
                ).sort_values([date_key, "contract"]).reset_index(drop=True)

        # If there are no new or upgraded observations, leave the saved file untouched.
        if new_rows.empty and upgraded == 0:
            return {
                "path": output_path,
                "added_rows": 0,
                "upgraded_rows": 0,
                "added_by_contract": {},
                "total_rows": len(existing),
            }

        n_before = len(existing)
        existing = existing.drop(columns=date_key)
        combined = pd.concat([existing, new_rows], ignore_index=True, sort=False)
        # Safety checks before touching the irreplaceable file.
        check = pd.to_datetime(combined["date"]).dt.normalize()
        if combined.assign(_d=check).duplicated(["root", "contract", "_d"]).any():
            raise ValueError("Duplicate root/contract/date keys after merge. Nothing saved.")
        if len(combined) < n_before:
            raise ValueError("Row count would shrink. Nothing saved.")
    else:
        new_rows = new_data.drop(columns=date_key)
        combined = new_rows.reset_index(drop=True)

    # Atomic write (temp file + os.replace): the raw file is irreplaceable.
    _save_parquet(combined, output_path, index=False)

    added_by_contract = (
        new_rows.groupby("contract").size().sort_index().astype(int).to_dict()
    )

    return {
        "path": output_path,
        "added_rows": len(new_rows),
        "upgraded_rows": upgraded,
        "added_by_contract": added_by_contract,
        "total_rows": len(combined),
    }


class StaleDataError(RuntimeError):
    """A fresh download looks worse than the stored file, so it was not saved."""


def _last_date(df: pd.DataFrame, dates: str) -> pd.Timestamp:
    """Latest date in the frame: from the index, the column labels, or a named column."""
    if dates == "index":
        values = df.index
    elif dates == "columns":
        values = df.columns
    else:
        values = df[dates]
    return pd.to_datetime(pd.Series(values).astype("string"), errors="coerce").max()


def _same_content(new: pd.DataFrame, stored: pd.DataFrame) -> bool:
    """True when the two frames hold the same values (dtype differences ignored)."""
    if new.shape != stored.shape:
        return False
    try:
        pd.testing.assert_frame_equal(
            new, stored, check_dtype=False, check_index_type=False,
            check_column_type=False, check_names=False,
        )
    except (AssertionError, TypeError, ValueError):
        return False
    return True


def save_guarded_parquet(
    df: pd.DataFrame,
    location: str | Path,
    *,
    dates: str = "index",
    min_row_ratio: float = 0.9,
    force: bool = False,
) -> str:
    """Replace a re-downloadable Parquet file only if the new frame is not worse.

    dates: where the dates live: "index", "columns" (wide tables) or a column name.
    Returns "written" (new content saved) or "unchanged" (identical, file untouched).
    Raises StaleDataError if the new frame ends earlier or has far fewer rows than the stored file.
    force=True skips those two checks (one-off, deliberate changes such as trimming forecasts).
    """
    path = Path(location)
    if not path.exists():
        _save_parquet(df, path, index=True)
        return "written"

    stored = pd.read_parquet(path)
    if _same_content(df, stored):
        return "unchanged"

    if force:
        _save_parquet(df, path, index=True)
        return "written (forced)"

    new_last, old_last = _last_date(df, dates), _last_date(stored, dates)
    if pd.notna(old_last) and (pd.isna(new_last) or new_last < old_last):
        raise StaleDataError(
            f"{path.name}: new data ends {new_last:%Y-%m-%d}, stored ends {old_last:%Y-%m-%d}. Not saved."
        )
    if len(df) < min_row_ratio * len(stored):
        raise StaleDataError(
            f"{path.name}: new data has {len(df):,} rows vs {len(stored):,} stored "
            f"(below {min_row_ratio:.0%}). Not saved."
        )

    _save_parquet(df, path, index=True)
    return "written"
