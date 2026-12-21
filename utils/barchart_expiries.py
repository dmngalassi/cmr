"""Build roll calendars for the Barchart tickers (IMP-012).

Output: config/expiry_barchart.yaml   {ticker: {matkey: "YYYY-MM-DD"}}  (GENERATED, do not edit)
        logs/barchart_expiry_qc_<date>.csv  (observed vs rule, per contract)
Use   : run_roll_adjust(source="barchart", expiries=load_barchart_expiries(), ...)

roll_adjust rolls each contract 3 weekdays (Mon-Fri, no holidays) before the
date it is given. Per root, config/barchart.yaml roll_rule decides that date:

  ltd         : the real last trade date, by priority
                1. official config/expiry.yaml (same ticker, same matkey)
                2. observed: last date in Barchart raw, if the rule says the
                   contract has already expired by the end of the data
                3. rule: utils.expiry_rules.rule_expiry_date(expiry_rule_code)
  cl_calendar : CL's date for the same matkey (WTI trade-month diffs roll with CL)
  month_start : ROLL ANCHOR, not an expiry: 1st business day of the contract
                month + 3 weekdays, so roll_adjust's "minus 3 weekdays" lands
                exactly on the day the swap starts pricing. Example: Feb-27
                swap -> anchor Thu 04-02-2027 -> roll Mon 01-02-2027.
"""

from datetime import date

import numpy as np
import pandas as pd
import yaml

from utils.expiry_rules import _holidays, rule_expiry_date
from utils.paths import get_config_root, get_project_root, get_px_root


SOURCE = "barchart"
OUTPUT_NAME = "expiry_barchart.yaml"
ROLL_WEEKDAYS = 3          # must match calculators.roll_adjust.ROLL_BUSINESS_DAYS_BEFORE_LTD
QC_TOLERANCE_DAYS = 3      # observed vs rule differences above this are flagged


def _contracts(ticker: str) -> pd.DataFrame:
    """One row per contract in raw: matkey, observed last date."""
    raw = pd.read_parquet(get_px_root(ticker, SOURCE) / "fixed" / "raw.parquet",
                          columns=["month", "year", "date", "status"])
    raw = raw[raw["status"] == "final"]
    raw["matkey"] = raw["month"].astype(int).astype(str).str.zfill(2) + raw["year"].astype(int).astype(str)
    out = raw.groupby("matkey")["date"].max().rename("observed").reset_index()
    out["observed"] = pd.to_datetime(out["observed"]).dt.normalize()
    return out, pd.to_datetime(raw["date"]).max().normalize()


def _ltd_calendar(ticker: str, rule: str, official: dict) -> tuple[dict, pd.DataFrame]:
    contracts, data_end = _contracts(ticker)
    official = {str(k).zfill(6): pd.Timestamp(v).normalize() for k, v in (official or {}).items()}
    rows = []
    for matkey, observed in zip(contracts["matkey"], contracts["observed"]):
        rule_date = rule_expiry_date(rule, matkey)
        if matkey in official:
            chosen, source = official[matkey], "official"
        elif rule_date < data_end:
            chosen, source = observed, "observed"
        else:
            chosen, source = rule_date, "rule"
        rows.append({"ticker": ticker, "matkey": matkey, "date": chosen, "source": source,
                     "observed": observed if rule_date < data_end else pd.NaT, "rule": rule_date})
    qc = pd.DataFrame(rows)
    qc["diff_days"] = (qc["observed"] - qc["rule"]).dt.days
    return dict(zip(qc["matkey"], qc["date"])), qc


