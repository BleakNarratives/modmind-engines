"""Tests for the deterministic fiber chain."""

import json
import tempfile
import unittest
from pathlib import Path

from modmind.loom import (
    GENESIS_SEED,
    DataFiber,
    DataLoom,
    Loom,
    LoomError,
    LoomIntegrityError,
)


class DataFiberTests(unittest.TestCase):
    def test_default_source(self):
        fiber = DataFiber("event")

        self.assertEqual(fiber.source, "modmind")
        self.assertEqual(len(fiber.digest), 64)

    def test_digest_is_stable(self):
        self.assertEqual(DataFiber("event", "a").digest, DataFiber("event", "a").digest)

    def test_digest_changes_with_data(self):
        self.assertNotEqual(DataFiber("one", "a").digest, DataFiber("two", "a").digest)

    def test_digest_changes_with_source(self):
        self.assertNotEqual(DataFiber("one", "a").digest, DataFiber("one", "b").digest)

    def test_to_dict(self):
        fiber = DataFiber("event", "source")

        payload = fiber.to_dict()

        self.assertEqual(payload["data"], "event")
        self.assertEqual(payload["source"], "source")
        self.assertEqual(payload["digest"], fiber.digest)

    def test_rejects_bad_values(self):
        with self.assertRaises(TypeError):
            DataFiber(1)
        with self.assertRaises(TypeError):
            DataFiber("event", 1)
        with self.assertRaises(ValueError):
            DataFiber("event", "")


class LoomTests(unittest.TestCase):
    def test_genesis_hash_is_deterministic(self):
        first = Loom()
        second = Loom()

        self.assertEqual(first.collective_hash, second.collective_hash)
        self.assertEqual(len(first.collective_hash), 64)
        self.assertEqual(first.seed, GENESIS_SEED)
        self.assertTrue(first.verify())

    def test_seed_changes_genesis(self):
        self.assertNotEqual(Loom("one").collective_hash, Loom("two").collective_hash)

    def test_seed_validation(self):
        with self.assertRaises(TypeError):
            Loom(1)
        with self.assertRaises(ValueError):
            Loom("")

    def test_add_fiber_updates_chain(self):
        loom = Loom()
        genesis = loom.collective_hash

        first = loom.add_fiber(DataFiber("one"))
        second = loom.add_fiber(DataFiber("two"))

        self.assertNotEqual(first, genesis)
        self.assertNotEqual(first, second)
        self.assertEqual(loom.collective_hash, second)
        self.assertEqual(len(loom), 2)
        self.assertEqual([fiber.data for fiber in loom.fibers], ["one", "two"])
        self.assertTrue(loom.verify())

    def test_fibers_view_does_not_change(self):
        loom = Loom()
        view = loom.fibers

        loom.add_fiber(DataFiber("one"))

        self.assertEqual(view, ())
        self.assertEqual(len(loom), 1)

    def test_same_fibers_give_same_hash(self):
        first = Loom("seed")
        second = Loom("seed")
        for data in ("a", "b", "c"):
            first.add_fiber(DataFiber(data))
            second.add_fiber(DataFiber(data))

        self.assertEqual(first.collective_hash, second.collective_hash)

    def test_add_fiber_rejects_plain_string(self):
        with self.assertRaises(TypeError):
            Loom().add_fiber("event")

    def test_snapshot_shape(self):
        loom = Loom("seed")
        loom.add_fiber(DataFiber("one"))

        payload = loom.snapshot()

        self.assertEqual(payload["schema_version"], 1)
        self.assertEqual(payload["seed"], "seed")
        self.assertEqual(payload["head"], loom.collective_hash)
        self.assertEqual(payload["fibers"][0]["data"], "one")

    def test_save_and_load_round_trip(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "nested" / "loom.json"
            loom = Loom()
            loom.add_fiber(DataFiber("one", "source"))
            loom.add_fiber(DataFiber("two"))

            written = loom.save(path)
            loaded = Loom.load(path)

            self.assertEqual(written, path)
            self.assertEqual(loaded.collective_hash, loom.collective_hash)
            self.assertEqual(loaded.fibers, loom.fibers)
            self.assertTrue(loaded.verify())
            self.assertEqual(
                [item for item in path.parent.iterdir() if item.name.endswith(".tmp")],
                [],
            )

    def test_load_missing_file(self):
        with tempfile.TemporaryDirectory() as name:
            with self.assertRaises(FileNotFoundError):
                Loom.load(Path(name) / "missing.json")

    def test_load_rejects_corrupt_json(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            path.write_text("{broken", encoding="utf-8")

            with self.assertRaises(LoomError):
                Loom.load(path)

    def test_load_rejects_unsupported_schema(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            payload = Loom().snapshot()
            payload["schema_version"] = 99
            path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(LoomError):
                Loom.load(path)

    def test_load_rejects_non_object_snapshot(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            path.write_text("[]", encoding="utf-8")

            with self.assertRaises(LoomError):
                Loom.load(path)

    def test_load_rejects_bad_seed(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            payload = Loom().snapshot()
            payload["seed"] = 1
            path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(LoomError):
                Loom.load(path)

    def test_load_rejects_missing_fiber_list(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            payload = Loom().snapshot()
            payload["fibers"] = {}
            path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(LoomError):
                Loom.load(path)

    def test_load_rejects_incomplete_fiber(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            payload = Loom().snapshot()
            payload["fibers"] = [{"source": "modmind"}]
            path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(LoomError):
                Loom.load(path)

    def test_load_rejects_bad_fiber_entry(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            payload = Loom().snapshot()
            payload["fibers"] = [42]
            path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(LoomError):
                Loom.load(path)

    def test_load_rejects_digest_mismatch(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            loom = Loom()
            loom.add_fiber(DataFiber("one"))
            payload = loom.snapshot()
            payload["fibers"][0]["digest"] = "0" * 64
            path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(LoomIntegrityError):
                Loom.load(path)

    def test_load_rejects_head_mismatch(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "loom.json"
            loom = Loom()
            loom.add_fiber(DataFiber("one"))
            payload = loom.snapshot()
            payload["head"] = "0" * 64
            path.write_text(json.dumps(payload), encoding="utf-8")

            with self.assertRaises(LoomIntegrityError):
                Loom.load(path)

    def test_compatibility_alias(self):
        self.assertIs(DataLoom, Loom)


if __name__ == "__main__":
    unittest.main()
