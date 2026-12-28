"""Commodity index roll (BCOM, S&P GSCI) vs open interest. Spec: models/MODELS.md section 2.

Flow: config/index_roll.yaml (contract tables, weights, AUM) + live fixed OI and prices
      -> daily        one row per date x contract (M1..M7): role in each index, OI, OI change
      -> rolls        one row per month x index: expected lots vs OI change of the sold / bought contract
      -> price_study  M1-M2 and M1-M3 before / during / after the roll, prices cut at price_study.end
Output: data/models/index_roll/<source>/<ticker>/{daily,rolls,price_study}.parquet (rebuilt on every run).

Definitions
    bday        business day of the month, counted on calendar_ticker trading days (1 = first)
    mseries     curve position at the START of the month, kept fixed all month (same contracts through the roll)
    excess      OI change over the roll window minus the normal pace (mean of the baseline days x window length)
    exp_lots    AUM x weight / (price x 1,000 bbl). Gross = published AUM, net = gross x net_share
Index lots are not observable: excess is an estimate and includes everyone who rolls on the same days.
"""

import numpy as np
import pandas as pd
import yaml

from utils.paths import check_source, get_config_root, get_data_root, get_px_root
from utils.savers import save_formatted_parquet


DATE_FORMAT = "%d-%m-%Y"
MONTH_LETTERS = "FGHJKMNQUVXZ"
LOT_BBL = 1000                 # CL, B = 1,000 bbl; HO, RB = 42,000 gal = 1,000 bbl
PUBLISHED_DAYS = 45            # an AUM figure this close to the roll counts as "published"
DAILY_COLUMNS = ["valuedate", "matkey", "mseries", "bday", "phase", "bcom_role", "gsci_role", "oi", "oi_chg"]
ROLLS_COLUMNS = [
    "index", "ticker", "roll_month", "status", "roll_start", "roll_end", "sold_matkey", "bought_matkey",
    "sold_mseries", "bought_mseries", "weight_pct", "aum_usd_bn", "aum_quality", "price_usd_bbl",
    "exp_lots_gross", "exp_lots_net", "oi_chg_sold", "oi_chg_bought", "excess_sold", "excess_bought", "control_m4_m7",
]
STUDY_COLUMNS = ["ticker", "roll_month", "spread", "pair", "bcom_rolls", "before", "during", "after"]


def load_index_roll_config() -> dict:
    """Read config/index_roll.yaml."""
    with (get_config_root() / "index_roll.yaml").open(encoding="utf-8") as file:
        return yaml.safe_load(file)


def _load_wide(ticker: str, source: str, dataset: str) -> pd.DataFrame:
    """Fixed layer as date x matkey."""
    data = pd.read_parquet(get_px_root(ticker, source) / "fixed" / f"{dataset}.parquet")
    data["date"] = pd.to_datetime(data["valuedate"], format=DATE_FORMAT)
    wide = data.pivot_table(index="date", columns="matkey", values="value")
    if dataset == "outright" and "gal" in str(data["uom"].iloc[0]).lower():
        wide = wide * 42
    return wide


# ---------------------------------------------------------------------------
# Calendar
# ---------------------------------------------------------------------------

def _matkey(letter: str, year: int, month: int) -> str:
    """First contract with this month letter from `month` of `year` on, as MMYYYY."""
    maturity = MONTH_LETTERS.index(letter) + 1
    return f"{maturity:02d}{year + (maturity < month)}"


def _shift(matkey: str, months: int) -> str:
    total = int(matkey[2:]) * 12 + int(matkey[:2]) - 1 + months
    return f"{total % 12 + 1:02d}{total // 12}"


def _by_month(days: pd.DatetimeIndex) -> list[tuple[tuple[int, int], pd.DatetimeIndex]]:
    """[((year, month), trading days of that month), ...]"""
    return [((p.year, p.month), days[days.to_period("M") == p]) for p in days.to_period("M").unique()]


def roll_pair(held: str, year: int, month: int) -> tuple[str, str] | None:
    """(sold, bought) matkeys in this month, None when the index does not roll."""
    next_year, next_month = (year, month + 1) if month < 12 else (year + 1, 1)
    sold = _matkey(held[month - 1], year, month)
    bought = _matkey(held[next_month - 1], next_year, next_month)
    return None if sold == bought else (sold, bought)


