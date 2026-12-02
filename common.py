"""Shared helpers for the TSX paper-trading desk.

Standard library only. Two jobs:
  * Eastern Time helpers (TSX trades 09:30-16:00 ET; flat by 15:55 ET).
    We compute the UTC offset by hand (US/Canada DST rule) so the app works
    on a bare Python install with no tz database dependency.
  * Small JSON file helpers (atomic writes, tolerant reads).

No network code lives here.
"""

import datetime
import json
import os

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(ROOT, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
STATE_DIR = os.path.join(DATA_DIR, "state")


def _nth_weekday(year, month, weekday, n):
    """Date of the nth `weekday` (Mon=0..Sun=6) in a month."""
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(weekday - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def eastern_offset_hours(utc_dt):
    """UTC offset for Toronto/New York time: -4 in daylight time, -5 otherwise.

    DST runs from 2:00 a.m. local on the second Sunday of March to
    2:00 a.m. local on the first Sunday of November.
    """
    y = utc_dt.year
    # 2:00 EST == 07:00 UTC; 2:00 EDT == 06:00 UTC.
    start = datetime.datetime.combine(_nth_weekday(y, 3, 6, 2), datetime.time(7, 0))
    end = datetime.datetime.combine(_nth_weekday(y, 11, 6, 1), datetime.time(6, 0))
    naive = utc_dt.replace(tzinfo=None)
    return -4 if start <= naive < end else -5


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def et_now():
    """Current time as a naive datetime in Eastern Time."""
    utc = utcnow()
    return utc + datetime.timedelta(hours=eastern_offset_hours(utc))


def et_from_epoch(epoch):
    """Epoch seconds (UTC) -> naive Eastern Time datetime."""
    utc = datetime.datetime.fromtimestamp(epoch, tz=datetime.timezone.utc).replace(tzinfo=None)
    return utc + datetime.timedelta(hours=eastern_offset_hours(utc))


def et_today():
    return et_now().date()


def et_to_epoch(et_dt):
    """Naive Eastern Time datetime -> epoch seconds (UTC)."""
    for off in (-4, -5):
        utc = et_dt - datetime.timedelta(hours=off)
        if eastern_offset_hours(utc) == off:
            return int(utc.replace(tzinfo=datetime.timezone.utc).timestamp())
    return int((et_dt + datetime.timedelta(hours=5)).replace(
        tzinfo=datetime.timezone.utc).timestamp())


def hhmm(dt):
    return "%02d:%02d" % (dt.hour, dt.minute)


def is_market_open(now=None):
    """True during TSX regular session, Mon-Fri 09:30-16:00 ET."""
    now = now or et_now()
    if now.weekday() >= 5:
        return False
    return datetime.time(9, 30) <= now.time() < datetime.time(16, 0)


def in_entry_window(now, cfg):
    """True between cfg no_entries_before and no_entries_after (ET, weekdays)."""
    now = now or et_now()
    if now.weekday() >= 5:
        return False
    lo = datetime.time(*[int(x) for x in cfg["no_entries_before"].split(":")])
    hi = datetime.time(*[int(x) for x in cfg["no_entries_after"].split(":")])
    return lo <= now.time() <= hi


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    """Atomic-ish JSON write: write temp file, then replace."""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def round2(x):
    return round(float(x) + 1e-9, 2)
