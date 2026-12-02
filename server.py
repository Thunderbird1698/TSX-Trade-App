"""HTTP server for the TSX paper-trading desk.

Python 3.8+ standard library only (http.server). Serves the single-page
frontend and a JSON API on http://127.0.0.1:8000.

    python3 server.py            # then open http://127.0.0.1:8000

Paper trading only: there is no broker integration anywhere in this app,
no live mode, and no order can leave the machine. All state lives in
local JSON files under data/.

API routes (all JSON unless noted):
  GET  /                        frontend
  GET  /api/health              status, demo mode, market clock
  GET  /api/universe            curated TSX universe
  GET  /api/quote?ticker=XIU    last price, prev close, change %
  GET  /api/scan                daily setups (+ ORB for tickers with setups)
  GET  /api/plan?ticker=XIU     entry/stop/target, sizing, risk verdict
  GET  /api/simulate?ticker=XIU Monte Carlo + backtest for the plan
  GET  /api/news?ticker=XIU     headlines + today's move
  GET  /api/portfolio           cash, positions, account value, guardrails
  POST /api/portfolio           {"reset": true} restarts the paper account
  GET  /api/orders              proposed orders (today first)
  POST /api/orders              propose an order (runs the risk check)
  POST /api/orders/approve      {"fingerprint", "reply": "yes"} — records yes
  POST /api/orders/decline      {"fingerprint", "reply": "no"}
  POST /api/orders/fill         {"fingerprint", "price": ...} — paper fill
  GET  /api/trades              paper trade log
  GET  /api/trades.csv          the same log as CSV (download)
  GET  /api/config              guardrails
  POST /api/config              update guardrails
  GET  /api/alerts              stored price alerts
  POST /api/alerts              {"ticker", "kind", "price"} — add an alert
  GET  /api/alerts/check        check alerts against latest prices
  GET  /api/notify/status       Pushover scheduler status (no secrets)
  POST /api/notify/test         send a Pushover test notification
  POST /api/notify/run          scan now and send the top candidates

Pushover scheduler: when PUSHOVER_USER_KEY and PUSHOVER_APP_TOKEN are set
in the environment, the server scans every configured interval (default
10 minutes) during the entry window and sends the top paper candidates
(default top 5, only when the list changes). Secrets are never read from
the config file.

Demo mode: if Yahoo Finance is unreachable, the app serves the bundled
synthetic XIU.TO sample bars and labels every response demo=true. Live
prices are never invented — a failed fetch is "data unavailable".
"""

import datetime
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import broker
import budget
import common
import demo
import entry as entry_mod
import exit as exit_mod
import news as news_mod
import pushover_notify
import risk as risk_mod
import scanner
import timemachine
import yahoo

VERSION = "1.1.0"
HOST, PORT = "127.0.0.1", 8000

CONFIG_PATH = os.path.join(common.DATA_DIR, "config.json")
UNIVERSE_PATH = os.path.join(common.DATA_DIR, "universe.json")
ALERTS_PATH = os.path.join(common.STATE_DIR, "alerts.json")
NOTIFY_STATE_PATH = os.path.join(common.STATE_DIR, "pushover.json")

_demo_probe = {"at": 0.0, "ok": None}
_notify_lock = threading.Lock()
_notify_thread = None
_notify_stop = threading.Event()
_notify_state = {
    "running": False,
    "last_scan_at": None,
    "last_sent_at": None,
    "last_signature": None,
    "last_top": [],
    "last_result": None,
    "last_error": None,
}


def load_config():
    cfg = common.load_json(CONFIG_PATH, {}) or {}
    defaults = {"account_start_cad": 100.0, "account_floor_cad": 70.0,
                "max_loss_per_trade_cad": 2.0, "max_daily_loss_cad": 10.0,
                "max_trades_per_day": 3, "min_reward_risk": 1.0,
                "max_position_pct": 75.0, "cash_buffer_pct": 10.0,
                "no_entries_before": "09:45", "no_entries_after": "15:30",
                "flat_by": "15:55", "opening_range_minutes": 15,
                "paper": True, "whole_shares_only": True,
                "allow_options": False, "allow_margin": False,
                "allow_short": False,
                "pushover_enabled": True,
                "pushover_interval_minutes": 10,
                "pushover_top_n": 5,
                "pushover_only_on_change": True,
                "pushover_priority": 0,
                "pushover_sound": "",
                "pushover_device": ""}
    defaults.update(cfg)
    return defaults


