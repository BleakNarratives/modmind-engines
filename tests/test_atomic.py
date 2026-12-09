"""Tests for atomic file writes."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modmind.atomic import (
    TMP_SUFFIX,
    _sync_directory,
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    read_json,
)


class AtomicTestBase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)

    def temp_files(self):
        return [
            path
            for path in self.root.rglob("*")
            if path.is_file() and path.name.endswith(TMP_SUFFIX)
        ]


class AtomicWriteTextTests(AtomicTestBase):
    def test_creates_parent_directories(self):
        target = self.root / "a" / "b" / "note.txt"

        written = atomic_write_text(target, "hello")

        self.assertEqual(written, target)
        self.assertEqual(target.read_text(encoding="utf-8"), "hello")

    def test_replaces_existing_content(self):
        target = self.root / "note.txt"
        target.write_text("old", encoding="utf-8")

        atomic_write_text(target, "new")

        self.assertEqual(target.read_text(encoding="utf-8"), "new")

    def test_uses_tmp_sibling_and_os_replace(self):
        target = self.root / "state.json"
        calls = []
        real_replace = os.replace

        def spy(source, destination):
            calls.append((Path(source), Path(destination)))
            return real_replace(source, destination)

        with mock.patch("modmind.atomic.os.replace", side_effect=spy):
            atomic_write_text(target, "data")

        self.assertEqual(len(calls), 1)
        source, destination = calls[0]
        self.assertTrue(source.name.endswith(TMP_SUFFIX))
        self.assertTrue(source.name.startswith("."))
        self.assertEqual(source.parent, target.parent)
        self.assertEqual(destination, target)
        self.assertFalse(source.exists())

    def test_leaves_no_temp_files(self):
        target = self.root / "note.txt"

        atomic_write_text(target, "data")

        self.assertEqual(self.temp_files(), [])

    def test_failed_replace_keeps_old_file_and_cleans_up(self):
        target = self.root / "state.json"
        atomic_write_text(target, "old")

        with mock.patch(
            "modmind.atomic.os.replace",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                atomic_write_text(target, "new")

        self.assertEqual(target.read_text(encoding="utf-8"), "old")
        self.assertEqual(self.temp_files(), [])

    def test_rejects_non_text(self):
        with self.assertRaises(TypeError):
            atomic_write_text(self.root / "note.txt", b"bytes")

    def test_writes_unicode_exactly(self):
        target = self.root / "note.txt"
        text = "line one\nline two\ncaf\u00e9"

        atomic_write_text(target, text)

        self.assertEqual(target.read_bytes(), text.encode("utf-8"))

    def test_sets_explicit_mode(self):
        target = self.root / "secret.txt"

        atomic_write_text(target, "data", mode=0o600)

        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_keeps_existing_mode(self):
        target = self.root / "state.json"
        atomic_write_text(target, "one", mode=0o600)

        atomic_write_text(target, "two")

        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)


class AtomicWriteBytesTests(AtomicTestBase):
    def test_writes_bytes_and_parents(self):
        target = self.root / "nested" / "blob.bin"

        written = atomic_write_bytes(target, b"\x00\x01binary")

        self.assertEqual(written, target)
        self.assertEqual(target.read_bytes(), b"\x00\x01binary")

    def test_empty_bytes(self):
        target = self.root / "empty.bin"

        atomic_write_bytes(target, b"")

        self.assertEqual(target.read_bytes(), b"")

    def test_rejects_text(self):
        with self.assertRaises(TypeError):
            atomic_write_bytes(self.root / "blob.bin", "text")


class DirectorySyncTests(AtomicTestBase):
    def test_unavailable_directory_open_is_ignored(self):
        with mock.patch("modmind.atomic.os.open", side_effect=OSError("no open")):
            _sync_directory(self.root)

    def test_directory_sync_failure_is_ignored(self):
        with mock.patch("modmind.atomic.os.fsync", side_effect=OSError("no sync")):
            _sync_directory(self.root)

    def test_cleanup_handles_missing_temp_file(self):
        target = self.root / "state.json"
        atomic_write_text(target, "old")

        def lose_temp_then_fail(source, destination):
            Path(source).unlink()
            raise OSError("replace failed")

        with mock.patch(
            "modmind.atomic.os.replace",
            side_effect=lose_temp_then_fail,
        ):
            with self.assertRaises(OSError):
                atomic_write_text(target, "new")

        self.assertEqual(target.read_text(encoding="utf-8"), "old")


class AtomicJsonTests(AtomicTestBase):
    def test_round_trip_and_sorted_keys(self):
        target = self.root / "payload.json"
        payload = {"b": [1, 2], "a": "text"}

        atomic_write_json(target, payload)

        text = target.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        self.assertLess(text.index('"a"'), text.index('"b"'))
        self.assertEqual(read_json(target), payload)

    def test_rejects_non_finite_numbers_and_keeps_old_file(self):
        target = self.root / "payload.json"
        atomic_write_json(target, {"ok": True})
        before = target.read_text(encoding="utf-8")

        with self.assertRaises(ValueError):
            atomic_write_json(target, {"bad": float("nan")})

        self.assertEqual(target.read_text(encoding="utf-8"), before)
        self.assertEqual(self.temp_files(), [])

    def test_rejects_unserializable_payload(self):
        target = self.root / "payload.json"

        with self.assertRaises(TypeError):
            atomic_write_json(target, {"bad": object()})

        self.assertFalse(target.exists())

    def test_read_json_missing_file(self):
        missing = self.root / "missing.json"

        with self.assertRaises(FileNotFoundError):
            read_json(missing)
        self.assertEqual(read_json(missing, default={"fallback": True}), {"fallback": True})

    def test_read_json_rejects_corrupt_file(self):
        target = self.root / "broken.json"
        target.write_text("{not json", encoding="utf-8")

        with self.assertRaises(json.JSONDecodeError):
            read_json(target)


if __name__ == "__main__":
    unittest.main()
