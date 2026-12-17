"""Rolling COT scale K for the CTA model: contracts per unit of pos, no look-ahead.

Spec: models/MODELS.md §1.7. Params: config/models.yaml -> cta.k. Inputs: the CTA index of each
combo (models/cta.py) and the CFTC clean table data/cot/cftc/disagg_fut.parquet.

Per ticker and combo, one row per COT week T (positions as of Tuesday close, released Friday):
    pos_T  = model pos on the last model day <= T
    y      = dMM net (exchange TOTAL) week on week, x = dpos week on week
    fit    y = a + K * x  on the last <window_weeks> weekly changes up to and incl. T
           (expanding window from <min_weeks>; NaN before). K >= 0: a negative OLS slope -> K = 0.
    K_52   same fit on the last <diag_window_weeks> weeks: diagnostic only (AUM drift vs noise).
    K_T is usable from release_date (Friday). Every derived lot number uses the K known that day:
    weekly pos_lots = pos_T * K_{T-1} (K_T is not out on Tuesday), daily via attach_k().

Output (overwritten on re-run):
    data/models/cta/<source>/<ticker>/<combo>/k.parquet

Run from the repo root:
    python -m runners.run_models        (cta_k runs after cta)
or  python -m models.cta_k
"""

import numpy as np
import pandas as pd

from backtest.io import DATE_FORMAT
from models.cta import cta_dir, load_cta_config
from utils.paths import get_data_root
from utils.savers import save_formatted_parquet


K_COLUMNS = [
    "valuedate", "release_date", "asof", "ticker", "combo", "exchange",
    "pos", "dpos", "mm_net", "dmm", "oi", "mm_net_pct_oi",
    "n_weeks", "K", "a", "r2", "t_nw", "K_52", "r2_52",
    "K_used", "pos_lots", "pos_pct_oi",
]


# --------------------------------------------------------------------------- io

def load_cot_wide(ticker: str, exchange: str) -> pd.DataFrame:
    """Weekly mm_net, oi, mm_net_pct_oi for one ticker/exchange, sorted by as-of date."""
    path = get_data_root() / "cot" / "cftc" / "disagg_fut.parquet"
    if not path.exists():
        raise FileNotFoundError(f"Missing COT table: {path} (run the cot fetcher first)")
    cot = pd.read_parquet(path, columns=["valuedate", "release_date", "ticker", "exchange", "name", "value"])
    cot = cot[(cot["ticker"] == ticker) & (cot["exchange"] == exchange)
              & cot["name"].isin(["mm_net", "oi", "mm_net_pct_oi"])]
    if cot.empty:
        raise ValueError(f"No COT rows for {ticker} {exchange}")
    wide = cot.pivot_table(index=["valuedate", "release_date"], columns="name", values="value").reset_index()
    wide["_date"] = pd.to_datetime(wide["valuedate"], format=DATE_FORMAT)
    wide["_release"] = pd.to_datetime(wide["release_date"], format=DATE_FORMAT)
    return wide.sort_values("_date").reset_index(drop=True)


def load_index(source: str, ticker: str, combo: str) -> pd.DataFrame:
    path = cta_dir(source, ticker, combo) / "index.parquet"
    if not path.exists():
        raise FileNotFoundError(f"Missing CTA index: {path} (run models.cta first)")
    ix = pd.read_parquet(path, columns=["valuedate", "pos"])
    ix["_date"] = pd.to_datetime(ix["valuedate"], format=DATE_FORMAT)
    return ix.sort_values("_date").reset_index(drop=True)


# --------------------------------------------------------------------------- math

def _ols(x: np.ndarray, y: np.ndarray, nw_lags: int) -> tuple[float, float, float, float]:
    """y = a + b x. Returns (b, a, R², Newey-West t of b)."""
    xc = x - x.mean()
    sxx = np.sum(xc ** 2)
    if sxx == 0:
        return np.nan, np.nan, np.nan, np.nan
    b = np.sum(xc * (y - y.mean())) / sxx
    a = y.mean() - b * x.mean()
    e = y - a - b * x
    sst = np.sum((y - y.mean()) ** 2)
    r2 = 1.0 - np.sum(e ** 2) / sst if sst > 0 else np.nan
    s = np.sum((xc * e) ** 2)
    for lag in range(1, min(nw_lags, len(x) - 1) + 1):
        w = 1.0 - lag / (nw_lags + 1)
        s += 2.0 * w * np.sum(xc[lag:] * e[lag:] * xc[:-lag] * e[:-lag])
    t = b / (np.sqrt(s) / sxx) if s > 0 else np.nan
    return b, a, r2, t


def weekly_frame(ix: pd.DataFrame, cot: pd.DataFrame) -> pd.DataFrame:
    """COT weeks with the model pos on the last model day <= each as-of date, and weekly changes."""
    model = ix[["_date", "pos"]].rename(columns={"_date": "_model_date"})
    week = pd.merge_asof(cot, model, left_on="_date", right_on="_model_date", direction="backward")
    week = week[(week["_date"] >= ix["_date"].min()) & (week["_date"] <= ix["_date"].max())]
    week = week.dropna(subset=["pos", "mm_net"]).reset_index(drop=True)
    week["dpos"] = week["pos"].diff()
    week["dmm"] = week["mm_net"].diff()
    return week


