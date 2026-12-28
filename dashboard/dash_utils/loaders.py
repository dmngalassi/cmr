from pathlib import Path

import pandas as pd
import streamlit as st

from utils.paths import PRICE_SOURCES, get_data_root, get_px_root, get_tickers_root


@st.cache_data(show_spinner=False)
def _read_clean_parquet(path_str: str, mtime: float) -> pd.DataFrame:
    """Read and clean a standard-format parquet file (cached).

    `mtime` is not used in the body: it is part of the cache key, so the
    cache is invalidated automatically when the pipeline rewrites the file.
    """
    data = pd.read_parquet(path_str)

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


def _load_cached(file_path: Path) -> pd.DataFrame:
    """Return the cached, cleaned DataFrame for an existing parquet file."""
    return _read_clean_parquet(str(file_path), file_path.stat().st_mtime)


def _px_root(ticker: str, source: str) -> Path:
    """px root of <ticker> for a price source (utils.paths.PRICE_SOURCES)."""
    return get_px_root(ticker, source)


def load_price_data(
    ticker: str,
    layer: str,
    dataset: str,
    source: str = "live",
) -> pd.DataFrame:
    """Load a fixed or roll-adjusted price dataset from a price tree (default live; utils.paths.PRICE_SOURCES)."""
    file_path = _px_root(ticker, source) / layer / f"{dataset}.parquet"

    if not file_path.exists():
        raise FileNotFoundError(f"Price data file not found: {file_path}")

    return _load_cached(file_path)


