"""Rolling COT scale K for the CTA model: contracts per unit of pos, no look-ahead.

Spec: models/MODELS.md §1.7. Params: config/models.yaml -> cta.k. Inputs: the CTA index of each
combo (models/cta.py) and the CFTC clean table data/cot/cftc/disagg_fut.parquet.

Per ticker and combo, one row per COT week T (positions as of Tuesday close, released Friday):
    pos_T  = model pos on the last model day <= T
    y      = dMM net (exchange TOTAL) week on week, x = dpos week on week
    fit    y = a + K * x  on the last <window_weeks> weekly changes up to and incl. T
           (expanding window from <min_weeks>; NaN before). K >= 0: a negative OLS slope -> K = 0.
    K_52   same fit on the last <diag_window_weeks> weeks: diagnostic only (AUM drift vs noise).
    K_T is usable from release_date (real CFTC date). Every derived lot number uses the K known that
    day: weekly pos_lots = pos_T * last K released before T (normally K_{T-1}; older when a report
    is late, e.g. shutdowns), daily via attach_k().

Output (overwritten on re-run):
    data/models/cta/<source>/<ticker>/<combo>/k.parquet

Run from the repo root:
    python -m runners.run_models        (cta_k runs after cta)
or  python -m models.cta_k
"""

import numpy as np
import pandas as pd

from backtest.io import DATE_FORMAT
from models.cta import combo_config, compute_index, cta_dir, load_cta_config, load_m1
from utils.paths import get_data_root
from utils.savers import save_formatted_parquet


K_COLUMNS = [
    "valuedate", "release_date", "asof", "ticker", "combo", "exchange",
    "pos", "dpos", "mm_net", "dmm", "oi", "mm_net_pct_oi",
    "n_weeks", "K", "a", "r2", "t_nw", "K_52", "r2_52",
    "K_used", "pos_lots", "pos_pct_oi",
]


# --------------------------------------------------------------------------- io

def one_report_per_week(wide: pd.DataFrame, from_date: str | None, keep_dow: int) -> pd.DataFrame:
    """From `from_date` on (semi-weekly CFTC), keep one report per ISO week: the latest one dated
    on or before weekday `keep_dow` (2 = Wednesday, released Friday like the old Tuesday report),
    else the earliest of the week. Reports before `from_date` are all kept (weekly already).
    """
    if not from_date:
        return wide
    cut = pd.to_datetime(from_date, format=DATE_FORMAT)
    old, new = wide[wide["_date"] < cut], wide[wide["_date"] >= cut].copy()
    if new.empty:
        return wide
    iso = new["_date"].dt.isocalendar()
    new["_wk"] = iso["year"].astype(str) + "-" + iso["week"].astype(str)
    new["_ok"] = new["_date"].dt.day_of_week <= keep_dow

    def pick(group: pd.DataFrame):
        ok = group[group["_ok"]]
        return ok["_date"].idxmax() if len(ok) else group["_date"].idxmin()

    keep = [pick(g) for _, g in new.groupby("_wk", sort=False)]
    kept = new.loc[keep].drop(columns=["_wk", "_ok"])
    return pd.concat([old, kept], ignore_index=True).sort_values("_date").reset_index(drop=True)


def load_cot_wide(ticker: str, exchange: str) -> pd.DataFrame:
    """Weekly mm_net, oi, mm_net_pct_oi for one ticker/exchange, sorted by as-of date.

    One report per week: from cta.k.semiweekly_from (CFTC semi-weekly) the report of
    cta.k.semiweekly_keep_dow (Wednesday) is used, so K keeps its Friday release timing.
    """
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
    wide = wide.sort_values("_date").reset_index(drop=True)
    kcfg = load_cta_config()["k"]
    return one_report_per_week(wide, kcfg.get("semiweekly_from"), int(kcfg.get("semiweekly_keep_dow", 2)))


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


