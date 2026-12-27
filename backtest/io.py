"""Shared I/O for strategies and backtests: config, paths, price layers.

Outputs live under data/sst/<source>/<ticker>/<strategy>/<param_set>/.
See strategies/STRATEGIES.md for the layout and table schemas.
"""

from pathlib import Path

import pandas as pd
import yaml

from utils.paths import PRICE_SOURCES, check_source, get_config_root, get_data_root, get_px_root
from utils.savers import save_formatted_parquet


# Price sources are defined once in utils.paths.PRICE_SOURCES.
PX_DIRS = PRICE_SOURCES  # backward-compatible name (keys = source names)

DATE_FORMAT = "%d-%m-%Y"
# How fills are simulated is not a choice of the strategy: it can change after the OOS reveal.
# curve_legs only says where the price of the dataset comes from (saved layer or built on the fly).
EXECUTION_KEYS = {"stop_fill", "stop_slippage", "curve_legs"}
EXIT_KEYS = {"sl_var", "tp_var", "max_hold", "exit_on_flip"}  # null = that exit is off


def load_strategies_config() -> dict:
    """Read config/strategies.yaml."""
    with (get_config_root() / "strategies.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)


def resolve_params(strategy: str, param_set: str) -> dict:
    """Return the full parameter snapshot for one strategy/param_set.

    Merges the global block and the param_set, so the snapshot alone is
    enough to reproduce a run. Each param_set carries its own `exit` block.
    """
    config = load_strategies_config()
    try:
        set_params = config["strategies"][strategy]["param_sets"][param_set]
    except KeyError as exc:
        raise KeyError(
            f"strategies.yaml has no param_set '{param_set}' "
            f"for strategy '{strategy}'."
        ) from exc

    exit_rules = set_params.get("exit") or {}
    if set(exit_rules) != EXIT_KEYS:
        raise KeyError(
            f"{strategy}/{param_set}: `exit` must define exactly "
            f"{sorted(EXIT_KEYS)} (null = off), got {sorted(exit_rules)}."
        )

    # A param_set can use its own VaR window (signal, size and TP/SL).
    global_params = dict(config["global"])
    if "var_parameter" in set_params:
        global_params["var_parameter"] = set_params["var_parameter"]
    # Contract size, cost and lot cap of an instrument used by one strategy only (e.g. margin). Kept in
    # the param_set: a change of the global block would break the frozen params of the other strategies.
    # A single value (e.g. max_cost_pct_var: null) replaces the global one.
    for key, value in (set_params.get("instrument") or {}).items():
        global_params[key] = {**global_params[key], **value} if isinstance(value, dict) else value

    return {
        "strategy": strategy,
        "param_set": param_set,
        "global": global_params,
        "exit": dict(exit_rules),
        "params": {key: value for key, value in set_params.items() if key != "exit"},
    }


def var_floor(params: dict, ticker: str) -> float | None:
    """Minimum VaR for this ticker/dataset (global.var_floor), or None."""
    dataset = params["params"]["dataset"]
    floors = (params["global"].get("var_floor") or {}).get(dataset) or {}
    value = floors.get(ticker)
    return None if value is None else float(value)


def max_lots(params: dict, ticker: str) -> int | None:
    """Liquidity cap on lots per trade (global.max_lots), or None."""
    value = (params["global"].get("max_lots") or {}).get(ticker)
    return None if value is None else int(value)


def sst_dir(source: str, ticker: str, strategy: str, param_set: str) -> Path:
    """data/sst/<source>/<ticker>/<strategy>/<param_set>/"""
    _check_source(source)
    return get_data_root() / "sst" / source / ticker / strategy / param_set


def report_dir(source: str, strategy: str, param_set: str) -> Path:
    """data/sst/<source>/_reports/<strategy>/<param_set>/"""
    _check_source(source)
    return get_data_root() / "sst" / source / "_reports" / strategy / param_set


def write_params_snapshot(params: dict, source: str, ticker: str) -> Path:
    """Save params.yaml next to the outputs (the params of the latest run).

    In-sample iteration is free: changed params simply overwrite the
    snapshot. The only block: once OOS has been revealed for this
    param_set (oos_revealed.yaml written by the report), its params are
    frozen; a changed version needs a new param_set name. EXECUTION_KEYS
    are the exception: they only update the snapshot.
    """
    folder = sst_dir(source, ticker, params["strategy"], params["param_set"])
    path = folder / "params.yaml"

    if path.exists():
        with path.open(encoding="utf-8") as file:
            existing = yaml.safe_load(file)
        if existing == params:
            return path
        if (folder / "oos_revealed.yaml").exists() and _strategy_choices(existing) != _strategy_choices(params):
            raise ValueError(
                f"OOS was already revealed for {params['strategy']}/"
                f"{params['param_set']} ({ticker}): its params are frozen. "
                "Copy it under a new param_set name in strategies.yaml."
            )
        print(f"{ticker} {params['param_set']}: params changed, snapshot updated.")

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        yaml.safe_dump(params, file, sort_keys=False)
    return path


def _strategy_choices(params: dict) -> dict:
    """The snapshot without the EXECUTION_KEYS."""
    out = dict(params)
    for block in ("global", "params"):
        out[block] = {key: value for key, value in params[block].items() if key not in EXECUTION_KEYS}
    return out


def load_px(ticker: str, source: str, layer: str, dataset: str) -> pd.DataFrame:
    """Load a standard-format price layer with parsed helper columns.

    layer: "fixed", "radj", or an indicator path such as "var/var60".
    Adds _date (Timestamp); matkey zero-padded str, mseries int, value float.
    """
    _check_source(source)
    path = get_px_root(ticker, source) / layer / f"{dataset}.parquet"
    if not path.exists():
        raise FileNotFoundError(f"Missing input: {path}")

    data = pd.read_parquet(path, columns=["valuedate", "matkey", "mseries", "value"])
    data["_date"] = pd.to_datetime(data["valuedate"], format=DATE_FORMAT)
    data["matkey"] = data["matkey"].astype(str).str.zfill(6)
    data["mseries"] = pd.to_numeric(data["mseries"], errors="raise").astype(int)
    data["value"] = pd.to_numeric(data["value"], errors="coerce")
    return data


def load_traded(ticker: str, source: str, params: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """radj price and VaR of what a param_set trades, both in the load_px format.

    Normally the saved layers of its dataset. With `curve_legs: [near, far]` (only M1-M6 today) the calendar
    spread is built here from the radj outrights: mseries and matkey of the near leg, VaR = 95% 1-day historical.
    Example, legs [1, 6]: M1 70.10, M6 68.00 -> M1-M6 = 2.10; 5% worst day of the last 90 = -0.45 -> VaR 0.45
    """
    var_parameter = params["global"]["var_parameter"]
    legs = params["params"].get("curve_legs")
    if not legs:
        dataset = params["params"]["dataset"]
        return load_px(ticker, source, "radj", dataset), load_px(ticker, source, f"var/{var_parameter}", dataset)

    near, far = legs
    radj = load_px(ticker, source, "radj", "outright").sort_values("_date")
    spread = radj[radj["mseries"] == near].merge(
        radj.loc[radj["mseries"] == far, ["_date", "value"]], on="_date", suffixes=("", "_far")
    )
    spread["value"] = spread["value"] - spread.pop("value_far")
    spread = spread.dropna(subset=["value"]).reset_index(drop=True)

    window = int(var_parameter.removeprefix("var"))
    var = spread.copy()
    var["value"] = -spread["value"].diff().rolling(window, min_periods=window).quantile(0.05)
    return spread, var


def sample_label(dates: pd.Series, is_end: str) -> pd.Series:
    """'IS' for dates <= is_end, else 'OOS'."""
    cutoff = pd.to_datetime(is_end, format=DATE_FORMAT)
    return pd.Series(
        ["IS" if date <= cutoff else "OOS" for date in dates],
        index=dates.index,
    )


def save_table(df: pd.DataFrame, path: Path, columns: list[str]) -> Path:
    """Atomic parquet write with a fixed column order (utils.savers)."""
    return save_formatted_parquet(df[columns].reset_index(drop=True), path, columns)


def _check_source(source: str):
    check_source(source)
