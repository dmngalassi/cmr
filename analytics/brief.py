"""Numbers of the Morning Brief page: last settle, 1-day and 5-day change, move in sigmas, delayed price.

Which contract: the M1 held by our roll-adjusted series (data/prices/live), so a roll never looks like a move.
Settle and changes: Yahoo daily closes of that same contract. Sigma: our own daily changes, last sigma_days.

Example, WTI Feb-27 on the morning after 31-12-2026:
    settle 80.87, settle of the day before 76.36 -> 1d = +4.51
    with sigma 1.50 $/bbl -> 1d in sigma = 4.51 / 1.50 = +3.0 -> goes to the top of the page
    delayed price 81.10 -> since settle = +0.23

Nothing here writes to disk, and nothing in the pipeline reads it.
"""

from dataclasses import dataclass

import numpy as np
import pandas as pd
import yaml

from fetchers.brief.fetch_yahoo import NY, run_fetch_yahoo
from utils.paths import get_config_root, get_px_root

COLUMNS = ["group", "name", "contract", "settle_date", "settle", "chg_1d", "chg_1d_sigma", "chg_5d",
           "now", "now_time", "since_settle", "since_settle_sigma", "decimals", "change"]


@dataclass
class Item:
    """One row of the brief. legs: Yahoo symbol -> weight, e.g. {'RBG27.NYM': 42, 'CLG27.NYM': -1}."""
    group: str
    name: str
    contract: str
    legs: dict
    decimals: int
    change: str = "abs"
    sigma: float | None = None      # None = computed from the Yahoo daily closes


def load_brief_config() -> dict:
    return _yaml("brief.yaml")


def run_brief(extra: list[str] | None = None, now: pd.Timestamp | None = None) -> tuple[pd.DataFrame, pd.DataFrame, list[str]]:
    """Return (table with COLUMNS, prices by symbol, warnings). extra: more Yahoo symbols, e.g. the legs of the book."""
    cfg = load_brief_config()
    now = pd.Timestamp.now(tz=NY) if now is None else now
    items, held = build_items(cfg, now)
    symbols = sorted({s for item in items for s in item.legs} | set(extra or []))
    daily, last = run_fetch_yahoo(symbols)
    table = build_table(items, daily, last, cfg, now)
    return table, latest_prices(daily, last, cfg, now), check_settles(held, daily, cfg, now) + check_missing(table)


def latest_prices(daily: pd.DataFrame, last: pd.DataFrame, cfg: dict, now: pd.Timestamp) -> pd.DataFrame:
    """Newest price per symbol: index symbol, columns settle_date, price.

    The delayed price if it is after the session of the last settle, otherwise that settle.
    """
    hour, rows = int(cfg["settle_hour_ny"]), {}
    for sym in daily.columns:
        closes = daily[sym].dropna()
        closes = closes[closes.index <= last_settle_day(now, hour)]
        if closes.empty:
            continue
        price, day = float(closes.iloc[-1]), closes.index[-1]
        if sym in last.index and last.loc[sym, "time"] >= day.tz_localize(NY) + pd.Timedelta(hours=hour):
            price = float(last.loc[sym, "price"])
        rows[sym] = (day, price)
    return pd.DataFrame.from_dict(rows, orient="index", columns=["settle_date", "price"])


def yahoo_symbol(root: str, matkey: str) -> str:
    """('B', '042027') -> 'BZJ27.NYM'."""
    codes = {month: code for code, month in _yaml("futures.yaml")["contract_month_codes"].items()}
    return f"{load_brief_config()['oil_roots'][root]['yahoo']}{codes[int(matkey[:2])]}{matkey[-2:]}.NYM"


