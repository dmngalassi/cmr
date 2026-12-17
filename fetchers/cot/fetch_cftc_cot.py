"""CFTC Commitments of Traders (Disaggregated, Futures Only) for CL (NYMEX + ICE), HO, RB.

Source: public Socrata API (config/cot.yaml -> cftc.url), no key needed.
Positions are as of Tuesday close; the report is released on Friday.

Outputs:
    data/cot/cftc/raw.parquet         API rows as received (all columns, strings) + fetched_at.
                                      APPEND-ONLY: rows already stored are never rewritten.
                                      Re-sent weeks with different numbers are logged, not applied.
    data/cot/cftc/disagg_fut.parquet  clean long table, rebuilt from raw on every run:
        valuedate · release_date · asof · ticker · exchange · cftc_code · name · value · uom
    exchange = NYMEX | ICE | TOTAL. Every week has a row for each configured exchange (0 if that
    exchange did not report) and TOTAL = sum over exchanges (HO/RB: TOTAL = NYMEX). Use TOTAL.

Names per (week, ticker), 20 in total:
    oi, mm_net_pct_oi
    {pm, nr}_{long, short, net}
    {sd, mm, or}_{long, short, spread, net}
    net = long - short (spread excluded: same trader long and short in different months).

Run from the repo root:
    python -m runners.run_models            (cot is in MODELS_TO_RUN)
or  python -m fetchers.cot.fetch_cftc_cot
"""

import re
from datetime import datetime

import pandas as pd
import requests
import yaml

from utils.paths import get_config_root, get_data_root
from utils.savers import save_formatted_parquet, save_raw_parquet


DATE_FORMAT = "%d-%m-%Y"
DATE_FIELD = "report_date_as_yyyy_mm_dd"
CODE_FIELD = "cftc_contract_market_code"
NAME_FIELD = "market_and_exchange_names"

# Our short name -> API field, AFTER normalisation (see _normalise): the API spells a few
# fields with a double underscore and/or a trailing "_all" (e.g. "swap__positions_short_all").
FIELD_MAP = {
    "oi": "open_interest",
    "pm_long": "prod_merc_positions_long",
    "pm_short": "prod_merc_positions_short",
    "sd_long": "swap_positions_long",
    "sd_short": "swap_positions_short",
    "sd_spread": "swap_positions_spread",
    "mm_long": "m_money_positions_long",
    "mm_short": "m_money_positions_short",
    "mm_spread": "m_money_positions_spread",
    "or_long": "other_rept_positions_long",
    "or_short": "other_rept_positions_short",
    "or_spread": "other_rept_positions_spread",
    "nr_long": "nonrept_positions_long",
    "nr_short": "nonrept_positions_short",
}

NAME_ORDER = [
    "oi",
    "pm_long", "pm_short", "pm_net",
    "sd_long", "sd_short", "sd_spread", "sd_net",
    "mm_long", "mm_short", "mm_spread", "mm_net", "mm_net_pct_oi",
    "or_long", "or_short", "or_spread", "or_net",
    "nr_long", "nr_short", "nr_net",
]

CLEAN_COLUMNS = [
    "valuedate", "release_date", "asof", "ticker", "exchange", "cftc_code", "name", "value", "uom",
]
POSITION_NAMES = list(FIELD_MAP)          # raw counts, summable across exchanges


# --------------------------------------------------------------------------- config / paths

