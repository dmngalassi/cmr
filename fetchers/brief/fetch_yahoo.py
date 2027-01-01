"""Yahoo Finance closes and delayed prices for the Morning Brief page. Nothing is written to disk."""

import pandas as pd
import yfinance as yf

NY = "America/New_York"


def run_fetch_yahoo(symbols: list[str]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (daily, last).

    daily: one column per symbol, daily Close by date, last 6 months.
    last : index symbol, columns price and time (New York), from the last 15-minute bar.
           `time` is the start of that bar.
    """
    daily = _close(symbols, period="6mo", interval="1d")
    if daily.empty:
        raise RuntimeError("Yahoo returned no daily prices.")
    if daily.index.tz is not None:
        daily.index = daily.index.tz_localize(None)
    daily.index = daily.index.normalize()

    bars = _close(symbols, period="5d", interval="15m")
    rows = {}
    for symbol in bars.columns:
        prices = bars[symbol].dropna()
        if len(prices):
            time = prices.index[-1]
            time = time.tz_localize("UTC") if time.tzinfo is None else time
            rows[symbol] = {"price": float(prices.iloc[-1]), "time": time.tz_convert(NY)}
    last = pd.DataFrame.from_dict(rows, orient="index", columns=["price", "time"])
    return daily, last


def _close(symbols: list[str], period: str, interval: str) -> pd.DataFrame:
    data = yf.download(symbols, period=period, interval=interval, auto_adjust=False, progress=False)
    if data is None or data.empty:
        return pd.DataFrame()
    close = data["Close"]
    return close.dropna(axis=1, how="all").sort_index()


if __name__ == "__main__":
    daily_prices, last_prices = run_fetch_yahoo(["CL=F", "^VIX"])
    print(daily_prices.tail(), last_prices, sep="\n\n")
