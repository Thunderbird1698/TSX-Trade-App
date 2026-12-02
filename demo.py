"""Offline demo data: the bundled synthetic XIU.TO bars.

Used ONLY when Yahoo Finance is unreachable (or when the user forces demo
mode). Everything is labelled demo in the UI and the API, and the data is
clearly synthetic — it exists so the desk can be tried with no network,
not to pretend live prices exist.
"""

import datetime
import os

import common

SAMPLE_PATH = os.path.join(common.DATA_DIR, "sample_bars_xiu.json")
_cache = {}


def available():
    return os.path.exists(SAMPLE_PATH)


def load():
    if "doc" not in _cache:
        _cache["doc"] = common.load_json(SAMPLE_PATH, {}) or {}
    return _cache["doc"]


def all_intraday_bars():
    """All 5-minute bars across the sample days, oldest first."""
    bars = []
    for day in load().get("intraday_days", []):
        bars.extend(day["bars"])
    return sorted(bars, key=lambda b: b["t"])


def latest_day_bars():
    """5-minute bars of the most recent sample day (the 'today' of demo)."""
    days = load().get("intraday_days", [])
    if not days:
        return []
    return days[-1]["bars"]


def daily_bars():
    """Daily bars built from the sample daily closes (oldest first)."""
    closes = load().get("daily_closes", [])
    out = []
    # spread the closes over weekdays starting 2026-09-01
    dates = []
    cur = datetime.date(2026, 9, 1)
    while len(dates) < len(closes):
        if cur.weekday() < 5:
            dates.append(cur)
        cur += datetime.timedelta(days=1)
    for date, c in zip(dates, closes):
        et = datetime.datetime.combine(date, datetime.time(16, 0))
        out.append({"t": common.et_to_epoch(et), "o": c, "h": c, "l": c,
                    "c": c, "v": 1000000})
    return out


def demo_quote():
    closes = load().get("daily_closes", [])
    if len(closes) < 2:
        return None
    last, prev = closes[-1], closes[-2]
    return {"ticker": "XIU.TO", "price": common.round2(last),
            "prev_close": common.round2(prev),
            "change_pct": common.round2((last / prev - 1) * 100),
            "asof": "demo data"}
