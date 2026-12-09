"""Tests for the anomaly adapter."""

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from modmind.adapter import DEFAULT_DB_PATH, ModMindAdapter, modmind
from modmind.loom import Loom


FIXED_TIME = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)


class AdapterTestBase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "hotseat" / "memory.db"
        self.adapter = ModMindAdapter(self.db_path, clock=lambda: FIXED_TIME)


class AdapterWriteTests(AdapterTestBase):
    def test_construction_has_no_side_effects(self):
        old_cwd = os.getcwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(self.root)

        adapter = ModMindAdapter()

        self.assertEqual(adapter.db_path, DEFAULT_DB_PATH)
        self.assertFalse(Path("hotseat").exists())
        self.assertEqual(len(adapter.loom), 0)

    def test_log_writes_row_and_fiber(self):
        result = self.adapter.log_anomaly("FEP_DRIFT", "drift detected")

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["timestamp"], "2026-12-09T00:00:00+00:00")
        self.assertEqual(len(result["loom_hash"]), 16)
        int(result["loom_hash"], 16)
        self.assertEqual(len(self.adapter.loom), 1)
        self.assertTrue(self.adapter.loom.verify())

        rows = self.adapter.recent_anomalies()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event_type"], "FEP_DRIFT")
        self.assertEqual(rows[0]["description"], "drift detected")
        self.assertEqual(rows[0]["metadata"], "")

    def test_log_creates_nested_parent(self):
        adapter = ModMindAdapter(self.root / "a" / "b" / "memory.db")

        result = adapter.log_anomaly("EVENT", "text")

        self.assertEqual(result["status"], "success")
        self.assertTrue((self.root / "a" / "b" / "memory.db").exists())

    def test_metadata_mapping_is_json(self):
        self.adapter.log_anomaly("EVENT", "text", {"b": 2, "a": 1})

        row = self.adapter.recent_anomalies()[0]
        self.assertEqual(row["metadata"], '{"a": 1, "b": 2}')
        self.assertEqual(json.loads(row["metadata"]), {"a": 1, "b": 2})

    def test_metadata_other_types(self):
        self.adapter.log_anomaly("ONE", "text", [1, 2])
        self.adapter.log_anomaly("TWO", "text", 7)
        self.adapter.log_anomaly("THREE", "text", None)

        rows = self.adapter.recent_anomalies()
        by_type = {row["event_type"]: row["metadata"] for row in rows}
        self.assertEqual(by_type["ONE"], "[1, 2]")
        self.assertEqual(by_type["TWO"], "7")
        self.assertEqual(by_type["THREE"], "")

    def test_rejects_bad_arguments_before_database_write(self):
        with self.assertRaises(TypeError):
            self.adapter.log_anomaly(1, "text")
        with self.assertRaises(ValueError):
            self.adapter.log_anomaly("   ", "text")
        with self.assertRaises(TypeError):
            self.adapter.log_anomaly("EVENT", None)

        self.assertFalse(self.db_path.exists())
        self.assertEqual(len(self.adapter.loom), 0)

    def test_database_error_returns_error_and_keeps_loom(self):
        with mock.patch.object(
            self.adapter,
            "_connect",
            side_effect=sqlite3.OperationalError("boom"),
        ):
            result = self.adapter.log_anomaly("EVENT", "text")

        self.assertEqual(result["status"], "error")
        self.assertIn("DB Log failed: boom", result["message"])
        self.assertEqual(len(self.adapter.loom), 0)

    def test_parent_creation_error_returns_error(self):
        blocked = self.root / "blocked"
        blocked.write_text("not a directory", encoding="utf-8")
        adapter = ModMindAdapter(blocked / "memory.db")

        result = adapter.log_anomaly("EVENT", "text")

        self.assertEqual(result["status"], "error")
        self.assertIn("DB Log failed:", result["message"])

    def test_logs_accumulate(self):
        first = self.adapter.log_anomaly("ONE", "first")
        second = self.adapter.log_anomaly("TWO", "second")

        self.assertNotEqual(first["loom_hash"], second["loom_hash"])
        self.assertEqual(len(self.adapter.loom), 2)
        self.assertEqual(
            [row["event_type"] for row in self.adapter.recent_anomalies()],
            ["TWO", "ONE"],
        )

    def test_naive_clock_is_treated_as_utc(self):
        adapter = ModMindAdapter(self.db_path, clock=lambda: datetime(2026, 1, 1))

        result = adapter.log_anomaly("EVENT", "text")

        self.assertEqual(result["timestamp"], "2026-01-01T00:00:00+00:00")

    def test_aware_clock_is_converted_to_utc(self):
        zone = timezone(timedelta(hours=2))
        adapter = ModMindAdapter(
            self.db_path,
            clock=lambda: datetime(2026, 1, 1, 0, 0, tzinfo=zone),
        )

        result = adapter.log_anomaly("EVENT", "text")

        self.assertEqual(result["timestamp"], "2025-12-31T22:00:00+00:00")

    def test_clock_must_return_datetime(self):
        adapter = ModMindAdapter(self.db_path, clock=lambda: "now")

        with self.assertRaises(TypeError):
            adapter.log_anomaly("EVENT", "text")

    def test_memory_database_skips_parent_creation(self):
        adapter = ModMindAdapter(":memory:")

        result = adapter.log_anomaly("EVENT", "text")

        self.assertEqual(result["status"], "success")
        self.assertEqual(adapter.recent_anomalies(), [])

    def test_injected_loom_is_used(self):
        loom = Loom("test-seed")
        adapter = ModMindAdapter(self.db_path, loom=loom)

        result = adapter.log_anomaly("EVENT", "text")

        self.assertEqual(len(loom), 1)
        self.assertEqual(result["loom_hash"], loom.collective_hash[:16])