def _aum(index_cfg: dict, day: pd.Timestamp) -> tuple[float, str]:
    """(AUM in USD bn, quality) on a date: published / interpolated / held / missing."""
    points = pd.Series({pd.to_datetime(k, format=DATE_FORMAT): float(v) for k, v in index_cfg["aum"].items()}).sort_index()
    gap = np.abs((points.index - day).days)
    if gap.min() <= PUBLISHED_DAYS:
        return float(points.iloc[int(gap.argmin())]), "published"
    if day < points.index[0]:
        return np.nan, "missing"
    if day > points.index[-1]:
        return (float(points.iloc[-1]), "held") if index_cfg["aum_hold"] else (np.nan, "missing")
    x = points.index.map(pd.Timestamp.toordinal)
    return float(np.interp(day.toordinal(), x, points)), "interpolated"


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

def build_daily(oi: pd.DataFrame, days: pd.DatetimeIndex, ticker: str, cfg: dict) -> pd.DataFrame:
    """One row per date x contract, M1..M<depth> (positions fixed at the start of the month)."""
    # Fill single missing days inside the history only, never past the last OI date.
    last = oi.index.max()
    oi = oi.reindex(days).ffill(limit=2)
    oi.loc[oi.index > last] = np.nan
    change = oi.diff()
    first, end = cfg["windows"]["roll"]
    parts = []
    for (year, month), dates in _by_month(days):
        if year < cfg["first_year"]:
            continue
        front = _matkey(cfg["indices"]["GSCI"]["held"][ticker][month - 1], year, month)   # GSCI always holds M1
        roles = {}
        for name in ("BCOM", "GSCI"):
            pair = roll_pair(cfg["indices"][name]["held"][ticker], year, month)
            roles[name] = {pair[0]: "sold", pair[1]: "bought"} if pair else {}
        bday = np.arange(1, len(dates) + 1)
        for position in range(cfg["depth"]):
            matkey = _shift(front, position)
            if matkey not in oi.columns:
                continue
            parts.append(pd.DataFrame({
                "valuedate": dates, "matkey": matkey, "mseries": position + 1, "bday": bday,
                "phase": np.where(bday < first, "pre", np.where(bday <= end, "roll", "post")),
                "bcom_role": roles["BCOM"].get(matkey, "none"), "gsci_role": roles["GSCI"].get(matkey, "none"),
                "oi": oi.loc[dates, matkey].to_numpy(), "oi_chg": change.loc[dates, matkey].to_numpy(),
            }))
    daily = pd.concat(parts, ignore_index=True).dropna(subset=["oi"])
    return daily.sort_values(["valuedate", "mseries"]).reset_index(drop=True)[DAILY_COLUMNS]


