"""Tests for the model catalog."""

import json
import tempfile
import unittest
from pathlib import Path

from modmind.catalog import (
    CATALOG_SCHEMA_VERSION,
    FREE,
    PAID,
    CatalogError,
    DuplicateModelError,
    ModelSpec,
    ProviderCatalog,
)


def spec(provider="google", model="gemini", **kwargs):
    return ModelSpec(provider=provider, model=model, **kwargs)


class ModelSpecTests(unittest.TestCase):
    def test_normalizes_fields(self):
        model = ModelSpec(
            provider=" Google ",
            model=" gemini ",
            tier="FREE",
            capabilities="Text, code, text",
        )

        self.assertEqual(model.provider, "google")
        self.assertEqual(model.model, "gemini")
        self.assertEqual(model.tier, FREE)
        self.assertEqual(model.capabilities, ("code", "text"))
        self.assertEqual(model.id, "google/gemini")

    def test_rejects_bad_provider_and_model(self):
        with self.assertRaises(ValueError):
            ModelSpec(provider=" ", model="gemini")
        with self.assertRaises(TypeError):
            ModelSpec(provider=1, model="gemini")
        with self.assertRaises(ValueError):
            ModelSpec(provider="google", model=" ")
        with self.assertRaises(TypeError):
            ModelSpec(provider="google", model=1)

    def test_rejects_bad_tier(self):
        with self.assertRaises(ValueError):
            ModelSpec(provider="google", model="gemini", tier="unknown")
        with self.assertRaises(TypeError):
            ModelSpec(provider="google", model="gemini", tier=1)

    def test_rejects_bad_limits(self):
        with self.assertRaises(TypeError):
            ModelSpec(
                provider="google",
                model="gemini",
                requests_per_minute=True,
            )
        with self.assertRaises(ValueError):
            ModelSpec(
                provider="google",
                model="gemini",
                requests_per_minute=-1,
            )
        with self.assertRaises(TypeError):
            ModelSpec(
                provider="google",
                model="gemini",
                requests_per_day="5",
            )
        with self.assertRaises(ValueError):
            ModelSpec(
                provider="google",
                model="gemini",
                context_window=-1,
            )

    def test_rejects_bad_text_fields(self):
        with self.assertRaises(TypeError):
            ModelSpec(provider="google", model="gemini", endpoint=1)
        with self.assertRaises(TypeError):
            ModelSpec(provider="google", model="gemini", key_env=1)
        with self.assertRaises(TypeError):
            ModelSpec(provider="google", model="gemini", notes=1)
        with self.assertRaises(TypeError):
            ModelSpec(provider="google", model="gemini", enabled=1)

    def test_none_capabilities_become_empty(self):
        model = ModelSpec(
            provider="google",
            model="gemini",
            capabilities=None,
        )

        self.assertEqual(model.capabilities, ())

    def test_empty_capabilities_are_skipped(self):
        model = ModelSpec(
            provider="google",
            model="gemini",
            capabilities=["", "text"],
        )

        self.assertEqual(model.capabilities, ("text",))

    def test_rejects_bad_capabilities(self):
        with self.assertRaises(TypeError):
            ModelSpec(
                provider="google",
                model="gemini",
                capabilities=[1],
            )
        with self.assertRaises(TypeError):
            ModelSpec(
                provider="google",
                model="gemini",
                capabilities=1,
            )

    def test_to_dict_and_from_dict(self):
        model = ModelSpec(
            provider="mistral",
            model="codestral",
            tier=PAID,
            endpoint="https://example.test",
            key_env="MISTRAL_API_KEY",
            requests_per_minute=10,
            requests_per_day=100,
            context_window=32000,
            capabilities=["code"],
            notes="test",
            enabled=False,
        )

        payload = model.to_dict()
        restored = ModelSpec.from_dict(payload)

        self.assertEqual(restored, model)
        self.assertEqual(payload["capabilities"], ["code"])
        self.assertEqual(payload["tier"], PAID)

    def test_from_dict_defaults(self):
        model = ModelSpec.from_dict({"provider": "google", "model": "gemini"})

        self.assertEqual(model.tier, FREE)
        self.assertEqual(model.key_env, "")
        self.assertEqual(model.capabilities, ())
        self.assertTrue(model.enabled)

    def test_from_dict_rejects_bad_payload(self):
        with self.assertRaises(TypeError):
            ModelSpec.from_dict([])
        with self.assertRaises(TypeError):
            ModelSpec.from_dict(
                {"provider": "google", "model": "gemini", "capabilities": "x"}
            )


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.catalog = ProviderCatalog()

    def test_add_get_require(self):
        model = spec()

        self.catalog.add(model)

        self.assertEqual(self.catalog.get("google", "gemini"), model)
        self.assertEqual(self.catalog.require("google", "gemini"), model)
        self.assertEqual(self.catalog.count(), 1)

    def test_get_is_case_insensitive_for_provider(self):
        self.catalog.add(spec(provider="Google"))

        self.assertIsNotNone(self.catalog.get("google", "gemini"))

    def test_require_missing(self):
        with self.assertRaises(CatalogError):
            self.catalog.require("google", "missing")

    def test_add_rejects_non_spec(self):
        with self.assertRaises(TypeError):
            self.catalog.add("google/gemini")

    def test_duplicate_add_raises(self):
        self.catalog.add(spec())

        with self.assertRaises(DuplicateModelError):
            self.catalog.add(spec())

    def test_replace_add(self):
        self.catalog.add(spec(notes="old"))

        self.catalog.add(spec(notes="new"), replace=True)

        self.assertEqual(self.catalog.get("google", "gemini").notes, "new")

    def test_list_filters(self):
        self.catalog.add(spec("google", "gemini", capabilities=["text"]))
        self.catalog.add(spec("mistral", "codestral", capabilities=["code"]))
        self.catalog.add(spec("paid", "gpt", tier=PAID, enabled=False))

        self.assertEqual(
            [model.id for model in self.catalog.list(provider="google")],
            ["google/gemini"],
        )
        self.assertEqual(
            [model.id for model in self.catalog.list(tier=PAID)],
            ["paid/gpt"],
        )
        self.assertEqual(
            [model.id for model in self.catalog.list(capability="code")],
            ["mistral/codestral"],
        )
        self.assertEqual(
            [model.id for model in self.catalog.list(enabled=False)],
            ["paid/gpt"],
        )
        self.assertEqual(len(self.catalog.list()), 3)

    def test_list_validation(self):
        with self.assertRaises(ValueError):
            self.catalog.list(tier="unknown")
        with self.assertRaises(TypeError):
            self.catalog.list(enabled=1)

    def test_remove(self):
        self.catalog.add(spec())

        self.assertTrue(self.catalog.remove("google", "gemini"))
        self.assertFalse(self.catalog.remove("google", "gemini"))
        self.assertEqual(self.catalog.count(), 0)

    def test_merge_skips_duplicates(self):
        self.catalog.add(spec(notes="old"))

        changed = self.catalog.merge([spec(notes="new"), spec("mistral", "codestral")])

        self.assertEqual(changed, 1)
        self.assertEqual(self.catalog.get("google", "gemini").notes, "old")
        self.assertEqual(self.catalog.count(), 2)

    def test_merge_rejects_non_spec(self):
        with self.assertRaises(TypeError):
            self.catalog.merge(["google/gemini"])

    def test_merge_replaces(self):
        self.catalog.add(spec(notes="old"))

        changed = self.catalog.merge([spec(notes="new")], replace=True)

        self.assertEqual(changed, 1)
        self.assertEqual(self.catalog.get("google", "gemini").notes, "new")

    def test_refresh_uses_scout(self):
        def scout():
            return [spec("google", "gemini"), spec("mistral", "codestral")]

        self.assertEqual(self.catalog.refresh(scout), 2)
        self.assertEqual(self.catalog.count(), 2)

    def test_refresh_rejects_non_callable(self):
        with self.assertRaises(TypeError):
            self.catalog.refresh([])

    def test_save_and_load_round_trip(self):
        self.catalog.add(spec("google", "gemini", capabilities=["text"]))
        self.catalog.add(spec("mistral", "codestral", tier=PAID))
        target = self.root / "catalog" / "models.json"

        written = self.catalog.save(target)
        loaded = ProviderCatalog(target)

        self.assertEqual(written, target)
        self.assertEqual(loaded.count(), 2)
        self.assertEqual(
            loaded.get("google", "gemini").capabilities,
            ("text",),
        )
        self.assertEqual(
            [path.name for path in target.parent.iterdir() if path.name.endswith(".tmp")],
            [],
        )

    def test_construction_with_missing_path_has_no_side_effects(self):
        target = self.root / "missing" / "models.json"

        catalog = ProviderCatalog(target)

        self.assertEqual(catalog.count(), 0)
        self.assertFalse(target.exists())

    def test_save_without_path(self):
        with self.assertRaises(CatalogError):
            self.catalog.save()

    def test_load_without_path(self):
        with self.assertRaises(CatalogError):
            self.catalog.load()

    def test_load_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            self.catalog.load(self.root / "missing.json")

    def test_load_corrupt_json(self):
        target = self.root / "bad.json"
        target.write_text("{broken", encoding="utf-8")

        with self.assertRaises(CatalogError):
            self.catalog.load(target)

    def test_load_wrong_schema(self):
        target = self.root / "bad.json"
        target.write_text(
            json.dumps({"schema_version": 99, "models": []}),
            encoding="utf-8",
        )

        with self.assertRaises(CatalogError):
            self.catalog.load(target)

    def test_load_non_object(self):
        target = self.root / "bad.json"
        target.write_text("[]", encoding="utf-8")

        with self.assertRaises(CatalogError):
            self.catalog.load(target)

    def test_load_non_list_models(self):
        target = self.root / "bad.json"
        target.write_text(
            json.dumps({"schema_version": CATALOG_SCHEMA_VERSION, "models": {}}),
            encoding="utf-8",
        )

        with self.assertRaises(CatalogError):
            self.catalog.load(target)

    def test_load_non_object_model(self):
        target = self.root / "bad.json"
        target.write_text(
            json.dumps({"schema_version": CATALOG_SCHEMA_VERSION, "models": [1]}),
            encoding="utf-8",
        )

        with self.assertRaises(CatalogError):
            self.catalog.load(target)

    def test_load_invalid_model(self):
        target = self.root / "bad.json"
        target.write_text(
            json.dumps(
                {
                    "schema_version": CATALOG_SCHEMA_VERSION,
                    "models": [{"provider": "google"}],
                }
            ),
            encoding="utf-8",
        )

        with self.assertRaises(CatalogError) as caught:
            self.catalog.load(target)

        self.assertIn("0", str(caught.exception))


