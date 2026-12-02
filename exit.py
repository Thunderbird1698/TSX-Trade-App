"""Exit planner: sets the stop and the target BEFORE you enter.

The plan for an opening-range breakout:
  * entry  — the trigger price (first 5-min close above the range high)
  * stop   — the range midpoint. It sits below the entry by construction,
             and it is the level where the breakout idea is wrong.
  * target — one times the risk (1R): entry + (entry - stop).
  * flat   — whatever is still open is closed by 15:55 ET, win or lose.
             Day trades never carry overnight in this desk.

A stop is a plan, not a guarantee: in a fast market, or across a gap, a
fill can land well past the stop price. The "max loss" shown is the loss
if the stop fills exactly at the stop.
"""

import common


def plan(entry, range_high, range_low, target_r=1.0, flat_by="15:55"):
    """Build the exit plan for a triggered entry.

    Returns {"entry", "stop", "target", "risk_per_share", "reward_risk",
             "flat_by"}. Raises ValueError if the numbers do not make sense
    (entry must be above the range midpoint, i.e. above the stop).
    """
    entry = float(entry)
    stop = (float(range_high) + float(range_low)) / 2.0
    if entry <= stop:
        raise ValueError("entry %.2f is not above the range midpoint %.2f"
                         % (entry, stop))
    risk = entry - stop
    target = entry + target_r * risk
    return {
        "entry": common.round2(entry),
        "stop": common.round2(stop),
        "target": common.round2(target),
        "risk_per_share": common.round2(risk),
        "reward_risk": common.round2(target_r),
        "flat_by": flat_by,
    }


def plan_from_trigger(trigger_price, range_high, range_low, **kw):
    return plan(trigger_price, range_high, range_low, **kw)


def max_loss_at_stop(shares, entry, stop):
    """Dollars lost if the stop fills exactly at the stop price."""
    return common.round2(shares * (float(entry) - float(stop)))


def outcome_at_close(entry, stop, target, close_price):
    """Classify a day trade's result at the flat-by time."""
    close_price = float(close_price)
    if close_price >= target:
        return "target"
    if close_price <= stop:
        return "stop"
    return "flat"
