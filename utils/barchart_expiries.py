"""Build roll calendars for the Barchart tickers (IMP-012).
 
Output: config/expiry_barchart.yaml   {ticker: {matkey: "YYYY-MM-DD"}}  (GENERATED, do not edit)
        logs/barchart_expiry_qc_<date>.csv  (one row per contract: LTD vs Barchart's last print)
Use   : run_roll_adjust(source="barchart", expiries=load_barchart_expiries(), ...)
 
roll_adjust rolls each contract 3 weekdays (Mon-Fri, no holidays) before the
date it is given. Per root, config/barchart.yaml roll_rule decides that date:
 
  ltd         : the real last trade date (LTD), by priority
                1. official config/expiry.yaml (same ticker, same matkey)
                2. official config/expiry_official.csv (CME/ICE snapshot, live contracts)
                3. rule: utils.expiry_rules.rule_expiry_date(expiry_rule_code), which is
                   backtested forward vs 2. and back-propagated to history
  cl_calendar : CL's date for the same matkey (WTI trade-month diffs roll with CL)
  month_start : ROLL ANCHOR, not an expiry: 1st business day of the contract
                month + 3 weekdays, so roll_adjust's "minus 3 weekdays" lands
                exactly on the day the swap starts pricing. Example: Feb-27
                swap -> anchor Thu 04-02-2027 -> roll Mon 01-02-2027.
 
Barchart's last print ("observed") never sets a date any more: missing rows or a
bad Barchart roll would move the roll. It is only compared with the LTD (QC flags):
  ok          last print = LTD (swaps: up to SWAP_LATE_PRINT_BDAYS after, final settlement)
  truncated   last print before LTD: data missing at the end of the contract
  late_print  last print after LTD (+ tolerance): wrong contract mapping or late marks
  live        LTD after the end of the data
"""
 
from datetime import date
 
import numpy as np
import pandas as pd
import yaml
 
from utils.expiry_rules import (
    RULE_CALENDAR, _holidays, calendar_holidays, load_official_csv, rule_expiry_date,
)
from utils.paths import get_config_root, get_project_root, get_px_root
 
 
SOURCE = "barchart"
OUTPUT_NAME = "expiry_barchart.yaml"
ROLL_WEEKDAYS = 3            # must match calculators.roll_adjust.ROLL_BUSINESS_DAYS_BEFORE_LTD
SWAP_LATE_PRINT_BDAYS = 2    # swaps print the final settlement 1-2 bdays after the LTD
 
 
def _contracts(ticker: str) -> tuple[pd.DataFrame, pd.Timestamp]:
    """One row per contract in raw: matkey, observed last date; plus the data end."""
    raw = pd.read_parquet(get_px_root(ticker, SOURCE) / "fixed" / "raw.parquet",
                          columns=["month", "year", "date", "status"])
    raw = raw[raw["status"] == "final"]
    raw["matkey"] = raw["month"].astype(int).astype(str).str.zfill(2) + raw["year"].astype(int).astype(str)
    out = raw.groupby("matkey")["date"].max().rename("observed").reset_index()
    out["observed"] = pd.to_datetime(out["observed"]).dt.normalize()
    return out, pd.to_datetime(raw["date"]).max().normalize()
 
 
def _exchange_calendar(cfg: dict) -> str:
    """Days Barchart prints on: ICE/IFAD -> ENG, CME/NYMEX -> NYSE."""
    return "ENG" if cfg["exchange"] in ("ICE", "IFAD") else "NYSE"
 
 
def _ltd_table(bc_root: str, cfg: dict, official_yaml: dict, official_csv: pd.DataFrame) -> pd.DataFrame:
    """Per contract: rule LTD, official LTD (if any), chosen LTD, observed, QC flag."""
    contracts, data_end = _contracts(cfg["ticker"])
    rule = cfg["expiry_rule_code"]
    yaml_dates = {str(k).zfill(6): pd.Timestamp(v).normalize() for k, v in (official_yaml or {}).items()}
    csv_dates = dict(official_csv.loc[official_csv["bc_root"] == bc_root, ["matkey", "official"]].values)
 
    qc = contracts.assign(ticker=cfg["ticker"], bc_root=bc_root, rule_code=rule)
    qc["rule"] = qc["matkey"].map(lambda m: rule_expiry_date(rule, m))
    qc["official"] = qc["matkey"].map(lambda m: yaml_dates.get(m, csv_dates.get(m, pd.NaT)))
    qc["ltd"] = qc["official"].fillna(qc["rule"])
    qc["ltd_source"] = np.where(qc["official"].notna(), "official", "rule")
 
    hols = calendar_holidays(_exchange_calendar(cfg))
    qc["diff_bd"] = [int(np.busday_count(l.date(), o.date(), holidays=hols)) if o >= l
                     else -int(np.busday_count(o.date(), l.date(), holidays=hols))
                     for l, o in zip(qc["ltd"], qc["observed"])]
    late_ok = SWAP_LATE_PRINT_BDAYS if cfg.get("pricing") == "monthly_avg_swap" else 0
    qc["flag"] = np.select(
        [qc["official"].notna() & (qc["official"] != qc["rule"]),
         qc["ltd"] >= data_end, qc["diff_bd"] < 0, qc["diff_bd"] > late_ok],
        ["rule_vs_official", "live", "truncated", "late_print"], default="ok")
    return qc
 
 
