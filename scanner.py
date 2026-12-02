"""Scanner: daily setups and opening-range breakouts over the TSX universe.

Standard library only. All math is done on plain lists of closes / bars,
so every function is testable offline with fixture data.

Daily setups (from daily closes, most recent bar last):
  * breakout_20d     last close above every close of the 20 sessions before it
  * bull_flag        up >10% over the 10 sessions before the last 5, then the
                     last 5 closes inside a 5% range
  * reclaim_ma20     closed under the 20-day average, then closed above it
  * oversold         RSI(14) under 30
  * oversold_bounce  RSI(14) was under 30 yesterday, today closed up

Opening-range breakout (ORB, 5-minute bars, first 15 minutes of the session):
  the range is the high/low of the bars from 09:30 to 09:45 ET; a setup
  "fires" when a later completed 5-minute bar closes above the range high.

A scan is a list of charts that match a rule, not a list of stocks to buy.
"""

import datetime

import common

OR_MINUTES_DEFAULT = 15
SESSION_OPEN = datetime.time(9, 30)
SESSION_CLOSE = datetime.time(16, 0)


# ---------------------------------------------------------------- indicators

def sma(values, n):
    """Simple moving average of the last n values, or None if not enough data."""
    if len(values) < n:
        return None
    return sum(values[-n:]) / n


def rsi(closes, period=14):
    """Wilder's RSI. Returns None if fewer than period+1 closes.

    Uses the standard smoothed-average formulation: first average gain/loss
    over the first `period` changes, then Wilder smoothing after that.
    """
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        ch = closes[i] - closes[i - 1]
        gains.append(max(ch, 0.0))
        losses.append(max(-ch, 0.0))
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


# ---------------------------------------------------------------- daily setups

def daily_setups(closes, volumes=None):
    """Detect daily setups from a list of closes (oldest first).

    Returns a list of {"name": ..., "detail": ...}. Empty list if the data
    is too short to judge (needs at least 21 closes for the full set).
    """
    if not closes or len(closes) < 21:
        return []
    out = []
    last = closes[-1]
    prev20 = closes[-21:-1]
    if last > max(prev20):
        out.append({"name": "breakout_20d",
                    "detail": "closed above its 20-day high"})
    # bull flag: strong run, then a tight 5-day coil
    if len(closes) >= 16:
        run_start, run_end = closes[-16], closes[-6]
        coil = closes[-5:]
        if run_end > run_start * 1.10 and (max(coil) - min(coil)) / min(coil) <= 0.05:
            out.append({"name": "bull_flag",
                        "detail": "up >10% then 5 closes inside a 5% range"})
    ma20 = sma(closes[:-1], 20)
    ma20_now = sma(closes, 20)
    if ma20 is not None and ma20_now is not None:
        if closes[-2] < ma20 and last >= ma20_now:
            out.append({"name": "reclaim_ma20",
                        "detail": "reclaimed its 20-day average"})
    r = rsi(closes)
    r_prev = rsi(closes[:-1])
    if r is not None and r < 30:
        out.append({"name": "oversold",
                    "detail": "RSI(14) %.1f, under 30" % r})
    if r_prev is not None and r is not None and r_prev < 30 and last > closes[-2]:
        out.append({"name": "oversold_bounce",
                    "detail": "RSI was under 30 yesterday, closed up today"})
    return out


def avg_volume(volumes, n=20):
    if not volumes or len(volumes) < n:
        return None
    return sum(volumes[-n:]) / n


# ---------------------------------------------------------------- opening range

def _bar_et(bar):
    return common.et_from_epoch(bar["t"])


def orb_range(bars, or_minutes=OR_MINUTES_DEFAULT):
    """High/low of the first `or_minutes` of today's session.

    bars: 5-minute bars (dicts with "t" epoch). Returns
    {"high", "low", "end": datetime} or None if the range bars are missing.
    Only bars from today's ET date are used; a missing range bar (halt, no
    trades) makes the range invalid rather than guessed.
    """
    if not bars:
        return None
    today = common.et_from_epoch(bars[-1]["t"]).date()
    open_dt = datetime.datetime.combine(today, SESSION_OPEN)
    end_dt = open_dt + datetime.timedelta(minutes=or_minutes)
    in_range = [b for b in bars
                if open_dt <= _bar_et(b) < end_dt]
    expected = or_minutes // 5
    if len(in_range) < expected:
        return None
    return {"high": max(b["h"] for b in in_range),
            "low": min(b["l"] for b in in_range),
            "end": end_dt}


def orb_status(bars, or_minutes=OR_MINUTES_DEFAULT):
    """Where an opening-range breakout stands right now.

    Returns {"status": "waiting"|"triggered"|"expired"|"no_range",
             "range": {...}|None, "trigger": {"time", "price"}|None,
             "last_price": float|None}.
    A bar counts only once it is complete (its 5-minute window has ended).
    """
    rng = orb_range(bars, or_minutes)
    last_price = bars[-1]["c"] if bars else None
    if rng is None:
        return {"status": "no_range", "range": None, "trigger": None,
                "last_price": last_price}
    now = common.et_now()
    for b in bars:
        et = _bar_et(b)
        if et < rng["end"]:
            continue
        # bar start + 5 min must be <= now to count as complete
        if et + datetime.timedelta(minutes=5) > now and et.date() == now.date():
            continue
        if b["c"] > rng["high"]:
            return {"status": "triggered", "range": rng,
                    "trigger": {"time": et.isoformat(timespec="minutes"),
                                "price": common.round2(b["c"])},
                    "last_price": last_price}
    if now.time() >= datetime.time(15, 30) and now.date() == common.et_from_epoch(bars[-1]["t"]).date():
        return {"status": "expired", "range": rng, "trigger": None,
                "last_price": last_price}
    return {"status": "waiting", "range": rng, "trigger": None,
            "last_price": last_price}


# ---------------------------------------------------------------- universe scan

def scan_ticker(symbol, daily, intraday=None):
    """Scan one ticker. daily/intraday are parsed bar dicts (or None).

    Returns a result dict with daily setups, ORB status, RSI and volume.
    """
    closes = [b["c"] for b in daily["bars"]] if daily else []
    volumes = [b["v"] for b in daily["bars"]] if daily else []
    setups = daily_setups(closes, volumes) if closes else []
    r = rsi(closes)
    av = avg_volume(volumes)
    last_vol = volumes[-1] if volumes else None
    orb = None
    if intraday and intraday.get("bars"):
        orb = orb_status(intraday["bars"])
    price = closes[-1] if closes else None
    return {
        "ticker": symbol,
        "price": common.round2(price) if price is not None else None,
        "setups": [s["name"] for s in setups],
        "setup_detail": {s["name"]: s["detail"] for s in setups},
        "rsi": common.round2(r) if r is not None else None,
        "volume": last_vol,
        "avg_volume_20d": common.round2(av) if av is not None else None,
        "volume_ratio": common.round2(last_vol / av) if (av and last_vol) else None,
        "orb": orb["status"] if orb else None,
        "range_high": common.round2(orb["range"]["high"]) if orb and orb.get("range") else None,
        "range_low": common.round2(orb["range"]["low"]) if orb and orb.get("range") else None,
    }
