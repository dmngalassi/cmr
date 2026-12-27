"""Commitments of Traders (Disaggregated, Futures Only): CFTC for CL (NYMEX + ICE WTI), HO, RB,
plus ICE Futures Europe's own COT for Brent (B).

Sources (config/cot.yaml), no key needed:
    cftc  public Socrata API (cftc.url)
    ice   yearly CSVs published by ICE Futures Europe (ice.url_hist / ice.url_current), same
          disaggregated layout as the CFTC report (Prod_Merc, Swap, M_Money, Other_Rept, NonRept).
Positions are as of Tuesday close; the report is released on Friday. From 14-12-2026 the CFTC
report is semi-weekly (as of Monday -> released Wednesday, as of Wednesday -> released Friday):
both reports are kept; models pick one per week (models/cta_k.py load_cot_wide).

release_date (CFTC) = first match of (see cftc_release_map):
    1. config/cot_release_dates.csv   weeks published off schedule (holidays, shutdowns, ION 2023)
    2. api_created_at in raw          day the CFTC loaded the row (API system field :created_at)
    3. as-of + release_lag_days       normal weeks
release_date (ICE Brent) = Friday, unless a run after that Friday looked and the report was not there
    yet: then the day our daily run first got it (see ice_release_map, data/cot/ice/fetch_log.csv).

Outputs:
    data/cot/cftc/raw.parquet         CFTC API rows as received (all columns, strings) + fetched_at.
    data/cot/ice/raw.parquet          ICE CSV rows of the configured markets as received (all
                                      columns, strings) + fetched_at + source_url.
    data/cot/ice/fetch_log.csv        one line per successful ICE download: fetched_at, last as-of
                                      date in the file. Append-only.
        Both raws are APPEND-ONLY: rows already stored are never rewritten.
        Re-sent weeks with different numbers are logged, not applied.
    data/cot/cftc/disagg_fut.parquet  clean long table, rebuilt from BOTH raws on every run:
        valuedate · release_date · asof · ticker · exchange · cftc_code · name · value · uom
    exchange = NYMEX | ICE | TOTAL. Every week has a row for each configured exchange (0 if that
    exchange did not report) and TOTAL = sum over exchanges (HO/RB: TOTAL = NYMEX; B: TOTAL = ICE).
    Use TOTAL. (File name kept for models/cta_k.py; it now also holds the ICE Brent rows.)

Names per (week, ticker), 20 in total:
    oi, mm_net_pct_oi
    {pm, nr}_{long, short, net}
    {sd, mm, or}_{long, short, spread, net}
    net = long - short (spread excluded: same trader long and short in different months).

ICE fetch: years < the latest stored year are fetched once; the latest stored year and the
current year are re-fetched on every run. If ICE fails, a warning is printed and the clean table
is still written (CFTC + whatever ICE rows raw already holds).

Run from the repo root:
    python -m runners.run_models            (cot is in MODELS_TO_RUN)
or  python -m fetchers.cot.fetch_cftc_cot
"""

import io
import re
from datetime import date, datetime

import pandas as pd
import requests
import yaml

from utils.paths import get_config_root, get_data_root
from utils.savers import save_formatted_parquet, save_raw_parquet


DATE_FORMAT = "%d-%m-%Y"
DATE_FIELD = "report_date_as_yyyy_mm_dd"
CODE_FIELD = "cftc_contract_market_code"
NAME_FIELD = "market_and_exchange_names"
CREATED_API_FIELD = ":created_at"     # Socrata system field: only sent if asked for by name
CREATED_FIELD = "api_created_at"      # its name in our raw (NaN on rows stored before 27-12-2026)

# ICE CSV columns, compared lower-case (the file uses e.g. "As_of_Date_Form_MM/DD/YYYY").
ICE_DATE_FIELD = "as_of_date_form_mm/dd/yyyy"
ICE_NAME_FIELD = "market_and_exchange_names"
ICE_KIND_FIELD = "futonly_or_combined"
ICE_FUT_ONLY = "futonly"

# Our short name -> API field, AFTER normalisation (see _normalise): the API spells a few
# fields with a double underscore and/or a trailing "_all" (e.g. "swap__positions_short_all").
# The ICE CSV uses the same names in mixed case (e.g. "M_Money_Positions_Long_All").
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

