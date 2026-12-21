"""Standardize Barchart raw contracts to fixed outright / oi / volume (IMP-012).

Input : data/barchart/tickers/<ticker>/px/fixed/raw.parquet   (fetchers/prices/load_barchart.py)
Output: data/barchart/tickers/<ticker>/px/fixed/{outright,oi,volume}.parquet  (STANDARD_COLUMNS)

Per valuedate: matkey = MMYYYY, mseries by month distance from the front contract. Only status == "final" rows.

Two Barchart-specific rules (config/barchart.yaml defaults):
- Curve start: the batches only hold contracts from first_contract on, so before
  that contract becomes the front month the true M1 is missing. Valuedates are
  kept from LTD(first) - (LTD(second) - LTD(first)) + start_buffer_days, where
  LTD = last date the contract appears in raw.
- mseries = calendar months from the front contract + 1, capped at max_mseries
  by pricing type (futures 18, monthly_avg_swap 12). A missing contract leaves a
  hole (no row) instead of shifting later contracts; such days are logged to
  logs/barchart_curve_gaps_<date>.csv.
No expiry calendar is needed here: a contract leaves the curve after its last
trade, so M1 rolls at expiry. Roll adjustment is done later by roll_adjust.

Price QC (per root, optional `qc:` block in config/barchart.yaml). Raw is never
changed: flagged closes are dropped from outright only (a hole, like a missing
contract); oi/volume keep the row. Dropped points -> logs/barchart_qc_<date>.csv.
- spike_ratio: R   -> drop a close if |log(p / median(2 prior, 2 next closes of
  the same contract))| > log(R). Catches x/100 ticks (J7H Dec-2016).
  Flat/identical marks (e.g. JFH 25-09-2026) are kept on purpose (owner decision).
"""

from datetime import date

import numpy as np
import pandas as pd
import yaml

from utils.paths import get_config_root, get_project_root, get_px_root
from utils.savers import save_formatted_parquet


SOURCE = "barchart"
STANDARD_COLUMNS = ["valuedate", "asof", "type", "matkey", "mseries", "value", "uom"]
MEASURES = {"outright": "close", "oi": "open_interest", "volume": "volume"}