class AdapterReadTests(AdapterTestBase):
    def test_recent_is_newest_first_with_limit(self):
        for name in ("A", "B", "C"):
            self.adapter.log_anomaly(name, name)

        rows = self.adapter.recent_anomalies(limit=2)

        self.assertEqual([row["event_type"] for row in rows], ["C", "B"])

    def test_recent_limit_validation(self):
        with self.assertRaises(ValueError):
            self.adapter.recent_anomalies(limit=0)
        with self.assertRaises(TypeError):
            self.adapter.recent_anomalies(limit=True)
        with self.assertRaises(TypeError):
            self.adapter.recent_anomalies(limit="5")

    def test_recent_on_empty_database(self):
        self.assertEqual(self.adapter.recent_anomalies(), [])

    def test_export_jsonl_writes_oldest_first(self):
        self.adapter.log_anomaly("A", "first")
        self.adapter.log_anomaly("B", "second")
        target = self.root / "exports" / "anomaly.jsonl"

        written = self.adapter.export_jsonl(target)

        self.assertEqual(written, target)
        lines = target.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        records = [json.loads(line) for line in lines]
        self.assertEqual([record["event_type"] for record in records], ["A", "B"])
        self.assertEqual(
            set(records[0]),
            {"id", "timestamp", "event_type", "description", "metadata"},
        )
        self.assertEqual(
            [path.name for path in target.parent.iterdir() if path.name.endswith(".tmp")],
            [],
        )

    def test_export_empty_database(self):
        target = self.root / "empty.jsonl"

        self.adapter.export_jsonl(target)

        self.assertEqual(target.read_text(encoding="utf-8"), "")

    def test_export_failure_keeps_old_file(self):
        self.adapter.log_anomaly("A", "first")
        target = self.root / "anomaly.jsonl"
        self.adapter.export_jsonl(target)
        before = target.read_text(encoding="utf-8")

        with mock.patch(
            "modmind.adapter.atomic_write_text",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                self.adapter.export_jsonl(target)

        self.assertEqual(target.read_text(encoding="utf-8"), before)


class AdapterSingletonTests(unittest.TestCase):
    def test_module_level_instance(self):
        self.assertIsInstance(modmind, ModMindAdapter)
        self.assertEqual(modmind.db_path, DEFAULT_DB_PATH)
        self.assertEqual(len(modmind.loom), 0)


if __name__ == "__main__":
    unittest.main()