def rolling_k(week: pd.DataFrame, window: int, min_weeks: int, diag_window: int,
              nw_lags: int) -> pd.DataFrame:
    """Trailing fits, one per week, using only changes up to and incl. that week."""
    x_all = week["dpos"].to_numpy()
    y_all = week["dmm"].to_numpy()
    out = {name: np.full(len(week), np.nan) for name in ["n_weeks", "K", "a", "r2", "t_nw", "K_52", "r2_52"]}
    for i in range(len(week)):
        lo = max(1, i - window + 1)                     # row 0 has no change
        x, y = x_all[lo:i + 1], y_all[lo:i + 1]
        if len(x) < min_weeks:
            continue
        b, a, r2, t = _ols(x, y, nw_lags)
        out["n_weeks"][i] = len(x)
        out["K"][i] = max(b, 0.0)
        out["a"][i] = a if b >= 0 else y.mean()        # K clipped to 0 -> intercept-only fit
        out["r2"][i] = r2 if b >= 0 else 0.0
        out["t_nw"][i] = t
        xd, yd = x_all[max(1, i - diag_window + 1):i + 1], y_all[max(1, i - diag_window + 1):i + 1]
        if len(xd) >= diag_window:
            b52, _, r2_52, _ = _ols(xd, yd, nw_lags)
            out["K_52"][i] = max(b52, 0.0)
            out["r2_52"][i] = r2_52 if b52 >= 0 else 0.0
    res = week.copy()
    for name, values in out.items():
        res[name] = values
    # Lots on week T use the K known on Tuesday T = last week's K (K_T is released on Friday).
    res["K_used"] = res["K"].shift(1)
    res["pos_lots"] = res["pos"] * res["K_used"]
    res["pos_pct_oi"] = 100.0 * res["pos_lots"] / res["oi"].where(res["oi"] != 0)
    return res


def attach_k(daily: pd.DataFrame, k: pd.DataFrame, date_col: str = "_date") -> pd.DataFrame:
    """Add K and oi known on each day (latest COT week with release_date <= day).

    daily: any frame with a datetime column `date_col` (e.g. CTA index or ladder rows).
    k: k.parquet as saved (string dates). Adds K, oi, cot_week (as-of date of the K used).
    Lots = pos * K, % of OI = 100 * lots / oi: done by the caller on the column it needs.
    """
    kk = k[["valuedate", "release_date", "K", "oi"]].dropna(subset=["K"]).copy()
    kk["_release"] = pd.to_datetime(kk["release_date"], format=DATE_FORMAT)
    kk["cot_week"] = pd.to_datetime(kk["valuedate"], format=DATE_FORMAT)
    kk = kk.sort_values("_release")[["_release", "cot_week", "K", "oi"]]
    order = daily[date_col].argsort(kind="stable")
    left = daily.iloc[order]
    merged = pd.merge_asof(left, kk, left_on=date_col, right_on="_release", direction="backward")
    merged.index = left.index
    return merged.drop(columns="_release").loc[daily.index]


# --------------------------------------------------------------------------- runner

def run_cta_k(source: str | None = None, tickers: list[str] | None = None,
              combos: list[str] | None = None) -> dict:
    """Rolling K per ticker and combo. Returns {(ticker, combo): k_table}."""
    cfg = load_cta_config()
    kcfg = cfg["k"]
    source = source or cfg["source"]
    tickers = tickers or cfg["tickers"]
    combos = combos or list(cfg["combos"])
    asof = pd.Timestamp.today().strftime(DATE_FORMAT)
    results = {}

    for ticker in tickers:
        cot = load_cot_wide(ticker, kcfg["cot_exchange"])
        for combo in combos:
            ix = load_index(source, ticker, combo)
            week = weekly_frame(ix, cot)
            res = rolling_k(week, kcfg["window_weeks"], kcfg["min_weeks"],
                            kcfg["diag_window_weeks"], kcfg["nw_lags"])
            res["asof"] = asof
            res["ticker"] = ticker
            res["combo"] = combo
            res["exchange"] = kcfg["cot_exchange"]
            out = res.sort_values("_date", ascending=False)[K_COLUMNS].reset_index(drop=True)
            save_formatted_parquet(out, cta_dir(source, ticker, combo) / "k.parquet", K_COLUMNS)

            valid = out.dropna(subset=["K"])
            last = valid.iloc[0] if len(valid) else None
            msg = (f"last K {last['K']:,.0f} (wk {last['valuedate']}, R² {last['r2']:.2f}, "
                   f"n {last['n_weeks']:.0f}) | first K {valid['valuedate'].iloc[-1]}"
                   if last is not None else "no K (not enough weeks)")
            print(f"{ticker} {combo}: {len(out):,} weeks | {msg}")
            results[(ticker, combo)] = out
    print(f"K outputs -> {get_data_root() / 'models' / 'cta' / source}/<ticker>/<combo>/k.parquet")
    return results


if __name__ == "__main__":
    run_cta_k()
