"""Tests for timemachine.py and broker.py.

Uses the bundled XIU.TO sample bars (offline fixture) for the Time
Machine, and a temp directory for the paper broker's state files.
Run:  python3 -m unittest discover -s tests -v
"""
import datetime
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import broker
import common
import demo
import timemachine

PASS = {"verdict": "PASS", "reasons": [], "warnings": []}
BLOCK = {"verdict": "BLOCK", "reasons": ["max loss too big"], "warnings": []}


class TestTimeMachine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bars = demo.all_intraday_bars()
        assert len(cls.bars) > 1000, "sample bars missing"

    def test_monte_carlo_sums_to_100(self):
        out = timemachine.monte_carlo(
            entry=38.50, stop=38.30, target=38.70,
            sessions=timemachine.group_sessions(self.bars),
            entry_time=datetime.time(10, 15), n=2000, seed=7)
        total = (out["target_first_pct"] + out["stop_first_pct"]
                 + out["still_open_pct"])
        self.assertAlmostEqual(total, 100.0, places=0)
        self.assertEqual(out["sims"], 2000)

    def test_monte_carlo_deterministic_seed(self):
        sessions = timemachine.group_sessions(self.bars)
        a = timemachine.monte_carlo(38.50, 38.30, 38.70, sessions,
                                    datetime.time(10, 15), n=500, seed=3)
        b = timemachine.monte_carlo(38.50, 38.30, 38.70, sessions,
                                    datetime.time(10, 15), n=500, seed=3)
        self.assertEqual(a, b)

    def test_backtest_counts_add_up(self):
        bt = timemachine.backtest(self.bars)
        self.assertEqual(bt["target"] + bt["stop"] + bt["neither"], bt["fired"])
        self.assertLessEqual(bt["fired"], bt["sessions"])
        self.assertGreater(bt["sessions"], 0)

    def test_run_combines_both(self):
        out = timemachine.run(38.50, 38.30, 38.70, self.bars,
                              datetime.time(10, 15), n=500, seed=1)
        self.assertIn("monte_carlo", out)
        self.assertIn("backtest", out)


class TestBroker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        broker.STATE_PATH = os.path.join(self.tmp.name, "broker.json")
        broker.PORTFOLIO_PATH = os.path.join(self.tmp.name, "portfolio.json")
        broker.TRADES_PATH = os.path.join(self.tmp.name, "trades.json")
        self._orig_data = common.DATA_DIR
        common.DATA_DIR = self.tmp.name
        with open(os.path.join(self.tmp.name, "config.json"), "w") as fh:
            json.dump({"account_start_cad": 100.0}, fh)

    def tearDown(self):
        common.DATA_DIR = self._orig_data
        self.tmp.cleanup()

    def _order(self, **kw):
        # 1 share of XIU at ~$38.50 fits a $100 paper account.
        o = {"ticker": "XIU", "side": "buy", "qty": 1, "type": "market",
             "time_in_force": "day", "entry": 38.50, "stop": 38.30,
             "target": 38.70, "kind": "entry", "why": "test"}
        o.update(kw)
        return o

    def test_fingerprint_stable_and_sensitive(self):
        a = broker.fingerprint(self._order())
        b = broker.fingerprint(self._order())
        c = broker.fingerprint(self._order(qty=2))
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)

    def test_pass_order_is_ready(self):
        rec = broker.propose(self._order(), PASS)
        self.assertTrue(rec["ready"])
        self.assertEqual(rec["verdict"], "PASS")

    def test_blocked_order_is_not_ready(self):
        rec = broker.propose(self._order(), BLOCK)
        self.assertFalse(rec["ready"])

    def test_yes_records_approval(self):
        rec = broker.propose(self._order(), PASS)
        ok, msg = broker.approve(rec["fingerprint"], "yes")
        self.assertTrue(ok, msg)

    def test_sure_is_not_a_yes(self):
        rec = broker.propose(self._order(), PASS)
        ok, msg = broker.approve(rec["fingerprint"], "sure, go ahead")
        self.assertFalse(ok)
        self.assertIn("starts with", msg)

    def test_yes_to_all_is_not_a_yes(self):
        rec = broker.propose(self._order(), PASS)
        ok, _ = broker.approve(rec["fingerprint"], "yes to all")
        self.assertFalse(ok)

    def test_fill_needs_approval(self):
        rec = broker.propose(self._order(), PASS)
        ok, msg = broker.fill(rec["fingerprint"], 38.50)
        self.assertFalse(ok)
        self.assertIn("approval", msg)

    def test_full_flow_updates_portfolio_and_log(self):
        rec = broker.propose(self._order(), PASS)
        ok, _ = broker.approve(rec["fingerprint"], "yes")
        self.assertTrue(ok)
        ok, trade = broker.fill(rec["fingerprint"], 38.50)
        self.assertTrue(ok, trade)
        self.assertEqual(trade["ticker"], "XIU")
        self.assertEqual(trade["qty"], 1)
        pf = broker.load_portfolio({"account_start_cad": 100.0})
        self.assertAlmostEqual(pf["cash"], 100.0 - 1 * 38.50, places=2)
        self.assertEqual(len(pf["positions"]), 1)
        self.assertEqual(pf["positions"][0]["shares"], 1)
        self.assertEqual(len(broker.load_trades()), 1)

    def test_sell_records_realized_pl(self):
        rec = broker.propose(self._order(), PASS)
        broker.approve(rec["fingerprint"], "yes")
        broker.fill(rec["fingerprint"], 38.50)
        sell = self._order(side="sell", qty=1, kind="exit",
                           entry=39.00, stop=None, target=None)
        rec2 = broker.propose(sell, PASS)
        broker.approve(rec2["fingerprint"], "yes")
        ok, trade = broker.fill(rec2["fingerprint"], 39.00)
        self.assertTrue(ok, trade)
        self.assertAlmostEqual(trade["realized_pl"], 1 * 0.50, places=2)
        pf = broker.load_portfolio({"account_start_cad": 100.0})
        self.assertEqual(pf["positions"], [])

    def test_csv_export(self):
        rec = broker.propose(self._order(), PASS)
        broker.approve(rec["fingerprint"], "yes")
        broker.fill(rec["fingerprint"], 38.50)
        csv = broker.export_csv()
        self.assertTrue(csv.startswith("date,time,ticker,side,qty,price"))
        self.assertIn("XIU", csv)


if __name__ == "__main__":
    unittest.main()
