"""Tests for the in-memory API key pool."""

import json
import unittest

from modmind.keypool import (
    DAY_SECONDS,
    MINUTE_SECONDS,
    Key,
    KeyPool,
    KeyPoolError,
    NoKeyAvailable,
)


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class KeyTests(unittest.TestCase):
    def test_repr_hides_secret(self):
        key = Key("k1", "google", "secret-value")

        self.assertNotIn("secret-value", repr(key))

    def test_snapshot_hides_secret(self):
        key = Key("k1", "google", "secret-value")

        self.assertNotIn("secret-value", json.dumps(key.to_snapshot()))

    def test_normalizes_provider(self):
        key = Key(" k1 ", " Google ", "secret")

        self.assertEqual(key.key_id, "k1")
        self.assertEqual(key.provider, "google")

    def test_rejects_bad_text(self):
        with self.assertRaises(TypeError):
            Key(1, "google", "secret")
        with self.assertRaises(ValueError):
            Key(" ", "google", "secret")
        with self.assertRaises(ValueError):
            Key("k1", " ", "secret")
        with self.assertRaises(ValueError):
            Key("k1", "google", "")
        with self.assertRaises(TypeError):
            Key("k1", "google", 1)
        with self.assertRaises(TypeError):
            Key("k1", "google", "secret", label=1)
        with self.assertRaises(TypeError):
            Key("k1", "google", "secret", enabled=1)

    def test_rejects_bad_limits(self):
        with self.assertRaises(TypeError):
            Key("k1", "google", "secret", requests_per_minute=True)
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", requests_per_minute=-1)
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", requests_per_day=-1)
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", minute_count=-1)
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", day_count=-1)
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", failures=-1)
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", total_requests=-1)

    def test_rejects_bad_times(self):
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", minute_start=-1)
        with self.assertRaises(TypeError):
            Key("k1", "google", "secret", minute_start="now")
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", cooldown_until=-1)
        with self.assertRaises(ValueError):
            Key("k1", "google", "secret", last_used_at=-1)


class KeyPoolTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.pool = KeyPool(clock=self.clock)

    def test_add_get_remove(self):
        key = self.pool.add("k1", "google", "secret")

        self.assertEqual(self.pool.get("k1"), key)
        self.assertEqual(self.pool.keys(), [key])
        self.assertTrue(self.pool.remove("k1"))
        self.assertFalse(self.pool.remove("k1"))
        self.assertIsNone(self.pool.get("k1"))

    def test_duplicate_add_raises(self):
        self.pool.add("k1", "google", "secret")

        with self.assertRaises(KeyPoolError):
            self.pool.add(" k1 ", "google", "other")

    def test_keys_filter_by_provider(self):
        google = self.pool.add("g", "google", "secret-g")
        mistral = self.pool.add("m", "mistral", "secret-m")

        self.assertEqual(self.pool.keys(provider="google"), [google])
        self.assertEqual(self.pool.keys(provider="mistral"), [mistral])

    def test_add_from_env(self):
        key = self.pool.add_from_env(
            "k1",
            "google",
            "GEMINI_API_KEY",
            environ={"GEMINI_API_KEY": "secret"},
        )

        self.assertEqual(key.secret, "secret")

    def test_add_from_env_missing(self):
        with self.assertRaises(KeyPoolError):
            self.pool.add_from_env(
                "k1",
                "google",
                "GEMINI_API_KEY",
                environ={},
            )

    def test_add_from_env_empty(self):
        with self.assertRaises(KeyPoolError):
            self.pool.add_from_env(
                "k1",
                "google",
                "GEMINI_API_KEY",
                environ={"GEMINI_API_KEY": ""},
            )

    def test_available_skips_disabled(self):
        self.pool.add("k1", "google", "secret", enabled=False)

        self.assertEqual(self.pool.available(), [])

    def test_acquire_uses_least_recently_used(self):
        self.pool.add("a", "google", "secret-a")
        self.pool.add("b", "google", "secret-b")

        first = self.pool.acquire()
        self.clock.advance(1)
        second = self.pool.acquire()
        self.clock.advance(1)
        third = self.pool.acquire()

        self.assertEqual(first.key_id, "a")
        self.assertEqual(second.key_id, "b")
        self.assertEqual(third.key_id, "a")

    def test_acquire_counts_requests(self):
        key = self.pool.add("k1", "google", "secret")

        self.pool.acquire()

        self.assertEqual(key.minute_count, 1)
        self.assertEqual(key.day_count, 1)
        self.assertEqual(key.total_requests, 1)
        self.assertEqual(key.last_used_at, self.clock.now)

    def test_minute_limit(self):
        self.pool.add("k1", "google", "secret", requests_per_minute=1)

        self.pool.acquire()

        self.assertEqual(self.pool.available(), [])
        self.clock.advance(MINUTE_SECONDS)
        self.assertEqual(len(self.pool.available()), 1)

    def test_day_limit(self):
        self.pool.add("k1", "google", "secret", requests_per_day=1)

        self.pool.acquire()

        self.clock.advance(MINUTE_SECONDS)
        self.assertEqual(self.pool.available(), [])
        self.clock.advance(DAY_SECONDS)
        self.assertEqual(len(self.pool.available()), 1)

    def test_no_key_available(self):
        with self.assertRaises(NoKeyAvailable):
            self.pool.acquire()

    def test_rate_limit_cooldown(self):
        key = self.pool.add("k1", "google", "secret")

        self.pool.record_rate_limit("k1", retry_after=30)

        self.assertEqual(key.failures, 1)
        self.assertEqual(self.pool.available(), [])
        self.clock.advance(30)
        self.assertEqual(len(self.pool.available()), 1)

    def test_failure_cooldown(self):
        key = self.pool.add("k1", "google", "secret")

        self.pool.record_failure("k1", cooldown=5)

        self.assertEqual(key.failures, 1)
        self.assertEqual(self.pool.available(), [])
        self.clock.advance(5)
        self.assertEqual(len(self.pool.available()), 1)

    def test_success_clears_failure(self):
        key = self.pool.add("k1", "google", "secret")
        self.pool.record_failure("k1", cooldown=5)

        self.pool.record_success("k1")

        self.assertEqual(key.failures, 0)
        self.assertEqual(key.cooldown_until, 0.0)
        self.assertEqual(len(self.pool.available()), 1)

    def test_unknown_key(self):
        with self.assertRaises(KeyPoolError):
            self.pool.record_success("missing")
        with self.assertRaises(KeyPoolError):
            self.pool.record_rate_limit("missing")
        with self.assertRaises(KeyPoolError):
            self.pool.record_failure("missing")

    def test_delay_validation(self):
        self.pool.add("k1", "google", "secret")

        with self.assertRaises(ValueError):
            self.pool.record_rate_limit("k1", retry_after=-1)
        with self.assertRaises(TypeError):
            self.pool.record_rate_limit("k1", retry_after=True)
        with self.assertRaises(ValueError):
            self.pool.record_failure("k1", cooldown=-1)

    def test_snapshot_hides_secrets(self):
        self.pool.add("k1", "google", "secret-value")
        self.pool.acquire()

        snapshot = self.pool.snapshot()

        self.assertEqual(snapshot[0]["key_id"], "k1")
        self.assertEqual(snapshot[0]["total_requests"], 1)
        self.assertNotIn("secret-value", json.dumps(snapshot))


if __name__ == "__main__":
    unittest.main()
