"""CTA positioning model: trend-follower positioning index and 1-day CTA ladder, per combo.

Spec: models/MODELS.md §1. Params: config/models.yaml -> cta (base params + `combos`).

Steps (per ticker, radj M1, daily):
    1. t_L   = (px_t - px_{t-L}) / (sigma_L_t * sqrt(L))        trend strength vs noise
               combo sigma "60": sigma_L = sigma60 for every L; "L": sigma_L = std of the last L changes
    2. s_L   = tanh(t_L / 2)                                    conviction in (-1, +1)
    3. S     = mean(s_L)                                        "average CTA"
    4. pos   = S / vol_used
               vol      = std of the last <vol_window> daily changes, lagged <vol_lag> days
                          (lag 0 = incl. today's move, lag 1 = up to yesterday's close)
               vol_used = max(vol, 0.5 * median of vol over 252 days)        -> 2x leverage cap
    5. two indices, both from pos (models/MODELS.md §1.9):
               rank_index = sign(pos) * percentile of |pos| vs last 252 |pos| (incl. today) -> -100..+100
               p97_index  = 100 * pos / q97(|pos| over the last 252 days, incl. today)         -> uncapped
Ladder: append px_t + k * sigma60_t as tomorrow's settle (same price grid for every combo) and
rerun 1-5: sigmas, vol (if lag 0), floor, lookback anchors and percentile window all roll one day.
The ladder reads as FLOW: dpos = pos_scen - pos_t, dpos_pct = dpos / pos_t (unstable when pos_t ~ 0).

Outputs (overwritten on re-run), one folder per combo (index: rank_index, p97_index;
ladder: rank_index_scen, p97_index_scen):
    data/models/cta/<source>/<ticker>/<combo>/index.parquet
    data/models/cta/<source>/<ticker>/<combo>/ladder.parquet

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
RANK_COL = "rank_index"
COMBO_KEYS = ["vol_window", "vol_lag", "sigma"]


# --------------------------------------------------------------------------- config / io

def load_cta_config() -> dict:
    with (get_config_root() / "models.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)["cta"]


def combo_config(cfg: dict, combo: str) -> dict:
    """Base params + one combo's overrides (vol_window, vol_lag, sigma)."""
    if combo not in cfg["combos"]:
        raise KeyError(f"Combo '{combo}' not in config/models.yaml cta.combos")
    params = cfg["combos"][combo]
    missing = [key for key in COMBO_KEYS if key not in params]
    if missing:
        raise KeyError(f"Combo '{combo}' is missing {missing}")
    out = {key: value for key, value in cfg.items() if key != "combos"}
    out.update({key: params[key] for key in COMBO_KEYS})
    out["sigma"] = str(out["sigma"])
    if out["sigma"] not in ("60", "L") or int(out["vol_lag"]) not in (0, 1):
        raise ValueError(f"Combo '{combo}': sigma must be 60 or L, vol_lag 0 or 1, got {params}")
    out["vol_lag"] = int(out["vol_lag"])
    out["combo"] = combo
    return out


def cta_dir(source: str, ticker: str, combo: str) -> Path:
    return get_data_root() / "models" / "cta" / source / ticker / combo


def size_col(cfg: dict) -> str:
    """Size-index column name from the quantile, e.g. 0.97 -> 'p97_index'."""
    return f"p{round(100 * float(cfg['size_quantile']))}_index"


def index_columns(cfg: dict) -> list[str]:
    lbs = cfg["lookbacks"]
    return (
        ["valuedate", "asof", "ticker", "combo", "matkey", "px", f"sigma{cfg['sigma_window']}"]
        + [f"t_{lb}" for lb in lbs]
        + [f"s_{lb}" for lb in lbs]
        + ["S", "vol", "vol_floor", "vol_used", "pos", RANK_COL, size_col(cfg)]
    )


