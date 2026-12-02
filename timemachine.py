"""Time Machine: replay the rest of the session before risking a dollar.

Two views of the same trade, both built from the stock's own recent bars:
  1. Monte Carlo — from the entry time to the 15:55 flat-by, walk forward
     10,000 times. Each 5-minute step draws a candle return from the pool
     of that same time-of-day slot over the previous sessions. The first
     simulated close to touch the target or the stop ends that replay.
  2. Backtest — run the exact same entry/exit rule on each of the past
     sessions for real: did the setup fire, and if so, target first, stop
     first, or still open at the close?

Both report percentages that sum to 100. This is a simulation, not a
prediction: it is built from the last 60 days of 5-minute bars, and the
future can do things those 60 days never did (an earnings report, a halt,
a headline). Treat the odds as a reality check, never as a promise.

Bars are grouped by Eastern date. A "session" is one trading day's
5-minute bars from 09:30 to 16:00.
"""

import datetime
import random

import common
import scanner

FLAT_BY = datetime.time(15, 55)
SLOTS_PER_DAY = 78  # 09:30-16:00 in 5-minute bars


def _slot_key(et_dt):
    """5-minute slot of the day, e.g. '10:15'."""
    return "%02d:%02d" % (et_dt.hour, et_dt.minute)


def group_sessions(bars):
    """5-minute bars -> {date: [bars sorted by time]} (ET dates)."""
    sessions = {}
    for b in sorted(bars, key=lambda x: x["t"]):
        d = common.et_from_epoch(b["t"]).date()
        sessions.setdefault(d, []).append(b)
    return sessions


def _returns_by_slot(sessions):
    """Pool of per-bar simple returns, keyed by time-of-day slot.

    A bar's return is close/open - 1 (intraday drift within the bar is
    ignored; using closes keeps the simulation honest about what the
    entry/exit rule actually sees).
    """
    pools = {}
    for bars in sessions.values():
        for b in bars:
            o = b.get("o") or b["c"]
            if o:
                pools.setdefault(_slot_key(common.et_from_epoch(b["t"])), []).append(
                    b["c"] / o - 1.0)
    return pools


def _slots_from(start_time):
    """5-minute slots from `start_time` (exclusive) to 15:55 (inclusive)."""
    out = []
    t = datetime.datetime.combine(datetime.date(2000, 1, 1), start_time)
    t += datetime.timedelta(minutes=5)
    end = datetime.time(15, 55)
    while t.time() <= end:
        out.append(_slot_key(t))
        t += datetime.timedelta(minutes=5)
    return out


def monte_carlo(entry, stop, target, sessions, entry_time, n=10000, seed=19):
    """Replay the rest of the session `n` times.

    entry_time: datetime.time of the entry bar. Returns
    {"target_first_pct", "stop_first_pct", "still_open_pct", "sims": n}.
    Percentages always sum to 100.
    """
    rng = random.Random(seed)
    pools = _returns_by_slot(sessions)
    slots = _slots_from(entry_time)
    if not slots:
        return {"target_first_pct": 0.0, "stop_first_pct": 0.0,
                "still_open_pct": 100.0, "sims": n}
    target_n = stop_n = open_n = 0
    for _ in range(n):
        price = float(entry)
        hit = None
        for slot in slots:
            pool = pools.get(slot)
            if not pool:
                continue
            price *= (1.0 + rng.choice(pool))
            if price >= target:
                hit = "target"
                break
            if price <= stop:
                hit = "stop"
                break
        if hit == "target":
            target_n += 1
        elif hit == "stop":
            stop_n += 1
        else:
            open_n += 1
    return {
        "target_first_pct": round(100.0 * target_n / n, 1),
        "stop_first_pct": round(100.0 * stop_n / n, 1),
        "still_open_pct": round(100.0 * open_n / n, 1),
        "sims": n,
    }


def backtest(bars, or_minutes=15, target_r=1.0):
    """Run the ORB rule on every past session in `bars`.

    For each session: compute the opening range, check whether a later bar
    closed above the range high, and if it fired, walk the real bars to see
    whether the target or the stop was touched first (closes only), or the
    trade was still open at 15:55. Returns counts and percentages.
    """
    sessions = group_sessions(bars)
    fired = target_n = stop_n = open_n = 0
    for date in sorted(sessions):
        day = sessions[date]
        rng = scanner.orb_range(day, or_minutes)
        if rng is None:
            continue
        entry = None
        entry_idx = None
        for i, b in enumerate(day):
            et = common.et_from_epoch(b["t"])
            if et < rng["end"]:
                continue
            if b["c"] > rng["high"]:
                entry = b["c"]
                entry_idx = i
                break
        if entry is None:
            continue
        stop = (rng["high"] + rng["low"]) / 2.0
        target = entry + target_r * (entry - stop)
        fired += 1
        result = "open"
        for b in day[entry_idx + 1:]:
            et = common.et_from_epoch(b["t"])
            if et.time() > FLAT_BY:
                break
            if b["c"] >= target:
                result = "target"
                break
            if b["c"] <= stop:
                result = "stop"
                break
        if result == "target":
            target_n += 1
        elif result == "stop":
            stop_n += 1
        else:
            open_n += 1
    pct = lambda x: round(100.0 * x / fired, 1) if fired else 0.0
    return {
        "sessions": len(sessions),
        "fired": fired,
        "target": target_n,
        "stop": stop_n,
        "neither": open_n,
        "target_pct": pct(target_n),
        "stop_pct": pct(stop_n),
        "neither_pct": pct(open_n),
    }


def run(entry, stop, target, bars, entry_time, n=10000, seed=19):
    """Monte Carlo + backtest in one call. Percentages sum to 100."""
    sessions = group_sessions(bars)
    sim = monte_carlo(entry, stop, target, sessions, entry_time, n=n, seed=seed)
    bt = backtest(bars)
    return {"monte_carlo": sim, "backtest": bt}