# ------------------------------------------------------------------ what to show
def build_items(cfg: dict, now: pd.Timestamp) -> tuple[list[Item], dict]:
    """Rows of the page and {root: matkey of the M1 held}."""
    codes = {month: code for code, month in _yaml("futures.yaml")["contract_month_codes"].items()}
    all_legs = {name: spec["legs"] for section in _yaml("spreads.yaml").values() for name, spec in section.items()
                if "legs" in spec}
    roots, days = cfg["oil_roots"], int(cfg["sigma_days"])

    def symbol(root: str, matkey: str) -> str:
        return f"{roots[root]['yahoo']}{codes[int(matkey[:2])]}{matkey[-2:]}.NYM"

    items, held = [], {}
    for root, spec in roots.items():
        matkey, sigma = _held_and_sigma(root, "outright", days)
        held[root] = matkey
        items.append(Item("Oil", spec["name"], _label(matkey), {symbol(root, matkey): 1}, spec["decimals"],
                          sigma=sigma))
    for ticker, name in cfg["spreads"].items():
        matkey, sigma = _held_and_sigma(ticker, "outright", days)
        legs = {symbol(root, matkey): float(weight) for root, weight in all_legs[ticker].items()}
        items.append(Item("Spreads and cracks", name, _label(matkey), legs, 2, sigma=sigma))
    for root, spec in roots.items():
        far = next_month(held[root])
        _, sigma = _held_and_sigma(root, "ts12", days)
        items.append(Item("Curve M1-M2", spec["name"], f"{_label(held[root])} / {_label(far)}",
                          {symbol(root, held[root]): 1, symbol(root, far): -1}, spec["decimals"], sigma=sigma))
    for sym, spec in cfg["macro"].items():
        label = ""
        if spec.get("futures"):
            matkey = front_by_date(now)
            label, sym = _label(matkey), f"{sym}{codes[int(matkey[:2])]}{matkey[-2:]}.NYM"
        items.append(Item("Macro", spec["name"], label, {sym: 1}, spec["decimals"], change=spec["change"]))
    return items, held


def _held_and_sigma(ticker: str, dataset: str, days: int) -> tuple[str, float]:
    """M1 contract of the roll-adjusted series on its last day, and the std of its last daily changes."""
    data = pd.read_parquet(get_px_root(ticker) / "radj" / f"{dataset}.parquet")
    data = data[data["mseries"].astype(int) == 1]
    data = data.assign(_date=pd.to_datetime(data["valuedate"], format="%d-%m-%Y")).sort_values("_date")
    sigma = float(data["value"].diff().tail(days).std())
    return str(data["matkey"].iloc[-1]).zfill(6), sigma


def next_month(matkey: str) -> str:
    """'122026' -> '012027'."""
    return (pd.Period(f"{matkey[2:]}-{matkey[:2]}", freq="M") + 1).strftime("%m%Y")


def front_by_date(now: pd.Timestamp) -> str:
    """Gas contract to show, left about a week before it expires: 01-01-2027 -> '022027', 25-01-2027 -> '032027'."""
    return ((now.tz_localize(None) + pd.Timedelta(days=8)).to_period("M") + 1).strftime("%m%Y")


def _label(matkey: str) -> str:
    """'022027' -> 'Feb-27'."""
    return pd.Period(f"{matkey[2:]}-{matkey[:2]}", freq="M").strftime("%b-%y")


# ------------------------------------------------------------------ numbers
def last_settle_day(now: pd.Timestamp, hour: int) -> pd.Timestamp:
    """Latest date whose daily close can be taken as a settle. Before `hour` in New York: yesterday."""
    day = now.tz_localize(None).normalize()
    return day if now.hour >= hour else day - pd.Timedelta(days=1)