def _load_config() -> dict:
    with (get_config_root() / "barchart.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)


def _curve_start(raw: pd.DataFrame, buffer_days: int) -> pd.Timestamp:
    """First valuedate on which the first downloaded contract is the front month."""
    ltd = (
        raw.groupby("contract")
        .agg(year=("year", "first"), month=("month", "first"), ltd=("date", "max"))
        .sort_values(["year", "month"])
    )
    first, second = ltd["ltd"].iloc[0], ltd["ltd"].iloc[1]
    return first - (second - first) + pd.Timedelta(days=buffer_days)


def _qc_flags(raw: pd.DataFrame, qc: dict) -> pd.DataFrame:
    """Return raw rows whose close fails a QC rule, with a `qc_rule` column."""
    data = raw.sort_values(["contract", "date"]).copy()
    close = pd.to_numeric(data["close"], errors="coerce").astype(float)
    by_contract = close.groupby(data["contract"])
    prev1, next1 = by_contract.shift(1), by_contract.shift(-1)
    flagged = []

    ratio = qc.get("spike_ratio")
    if ratio:
        neighbours = pd.concat(
            [by_contract.shift(2), prev1, next1, by_contract.shift(-2)], axis=1
        ).median(axis=1)
        valid = (close > 0) & (neighbours > 0)
        spike = valid & (np.log(close.where(valid) / neighbours.where(valid)).abs() > np.log(ratio))
        flagged.append(data[spike].assign(qc_rule=f"spike_ratio>{ratio}", qc_ref=neighbours[spike]))

    if not flagged:
        return data.iloc[0:0].assign(qc_rule=pd.Series(dtype=str), qc_ref=pd.Series(dtype=float))
    return pd.concat(flagged)


def _standardize(raw: pd.DataFrame, cap: int, asof: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Raw rows -> long frame with matkey/mseries per valuedate, plus gap report."""
    data = raw.sort_values(["date", "year", "month"]).drop_duplicates(["date", "contract"])

    # mseries = months from the front contract + 1 (not rank): a contract missing
    # mid-curve (e.g. truncated IWUX26) leaves a hole instead of shifting every
    # later contract one slot forward. Identical to rank when the curve is complete.
    month_index = data["year"] * 12 + data["month"]
    data["mseries"] = month_index - month_index.groupby(data["date"]).transform("min") + 1
    data = data[data["mseries"] <= cap].copy()
    data["matkey"] = data["month"].astype(str).str.zfill(2) + data["year"].astype(str)

    # QC: days with fewer than `cap` contracts (holes or short listing).
    qc = data.groupby("date").agg(n=("mseries", "size"))
    qc["missing_mseries"] = data.groupby("date")["mseries"].agg(
        lambda m: ",".join(str(i) for i in sorted(set(range(1, cap + 1)) - set(m)))
    )
    gaps = qc[qc["n"] < cap].reset_index()

    data["valuedate"] = data["date"].dt.strftime("%d-%m-%Y")
    data["asof"] = asof
    data["type"] = "outright"
    data = data.sort_values(["date", "mseries"], ascending=[False, True])
    return data.reset_index(drop=True), gaps


def run_stdize_barchart(roots: list[str] | None = None) -> pd.DataFrame:
    """Write fixed outright/oi/volume for each Barchart ticker; return a summary."""
    config = _load_config()
    defaults = config["defaults"]
    asof = date.today().strftime("%d-%m-%Y")
    roots = roots or list(config["roots"])

    summary, all_gaps, all_qc = [], [], []
    for bc_root in roots:
        cfg = config["roots"][bc_root]
        ticker = cfg["ticker"]
        fixed = get_px_root(ticker, SOURCE) / "fixed"

        raw = pd.read_parquet(fixed / "raw.parquet")
        raw = raw[raw["status"] == "final"].copy()
        raw["date"] = pd.to_datetime(raw["date"]).dt.normalize()

        start = _curve_start(raw, defaults["start_buffer_days"])
        cap = cfg.get("max_mseries") or defaults["max_mseries"][cfg["pricing"]]
        data, gaps = _standardize(raw[raw["date"] >= start], cap, asof)

        # Price QC: drop flagged closes from outright only (raw untouched).
        flags = _qc_flags(data, cfg.get("qc") or {})
        bad = pd.MultiIndex.from_frame(flags[["contract", "date"]])
        keep_px = ~pd.MultiIndex.from_frame(data[["contract", "date"]]).isin(bad)
        if not flags.empty:
            all_qc.append(flags[["date", "contract", "mseries", "close", "qc_ref", "qc_rule"]]
                          .assign(ticker=ticker))

        uoms = {"outright": cfg["price_uom"], **defaults["measure_uom"]}
        for measure, column in MEASURES.items():
            rows = data[keep_px] if measure == "outright" else data
            out = rows[["valuedate", "asof", "type", "matkey", "mseries"]].copy()
            values = pd.to_numeric(rows[column], errors="coerce")
            out["value"] = values.astype(float).round(4) if measure == "outright" else values.astype("Int64")
            out["uom"] = uoms[measure]
            save_formatted_parquet(out.reset_index(drop=True), fixed / f"{measure}.parquet", STANDARD_COLUMNS)

        if not gaps.empty:
            all_gaps.append(gaps.assign(ticker=ticker))
        row = {
            "ticker": ticker, "cap": cap, "start": start.date(),
            "end": data["date"].max().date(), "days": data["date"].nunique(),
            "rows": len(data), "gap_days": len(gaps), "qc_dropped": len(flags),
        }
        summary.append(row)
        print(f"{ticker:<10} M1-M{cap:<2} {row['start']}..{row['end']}  "
              f"{row['days']:>5,} days {row['rows']:>7,} rows  gap_days={row['gap_days']}  "
              f"qc_dropped={row['qc_dropped']}")

    logs = get_project_root() / "logs"
    if all_gaps:
        path = logs / f"barchart_curve_gaps_{date.today():%Y-%m-%d}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.concat(all_gaps).to_csv(path, index=False)
        print(f"Curve gaps written to {path}")
    if all_qc:
        path = logs / f"barchart_qc_{date.today():%Y-%m-%d}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.concat(all_qc).to_csv(path, index=False)
        print(f"QC drops written to {path}")

    return pd.DataFrame(summary)


if __name__ == "__main__":
    run_stdize_barchart()
