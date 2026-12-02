"""Tests for pushover_notify.py: ranking, formatting, API payload.

Offline only — the Pushover HTTP call is faked.
Run:  python3 -m unittest discover -s tests -v
"""
import io
import json
import os
import sys
import unittest
import urllib.error
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pushover_notify


def candidate(ticker="ABC", state="triggered", verdict="PASS", shares=5):
    return {
        "ticker": ticker,
        "price": 12.34,
        "setups": ["breakout_20d"],
        "orb": state,
        "entry_state": state,
        "rsi": 60,
        "volume_ratio": 1.5,
        "plan": {"entry": 12.30, "stop": 12.00, "target": 12.60},
        "sizing": {"shares": shares, "max_loss": 1.50},
        "risk": {"verdict": verdict, "warnings": []},
    }


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class TestCredentials(unittest.TestCase):
    def test_missing_credentials_lists_env_names(self):
        self.assertEqual(
            pushover_notify.missing_credentials({}),
            ["PUSHOVER_USER_KEY", "PUSHOVER_APP_TOKEN"])

    def test_api_token_alias_is_accepted(self):
        env = {"PUSHOVER_USER_KEY": "user123",
               "PUSHOVER_API_TOKEN": "app456"}
        self.assertTrue(pushover_notify.configured(env))
        self.assertEqual(pushover_notify.credentials(env),
                         ("user123", "app456"))


class TestRanking(unittest.TestCase):
    def test_triggered_pass_ranks_above_waiting_and_blocked(self):
        ranked = pushover_notify.rank_candidates([
            candidate("WAIT", state="waiting"),
            candidate("BLOCK", verdict="BLOCK"),
            candidate("GOOD", state="triggered"),
        ], limit=3)
        self.assertEqual([c["ticker"] for c in ranked],
                         ["GOOD", "WAIT", "BLOCK"])

    def test_signature_is_stable_and_sensitive(self):
        a = [candidate("ABC")]
        b = [candidate("ABC")]
        c = [candidate("XYZ")]
        self.assertEqual(pushover_notify.candidate_signature(a),
                         pushover_notify.candidate_signature(b))
        self.assertNotEqual(pushover_notify.candidate_signature(a),
                            pushover_notify.candidate_signature(c))


class TestMessage(unittest.TestCase):
    def test_format_includes_plan_and_paper_warning(self):
        message = pushover_notify.format_message(
            [candidate("ABC")], "10:45 ET / 11:45 Atlantic")
        self.assertIn("Paper only", message)
        self.assertIn("ABC", message)
        self.assertIn("entry $12.30", message)
        self.assertIn("stop $12.00", message)
        self.assertIn("target $12.60", message)
        self.assertIn("5 sh, max loss $1.50", message)
        self.assertLessEqual(len(message), 1024)


class TestSend(unittest.TestCase):
    def test_send_posts_expected_payload(self):
        captured = {}

        def fake_opener(request, timeout=15):
            captured["url"] = request.full_url
            captured["data"] = urllib.parse.parse_qs(
                request.data.decode("utf-8"))
            captured["timeout"] = timeout
            return FakeResponse({"status": 1, "request": "abc"})

        env = {"PUSHOVER_USER_KEY": "user123",
               "PUSHOVER_APP_TOKEN": "app456"}
        result = pushover_notify.send_pushover(
            "hello", title="Test", env=env, opener=fake_opener)
        self.assertEqual(result["status"], 1)
        self.assertEqual(captured["url"],
                         "https://api.pushover.net/1/messages.json")
        self.assertEqual(captured["data"]["token"], ["app456"])
        self.assertEqual(captured["data"]["user"], ["user123"])
        self.assertEqual(captured["data"]["message"], ["hello"])
        self.assertEqual(captured["data"]["title"], ["Test"])

    def test_send_without_credentials_raises_plain_error(self):
        with self.assertRaises(pushover_notify.PushoverError) as ctx:
            pushover_notify.send_pushover("hello", env={})
        self.assertIn("PUSHOVER_USER_KEY", str(ctx.exception))
        self.assertIn("PUSHOVER_APP_TOKEN", str(ctx.exception))

    def test_http_error_does_not_leak_secrets(self):
        def fake_opener(request, timeout=15):
            body = io.BytesIO(json.dumps(
                {"status": 0, "errors": ["user key is invalid"]}
            ).encode("utf-8"))
            raise urllib.error.HTTPError(
                request.full_url, 400, "Bad Request", {}, body)

        env = {"PUSHOVER_USER_KEY": "secret-user",
               "PUSHOVER_APP_TOKEN": "secret-app"}
        with self.assertRaises(pushover_notify.PushoverError) as ctx:
            pushover_notify.send_pushover("hello", env=env,
                                          opener=fake_opener)
        self.assertIn("user key is invalid", str(ctx.exception))
        self.assertNotIn("secret-user", str(ctx.exception))
        self.assertNotIn("secret-app", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
