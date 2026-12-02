"""Paper broker: order tickets, your yes, and the paper trade log.

This module NEVER places a real order. It contains no broker credentials,
no broker network calls, and no imports capable of talking to a broker —
only json, hashlib, os, datetime and re. There is no live mode in this app
at all: every order is paper, settled against the local portfolio file.

The flow, every time, for every order:
  1. propose() — writes the order with the risk verdict. An order is READY
     only if risk passed THIS exact order today (matched by fingerprint).
  2. approve() — records your explicit yes, word for word. Only a reply
     that starts with "yes", names no other stock or amount, and carries no
     condition counts. "sure", "ok", "yes to all" are refused.
  3. fill() — records the paper fill at the price you confirm in the UI:
     updates portfolio.json (cash and positions) and appends the trade to
     trades.json (and trades.csv on export).

A failed or denied order is never retried without a new risk check and a
new yes. A fill can only follow an approval recorded today.
"""

import datetime
import hashlib
import json
import os
import re

import common

STATE_PATH = os.path.join(common.STATE_DIR, "broker.json")
PORTFOLIO_PATH = os.path.join(common.DATA_DIR, "portfolio.json")
TRADES_PATH = os.path.join(common.DATA_DIR, "trades.json")

YES_WORDS = ("yes", "y")
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "them",
               "both", "batch", "each"}
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but",
               "maybe", "later", "hold", "unless", "if"}

ORDER_FIELDS = ("ticker", "side", "qty", "type", "time_in_force",
                "limit_price", "entry", "stop", "target", "kind")


def fingerprint(order):
    """Identifies the exact order: same fields, same values, same hash."""
    core = {k: order[k] for k in ORDER_FIELDS if k in order and order[k] is not None}
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _load_state():
    return common.load_json(STATE_PATH, {"orders": []}) or {"orders": []}


def _save_state(state):
    common.save_json(STATE_PATH, state)


def _today():
    return common.et_today().isoformat()


def _amount_numbers(order):
    nums = []
    for k in ("qty", "entry", "stop", "target", "limit_price"):
        if order.get(k) is not None:
            try:
                nums.append(float(order[k]))
            except (TypeError, ValueError):
                pass
    return nums


def parse_yes(reply, order, batch_symbols=()):
    """Is this reply an explicit yes for THIS one order? (ok, why)."""
    raw = (reply or "").strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] not in YES_WORDS:
        return False, 'only a reply that starts with "yes" counts (not ok, sure, go, do it)'
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order at a time, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    sym = str(order.get("ticker", "")).upper()
    tokens = set(re.findall(r"[A-Z][A-Z.\-]{0,6}", raw.upper()))
    others = {s.upper() for s in batch_symbols} - {sym}
    named = tokens & others
    if named:
        return False, "the reply names %s, but this order is for %s" % (
            ", ".join(sorted(named)), sym)
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", raw)]
    if nums:
        want = _amount_numbers(order)
        if not any(abs(n - w) < 0.005 for n in nums for w in want):
            return False, "the reply says %s, but this order is %s" % (
                ", ".join(str(n) for n in nums), render_plain(order))
    return True, "explicit yes for %s" % render_plain(order)


def render_plain(order):
    """The ticket in plain words, one line."""
    side = str(order.get("side", "")).upper()
    sym = order.get("ticker", "?")
    qty = order.get("qty", "?")
    typ = str(order.get("type", "market"))
    parts = ["%s %s %s, %s, good for today" % (side, qty, sym, typ)]
    if order.get("stop") is not None:
        parts.append("stop-loss %.2f" % float(order["stop"]))
    if order.get("target") is not None:
        parts.append("take-profit %.2f" % float(order["target"]))
    if order.get("stop") is not None and order.get("entry") is not None:
        loss = float(qty) * (float(order["entry"]) - float(order["stop"])) \
            if str(qty).replace(".", "").isdigit() else None
        if loss is not None:
            parts.append("max loss about $%.2f if the stop fills at %.2f "
                         "(it can fill worse in a fast market)"
                         % (loss, float(order["stop"])))
    return " / ".join(parts)