def is_demo():
    """True when Yahoo is unreachable (or TSX_DEMO=1). Cached 10 minutes."""
    if os.environ.get("TSX_DEMO") == "1":
        return True
    now = time.time()
    if now - _demo_probe["at"] > 600 or _demo_probe["ok"] is None:
        _demo_probe["ok"] = yahoo.yahoo_reachable()
        _demo_probe["at"] = now
    return not _demo_probe["ok"]


def load_universe():
    doc = common.load_json(UNIVERSE_PATH, {}) or {}
    return doc.get("tickers", [])


def valid_ticker(sym):
    return bool(re.fullmatch(r"[A-Z][A-Z0-9]{0,5}(\.[A-Z])?", (sym or "").upper()))


def yahoo_symbol(sym):
    return yahoo.to_yahoo_symbol(sym)


def get_daily_bars(sym, demo_mode):
    if demo_mode:
        if sym.upper() == "XIU":
            return {"bars": demo.daily_bars(),
                    "meta": {"symbol": "XIU.TO", "currency": "CAD"}}
        return None
    return yahoo.get_daily(yahoo_symbol(sym))


def get_intraday_bars(sym, demo_mode, days="5d"):
    if demo_mode:
        if sym.upper() == "XIU":
            return {"bars": demo.latest_day_bars(),
                    "meta": {"symbol": "XIU.TO", "currency": "CAD"}}
        return None
    return yahoo.get_intraday(yahoo_symbol(sym), days=days)


def get_all_intraday_bars(sym, demo_mode):
    """All available 5-min bars (for the Time Machine)."""
    if demo_mode:
        if sym.upper() == "XIU":
            return {"bars": demo.all_intraday_bars(),
                    "meta": {"symbol": "XIU.TO", "currency": "CAD"}}
        return None
    return yahoo.get_intraday(yahoo_symbol(sym), days="60d")


def last_prices(symbols, demo_mode):
    """Best-effort last prices for position valuation (cached quotes)."""
    out = {}
    for sym in symbols:
        if demo_mode:
            if sym.upper() == "XIU":
                q = demo.demo_quote()
                if q:
                    out[sym] = q["price"]
            continue
        q = yahoo.get_quote(yahoo_symbol(sym))
        if q:
            out[sym] = q["price"]
    return out


def portfolio_view(cfg, demo_mode):
    pf = broker.load_portfolio(cfg)
    symbols = [p["ticker"] for p in pf.get("positions", [])]
    prices = last_prices(symbols, demo_mode)
    positions = []
    unrealized = 0.0
    for p in pf.get("positions", []):
        price = prices.get(p["ticker"], p.get("avg_cost", 0))
        mv = common.round2(float(p["shares"]) * float(price))
        cost = sum(float(l["cost"]) for l in p.get("lots", []))
        positions.append({
            "ticker": p["ticker"], "shares": p["shares"],
            "avg_cost": common.round2(cost / float(p["shares"])) if p["shares"] else 0,
            "last_price": common.round2(price), "market_value": mv,
            "unrealized_pl": common.round2(mv - cost),
        })
        unrealized += mv - cost
    realized_today = sum((t.get("realized_pl") or 0) for t in broker.trades_today())
    acct = broker.account_value(pf, prices)
    guardrails = {
        "floor_hit": acct <= float(cfg["account_floor_cad"]),
        "daily_limit_hit": broker.daily_realized_loss() >= float(cfg["max_daily_loss_cad"]),
        "trades_today": len(broker.trades_today()),
        "daily_loss": broker.daily_realized_loss(),
    }
    return {
        "cash": common.round2(pf.get("cash", 0)),
        "positions": positions,
        "account_value": acct,
        "day_pl": common.round2(realized_today + unrealized),
        "realized_today": common.round2(realized_today),
        "unrealized_pl": common.round2(unrealized),
        "guardrails": guardrails,
        "demo": demo_mode,
    }