def load_indicator_data(
    ticker: str,
    indicator: str,
    dataset: str,
    parameter: str | None = None,
    component: str | None = None,
    source: str = "live",
) -> pd.DataFrame:
    """Load a volatility, VaR, SMA, RSI, or MACD dataset from a price tree (default live).

    Examples:
        load_indicator_data("CL", "vol", "outright", parameter="vol10")
        load_indicator_data("CL", "var", "outright", parameter="var60")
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

    file_path: Path = _px_root(ticker, source) / indicator_folders[indicator]

    if indicator in {"vol", "var", "sma", "rsi", "macd"}:
        if not parameter:
            raise ValueError(
                f"'{indicator}' requires a parameter folder, "
                "for example 'vol60', 'var10', 'sma20' or 'rsi14'."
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

    return _load_cached(file_path)


def list_price_sources() -> list[str]:
    """Price sources that exist on disk, without aliases (two names for the same folder)."""
    roots: dict[Path, str] = {}
    for source in PRICE_SOURCES:
        root = get_tickers_root(source)
        if root.is_dir():
            roots.setdefault(root, source)
    return list(roots.values())


def list_tickers(source: str) -> list[str]:
    """Tickers with a px folder in a price source."""
    return sorted(
        folder.name
        for folder in get_tickers_root(source).iterdir()
        if get_px_root(folder.name, source).is_dir()
    )


def list_price_files(ticker: str, source: str) -> dict[str, dict[str, Path]]:
    """Every parquet under a ticker's px folder, as {folder: {file name: path}}.

    Example: {"fixed": {"outright": ...}, "var/var60": {"outright": ..., "ts12": ...}}
    """
    px_root = _px_root(ticker, source)
    files: dict[str, dict[str, Path]] = {}
    for path in sorted(px_root.rglob("*.parquet")):
        folder = path.parent.relative_to(px_root).as_posix()
        files.setdefault(folder, {})[path.stem] = path
    return files


def load_price_file(file_path: Path) -> pd.DataFrame:
    """Load any parquet of a price tree by path (cached, see list_price_files)."""
    return _load_cached(file_path)


@st.cache_data(show_spinner=False)
def _read_eia_weekly_parquet(path_str: str, mtime: float) -> pd.DataFrame:
    """Read an EIA weekly detailed parquet, keeping the columns the dashboard needs (cached)."""
    data = pd.read_parquet(
        path_str,
        columns=["valuedate", "name", "value", "uom"],
    )
    data["valuedate"] = pd.to_datetime(data["valuedate"])
    data["value"] = pd.to_numeric(data["value"], errors="coerce")
    return data.sort_values(["name", "valuedate"]).reset_index(drop=True)


def load_eia_weekly(flow: str) -> pd.DataFrame:
    """Load an EIA weekly detailed flow (long format: valuedate, name, value, uom).

    Examples:
        load_eia_weekly("stocks")
        load_eia_weekly("product_supplied")
        load_eia_weekly("runs")
    """
    file_path = get_data_root() / "eia" / "weekly" / "detailed" / f"{flow}.parquet"

    if not file_path.exists():
        raise FileNotFoundError(f"EIA weekly data file not found: {file_path}")

    return _read_eia_weekly_parquet(str(file_path), file_path.stat().st_mtime)


@st.cache_data(show_spinner=False)
def _read_eia_monthly_parquet(path_str: str, mtime: float) -> pd.DataFrame:
    """Read an EIA monthly long-format parquet (cached on file mtime)."""
    data = pd.read_parquet(
        path_str,
        columns=["valuedate", "name", "product", "value", "uom"],
    )
    data["valuedate"] = pd.to_datetime(data["valuedate"])
    data["value"] = pd.to_numeric(data["value"], errors="coerce")
    return data.sort_values(["name", "valuedate"]).reset_index(drop=True)


def load_eia_yields() -> pd.DataFrame:
    """Load EIA PSM monthly U.S. refinery yields (valuedate, name, product, value, uom).

    `value` is a percent of refinery input; `product` is gasoline, distillate
    or jet_kero.
    """
    file_path = get_data_root() / "eia" / "monthly" / "yields.parquet"

    if not file_path.exists():
        raise FileNotFoundError(f"EIA yields file not found: {file_path}")

    return _read_eia_monthly_parquet(str(file_path), file_path.stat().st_mtime)


@st.cache_data(show_spinner=False)
def _read_eia_summary_parquet(path_str: str, mtime: float) -> pd.DataFrame:
    """Read an EIA weekly summary parquet (valuedate stored as index), cached."""
    data = pd.read_parquet(path_str).reset_index()
    data = data[["valuedate", "name", "value"]].copy()
    data["valuedate"] = pd.to_datetime(data["valuedate"])
    data["value"] = pd.to_numeric(data["value"], errors="coerce")
    return data.sort_values(["name", "valuedate"]).reset_index(drop=True)


def load_eia_weekly_summary(dataset: str) -> pd.DataFrame:
    """Load an EIA weekly summary (Table 1) dataset: valuedate, name, value (kb/d).

    Examples:
        load_eia_weekly_summary("adjustments")   # crude_adjustment, product_adjustment
        load_eia_weekly_summary("stock_change")  # crude_commercial/spr_stock_change
    """
    file_path = get_data_root() / "eia" / "weekly" / f"{dataset}.parquet"

    if not file_path.exists():
        raise FileNotFoundError(f"EIA weekly summary file not found: {file_path}")

    return _read_eia_summary_parquet(str(file_path), file_path.stat().st_mtime)


# ---------------------------------------------------------------------------
# Models (data/models/<model>/<source>/<ticker>/<combo>/*.parquet)
# ---------------------------------------------------------------------------

CTA_TABLES = ("index", "ladder", "k")


@st.cache_data(show_spinner=False)
def _read_model_parquet(path_str: str, mtime: float) -> pd.DataFrame:
    """Read a model output, parse its date columns and sort by date (+ k for ladders), cached."""
    data = pd.read_parquet(path_str)
    for column in ("valuedate", "release_date"):
        if column in data.columns:
            data[column] = pd.to_datetime(data[column], format="%d-%m-%Y")
    if "matkey" in data.columns:
        data["matkey"] = data["matkey"].astype(str).str.zfill(6)
    sort_columns = [c for c in ("valuedate", "k") if c in data.columns]
    if not sort_columns:
        return data
    return data.sort_values(sort_columns).reset_index(drop=True)


def cta_root(source: str) -> Path:
    return get_data_root() / "models" / "cta" / source


def list_cta_combos(source: str, ticker: str) -> list[str]:
    """Combo folders that hold an index.parquet for this source/ticker."""
    folder = cta_root(source) / ticker
    if not folder.exists():
        return []
    return sorted(p.name for p in folder.iterdir() if (p / "index.parquet").exists())


def load_cta(source: str, ticker: str, combo: str, table: str) -> pd.DataFrame:
    """Load a CTA model table: 'index' (daily), 'ladder' (daily x k) or 'k' (weekly COT scale).

    Examples:
        load_cta("live", "CL", "vol60_lag1_sigL", "index")
        load_cta("live", "CL", "vol60_lag1_sigL", "k")
    """
    if table not in CTA_TABLES:
        raise ValueError(f"Unknown CTA table '{table}'. Choose from {list(CTA_TABLES)}.")
    file_path = cta_root(source) / ticker / combo / f"{table}.parquet"
    if not file_path.exists():
        raise FileNotFoundError(f"CTA file not found: {file_path}")
    return _read_model_parquet(str(file_path), file_path.stat().st_mtime)


INDEX_ROLL_TABLES = ("daily", "rolls", "price_study")


def load_index_roll(source: str, ticker: str, table: str) -> pd.DataFrame:
    """Load an index-roll model table: 'daily' (day x contract), 'rolls' (month x index) or 'price_study'."""
    if table not in INDEX_ROLL_TABLES:
        raise ValueError(f"Unknown index roll table '{table}'. Choose from {list(INDEX_ROLL_TABLES)}.")
    file_path = get_data_root() / "models" / "index_roll" / source / ticker / f"{table}.parquet"
    if not file_path.exists():
        raise FileNotFoundError(f"Index roll file not found: {file_path}")
    return _read_model_parquet(str(file_path), file_path.stat().st_mtime)


# ---------------------------------------------------------------------------
# Refinery model (data/refining/..., written by runners/run_refining_pipeline.py)
# ---------------------------------------------------------------------------

@st.cache_data(show_spinner=False)
def _read_refining_parquet(path_str: str, mtime: float) -> pd.DataFrame:
    """Read a refinery file as it is; add a parsed `date` and sort by it when there is a valuedate (cached)."""
    data = pd.read_parquet(path_str)
    if "valuedate" in data.columns:
        data["date"] = pd.to_datetime(data["valuedate"], format="%d-%m-%Y")
        data = data.sort_values("date", kind="stable").reset_index(drop=True)
    return data


def refining_path(*parts: str) -> Path:
    """data/refining/<parts>.parquet, e.g. refining_path("roll", "price_deck")."""
    return get_data_root().joinpath("refining", *parts).with_suffix(".parquet")


def load_refining(*parts: str) -> pd.DataFrame:
    """Load a refinery model file.

    Examples:
        load_refining("price_deck")
        load_refining("super_complex", "normal", "mars", "refinery_margin")
    """
    file_path = refining_path(*parts)
    if not file_path.exists():
        raise FileNotFoundError(f"Refinery file not found: {file_path}")
    return _read_refining_parquet(str(file_path), file_path.stat().st_mtime)