def render_ticket(order, risk_result, cfg):
    """Full ticket text: PAPER account, the plain ticket, the verdict."""
    paper = "PAPER account — no real money, no broker"
    lines = ["ORDER — %s, %s" % (paper, "TSX, CAD")]
    lines.append("  " + render_plain(order))
    if order.get("why"):
        lines.append("  why: " + order["why"])
    lines.append("  risk: %s" % risk_result.get("verdict", "?"))
    for r in risk_result.get("reasons", []):
        lines.append("  blocked: " + r)
    for w in risk_result.get("warnings", []):
        lines.append("  note: " + w)
    lines.append('  Reply "yes" to record this one paper trade, or "no" to skip it.')
    return "\n".join(lines)


def propose(order, risk_result):
    """Store a proposed order with its risk verdict. Returns the record."""
    state = _load_state()
    fp = fingerprint(order)
    rec = {
        "fingerprint": fp,
        "date": _today(),
        "at": common.et_now().isoformat(timespec="seconds"),
        "order": {k: order.get(k) for k in ORDER_FIELDS if order.get(k) is not None},
        "why": order.get("why", ""),
        "verdict": risk_result.get("verdict"),
        "reasons": risk_result.get("reasons", []),
        "warnings": risk_result.get("warnings", []),
        "status": "proposed",
        "ready": risk_result.get("verdict") == "PASS",
    }
    rec["order"]["ticker"] = str(order.get("ticker", "")).upper()
    state["orders"].append(rec)
    _save_state(state)
    return rec


def get_order(fp):
    state = _load_state()
    for rec in state["orders"]:
        if rec.get("fingerprint") == fp:
            return rec
    return None


def list_orders(today_only=False):
    state = _load_state()
    orders = state.get("orders", [])
    if today_only:
        orders = [o for o in orders if o.get("date") == _today()]
    return orders


def approve(fp, reply):
    """Record an explicit yes. Returns (ok, message)."""
    state = _load_state()
    rec = None
    for r in state["orders"]:
        if r.get("fingerprint") == fp and r.get("date") == _today():
            rec = r
    if rec is None:
        return False, "no proposed order with that fingerprint today"
    if not rec.get("ready"):
        return False, "order is not READY: " + "; ".join(rec.get("reasons", []))
    if rec.get("status") not in ("proposed",):
        return False, "order already decided: %s" % rec.get("status")
    others = [o["order"].get("ticker", "") for o in state["orders"]
              if o.get("fingerprint") != fp]
    ok, why = parse_yes(reply, rec["order"], others)
    if not ok:
        return False, "Not recorded: %s" % why
    rec["status"] = "approved"
    rec["reply"] = reply
    rec["approved_at"] = common.et_now().isoformat(timespec="seconds")
    _save_state(state)
    return True, "Recorded your yes for: %s" % render_plain(rec["order"])


def decline(fp, reply="no"):
    state = _load_state()
    for rec in state["orders"]:
        if rec.get("fingerprint") == fp and rec.get("date") == _today():
            rec["status"] = "declined"
            rec["reply"] = reply
            _save_state(state)
            return True, "Recorded: you said no. Nothing was sent."
    return False, "no proposed order with that fingerprint today"


# ---------------------------------------------------------------- portfolio

def load_portfolio(cfg):
    pf = common.load_json(PORTFOLIO_PATH)
    if not pf:
        pf = {"cash": float(cfg.get("account_start_cad", 100.0)),
              "positions": [], "created": _today()}
        common.save_json(PORTFOLIO_PATH, pf)
    return pf


def save_portfolio(pf):
    common.save_json(PORTFOLIO_PATH, pf)


def load_trades():
    return common.load_json(TRADES_PATH, []) or []


def account_value(pf, prices=None):
    """Cash + market value of positions. prices: {ticker: last price}."""
    prices = prices or {}
    total = float(pf.get("cash", 0))
    for p in pf.get("positions", []):
        price = prices.get(p["ticker"], p.get("avg_cost", 0))
        total += float(p.get("shares", 0)) * float(price)
    return common.round2(total)


