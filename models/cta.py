"""CTA positioning model v0: trend-follower positioning index and 1-day CTA ladder.

Spec: models/MODELS.md §1. Params: config/models.yaml -> cta.

Steps (per ticker, radj M1, daily):
    1. t_L   = (px_t - px_{t-L}) / (sigma60_t * sqrt(L))        trend strength vs noise
    2. s_L   = tanh(t_L / 2)                                    conviction in (-1, +1)
    3. S     = mean(s_L)                                        "average CTA"
    4. pos   = S / vol_used, vol_used = max(vol20, 0.5 * median252(vol20))
    5. index = sign(pos) * percentile of |pos| vs last 252 |pos| (incl. today) -> -100..+100
Ladder: append px_t + k * sigma60_t as tomorrow's settle and rerun 1-5 (sigma, vol20 incl.
the scenario day, floor, lookback anchors and percentile window all roll forward by one day).
The ladder reads as FLOW: dpos = pos_scen - pos_t, dpos_pct = dpos / pos_t (unstable when pos_t ~ 0).

Outputs (new files only, overwritten on re-run):
    data/models/cta/<source>/<ticker>/index.parquet
    data/models/cta/<source>/<ticker>/ladder.parquet

Run from the repo root:
    python -m runners.run_models
or  python -m models.cta
"""

from pathlib import Path

import numpy as np
import pandas as pd
import yaml

from backtest.io import DATE_FORMAT, load_px
from utils.paths import get_config_root, get_data_root
from utils.savers import save_formatted_parquet


# Tolerance vs the stored vol file (values there are rounded to 3 dp).
SIGMA_FILE_TOL = 0.001
# Ladder self-check: scenario at the real next settle must equal the real next index.
LADDER_CHECK_TOL = 1e-6


# --------------------------------------------------------------------------- config / io

