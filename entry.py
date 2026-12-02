"""Entry timer: watches a setup bar by bar and says when to get in.

The rule is the opening-range breakout: the entry triggers on the first
completed 5-minute bar that closes above the range high. A bar counts only
once its 5-minute window has fully ended, so a forming bar can never
trigger an entry. After 15:30 ET the entry window is closed (expired).

This module is deliberately small: it answers one question — waiting,
triggered, or expired — and leaves the plan (stop/target) to exit.py.
"""

import datetime

import common
import scanner


def check_entry(bars, range_high, now=None, or_minutes=15):
    """Check the entry against a list of 5-minute bars.

    bars: dicts with "t" (epoch) and "c" (close). range_high: the opening
    range high. Returns {"status", "trigger", "last_price", "last_bar_time"}.
    """
    now = now or common.et_now()
    if not bars:
        return {"status": "no_data", "trigger": None, "last_price": None,
                "last_bar_time": None}
    last = bars[-1]
    last_et = common.et_from_epoch(last["t"])
    status = "waiting"
    trigger = None
    for b in bars:
        et = common.et_from_epoch(b["t"])
        bar_end = et + datetime.timedelta(minutes=5)
        if bar_end > now and et.date() == now.date():
            continue  # still forming; never triggers
        if b["c"] > range_high:
            status = "triggered"
            trigger = {"time": et.isoformat(timespec="minutes"),
                       "price": common.round2(b["c"])}
            break
    if status == "waiting":
        window_end = datetime.time(15, 30)
        if now.time() >= window_end and now.date() == last_et.date():
            status = "expired"
    return {"status": status, "trigger": trigger,
            "last_price": common.round2(last["c"]),
            "last_bar_time": last_et.isoformat(timespec="minutes")}


def watch(bars, range_high):
    """Convenience wrapper: same as check_entry with the default clock."""
    return check_entry(bars, range_high)


def entry_summary(bars, or_minutes=15):
    """One-call helper: compute the range and the entry status together."""
    rng = scanner.orb_range(bars, or_minutes)
    if rng is None:
        return {"status": "no_range", "range": None, "trigger": None,
                "last_price": bars[-1]["c"] if bars else None}
    out = check_entry(bars, rng["high"])
    out["range"] = {"high": common.round2(rng["high"]),
                    "low": common.round2(rng["low"])}
    return out
