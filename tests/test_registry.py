"""Tests for the workflow and transformation registry."""

import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from modmind.registry import (
    DEFAULT_REGISTRY_PATH,
    KATA,
    KINDS,
    PIPELINE,
    PROMPT,
    SCHEMA_VERSION,
    TRANSFORMATION,
    WORKFLOW,
    DuplicateEntryError,
    ModMindRegistry,
    RegistryEntry,
    RegistryError,
)

FIXED_TIME = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)
FIXED_ISO = "2026-12-09T00:00:00+00:00"
LATER_TIME = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
LATER_ISO = "2026-12-10T00:00:00+00:00"


def names(entries):
    return [entry.name for entry in entries]


class RegistryTestBase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "registry" / "registry.db"
        self.registry = ModMindRegistry(self.db_path, clock=lambda: FIXED_TIME)

    def register(self, name="alpha", kind=WORKFLOW, body="body", **kwargs):
        return self.registry.register(name, kind, body, **kwargs)


class RegistryEntryTests(unittest.TestCase):
    def test_normalizes_fields(self):
        entry = RegistryEntry(
            kind=" Workflow ",
            name=" Alpha ",
            body="body",
            tags=["B", "a", "a"],
        )

        self.assertEqual(entry.kind, WORKFLOW)
        self.assertEqual(entry.name, "Alpha")
        self.assertEqual(entry.tags, ("a", "b"))

    def test_rejects_bad_kind(self):
        with self.assertRaises(TypeError):
            RegistryEntry(kind=1, name="a", body="b")
        with self.assertRaises(ValueError):
            RegistryEntry(kind="unknown", name="a", body="b")

    def test_rejects_bad_name(self):
        with self.assertRaises(ValueError):
            RegistryEntry(kind=WORKFLOW, name=" ", body="b")
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name=1, body="b")

    def test_rejects_bad_body(self):
        with self.assertRaises(ValueError):
            RegistryEntry(kind=WORKFLOW, name="a", body=" ")
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body=1)

    def test_rejects_bad_description(self):
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", description=1)

    def test_none_tags_become_empty(self):
        entry = RegistryEntry(
            kind=WORKFLOW, name="a", body="b", tags=None
        )

        self.assertEqual(entry.tags, ())

    def test_rejects_bad_tags(self):
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", tags=[1])
        with self.assertRaises(ValueError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", tags=["a,b"])
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", tags=1)

    def test_rejects_bad_metadata(self):
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", id=True)
        with self.assertRaises(ValueError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", id=-1)
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", version=True)
        with self.assertRaises(ValueError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", version=0)
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", checksum=1)
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", created_at=1)
        with self.assertRaises(TypeError):
            RegistryEntry(kind=WORKFLOW, name="a", body="b", updated_at=1)

    def test_to_dict(self):
        entry = RegistryEntry(kind=WORKFLOW, name="a", body="b", tags=["x"])

        payload = entry.to_dict()

        self.assertEqual(payload["kind"], WORKFLOW)
        self.assertEqual(payload["tags"], ["x"])
        self.assertEqual(payload["version"], 1)

    def test_from_dict(self):
        payload = {
            "kind": WORKFLOW,
            "name": "a",
            "body": "b",
            "id": 3,
            "description": "d",
            "tags": ["x"],
            "version": 2,
            "created_at": FIXED_ISO,
            "updated_at": LATER_ISO,
        }

        entry = RegistryEntry.from_dict(payload)

        self.assertEqual(entry.id, 3)
        self.assertEqual(entry.tags, ("x",))
        self.assertEqual(entry.version, 2)
        self.assertEqual(entry.created_at, FIXED_ISO)

    def test_from_dict_defaults(self):
        entry = RegistryEntry.from_dict(
            {"kind": WORKFLOW, "name": "a", "body": "b"}
        )

        self.assertEqual(entry.id, 0)
        self.assertEqual(entry.description, "")
        self.assertEqual(entry.tags, ())
        self.assertEqual(entry.version, 1)

    def test_from_dict_rejects_bad_payload(self):
        with self.assertRaises(TypeError):
            RegistryEntry.from_dict([])
        with self.assertRaises(TypeError):
            RegistryEntry.from_dict(
                {"kind": WORKFLOW, "name": "a", "body": "b", "tags": "x"}
            )

    def test_kind_constants(self):
        self.assertEqual(
            KINDS,
            (WORKFLOW, TRANSFORMATION, PROMPT, KATA, PIPELINE),
        )


class RegistryWriteTests(RegistryTestBase):
    def test_construction_has_no_side_effects(self):
        old_cwd = os.getcwd()
        self.addCleanup(os.chdir, old_cwd)
        os.chdir(self.root)

        registry = ModMindRegistry()

        self.assertEqual(registry.db_path, DEFAULT_REGISTRY_PATH)
        self.assertFalse(Path("data/registry").exists())

    def test_register_creates_entry(self):
        entry = self.register(tags=["b", "a"])

        self.assertGreater(entry.id, 0)
        self.assertEqual(entry.kind, WORKFLOW)
        self.assertEqual(entry.name, "alpha")
        self.assertEqual(entry.body, "body")
        self.assertEqual(entry.tags, ("a", "b"))
        self.assertEqual(entry.version, 1)
        self.assertEqual(entry.checksum, hashlib.sha256(b"body").hexdigest())
        self.assertEqual(entry.created_at, FIXED_ISO)
        self.assertEqual(entry.updated_at, FIXED_ISO)
        self.assertEqual(self.registry.count(), 1)

    def test_register_creates_parent(self):
        self.register()

        self.assertTrue(self.db_path.exists())

    def test_register_duplicate_raises(self):
        self.register()

        with self.assertRaises(DuplicateEntryError):
            self.register()

        self.assertEqual(self.registry.count(), 1)

    def test_register_replace_updates(self):
        times = [FIXED_TIME, LATER_TIME]
        registry = ModMindRegistry(self.db_path, clock=lambda: times.pop(0))
        first = registry.register(
            "alpha", WORKFLOW, "one", description="old", tags=["x"]
        )

        second = registry.register(
            "alpha",
            WORKFLOW,
            "two",
            description="new",
            tags=["y"],
            replace=True,
        )

        self.assertEqual(second.id, first.id)
        self.assertEqual(second.body, "two")
        self.assertEqual(second.description, "new")
        self.assertEqual(second.tags, ("y",))
        self.assertEqual(second.version, 2)
        self.assertEqual(second.created_at, FIXED_ISO)
        self.assertEqual(second.updated_at, LATER_ISO)

    def test_register_same_name_different_kind(self):
        workflow = self.register("alpha", WORKFLOW)
        transformation = self.register("alpha", TRANSFORMATION)

        self.assertNotEqual(workflow.id, transformation.id)
        self.assertEqual(
            self.registry.get("alpha", kind=WORKFLOW).kind, WORKFLOW
        )
        self.assertEqual(
            self.registry.get("alpha", kind=TRANSFORMATION).kind,
            TRANSFORMATION,
        )

    def test_register_case_insensitive_name(self):
        self.register("Alpha")

        with self.assertRaises(DuplicateEntryError):
            self.register("alpha")

        self.assertEqual(self.registry.get("ALPHA").name, "Alpha")

    def test_register_kind_normalized(self):
        entry = self.register(kind=" Workflow ")

        self.assertEqual(entry.kind, WORKFLOW)
        self.assertEqual(
            self.registry.get("alpha", kind="workflow").kind, WORKFLOW
        )

    def test_register_tags_string(self):
        entry = self.register(tags="b, a")

        self.assertEqual(entry.tags, ("a", "b"))

    def test_register_rejects_bad_replace(self):
        with self.assertRaises(TypeError):
            self.register(replace=1)

    def test_register_rejects_bad_entry(self):
        with self.assertRaises(ValueError):
            self.register(body=" ")

        self.assertFalse(self.db_path.exists())

    def test_delete(self):
        self.register()

        self.assertTrue(self.registry.delete("alpha", kind=WORKFLOW))
        self.assertIsNone(self.registry.get("alpha"))
        self.assertEqual(self.registry.count(), 0)
        self.assertFalse(self.registry.delete("alpha", kind=WORKFLOW))

    def test_delete_bad_kind(self):
        with self.assertRaises(ValueError):
            self.registry.delete("alpha", kind="bad")

    def test_delete_bad_name(self):
        with self.assertRaises(ValueError):
            self.registry.delete(" ", kind=WORKFLOW)


class RegistryReadTests(RegistryTestBase):
    def test_get_missing(self):
        self.assertIsNone(self.registry.get("missing"))

    def test_get_ambiguous_name(self):
        self.register("alpha", WORKFLOW)
        self.register("alpha", TRANSFORMATION)

        with self.assertRaises(RegistryError):
            self.registry.get("alpha")

        self.assertEqual(
            self.registry.get("alpha", kind=WORKFLOW).kind, WORKFLOW
        )

    def test_list_all_sorted(self):
        self.register("beta")
        self.register("alpha")

        self.assertEqual(names(self.registry.list()), ["alpha", "beta"])

    def test_list_kind_filter(self):
        self.register("a", WORKFLOW)
        self.register("b", TRANSFORMATION)

        self.assertEqual(names(self.registry.list(kind=WORKFLOW)), ["a"])

    def test_list_tag_filter(self):
        self.register("a", tags=["x"])
        self.register("b", tags=["y"])

        self.assertEqual(names(self.registry.list(tag="x")), ["a"])

    def test_list_pagination(self):
        for name in ("a", "b", "c"):
            self.register(name)

        self.assertEqual(
            names(self.registry.list(limit=1, offset=1)), ["b"]
        )

    def test_list_limit_none(self):
        self.register("a")
        self.register("b")

        self.assertEqual(names(self.registry.list(limit=None)), ["a", "b"])

    def test_list_limit_none_with_offset(self):
        for name in ("a", "b", "c"):
            self.register(name)

        self.assertEqual(
            names(self.registry.list(limit=None, offset=1)), ["b", "c"]
        )

    def test_list_validation(self):
        with self.assertRaises(ValueError):
            self.registry.list(limit=0)
        with self.assertRaises(TypeError):
            self.registry.list(limit=True)
        with self.assertRaises(ValueError):
            self.registry.list(offset=-1)
        with self.assertRaises(TypeError):
            self.registry.list(offset=True)

    def test_search_name_description_body(self):
        self.register("alpha", description="first", body="body one")
        self.register("beta", description="second", body="body two")

        self.assertEqual(names(self.registry.search("alpha")), ["alpha"])
        self.assertEqual(names(self.registry.search("second")), ["beta"])
        self.assertEqual(names(self.registry.search("two")), ["beta"])
        self.assertEqual(names(self.registry.search("ALPHA")), ["alpha"])

    def test_search_literal_percent(self):
        self.register("percent", body="100% done")

        self.assertEqual(names(self.registry.search("100%")), ["percent"])
        self.assertEqual(names(self.registry.search("%")), ["percent"])

    def test_search_kind_and_tag_filters(self):
        self.register("a", WORKFLOW, tags=["x"])
        self.register("b", TRANSFORMATION, tags=["x"])

        self.assertEqual(
            names(self.registry.search("body", kind=WORKFLOW)), ["a"]
        )
        self.assertEqual(
            names(self.registry.search("body", tag="x")), ["a", "b"]
        )
        self.assertEqual(
            names(
                self.registry.search(
                    "body", kind=TRANSFORMATION, tag="x"
                )
            ),
            ["b"],
        )

    def test_search_validation(self):
        with self.assertRaises(ValueError):
            self.registry.search(" ")
        with self.assertRaises(TypeError):
            self.registry.search(1)
        with self.assertRaises(ValueError):
            self.registry.search("body", limit=0)
        with self.assertRaises(TypeError):
            self.registry.search("body", limit=True)

    def test_count(self):
        self.register("a", WORKFLOW, tags=["x"])
        self.register("b", TRANSFORMATION, tags=["x"])

        self.assertEqual(self.registry.count(), 2)
        self.assertEqual(self.registry.count(kind=WORKFLOW), 1)
        self.assertEqual(self.registry.count(tag="x"), 2)

    def test_count_validation(self):
        with self.assertRaises(ValueError):
            self.registry.count(kind="bad")
        with self.assertRaises(ValueError):
            self.registry.count(tag=" ")
        with self.assertRaises(TypeError):
            self.registry.count(tag=1)


class RegistryExportTests(RegistryTestBase):
    def test_export_json(self):
        self.register("b", tags=["y"])
        self.register("a", tags=["x"])
        target = self.root / "exports" / "registry.json"

        written = self.registry.export_json(target)

        self.assertEqual(written, target)
        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(payload["schema_version"], SCHEMA_VERSION)
        self.assertEqual(
            [entry["name"] for entry in payload["entries"]],
            ["a", "b"],
        )
        self.assertEqual(payload["entries"][0]["tags"], ["x"])
        self.assertEqual(
            [
                path.name
                for path in target.parent.iterdir()
                if path.name.endswith(".tmp")
            ],
            [],
        )

    def test_export_empty(self):
        target = self.root / "empty.json"

        self.registry.export_json(target)

        payload = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(payload["entries"], [])

    def test_export_failure_keeps_old_file(self):
        self.register("a")
        target = self.root / "registry.json"
        self.registry.export_json(target)
        before = target.read_text(encoding="utf-8")

        with mock.patch(
            "modmind.registry.atomic_write_json",
            side_effect=OSError("disk full"),
        ):
            with self.assertRaises(OSError):
                self.registry.export_json(target)

        self.assertEqual(target.read_text(encoding="utf-8"), before)

    def test_import_json_round_trip(self):
        self.register(
            "a",
            WORKFLOW,
            "body one",
            description="first",
            tags=["x"],
        )
        target = self.root / "registry.json"
        self.registry.export_json(target)
        other = ModMindRegistry(
            self.root / "other.db", clock=lambda: LATER_TIME
        )

        self.assertEqual(other.import_json(target), 1)

        entry = other.get("a", kind=WORKFLOW)
        self.assertEqual(entry.body, "body one")
        self.assertEqual(entry.description, "first")
        self.assertEqual(entry.tags, ("x",))
        self.assertEqual(entry.version, 1)
        self.assertEqual(entry.created_at, FIXED_ISO)
        self.assertEqual(entry.updated_at, FIXED_ISO)
        self.assertEqual(
            entry.checksum, hashlib.sha256(b"body one").hexdigest()
        )

    def test_import_json_replace(self):
        self.register("a", WORKFLOW, "one")
        target = self.root / "registry.json"
        self.registry.export_json(target)
        other = ModMindRegistry(
            self.root / "other.db", clock=lambda: LATER_TIME
        )
        other.register("a", WORKFLOW, "two")

        self.assertEqual(other.import_json(target, replace=True), 1)

        entry = other.get("a", kind=WORKFLOW)
        self.assertEqual(entry.body, "one")
        self.assertEqual(entry.version, 2)
        self.assertEqual(entry.created_at, LATER_ISO)
        self.assertEqual(entry.updated_at, LATER_ISO)

    def test_import_json_keeps_higher_version(self):
        self.register("a", WORKFLOW, "one")
        target = self.root / "registry.json"
        self.registry.export_json(target)
        payload = json.loads(target.read_text(encoding="utf-8"))
        payload["entries"][0]["version"] = 5
        target.write_text(json.dumps(payload), encoding="utf-8")
        other = ModMindRegistry(
            self.root / "other.db", clock=lambda: LATER_TIME
        )
        other.register("a", WORKFLOW, "two")

        other.import_json(target, replace=True)

        self.assertEqual(other.get("a", kind=WORKFLOW).version, 5)

    def test_import_json_duplicate_rolls_back(self):
        self.register("a")
        self.register("b")
        target = self.root / "registry.json"
        self.registry.export_json(target)
        other = ModMindRegistry(
            self.root / "other.db", clock=lambda: LATER_TIME
        )
        other.register("a", WORKFLOW, "existing")

        with self.assertRaises(DuplicateEntryError):
            other.import_json(target)

        self.assertEqual(other.count(), 1)
        self.assertIsNone(other.get("b"))

    def test_import_json_corrupt(self):
        target = self.root / "bad.json"
        target.write_text("{broken", encoding="utf-8")

        with self.assertRaises(RegistryError):
            self.registry.import_json(target)

    def test_import_json_wrong_schema(self):
        target = self.root / "bad.json"
        target.write_text(
            json.dumps({"schema_version": 99, "entries": []}),
            encoding="utf-8",
        )

        with self.assertRaises(RegistryError):
            self.registry.import_json(target)

    def test_import_json_non_object(self):
        target = self.root / "bad.json"
        target.write_text("[]", encoding="utf-8")

        with self.assertRaises(RegistryError):
            self.registry.import_json(target)

    def test_import_json_non_list_entries(self):
        target = self.root / "bad.json"
        target.write_text(
            json.dumps({"schema_version": 1, "entries": {}}),
            encoding="utf-8",
        )

        with self.assertRaises(RegistryError):
            self.registry.import_json(target)

    def test_import_json_non_object_entry(self):
        target = self.root / "bad.json"
        target.write_text(
            json.dumps({"schema_version": 1, "entries": [1]}),
            encoding="utf-8",
        )

        with self.assertRaises(RegistryError):
            self.registry.import_json(target)

    def test_import_json_invalid_entry(self):
        target = self.root / "bad.json"
        target.write_text(
            json.dumps(
                {"schema_version": 1, "entries": [{"kind": WORKFLOW}]}
            ),
            encoding="utf-8",
        )

        with self.assertRaises(RegistryError) as caught:
            self.registry.import_json(target)

        self.assertIn("0", str(caught.exception))

    def test_import_json_bad_replace(self):
        with self.assertRaises(TypeError):
            self.registry.import_json(
                self.root / "missing.json", replace=1
            )

    def test_import_json_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            self.registry.import_json(self.root / "missing.json")

    def test_import_json_empty(self):
        target = self.root / "empty.json"
        target.write_text(
            json.dumps({"schema_version": 1, "entries": []}),
            encoding="utf-8",
        )

        self.assertEqual(self.registry.import_json(target), 0)
        self.assertEqual(self.registry.count(), 0)


class RegistryDefaultsTests(unittest.TestCase):
    def test_default_path(self):
        self.assertEqual(ModMindRegistry().db_path, DEFAULT_REGISTRY_PATH)

    def test_memory_database_does_not_persist(self):
        registry = ModMindRegistry(":memory:")

        entry = registry.register("alpha", WORKFLOW, "body")

        self.assertEqual(entry.name, "alpha")
        self.assertIsNone(registry.get("alpha"))

    def test_clock_must_return_datetime(self):
        registry = ModMindRegistry(":memory:", clock=lambda: "now")

        with self.assertRaises(TypeError):
            registry.register("alpha", WORKFLOW, "body")

    def test_naive_clock_is_utc(self):
        registry = ModMindRegistry(
            ":memory:", clock=lambda: datetime(2026, 1, 1)
        )

        entry = registry.register("alpha", WORKFLOW, "body")

        self.assertEqual(entry.created_at, "2026-01-01T00:00:00+00:00")

    def test_aware_clock_is_converted(self):
        zone = timezone(timedelta(hours=2))
        registry = ModMindRegistry(
            ":memory:",
            clock=lambda: datetime(2026, 1, 1, 0, 0, tzinfo=zone),
        )

        entry = registry.register("alpha", WORKFLOW, "body")

        self.assertEqual(entry.created_at, "2025-12-31T22:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
