"""Oil headlines for the Morning Brief page, from public RSS feeds. Nothing is written to disk.

Titles are shown as published, with their source and link (Rigzone asks for both).

Example: 'Houthis Claim Attacks on Saudi Energy Facilities as Tanker Is Hit' matches houthi* -> Geopolitics.
'Recruitment Giant Warns AI Is Devouring British Jobs' matches nothing -> not shown.
"""

import re
import xml.etree.ElementTree as ET
from html import unescape

import pandas as pd
import requests

COLUMNS = ["time", "source", "theme", "title", "link"]


def run_fetch_news(cfg: dict, now: pd.Timestamp | None = None) -> tuple[pd.DataFrame, list[str]]:
    """Return (titles with COLUMNS, feeds that failed). cfg: block `news` of config/brief.yaml."""
    now = pd.Timestamp.now(tz="UTC") if now is None else now
    rows, failed = [], []
    for source, url in cfg["feeds"].items():
        try:
            reply = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0 (RSS reader)"})
            reply.raise_for_status()
            rows += parse_feed(reply.content, source)
        except (requests.RequestException, ET.ParseError) as error:
            failed.append(f"{source}: {type(error).__name__}")
    return select_news(pd.DataFrame(rows, columns=["time", "source", "title", "link"]), cfg, now), failed


def parse_feed(content: bytes, source: str) -> list[tuple]:
    rows = []
    for item in ET.fromstring(content.strip()).iter("item"):
        title = unescape(item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        time = pd.to_datetime(item.findtext("pubDate"), utc=True, errors="coerce")
        if title and link.startswith(("https://", "http://")) and pd.notna(time):
            rows.append((time, source, title, link))
    return rows


def select_news(news: pd.DataFrame, cfg: dict, now: pd.Timestamp) -> pd.DataFrame:
    """Recent titles with a theme, newest first, at most max_per_theme each and max_titles in all."""
    hours = 84 if now.dayofweek in (6, 0) else int(cfg["hours"])
    news = news[news["time"] >= now - pd.Timedelta(hours=hours)] if len(news) else news
    news = news.assign(theme=[find_theme(title, cfg["themes"]) for title in news["title"]])
    news = news[news["theme"] != ""].sort_values("time", ascending=False).drop_duplicates("title")
    news = news.groupby("theme", sort=False).head(int(cfg["max_per_theme"])).head(int(cfg["max_titles"]))
    return news[COLUMNS].reset_index(drop=True)


def find_theme(title: str, themes: dict) -> str:
    for theme, words in themes.items():
        pattern = "|".join(re.escape(word).replace(r"\*", r"\w*") for word in words)
        if re.search(rf"\b(?:{pattern})\b", title, flags=re.IGNORECASE):
            return theme
    return ""
