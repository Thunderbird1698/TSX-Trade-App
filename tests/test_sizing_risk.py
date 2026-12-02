"""Tests for budget.py (sizing) and risk.py (PASS/BLOCK).

Offline only. Run:  python3 -m unittest discover -s tests -v
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import budget
import risk

CFG = {
    "account_start_cad": 100.0, "account_floor_cad": 70.0,
    "max_loss_per_trade_cad": 2.0, "max_daily_loss_cad": 10.0,
    "max_trades_per_day": 3, "min_reward_risk": 1.0,
    "max_position_pct": 75.0, "cash_buffer_pct": 10.0,
    "no_entries_before": "09:45", "no_entries_after": "15:30",
    "flat_by": "15:55", "allow_options": False, "allow_margin": False,
    "allow_short": False,
}

MONDAY_1000 = datetime.datetime(2026, 11, 30, 10, 0)  # Mon 10:00 ET


def ctx(**kw):
    base = {"config": CFG, "cash": 100.0, "account_value": 100.0,
            "trades_today": 0, "daily_loss": 0.0, "now": MONDAY_1000,
            "rsi": 50.0, "volume_ratio": 1.0, "price_vs_ma20_pct": 0.0,
            "earnings_soon": False, "held_qty": 0}
    base.update(kw)
    return base


class TestSizing(unittest.TestCase):
    def test_basic(self):
        # $2 max loss, $0.50 risk/share -> 4 shares, $0.50*4 = $2.00 max loss
        s = budget.size(100.0, 100.0, entry=10.00, stop=9.50,
                        max_loss_per_trade=2.0)
        self.assertEqual(s["shares"], 4)
        self.assertEqual(s["max_loss"], 2.0)
        self.assertEqual(s["cost"], 40.0)

    def test_floors_not_rounds_up(self):
        # $2 / $0.60 = 3.33 -> 3 shares, never 4
        s = budget.size(100.0, 100.0, entry=10.00, stop=9.40,
                        max_loss_per_trade=2.0)
        self.assertEqual(s["shares"], 3)
        self.assertLessEqual(s["max_loss"], 2.0)

    def test_one_share_too_risky_is_zero(self):
        s = budget.size(100.0, 100.0, entry=10.00, stop=7.00,
                        max_loss_per_trade=2.0)
        self.assertEqual(s["shares"], 0)
        self.assertTrue(s["reasons"])

    def test_cash_cap(self):
        # $2 / $0.10 = 20 shares, but $10 cash only affords far fewer
        s = budget.size(10.0, 10.0, entry=10.00, stop=9.90,
                        max_loss_per_trade=2.0)
        self.assertEqual(s["shares"], 0)  # can't afford 1 share after buffer

    def test_position_cap(self):
        # max_position 30% of $100 = $30; at $10/share that's 3 shares
        s = budget.size(100.0, 100.0, entry=10.00, stop=9.50,
                        max_loss_per_trade=2.0, max_position_pct=30.0)
        self.assertEqual(s["shares"], 3)
        self.assertLessEqual(s["cost"], 30.0)

    def test_entry_below_stop_is_zero(self):
        s = budget.size(100.0, 100.0, entry=9.00, stop=9.50,
                        max_loss_per_trade=2.0)
        self.assertEqual(s["shares"], 0)


class TestRisk(unittest.TestCase):
    def _order(self, **kw):
        # $20 entry, $0.50 risk/share, 3 shares = $60 cost, $1.50 max loss:
        # fits a $100 account under every cap.
        o = {"ticker": "XIU", "side": "buy", "qty": 3, "entry": 20.00,
             "stop": 19.50, "target": 20.50, "kind": "entry"}
        o.update(kw)
        return o

    def test_clean_order_passes(self):
        r = risk.check(self._order(), ctx())
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["reasons"], [])

    def test_max_loss_blocks(self):
        r = risk.check(self._order(qty=5), ctx())  # 5 x $0.50 = $2.50
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertTrue(any("max loss" in x for x in r["reasons"]))
    def test_daily_loss_blocks(self):
        r = risk.check(self._order(), ctx(daily_loss=10.0))
        self.assertEqual(r["verdict"], "BLOCK")

    def test_trades_per_day_blocks(self):
        r = risk.check(self._order(), ctx(trades_today=3))
        self.assertEqual(r["verdict"], "BLOCK")

    def test_account_floor_blocks(self):
        r = risk.check(self._order(), ctx(account_value=70.0))
        self.assertEqual(r["verdict"], "BLOCK")

    def test_reward_risk_blocks(self):
        r = risk.check(self._order(target=20.25), ctx())  # 0.5R
        self.assertEqual(r["verdict"], "BLOCK")

    def test_entry_window_blocks(self):
        early = datetime.datetime(2026, 11, 30, 9, 0)
        r = risk.check(self._order(), ctx(now=early))
        self.assertEqual(r["verdict"], "BLOCK")
        late = datetime.datetime(2026, 11, 30, 15, 45)
        r = risk.check(self._order(), ctx(now=late))
        self.assertEqual(r["verdict"], "BLOCK")

    def test_weekend_blocks(self):
        sat = datetime.datetime(2026, 11, 28, 10, 0)  # Saturday
        r = risk.check(self._order(), ctx(now=sat))
        self.assertEqual(r["verdict"], "BLOCK")

    def test_fractional_blocks(self):
        r = risk.check(self._order(qty=2.5), ctx())
        self.assertEqual(r["verdict"], "BLOCK")

    def test_exit_bypasses_daily_limits(self):
        o = {"ticker": "XIU", "side": "sell", "qty": 4, "entry": 20.00,
             "stop": None, "target": None, "kind": "exit"}
        r = risk.check(o, ctx(daily_loss=10.0, trades_today=3, held_qty=4))
        self.assertEqual(r["verdict"], "PASS")

    def test_exit_more_than_held_blocks(self):
        o = {"ticker": "XIU", "side": "sell", "qty": 10, "entry": 20.00,
             "stop": None, "target": None, "kind": "exit"}
        r = risk.check(o, ctx(held_qty=4))
        self.assertEqual(r["verdict"], "BLOCK")

    def test_skeptic_warnings_do_not_block(self):
        r = risk.check(self._order(),
                       ctx(rsi=82.0, volume_ratio=0.3,
                           price_vs_ma20_pct=8.0, earnings_soon=True))
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(len(r["warnings"]), 4)


if __name__ == "__main__":
    unittest.main()
