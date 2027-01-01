"""Estimate of the open paper trades at the newest Yahoo price, for the Morning Brief page.

Reads the last sealed day of data/paper/<book>/ and writes nothing. The sealed log stays the official number: the
estimate leaves out stops, targets, rolls, trims, exit costs and orders not filled yet.

Example, pair_3m_fast, sealed on 30-12-2026, prices of 31-12-2026:
    B Apr-27   60 x 1,000 x (88.42 - 82.82)     = +336,000
    RB Mar-27 -44 x 42,000 x (2.5343 - 2.4294)  = -193,855
    change = +142,145; gross so far -119,042 -> +23,103; stop at -300,000 -> 323,103 away
"""

import json

import numpy as np
import pandas as pd

from analytics.brief import yahoo_symbol
from backtest.io import load_strategies_config, resolve_params
from strategies.book import PAIR_LOTS, load_book_config
from strategies.live_log import day_folders, load_live_config, read_log
from strategies.v1.curve_mom_pairs import PAIR_SETS

COLUMNS = ["book", "trade", "change", "to_stop", "to_target"]


def load_open_trades() -> tuple[pd.DataFrame, dict]:
    """(legs, orders). legs: one row per Yahoo symbol of each open trade. orders: {book: orders for the next settle}."""
    size = load_strategies_config()["global"]["contract_size"]
    rows, orders = [], {}
    for name in load_live_config()["live_books"]:
        days = day_folders(name)
        if not days:
            continue
        state = json.loads((days[-1] / "state.json").read_text(encoding="utf-8"))
        orders[name] = len(state["orders"])
        if not state["positions"]:
            continue
        table = read_log(name, "positions")
        table = table[table["day"] == table["day"].max()]
        for pos in state["positions"]:
            stop, target = exit_levels(pos, size)
            for leg in table[table["trade_id"] == pos["trade_id"]].itertuples():
                contracts = str(leg.matkey).split("/")           # '022027' or near/far of a spread
                for contract, side in zip(contracts, (1, -1)):
                    rows.append({"book": name, "trade": pos["line"], "trade_id": pos["trade_id"],
                                 "sealed": table["day"].max(), "gross": pos["gross"], "stop": stop, "target": target,
                                 "leg": f"{leg.ticker} {leg.matkey}", "settle": float(leg.settle),
                                 "usd": int(leg.lots) * float(size[leg.ticker]), "side": side,
                                 "symbol": yahoo_symbol(leg.ticker, contract.zfill(6))})
    return pd.DataFrame(rows), orders


def exit_levels(pos: dict, size: dict) -> tuple[float, float]:
    """Stop and target of a trade as USD of gross P&L from the entry (before slippage). nan = that exit is off.

    Single market: k x entry VaR x lots x contract size. Pair: k x the $100k budget of one leg x book scale.
    """
    strategy, param_set = pos["line"].split(" ")[-1].split("/")
    if pos["var"] is None:
        params = resolve_params(strategy, PAIR_SETS[param_set])
        unit = float(params["global"]["budget_var_usd"]["outright"]) * pos["book_lots"] / PAIR_LOTS
    else:
        params = resolve_params(strategy, param_set)
        (ticker, lots), = pos["legs"].items()
        unit = pos["var"] * abs(lots) * float(size[ticker])
    stop, target = params["exit"]["sl_var"], params["exit"]["tp_var"]
    return (-stop * unit if stop is not None else np.nan, target * unit if target is not None else np.nan)


def run_book_estimate(legs: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    """One row per open trade with COLUMNS. prices: analytics.brief.latest_prices. nan when a contract has no price."""
    rows = []
    for (book, _), trade in legs.groupby(["book", "trade_id"], sort=False):
        first, change = trade.iloc[0], 0.0
        for _, leg in trade.groupby("leg", sort=False):
            known = all(s in prices.index and prices.loc[s, "settle_date"] >= first["sealed"] for s in leg["symbol"])
            price = sum(side * prices.loc[s, "price"] for s, side in zip(leg["symbol"], leg["side"])) if known else np.nan
            change += leg["usd"].iloc[0] * (price - leg["settle"].iloc[0])
        gross = first["gross"] + change
        rows.append((book, first["trade"], change, gross - first["stop"], first["target"] - gross))
    return pd.DataFrame(rows, columns=COLUMNS)