def last_released(values: np.ndarray, week: pd.DataFrame) -> np.ndarray:
    """For each week T, the value of the latest week whose report was released before T.

    Normally the previous week. In shutdowns it stays on the last report the market had.
    """
    known = pd.DataFrame({"_rel": week["_release"].to_numpy(), "_i": np.arange(len(week))})
    known = known.sort_values(["_rel", "_i"], kind="stable")
    known["_i"] = known["_i"].cummax()                    # newest as-of among those released
    asked = pd.DataFrame({"_t": week["_date"].to_numpy()})
    idx = pd.merge_asof(asked, known, left_on="_t", right_on="_rel",
                        direction="backward", allow_exact_matches=False)["_i"]
    values = np.asarray(values, dtype=float)
    return np.array([values[int(i)] if pd.notna(i) else np.nan for i in idx])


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
    # Lots on week T use the K known on Tuesday T = the last one released before T.
    res["K_used"] = last_released(res["K"].to_numpy(), res)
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


# --------------------------------------------------------------------------- COT validation
#
# Re-runs the pre-registered COT validation (models/MODELS.md §1.4-1.5) on any price tree, per
# ticker against its OWN COT report (CL: CFTC NYMEX+ICE, B: ICE Europe, HO/RB: CFTC NYMEX).
# Params: config/models.yaml -> cta.validation. The combos are rebuilt in memory (nothing is
# written under data/models/cta/<source>/<ticker>/), so run_cta does not need to run first.
#
# Per ticker x combo x window (IS / OOS), on weekly changes (Tuesday to Tuesday):
#   r2, t_nw, k_static, sign_hit  static OLS  dmm = a + K * dpos           (SELECTION metric)
#   r2_oi, k_oi_static            static OLS  100 * dmm / oi = a + K_oi * dpos   (test A)
#   r2_roll                       1 - SSE/SST of dmm vs dpos * K_{T-1}, K rolling 104w (as used)
#   r2_roll_oi                    same with dpos * K_oi_{T-1} * oi_T / 100 (test A, in lots)
#   cv_k, cv_k_oi                 std / mean of the rolling K (K_oi) used in the window (drift)
#   r2_strict                     OOS only: 1 - SSE/SST of a_IS + K_IS * dpos (IS fit applied to OOS)
# Incumbent combo only (diagnostics, never used by the rule):
#   r2_roll_ew<h>, cv_k_ew<h>     rolling K by exponentially weighted OLS, half-life h weeks
#                                 (all past weeks, >= min_weeks), K >= 0, K_{T-1}, no intercept
#   drv, r2_drv, dr2_drv, t_drv   static OLS dmm = a + b*dpos + c*dz, dz = weekly change of the
#                                 ticker's driver (cta.validation.drivers); dr2 = r2_drv - r2,
#                                 t_drv = Newey-West t of c
# Rule (pre-registered): rank combos by mean IS r2 over tickers; a combo passes if every ticker
# has OOS r2 >= oos_min_ratio * IS r2. Keep the incumbent unless the best passing challenger beats
# it by more than tie_margin. Outputs (new path, overwritten on re-run):
#   data/models/cta/<source>/_validation/grid.parquet, summary.parquet

BASE_GRID_COLUMNS = [
    "asof", "source", "ticker", "combo", "window", "start", "end", "n_weeks",
    "r2", "t_nw", "k_static", "sign_hit", "r2_strict", "r2_oi", "k_oi_static",
    "n_roll", "r2_roll", "r2_roll_oi", "cv_k", "cv_k_oi",
]
DRIVER_COLUMNS = ["drv", "r2_drv", "dr2_drv", "t_drv"]


def grid_columns(vcfg: dict) -> list[str]:
    ew = [f"{m}_ew{h}" for h in vcfg.get("ew_halflives", []) for m in ("r2_roll", "cv_k")]
    return BASE_GRID_COLUMNS + ew + DRIVER_COLUMNS
SUMMARY_COLUMNS = [
    "asof", "source", "combo", "rank", "mean_is_r2", "mean_oos_r2", "passes", "failed_tickers",
    "is_incumbent", "is_winner", "verdict",
]


def validation_grid(vcfg: dict) -> dict[str, dict]:
    """Combo name -> {vol_window, vol_lag, sigma} for every grid point, e.g. vol60_lag1_sigL."""
    grid = vcfg["grid"]
    return {
        f"vol{w}_lag{lag}_sig{s}": {"vol_window": int(w), "vol_lag": int(lag), "sigma": str(s)}
        for w in grid["vol_window"] for lag in grid["vol_lag"] for s in grid["sigma"]
    }


