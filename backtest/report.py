"""Backtest report: metrics per param_set and group, IS only by default.

Reads  data/sst/<source>/<T>/<strategy>/<param_set>/{pnl,trades}/<dataset>.parquet
Writes data/sst/<source>/_reports/<strategy>/<param_set>/report.parquet

OOS guard (STRATEGIES.md, IS/OOS discipline): OOS rows are computed only with
reveal_oos=True for ONE named param_set; that writes oos_revealed.yaml in
each ticker folder of the set, which freezes its params from then on.
"""

from datetime import date

import numpy as np
import pandas as pd
import yaml

from backtest.io import (
    DATE_FORMAT,
    load_strategies_config,
    report_dir,
    resolve_params,
    save_table,
    sst_dir,
)


SEASONS = {12: "Winter", 1: "Winter", 2: "Winter", 3: "Spring", 4: "Spring", 5: "Spring",
           6: "Summer", 7: "Summer", 8: "Summer", 9: "Autumn", 10: "Autumn", 11: "Autumn"}

DEFAULT_GROUP_BY = ["ticker", "dataset", "mseries", "sample"]
ALLOWED_GROUP_BY = {"ticker", "dataset", "mseries", "sample", "year", "season", "matkey"}

METRIC_COLUMNS = [
    "net_pnl",
    "sharpe",          # daily net PnL, all days (flat = 0), x sqrt(252)
    "max_dd",
    "pct_in_mkt",
    "n_trades",
    "hit_rate",
    "avg_trade",
    "avg_days_held",
    "avg_risk_usd",    # mean entry_var x lots x contract_size (1-day VaR taken)
    "net_R",           # net_pnl / avg_risk_usd: PnL in units of risk taken
    "pct_capped",      # share of trades where max_lots bound
    "cost_pct_var",    # mean trade cost / trade risk (entry_var x lots x size), rolls included
]


def _load_run(source, ticker, strategy, param_set, dataset):
    folder = sst_dir(source, ticker, strategy, param_set)
    pnl_path = folder / "pnl" / f"{dataset}.parquet"
    if not pnl_path.exists():
        return None, None
    pnl = pd.read_parquet(pnl_path)
    pnl["_date"] = pd.to_datetime(pnl["valuedate"], format=DATE_FORMAT)
    trades_path = folder / "trades" / f"{dataset}.parquet"
    trades = pd.read_parquet(trades_path) if trades_path.exists() else pd.DataFrame()
    if not trades.empty:
        trades["_date"] = pd.to_datetime(trades["entry_date"], format=DATE_FORMAT)
    return pnl, trades


def _add_dims(df: pd.DataFrame) -> pd.DataFrame:
    df["year"] = df["_date"].dt.year
    df["season"] = df["matkey"].astype(str).str.zfill(6).str[:2].astype(int).map(SEASONS)
    return df


def _metrics(pnl: pd.DataFrame, trades: pd.DataFrame, size: float) -> dict:
    daily = pnl.sort_values("_date")["net_pnl"]
    std = daily.std(ddof=1)
    cum = daily.cumsum()
    out = {
        "net_pnl": round(daily.sum(), 0),
        "sharpe": round(daily.mean() / std * np.sqrt(252), 2) if std and std > 0 else np.nan,
        "max_dd": round((cum - cum.cummax()).min(), 0) if len(cum) else np.nan,
        "pct_in_mkt": round((pnl["lots"] != 0).mean(), 3),
        "n_trades": len(trades),
    }
    if len(trades):
        risk = trades["entry_var"] * trades["lots"] * size
        avg_risk = risk.mean()
        out.update({
            "hit_rate": round((trades["net_pnl"] > 0).mean(), 3),
            "avg_trade": round(trades["net_pnl"].mean(), 0),
            "avg_days_held": round(trades["days_held"].mean(), 1),
            "avg_risk_usd": round(avg_risk, 0),
            "net_R": round(out["net_pnl"] / avg_risk, 2) if avg_risk > 0 else np.nan,
            "pct_capped": round(trades["lots_capped"].mean(), 3) if "lots_capped" in trades else np.nan,
            "cost_pct_var": round((trades["cost"] / risk).mean(), 3),
        })
    else:
        out.update({k: np.nan for k in
                    ("hit_rate", "avg_trade", "avg_days_held", "avg_risk_usd", "net_R",
                     "pct_capped", "cost_pct_var")})
    return out