def risk_context(cfg, pf, acct, sym=None, demo_mode=False):
    return {
        "config": cfg,
        "cash": float(pf.get("cash", 0)),
        "account_value": acct,
        "trades_today": len(broker.trades_today()),
        "daily_loss": broker.daily_realized_loss(),
        "now": common.et_now(),
        "rsi": None, "volume_ratio": None,
        "price_vs_ma20_pct": None, "earnings_soon": False,
        "held_qty": 0,
    }


class PlanError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def scan_universe(cfg, demo_mode, limit=0):
    """Scan the TSX universe for daily setups and ORB status."""
    universe = load_universe()
    if limit:
        universe = universe[:limit]
    results, skipped = [], []
    for t in universe:
        sym = t["symbol"]
        daily = get_daily_bars(sym, demo_mode)
        if not daily:
            skipped.append(sym)
            continue
        res = scanner.scan_ticker(sym, daily)
        res["name"] = t.get("name", "")
        res["sector"] = t.get("sector", "")
        if res["setups"]:
            intra = get_intraday_bars(sym, demo_mode)
            if intra:
                orb = scanner.orb_status(intra["bars"],
                                         cfg["opening_range_minutes"])
                res["orb"] = orb["status"]
                if orb.get("range"):
                    res["range_high"] = common.round2(orb["range"]["high"])
                    res["range_low"] = common.round2(orb["range"]["low"])
        results.append(res)
    results.sort(key=lambda r: (not r["setups"], r["ticker"]))
    return {
        "results": results, "scanned": len(results),
        "skipped": skipped, "demo": demo_mode,
        "asof": common.et_now().isoformat(timespec="seconds"),
        "note": ("Demo mode: only XIU.TO sample data is available."
                 if demo_mode else ""),
    }


def build_plan(sym, cfg, demo_mode, include_news=True):
    """Build the entry/stop/target plan, sizing, and risk verdict."""
    sym = sym.upper()
    intra = get_intraday_bars(sym, demo_mode)
    if not intra or not intra["bars"]:
        raise PlanError("no intraday data for %s" % sym, 503)
    entry_state = entry_mod.entry_summary(intra["bars"],
                                          cfg["opening_range_minutes"])
    rng = entry_state.get("range")
    if not rng:
        raise PlanError("opening range not available yet "
                        "(needs the 09:30-09:45 bars)", 503)
    # Provisional entry while waiting: the range high is the trigger price.
    entry_price = (entry_state["trigger"]["price"]
                   if entry_state.get("trigger")
                   else common.round2(rng["high"] + 0.01))
    try:
        plan = exit_mod.plan(entry_price, rng["high"], rng["low"],
                             flat_by=cfg["flat_by"])
    except ValueError as e:
        raise PlanError(str(e), 400)
    pf = broker.load_portfolio(cfg)
    prices = last_prices([p["ticker"] for p in pf.get("positions", [])],
                         demo_mode)
    acct = broker.account_value(pf, prices)
    sizing = budget.size(float(pf.get("cash", 0)), acct, plan["entry"],
                         plan["stop"], cfg["max_loss_per_trade_cad"],
                         cfg["max_position_pct"], cfg["cash_buffer_pct"])
    daily = get_daily_bars(sym, demo_mode)
    ctx = risk_context(cfg, pf, acct, demo_mode=demo_mode)
    if daily:
        closes = [b["c"] for b in daily["bars"]]
        vols = [b["v"] for b in daily["bars"]]
        ctx["rsi"] = scanner.rsi(closes)
        av = scanner.avg_volume(vols)
        if av and vols:
            ctx["volume_ratio"] = vols[-1] / av
        ma20 = scanner.sma(closes, 20)
        if ma20:
            ctx["price_vs_ma20_pct"] = (closes[-1] / ma20 - 1) * 100
    if include_news and not demo_mode:
        headlines = news_mod.fetch_headlines(yahoo_symbol(sym), max_items=5)
        ctx["earnings_soon"] = news_mod.earnings_mentioned(headlines)
    order = {"ticker": sym, "side": "buy", "qty": sizing["shares"],
             "type": "market", "time_in_force": "day",
             "entry": plan["entry"], "stop": plan["stop"],
             "target": plan["target"], "kind": "entry",
             "why": "opening-range breakout"}
    verdict = risk_mod.check(order, ctx)
    return {
        "ticker": sym, "demo": demo_mode,
        "entry_state": entry_state["status"],
        "trigger": entry_state.get("trigger"),
        "range": rng, "plan": plan, "sizing": sizing,
        "risk": verdict, "order": order,
        "data_date": common.et_from_epoch(
            intra["bars"][-1]["t"]).date().isoformat(),
        "last_bar_time": entry_state.get("last_bar_time"),
    }