def _r2_pred(y: np.ndarray, pred: np.ndarray) -> float:
    """1 - SSE/SST of a prediction made with no fit on these weeks (can be negative)."""
    sst = np.sum((y - y.mean()) ** 2)
    return 1.0 - np.sum((y - pred) ** 2) / sst if sst > 0 else np.nan


def _cv(values: np.ndarray) -> float:
    values = values[np.isfinite(values)]
    return float(np.std(values, ddof=1) / np.mean(values)) if len(values) > 2 and np.mean(values) > 0 else np.nan


def _wols(x: np.ndarray, y: np.ndarray, w: np.ndarray) -> float:
    """Weighted OLS slope of y = a + b x."""
    sw = w.sum()
    mx, my = (w * x).sum() / sw, (w * y).sum() / sw
    xc = x - mx
    sxx = (w * xc ** 2).sum()
    return (w * xc * (y - my)).sum() / sxx if sxx > 0 else np.nan


def rolling_k_ew(week: pd.DataFrame, halflife: float, min_weeks: int) -> np.ndarray:
    """Last released K (normally K_{T-1}) from exponentially weighted OLS on all past weekly changes (validation only)."""
    lam = 0.5 ** (1.0 / halflife)
    x_all, y_all = week["dpos"].to_numpy(), week["dmm"].to_numpy()
    k = np.full(len(week), np.nan)
    for i in range(min_weeks, len(week)):                 # rows 1..i (row 0 has no change)
        x, y = x_all[1:i + 1], y_all[1:i + 1]
        ok = np.isfinite(x) & np.isfinite(y)
        if ok.sum() < min_weeks:
            continue
        w = lam ** (i - np.arange(1, i + 1))
        b = _wols(x[ok], y[ok], w[ok])
        k[i] = max(b, 0.0) if np.isfinite(b) else np.nan
    return last_released(k, week)                        # known on Tuesday T


def _ols2(x: np.ndarray, z: np.ndarray, y: np.ndarray, nw_lags: int) -> tuple[float, float, float]:
    """y = a + b x + c z. Returns (R², c, Newey-West t of c)."""
    X = np.column_stack([np.ones(len(x)), x, z])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    e = y - X @ beta
    sst = np.sum((y - y.mean()) ** 2)
    r2 = 1.0 - np.sum(e ** 2) / sst if sst > 0 else np.nan
    xe = X * e[:, None]
    s = xe.T @ xe
    for lag in range(1, min(nw_lags, len(y) - 1) + 1):
        g = xe[lag:].T @ xe[:-lag]
        s += (1.0 - lag / (nw_lags + 1)) * (g + g.T)
    try:
        inv = np.linalg.inv(X.T @ X)
    except np.linalg.LinAlgError:
        return r2, beta[2], np.nan
    var_c = (inv @ s @ inv)[2, 2]
    return r2, beta[2], beta[2] / np.sqrt(var_c) if var_c > 0 else np.nan


