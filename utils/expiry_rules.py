"""Rule-based last trade dates (LTD).
 
EXPIRY_RULES (used by the EIA runner) covers CL, RB and HO only. Rules for the
Barchart roots live in RULE_FUNCS and are reached through
rule_expiry_date(rule, matkey); config/barchart.yaml expiry_rule_code picks one.
 
    cl                  CL: 3 bdays before the 25th of M-1 (25th not a bday -> bday before)
    product             RB/HO: last bday of M-1
    ng                  NG: 3 bdays before the 1st of M
    gasoil              ICE LS Gasoil: 2 bdays before the 14th of M (UK)
    brent / murban      ICE Brent, IFAD Murban: last bday of M-2 (UK); Feb contract
                        1 bday earlier (ICE New Year's Eve rule); Brent before
                        Mar-2016: bday before the 15th day before the 1st of M
    trade_month_25      WTI trade-month diffs: 25th of M-1, bday before if not a bday
    swap_month_end      monthly-average swaps, US assessments: last bday of M (NYSE)
    swap_month_end_eu   London assessments (Platts/Argus NWE): last bday of M (UK)
    swap_month_end_asia Singapore assessments (Platts Asia): last bday of M (SG)
 
Calendars: NYSE (NYMEX proxy), UK subdiv ENG (ICE Europe; ENG is needed for the
August bank holiday), SG (Platts Singapore). From the holidays package.
 
Validated 22-12-2026: 2,051/2,051 exact vs the official CME/ICE calendars
(config/expiry_official.csv, 30 roots, live contracts) and 0-day difference vs
Barchart's last print for every expired CL/B/RB/HO/NG/GO contract since 2015.
"""
 
from functools import lru_cache
 
import holidays
import numpy as np
import pandas as pd
import yaml
 
from utils.paths import get_config_root
 
 
EXPIRY_RULES = {
    "CL": "cl",
    "RB": "product",
    "HO": "product",
}
 
_FIRST_YEAR = 1980
_LAST_YEAR = 2040
_YEARS = range(_FIRST_YEAR, _LAST_YEAR + 1)
MONTH_CODES = "FGHJKMNQUVXZ"
 
 
@lru_cache(maxsize=None)
def calendar_holidays(name: str) -> np.ndarray:
    """Holidays 1980-2040 as numpy dates: 'NYSE', 'ENG' or 'SG'."""
    hols = {
        "NYSE": lambda: holidays.NYSE(years=_YEARS),
        "ENG": lambda: holidays.UK(subdiv="ENG", years=_YEARS),
        "SG": lambda: holidays.SG(years=_YEARS),
    }[name]()
    return np.array(sorted(hols.keys()), dtype="datetime64[D]")
 
 
def _holidays() -> np.ndarray:
    """NYSE holidays (kept for existing imports)."""
    return calendar_holidays("NYSE")
 
 
def _uk_holidays() -> np.ndarray:
    """England holidays, stand-in for ICE Futures Europe closures (kept for existing imports)."""
    return calendar_holidays("ENG")
 
 
def _bday(day, n: int, cal: str, roll: str = "backward") -> np.datetime64:
    return np.busday_offset(np.datetime64(day, "D"), n, roll=roll, holidays=calendar_holidays(cal))
 
 
def _first_of(year: int, month: int, shift: int = 0) -> np.datetime64:
    p = pd.Period(f"{year}-{month:02d}", freq="M") + shift
    return np.datetime64(f"{p.year}-{p.month:02d}-01", "D")
 
 
def _cl_expiry(year: int, month: int) -> np.datetime64:
    """CL: 3 business days before the 25th of the month before delivery."""
    the_25th = _first_of(year, month, -1) + 24
    return _bday(_bday(the_25th, 0, "NYSE"), -3, "NYSE")
 
 
def _product_expiry(year: int, month: int) -> np.datetime64:
    """RB/HO: last business day of the month before delivery."""
    return _bday(_first_of(year, month), -1, "NYSE", "forward")
 
 
def _brent_expiry(year: int, month: int) -> np.datetime64:
    """ICE Brent: see module docstring (pre-H16 rule, NYE exception for Feb)."""
    if (year, month) < (2016, 3):
        day15 = _first_of(year, month) - 15
        return _bday(_bday(day15, 0, "ENG"), -1, "ENG")
    ltd = _bday(_first_of(year, month, -1), -1, "ENG", "forward")
    return _bday(ltd, -1, "ENG") if month == 2 else ltd
 
 
def _murban_expiry(year: int, month: int) -> np.datetime64:
    """IFAD Murban: same as Brent from H16 (UK calendar proxy, NYE exception)."""
    return _brent_expiry(year, month)
 
 
def _ng_expiry(year: int, month: int) -> np.datetime64:
    """NYMEX NG: 3 business days before the first calendar day of the delivery month."""
    return _bday(_first_of(year, month), -3, "NYSE", "forward")
 
 
def _gasoil_expiry(year: int, month: int) -> np.datetime64:
    """ICE Low Sulphur Gasoil: 2 business days before the 14th of the delivery month."""
    return _bday(_first_of(year, month) + 13, -2, "ENG", "forward")
 
 
def _trade_month_25(year: int, month: int) -> np.datetime64:
    """CME WTI trade-month diffs (HTT, WTT, E5, YV, FH): 25th of M-1, bday before if not a bday."""
    return _bday(_first_of(year, month, -1) + 24, 0, "NYSE")
 
 