def _month_start_calendar(ticker: str) -> tuple[dict, pd.DataFrame]:
    contracts, _ = _contracts(ticker)
    rows = []
    for matkey in contracts["matkey"]:
        first = np.datetime64(f"{matkey[2:]}-{matkey[:2]}-01", "D")
        first_bday = np.busday_offset(first, 0, roll="forward", holidays=_holidays())
        anchor = pd.Timestamp(np.busday_offset(first_bday, ROLL_WEEKDAYS))   # plain weekdays, like roll_adjust
        rows.append({"ticker": ticker, "matkey": matkey, "date": anchor, "source": "month_start",
                     "roll_on": pd.Timestamp(first_bday)})
    qc = pd.DataFrame(rows)
    return dict(zip(qc["matkey"], qc["date"])), qc


def run_build_barchart_expiries() -> dict:
    """Write config/expiry_barchart.yaml and a QC csv; return the calendars."""
    with (get_config_root() / "barchart.yaml").open(encoding="utf-8") as file:
        roots = yaml.safe_load(file)["roots"]
    with (get_config_root() / "expiry.yaml").open(encoding="utf-8") as file:
        official = yaml.safe_load(file)

    calendars, qcs = {}, []
    ordered = sorted(roots.items(), key=lambda kv: {"ltd": 0, "cl_calendar": 1, "month_start": 2}[kv[1]["roll_rule"]])
    for bc_root, cfg in ordered:
        ticker, roll_rule = cfg["ticker"], cfg["roll_rule"]
        if roll_rule == "ltd":
            calendar, qc = _ltd_calendar(ticker, cfg["expiry_rule_code"], official.get(ticker))
        elif roll_rule == "cl_calendar":
            contracts, _ = _contracts(ticker)
            missing = sorted(set(contracts["matkey"]) - set(calendars["CL"]))
            if missing:
                raise ValueError(f"{ticker}: CL calendar has no date for {missing[:5]}")
            calendar = {m: calendars["CL"][m] for m in contracts["matkey"]}
            qc = pd.DataFrame({"ticker": ticker, "matkey": list(calendar), "date": list(calendar.values()),
                               "source": "cl_calendar"})
        elif roll_rule == "month_start":
            calendar, qc = _month_start_calendar(ticker)
        else:
            raise ValueError(f"{bc_root}: unknown roll_rule '{roll_rule}'")
        calendars[ticker] = calendar
        qcs.append(qc)

        if roll_rule == "ltd":
            checked = qc.dropna(subset=["diff_days"])
            hits = (checked["diff_days"].abs() <= QC_TOLERANCE_DAYS).sum()
            print(f"{ticker:<10} {roll_rule:<12} {len(calendar):>4} contracts | "
                  f"sources {qc['source'].value_counts().to_dict()} | "
                  f"rule vs observed within {QC_TOLERANCE_DAYS}d: {hits}/{len(checked)}")
        else:
            print(f"{ticker:<10} {roll_rule:<12} {len(calendar):>4} contracts")

    header = (
        "# GENERATED by utils/barchart_expiries.py - do not edit by hand.\n"
        "# Dates roll_adjust rolls 3 weekdays before. ltd roots: real LTD;\n"
        "# cl_calendar: CL's LTD; month_start: roll anchor (1st bday of month + 3 weekdays).\n"
    )
    payload = {t: {m: d.strftime("%Y-%m-%d") for m, d in sorted(c.items(), key=lambda kv: kv[1])}
               for t, c in calendars.items()}
    path = get_config_root() / OUTPUT_NAME
    path.write_text(header + yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")

    qc_path = get_project_root() / "logs" / f"barchart_expiry_qc_{date.today():%Y-%m-%d}.csv"
    qc_path.parent.mkdir(parents=True, exist_ok=True)
    pd.concat(qcs, ignore_index=True).to_csv(qc_path, index=False)
    print(f"Saved {path} and {qc_path}")
    return calendars


def load_barchart_expiries() -> dict:
    """Read config/expiry_barchart.yaml in roll_adjust's expiries= format."""
    with (get_config_root() / OUTPUT_NAME).open(encoding="utf-8") as file:
        return yaml.safe_load(file)


if __name__ == "__main__":
    run_build_barchart_expiries()