def _load_cot_yaml() -> dict:
    with (get_config_root() / "cot.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)


def load_cot_config() -> dict:
    return _load_cot_yaml()["cftc"]


def load_ice_config() -> dict | None:
    """The ice: block of config/cot.yaml, or None if absent."""
    return _load_cot_yaml().get("ice")


def cot_dir():
    return get_data_root() / "cot" / "cftc"


def ice_dir():
    return get_data_root() / "cot" / "ice"


# --------------------------------------------------------------------------- fetch (CFTC)

def fetch_cftc(cfg: dict, codes: list[str], since: str) -> pd.DataFrame:
    """All API columns for the given codes from `since` (YYYY-MM-DD), paged, as strings."""
    code_list = ",".join(f"'{code}'" for code in codes)
    where = f"{CODE_FIELD} in ({code_list}) AND {DATE_FIELD} >= '{since}T00:00:00'"
    rows, offset = [], 0
    while True:
        params = {
            "$select": ":*,*",          # system fields (:created_at) + all columns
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
    data = pd.DataFrame(rows).astype("string").rename(columns={CREATED_API_FIELD: CREATED_FIELD})
    data = data[[c for c in data.columns if not c.startswith(":")]]      # drop the other system fields
    if not data.empty:
        data["fetched_at"] = datetime.now().strftime("%d-%m-%Y %H:%M:%S")
    return data


def _key(df: pd.DataFrame) -> pd.Series:
    return df[DATE_FIELD].str[:10] + "|" + df[CODE_FIELD].str.strip()


def append_raw(new: pd.DataFrame, path, fields: dict[str, str], key=_key) -> pd.DataFrame:
    """Append unseen rows (by `key`). Existing rows are never rewritten.

    Returns the full raw table. Prints how many re-sent rows differ on the mapped fields.
    """
    if not path.exists():
        save_raw_parquet(new.reset_index(drop=True), path)
        print(f"  raw: created with {len(new):,} rows -> {path}")
        return new

    existing = pd.read_parquet(path).astype("string")
    old_keys = set(key(existing))
    is_new = ~key(new).isin(old_keys)

    # Revision log: overlapping weeks whose mapped numbers changed.
    overlap = new[~is_new]
    if not overlap.empty:
        api_cols = list(fields.values())
        old = existing.set_index(key(existing))[api_cols]
        old = old[~old.index.duplicated(keep="first")]
        sent = overlap.set_index(key(overlap))[api_cols]
        sent = sent[~sent.index.duplicated(keep="first")]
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


# --------------------------------------------------------------------------- fetch (ICE)

def _col(df: pd.DataFrame, lower_name: str) -> str:
    """Actual column whose stripped lower-case name is `lower_name` (ICE headers are mixed case)."""
    for column in df.columns:
        if column.strip().lower() == lower_name:
            return column
    raise KeyError(f"ICE column '{lower_name}' not found. First columns: {list(df.columns)[:10]}")


def _ice_dates(df: pd.DataFrame) -> pd.Series:
    """As-of date of each ICE row as YYYY-MM-DD string (file format MM/DD/YYYY)."""
    raw = df[_col(df, ICE_DATE_FIELD)].str.strip()
    return pd.to_datetime(raw, format="%m/%d/%Y").dt.strftime("%Y-%m-%d")


def _ice_key(df: pd.DataFrame) -> pd.Series:
    return _ice_dates(df) + "|" + df[_col(df, ICE_NAME_FIELD)].str.strip()


def ice_markets(contracts: dict) -> dict[str, tuple[str, str, str]]:
    """ICE market name -> (ticker, exchange, code)."""
    return {
        spec["market"].strip(): (ticker, exchange, str(spec["code"]))
        for ticker, exchanges in contracts.items()
        for exchange, spec in exchanges.items()
    }


def ice_codes(contracts: dict) -> dict[str, dict[str, str]]:
    """ticker -> exchange -> code, the shape _complete_and_total expects."""
    return {
        ticker: {exchange: str(spec["code"]) for exchange, spec in exchanges.items()}
        for ticker, exchanges in contracts.items()
    }


def _get_csv(url: str) -> pd.DataFrame | None:
    """One ICE CSV as strings, or None on HTTP 404."""
    response = requests.get(url, timeout=120)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    data = pd.read_csv(io.StringIO(response.content.decode("utf-8-sig", errors="replace")), dtype=str)
    data.columns = [column.strip() for column in data.columns]
    return data


def fetch_ice_year(icfg: dict, year: int, markets: list[str]) -> pd.DataFrame:
    """Rows of the configured markets in one ICE year file (empty if no file for that year).

    The current year sits under url_current, past years under url_hist; each is tried first and
    the other used as fallback (around New Year the file may not have moved yet).
    """
    urls = [icfg["url_hist"], icfg["url_current"]]
    if year == date.today().year:
        urls.reverse()
    for pattern in urls:
        url = pattern.format(year=year)
        data = _get_csv(url)
        if data is None:
            continue
        names = data[_col(data, ICE_NAME_FIELD)].str.strip()
        data = data[names.isin(markets)].astype("string")
        print(f"  ICE {year}: {len(data):,} rows ({url})")
        if not data.empty:
            data["fetched_at"] = datetime.now().strftime("%d-%m-%Y %H:%M:%S")
            data["source_url"] = url
        return data
    print(f"  ICE {year}: no file found")
    return pd.DataFrame()


def ice_years_to_fetch(icfg: dict, raw_path) -> list[int]:
    """Years never stored + the latest stored year + the current year (re-fetched every run)."""
    this_year = date.today().year
    years = list(range(int(icfg["start_year"]), this_year + 1))
    if not raw_path.exists():
        return years
    stored = pd.read_parquet(raw_path).astype("string")
    stored_years = {int(d[:4]) for d in _ice_dates(stored)}
    latest = max(stored_years) if stored_years else int(icfg["start_year"])
    return [y for y in years if y not in stored_years or y >= latest]


def ice_log_path():
    return ice_dir() / "fetch_log.csv"


def log_ice_fetch(new: pd.DataFrame) -> None:
    """Append one line: when we looked at ICE and the newest as-of date that was there."""
    path = ice_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    latest = pd.to_datetime(_ice_dates(new)).max().strftime(DATE_FORMAT)
    line = pd.DataFrame({"fetched_at": [datetime.now().strftime("%d-%m-%Y %H:%M:%S")],
                         "latest_valuedate": [latest]})
    line.to_csv(path, mode="a", header=not path.exists(), index=False)


def ice_release_map(raw: pd.DataFrame, log: pd.DataFrame) -> pd.Series:
    """As-of date -> release date, only for the ICE reports we know came out late.

    Late = a run on a day after the scheduled Friday (as-of + 3) found a file without the report.
    Its release is then the day we first got it: never too early, at most late by the days not run.
    A report simply downloaded late (PC off, no earlier look) keeps the Friday.
    """
    if log.empty:
        return pd.Series(dtype="datetime64[ns]")
    looked = pd.to_datetime(log["fetched_at"], format="%d-%m-%Y %H:%M:%S").dt.normalize()
    latest = pd.to_datetime(log["latest_valuedate"], format=DATE_FORMAT)
    as_of = pd.to_datetime(_ice_dates(raw), format="%Y-%m-%d")
    seen = pd.to_datetime(raw["fetched_at"], format="%d-%m-%Y %H:%M:%S").dt.normalize()
    late = {}
    for day, first_seen in seen.groupby(as_of).min().items():
        friday = day + pd.Timedelta(days=3)
        if ((looked > friday) & (looked <= first_seen) & (latest < day)).any():
            late[day] = first_seen
    if late:
        print("  ICE late reports: " + ", ".join(
            f"{d.strftime(DATE_FORMAT)} -> {r.strftime(DATE_FORMAT)}" for d, r in late.items()))
    return pd.Series(late, dtype="datetime64[ns]")


def warn_ice_missing(new: pd.DataFrame) -> None:
    """Say it when the report due last Friday is still not on ICE's site."""
    due = pd.to_datetime(_ice_dates(new)).max() + pd.Timedelta(days=7)
    if pd.Timestamp.today().normalize() > due + pd.Timedelta(days=3):
        print(f"  ICE: report as of ~{due.strftime(DATE_FORMAT)} not out yet, next run tries again")


def run_ice(icfg: dict, tickers: list[str] | None) -> pd.DataFrame | None:
    """Fetch ICE years, append to data/cot/ice/raw.parquet. Returns the full ICE raw (or None)."""
    contracts = icfg["contracts"]
    if tickers is not None:
        contracts = {t: c for t, c in contracts.items() if t in tickers}
    raw_path = ice_dir() / "raw.parquet"
    if not contracts:
        return pd.read_parquet(raw_path).astype("string") if raw_path.exists() else None

    markets = list(ice_markets(contracts))
    years = ice_years_to_fetch(icfg, raw_path)
    print(f"ICE COT: fetching {list(contracts)} for {years[0]}..{years[-1]} ({len(years)} files)")
    parts = [fetch_ice_year(icfg, year, markets) for year in years]
    parts = [p for p in parts if not p.empty]
    if not parts:
        print("  ICE: no rows fetched")
        return pd.read_parquet(raw_path).astype("string") if raw_path.exists() else None
    new = pd.concat(parts, ignore_index=True)
    fields = resolve_fields(list(new.columns))
    raw = append_raw(new, raw_path, fields, key=_ice_key)
    log_ice_fetch(new)
    warn_ice_missing(new)
    return raw


# --------------------------------------------------------------------------- clean

def _normalise(column: str) -> str:
    column = re.sub(r"_+", "_", column.strip().lower())
    return column[:-4] if column.endswith("_all") else column


def resolve_fields(columns) -> dict[str, str]:
    """Our short name -> actual API/CSV column. Fails loudly listing candidates if one is missing."""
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
        hints = sorted(c for c in columns if "position" in c.lower() or "interest" in c.lower())[:40]
        raise KeyError(f"API fields not found for {missing}. Columns with 'position': {hints}")
    return fields


def code_map(contracts: dict) -> dict[str, tuple[str, str]]:
    """CFTC code -> (ticker, exchange)."""
    return {
        str(code): (ticker, exchange)
        for ticker, exchanges in contracts.items()
        for exchange, code in exchanges.items()
    }


def _to_float(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series.str.replace(",", "").str.strip(), errors="raise").astype(float)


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


def cftc_positions(raw: pd.DataFrame, cfg: dict, fields: dict[str, str]) -> pd.DataFrame:
    """CFTC raw -> one row per (week, ticker, exchange) with float position counts."""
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
    return data[["_date", "ticker", "exchange"] + POSITION_NAMES]


def ice_positions(raw: pd.DataFrame, icfg: dict) -> pd.DataFrame:
    """ICE raw -> one row per (week, ticker, exchange), Futures Only rows of the configured markets."""
    markets = ice_markets(icfg["contracts"])
    fields = resolve_fields(list(raw.columns))
    name_col, kind_col = _col(raw, ICE_NAME_FIELD), _col(raw, ICE_KIND_FIELD)
    data = raw[[name_col, kind_col]].copy()
    for short in fields:
        # ICE renamed some columns in 2021 (Swap__Positions_Short_All -> Swap_Positions_Short_All):
        # take whichever spelling is filled on each row.
        spellings = [c for c in raw.columns if _normalise(c) == FIELD_MAP[short]]
        data[short] = raw[spellings].bfill(axis=1).iloc[:, 0]
    data["_date"] = pd.to_datetime(_ice_dates(raw), format="%Y-%m-%d")
    data["_market"] = data[name_col].str.strip()
    data = data[data["_market"].isin(markets)
                & (data[kind_col].str.strip().str.lower() == ICE_FUT_ONLY)]
    data["ticker"] = data["_market"].map(lambda m: markets[m][0])
    data["exchange"] = data["_market"].map(lambda m: markets[m][1])
    data = data.drop_duplicates(subset=["_date", "_market"], keep="first")      # first stored wins
    for short in fields:
        data[short] = _to_float(data[short])
    return data[["_date", "ticker", "exchange"] + POSITION_NAMES]


def load_release_exceptions(cfg: dict) -> pd.Series:
    """config/cot_release_dates.csv as a Series: as-of date -> real release date (CFTC only)."""
    name = cfg.get("release_dates_file")
    if not name:
        return pd.Series(dtype="datetime64[ns]")
    table = pd.read_csv(get_config_root() / name, dtype=str)
    dates = {c: pd.to_datetime(table[c], format=DATE_FORMAT) for c in ("valuedate", "release_date")}
    if dates["valuedate"].duplicated().any() or (dates["release_date"] <= dates["valuedate"]).any():
        raise ValueError(f"{name}: duplicated valuedate, or release_date not after valuedate")
    return pd.Series(dates["release_date"].to_numpy(), index=dates["valuedate"].to_numpy())


def cftc_release_map(raw: pd.DataFrame, cfg: dict) -> pd.Series:
    """As-of date -> real release date, for the CFTC weeks where we know it.

    API timestamps (New York day) from cftc.created_at_from on: older rows were bulk-loaded on
    01-08-2022, so their timestamp is not the release. The exceptions file wins over the API.
    """
    known = load_release_exceptions(cfg)
    if CREATED_FIELD not in raw.columns:
        return known
    rows = raw[[DATE_FIELD, CREATED_FIELD]].dropna()
    as_of = pd.to_datetime(rows[DATE_FIELD].str[:10], format="%Y-%m-%d")
    created = pd.to_datetime(rows[CREATED_FIELD], utc=True).dt.tz_convert("America/New_York")
    created = created.dt.tz_localize(None).dt.normalize()
    created = created[as_of >= pd.to_datetime(cfg["created_at_from"], format=DATE_FORMAT)]
    api = created.groupby(as_of).max()
    api = api[~api.index.isin(known.index)]
    late = api[(api - api.index) > pd.Timedelta(days=7)]
    if len(late):
        print(f"  WARNING: {len(late)} CFTC weeks loaded > 7 days after as-of (shutdown, or the CFTC "
              f"reloaded the table?): {[d.strftime(DATE_FORMAT) for d in late.index[:5]]}")
    return api if known.empty else pd.concat([known, api]).sort_index()


def release_dates(dates: pd.Series, tickers: pd.Series, cfg: dict, ice_tickers: set,
                  known: pd.Series | None = None, known_ice: pd.Series | None = None) -> pd.Series:
    """Release day of each report.

    CFTC: `known` (cftc_release_map) where available, else the schedule: as-of Tuesday + 3 (Friday)
    until cftc.semiweekly_from; from then on semi-weekly (CFTC release 9336-26: as-of Monday ->
    Wednesday, as-of Wednesday -> Friday) = +2.
    ICE Europe (ice_tickers): `known_ice` (ice_release_map) where a report came out late, else + 3 =
    Friday 18:30 London (ICE CoT_Notes.pdf). Delays before 26-12-2026 (holidays, ION outage:
    03/10-02-2023 not published) are not modelled.
    """
    semi = cfg.get("semiweekly_from")
    lag = pd.Series(int(cfg.get("release_lag_days", 3)), index=dates.index)
    if semi:
        lag = lag.where(dates < pd.to_datetime(semi, format=DATE_FORMAT),
                        int(cfg.get("release_lag_days_semiweekly", 2)))
    is_ice = tickers.isin(ice_tickers)
    lag = lag.where(~is_ice, 3)
    release = dates + pd.to_timedelta(lag, unit="D")
    if known is not None and not known.empty:
        release = dates.map(known).where(~is_ice).fillna(release)
    if known_ice is not None and not known_ice.empty:
        release = dates.map(known_ice).where(is_ice).fillna(release)
    return release


def build_clean(positions: list[pd.DataFrame], contracts: dict, cfg: dict | None = None,
                ice_tickers: set | None = None, known: pd.Series | None = None,
                known_ice: pd.Series | None = None) -> pd.DataFrame:
    """Position frames (any source) -> clean long table. contracts: ticker -> exchange -> code.

    cfg: the cftc: block (release-lag rules); ice_tickers: tickers from the ICE report;
    known: real CFTC release dates (cftc_release_map); known_ice: late ICE reports (ice_release_map).
    """
    data = pd.concat(positions, ignore_index=True)
    data = _complete_and_total(data, contracts)
    for side in ["pm", "sd", "mm", "or", "nr"]:
        data[f"{side}_net"] = data[f"{side}_long"] - data[f"{side}_short"]
    data["mm_net_pct_oi"] = (100.0 * data["mm_net"] / data["oi"].where(data["oi"] != 0)).fillna(0.0)

    long_df = data.melt(
        id_vars=["_date", "ticker", "exchange", "cftc_code"], value_vars=NAME_ORDER,
        var_name="name", value_name="value",
    )
    long_df["valuedate"] = long_df["_date"].dt.strftime(DATE_FORMAT)
    long_df["release_date"] = release_dates(
        long_df["_date"], long_df["ticker"], cfg or {}, ice_tickers or set(), known, known_ice
    ).dt.strftime(DATE_FORMAT)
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

def _run_cftc(cfg: dict, tickers: list[str] | None) -> pd.DataFrame:
    """Fetch new CFTC weeks, append to raw. Returns the cleaned position rows (all stored weeks)."""
    contracts = cfg["contracts"]
    if tickers is not None:
        contracts = {t: c for t, c in contracts.items() if t in tickers}
    raw_path = cot_dir() / "raw.parquet"

    if not contracts:   # nothing to fetch for these tickers: rebuild from what raw holds
        raw = pd.read_parquet(raw_path).astype("string")
        return cftc_positions(raw, cfg, resolve_fields(list(raw.columns)))

    codes = list(code_map(contracts))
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
    return cftc_positions(raw, cfg, fields)


def _run_ice_safe(icfg: dict | None, tickers: list[str] | None) -> pd.DataFrame | None:
    """ICE fetch + positions. Any failure -> warning, and the stored ICE raw is used if present."""
    if icfg is None:
        return None
    raw = None
    try:
        raw = run_ice(icfg, tickers)
    except Exception as exc:   # ICE must never break the CFTC output / daily job
        print(f"WARNING: ICE COT fetch failed ({type(exc).__name__}: {exc}); using stored ICE raw if any")
        raw_path = ice_dir() / "raw.parquet"
        raw = pd.read_parquet(raw_path).astype("string") if raw_path.exists() else None
    if raw is None or raw.empty:
        return None
    try:
        return ice_positions(raw, icfg)
    except Exception as exc:
        print(f"WARNING: ICE COT clean failed ({type(exc).__name__}: {exc}); ICE rows skipped")
        return None


def run_fetch_cftc_cot(source: str | None = None, tickers: list[str] | None = None) -> pd.DataFrame:
    """Fetch new COT weeks (CFTC, then ICE), append to raws, rebuild the clean table.

    source is unused (COT has one source). tickers limits the FETCH only; the clean table is
    always rebuilt for every ticker in config/cot.yaml from what the raws hold.
    """
    cfg, icfg = load_cot_config(), load_ice_config()
    known = set(cfg["contracts"]) | (set(icfg["contracts"]) if icfg else set())
    if tickers is not None and not known.intersection(tickers):
        raise KeyError(f"None of {tickers} in config/cot.yaml contracts {sorted(known)}")

    positions = [_run_cftc(cfg, tickers)]
    contracts = dict(cfg["contracts"])
    ice = _run_ice_safe(icfg, tickers)
    if ice is not None and not ice.empty:
        positions.append(ice)
        contracts.update(ice_codes(icfg["contracts"]))

    ice_tickers = set(icfg["contracts"]) if (icfg and ice is not None and not ice.empty) else set()
    cftc_raw = pd.read_parquet(cot_dir() / "raw.parquet").astype("string")
    known = cftc_release_map(cftc_raw, cfg)
    known_ice = None
    if ice_tickers and ice_log_path().exists():
        known_ice = ice_release_map(pd.read_parquet(ice_dir() / "raw.parquet").astype("string"),
                                    pd.read_csv(ice_log_path(), dtype=str))
    clean = build_clean(positions, contracts, cfg, ice_tickers, known, known_ice)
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