def _window_stats(week: pd.DataFrame, lo: pd.Timestamp, hi: pd.Timestamp, nw_lags: int,
                  is_fit: tuple[float, float] | None = None, ew_halflives: list | None = None) -> dict:
    """All metrics for the weekly changes whose as-of date is in [lo, hi].

    is_fit: (a, K) fitted on IS -> r2_strict on these weeks. The key "_fit" returns this window's
    (a, K) for that purpose (popped by the caller).
    """
    w = week[(week["_date"] >= lo) & (week["_date"] <= hi)].dropna(subset=["dpos", "dmm", "y_oi"])
    out = {"start": w["valuedate"].iloc[0] if len(w) else "",          # week is sorted ascending
           "end": w["valuedate"].iloc[-1] if len(w) else "", "n_weeks": len(w)}
    x, y, y_oi = w["dpos"].to_numpy(), w["dmm"].to_numpy(), w["y_oi"].to_numpy()
    if len(w) < 10:
        return out
    k, a, r2, t = _ols(x, y, nw_lags)
    k_oi, _, r2_oi, _ = _ols(x, y_oi, nw_lags)
    both = (x != 0) & (y != 0)
    out.update(r2=r2, t_nw=t, k_static=k, r2_oi=r2_oi, k_oi_static=k_oi, _fit=(a, k),
               sign_hit=float(np.mean(np.sign(x[both]) == np.sign(y[both]))) if both.any() else np.nan)
    if is_fit is not None:
        out["r2_strict"] = _r2_pred(y, is_fit[0] + is_fit[1] * x)

    for h in ew_halflives or []:
        col = f"K_ew{h}_used"
        if col in w:
            r = w.dropna(subset=[col])
            if len(r) >= 10:
                out[f"r2_roll_ew{h}"] = _r2_pred(r["dmm"].to_numpy(), r["dpos"].to_numpy() * r[col].to_numpy())
                out[f"cv_k_ew{h}"] = _cv(r[col].to_numpy())

    if "dz" in w:
        d = w.dropna(subset=["dz"])
        if len(d) >= 10:
            _, _, r2_base, _ = _ols(d["dpos"].to_numpy(), d["dmm"].to_numpy(), nw_lags)
            r2_d, _, t_d = _ols2(d["dpos"].to_numpy(), d["dz"].to_numpy(), d["dmm"].to_numpy(), nw_lags)
            out.update(r2_drv=r2_d, dr2_drv=r2_d - r2_base, t_drv=t_d)

    r = w.dropna(subset=["K_used", "K_oi_used"])
    if len(r) >= 10:
        yr = r["dmm"].to_numpy()
        out.update(
            n_roll=len(r),
            r2_roll=_r2_pred(yr, r["dpos"].to_numpy() * r["K_used"].to_numpy()),
            r2_roll_oi=_r2_pred(yr, r["dpos"].to_numpy() * r["K_oi_used"].to_numpy() * r["oi"].to_numpy() / 100.0),
            cv_k=_cv(r["K_used"].to_numpy()),
            cv_k_oi=_cv(r["K_oi_used"].to_numpy()),
        )
    return out


def _weekly_with_k(ix: pd.DataFrame, cot: pd.DataFrame, kcfg: dict,
                   ew_halflives: list | None = None, driver: pd.DataFrame | None = None) -> pd.DataFrame:
    """Weekly changes + rolling K (lots) and rolling K_oi (% of OI), each known at T-1.

    ew_halflives: also K_ew<h>_used (exponentially weighted). driver: frame (_date, z) -> dz =
    weekly change of z sampled on the last driver day <= each COT as-of date (max 6 days back).
    """
    week = weekly_frame(ix, cot)
    week["y_oi"] = 100.0 * week["dmm"] / week["oi"].where(week["oi"] != 0)
    args = (kcfg["window_weeks"], kcfg["min_weeks"], kcfg["diag_window_weeks"], kcfg["nw_lags"])
    week["K_used"] = rolling_k(week, *args)["K_used"].to_numpy()
    k_oi = rolling_k(week.assign(dmm=week["y_oi"].fillna(0.0)), *args)
    week["K_oi_used"] = k_oi["K_used"].to_numpy()
    for h in ew_halflives or []:
        week[f"K_ew{h}_used"] = rolling_k_ew(week, float(h), kcfg["min_weeks"])
    if driver is not None:
        drv = driver.dropna(subset=["z"]).sort_values("_date")
        week = pd.merge_asof(week.sort_values("_date"), drv[["_date", "z"]], on="_date",
                             direction="backward", tolerance=pd.Timedelta(days=6))
        week["dz"] = week["z"].diff()
    return week


def driver_series(ticker: str, cfg: dict, kcfg: dict, m1: pd.DataFrame) -> tuple[str, pd.DataFrame] | None:
    """(name, frame _date/z) for the ticker's driver in cta.validation.drivers, or None.

    kind cot:   z = MM net (cot_exchange) of another ticker, e.g. CL <- B (spread-book test)
    kind crack: z = px(ticker) * factor - px(leg), radj M1 daily, e.g. HO*42 - CL (crack test)
    """
    spec = (cfg["validation"].get("drivers") or {}).get(ticker)
    if not spec:
        return None
    if spec["kind"] == "cot":
        other = load_cot_wide(spec["ticker"], kcfg["cot_exchange"])
        return spec["name"], other[["_date", "mm_net"]].rename(columns={"mm_net": "z"})
    if spec["kind"] == "crack":
        leg = load_m1(spec["leg"], cfg)[["_date", "px"]].rename(columns={"px": "px_leg"})
        both = m1[["_date", "px"]].merge(leg, on="_date", how="inner")
        both["z"] = both["px"] * float(spec["factor"]) - both["px_leg"]
        return spec["name"], both[["_date", "z"]]
    raise ValueError(f"Unknown driver kind {spec['kind']} for {ticker}")


