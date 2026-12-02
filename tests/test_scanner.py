"""Tests for scanner.py: RSI, daily setups, opening-range logic.

Offline only — all inputs are hand-built bars and closes.
Run:  python3 -m unittest discover -s tests -v
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import common
import scanner


def bar(day, hh, mm, o, h, l, c, v=1000):
    et = datetime.datetime.combine(day, datetime.time(hh, mm))
    return {"t": common.et_to_epoch(et), "o": o, "h": h, "l": l, "c": c, "v": v}


class TestRSI(unittest.TestCase):
    def test_all_gains_is_100(self):
        closes = [10.0 + i for i in range(20)]
        self.assertEqual(scanner.rsi(closes), 100.0)

    def test_all_losses_is_0(self):
        closes = [30.0 - i for i in range(20)]
        self.assertEqual(scanner.rsi(closes), 0.0)

    def test_flat_is_50(self):
        closes = [10.0] * 20
        self.assertEqual(scanner.rsi(closes), 50.0)

    def test_too_short_is_none(self):
        self.assertIsNone(scanner.rsi([10.0] * 10))

    def test_known_value(self):
        # 14 gains of +1 then 1 loss of -1: avg gain 14/15... compute by hand
        closes = [100.0]
        for _ in range(14):
            closes.append(closes[-1] + 1)
        closes.append(closes[-1] - 1)
        r = scanner.rsi(closes)
        self.assertIsNotNone(r)
        self.assertGreater(r, 80)  # overwhelmingly up


class TestDailySetups(unittest.TestCase):
    def test_breakout_20d(self):
        closes = [10.0] * 20 + [10.5]  # last close above all prior 20
        names = [s["name"] for s in scanner.daily_setups(closes)]
        self.assertIn("breakout_20d", names)

    def test_no_breakout_when_below(self):
        closes = [10.0] * 20 + [9.5]
        names = [s["name"] for s in scanner.daily_setups(closes)]
        self.assertNotIn("breakout_20d", names)

    def test_oversold(self):
        closes = [20.0 - 0.5 * i for i in range(21)]  # steady slide
        names = [s["name"] for s in scanner.daily_setups(closes)]
        self.assertIn("oversold", names)

    def test_too_short_is_empty(self):
        self.assertEqual(scanner.daily_setups([10.0] * 10), [])

    def test_bull_flag(self):
        # up >10% over 10 sessions, then 5 closes inside 5% (needs 21 closes)
        closes = [9.5] * 5 + [10.0, 10.3, 10.6, 10.9, 11.2, 11.0, 11.1, 11.15,
                  11.2, 11.25, 11.3, 11.32, 11.31, 11.33, 11.32, 11.31]
        names = [s["name"] for s in scanner.daily_setups(closes)]
        self.assertIn("bull_flag", names)


class TestORB(unittest.TestCase):
    DAY = datetime.date(2026, 11, 30)  # a Monday

    def _bars(self, closes_after_range):
        bars = [bar(self.DAY, 9, 30, 100, 101, 99.5, 100.5),
                bar(self.DAY, 9, 35, 100.5, 101.5, 100, 101),
                bar(self.DAY, 9, 40, 101, 101.2, 100.2, 100.8)]
        t = datetime.time(9, 45)
        for c in closes_after_range:
            hh, mm = t.hour, t.minute
            bars.append(bar(self.DAY, hh, mm, c - 0.2, c + 0.3, c - 0.4, c))
            t = (datetime.datetime.combine(self.DAY, t)
                 + datetime.timedelta(minutes=5)).time()
        return bars

    def test_range_high_low(self):
        rng = scanner.orb_range(self._bars([101.0]))
        self.assertIsNotNone(rng)
        self.assertEqual(rng["high"], 101.5)
        self.assertEqual(rng["low"], 99.5)

    def test_range_needs_all_bars(self):
        bars = self._bars([101.0])[:2]  # only two of three range bars
        self.assertIsNone(scanner.orb_range(bars))

    def test_triggered_on_close_above_range(self):
        bars = self._bars([101.0, 102.0])  # second bar closes above 101.5
        now = datetime.datetime.combine(self.DAY, datetime.time(12, 0))
        import unittest.mock as mock
        with mock.patch.object(common, "et_now", return_value=now):
            st = scanner.orb_status(bars)
        self.assertEqual(st["status"], "triggered")
        self.assertEqual(st["trigger"]["price"], 102.0)

    def test_waiting_when_no_close_above(self):
        bars = self._bars([100.9, 101.0, 101.2])
        now = datetime.datetime.combine(self.DAY, datetime.time(10, 30))
        import unittest.mock as mock
        with mock.patch.object(common, "et_now", return_value=now):
            st = scanner.orb_status(bars)
        self.assertEqual(st["status"], "waiting")

    def test_expired_after_1530(self):
        bars = self._bars([100.9, 101.0])
        now = datetime.datetime.combine(self.DAY, datetime.time(15, 45))
        import unittest.mock as mock
        with mock.patch.object(common, "et_now", return_value=now):
            st = scanner.orb_status(bars)
        self.assertEqual(st["status"], "expired")


if __name__ == "__main__":
    unittest.main()