def load_cta_config() -> dict:
    with (get_config_root() / "models.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)["cta"]


def cta_dir(source: str, ticker: str) -> Path:
    return get_data_root() / "models" / "cta" / source / ticker


def index_columns(cfg: dict) -> list[str]:
    lbs = cfg["lookbacks"]
    return (
        ["valuedate", "asof", "ticker", "matkey", "px", f"sigma{cfg['sigma_window']}"]
        + [f"t_{lb}" for lb in lbs]
        + [f"s_{lb}" for lb in lbs]
        + ["S", f"vol{cfg['vol_window']}", "vol_floor", "vol_used", "pos", "index"]
    )


LADDER_COLUMNS = [
    "valuedate", "asof", "ticker", "matkey", "k", "px_scen", "px_chg",
    "sigma_scen", "S_scen", "vol_used_scen", "pos_scen", "dpos", "dpos_pct", "index_scen",
]


def load_m1(ticker: str, cfg: dict) -> pd.DataFrame:
    """radj series for the configured mseries: one row per date, sorted ascending."""
    data = load_px(ticker, cfg["source"], "radj", cfg["dataset"])
    data = data[data["mseries"] == cfg["mseries"]].dropna(subset=["value"])
    data = data.sort_values("_date").reset_index(drop=True)
    if data["_date"].duplicated().any():
        raise ValueError(f"{ticker}: duplicate dates in radj M{cfg['mseries']}")
    return data[["_date", "valuedate", "matkey", "value"]].rename(columns={"value": "px"})


# --------------------------------------------------------------------------- core math

def _rolling_std(values: pd.Series, window: int) -> pd.Series:
    # Same definition as analytics/var_vol.py: std (ddof=1) of daily $ changes.
    return values.rolling(window=window, min_periods=window).std(ddof=1)


def _std_with_next(dp: np.ndarray, window: int, x: np.ndarray) -> np.ndarray:
    """Std (ddof=1) of the last window-1 actual changes up to t plus a new change x.

    dp: daily changes (T,), x: scenario changes (T, K). Returns (T, K).
    """
    prior = pd.Series(dp)
    n_prior = window - 1
    sum1 = prior.rolling(n_prior, min_periods=n_prior).sum().to_numpy()[:, None]
    sum2 = (prior ** 2).rolling(n_prior, min_periods=n_prior).sum().to_numpy()[:, None]
    tot1 = sum1 + x
    tot2 = sum2 + x ** 2
    var = (tot2 - tot1 ** 2 / window) / (window - 1)
    return np.sqrt(np.clip(var, 0.0, None))


def _signed_pct_index(prev_pos: np.ndarray, x: np.ndarray) -> np.ndarray:
    """Signed percentile: sign(x) * share of previous |pos| smaller than |x| (ties half) * 100.

    Long and short sizes share one pooled distribution, so the sign is always the
    position's own direction. Example (9 prev sizes .05 .10 .12 .20 .25 .30 .35 .40 .50):
    x = -0.33 -> 6/9 smaller -> -67; x = +0.60 -> +100; x = -0.03 -> 0.
    """
    prev = np.abs(prev_pos)
    size = np.abs(x)
    below = (prev[None, :] < size[:, None]).sum(axis=1)
    equal = (prev[None, :] == size[:, None]).sum(axis=1)
    frac = (below + 0.5 * equal) / len(prev)
    return np.where(np.isnan(x), np.nan, np.sign(x) * 100.0 * frac)


def compute_index(m1: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Steps 1-5 on actual prices. Returns one row per date (NaN during warm-up)."""
    lbs = cfg["lookbacks"]
    div = float(cfg["squash_divisor"])
    out = m1.copy()
    px = out["px"]
    dp = px.diff()

    sigma = _rolling_std(dp, cfg["sigma_window"])
    out["sigma"] = sigma
    s_cols = []
    for lb in lbs:
        out[f"t_{lb}"] = (px - px.shift(lb)) / (sigma * np.sqrt(lb))
        out[f"s_{lb}"] = np.tanh(out[f"t_{lb}"] / div)
        s_cols.append(f"s_{lb}")
    out["S"] = out[s_cols].mean(axis=1, skipna=False)

    vol = _rolling_std(dp, cfg["vol_window"])
    floor_w = cfg["vol_floor_window"]
    out["vol"] = vol
    out["vol_floor"] = cfg["vol_floor_frac"] * vol.rolling(floor_w, min_periods=floor_w).median()
    out["vol_used"] = np.fmax(vol, out["vol_floor"]).where(out["vol_floor"].notna())
    out["pos"] = out["S"] / out["vol_used"]

    # Step 5: signed percentile of today's |pos| among the previous window-1 |pos|.
    win = cfg["index_window"]
    pos = out["pos"].to_numpy()
    index = np.full(len(out), np.nan)
    for i in range(win - 1, len(out)):
        prev = pos[i - win + 1:i]
        if np.isnan(prev).any() or np.isnan(pos[i]):
            continue
        index[i] = _signed_pct_index(prev, pos[i:i + 1])[0]
    out["index"] = index
    return out


def compute_ladder(ix: pd.DataFrame, cfg: dict, px_next: np.ndarray | None = None) -> pd.DataFrame:
    """1-day scenarios for every date with a valid index.

    px_next: optional (T, K) array of scenario prices (used by the self-check);
    default = px_t + k * sigma_t on the configured k grid.
    """
    lbs = cfg["lookbacks"]
    div = float(cfg["squash_divisor"])
    lad = cfg["ladder"]
    ks = np.round(np.arange(lad["k_min"], lad["k_max"] + lad["k_step"] / 2, lad["k_step"]), 4)

    px = ix["px"].to_numpy()
    sigma_t = ix["sigma"].to_numpy()
    if px_next is None:
        px_next = px[:, None] + ks[None, :] * sigma_t[:, None]
    n_k = px_next.shape[1]
    x = px_next - px[:, None]                       # tomorrow's change, (T, K)
    dp = np.r_[np.nan, np.diff(px)]

    sig_s = _std_with_next(dp, cfg["sigma_window"], x)
    s_sum = np.zeros_like(x)
    for lb in lbs:
        anchor = pd.Series(px).shift(lb - 1).to_numpy()[:, None]   # px_{t+1-L}
        t_s = (px_next - anchor) / (sig_s * np.sqrt(lb))
        s_sum += np.tanh(t_s / div)
    S_s = s_sum / len(lbs)

    vol_s = _std_with_next(dp, cfg["vol_window"], x)
    vol = ix["vol"].to_numpy()
    pos = ix["pos"].to_numpy()
    index_t = ix["index"].to_numpy()
    floor_w = cfg["vol_floor_window"]
    win = cfg["index_window"]
    frac = cfg["vol_floor_frac"]

    floor_s = np.full_like(x, np.nan)
    index_s = np.full_like(x, np.nan)
    pos_s = np.full_like(x, np.nan)
    vol_used_s = np.full_like(x, np.nan)
    start = max(floor_w, win) - 2
    for i in range(start, len(ix)):
        if np.isnan(index_t[i]):
            continue
        prev_vol = vol[i - floor_w + 2:i + 1]       # floor_w - 1 actual values up to t
        prev_pos = pos[i - win + 2:i + 1]           # win - 1 actual values up to t
        if np.isnan(prev_vol).any() or np.isnan(prev_pos).any():
            continue
        stacked = np.concatenate([np.tile(prev_vol, (n_k, 1)), vol_s[i][:, None]], axis=1)
        floor_s[i] = frac * np.median(stacked, axis=1)
        vol_used_s[i] = np.fmax(vol_s[i], floor_s[i])
        pos_s[i] = S_s[i] / vol_used_s[i]
        index_s[i] = _signed_pct_index(prev_pos, pos_s[i])

    valid = ~np.isnan(index_s[:, 0])
    rows = np.repeat(np.flatnonzero(valid), n_k)
    kk = np.tile(np.arange(n_k), valid.sum())
    return pd.DataFrame({
        "_date": ix["_date"].to_numpy()[rows],
        "valuedate": ix["valuedate"].to_numpy()[rows],
        "matkey": ix["matkey"].to_numpy()[rows],
        "k": ks[kk] if n_k == len(ks) else np.nan,
        "px_scen": px_next[rows, kk],
        "px_chg": x[rows, kk],
        "sigma_scen": sig_s[rows, kk],
        "S_scen": S_s[rows, kk],
        "vol_used_scen": vol_used_s[rows, kk],
        "pos_scen": pos_s[rows, kk],
        "dpos": pos_s[rows, kk] - pos[rows],                       # flow, in pos units
        "dpos_pct": 100.0 * (pos_s[rows, kk] / pos[rows] - 1.0),    # flow, % of today's pos
        "index_scen": index_s[rows, kk],
    })


# --------------------------------------------------------------------------- checks

def check_sigma_vs_file(ticker: str, ix: pd.DataFrame, cfg: dict) -> float:
    """Recomputed sigma must match data/tickers/<T>/px/<src>/vol/vol<n>/<dataset>.parquet."""
    vol_file = load_px(ticker, cfg["source"], f"vol/vol{cfg['sigma_window']}", cfg["dataset"])
    vol_file = vol_file[vol_file["mseries"] == cfg["mseries"]][["_date", "value"]]
    merged = ix[["_date", "sigma"]].merge(vol_file, on="_date").dropna()
    max_diff = float((merged["sigma"] - merged["value"]).abs().max())
    if max_diff > SIGMA_FILE_TOL:
        raise ValueError(f"{ticker}: sigma vs vol file max diff {max_diff:.4f} > {SIGMA_FILE_TOL}")
    return max_diff


def check_ladder_consistency(ix: pd.DataFrame, cfg: dict) -> float:
    """Scenario at the REAL next settle must reproduce the real next-day index."""
    px_next = ix["px"].shift(-1).to_numpy()[:, None]
    lad = compute_ladder(ix, cfg, px_next=px_next)
    nxt = ix[["_date", "index"]].copy()
    nxt["_date"] = nxt["_date"].shift(1)            # index of t+1 aligned on t
    merged = lad.merge(nxt.rename(columns={"index": "index_next"}), on="_date").dropna(
        subset=["index_scen", "index_next"]
    )
    max_diff = float((merged["index_scen"] - merged["index_next"]).abs().max())
    if max_diff > LADDER_CHECK_TOL:
        raise ValueError(f"Ladder self-check failed: max diff {max_diff:.2e}")
    return max_diff


# --------------------------------------------------------------------------- runner

def _finalise(df: pd.DataFrame, ticker: str, asof: str, columns: list[str], sort: list[str]) -> pd.DataFrame:
    df = df.copy()
    df["asof"] = asof
    df["ticker"] = ticker
    df = df.sort_values(sort, ascending=[False] + [True] * (len(sort) - 1))
    return df[columns].reset_index(drop=True)


def run_cta(source: str | None = None, tickers: list[str] | None = None) -> dict:
    """Compute the CTA index + ladder per ticker and save them. Returns {ticker: (index, ladder)}."""
    cfg = load_cta_config()
    if source is not None:
        cfg["source"] = source
    tickers = tickers or cfg["tickers"]
    asof = pd.Timestamp.today().strftime(DATE_FORMAT)
    sig_col, vol_col = f"sigma{cfg['sigma_window']}", f"vol{cfg['vol_window']}"
    idx_cols = index_columns(cfg)
    results = {}

    for ticker in tickers:
        m1 = load_m1(ticker, cfg)
        ix = compute_index(m1, cfg)
        sig_diff = check_sigma_vs_file(ticker, ix, cfg)
        lad_diff = check_ladder_consistency(ix, cfg)
        ladder = compute_ladder(ix, cfg)

        index_out = ix.dropna(subset=["index"]).rename(columns={"sigma": sig_col, "vol": vol_col})
        index_out = _finalise(index_out, ticker, asof, idx_cols, ["_date"])
        ladder_out = _finalise(ladder, ticker, asof, LADDER_COLUMNS, ["_date", "k"])

        out_dir = cta_dir(cfg["source"], ticker)
        save_formatted_parquet(index_out, out_dir / "index.parquet", idx_cols)
        save_formatted_parquet(ladder_out, out_dir / "ladder.parquet", LADDER_COLUMNS)

        print(
            f"{ticker}: index {len(index_out):,} rows "
            f"({index_out['valuedate'].iloc[-1]} -> {index_out['valuedate'].iloc[0]}), "
            f"ladder {len(ladder_out):,} rows | checks: sigma vs file {sig_diff:.4f}, "
            f"ladder vs next day {lad_diff:.1e} -> {out_dir}"
        )
        results[ticker] = (index_out, ladder_out)
    return results


if __name__ == "__main__":
    run_cta()
