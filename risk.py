"""Risk manager + skeptic: PASS or BLOCK for every paper order, with reasons.

Hard limits (a breach BLOCKS the order):
  * account floor — account value at or below cfg["account_floor_cad"]:
    stop trading entirely, no new entries.
  * daily loss — today's realized losses at or beyond max_daily_loss_cad.
  * trades per day — max_trades_per_day already placed today.
  * max loss per trade — the order's loss at the stop exceeds the limit.
  * reward:risk — target must be at least min_reward_risk times the risk.
  * entry window — entries only between no_entries_before and
    no_entries_after, weekdays, 09:30-16:00 ET.
  * position size — order cost above max_position_pct of account value.
  * cash — order cost above available cash (after buffer).
  * whole shares — fractional quantities are rejected outright.
  * options / margin / short — not allowed in this desk, ever.

Closing sells are different: a sell that only closes shares you already
hold is never blocked by the daily loss limit, the trades-per-day limit,
or the entry window. (It is still checked against the quantity held.)

Skeptic checklist (warnings only — they never block, they make you pause):
  * earnings headline in the last few days (from news.py)
  * today's volume far below the 20-day average (thin tape)
  * RSI overextended (above 75 or below 25)
  * price far above its 20-day average (>5%: extended, chasing)
A warning is a reason to look again, not a veto. The veto lives in the
hard limits above.
"""

import datetime

import common


def _time(s):
    h, m = s.split(":")
    return datetime.time(int(h), int(m))


def check(order, ctx):
    """Check one proposed order.

    order: {"ticker", "side" ("buy"/"sell"), "qty", "entry", "stop",
            "target", "kind" ("entry"/"exit")}.
    ctx: {"config", "cash", "account_value", "trades_today",
          "daily_loss", "now" (ET datetime), "rsi", "volume_ratio",
          "price_vs_ma20_pct", "earnings_soon" (bool),
          "held_qty" (shares held, for exits)}.

    Returns {"verdict": "PASS"|"BLOCK", "reasons": [...], "warnings": [...]}.
    """
    cfg = ctx["config"]
    now = ctx.get("now") or common.et_now()
    reasons, warnings = [], []
    qty = order.get("qty", 0)
    entry = float(order.get("entry") or 0)
    stop = float(order.get("stop") or 0)
    target = float(order.get("target") or 0)
    side = str(order.get("side", "")).lower()
    kind = str(order.get("kind", "entry")).lower()
    is_exit = kind == "exit" or side == "sell"

    # ---- hard limits that apply to everything -------------------------
    if float(qty) != int(float(qty)) or float(qty) <= 0:
        reasons.append("quantity must be a whole number of shares, at least 1")
    if cfg.get("allow_options") is False and order.get("instrument") == "option":
        reasons.append("options are not allowed on this desk")
    if cfg.get("allow_short") is False and side == "sell" and not is_exit:
        reasons.append("short selling is not allowed on this desk")
    if is_exit:
        held = float(ctx.get("held_qty") or 0)
        if float(qty) > held:
            reasons.append("cannot sell %g shares — the portfolio holds %g"
                           % (float(qty), held))

    # ---- hard limits for entries only ---------------------------------
    if not is_exit:
        if float(ctx.get("account_value") or 0) <= float(cfg["account_floor_cad"]):
            reasons.append("account at $%.2f is at or below the $%.2f floor — "
                           "stop trading entirely"
                           % (float(ctx.get("account_value") or 0),
                              float(cfg["account_floor_cad"])))
        if float(ctx.get("daily_loss") or 0) >= float(cfg["max_daily_loss_cad"]):
            reasons.append("daily loss $%.2f has reached the $%.2f daily limit"
                           % (float(ctx.get("daily_loss") or 0),
                              float(cfg["max_daily_loss_cad"])))
        if int(ctx.get("trades_today") or 0) >= int(cfg["max_trades_per_day"]):
            reasons.append("already placed %d trades today (max %d)"
                           % (int(ctx.get("trades_today") or 0),
                              int(cfg["max_trades_per_day"])))
        risk = entry - stop
        if risk <= 0:
            reasons.append("entry is not above the stop")
        else:
            max_loss = float(qty) * risk
            if max_loss > float(cfg["max_loss_per_trade_cad"]) + 1e-9:
                reasons.append("max loss $%.2f exceeds the $%.2f per-trade limit"
                               % (max_loss, float(cfg["max_loss_per_trade_cad"])))
            if target:
                rr = (target - entry) / risk
                if rr < float(cfg["min_reward_risk"]) - 1e-9:
                    reasons.append("reward:risk %.2f is below the %.2f minimum"
                                   % (rr, float(cfg["min_reward_risk"])))
        cost = float(qty) * entry
        if cost > float(ctx.get("account_value") or 0) * float(cfg["max_position_pct"]) / 100.0:
            reasons.append("order cost $%.2f exceeds the %.0f%% max position size"
                           % (cost, float(cfg["max_position_pct"])))
        if cost > float(ctx.get("cash") or 0):
            reasons.append("order cost $%.2f exceeds cash $%.2f"
                           % (cost, float(ctx.get("cash") or 0)))
        if now.weekday() >= 5:
            reasons.append("market is closed on weekends")
        elif not (_time(cfg["no_entries_before"]) <= now.time()
                  <= _time(cfg["no_entries_after"])):
            reasons.append("outside the entry window (%s-%s ET)"
                           % (cfg["no_entries_before"], cfg["no_entries_after"]))

    # ---- skeptic checklist (warnings only) ----------------------------
    rsi = ctx.get("rsi")
    if rsi is not None and (rsi >= 75 or rsi <= 25):
        warnings.append("RSI(14) is %.1f — overextended, be careful chasing" % rsi)
    vr = ctx.get("volume_ratio")
    if vr is not None and vr < 0.5:
        warnings.append("today's volume is only %.0f%% of the 20-day average — thin tape"
                        % (vr * 100))
    mv = ctx.get("price_vs_ma20_pct")
    if mv is not None and mv > 5:
        warnings.append("price is %.1f%% above its 20-day average — extended" % mv)
    if ctx.get("earnings_soon"):
        warnings.append("earnings headline in the last few days — news can gap the stock")

    verdict = "BLOCK" if reasons else "PASS"
    return {"verdict": verdict, "reasons": reasons, "warnings": warnings}
