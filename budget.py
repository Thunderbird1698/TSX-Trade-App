"""Position sizing: how many whole shares, given the max loss per trade.

The rule is simple and it is the whole point of the desk:
    shares = floor(max_loss_per_trade / risk_per_share)

Then two caps, in order:
  1. Cash: the order's cost may not exceed the cash left after keeping the
     configured buffer (default 10% of cash) untouched.
  2. Position: the order's cost may not exceed max_position_pct of the
     account value.

Whole shares only — no fractions. If one share already risks more than the
max loss, or one share costs more than the cash cap allows, the answer is
zero shares and a reason why. Never round up: rounding up would break the
max-loss promise.
"""

import math

import common


def size(cash, account_value, entry, stop, max_loss_per_trade,
         max_position_pct=75.0, cash_buffer_pct=10.0):
    """Return {"shares", "cost", "max_loss", "risk_per_share", "reasons"}.

    cash: settled cash available. account_value: cash + positions.
    entry/stop: planned prices in CAD. Returns shares = 0 with a reason
    when the trade cannot fit the guardrails at all.
    """
    entry = float(entry)
    stop = float(stop)
    risk = entry - stop
    if risk <= 0:
        return {"shares": 0, "cost": 0.0, "max_loss": 0.0,
                "risk_per_share": common.round2(risk),
                "reasons": ["entry is not above the stop — no risk to size against"]}
    shares = int(math.floor(float(max_loss_per_trade) / risk))
    reasons = []
    if shares < 1:
        return {"shares": 0, "cost": 0.0, "max_loss": 0.0,
                "risk_per_share": common.round2(risk),
                "reasons": ["one share risks $%.2f, over the $%.2f max loss per trade"
                            % (risk, float(max_loss_per_trade))]}
    cash_cap = float(cash) * (1.0 - float(cash_buffer_pct) / 100.0)
    pos_cap = float(account_value) * float(max_position_pct) / 100.0
    cap = min(cash_cap, pos_cap)
    if entry > 0:
        affordable = int(math.floor(cap / entry))
    else:
        affordable = 0
    if affordable < shares:
        shares = affordable
        reasons.append("capped by cash/position limit to %d shares" % shares)
    if shares < 1:
        return {"shares": 0, "cost": 0.0, "max_loss": 0.0,
                "risk_per_share": common.round2(risk),
                "reasons": ["cannot afford one share within the cash and position caps"]}
    cost = common.round2(shares * entry)
    return {"shares": shares, "cost": cost,
            "max_loss": common.round2(shares * risk),
            "risk_per_share": common.round2(risk),
            "reasons": reasons}
