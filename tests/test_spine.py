"""Tests for the append-only event spine and token accounting."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from modmind.spine import (
    SPINE_SCHEMA_VERSION,
    Spine,
    SpineError,
    SpineEvent,
    TokenBudget,
    TokenBudgetExceeded,
    TokenUsage,
    estimate_tokens,
)

FIXED_TIME = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
FIXED_ISO = "2026-12-09T00:00:00+00:00"


class TokenTests(unittest.TestCase):
    def test_estimate_tokens(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertEqual(estimate_tokens("abcde"), 2)
        self.assertEqual(estimate_tokens("abcd", divisor=1), 4)

    def test_estimate_tokens_validation(self):
        with self.assertRaises(TypeError):
            estimate_tokens(1)
        with self.assertRaises(TypeError):
            estimate_tokens("text", divisor=True)
        with self.assertRaises(ValueError):
            estimate_tokens("text", divisor=0)

    def test_usage(self):
        usage = TokenUsage(prompt=1, completion=2, total=3, limit=10)

        self.assertEqual(usage.to_dict()["total"], 3)
        self.assertEqual(TokenUsage.from_dict(usage.to_dict()), usage)

    def test_usage_validation(self):
        with self.assertRaises(ValueError):
            TokenUsage(prompt=1, completion=2, total=4)
        with self.assertRaises(ValueError):
            TokenUsage(prompt=-1, completion=2, total=1)
        with self.assertRaises(TypeError):
            TokenUsage(prompt=True, completion=2, total=3)
        with self.assertRaises(TypeError):
            TokenUsage(prompt=1, completion=2, total=3, estimated="yes")
        with self.assertRaises(TypeError):
            TokenUsage.from_dict([])

    def test_budget(self):
        budget = TokenBudget(limit=10)

        self.assertEqual(budget.remaining, 10)
        self.assertTrue(budget.can_spend(10))
        self.assertFalse(budget.can_spend(11))
        self.assertEqual(budget.spend(4), 4)
        self.assertEqual(budget.remaining, 6)
        budget.spend(10)
        self.assertTrue(budget.over_budget)
        self.assertEqual(budget.remaining, 0)
        budget.reset()
        self.assertEqual(budget.used, 0)

    def test_budget_round_trip(self):
        budget = TokenBudget(limit=100, used=25)

        self.assertEqual(TokenBudget.from_dict(budget.to_dict()), budget)

    def test_budget_validation(self):
        with self.assertRaises(ValueError):
            TokenBudget(limit=-1)
        with self.assertRaises(ValueError):
            TokenBudget(limit=1, used=-1)
        with self.assertRaises(TypeError):
            TokenBudget(limit=True)
        with self.assertRaises(ValueError):
            TokenBudget(limit=1).can_spend(-1)
        with self.assertRaises(ValueError):
            TokenBudget(limit=1).spend(-1)
        with self.assertRaises(TypeError):
            TokenBudget.from_dict([])


class EventTests(unittest.TestCase):
    def event(self, **kwargs):
        values = {
            "event_id": "e1",
            "timestamp": FIXED_ISO,
            "kind": "note",
            "actor": "operator",
        }
        values.update(kwargs)
        return SpineEvent(**values)

    def test_to_dict_and_from_dict(self):
        event = self.event(
            subject="core",
            payload={"a": 1},
            tokens=TokenUsage(1, 2, 3),
            parent_id="e0",
        )

        payload = event.to_dict()

        self.assertEqual(payload["subject"], "core")
        self.assertEqual(payload["tokens"]["total"], 3)
        self.assertEqual(SpineEvent.from_dict(payload), event)

    def test_validation(self):
        with self.assertRaises(ValueError):
            self.event(event_id="")
        with self.assertRaises(ValueError):
            self.event(kind="")
        with self.assertRaises(ValueError):
            self.event(actor="")
        with self.assertRaises(ValueError):
            self.event(timestamp="now")
        with self.assertRaises(ValueError):
            self.event(timestamp="2026-12-09T00:00:00")
        with self.assertRaises(ValueError):
            self.event(schema_version=2)
        with self.assertRaises(TypeError):
            self.event(schema_version=True)
        with self.assertRaises(TypeError):
            self.event(payload=[])
        with self.assertRaises(TypeError):
            self.event(tokens={})
        with self.assertRaises(TypeError):
            self.event(parent_id=1)
        with self.assertRaises(TypeError):
            self.event(subject=1)
        with self.assertRaises(TypeError):
            self.event(event_id=1)
        with self.assertRaises(TypeError):
            self.event(kind=1)
        with self.assertRaises(TypeError):
            self.event(actor=1)
        with self.assertRaises(TypeError):
            self.event(timestamp=1)
        with self.assertRaises(ValueError):
            self.event(timestamp="")

    def test_from_dict_rejects_non_dict(self):
        with self.assertRaises(TypeError):
            SpineEvent.from_dict([])

    def test_from_dict_rejects_bad_tokens(self):
        payload = {
            "event_id": "e1",
            "timestamp": FIXED_ISO,
            "kind": "note",
            "actor": "operator",
            "tokens": [],
        }

        with self.assertRaises(TypeError):
            SpineEvent.from_dict(payload)

    def test_schema_constant(self):
        self.assertEqual(SPINE_SCHEMA_VERSION, 1)


class SpineTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.path = self.root / "spine" / "events.jsonl"
        self.ids = iter(["e1", "e2", "e3", "e4", "e5"])
        self.spine = Spine(
            self.path,
            clock=lambda: FIXED_TIME,
            id_factory=lambda: next(self.ids),
        )

    def test_append_creates_parent_and_event(self):
        event = self.spine.append("prompt", "operator", "core", {"text": "hi"})

        self.assertEqual(event.event_id, "e1")
        self.assertEqual(event.timestamp, FIXED_ISO)
        self.assertEqual(event.kind, "prompt")
        self.assertTrue(self.path.exists())
        self.assertEqual(len(self.path.read_text(encoding="utf-8").splitlines()), 1)

    def test_append_and_replay(self):
        self.spine.append("one", "operator")
        self.spine.append("two", "revolver", tokens=TokenUsage(1, 2, 3))

        events = self.spine.replay()

        self.assertEqual([event.kind for event in events], ["one", "two"])
        self.assertEqual(events[1].tokens.total, 3)
        self.assertEqual(self.spine.count(), 2)
        self.assertTrue(self.spine.verify())

    def test_replay_filters(self):
        self.spine.append("one", "operator", "a")
        self.spine.append("two", "operator", "b")
        self.spine.append("two", "revolver", "a")

        self.assertEqual(len(self.spine.replay(kind="two")), 2)
        self.assertEqual(len(self.spine.replay(actor="operator")), 2)
        self.assertEqual(len(self.spine.replay(subject="a")), 2)

    def test_replay_limit(self):
        for name in ("one", "two", "three"):
            self.spine.append(name, "operator")

        self.assertEqual(
            [event.kind for event in self.spine.replay(limit=2)],
            ["two", "three"],
        )
        self.assertEqual(
            [event.kind for event in self.spine.tail(1)],
            ["three"],
        )

    def test_replay_limit_validation(self):
        with self.assertRaises(ValueError):
            self.spine.replay(limit=0)
        with self.assertRaises(TypeError):
            self.spine.replay(limit=True)

    def test_verify_detects_duplicate_ids(self):
        duplicate = Spine(
            self.path,
            clock=lambda: FIXED_TIME,
            id_factory=lambda: "same",
        )
        duplicate.append("one", "operator")
        duplicate.append("two", "operator")

        self.assertFalse(duplicate.verify())

    def test_compact_removes_partial_line(self):
        self.spine.append("one", "operator")
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write('{"partial": ')

        self.assertEqual(self.spine.compact(), 1)
        self.assertEqual(self.spine.count(), 1)
        self.assertEqual(
            [path.name for path in self.path.parent.iterdir() if path.name.endswith(".tmp")],
            [],
        )

    def test_partial_trailing_line_is_ignored(self):
        self.spine.append("one", "operator")
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write('{"partial": ')

        self.assertEqual(len(self.spine.replay()), 1)
        self.assertTrue(self.spine.verify())

    def test_corrupt_middle_line_raises(self):
        self.spine.append("one", "operator")
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write("not json\n")
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "event_id": "e9",
                        "timestamp": FIXED_ISO,
                        "kind": "two",
                        "actor": "operator",
                    }
                )
                + "\n"
            )

        with self.assertRaises(SpineError):
            self.spine.replay()

    def test_invalid_event_line_raises(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"event_id": "x"}\n', encoding="utf-8")

        with self.assertRaises(SpineError):
            self.spine.replay()

    def test_invalid_utf8_raises(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_bytes(b"\xff\n")

        with self.assertRaises(SpineError):
            self.spine.replay()

    def test_append_rejects_json_unsafe_payload(self):
        with self.assertRaises(SpineError):
            self.spine.append("one", "operator", payload={"x": object()})

        self.assertFalse(self.path.exists())

    def test_append_rejects_non_dict_payload(self):
        with self.assertRaises(TypeError):
            self.spine.append("one", "operator", payload=[])

    def test_append_directory_error(self):
        directory = self.root / "as_dir"
        directory.mkdir()
        spine = Spine(directory)

        with self.assertRaises(SpineError):
            spine.append("one", "operator")

    def test_construction_has_no_side_effects(self):
        Spine(self.path)

        self.assertFalse(self.path.exists())

    def test_replay_missing_file(self):
        self.assertEqual(self.spine.replay(), [])
        self.assertEqual(self.spine.count(), 0)

    def test_blank_lines_are_skipped(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("\n\n", encoding="utf-8")

        self.assertEqual(self.spine.replay(), [])

    def test_clock_must_return_datetime(self):
        spine = Spine(
            self.path,
            clock=lambda: "now",
            id_factory=lambda: "e1",
        )

        with self.assertRaises(TypeError):
            spine.append("one", "operator")

    def test_naive_clock_is_treated_as_utc(self):
        spine = Spine(
            self.path,
            clock=lambda: datetime(2026, 12, 9, 0, 0),
            id_factory=lambda: "e1",
        )

        event = spine.append("one", "operator")

        self.assertEqual(event.timestamp, FIXED_ISO)

    def test_constructor_validation(self):
        with self.assertRaises(TypeError):
            Spine(self.path, clock=1)
        with self.assertRaises(TypeError):
            Spine(self.path, id_factory=1)

    def test_token_budget_exceeded_is_a_spine_error(self):
        self.assertTrue(issubclass(TokenBudgetExceeded, SpineError))


if __name__ == "__main__":
    unittest.main()