def _clamp_int(value, default, lo, hi):
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def top_candidates(cfg, demo_mode, limit=None):
    """Ranked, risk-PASS paper candidates for notification.

    Only today's data, a triggered/waiting opening range, a sizable
    position, and a PASS risk verdict make the list. News is skipped
    here to avoid hammering Yahoo every scan; the planner still checks
    headlines when the user reviews a candidate in the desk.
    """
    top_n = _clamp_int(limit if limit is not None
                       else cfg.get("pushover_top_n"), 5, 1, 10)
    scan = scan_universe(cfg, demo_mode)
    preliminary = [r for r in scan["results"]
                   if r.get("setups")
                   and r.get("orb") in ("triggered", "waiting")]
    preliminary.sort(
        key=lambda r: (-pushover_notify.score_candidate(r), r["ticker"]))
    today = common.et_today().isoformat()
    candidates = []
    for res in preliminary[:max(top_n * 4, 20)]:
        try:
            plan = build_plan(res["ticker"], cfg, demo_mode,
                              include_news=False)
        except PlanError:
            continue
        if plan.get("data_date") != today:
            continue
        if plan.get("entry_state") not in ("triggered", "waiting"):
            continue
        if int((plan.get("sizing") or {}).get("shares") or 0) <= 0:
            continue
        if (plan.get("risk") or {}).get("verdict") != "PASS":
            continue
        candidate = dict(res)
        candidate.update(plan)
        candidates.append(candidate)
    ranked = pushover_notify.rank_candidates(candidates, limit=top_n)
    return {
        "candidates": ranked,
        "scanned": scan["scanned"],
        "skipped": scan["skipped"],
        "asof": scan["asof"],
        "demo": demo_mode,
    }


def _load_notify_state():
    saved = common.load_json(NOTIFY_STATE_PATH, {}) or {}
    for key in ("last_scan_at", "last_sent_at", "last_signature",
                "last_top", "last_result", "last_error"):
        if key in saved:
            _notify_state[key] = saved[key]


def _save_notify_state():
    try:
        common.save_json(NOTIFY_STATE_PATH, {
            key: _notify_state.get(key)
            for key in ("last_scan_at", "last_sent_at", "last_signature",
                        "last_top", "last_result", "last_error")
        })
    except OSError:
        pass


def notify_status(cfg=None, demo_mode=None):
    cfg = cfg or load_config()
    missing = pushover_notify.missing_credentials()
    return {
        "enabled": bool(cfg.get("pushover_enabled", True)),
        "configured": not missing,
        "missing_env": missing,
        "running": bool(_notify_thread and _notify_thread.is_alive()),
        "interval_minutes": _clamp_int(
            cfg.get("pushover_interval_minutes"), 10, 1, 60),
        "top_n": _clamp_int(cfg.get("pushover_top_n"), 5, 1, 10),
        "only_on_change": bool(cfg.get("pushover_only_on_change", True)),
        "in_entry_window": common.in_entry_window(common.et_now(), cfg),
        "demo": is_demo() if demo_mode is None else demo_mode,
        "last_scan_at": _notify_state.get("last_scan_at"),
        "last_sent_at": _notify_state.get("last_sent_at"),
        "last_top": _notify_state.get("last_top") or [],
        "last_result": _notify_state.get("last_result"),
        "last_error": _notify_state.get("last_error"),
    }


