"""Tests for model call telemetry."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from modmind.telemetry import (
    OUTCOMES,
    TELEMETRY_SCHEMA_VERSION,
    Attempt,
    ModelSummary,
    Telemetry,
    TelemetryError,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
HOUR_1 = "2026-12-09T01:00:00+00:00"
HOUR_2 = "2026-12-09T02:00:00+00:00"
HOUR_3 = "2026-12-09T03:00:00+00:00"


def attempt(
    provider="google",
    model="gemini",
    outcome="success",
    timestamp=HOUR_1,
    latency=1.0,
    retry=0.0,
    error="",
):
    return Attempt(
        timestamp=timestamp,
        provider=provider,
        model=model,
        outcome=outcome,
        latency_seconds=latency,
        retry_after=retry,
        error_type=error,
    )


class AttemptTests(unittest.TestCase):
    def test_normalizes_and_round_trips(self):
        item = attempt(provider=" Google ", outcome=" SUCCESS ")

        self.assertEqual(item.provider, "google")
        self.assertEqual(item.outcome, "success")
        self.assertEqual(Attempt.from_dict(item.to_dict()), item)
        self.assertEqual(set(item.to_dict()), {
            "timestamp",
            "provider",
            "model",
            "outcome",
            "latency_seconds",
            "retry_after",
            "error_type",
        })

    def test_rejects_bad_text(self):
        for field, value in (
            ("provider", ""),
            ("model", ""),
            ("outcome", ""),
            ("timestamp", ""),
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    attempt(**{field: value})
        for field, value in (
            ("provider", 1),
            ("model", 1),
            ("outcome", 1),
            ("timestamp", 1),
        ):
            with self.subTest(field=field):
                with self.assertRaises(TypeError):
                    attempt(**{field: value})

    def test_rejects_bad_outcome(self):
        with self.assertRaises(ValueError):
            attempt(outcome="timeout")

    def test_rejects_bad_numbers(self):
        for value in (-1, float("inf"), float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    attempt(latency=value)
                with self.assertRaises(ValueError):
                    attempt(retry=value)
        for value in (True, "1"):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    attempt(latency=value)
                with self.assertRaises(TypeError):
                    attempt(retry=value)

    def test_rejects_bad_error_type(self):
        with self.assertRaises(TypeError):
            attempt(error=1)

    def test_rejects_bad_timestamp(self):
        with self.assertRaises(ValueError):
            attempt(timestamp="now")
        with self.assertRaises(ValueError):
            attempt(timestamp="2026-12-09T01:00:00")

    def test_rejects_non_dict(self):
        with self.assertRaises(TypeError):
            Attempt.from_dict([])

    def test_outcomes(self):
        self.assertEqual(
            set(OUTCOMES),
            {"success", "failure", "rate_limit", "no_key"},
        )


class TelemetryTests(unittest.TestCase):
    def make(self, records=None):
        if records is None:
            records = [
                attempt(outcome="success", timestamp=HOUR_1, latency=1),
                attempt(outcome="success", timestamp="2026-12-09T01:30:00+00:00", latency=3),
                attempt(outcome="rate_limit", timestamp=HOUR_2, latency=2, retry=60),
                attempt(outcome="no_key", timestamp=HOUR_1, latency=0),
                attempt(
                    outcome="failure",
                    timestamp=HOUR_3,
                    latency=4,
                    error="TypeError",
                ),
                attempt(
                    provider="mistral",
                    model="codestral",
                    outcome="success",
                    timestamp="2026-12-09T05:00:00+00:00",
                    latency=1.5,
                ),
            ]
        return Telemetry(records, clock=lambda: NOW)

    def test_record_and_clear(self):
        telemetry = Telemetry(clock=lambda: NOW)

        event = telemetry.record(" Google ", "gemini", " SUCCESS ", latency_seconds=2)

        self.assertEqual(event.provider, "google")
        self.assertEqual(event.outcome, "success")
        self.assertEqual(event.timestamp, "2026-12-09T12:00:00+00:00")
        self.assertEqual(telemetry.count(), 1)
        self.assertEqual(len(telemetry), 1)
        self.assertEqual(telemetry.attempts(), (event,))
        telemetry.clear()
        self.assertEqual(telemetry.count(), 0)

    def test_record_validation(self):
        telemetry = Telemetry(clock=lambda: NOW)

        with self.assertRaises(ValueError):
            telemetry.record("", "gemini", "success")
        with self.assertRaises(ValueError):
            telemetry.record("google", "", "success")
        with self.assertRaises(ValueError):
            telemetry.record("google", "gemini", "timeout")
        with self.assertRaises(ValueError):
            telemetry.record("google", "gemini", "success", latency_seconds=-1)
        with self.assertRaises(TypeError):
            telemetry.record("google", "gemini", "success", error_type=1)

    def test_clock_must_return_datetime(self):
        telemetry = Telemetry(clock=lambda: "now")

        with self.assertRaises(TypeError):
            telemetry.record("google", "gemini", "success")

    def test_default_and_naive_clock(self):
        telemetry = Telemetry()
        event = telemetry.record("local", "ollama", "success")
        self.assertTrue(event.timestamp.endswith("+00:00"))

        telemetry = Telemetry(clock=lambda: datetime(2026, 12, 9, 12, 0))
        event = telemetry.record("local", "ollama", "success")
        self.assertEqual(event.timestamp, "2026-12-09T12:00:00+00:00")

    def test_summaries(self):
        summaries = self.make().summaries()

        self.assertEqual(len(summaries), 2)
        google = summaries[0]
        self.assertEqual(google.provider, "google")
        self.assertEqual(google.model, "gemini")
        self.assertEqual(google.attempts, 5)
        self.assertEqual(google.successes, 2)
        self.assertEqual(google.failures, 1)
        self.assertEqual(google.rate_limits, 1)
        self.assertEqual(google.no_key, 1)
        self.assertEqual(google.success_rate, 0.4)
        self.assertEqual(google.average_latency_seconds, 2.0)
        self.assertEqual(google.p95_latency_seconds, 4.0)
        self.assertEqual(google.peak_hour_utc, 1)
        self.assertEqual(google.peak_hour_attempts, 3)
        self.assertEqual(google.last_seen, HOUR_3)
        self.assertEqual(google.to_dict()["attempts"], 5)

        mistral = summaries[1]
        self.assertEqual(mistral.provider, "mistral")
        self.assertEqual(mistral.success_rate, 1.0)

    def test_empty_summaries(self):
        self.assertEqual(Telemetry().summaries(), ())

    def test_hourly(self):
        telemetry = self.make()

        self.assertEqual(telemetry.hourly(), {1: 3, 2: 1, 3: 1, 5: 1})
        self.assertEqual(telemetry.hourly(provider=" Google "), {1: 3, 2: 1, 3: 1})
        self.assertEqual(telemetry.hourly(model="gemini"), {1: 3, 2: 1, 3: 1})
        self.assertEqual(telemetry.hourly(outcome=" SUCCESS "), {1: 2, 5: 1})
        with self.assertRaises(TypeError):
            telemetry.hourly(provider=1)
        with self.assertRaises(TypeError):
            telemetry.hourly(model=1)
        with self.assertRaises(ValueError):
            telemetry.hourly(outcome="timeout")

    def test_peak_hours(self):
        telemetry = self.make()

        self.assertEqual(telemetry.peak_hours(), ((1, 3), (2, 1), (3, 1)))
        self.assertEqual(telemetry.peak_hours(2), ((1, 3), (2, 1)))
        self.assertEqual(
            telemetry.peak_hours(provider="mistral"),
            ((5, 1),),
        )
        with self.assertRaises(ValueError):
            telemetry.peak_hours(0)
        with self.assertRaises(TypeError):
            telemetry.peak_hours(True)

    def test_report(self):
        report = self.make().report()

        self.assertEqual(report["schema_version"], TELEMETRY_SCHEMA_VERSION)
        self.assertEqual(report["generated_at"], "2026-12-09T12:00:00+00:00")
        self.assertEqual(report["records"], 6)
        self.assertEqual(report["models"][0]["provider"], "google")
        self.assertEqual(report["peak_hours_utc"][0], {"hour": 1, "attempts": 3})
        self.assertNotIn("prompt", json.dumps(report))
        self.assertNotIn("key_id", json.dumps(report))

    def test_save_and_load(self):
        telemetry = self.make()
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "telemetry.json"
            telemetry.save(path)
            loaded = Telemetry.load(path, clock=lambda: NOW)

        self.assertEqual(loaded.to_dict(), telemetry.to_dict())
        self.assertEqual(loaded.report()["records"], 6)

    def test_load_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bad.json"
            path.write_text("not json", encoding="utf-8")
            with self.assertRaises(TelemetryError):
                Telemetry.load(path)

            path.write_text("[]", encoding="utf-8")
            with self.assertRaises(TelemetryError):
                Telemetry.load(path)

            path.write_text(json.dumps({"schema_version": 2}), encoding="utf-8")
            with self.assertRaises(TelemetryError):
                Telemetry.load(path)

            path.write_text(
                json.dumps({"schema_version": TELEMETRY_SCHEMA_VERSION}),
                encoding="utf-8",
            )
            with self.assertRaises(TelemetryError):
                Telemetry.load(path)

            path.write_text(
                json.dumps({
                    "schema_version": TELEMETRY_SCHEMA_VERSION,
                    "records": [1],
                }),
                encoding="utf-8",
            )
            with self.assertRaises(TelemetryError):
                Telemetry.load(path)

            path.write_text(
                json.dumps({
                    "schema_version": TELEMETRY_SCHEMA_VERSION,
                    "records": [{"timestamp": "now"}],
                }),
                encoding="utf-8",
            )
            with self.assertRaises(TelemetryError):
                Telemetry.load(path)

    def test_constructor_validation(self):
        with self.assertRaises(TypeError):
            Telemetry(clock=1)
        with self.assertRaises(TypeError):
            Telemetry([1])

    def test_mapping_records(self):
        telemetry = Telemetry([attempt().to_dict()], clock=lambda: NOW)

        self.assertEqual(telemetry.count(), 1)
        self.assertEqual(telemetry.summaries()[0].attempts, 1)

    def test_summary_to_dict(self):
        summary = ModelSummary(
            provider="google",
            model="gemini",
            attempts=2,
            successes=1,
            failures=0,
            rate_limits=1,
            no_key=0,
            success_rate=0.5,
            average_latency_seconds=1.5,
            p95_latency_seconds=2.0,
            peak_hour_utc=3,
            peak_hour_attempts=2,
            last_seen=HOUR_3,
        )

        self.assertEqual(summary.to_dict()["success_rate"], 0.5)


if __name__ == "__main__":
    unittest.main()