def load_cot_config() -> dict:
    with (get_config_root() / "cot.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)["cftc"]


def cot_dir():
    return get_data_root() / "cot" / "cftc"


# --------------------------------------------------------------------------- fetch

def fetch_cftc(cfg: dict, codes: list[str], since: str) -> pd.DataFrame:
    """All API columns for the given codes from `since` (YYYY-MM-DD), paged, as strings."""
    code_list = ",".join(f"'{code}'" for code in codes)
    where = f"{CODE_FIELD} in ({code_list}) AND {DATE_FIELD} >= '{since}T00:00:00'"
    rows, offset = [], 0
    while True:
        params = {
            "$where": where,
            "$order": f"{DATE_FIELD}, {CODE_FIELD}",
            "$limit": cfg["page_size"],
            "$offset": offset,
        }
        response = requests.get(cfg["url"], params=params, timeout=60)
        response.raise_for_status()
        page = response.json()
        rows.extend(page)
        print(f"  CFTC API: {len(page):,} rows (offset {offset:,})")
        if len(page) < cfg["page_size"]:
            break
        offset += cfg["page_size"]
    data = pd.DataFrame(rows).astype("string")
    if not data.empty:
        data["fetched_at"] = datetime.now().strftime("%d-%m-%Y %H:%M:%S")
    return data


def _key(df: pd.DataFrame) -> pd.Series:
    return df[DATE_FIELD].str[:10] + "|" + df[CODE_FIELD].str.strip()


def append_raw(new: pd.DataFrame, path, fields: dict[str, str]) -> pd.DataFrame:
    """Append unseen (report date, code) rows. Existing rows are never rewritten.

    Returns the full raw table. Prints how many re-sent rows differ on the mapped fields.
    """
    if not path.exists():
        save_raw_parquet(new.reset_index(drop=True), path)
        print(f"  raw: created with {len(new):,} rows -> {path}")
        return new

    existing = pd.read_parquet(path).astype("string")
    old_keys = set(_key(existing))
    is_new = ~_key(new).isin(old_keys)

    # Revision log: overlapping weeks whose mapped numbers changed.
    overlap = new[~is_new]
    if not overlap.empty:
        api_cols = list(fields.values())
        old = existing.set_index(_key(existing))[api_cols]
        sent = overlap.set_index(_key(overlap))[api_cols]
        changed = (old.loc[sent.index] != sent).any(axis=1)
        if changed.any():
            print(f"  raw: {int(changed.sum())} re-sent rows differ from stored (NOT applied): "
                  f"{sorted(changed[changed].index)[:5]}")

    added = new[is_new]
    if added.empty:
        print("  raw: no new weeks")
        return existing
    combined = pd.concat([existing, added], ignore_index=True)
    save_raw_parquet(combined, path)
    print(f"  raw: +{len(added):,} rows ({len(combined):,} total) -> {path}")
    return combined


# --------------------------------------------------------------------------- clean

def _normalise(column: str) -> str:
    column = re.sub(r"_+", "_", column)
    return column[:-4] if column.endswith("_all") else column


def resolve_fields(columns) -> dict[str, str]:
    """Our short name -> actual API column. Fails loudly listing candidates if one is missing."""
    by_norm = {}
    for column in columns:
        by_norm.setdefault(_normalise(column), column)
    fields, missing = {}, []
    for short, target in FIELD_MAP.items():
        if target in by_norm:
            fields[short] = by_norm[target]
        else:
            missing.append(short)
    if missing:
        hints = sorted(c for c in columns if "position" in c or "interest" in c)[:40]
        raise KeyError(f"API fields not found for {missing}. Columns with 'position': {hints}")
    return fields


def code_map(contracts: dict) -> dict[str, tuple[str, str]]:
    """CFTC code -> (ticker, exchange)."""
    return {
        str(code): (ticker, exchange)
        for ticker, exchanges in contracts.items()
        for exchange, code in exchanges.items()
    }


def _complete_and_total(data: pd.DataFrame, contracts: dict) -> pd.DataFrame:
    """Same structure every week: one row per (ticker, exchange) + a TOTAL row.

    A configured exchange missing in a week (e.g. ICE WTI before it entered the report) is
    written with 0 for every count. TOTAL = sum of raw counts over the ticker's exchanges.
    """
    out = []
    for ticker, exchanges in contracts.items():
        part = data[data["ticker"] == ticker]
        if part.empty:
            continue
        grid = pd.MultiIndex.from_product(
            [sorted(part["_date"].unique()), list(exchanges)], names=["_date", "exchange"]
        )
        full = part.set_index(["_date", "exchange"])[POSITION_NAMES].reindex(grid, fill_value=0.0)
        full = full.reset_index()
        full["ticker"] = ticker
        full["cftc_code"] = full["exchange"].map({e: str(c) for e, c in exchanges.items()})
        total = full.groupby("_date", as_index=False)[POSITION_NAMES].sum()
        total["ticker"] = ticker
        total["exchange"] = "TOTAL"
        total["cftc_code"] = "+".join(str(code) for code in exchanges.values())
        out += [full, total]
    return pd.concat(out, ignore_index=True)


def build_clean(raw: pd.DataFrame, cfg: dict, fields: dict[str, str]) -> pd.DataFrame:
    codes = code_map(cfg["contracts"])
    data = raw[[DATE_FIELD, CODE_FIELD] + list(fields.values())].copy()
    data = data.rename(columns={api: short for short, api in fields.items()})
    data["cftc_code"] = data[CODE_FIELD].str.strip()
    data = data[data["cftc_code"].isin(codes)]
    data["ticker"] = data["cftc_code"].map(lambda code: codes[code][0])
    data["exchange"] = data["cftc_code"].map(lambda code: codes[code][1])
    data["_date"] = pd.to_datetime(data[DATE_FIELD].str[:10], format="%Y-%m-%d")
    data = data.drop_duplicates(subset=["_date", "cftc_code"], keep="first")   # first stored wins

    for short in fields:
        data[short] = pd.to_numeric(data[short], errors="raise").astype(float)
    data = _complete_and_total(data[["_date", "ticker", "exchange"] + POSITION_NAMES], cfg["contracts"])
    for side in ["pm", "sd", "mm", "or", "nr"]:
        data[f"{side}_net"] = data[f"{side}_long"] - data[f"{side}_short"]
    data["mm_net_pct_oi"] = (100.0 * data["mm_net"] / data["oi"].where(data["oi"] != 0)).fillna(0.0)

    long_df = data.melt(
        id_vars=["_date", "ticker", "exchange", "cftc_code"], value_vars=NAME_ORDER,
        var_name="name", value_name="value",
    )
    long_df["valuedate"] = long_df["_date"].dt.strftime(DATE_FORMAT)
    # Standard release: Friday after the Tuesday as-of date (holiday delays not modelled).
    long_df["release_date"] = (long_df["_date"] + pd.Timedelta(days=3)).dt.strftime(DATE_FORMAT)
    long_df["asof"] = pd.Timestamp.today().strftime(DATE_FORMAT)
    long_df["uom"] = "contracts"
    long_df.loc[long_df["name"] == "mm_net_pct_oi", "uom"] = "%"

    long_df["_order"] = long_df["name"].map({name: i for i, name in enumerate(NAME_ORDER)})
    long_df["_exch"] = long_df["exchange"].map({"TOTAL": 0, "NYMEX": 1, "ICE": 2}).fillna(9)
    long_df = long_df.sort_values(
        ["_date", "ticker", "_exch", "_order"], ascending=[False, True, True, True]
    )
    return long_df[CLEAN_COLUMNS].reset_index(drop=True)


def check_oi_identity(clean: pd.DataFrame) -> pd.DataFrame:
    """Sum of all longs (incl. spreads) and of all shorts (incl. spreads) should equal OI."""
    wide = clean.pivot_table(index=["valuedate", "ticker", "exchange"], columns="name", values="value")
    spreads = wide["sd_spread"] + wide["mm_spread"] + wide["or_spread"]
    longs = wide[["pm_long", "sd_long", "mm_long", "or_long", "nr_long"]].sum(axis=1) + spreads
    shorts = wide[["pm_short", "sd_short", "mm_short", "or_short", "nr_short"]].sum(axis=1) + spreads
    diff = pd.DataFrame({"long_gap": longs - wide["oi"], "short_gap": shorts - wide["oi"]})
    return diff.abs().groupby(level=["ticker", "exchange"]).max()


# --------------------------------------------------------------------------- runner

def run_fetch_cftc_cot(source: str | None = None, tickers: list[str] | None = None) -> pd.DataFrame:
    """Fetch new COT weeks, append to raw, rebuild the clean table. Returns the clean table.

    source is unused (COT has one source). tickers limits the FETCH only; the clean table is
    always rebuilt for every ticker in config/cot.yaml from what raw holds.
    """
    cfg = load_cot_config()
    contracts = cfg["contracts"]
    if tickers is not None:
        contracts = {t: c for t, c in contracts.items() if t in tickers}
        if not contracts:
            raise KeyError(f"None of {tickers} in config/cot.yaml contracts {list(cfg['contracts'])}")
    codes = list(code_map(contracts))
    raw_path = cot_dir() / "raw.parquet"

    since = cfg["start_date"]
    if raw_path.exists():
        stored = pd.read_parquet(raw_path, columns=[DATE_FIELD, CODE_FIELD]).astype("string")
        stored = stored[stored[CODE_FIELD].str.strip().isin(codes)]
        if len(stored) and set(stored[CODE_FIELD].str.strip()) == set(codes):
            # Restart a few weeks before the last stored week (min over tickers: none skipped).
            last = pd.to_datetime(stored[DATE_FIELD].str[:10]).groupby(
                stored[CODE_FIELD].str.strip()).max().min()
            since = (last - pd.Timedelta(weeks=cfg["refetch_weeks"])).strftime("%Y-%m-%d")
    print(f"COT: fetching {list(contracts)} from {since}")

    new = fetch_cftc(cfg, codes, since)
    if new.empty and not raw_path.exists():
        raise ValueError("CFTC API returned no rows and no raw file exists: check codes / URL.")
    fields = resolve_fields(list(new.columns) if not new.empty else
                            list(pd.read_parquet(raw_path).columns))
    raw = append_raw(new, raw_path, fields) if not new.empty else pd.read_parquet(raw_path).astype("string")

    names = raw.drop_duplicates(CODE_FIELD)[[CODE_FIELD, NAME_FIELD]] if NAME_FIELD in raw.columns else None
    if names is not None:
        for _, row in names.iterrows():
            print(f"  {str(row[CODE_FIELD]).strip()}: {row[NAME_FIELD]}")

    clean = build_clean(raw, cfg, fields)
    clean_path = cot_dir() / "disagg_fut.parquet"
    save_formatted_parquet(clean, clean_path, CLEAN_COLUMNS)

    weeks = clean.groupby(["ticker", "exchange"])["valuedate"].agg(["nunique", "last", "first"])
    for (ticker, exchange), row in weeks.iterrows():
        print(f"  {ticker} {exchange}: {row['nunique']:,} weeks ({row['last']} -> {row['first']})")
    print("  OI identity check (max |gap| in contracts, should be ~0):")
    print(check_oi_identity(clean).to_string())
    print(f"  clean: {len(clean):,} rows -> {clean_path}")
    return clean


if __name__ == "__main__":
    run_fetch_cftc_cot()
