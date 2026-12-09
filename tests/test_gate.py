"""Tests for the read-only write gate and crisis lock."""

import tempfile
import unittest
from pathlib import Path

from modmind.gate import (
    DEFAULT_CRISIS_LOCK,
    CrisisLock,
    WriteGate,
    WriteGateError,
)


class CrisisLockTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.path = self.root / "state" / DEFAULT_CRISIS_LOCK

    def test_engage_and_release(self):
        lock = CrisisLock(self.path)

        self.assertFalse(lock.active)
        self.assertEqual(lock.engage(), self.path)
        self.assertTrue(lock.active)
        self.assertTrue(lock.status()["active"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), "crisis\n")

        lock.release()
        self.assertFalse(lock.active)
        lock.release()

    def test_bad_path(self):
        with self.assertRaises(TypeError):
            CrisisLock(1)


class WriteGateTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.write_root = self.root / "write"
        self.read_root = self.root / "read"
        self.write_root.mkdir()
        self.read_root.mkdir()
        self.lock_path = self.root / "CRISIS.lock"

    def test_write_roots(self):
        gate = WriteGate(write_roots=[self.write_root])

        self.assertTrue(gate.can_write(self.write_root))
        self.assertTrue(gate.can_write(self.write_root / "sub" / "a.txt"))
        self.assertFalse(gate.can_write(self.root / "other.txt"))
        self.assertEqual(
            gate.require_write(self.write_root / "a.txt"),
            (self.write_root / "a.txt").resolve(),
        )
        with self.assertRaises(WriteGateError):
            gate.require_write(self.root / "other.txt")

    def test_no_write_roots_denies_writes(self):
        gate = WriteGate()

        self.assertFalse(gate.can_write(self.root / "a.txt"))
        with self.assertRaises(WriteGateError):
            gate.require_write(self.root / "a.txt")

    def test_string_root(self):
        gate = WriteGate(write_roots=str(self.write_root))

        self.assertTrue(gate.can_write(self.write_root / "a.txt"))

    def test_none_root(self):
        gate = WriteGate(write_roots=None, read_roots=None)

        self.assertEqual(gate.write_roots, ())
        self.assertEqual(gate.read_roots, ())

    def test_traversal_is_denied(self):
        gate = WriteGate(write_roots=[self.write_root])

        self.assertFalse(gate.can_write(self.write_root / ".." / "outside.txt"))
        with self.assertRaises(WriteGateError):
            gate.require_write(self.write_root / ".." / "outside.txt")

    def test_read_roots(self):
        gate = WriteGate(read_roots=[self.read_root])

        self.assertTrue(gate.can_read(self.read_root / "a.txt"))
        self.assertFalse(gate.can_read(self.root / "other.txt"))
        self.assertEqual(
            gate.require_read(self.read_root / "a.txt"),
            (self.read_root / "a.txt").resolve(),
        )
        with self.assertRaises(WriteGateError):
            gate.require_read(self.root / "other.txt")

    def test_empty_read_roots_allows_all_reads(self):
        gate = WriteGate()

        self.assertTrue(gate.can_read(self.root / "a.txt"))
        self.assertEqual(
            gate.require_read(self.root / "a.txt"),
            (self.root / "a.txt").resolve(),
        )

    def test_crisis_blocks_writes_and_allows_reads(self):
        lock = CrisisLock(self.lock_path)
        gate = WriteGate(write_roots=[self.write_root], crisis_lock=lock)
        lock.engage()

        self.assertTrue(gate.crisis_active)
        self.assertTrue(gate.read_only)
        self.assertFalse(gate.can_write(self.write_root / "a.txt"))
        self.assertTrue(gate.can_read(self.write_root / "a.txt"))
        with self.assertRaises(WriteGateError):
            gate.require_write(self.write_root / "a.txt")

        lock.release()
        self.assertTrue(gate.can_write(self.write_root / "a.txt"))

    def test_crisis_path_and_object(self):
        gate = WriteGate(
            write_roots=[self.write_root],
            crisis_lock=str(self.lock_path),
        )
        self.assertIsInstance(gate.crisis, CrisisLock)

        gate = WriteGate(
            write_roots=[self.write_root],
            crisis_lock=CrisisLock(self.lock_path),
        )
        self.assertIsInstance(gate.crisis, CrisisLock)

    def test_dry_run_blocks_writes(self):
        gate = WriteGate(write_roots=[self.write_root], dry_run=True)

        self.assertTrue(gate.read_only)
        self.assertFalse(gate.can_write(self.write_root / "a.txt"))
        self.assertTrue(gate.can_read(self.write_root / "a.txt"))
        with self.assertRaises(WriteGateError):
            gate.require_write(self.write_root / "a.txt")

    def test_status(self):
        gate = WriteGate(
            write_roots=[self.write_root],
            read_roots=[self.read_root],
            crisis_lock=self.lock_path,
        )
        status = gate.status()

        self.assertFalse(status["crisis_active"])
        self.assertFalse(status["dry_run"])
        self.assertFalse(status["read_only"])
        self.assertEqual(status["write_roots"], [str(self.write_root.resolve())])
        self.assertEqual(status["read_roots"], [str(self.read_root.resolve())])

    def test_validation(self):
        with self.assertRaises(TypeError):
            WriteGate(write_roots=1)
        with self.assertRaises(TypeError):
            WriteGate(read_roots=1)
        with self.assertRaises(TypeError):
            WriteGate(dry_run=1)
        with self.assertRaises(TypeError):
            WriteGate(crisis_lock=1)
        with self.assertRaises(TypeError):
            WriteGate().can_write(1)
        with self.assertRaises(TypeError):
            WriteGate().can_read(1)
        with self.assertRaises(TypeError):
            WriteGate().require_write(1)
        with self.assertRaises(TypeError):
            WriteGate().require_read(1)


if __name__ == "__main__":
    unittest.main()