def ladder_columns(cfg: dict) -> list[str]:
    return [
        "valuedate", "asof", "ticker", "combo", "matkey", "k", "px_scen", "px_chg",
        "S_scen", "vol_used_scen", "pos_scen", "dpos", "dpos_pct",
        f"{RANK_COL}_scen", f"{size_col(cfg)}_scen",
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


def _sigma_window(cfg: dict, lb: int) -> int:
    """Std window used as noise for lookback lb (step 1)."""
    return lb if cfg["sigma"] == "L" else cfg["sigma_window"]


def compute_index(m1: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Steps 1-5 on actual prices for one combo. One row per date (NaN during warm-up)."""
    lbs = cfg["lookbacks"]
    div = float(cfg["squash_divisor"])
    out = m1.copy()
    px = out["px"]
    dp = px.diff()

    out["sigma"] = _rolling_std(dp, cfg["sigma_window"])          # sigma60: ladder step + check
    s_cols = []
    for lb in lbs:
        sig = _rolling_std(dp, _sigma_window(cfg, lb))
        out[f"t_{lb}"] = (px - px.shift(lb)) / (sig * np.sqrt(lb))
        out[f"s_{lb}"] = np.tanh(out[f"t_{lb}"] / div)
        s_cols.append(f"s_{lb}")
    out["S"] = out[s_cols].mean(axis=1, skipna=False)

    vol = _rolling_std(dp, cfg["vol_window"]).shift(cfg["vol_lag"])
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
    out[RANK_COL] = index

    # Step 5b: size index = pos as % of the q-quantile of |pos| over the window (incl. today).
    q_abs = out["pos"].abs().rolling(win, min_periods=win).quantile(float(cfg["size_quantile"]))
    out[size_col(cfg)] = (100.0 * out["pos"] / q_abs).where(out[RANK_COL].notna())
    return out


def compute_ladder(ix: pd.DataFrame, cfg: dict, px_next: np.ndarray | None = None) -> pd.DataFrame:
    """1-day scenarios for every date with a valid index, for one combo.

    px_next: optional (T, K) array of scenario prices (used by the self-check);
    default = px_t + k * sigma60_t on the configured k grid (same grid for every combo).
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

    s_sum = np.zeros_like(x)
    for lb in lbs:
        sig_s = _std_with_next(dp, _sigma_window(cfg, lb), x)
        anchor = pd.Series(px).shift(lb - 1).to_numpy()[:, None]   # px_{t+1-L}
        t_s = (px_next - anchor) / (sig_s * np.sqrt(lb))
        s_sum += np.tanh(t_s / div)
    S_s = s_sum / len(lbs)

    # Tomorrow's vol: lag 0 -> includes the scenario move; lag 1 -> actual vol up to t (no k effect).
    vol = ix["vol"].to_numpy()                      # already lagged
    if cfg["vol_lag"] == 0:
        vol_next = _std_with_next(dp, cfg["vol_window"], x)
    else:
        raw_vol_t = _rolling_std(pd.Series(dp), cfg["vol_window"]).to_numpy()
        vol_next = np.repeat(raw_vol_t[:, None], n_k, axis=1)

    pos = ix["pos"].to_numpy()
    index_t = ix[RANK_COL].to_numpy()
    q = float(cfg["size_quantile"])
    floor_w = cfg["vol_floor_window"]
    win = cfg["index_window"]
    frac = cfg["vol_floor_frac"]

    index_s = np.full_like(x, np.nan)
    size_s = np.full_like(x, np.nan)
    pos_s = np.full_like(x, np.nan)
    vol_used_s = np.full_like(x, np.nan)
    start = max(floor_w, win) - 2
    for i in range(start, len(ix)):
        if np.isnan(index_t[i]):
            continue
        prev_vol = vol[i - floor_w + 2:i + 1]       # floor_w - 1 values up to t
        prev_pos = pos[i - win + 2:i + 1]           # win - 1 values up to t
        if np.isnan(prev_vol).any() or np.isnan(prev_pos).any():
            continue
        stacked = np.concatenate([np.tile(prev_vol, (n_k, 1)), vol_next[i][:, None]], axis=1)
        floor_s = frac * np.median(stacked, axis=1)
        vol_used_s[i] = np.fmax(vol_next[i], floor_s)
        pos_s[i] = S_s[i] / vol_used_s[i]
        index_s[i] = _signed_pct_index(prev_pos, pos_s[i])
        stacked_pos = np.concatenate([np.tile(np.abs(prev_pos), (n_k, 1)), np.abs(pos_s[i])[:, None]], axis=1)
        size_s[i] = 100.0 * pos_s[i] / np.quantile(stacked_pos, q, axis=1)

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
        "S_scen": S_s[rows, kk],
        "vol_used_scen": vol_used_s[rows, kk],
        "pos_scen": pos_s[rows, kk],
        "dpos": pos_s[rows, kk] - pos[rows],                       # flow, in pos units
        "dpos_pct": 100.0 * (pos_s[rows, kk] / pos[rows] - 1.0),    # flow, % of today's pos
        f"{RANK_COL}_scen": index_s[rows, kk],
        f"{size_col(cfg)}_scen": size_s[rows, kk],
    })