def monthly_oi(daily: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Per month x contract: OI change over the roll window, excess vs normal pace, OI before the roll."""
    first, end = cfg["windows"]["roll"]
    length = end - first + 1
    data = daily.assign(month=daily["valuedate"].dt.to_period("M"))
    keys = ["month", "mseries", "matkey", "bcom_role", "gsci_role"]
    in_roll = data[data["bday"].between(first, end)].groupby(keys)["oi_chg"].agg(["sum", "count"])
    base = data[data["bday"].isin(cfg["windows"]["baseline"])].groupby(keys)["oi_chg"].agg(["mean", "count"])
    before = data[data["bday"] == first - 1].groupby(keys)["oi"].first()
    out = pd.DataFrame({"oi_chg_roll": in_roll["sum"], "oi_before": before})
    complete = (in_roll["count"] == length) & (base["count"].reindex(in_roll.index) == len(cfg["windows"]["baseline"]))
    out["excess"] = (in_roll["sum"] - base["mean"].reindex(in_roll.index) * length).where(complete)
    return out.dropna(subset=["oi_chg_roll"]).reset_index()


def build_rolls(daily: pd.DataFrame, price: pd.DataFrame, days: pd.DatetimeIndex, ticker: str, cfg: dict) -> pd.DataFrame:
    """One row per month x index that rolls, from the first roll day on (provisional until the baseline is complete)."""
    stats = monthly_oi(daily, cfg)
    by_month = {month: group.set_index("matkey") for month, group in stats.groupby("month")}
    ref_day = cfg["windows"]["roll"][0] - 1
    rows, no_weight = [], set()
    for month, table in by_month.items():
        dates = days[(days.year == month.year) & (days.month == month.month)]
        for name, index_cfg in cfg["indices"].items():
            pair = roll_pair(index_cfg["held"][ticker], month.year, month.month)
            if pair is None or any(matkey not in table.index for matkey in pair):
                continue
            sold, bought = table.loc[pair[0]], table.loc[pair[1]]
            weight = (index_cfg["weights"].get(month.year) or {}).get(ticker, np.nan)
            if np.isnan(weight):
                no_weight.add(f"{name} {month.year}")
            aum, quality = _aum(index_cfg, dates[ref_day - 1])
            px = float(price.at[dates[ref_day - 1], pair[0]]) if dates[ref_day - 1] in price.index else np.nan
            gross = aum * 1e9 * weight / 100 / (px * LOT_BBL)
            start, end = (dates[d - 1] if len(dates) >= d else pd.NaT for d in index_cfg["roll_days"])
            final = pd.notna(sold["excess"]) and pd.notna(bought["excess"])
            rows.append({
                "index": name, "ticker": ticker, "roll_month": str(month), "status": "final" if final else "provisional",
                "roll_start": start, "roll_end": end, "sold_matkey": pair[0], "bought_matkey": pair[1],
                "sold_mseries": sold["mseries"], "bought_mseries": bought["mseries"], "weight_pct": weight,
                "aum_usd_bn": aum, "aum_quality": quality, "price_usd_bbl": px,
                "exp_lots_gross": gross, "exp_lots_net": gross * cfg["net_share"],
                "oi_chg_sold": sold["oi_chg_roll"], "oi_chg_bought": bought["oi_chg_roll"],
                "excess_sold": sold["excess"], "excess_bought": bought["excess"],
                "control_m4_m7": table.loc[table["mseries"] >= 4, "excess"].mean(),
            })
    for item in sorted(no_weight):
        print(f"  WARNING {ticker}: no weight for {item} in config/index_roll.yaml, expected lots left empty")
    return pd.DataFrame(rows, columns=ROLLS_COLUMNS)


def build_price_study(price: pd.DataFrame, days: pd.DatetimeIndex, ticker: str, cfg: dict) -> pd.DataFrame:
    """Spread change (USD/bbl, near minus far, same contracts) before / during / after the roll window."""
    cutoff = pd.to_datetime(cfg["price_study"]["end"], format=DATE_FORMAT)
    days = days[days <= cutoff]
    price = price[price.index <= cutoff].reindex(days)
    first, end = cfg["windows"]["roll"]
    after_days = 3 if ticker == "CL" else 5          # WTI M1 expires a few days after the roll
    rows = []
    for (year, month), dates in _by_month(days):
        start = days.get_loc(dates[0]) + first - 2   # settle of the day before the window
        stop = start + (end - first + 1)
        if year < cfg["first_year"] or len(dates) < end + after_days or start < cfg["price_study"]["before_days"]:
            continue
        front = _matkey(cfg["indices"]["GSCI"]["held"][ticker][month - 1], year, month)
        bcom = roll_pair(cfg["indices"]["BCOM"]["held"][ticker], year, month)
        for label, step in (("M1-M2", 1), ("M1-M3", 2)):
            far = _shift(front, step)
            if front not in price or far not in price:
                continue
            spread = (price[front] - price[far]).to_numpy()
            points = [spread[i] for i in (start - cfg["price_study"]["before_days"], start, stop, stop + after_days)]
            rows.append([ticker, f"{year}-{month:02d}", label, f"{front[:2]}-{far[:2]}",
                         bcom is not None and step == 2, *np.diff(points)])
    return pd.DataFrame(rows, columns=STUDY_COLUMNS).dropna().reset_index(drop=True)


def _as_text_dates(data: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    out = data.copy()
    for column in columns:
        out[column] = pd.to_datetime(out[column]).dt.strftime(DATE_FORMAT)
    return out


def run_index_roll(source: str | None = None, tickers: list[str] | None = None) -> dict[str, pd.DataFrame]:
    """Rebuild the three tables for each ticker. Returns {ticker: rolls}."""
    cfg = load_index_roll_config()
    source = check_source(source or cfg["source"])
    days = pd.DatetimeIndex(_load_wide(cfg["calendar_ticker"], source, "oi").index)
    results = {}
    for ticker in tickers or cfg["tickers"]:
        oi, price = _load_wide(ticker, source, "oi"), _load_wide(ticker, source, "outright")
        daily = build_daily(oi, days, ticker, cfg)
        rolls = build_rolls(daily, price, days, ticker, cfg)
        study = build_price_study(price, days, ticker, cfg)
        folder = get_data_root() / "models" / "index_roll" / source / ticker
        save_formatted_parquet(_as_text_dates(daily, ["valuedate"]), folder / "daily.parquet", DAILY_COLUMNS)
        save_formatted_parquet(_as_text_dates(rolls, ["roll_start", "roll_end"]), folder / "rolls.parquet", ROLLS_COLUMNS)
        save_formatted_parquet(study, folder / "price_study.parquet", STUDY_COLUMNS)
        results[ticker] = rolls
        print(f"{ticker}: daily {len(daily):,} rows to {daily['valuedate'].max():%d-%m-%Y}, rolls {len(rolls)} "
              f"({(rolls['status'] == 'provisional').sum()} provisional), price study {len(study)}")
    return results


if __name__ == "__main__":
    run_index_roll()