class ValidationTests(unittest.TestCase):
    def test_binding_statuses_without_secret(self):
        catalog = ProviderCatalog()
        catalog.add(ModelSpec(provider="a", model="one", key_env="A_KEY"))
        catalog.add(ModelSpec(provider="b", model="two", key_env="B_KEY"))
        catalog.add(ModelSpec(provider="local", model="ollama"))

        report = catalog.validate(environ={"A_KEY": "secret"})

        self.assertEqual(
            [item["status"] for item in report],
            ["BOUND", "UNBOUND", "NOT_REQUIRED"],
        )
        self.assertEqual(catalog.unbound(environ={"A_KEY": "secret"}), ["b/two"])
        self.assertNotIn("secret", json.dumps(report))

    def test_empty_value_is_unbound(self):
        catalog = ProviderCatalog()
        catalog.add(ModelSpec(provider="a", model="one", key_env="A_KEY"))

        report = catalog.validate(environ={"A_KEY": ""})

        self.assertEqual(report[0]["status"], "UNBOUND")

    def test_default_environ(self):
        catalog = ProviderCatalog()
        catalog.add(ModelSpec(provider="a", model="one", key_env="A_KEY"))

        self.assertIsInstance(catalog.validate(), list)

    def test_bad_environ(self):
        with self.assertRaises(TypeError):
            ProviderCatalog().validate(environ=[])


if __name__ == "__main__":
    unittest.main()