def _report_param_set(strategy, param_set, source, group_by, reveal_oos) -> pd.DataFrame:
    params = resolve_params(strategy, param_set)
    dataset = params["params"]["dataset"]
    rows = []

    for ticker in params["params"]["tickers"]:
        pnl, trades = _load_run(source, ticker, strategy, param_set, dataset)
        if pnl is None:
            print(f"{ticker} {param_set}: no pnl file, run the backtest first.")
            continue
        if not reveal_oos:
            pnl = pnl[pnl["sample"] == "IS"]
            trades = trades[trades["sample"] == "IS"] if not trades.empty else trades
        pnl = _add_dims(pnl)
        if not trades.empty:
            trades = _add_dims(trades)

        size = float(params["global"]["contract_size"][ticker])
        for key, group in pnl.groupby(group_by, dropna=False):
            key = key if isinstance(key, tuple) else (key,)
            selector = dict(zip(group_by, key))
            if trades.empty:
                group_trades = trades
            else:
                mask = np.ones(len(trades), dtype=bool)
                for column, value in selector.items():
                    mask &= (trades[column] == value).to_numpy()
                group_trades = trades[mask]
            rows.append({
                "strategy": strategy,
                "param_set": param_set,
                **selector,
                **_metrics(group, group_trades, size),
            })

        # ALL row per ticker/dataset/mseries when OOS is revealed.
        if reveal_oos:
            for mseries, group in pnl.groupby("mseries"):
                group_trades = trades[trades["mseries"] == mseries] if not trades.empty else trades
                rows.append({
                    "strategy": strategy, "param_set": param_set, "ticker": ticker,
                    "dataset": dataset, "mseries": mseries, "sample": "ALL",
                    **_metrics(group, group_trades, size),
                })

    report = pd.DataFrame(rows)
    if report.empty:
        return report
    report = report[["strategy", "param_set"] + [c for c in report.columns
                                                  if c not in ("strategy", "param_set")
                                                  and c not in METRIC_COLUMNS] + METRIC_COLUMNS]

    path = report_dir(source, strategy, param_set) / "report.parquet"
    report["mseries"] = report["mseries"].astype(int)
    saved = save_table(report, path, list(report.columns))
    print(f"{strategy}/{param_set}: {len(report)} rows -> {saved}")

    if reveal_oos:
        stamp = {"revealed_on": date.today().strftime(DATE_FORMAT), "params": params}
        for ticker in params["params"]["tickers"]:
            folder = sst_dir(source, ticker, strategy, param_set)
            if folder.exists():
                with (folder / "oos_revealed.yaml").open("w", encoding="utf-8") as file:
                    yaml.safe_dump(stamp, file, sort_keys=False)
        print(f"OOS revealed for {strategy}/{param_set}: params are now frozen.")
    return report


def run_report(
    strategy: str = "carry",
    param_set: str | None = None,
    source: str = "live",
    group_by: list[str] | None = None,
    reveal_oos: bool = False,
) -> pd.DataFrame:
    """Build reports for one param_set (or all sets of the strategy if None).

    group_by: any of ticker, dataset, mseries, sample, year, season, matkey
    (default ticker/dataset/mseries/sample). season = delivery month of the
    contract held (matkey). reveal_oos needs a single named param_set.
    """
    group_by = group_by or DEFAULT_GROUP_BY
    unknown = set(group_by) - ALLOWED_GROUP_BY
    if unknown:
        raise ValueError(f"Unsupported group_by {sorted(unknown)}; use {sorted(ALLOWED_GROUP_BY)}.")
    for required in ("ticker", "dataset", "mseries", "sample"):
        if required not in group_by:
            group_by = [required] + group_by
    group_by = list(dict.fromkeys(group_by))

    if reveal_oos and param_set is None:
        raise ValueError("reveal_oos=True needs one named param_set (it freezes that set).")

    if param_set is None:
        param_sets = list(load_strategies_config()["strategies"][strategy]["param_sets"])
    else:
        param_sets = [param_set]

    reports = [
        _report_param_set(strategy, name, source, group_by, reveal_oos)
        for name in param_sets
    ]
    combined = pd.concat([r for r in reports if not r.empty], ignore_index=True)
    if combined.empty:
        print("No results to report.")
        return combined

    # Console: side-by-side IS comparison.
    is_rows = combined[combined["sample"] == "IS"]
    if group_by == ["ticker", "dataset", "mseries", "sample"]:
        with pd.option_context("display.width", 200, "display.max_columns", 30):
            print("\nIS Sharpe by param_set x ticker")
            print(is_rows.pivot_table(index="param_set", columns="ticker", values="sharpe").round(2))
            print("\nIS net_R (PnL in units of risk) by param_set x ticker")
            print(is_rows.pivot_table(index="param_set", columns="ticker", values="net_R").round(1))
    return combined


if __name__ == "__main__":
    run_report()
