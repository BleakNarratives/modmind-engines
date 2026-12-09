"""Tests for the headless in-process session."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from modmind.gate import CrisisLock, WriteGate, WriteGateError
from modmind.headless import HeadlessError, HeadlessSession, embed
from modmind.spine import SpineError

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


class HeadlessTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.spine_path = self.root / "data" / "spine.jsonl"
        self.lock_path = self.root / "CRISIS.lock"
        self.clock = lambda: NOW

    def make(self, **kwargs):
        kwargs.setdefault("crisis_lock", self.lock_path)
        kwargs.setdefault("clock", self.clock)
        return HeadlessSession(self.spine_path, **kwargs)

    def test_session_lifecycle(self):
        session = self.make(actor="scout", session_id="s1", metadata={"x": 1})

        with session:
            self.assertEqual(session.count(), 1)
            session.append("note", "core", {"a": 1})
            self.assertEqual(session.count(), 2)

        events = session.replay()
        self.assertEqual(
            [event.kind for event in events],
            ["session_start", "note", "session_end"],
        )
        self.assertEqual(events[0].actor, "scout")
        self.assertEqual(events[0].subject, "s1")
        self.assertEqual(events[0].payload["metadata"], {"x": 1})
        self.assertFalse(events[0].payload["gate"]["read_only"])
        self.assertEqual(events[2].payload["status"], "ok")
        self.assertEqual(events[2].payload["events"], 2)

    def test_default_gate_and_clock(self):
        session = HeadlessSession(
            self.spine_path,
            crisis_lock=self.lock_path,
        )

        with session:
            pass

        self.assertEqual(session.count(), 2)
        self.assertTrue(session.replay()[0].timestamp)

    def test_gate_without_spine_access(self):
        gate = WriteGate(write_roots=(self.root / "other",))

        with self.assertRaises(WriteGateError):
            with self.make(gate=gate):
                pass

    def test_crisis_is_read_only(self):
        CrisisLock(self.lock_path).engage()
        session = self.make()

        with session:
            self.assertEqual(session.count(), 0)
            with self.assertRaises(WriteGateError):
                session.append("note")

        self.assertEqual(session.count(), 0)

    def test_dry_run_is_read_only(self):
        gate = WriteGate(
            write_roots=(self.spine_path.parent,),
            dry_run=True,
        )
        session = self.make(gate=gate)

        with session:
            self.assertEqual(session.count(), 0)
            with self.assertRaises(WriteGateError):
                session.append("note")

        self.assertEqual(session.count(), 0)

    def test_append_before_enter(self):
        session = self.make()

        with self.assertRaises(HeadlessError):
            session.append("note")

        with session:
            pass

    def test_append_after_close(self):
        session = self.make()
        with session:
            pass

        with self.assertRaises(HeadlessError):
            session.append("note")

    def test_close_is_idempotent(self):
        session = self.make()
        with session:
            pass
        session.close()
        session.close()

        self.assertEqual(session.count(), 2)

    def test_exception_records_error_type(self):
        session = self.make()

        with self.assertRaises(ValueError):
            with session:
                raise ValueError("boom")

        end = session.replay()[-1]
        self.assertEqual(end.payload["status"], "error")
        self.assertEqual(end.payload["error_type"], "ValueError")

    def test_close_failure_does_not_mask_active_exception(self):
        session = self.make()
        session.__enter__()

        with mock.patch.object(
            session.spine,
            "append",
            side_effect=SpineError("boom"),
        ):
            self.assertFalse(session.__exit__(ValueError, ValueError, None))

    def test_close_failure_without_exception_raises(self):
        session = self.make()
        session.__enter__()

        with mock.patch.object(
            session.spine,
            "append",
            side_effect=SpineError("boom"),
        ):
            with self.assertRaises(SpineError):
                session.__exit__(None, None, None)

    def test_enter_twice_and_closed(self):
        session = self.make()
        session.__enter__()

        with self.assertRaises(HeadlessError):
            session.__enter__()

        session.close()
        with self.assertRaises(HeadlessError):
            session.__enter__()

    def test_close_before_enter(self):
        session = self.make()
        session.close()

        with self.assertRaises(HeadlessError):
            session.__enter__()

    def test_status_validation(self):
        session = self.make()
        session.__enter__()

        with self.assertRaises(ValueError):
            session.close(status="")
        with self.assertRaises(TypeError):
            session.close(error_type=1)

        session.close()

    def test_payload_must_be_mapping(self):
        session = self.make()

        with session:
            with self.assertRaises(TypeError):
                session.append("note", payload=[])

    def test_replay_and_tail(self):
        session = self.make()

        with session:
            session.append("note", "a")
            session.append("note", "b")

        self.assertEqual(len(session.replay(kind="note")), 2)
        self.assertEqual(session.replay(kind="note")[-1].subject, "b")
        self.assertEqual(session.tail(1)[0].kind, "session_end")

    def test_embed_from_mapping(self):
        session = embed(
            {
                "spine_path": self.spine_path,
                "actor": "scout",
                "session_id": "s1",
            },
            crisis_lock=self.lock_path,
            clock=self.clock,
        )

        with session:
            session.append("note")

        self.assertEqual(session.actor, "scout")
        self.assertEqual(session.session_id, "s1")
        self.assertEqual(session.count(), 3)

    def test_embed_none(self):
        session = embed(
            spine_path=self.spine_path,
            crisis_lock=self.lock_path,
            clock=self.clock,
        )

        with session:
            pass

        self.assertEqual(session.count(), 2)

    def test_embed_validation(self):
        with self.assertRaises(TypeError):
            embed(1)
        with self.assertRaises(TypeError):
            embed({"unknown": 1})

    def test_constructor_validation(self):
        with self.assertRaises(TypeError):
            HeadlessSession(self.spine_path, gate="x")
        with self.assertRaises(TypeError):
            HeadlessSession(self.spine_path, metadata=[])
        with self.assertRaises(TypeError):
            HeadlessSession(self.spine_path, clock=1)
        with self.assertRaises(ValueError):
            HeadlessSession(self.spine_path, actor="")
        with self.assertRaises(ValueError):
            HeadlessSession(self.spine_path, session_id="")
        with self.assertRaises(TypeError):
            HeadlessSession(self.spine_path, actor=1)
        with self.assertRaises(TypeError):
            HeadlessSession(self.spine_path, session_id=1)

    def test_write_roots_none_and_string(self):
        session = HeadlessSession(
            self.spine_path,
            write_roots=None,
            crisis_lock=self.lock_path,
            clock=self.clock,
        )
        with session:
            pass

        session = HeadlessSession(
            self.spine_path,
            write_roots=str(self.spine_path.parent),
            crisis_lock=self.lock_path,
            clock=self.clock,
        )
        with session:
            pass

    def test_clock_must_return_datetime(self):
        session = HeadlessSession(
            self.spine_path,
            crisis_lock=self.lock_path,
            clock=lambda: "now",
        )

        with self.assertRaises(TypeError):
            with session:
                pass

    def test_naive_clock(self):
        session = HeadlessSession(
            self.spine_path,
            crisis_lock=self.lock_path,
            clock=lambda: datetime(2026, 12, 9, 12, 0),
        )

        with session:
            pass

        self.assertTrue(session.replay()[0].timestamp.endswith("+00:00"))

    def test_exit_after_close(self):
        session = self.make()

        with session:
            session.close()

        self.assertEqual(session.count(), 2)


if __name__ == "__main__":
    unittest.main()