# --------------------------------------------------------------------------- checks

def check_sigma_vs_file(ticker: str, ix: pd.DataFrame, cfg: dict) -> float:
    """Recomputed sigma60 must match data/tickers/<T>/px/<src>/vol/vol<n>/<dataset>.parquet."""
    vol_file = load_px(ticker, cfg["source"], f"vol/vol{cfg['sigma_window']}", cfg["dataset"])
    vol_file = vol_file[vol_file["mseries"] == cfg["mseries"]][["_date", "value"]]
    merged = ix[["_date", "sigma"]].merge(vol_file, on="_date").dropna()
    max_diff = float((merged["sigma"] - merged["value"]).abs().max())
    if max_diff > SIGMA_FILE_TOL:
        raise ValueError(f"{ticker}: sigma vs vol file max diff {max_diff:.4f} > {SIGMA_FILE_TOL}")
    return max_diff


def check_ladder_consistency(ix: pd.DataFrame, cfg: dict) -> float:
    """Scenario at the REAL next settle must reproduce the real next-day indices (rank and size)."""
    px_next = ix["px"].shift(-1).to_numpy()[:, None]
    lad = compute_ladder(ix, cfg, px_next=px_next)
    max_diff = 0.0
    for col in (RANK_COL, size_col(cfg)):
        nxt = ix[["_date", col]].copy()
        nxt["_date"] = nxt["_date"].shift(1)        # value of t+1 aligned on t
        merged = lad.merge(nxt.rename(columns={col: "next"}), on="_date").dropna(subset=[f"{col}_scen", "next"])
        diff = float((merged[f"{col}_scen"] - merged["next"]).abs().max())
        if diff > LADDER_CHECK_TOL:
            raise ValueError(f"Ladder self-check failed ({cfg['combo']}, {col}): max diff {diff:.2e}")
        max_diff = max(max_diff, diff)
    return max_diff


# --------------------------------------------------------------------------- runner

def _finalise(df: pd.DataFrame, ticker: str, combo: str, asof: str, columns: list[str],
              sort: list[str]) -> pd.DataFrame:
    df = df.copy()
    df["asof"] = asof
    df["ticker"] = ticker
    df["combo"] = combo
    df = df.sort_values(sort, ascending=[False] + [True] * (len(sort) - 1))
    return df[columns].reset_index(drop=True)


def run_cta(source: str | None = None, tickers: list[str] | None = None,
            combos: list[str] | None = None) -> dict:
    """Index + ladder per ticker and combo. Returns {(ticker, combo): (index, ladder)}.

    combos None -> every combo in config/models.yaml cta.combos.
    """
    cfg = load_cta_config()
    if source is not None:
        cfg["source"] = source
    tickers = tickers or cfg["tickers"]
    combos = combos or list(cfg["combos"])
    asof = pd.Timestamp.today().strftime(DATE_FORMAT)
    results = {}

    for ticker in tickers:
        m1 = None
        for combo in combos:
            ccfg = combo_config(cfg, combo)
            m1 = load_m1(ticker, ccfg) if m1 is None else m1
            idx_cols = index_columns(ccfg)
            ix = compute_index(m1, ccfg)
            sig_diff = check_sigma_vs_file(ticker, ix, ccfg)
            lad_diff = check_ladder_consistency(ix, ccfg)
            ladder = compute_ladder(ix, ccfg)

            index_out = ix.dropna(subset=[RANK_COL]).rename(columns={"sigma": f"sigma{ccfg['sigma_window']}"})
            index_out = _finalise(index_out, ticker, combo, asof, idx_cols, ["_date"])
            lad_cols = ladder_columns(ccfg)
            ladder_out = _finalise(ladder, ticker, combo, asof, lad_cols, ["_date", "k"])

            out_dir = cta_dir(ccfg["source"], ticker, combo)
            save_formatted_parquet(index_out, out_dir / "index.parquet", idx_cols)
            save_formatted_parquet(ladder_out, out_dir / "ladder.parquet", lad_cols)

            print(
                f"{ticker} {combo}: index {len(index_out):,} rows from {index_out['valuedate'].iloc[-1]}, "
                f"ladder {len(ladder_out):,} | checks: sigma {sig_diff:.4f}, ladder {lad_diff:.1e}"
            )
            results[(ticker, combo)] = (index_out, ladder_out)
    print(f"CTA outputs -> {get_data_root() / 'models' / 'cta' / cfg['source']}/<ticker>/<combo>/")
    return results


if __name__ == "__main__":
    run_cta()