def select_combo(grid: pd.DataFrame, vcfg: dict) -> pd.DataFrame:
    """Apply the pre-registered rule. Returns one row per combo (SUMMARY_COLUMNS minus asof/source)."""
    is_r2 = grid[grid["window"] == "IS"].pivot(index="combo", columns="ticker", values="r2")
    oos_r2 = grid[grid["window"] == "OOS"].pivot(index="combo", columns="ticker", values="r2")
    ratio = float(vcfg["oos_min_ratio"])
    fails = (oos_r2 < ratio * is_r2) | oos_r2.isna() | is_r2.isna()
    summary = pd.DataFrame({
        "mean_is_r2": is_r2.mean(axis=1),
        "mean_oos_r2": oos_r2.mean(axis=1),
        "passes": ~fails.any(axis=1),
        "failed_tickers": fails.apply(lambda row: ",".join(row.index[row]), axis=1),
    }).sort_values("mean_is_r2", ascending=False)
    summary["rank"] = np.arange(1, len(summary) + 1)

    incumbent, margin = vcfg["incumbent"], float(vcfg["tie_margin"])
    passing = summary[summary["passes"]]
    best = passing.index[0] if len(passing) else None
    inc = summary.loc[incumbent] if incumbent in summary.index else None
    if best is None:
        winner = incumbent
        failed = sorted({t for row in summary["failed_tickers"] for t in row.split(",") if t})
        verdict = (f"KEEP {incumbent}: no combo passes OOS (failed tickers across the grid: "
                   f"{','.join(failed)}) | incumbent fails on {inc['failed_tickers'] if inc is not None else 'n/a'}")
    elif inc is None:
        winner, verdict = best, f"incumbent {incumbent} not in grid -> best passing {best}"
    elif best is not None and best != incumbent and passing.loc[best, "mean_is_r2"] - inc["mean_is_r2"] > margin:
        winner = best
        verdict = (f"SWITCH: {best} beats {incumbent} by "
                   f"{passing.loc[best, 'mean_is_r2'] - inc['mean_is_r2']:+.3f} IS R² (> {margin}) and passes OOS")
    else:
        winner = incumbent
        gap = (passing.loc[best, "mean_is_r2"] - inc["mean_is_r2"]) if best is not None else np.nan
        verdict = f"KEEP {incumbent}: best challenger {best} gap {gap:+.3f} IS R² (<= {margin})"
        if not inc["passes"]:
            verdict += f" | WARNING incumbent fails OOS on {inc['failed_tickers']}: review before using"
    summary["is_incumbent"] = summary.index == incumbent
    summary["is_winner"] = summary.index == winner
    summary["verdict"] = verdict
    return summary.rename_axis("combo").reset_index()


