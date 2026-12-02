"""Yahoo Finance data layer (public endpoints, no API key, no signup).

Tickers use the .TO suffix (XIU.TO). Two endpoints, both free and unofficial:
  * chart:  https://query2.finance.yahoo.com/v8/finance/chart/<SYM>.TO
  * RSS:    https://feeds.finance.yahoo.com/rss/2.0/headline?s=<SYM>.TO
            (used by news.py; the fetch helper lives there)

Rules of this module:
  * Standard library only (urllib). Polite: a short pause between requests,
    query2 first, query1 as a fallback on 429/5xx, one retry after a pause.
  * Disk cache under data/cache/ with a TTL, so a scan does not hammer Yahoo.
  * On ANY failure it returns None instead of raising, and the caller falls
    back to demo/sample data. Live prices are never invented — a failed fetch
    is reported as "data unavailable", never faked.
"""

import json
import os
import time
import urllib.error
import urllib.request

import common

UA = "Mozilla/5.0 (compatible; tsx-trader-desk/1.0; paper trading, no orders)"
CHART_URLS = (
    "https://query2.finance.yahoo.com/v8/finance/chart/%s",
    "https://query1.finance.yahoo.com/v8/finance/chart/%s",
)
_PAUSE = 0.25          # seconds between requests to Yahoo
_last_call = [0.0]


def _polite_pause():
    now = time.monotonic()
    wait = _PAUSE - (now - _last_call[0])
    if wait > 0:
        time.sleep(wait)
    _last_call[0] = time.monotonic()


def _cache_path(symbol, range_, interval):
    safe = "%s_%s_%s.json" % (symbol.replace(".", "_"), range_, interval)
    return os.path.join(common.CACHE_DIR, safe)


def _cache_get(path, ttl_seconds):
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        if time.time() - doc.get("_cached_at", 0) <= ttl_seconds:
            return doc.get("data")
    except (OSError, ValueError):
        pass
    return None


def _cache_put(path, data):
    try:
        os.makedirs(common.CACHE_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"_cached_at": time.time(), "data": data}, fh)
    except OSError:
        pass


def to_yahoo_symbol(sym):
    """Bare TSX ticker -> Yahoo symbol. Class shares use a dash on Yahoo:
    TECK.B -> TECK-B.TO, RCI.B -> RCI-B.TO."""
    return sym.upper().replace(".", "-") + ".TO"


def fetch_chart(symbol, range_="5d", interval="5m", ttl=300):
    """Raw Yahoo chart JSON for a .TO symbol, or None on any failure.

    symbol: e.g. "XIU.TO". range_/interval: Yahoo values ("5d"/"5m",
    "3mo"/"1d", "60d"/"5m"). ttl: cache lifetime in seconds.
    """
    path = _cache_path(symbol, range_, interval)
    cached = _cache_get(path, ttl)
    if cached is not None:
        return cached
    url = CHART_URLS[0] % symbol + "?range=%s&interval=%s" % (range_, interval)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    data = None
    for attempt, base in enumerate(CHART_URLS):
        if attempt:
            url = base % symbol + "?range=%s&interval=%s" % (range_, interval)
            req = urllib.request.Request(url, headers={"User-Agent": UA})
        _polite_pause()
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.load(resp)
            break
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503) and attempt == 0:
                time.sleep(2)
                continue
            return None
        except (urllib.error.URLError, TimeoutError, ValueError):
            if attempt == 0:
                time.sleep(1)
                continue
            return None
    if not data:
        return None
    try:
        result = data["chart"]["result"][0]
    except (KeyError, IndexError, TypeError):
        return None
    _cache_put(path, result)
    return result


def parse_bars(result):
    """Yahoo chart result -> {"bars": [...], "meta": {...}} or None.

    Bars: {"t": epoch, "o": open, "h": high, "l": low, "c": close, "v": volume}.
    Bars with a null close are dropped (Yahoo pads incomplete intervals).
    """
    if not result:
        return None
    try:
        ts = result["timestamp"]
        quote = result["indicators"]["quote"][0]
        opens, highs = quote["open"], quote["high"]
        lows, closes = quote["low"], quote["close"]
        volumes = quote.get("volume") or [0] * len(ts)
    except (KeyError, IndexError, TypeError):
        return None
    bars = []
    for i, t in enumerate(ts):
        c = closes[i]
        if c is None:
            continue
        bars.append({
            "t": int(t),
            "o": opens[i] if opens[i] is not None else c,
            "h": highs[i] if highs[i] is not None else c,
            "l": lows[i] if lows[i] is not None else c,
            "c": float(c),
            "v": int(volumes[i] or 0),
        })
    if not bars:
        return None
    meta = result.get("meta", {})
    return {"bars": bars, "meta": {
        "symbol": meta.get("symbol"),
        "currency": meta.get("currency", "CAD"),
        "prev_close": meta.get("chartPreviousClose"),
        "regular_price": meta.get("regularMarketPrice"),
    }}


def get_intraday(symbol_to, days="5d"):
    """5-minute bars for a .TO symbol, or None."""
    result = fetch_chart(symbol_to, range_=days, interval="5m", ttl=300)
    return parse_bars(result)


def get_daily(symbol_to):
    """Daily bars (3 months) for a .TO symbol, or None."""
    result = fetch_chart(symbol_to, range_="3mo", interval="1d", ttl=3600)
    return parse_bars(result)


def get_quote(symbol_to):
    """Latest price + previous close, or None.

    Uses the most recent daily bar's close as the price (Yahoo's chart
    endpoint has no separate quote call that stays reliable), plus the
    meta previous close.
    """
    daily = get_daily(symbol_to)
    if not daily or not daily["bars"]:
        return None
    last = daily["bars"][-1]
    prev = daily["meta"].get("prev_close")
    if prev is None and len(daily["bars"]) > 1:
        prev = daily["bars"][-2]["c"]
    return {
        "ticker": symbol_to,
        "price": common.round2(last["c"]),
        "prev_close": common.round2(prev) if prev else None,
        "change_pct": common.round2((last["c"] / prev - 1) * 100) if prev else None,
        "asof": common.et_from_epoch(last["t"]).isoformat(timespec="seconds"),
    }


def yahoo_reachable():
    """Cheap connectivity probe: one cached daily fetch for XIU.TO."""
    return get_daily("XIU.TO") is not None