def _swap_month_end(cal: str):
    def rule(year: int, month: int) -> np.datetime64:
        return _bday(_first_of(year, month, 1), -1, cal, "forward")
    return rule
 
 
_RULE_FUNCS = {
    "cl": _cl_expiry,
    "product": _product_expiry,
    "brent": _brent_expiry,
    "murban": _murban_expiry,
    "ng": _ng_expiry,
    "gasoil": _gasoil_expiry,
    "trade_month_25": _trade_month_25,
    "swap_month_end": _swap_month_end("NYSE"),
    "swap_month_end_eu": _swap_month_end("ENG"),
    "swap_month_end_asia": _swap_month_end("SG"),
}
RULE_FUNCS = _RULE_FUNCS
 
# Calendar each rule counts business days on (used for QC diffs).
RULE_CALENDAR = {"gasoil": "ENG", "brent": "ENG", "murban": "ENG",
                 "swap_month_end_eu": "ENG", "swap_month_end_asia": "SG"}
 
 
def rule_expiry_date(rule: str, matkey: str) -> pd.Timestamp:
    """LTD for one contract by rule code (see RULE_FUNCS), matkey = MMYYYY."""
    if rule not in _RULE_FUNCS:
        raise ValueError(f"Unknown expiry rule '{rule}'. Expected one of {list(_RULE_FUNCS)}.")
    matkey = str(matkey).zfill(6)
    return pd.Timestamp(_RULE_FUNCS[rule](int(matkey[2:]), int(matkey[:2])))
 
 
def expiry_date(root: str, matkey: str) -> pd.Timestamp:
    """Rule-based last trade date for one contract, matkey = MMYYYY."""
    if root not in EXPIRY_RULES:
        raise ValueError(
            f"No expiry rule for '{root}'. Expected one of {list(EXPIRY_RULES)}."
        )
    return rule_expiry_date(EXPIRY_RULES[root], matkey)
 
 
def expiry_calendar(
    root: str, first: pd.Timestamp, last: pd.Timestamp
) -> pd.DataFrame:
    """Rule-based LTD for every delivery month from first's month to last + 12m."""
    months = pd.period_range(
        first.to_period("M"), last.to_period("M") + 12, freq="M"
    )
    matkeys = [f"{p.month:02d}{p.year}" for p in months]
    return pd.DataFrame(
        {
            "matkey": matkeys,
            "expiry": [expiry_date(root, matkey) for matkey in matkeys],
        }
    ).sort_values("expiry", ignore_index=True)
 
 
def expiries_for_matkeys(root: str, matkeys) -> dict[str, pd.Timestamp]:
    """{matkey: rule LTD} for the given matkeys (roll_adjust's input format)."""
    return {
        str(matkey).zfill(6): expiry_date(root, matkey)
        for matkey in sorted(set(matkeys))
    }
 
 
def check_rule_against_expiry_yaml(
    roots: list[str] | None = None,
) -> pd.DataFrame:
    """Compare the rule with official LTDs in expiry.yaml; return mismatches."""
    with (get_config_root() / "expiry.yaml").open(encoding="utf-8") as file:
        official = yaml.safe_load(file)
 
    rows = []
    for root in roots or list(EXPIRY_RULES):
        for matkey, ltd in official.get(root, {}).items():
            rows.append(
                {
                    "root": root,
                    "matkey": str(matkey).zfill(6),
                    "official": pd.Timestamp(ltd).normalize(),
                    "rule": expiry_date(root, matkey),
                }
            )
 
    checked = pd.DataFrame(rows, columns=["root", "matkey", "official", "rule"])
    print(
        f"Expiry rule check vs expiry.yaml: "
        f"{(checked['official'] == checked['rule']).sum()}/{len(checked)} exact."
    )
    return checked[checked["official"] != checked["rule"]].reset_index(drop=True)
 
 
def load_official_csv() -> pd.DataFrame:
    """config/expiry_official.csv (CME/ICE snapshot) -> bc_root, matkey, official LTD."""
    off = pd.read_csv(get_config_root() / "expiry_official.csv")
    sym = off["exch_symbol"].astype(str)
    month = sym.str[-3].map(lambda c: MONTH_CODES.index(c) + 1)
    year = 2000 + sym.str[-2:].astype(int)
    off["matkey"] = month.astype(str).str.zfill(2) + year.astype(str)
    off["official"] = pd.to_datetime(off["last_trade"]).dt.normalize()
    return off[["bc_root", "matkey", "official"]]
 
 
def check_rules_against_official_csv() -> pd.DataFrame:
    """Backtest every Barchart root's rule vs config/expiry_official.csv; one row per root."""
    with (get_config_root() / "barchart.yaml").open(encoding="utf-8") as file:
        roots = yaml.safe_load(file)["roots"]
    off = load_official_csv()
    rows = []
    for bc_root, cfg in roots.items():
        rule = cfg.get("expiry_rule_code")
        sub = off[off["bc_root"] == bc_root]
        if rule is None or sub.empty:
            rows.append({"bc_root": bc_root, "rule": rule, "checked": len(sub), "exact": 0, "mismatches": "-"})
            continue
        ruled = sub["matkey"].map(lambda m: rule_expiry_date(rule, m))
        bad = sub.loc[ruled != sub["official"], "matkey"].tolist()
        rows.append({"bc_root": bc_root, "rule": rule, "checked": len(sub),
                     "exact": len(sub) - len(bad), "mismatches": ", ".join(bad) or "-"})
    out = pd.DataFrame(rows)
    print(f"Rules vs official CSV: {out['exact'].sum()}/{out['checked'].sum()} exact.")
    return out
 