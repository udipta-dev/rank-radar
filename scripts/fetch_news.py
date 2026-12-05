"""Fetch recent crypto market headlines from free RSS feeds (no API keys).

Used to give the AI analyst notes real-world context: rank and mcap numbers say
WHAT moved, headlines say WHY. Sources are keyless RSS. Google News aggregates
mainstream outlets (Bloomberg, WSJ, Reuters, CNBC); the rest are crypto-native.

Usage:
    from fetch_news import fetch_headlines
    items = fetch_headlines(hours=24, limit=20)

    python scripts/fetch_news.py    # print the current headline set
"""
from __future__ import annotations

import html
import re
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

UA = "rank-radar/1.0 (github.com/udipta-dev/rank-radar)"
TIMEOUT = 15

FEEDS = [
    ("Google News", "https://news.google.com/rss/search?q=bitcoin+OR+crypto+OR+ethereum+when:1d&hl=en-US&gl=US&ceid=US:en"),
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("The Block", "https://www.theblock.co/rss.xml"),
]

_ITEM = re.compile(r"<item\b.*?</item>", re.S)
# Listing spam that Google News mixes in (prediction-market tickers, generic
# explainers). Not news about what moved the market.
_NOISE = re.compile(
    r"prediction market|price range|price at .* (?:EST|UTC)|\bwhat if i\b|"
    r"\bhow to (?:buy|invest)\b|\bhoroscope\b|price prediction \d{4}",
    re.I,
)


def _tag(block: str, name: str) -> str:
    m = re.search(rf"<{name}\b[^>]*>(.*?)</{name}>", block, re.S)
    if not m:
        return ""
    val = m.group(1).strip()
    if val.startswith("<![CDATA["):
        val = val[9:-3] if val.endswith("]]>") else val[9:]
    return html.unescape(re.sub(r"<[^>]+>", "", val)).strip()


def _norm(title: str) -> str:
    """Dedupe key: lowercase words only, so the same story from two feeds merges."""
    return " ".join(re.findall(r"[a-z0-9]+", title.lower()))[:80]


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read().decode("utf-8", errors="replace")


def fetch_headlines(hours: int = 24, limit: int = 20) -> list[dict]:
    """Recent headlines across all feeds, newest first, deduped.

    Any single feed failing is skipped; returns [] only if every feed fails.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    seen: set[str] = set()
    per_feed: list[list[dict]] = []
    for source, url in FEEDS:
        try:
            xml = _fetch(url)
        except Exception as e:
            print(f"  news: {source} failed: {e}", file=sys.stderr)
            continue
        out: list[dict] = []
        per_feed.append(out)
        for block in _ITEM.findall(xml):
            title = _tag(block, "title")
            if not title or _NOISE.search(title):
                continue
            try:
                published = parsedate_to_datetime(_tag(block, "pubDate"))
                if published.tzinfo is None:
                    published = published.replace(tzinfo=timezone.utc)
            except Exception:
                continue
            if published < cutoff:
                continue
            # Google News titles end with " - Outlet"; use that as the source.
            outlet = source
            if source == "Google News" and " - " in title:
                title, outlet = title.rsplit(" - ", 1)
            key = _norm(title)
            if not key or key in seen:
                continue
            seen.add(key)
            out.append({
                "title": title,
                "source": outlet,
                "url": _tag(block, "link"),
                "published": published.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
    # Round-robin across feeds (newest first within each) so Google News's
    # 100-item firehose can't crowd out the crypto-native outlets.
    for items in per_feed:
        items.sort(key=lambda x: x["published"], reverse=True)
    picked: list[dict] = []
    depth = 0
    while len(picked) < limit and any(depth < len(f) for f in per_feed):
        for items in per_feed:
            if depth < len(items) and len(picked) < limit:
                picked.append(items[depth])
        depth += 1
    picked.sort(key=lambda x: x["published"], reverse=True)
    return picked


if __name__ == "__main__":
    items = fetch_headlines()
    print(f"{len(items)} headlines (last 24h)")
    for it in items:
        print(f"  {it['published'][5:16]}  [{it['source']}] {it['title']}")