def run_notification_scan(force=False):
    """Scan once and send the top candidates if the rules allow it."""
    if not _notify_lock.acquire(blocking=False):
        return {"sent": False, "reason": "a notification scan is already running"}
    try:
        cfg = load_config()
        demo_mode = is_demo()
        now = common.et_now()

        def finish(sent, reason, top=None):
            _notify_state["last_result"] = reason
            if top is not None:
                _notify_state["last_top"] = top
            _save_notify_state()
            return {"sent": sent, "reason": reason,
                    "top": _notify_state.get("last_top") or [],
                    "status": notify_status(cfg, demo_mode)}

        if not cfg.get("pushover_enabled", True):
            return finish(False, "Pushover notifications are disabled in config")
        missing = pushover_notify.missing_credentials()
        if missing:
            return finish(False, "Pushover is not configured: set %s"
                          % " and ".join(missing))
        if demo_mode:
            return finish(False, "demo mode — no buy notifications sent")
        if not common.in_entry_window(now, cfg):
            return finish(False, "outside the entry window (%s-%s ET)"
                          % (cfg["no_entries_before"],
                             cfg["no_entries_after"]))

        _notify_state["last_scan_at"] = now.isoformat(timespec="seconds")
        result = top_candidates(cfg, demo_mode)
        candidates = result["candidates"]
        tickers = [c["ticker"] for c in candidates]
        if not candidates:
            _notify_state["last_error"] = None
            return finish(False, "no risk-PASS candidates in this scan", [])
        signature = pushover_notify.candidate_signature(candidates)
        if (cfg.get("pushover_only_on_change", True) and not force
                and signature == _notify_state.get("last_signature")):
            _notify_state["last_error"] = None
            return finish(False, "top list unchanged — notification skipped",
                          tickers)
        atlantic = now + datetime.timedelta(hours=1)
        asof_label = "%s ET / %s Atlantic" % (
            now.strftime("%H:%M"), atlantic.strftime("%H:%M"))
        message = pushover_notify.format_message(candidates, asof_label)
        try:
            pushover_notify.send_pushover(
                message,
                title="TSX desk top %d paper candidates" % len(candidates),
                priority=_clamp_int(cfg.get("pushover_priority"), 0, -2, 1),
                sound=(cfg.get("pushover_sound") or None),
                device=(cfg.get("pushover_device") or None))
        except pushover_notify.PushoverError as e:
            _notify_state["last_error"] = str(e)
            return finish(False, str(e), tickers)
        _notify_state["last_sent_at"] = common.et_now().isoformat(
            timespec="seconds")
        _notify_state["last_signature"] = signature
        _notify_state["last_error"] = None
        return finish(True, "notification sent", tickers)
    finally:
        _notify_lock.release()


def _notify_scheduler_loop():
    next_due = 0.0
    while not _notify_stop.is_set():
        cfg = load_config()
        interval = _clamp_int(cfg.get("pushover_interval_minutes"), 10, 1, 60)
        if (cfg.get("pushover_enabled", True)
                and pushover_notify.configured()
                and common.in_entry_window(common.et_now(), cfg)
                and time.time() >= next_due):
            run_notification_scan(force=False)
            next_due = time.time() + interval * 60
        _notify_stop.wait(15)


def start_notify_scheduler():
    global _notify_thread
    _load_notify_state()
    if _notify_thread and _notify_thread.is_alive():
        return _notify_thread
    _notify_stop.clear()
    _notify_thread = threading.Thread(
        target=_notify_scheduler_loop, name="pushover-scheduler",
        daemon=True)
    _notify_thread.start()
    _notify_state["running"] = True
    return _notify_thread