def build_table(items: list[Item], daily: pd.DataFrame, last: pd.DataFrame, cfg: dict,
                now: pd.Timestamp) -> pd.DataFrame:
    hour = int(cfg["settle_hour_ny"])
    cutoff = last_settle_day(now, hour)
    rows = []
    for item in items:
        row = {"group": item.group, "name": item.name, "contract": item.contract, "decimals": item.decimals,
               "change": item.change}
        rows.append(row)
        if any(s not in daily.columns for s in item.legs):
            continue
        legs = daily[list(item.legs)].dropna()
        closes = sum(weight * legs[s] for s, weight in item.legs.items())
        closes = closes[closes.index <= cutoff]
        if len(closes) < 6:
            continue
        settle, day = float(closes.iloc[-1]), closes.index[-1]
        sigma = item.sigma
        if sigma is None:
            sigma = float(_change(closes, closes.shift(1), item.change).tail(int(cfg["sigma_days"])).std())
        chg_1d = _change(settle, float(closes.iloc[-2]), item.change)
        row.update(settle_date=day, settle=settle, chg_1d=chg_1d, chg_1d_sigma=chg_1d / sigma,
                   chg_5d=_change(settle, float(closes.iloc[-6]), item.change))

        # Delayed price: shown only if every leg traded after the session of the settle had closed.
        if all(s in last.index for s in item.legs):
            time = min(last.loc[s, "time"] for s in item.legs)
            if time >= day.tz_localize(NY) + pd.Timedelta(hours=hour):
                price = float(sum(weight * last.loc[s, "price"] for s, weight in item.legs.items()))
                since = _change(price, settle, item.change)
                row.update(now=price, now_time=time, since_settle=since, since_settle_sigma=since / sigma)
    return pd.DataFrame(rows).reindex(columns=COLUMNS)


def _change(new, old, kind: str):
    """pct: 102 vs 100 -> 2.0; bp: 5.20 vs 5.04 -> 16; abs: 80.87 vs 76.36 -> 4.51."""
    if kind == "pct":
        return (new / old - 1) * 100
    return (new - old) * (100 if kind == "bp" else 1)


def big_moves(table: pd.DataFrame, threshold: float) -> pd.DataFrame:
    """Rows whose 1-day move or move since the settle is at least `threshold` sigmas, largest first."""
    size = table[["chg_1d_sigma", "since_settle_sigma"]].abs().max(axis=1)
    return table.assign(_size=size)[size >= threshold].sort_values("_size", ascending=False).drop(columns="_size")


# ------------------------------------------------------------------ checks
def check_settles(held: dict, daily: pd.DataFrame, cfg: dict, now: pd.Timestamp) -> list[str]:
    """Yahoo closes against our own settles on the last 5 common days of the contract held."""
    codes = {month: code for code, month in _yaml("futures.yaml")["contract_month_codes"].items()}
    cutoff = last_settle_day(now, int(cfg["settle_hour_ny"]))
    problems = []
    for root, matkey in held.items():
        spec = cfg["oil_roots"][root]
        sym = f"{spec['yahoo']}{codes[int(matkey[:2])]}{matkey[-2:]}.NYM"
        if sym not in daily.columns:
            continue
        ours = pd.read_parquet(get_px_root(root) / "fixed" / "outright.parquet")
        ours = ours[ours["matkey"].astype(str).str.zfill(6) == matkey]
        ours = pd.Series(ours["value"].to_numpy(), index=pd.to_datetime(ours["valuedate"], format="%d-%m-%Y"))
        both = pd.concat([ours.rename("ours"), daily[sym].rename("yahoo")], axis=1).dropna().sort_index()
        both = both[both.index <= cutoff].tail(5)
        if both.empty:
            problems.append(f"{spec['name']} {_label(matkey)}: no common day between Yahoo and our settles.")
        for day, pair in both[(both["ours"] - both["yahoo"]).abs() > spec["tolerance"]].iterrows():
            problems.append(f"{spec['name']} {_label(matkey)} {day:%d-%m-%Y}: our settle {pair['ours']:g}, "
                            f"Yahoo {pair['yahoo']:g}.")
    return problems


def check_missing(table: pd.DataFrame) -> list[str]:
    return [f"{r.group}, {r.name_}: no Yahoo prices." for r in
            table[table["settle"].isna()].rename(columns={"name": "name_"}).itertuples()]


def _yaml(name: str) -> dict:
    with (get_config_root() / name).open(encoding="utf-8") as file:
        return yaml.safe_load(file)


if __name__ == "__main__":
    brief, notes = run_brief()
    print(brief.drop(columns=["decimals", "change"]).replace({np.nan: None}).to_string())
    print("\n".join(notes) or "Yahoo closes match our settles.")
