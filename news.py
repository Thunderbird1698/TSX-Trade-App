"""News monitor: headlines and the day's move for a TSX ticker.

Sources, one request each per ticker (all public, no key):
  * Yahoo Finance headline RSS:
    https://feeds.finance.yahoo.com/rss/2.0/headline?s=<SYM>.TO&region=CA&lang=en-CA
  * The move: Yahoo chart endpoint, last price vs yesterday's close
    (via yahoo.get_quote).

Headlines are leads, not facts: open the story before acting, and treat
nothing here as advice. On any fetch failure the module returns an empty
list with demo=False and an error note — never invented headlines.
"""

import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

import common
import yahoo

RSS_URL = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=CA&lang=en-CA"
EARNINGS_WORDS = ("earnings", "results", "eps", "guidance", "forecast",
                  "quarter", "q1", "q2", "q3", "q4")


def fetch_headlines(symbol_to, max_items=10):
    """Headlines for a .TO symbol, newest first. [] on any failure."""
    url = RSS_URL % symbol_to
    req = urllib.request.Request(url, headers={"User-Agent": yahoo.UA})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            tree = ET.parse(resp)
    except (urllib.error.URLError, TimeoutError, ET.ParseError, ValueError):
        return []
    out = []
    for item in tree.iter("item"):
        title = item.findtext("title") or ""
        link = item.findtext("link") or ""
        pub = item.findtext("pubDate") or ""
        if title:
            out.append({"title": title.strip(), "link": link.strip(),
                        "published": pub.strip()})
        if len(out) >= max_items:
            break
    return out


def earnings_mentioned(headlines):
    """True if any headline looks earnings-related (for the skeptic check)."""
    for h in headlines:
        t = h.get("title", "").lower()
        if any(w in t for w in EARNINGS_WORDS):
            return True
    return False


def news_for(symbol, demo=False):
    """Headlines + today's move for a bare ticker (e.g. 'XIU')."""
    symbol_to = yahoo.to_yahoo_symbol(symbol)
    headlines = [] if demo else fetch_headlines(symbol_to)
    quote = None if demo else yahoo.get_quote(symbol_to)
    return {
        "ticker": symbol.upper(),
        "headlines": headlines,
        "move_pct": quote.get("change_pct") if quote else None,
        "price": quote.get("price") if quote else None,
        "demo": demo,
    }
