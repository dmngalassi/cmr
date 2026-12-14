"""Rule-based NYMEX last trade dates (LTD) for CL, RB and HO.

    CL    -> 3 business days before the 25th of the month before delivery
             (25th not a business day -> count from the business day before)
    RB/HO -> last business day of the month before delivery
Business day = Mon-Fri minus NYSE holidays (holidays package), used as a
stand-in for NYMEX closures.

Validated: 171/171 exact vs config/expiry.yaml (CL 12-2026..12-2032,
RB/HO 12-2026..12-2030) and against EIA/Yahoo front-month rolls 2015-2024.
Used for history where expiry.yaml has no dates (EIA backfill). The live
pipeline keeps using expiry.yaml.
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


@lru_cache(maxsize=1)
def _holidays() -> np.ndarray:
    """NYSE holidays 1980-2040 as numpy dates."""
    return np.array(
        sorted(holidays.NYSE(years=range(_FIRST_YEAR, _LAST_YEAR + 1)).keys()),
        dtype="datetime64[D]",
    )


def _cl_expiry(year: int, month: int) -> np.datetime64:
    """CL: 3 business days before the 25th of the month before delivery."""
    hols = _holidays()
    prev = pd.Period(f"{year}-{month:02d}", freq="M") - 1
    the_25th = np.datetime64(f"{prev.year}-{prev.month:02d}-25", "D")
    anchor = np.busday_offset(the_25th, 0, roll="backward", holidays=hols)
    return np.busday_offset(anchor, -3, holidays=hols)


def _product_expiry(year: int, month: int) -> np.datetime64:
    """RB/HO: last business day of the month before delivery."""
    first = np.datetime64(f"{year}-{month:02d}-01", "D")
    return np.busday_offset(first, -1, roll="forward", holidays=_holidays())


_RULE_FUNCS = {"cl": _cl_expiry, "product": _product_expiry}


def expiry_date(root: str, matkey: str) -> pd.Timestamp:
    """Rule-based last trade date for one contract, matkey = MMYYYY."""
    if root not in EXPIRY_RULES:
        raise ValueError(
            f"No expiry rule for '{root}'. Expected one of {list(EXPIRY_RULES)}."
        )
    matkey = str(matkey).zfill(6)
    month, year = int(matkey[:2]), int(matkey[2:])
    return pd.Timestamp(_RULE_FUNCS[EXPIRY_RULES[root]](year, month))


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
            rule_ltd = expiry_date(root, matkey)
            official_ltd = pd.Timestamp(ltd).normalize()
            rows.append(
                {
                    "root": root,
                    "matkey": str(matkey).zfill(6),
                    "official": official_ltd,
                    "rule": rule_ltd,
                }
            )

    checked = pd.DataFrame(rows, columns=["root", "matkey", "official", "rule"])
    print(
        f"Expiry rule check vs expiry.yaml: "
        f"{(checked['official'] == checked['rule']).sum()}/{len(checked)} exact."
    )
    return checked[checked["official"] != checked["rule"]].reset_index(drop=True)
