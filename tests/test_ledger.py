"""Tests for the governance ledger."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modmind.ledger import SCHEMA_VERSION, GovernanceLedger, LedgerError


class LedgerTestBase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.path = self.root / "logs" / "ledger.json"
        self.ledger = GovernanceLedger(self.path)


class LedgerTests(LedgerTestBase):
    def test_missing_ledger_is_empty(self):
        self.assertEqual(self.ledger.entries(), [])
        self.assertEqual(len(self.ledger), 0)

    def test_append_creates_file_and_record(self):
        record = {"event": "EVOLUTION_APPLIED", "target": "core"}

        stored = self.ledger.append(record)

        self.assertEqual(stored, record)
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], SCHEMA_VERSION)
        self.assertEqual(payload["entries"], [record])
        self.assertEqual(self.ledger.entries(), [record])

    def test_append_keeps_order(self):
        self.ledger.append({"event": "ONE"})
        self.ledger.append({"event": "TWO"})

        self.assertEqual(
            [record["event"] for record in self.ledger.entries()],
            ["ONE", "TWO"],
        )
        self.assertEqual(len(self.ledger), 2)

    def test_entries_returns_copies(self):
        self.ledger.append({"event": "ONE"})
        entries = self.ledger.entries()

        entries[0]["event"] = "CHANGED"
        entries.append({"event": "EXTRA"})

        self.assertEqual(self.ledger.entries(), [{"event": "ONE"}])

    def test_rejects_record_without_event(self):
        with self.assertRaises(ValueError):
            self.ledger.append({"target": "core"})
        with self.assertRaises(ValueError):
            self.ledger.append({"event": "   "})

        self.assertFalse(self.path.exists())

    def test_rejects_non_mapping(self):
        with self.assertRaises(TypeError):
            self.ledger.append(["event"])

    def test_corrupt_ledger_raises_and_is_not_overwritten(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{broken", encoding="utf-8")

        with self.assertRaises(LedgerError):
            self.ledger.entries()
        with self.assertRaises(LedgerError):
            self.ledger.append({"event": "ONE"})

        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")

    def test_wrong_schema_raises(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"schema_version": 99, "entries": []}),
            encoding="utf-8",
        )

        with self.assertRaises(LedgerError):
            self.ledger.entries()

    def test_non_list_entries_raises(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"schema_version": SCHEMA_VERSION, "entries": {}}),
            encoding="utf-8",
        )

        with self.assertRaises(LedgerError):
            self.ledger.entries()

    def test_non_object_record_raises(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text(
            json.dumps({"schema_version": SCHEMA_VERSION, "entries": [1]}),
            encoding="utf-8",
        )

        with self.assertRaises(LedgerError):
            self.ledger.entries()

    def test_non_object_document_raises(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("[]", encoding="utf-8")

        with self.assertRaises(LedgerError):
            self.ledger.entries()

    def test_write_failure_raises_and_keeps_old_file(self):
        self.ledger.append({"event": "ONE"})
        before = self.path.read_text(encoding="utf-8")

        with mock.patch(
            "modmind.ledger.atomic_write_json",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(LedgerError):
                self.ledger.append({"event": "TWO"})

        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(self.ledger.entries(), [{"event": "ONE"}])


if __name__ == "__main__":
    unittest.main()
