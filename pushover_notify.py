"""Pushover notifications for the TSX paper-trading desk.

Standard library only. Secrets are read from environment variables, never
from the repo or config file:

    PUSHOVER_USER_KEY    your Pushover user/group key
    PUSHOVER_APP_TOKEN   API token for your Pushover application
                         (PUSHOVER_API_TOKEN is accepted as an alias)

The desk only sends a ranked candidate list. It never places an order;
the user still reviews the plan in the desk and records any paper trade
manually.
"""

import hashlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://api.pushover.net/1/messages.json"
MAX_MESSAGE_CHARS = 1024

SETUP_WEIGHTS = {
    "breakout_20d": 30,
    "bull_flag": 24,
    "reclaim_ma20": 18,
    "oversold_bounce": 14,
    "oversold": 6,
}


class PushoverError(Exception):
    """Raised when Pushover is not configured or rejects a message."""


def credentials(env=None):
    """Return (user_key, app_token) from the environment."""
    env = os.environ if env is None else env
    user_key = (env.get("PUSHOVER_USER_KEY") or "").strip()
    app_token = (env.get("PUSHOVER_APP_TOKEN")
                 or env.get("PUSHOVER_API_TOKEN") or "").strip()
    return user_key, app_token


def missing_credentials(env=None):
    user_key, app_token = credentials(env)
    missing = []
    if not user_key:
        missing.append("PUSHOVER_USER_KEY")
    if not app_token:
        missing.append("PUSHOVER_APP_TOKEN")
    return missing


def configured(env=None):
    return not missing_credentials(env)


def score_candidate(candidate):
    """Transparent ranking score for one scan/plan candidate.

    Higher is better. Triggered opening-range breakouts rank first, then
    stronger daily setups and healthier volume. A plan that cannot be
    sized or does not pass the risk check is pushed far down the list;
    the server filters those out before notifying.
    """
    score = 0.0
    orb = candidate.get("orb") or candidate.get("entry_state")
    if orb == "triggered":
        score += 100
    elif orb == "waiting":
        score += 35
    elif orb in ("expired", "no_range", "no_data"):
        score -= 100

    for setup in candidate.get("setups") or []:
        score += SETUP_WEIGHTS.get(setup, 5)

    volume_ratio = candidate.get("volume_ratio")
    if volume_ratio is not None:
        score += min(float(volume_ratio), 3.0) * 8
        if float(volume_ratio) < 0.5:
            score -= 10

    rsi = candidate.get("rsi")
    if rsi is not None:
        rsi = float(rsi)
        if 50 <= rsi <= 70:
            score += 10
        elif 40 <= rsi < 50 or 70 < rsi <= 75:
            score += 4
        elif rsi > 80:
            score -= 15
        elif rsi < 25:
            score -= 5

    sizing = candidate.get("sizing") or {}
    if sizing:
        if int(sizing.get("shares") or 0) <= 0:
            score -= 1000
        else:
            score += 10

    risk = candidate.get("risk") or {}
    if risk:
        if risk.get("verdict") == "PASS":
            score += 25
        else:
            score -= 1000
        score -= 6 * len(risk.get("warnings") or [])

    return round(score, 2)


def rank_candidates(candidates, limit=5):
    """Return the top candidates with a score attached, best first."""
    ranked = []
    for candidate in candidates:
        item = dict(candidate)
        item["score"] = score_candidate(item)
        ranked.append(item)
    ranked.sort(key=lambda c: (-c["score"], c.get("ticker", "")))
    return ranked[:int(limit)]


def candidate_signature(candidates):
    """Stable fingerprint of a candidate list for change detection."""
    core = []
    for c in candidates:
        plan = c.get("plan") or {}
        sizing = c.get("sizing") or {}
        core.append([
            c.get("ticker"),
            c.get("entry_state") or c.get("orb"),
            ",".join(c.get("setups") or []),
            plan.get("entry"), plan.get("stop"), plan.get("target"),
            sizing.get("shares"),
        ])
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _money(value):
    try:
        return "$%.2f" % float(value)
    except (TypeError, ValueError):
        return "$?"


def format_message(candidates, asof_label):
    """Format the top candidates as a short Pushover message."""
    lines = [
        "Top %d paper candidates — %s" % (len(candidates), asof_label),
        "Review in the desk before buying. Paper only.",
    ]
    for i, c in enumerate(candidates, 1):
        plan = c.get("plan") or {}
        sizing = c.get("sizing") or {}
        state = (c.get("entry_state") or c.get("orb") or "").upper()
        setups = ", ".join(c.get("setups") or []) or "setup"
        line = "%d. %s %s %s (%s)" % (
            i, c.get("ticker", "?"), _money(c.get("price")), state, setups)
        if plan:
            line += " | entry %s stop %s target %s" % (
                _money(plan.get("entry")), _money(plan.get("stop")),
                _money(plan.get("target")))
        if sizing.get("shares"):
            line += " | %s sh, max loss %s" % (
                sizing.get("shares"), _money(sizing.get("max_loss")))
        warnings = (c.get("risk") or {}).get("warnings") or []
        if warnings:
            line += " | %d warning%s" % (len(warnings),
                                         "" if len(warnings) == 1 else "s")
        lines.append(line)
    message = "\n".join(lines)
    if len(message) > MAX_MESSAGE_CHARS:
        message = message[:MAX_MESSAGE_CHARS - 1].rstrip() + "…"
    return message


def send_pushover(message, title="TSX Paper-Trading Desk", priority=0,
                  sound=None, device=None, env=None, opener=None,
                  timeout=15):
    """Send one Pushover message. Returns Pushover's parsed JSON reply.

    Raises PushoverError with a plain-language reason on failure. Secret
    values are never included in error messages.
    """
    user_key, app_token = credentials(env)
    missing = missing_credentials(env)
    if missing:
        raise PushoverError(
            "Pushover is not configured: set %s in the environment"
            % " and ".join(missing))

    payload = {
        "token": app_token,
        "user": user_key,
        "message": str(message)[:MAX_MESSAGE_CHARS],
        "title": str(title)[:250],
        "priority": str(int(priority)),
    }
    if sound:
        payload["sound"] = str(sound)
    if device:
        payload["device"] = str(device)

    data = urllib.parse.urlencode(payload).encode("utf-8")
    request = urllib.request.Request(
        API_URL, data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    open_url = opener or urllib.request.urlopen
    try:
        with open_url(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            parsed = json.loads(exc.read().decode("utf-8", "replace"))
            errors = parsed.get("errors") or []
            if errors:
                detail = ": " + "; ".join(str(e) for e in errors)
        except Exception:
            pass
        raise PushoverError("Pushover rejected the message (HTTP %s)%s"
                            % (exc.code, detail))
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PushoverError("Could not reach Pushover: %s" % exc)

    try:
        parsed = json.loads(body)
    except ValueError:
        raise PushoverError("Pushover returned an unreadable response")
    if parsed.get("status") != 1:
        errors = parsed.get("errors") or ["unknown error"]
        raise PushoverError("Pushover rejected the message: %s"
                            % "; ".join(str(e) for e in errors))
    return parsed