# ------------------------------------------------------------------ handlers

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the console quiet
        pass

    # -- helpers ------------------------------------------------------
    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text, ctype="text/plain", status=200):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            return {}

    def _serve_static(self, path):
        if path in ("/", "/index.html"):
            path = "/index.html"
        fs_path = os.path.join(common.ROOT, "static", path.lstrip("/"))
        fs_path = os.path.normpath(fs_path)
        if not fs_path.startswith(os.path.join(common.ROOT, "static")):
            return self._send_json({"error": "not found"}, 404)
        if not os.path.isfile(fs_path):
            return self._send_json({"error": "not found"}, 404)
        ctype = "text/html" if fs_path.endswith(".html") else \
            "application/javascript" if fs_path.endswith(".js") else \
            "text/css" if fs_path.endswith(".css") else "application/octet-stream"
        with open(fs_path, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # -- GET ----------------------------------------------------------
    def do_GET(self):
        parsed = urlparse(self.path)
        path, qs = parsed.path, parse_qs(parsed.query)
        demo_mode = is_demo()
        cfg = load_config()
        try:
            if path == "/api/health":
                return self._send_json({
                    "status": "ok", "version": VERSION, "demo": demo_mode,
                    "yahoo_ok": not demo_mode,
                    "time_et": common.et_now().isoformat(timespec="seconds"),
                    "market_open": common.is_market_open(),
                    "currency": "CAD", "exchange": "TSX",
                })
            if path == "/api/universe":
                return self._send_json({"tickers": load_universe(),
                                        "count": len(load_universe()),
                                        "demo": demo_mode})
            if path == "/api/quote":
                sym = (qs.get("ticker") or [""])[0]
                if not valid_ticker(sym):
                    return self._send_json({"error": "bad ticker"}, 400)
                if demo_mode:
                    if sym.upper() == "XIU":
                        q = demo.demo_quote()
                        return self._send_json({**q, "demo": True})
                    return self._send_json({"error": "no demo data for %s" % sym.upper(),
                                            "demo": True}, 404)
                q = yahoo.get_quote(yahoo_symbol(sym))
                if not q:
                    return self._send_json({"error": "data unavailable"}, 503)
                return self._send_json({**q, "demo": False})
            if path == "/api/scan":
                return self._handle_scan(cfg, demo_mode, qs)
            if path == "/api/plan":
                return self._handle_plan(cfg, demo_mode, qs)
            if path == "/api/simulate":
                return self._handle_simulate(cfg, demo_mode, qs)
            if path == "/api/news":
                return self._handle_news(demo_mode, qs)
            if path == "/api/portfolio":
                return self._send_json(portfolio_view(cfg, demo_mode))
            if path == "/api/orders":
                return self._send_json({"orders": broker.list_orders()})
            if path == "/api/trades":
                return self._send_json({"trades": broker.load_trades()})
            if path == "/api/trades.csv":
                return self._send_text(broker.export_csv(), "text/csv")
            if path == "/api/config":
                return self._send_json(cfg)
            if path == "/api/alerts":
                return self._send_json({"alerts": common.load_json(ALERTS_PATH, []) or []})
            if path == "/api/alerts/check":
                return self._handle_alerts_check(demo_mode)
            if path == "/api/notify/status":
                return self._send_json(notify_status(cfg, demo_mode))
            return self._serve_static(path)
        except Exception as e:  # never crash the server on a bad request
            return self._send_json({"error": "server error: %s" % e}, 500)

    # -- POST ---------------------------------------------------------
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        demo_mode = is_demo()
        cfg = load_config()
        body = self._read_json()
        try:
            if path == "/api/portfolio":
                if body.get("reset"):
                    for p in (os.path.join(common.DATA_DIR, "portfolio.json"),
                              os.path.join(common.DATA_DIR, "trades.json"),
                              broker.STATE_PATH):
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                    return self._send_json({"reset": True,
                                            "portfolio": portfolio_view(cfg, demo_mode)})
                return self._send_json({"error": "nothing to do"}, 400)
            if path == "/api/config":
                allowed = {"account_start_cad", "account_floor_cad",
                           "max_loss_per_trade_cad", "max_daily_loss_cad",
                           "max_trades_per_day", "min_reward_risk",
                           "max_position_pct", "cash_buffer_pct",
                           "no_entries_before", "no_entries_after", "flat_by",
                           "opening_range_minutes", "pushover_enabled",
                           "pushover_interval_minutes", "pushover_top_n",
                           "pushover_only_on_change", "pushover_priority",
                           "pushover_sound", "pushover_device"}
                for k, v in body.items():
                    if k in allowed:
                        cfg[k] = v
                common.save_json(CONFIG_PATH, cfg)
                return self._send_json(cfg)
            if path == "/api/orders":
                return self._handle_propose_order(cfg, demo_mode, body)
            if path == "/api/orders/approve":
                ok, msg = broker.approve(body.get("fingerprint", ""),
                                         body.get("reply", ""))
                return self._send_json({"ok": ok, "message": msg},
                                       200 if ok else 400)
            if path == "/api/orders/decline":
                ok, msg = broker.decline(body.get("fingerprint", ""),
                                         body.get("reply", "no"))
                return self._send_json({"ok": ok, "message": msg},
                                       200 if ok else 400)
            if path == "/api/orders/fill":
                ok, out = broker.fill(body.get("fingerprint", ""),
                                      body.get("price", 0),
                                      body.get("note", ""))
                if ok:
                    return self._send_json({"ok": True, "trade": out,
                                            "portfolio": portfolio_view(cfg, demo_mode)})
                return self._send_json({"ok": False, "message": out}, 400)
            if path == "/api/alerts":
                alerts = common.load_json(ALERTS_PATH, []) or []
                sym = str(body.get("ticker", "")).upper()
                if not valid_ticker(sym) or body.get("price") is None:
                    return self._send_json({"error": "ticker and price required"}, 400)
                alerts.append({
                    "id": len(alerts) + 1, "ticker": sym,
                    "kind": str(body.get("kind", "price")),
                    "price": float(body["price"]),
                    "created": common.et_now().isoformat(timespec="seconds"),
                    "triggered": False,
                })
                common.save_json(ALERTS_PATH, alerts)
                return self._send_json({"ok": True, "alerts": alerts})
            if path == "/api/notify/test":
                try:
                    pushover_notify.send_pushover(
                        "Test from your TSX paper-trading desk. "
                        "Notifications are working.",
                        title="TSX desk Pushover test",
                        priority=_clamp_int(
                            cfg.get("pushover_priority"), 0, -2, 1),
                        sound=(cfg.get("pushover_sound") or None),
                        device=(cfg.get("pushover_device") or None))
                except pushover_notify.PushoverError as e:
                    return self._send_json(
                        {"ok": False, "error": str(e),
                         "status": notify_status(cfg, demo_mode)}, 400)
                return self._send_json(
                    {"ok": True, "status": notify_status(cfg, demo_mode)})
            if path == "/api/notify/run":
                return self._send_json(run_notification_scan(force=True))
            return self._send_json({"error": "not found"}, 404)
        except Exception as e:
            return self._send_json({"error": "server error: %s" % e}, 500)

    # -- endpoint implementations ------------------------------------
    def _handle_scan(self, cfg, demo_mode, qs):
        limit = int((qs.get("limit") or [0])[0] or 0)
        return self._send_json(scan_universe(cfg, demo_mode, limit=limit))

    def _handle_plan(self, cfg, demo_mode, qs):
        sym = (qs.get("ticker") or [""])[0]
        if not valid_ticker(sym):
            return self._send_json({"error": "bad ticker"}, 400)
        try:
            return self._send_json(build_plan(sym, cfg, demo_mode))
        except PlanError as e:
            return self._send_json({"error": str(e), "demo": demo_mode},
                                   e.status)

    def _handle_simulate(self, cfg, demo_mode, qs):
        sym = (qs.get("ticker") or [""])[0]
        if not valid_ticker(sym):
            return self._send_json({"error": "bad ticker"}, 400)
        sym = sym.upper()
        entry = float((qs.get("entry") or [0])[0] or 0)
        stop = float((qs.get("stop") or [0])[0] or 0)
        target = float((qs.get("target") or [0])[0] or 0)
        bars_doc = get_all_intraday_bars(sym, demo_mode)
        if not bars_doc or not bars_doc["bars"]:
            return self._send_json({"error": "no 5-minute history for %s" % sym,
                                    "demo": demo_mode}, 503)
        bars = bars_doc["bars"]
        if not (entry and stop and target):
            intra = {"bars": [b for b in bars
                              if common.et_from_epoch(b["t"]).date()
                              == common.et_from_epoch(bars[-1]["t"]).date()]}
            entry_state = entry_mod.entry_summary(
                intra["bars"], cfg["opening_range_minutes"])
            rng = entry_state.get("range")
            if not rng:
                return self._send_json({"error": "opening range not available"},
                                       503)
            entry_price = (entry_state["trigger"]["price"]
                           if entry_state.get("trigger")
                           else common.round2(rng["high"] + 0.01))
            plan = exit_mod.plan(entry_price, rng["high"], rng["low"],
                                 flat_by=cfg["flat_by"])
            entry, stop, target = plan["entry"], plan["stop"], plan["target"]
            entry_time = None
            if entry_state.get("trigger"):
                entry_time = datetime_time(entry_state["trigger"]["time"])
        else:
            entry_time = None
        if entry_time is None:
            entry_time = datetime_time("10:15")
        result = timemachine.run(entry, stop, target, bars, entry_time)
        return self._send_json({
            "ticker": sym, "demo": demo_mode,
            "entry": entry, "stop": stop, "target": target,
            **result,
        })

    def _handle_news(self, demo_mode, qs):
        sym = (qs.get("ticker") or [""])[0]
        if not valid_ticker(sym):
            return self._send_json({"error": "bad ticker"}, 400)
        return self._send_json(news_mod.news_for(sym.upper(), demo=demo_mode))

    def _handle_alerts_check(self, demo_mode):
        alerts = common.load_json(ALERTS_PATH, []) or []
        hit = []
        for a in alerts:
            if a.get("triggered"):
                continue
            sym = a["ticker"]
            if demo_mode:
                if sym == "XIU":
                    q = demo.demo_quote()
                    price = q["price"] if q else None
                else:
                    price = None
            else:
                q = yahoo.get_quote(yahoo_symbol(sym))
                price = q["price"] if q else None
            if price is None:
                continue
            kind = a.get("kind", "price")
            if (kind in ("target", "price") and price >= a["price"]) or \
               (kind in ("stop",) and price <= a["price"]):
                a["triggered"] = True
                a["triggered_price"] = price
                hit.append(a)
        if hit:
            common.save_json(ALERTS_PATH, alerts)
        return self._send_json({"triggered": hit, "alerts": alerts})

    def _handle_propose_order(self, cfg, demo_mode, body):
        sym = str(body.get("ticker", "")).upper()
        if not valid_ticker(sym):
            return self._send_json({"error": "bad ticker"}, 400)
        order = {
            "ticker": sym,
            "side": str(body.get("side", "buy")).lower(),
            "qty": body.get("qty", 0),
            "type": str(body.get("type", "market")),
            "time_in_force": "day",
            "entry": body.get("entry"),
            "stop": body.get("stop"),
            "target": body.get("target"),
            "kind": str(body.get("kind", "entry")),
            "why": str(body.get("why", ""))[:200],
        }
        pf = broker.load_portfolio(cfg)
        prices = last_prices([p["ticker"] for p in pf.get("positions", [])],
                             demo_mode)
        acct = broker.account_value(pf, prices)
        ctx = risk_context(cfg, pf, acct, demo_mode=demo_mode)
        if order["kind"] == "exit":
            held = 0
            for p in pf.get("positions", []):
                if p["ticker"] == sym:
                    held = float(p.get("shares", 0))
            ctx["held_qty"] = held
        verdict = risk_mod.check(order, ctx)
        rec = broker.propose(order, verdict)
        return self._send_json({
            "order": rec,
            "ticket": broker.render_ticket(order, verdict, cfg),
            "verdict": verdict,
        })


def datetime_time(text):
    """'10:15' or an ISO datetime '2026-11-28T10:15' -> datetime.time."""
    import datetime
    if "T" in text:
        text = text.split("T", 1)[1]
    h, m = text.split(":")[:2]
    return datetime.time(int(h), int(m))


def main():
    os.makedirs(common.CACHE_DIR, exist_ok=True)
    os.makedirs(common.STATE_DIR, exist_ok=True)
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    cfg = load_config()
    start_notify_scheduler()
    print("TSX paper-trading desk on http://%s:%d" % (HOST, PORT))
    print("Demo mode: %s (Yahoo %s)" % (
        is_demo(), "unreachable" if is_demo() else "reachable"))
    if cfg.get("pushover_enabled", True) and pushover_notify.configured():
        print("Pushover: on — top %d candidates every %d minutes during "
              "the entry window%s" % (
                  _clamp_int(cfg.get("pushover_top_n"), 5, 1, 10),
                  _clamp_int(cfg.get("pushover_interval_minutes"), 10, 1, 60),
                  " (only when the list changes)"
                  if cfg.get("pushover_only_on_change", True) else ""))
    elif cfg.get("pushover_enabled", True):
        print("Pushover: not configured — set %s to enable phone alerts"
              % " and ".join(pushover_notify.missing_credentials()))
    else:
        print("Pushover: disabled in config")
    print("Paper trading only — no broker, no live orders. Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        _notify_stop.set()
        print("\nStopped.")


if __name__ == "__main__":
    main()