def run_cta_validation(source: str | None = None, tickers: list[str] | None = None) -> dict:
    """COT validation of the combo grid on <source>. Returns {"grid": ..., "summary": ...}."""
    cfg = load_cta_config()
    kcfg, vcfg = cfg["k"], cfg["validation"]
    cfg["source"] = source or cfg["source"]
    tickers = tickers or cfg["tickers"]
    grid_combos = validation_grid(vcfg)
    cfg["combos"] = grid_combos
    asof = pd.Timestamp.today().strftime(DATE_FORMAT)
    windows = {
        "IS": (pd.to_datetime(vcfg["is_start"], format=DATE_FORMAT), pd.to_datetime(vcfg["is_end"], format=DATE_FORMAT)),
        "OOS": (pd.to_datetime(vcfg["oos_start"], format=DATE_FORMAT),
                pd.to_datetime(vcfg["oos_end"], format=DATE_FORMAT) if vcfg.get("oos_end") else pd.Timestamp.max),
    }
    print(f"CTA COT validation on '{cfg['source']}': {len(grid_combos)} combos x {tickers} | "
          f"IS {vcfg['is_start']} -> {vcfg['is_end']} | OOS {vcfg['oos_start']} -> {vcfg.get('oos_end') or 'latest'}")

    rows = []
    for ticker in tickers:
        try:
            cot = load_cot_wide(ticker, kcfg["cot_exchange"])
        except (FileNotFoundError, ValueError) as exc:
            print(f"  WARNING {ticker}: skipped, no COT ({exc})")
            continue
        m1 = load_m1(ticker, cfg)
        drv = driver_series(ticker, cfg, kcfg, m1)
        for combo in grid_combos:
            ccfg = combo_config(cfg, combo)
            ix = compute_index(m1, ccfg)[["_date", "pos"]]
            incumbent = combo == vcfg["incumbent"]
            ew = list(vcfg.get("ew_halflives", [])) if incumbent else []
            week = _weekly_with_k(ix, cot, kcfg, ew_halflives=ew,
                                  driver=drv[1] if (incumbent and drv) else None)
            is_fit = None
            for window, (lo, hi) in windows.items():
                stats = _window_stats(week, lo, hi, kcfg["nw_lags"],
                                      is_fit=is_fit if window != "IS" else None, ew_halflives=ew)
                fit = stats.pop("_fit", None)
                if window == "IS":
                    is_fit = fit
                if incumbent and drv:
                    stats["drv"] = drv[0]
                rows.append({"asof": asof, "source": cfg["source"], "ticker": ticker, "combo": combo,
                             "window": window, **stats})
        print(f"  {ticker}: {len(grid_combos)} combos done (COT weeks {cot['valuedate'].iloc[0]} -> {cot['valuedate'].iloc[-1]})")

    grid_cols = grid_columns(vcfg)
    grid = pd.DataFrame(rows).reindex(columns=grid_cols)
    summary = select_combo(grid, vcfg)
    summary.insert(0, "source", cfg["source"])
    summary.insert(0, "asof", asof)
    summary = summary[SUMMARY_COLUMNS]

    out_dir = get_data_root() / "models" / "cta" / cfg["source"] / "_validation"
    save_formatted_parquet(grid, out_dir / "grid.parquet", grid_cols)
    save_formatted_parquet(summary, out_dir / "summary.parquet", SUMMARY_COLUMNS)

    pd.set_option("display.width", 200)
    print("\nRanking (mean over tickers, static R²; selection = IS):")
    print(summary[["rank", "combo", "mean_is_r2", "mean_oos_r2", "passes", "failed_tickers"]]
          .to_string(index=False, float_format="{:.3f}".format))
    show = [vcfg["incumbent"]] + [c for c in summary.loc[summary["is_winner"], "combo"] if c != vcfg["incumbent"]]
    cols = ["n_weeks", "r2", "r2_strict", "t_nw", "sign_hit", "r2_roll", "r2_roll_oi", "cv_k", "cv_k_oi"]
    for combo in show:
        print(f"\nPer ticker: {combo}  (r2 = refit per window = selection metric; r2_strict = IS fit applied to OOS)")
        print(grid[grid["combo"] == combo].set_index(["ticker", "window"])[cols]
              .to_string(float_format="{:.3f}".format))

    inc_rows = grid[grid["combo"] == vcfg["incumbent"]].set_index(["ticker", "window"])
    ew_cols = [c for c in grid_cols if "_ew" in c]
    if ew_cols:
        print(f"\nK-method test ({vcfg['incumbent']}): rolling R² with box 104w K vs exponentially weighted K")
        print(inc_rows[["r2_roll", "cv_k"] + ew_cols].to_string(float_format="{:.3f}".format))
    drv_rows = inc_rows.dropna(subset=["r2_drv"])
    if len(drv_rows):
        print(f"\nDriver diagnostics ({vcfg['incumbent']}): dmm = a + b*dpos + c*dz  (dr2 = gain vs dpos alone)")
        print(drv_rows[["drv", "n_weeks", "r2", "r2_drv", "dr2_drv", "t_drv"]].to_string(float_format="{:.3f}".format))
    print(f"\nVERDICT: {summary['verdict'].iloc[0]}")
    print(f"Validation outputs -> {out_dir}/grid.parquet, summary.parquet")
    return {"grid": grid, "summary": summary}


if __name__ == "__main__":
    run_cta_k()