def fill(fp, price, note=""):
    """Record a paper fill for an approved order.

    Updates the portfolio (cash and positions, FIFO cost lots) and appends
    the trade to trades.json. Returns (ok, trade_record_or_message).
    A fill can only follow an approval recorded today.
    """
    state = _load_state()
    rec = None
    for r in state["orders"]:
        if r.get("fingerprint") == fp and r.get("date") == _today():
            rec = r
    if rec is None:
        return False, "no proposed order with that fingerprint today"
    if rec.get("status") != "approved":
        return False, "a fill needs an approval first (status: %s)" % rec.get("status")
    order = rec["order"]
    cfg = common.load_json(os.path.join(common.DATA_DIR, "config.json"), {})
    pf = load_portfolio(cfg)
    side = str(order.get("side", "")).lower()
    qty = float(order.get("qty", 0))
    price = float(price)
    if qty <= 0 or price <= 0:
        return False, "a fill needs a positive qty and price"
    sym = str(order.get("ticker", "")).upper()
    cost = common.round2(qty * price)
    now = common.et_now().isoformat(timespec="seconds")
    today = _today()
    pos = None
    for p in pf.setdefault("positions", []):
        if p.get("ticker") == sym:
            pos = p
    realized = 0.0
    if side == "buy":
        if pf["cash"] < cost:
            return False, "not enough cash for a $%.2f fill" % cost
        if pos is None:
            pos = {"ticker": sym, "shares": 0.0, "lots": []}
            pf["positions"].append(pos)
        lots = pos.setdefault("lots", [])
        lots.append({"date": today, "shares": qty, "cost": cost})
        pos["shares"] = common.round2(float(pos.get("shares", 0)) + qty)
        pf["cash"] = common.round2(float(pf.get("cash", 0)) - cost)
    else:
        if pos is None or float(pos.get("shares", 0)) + 1e-9 < qty:
            return False, "cannot sell %g %s — the portfolio holds %g" % (
                qty, sym, float(pos.get("shares", 0)) if pos else 0)
        left = qty
        for lot in sorted(pos.get("lots", []), key=lambda l: l.get("date", "")):
            if left <= 1e-9:
                break
            take = min(left, float(lot["shares"]))
            per = float(lot["cost"]) / float(lot["shares"]) if float(lot["shares"]) else 0
            realized += take * (price - per)
            lot["cost"] = common.round2(float(lot["cost"]) - per * take)
            lot["shares"] = common.round2(float(lot["shares"]) - take)
            left -= take
        pos["lots"] = [l for l in pos.get("lots", []) if float(l["shares"]) > 1e-9]
        pos["shares"] = common.round2(float(pos.get("shares", 0)) - qty)
        if pos["shares"] <= 1e-9:
            pf["positions"].remove(pos)
        pf["cash"] = common.round2(float(pf.get("cash", 0)) + cost)
    save_portfolio(pf)
    trade = {
        "date": today, "at": now, "ticker": sym, "side": side,
        "qty": qty, "price": common.round2(price), "cost": cost,
        "entry": order.get("entry"), "stop": order.get("stop"),
        "target": order.get("target"),
        "realized_pl": common.round2(realized) if side == "sell" else None,
        "fingerprint": fp, "note": note,
    }
    trades = load_trades()
    trades.append(trade)
    common.save_json(TRADES_PATH, trades)
    rec["status"] = "filled"
    rec["filled_price"] = common.round2(price)
    rec["filled_at"] = now
    _save_state(state)
    return True, trade


def trades_today():
    return [t for t in load_trades() if t.get("date") == _today()]


def daily_realized_loss():
    """Today's realized losses (positive number), 0 if none."""
    loss = 0.0
    for t in trades_today():
        pl = t.get("realized_pl")
        if pl is not None and pl < 0:
            loss += -pl
    return common.round2(loss)


def export_csv():
    """trades.json -> CSV text (header + one row per trade)."""
    rows = ["date,time,ticker,side,qty,price,cost,realized_pl,stop,target,note"]
    for t in load_trades():
        rows.append(",".join(str(t.get(k, "")) for k in
                             ("date", "at", "ticker", "side", "qty", "price",
                              "cost", "realized_pl", "stop", "target", "note")))
    return "\n".join(rows) + "\n"