def _month_start_calendar(matkeys) -> dict:
    """Roll anchor per matkey: 1st bday of the contract month + ROLL_WEEKDAYS weekdays."""
    out = {}
    for matkey in matkeys:
        first = np.datetime64(f"{matkey[2:]}-{matkey[:2]}-01", "D")
        first_bday = np.busday_offset(first, 0, roll="forward", holidays=_holidays())
        out[matkey] = pd.Timestamp(np.busday_offset(first_bday, ROLL_WEEKDAYS))   # plain weekdays, like roll_adjust
    return out
 
 
def run_build_barchart_expiries() -> dict:
    """Write config/expiry_barchart.yaml and a QC csv; return the calendars."""
    with (get_config_root() / "barchart.yaml").open(encoding="utf-8") as file:
        roots = yaml.safe_load(file)["roots"]
    with (get_config_root() / "expiry.yaml").open(encoding="utf-8") as file:
        official_yaml = yaml.safe_load(file)
    official_csv = load_official_csv()
 
    calendars, qcs = {}, []
    ordered = sorted(roots.items(), key=lambda kv: {"ltd": 0, "cl_calendar": 1, "month_start": 2}[kv[1]["roll_rule"]])
    for bc_root, cfg in ordered:
        ticker, roll_rule = cfg["ticker"], cfg["roll_rule"]
        qc = _ltd_table(bc_root, cfg, official_yaml.get(ticker), official_csv)
        if roll_rule == "ltd":
            calendar = dict(zip(qc["matkey"], qc["ltd"]))
        elif roll_rule == "cl_calendar":
            missing = sorted(set(qc["matkey"]) - set(calendars["CL"]))
            if missing:
                raise ValueError(f"{ticker}: CL calendar has no date for {missing[:5]}")
            calendar = {m: calendars["CL"][m] for m in qc["matkey"]}
        elif roll_rule == "month_start":
            calendar = _month_start_calendar(qc["matkey"])
        else:
            raise ValueError(f"{bc_root}: unknown roll_rule '{roll_rule}'")
        qc["roll_date"] = qc["matkey"].map(calendar)
        calendars[ticker] = calendar
        qcs.append(qc)
 
        flags = qc["flag"].value_counts().to_dict()
        print(f"{ticker:<10} {roll_rule:<12} {len(calendar):>4} contracts | rule {cfg['expiry_rule_code']:<20} | {flags}")
 
    header = (
        "# GENERATED by utils/barchart_expiries.py - do not edit by hand.\n"
        "# Dates roll_adjust rolls 3 weekdays before. ltd roots: real LTD (official > rule);\n"
        "# cl_calendar: CL's LTD; month_start: roll anchor (1st bday of month + 3 weekdays).\n"
    )
    payload = {t: {m: d.strftime("%Y-%m-%d") for m, d in sorted(c.items(), key=lambda kv: kv[1])}
               for t, c in calendars.items()}
    path = get_config_root() / OUTPUT_NAME
    path.write_text(header + yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
 
    cols = ["bc_root", "ticker", "matkey", "rule_code", "rule", "official", "ltd", "ltd_source",
            "observed", "diff_bd", "flag", "roll_date"]
    qc_path = get_project_root() / "logs" / f"barchart_expiry_qc_{date.today():%Y-%m-%d}.csv"
    qc_path.parent.mkdir(parents=True, exist_ok=True)
    pd.concat(qcs, ignore_index=True)[cols].to_csv(qc_path, index=False)
    print(f"Saved {path} and {qc_path}")
    return calendars
 
 
def load_barchart_expiries() -> dict:
    """Read config/expiry_barchart.yaml in roll_adjust's expiries= format."""
    with (get_config_root() / OUTPUT_NAME).open(encoding="utf-8") as file:
        return yaml.safe_load(file)
 
 
if __name__ == "__main__":
    run_build_barchart_expiries()
 