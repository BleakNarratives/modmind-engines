"""Package level checks: public API, stdlib only, and repository rules."""

import ast
import hashlib
import importlib
import re
import sys
import unittest
from pathlib import Path

import modmind
from modmind.adapter import DEFAULT_DB_PATH, ModMindAdapter

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIR = ROOT / "modmind"
TESTS_DIR = ROOT / "tests"
ARCHITECTURE = ROOT / "ARCHITECTURE.md"
STAGING_ZIP = ROOT / "modmind_staging_20261209.zip"
STAGING_ZIP_SHA256 = "8a733b11fd74c149775ab097b6ac51ea1686bfe484749e70f300ce921a303fd7"
STAGING_ZIP_SIZE = 17455


class PublicApiTests(unittest.TestCase):
    def test_version(self):
        self.assertIsInstance(modmind.__version__, str)
        self.assertRegex(modmind.__version__, r"^\d+\.\d+\.\d+$")

    def test_all_names_exist(self):
        self.assertTrue(modmind.__all__)
        for name in modmind.__all__:
            self.assertTrue(hasattr(modmind, name), name)
            self.assertIsNotNone(getattr(modmind, name), name)

    def test_fresh_import_exposes_api(self):
        module = importlib.import_module("modmind")

        self.assertIs(module, modmind)
        self.assertIs(module.ModMindAdapter, ModMindAdapter)
        self.assertIs(module.default_adapter, module.modmind)

    def test_module_singleton_defaults(self):
        self.assertIsInstance(modmind.modmind, ModMindAdapter)
        self.assertEqual(modmind.modmind.db_path, DEFAULT_DB_PATH)
        self.assertEqual(len(modmind.modmind.loom), 0)

    def test_reload_keeps_api_and_has_no_side_effects(self):
        module = importlib.reload(modmind)

        self.assertIs(module, modmind)
        self.assertEqual(module.__version__, "2.7.0")
        self.assertIsInstance(module.modmind, ModMindAdapter)
        self.assertEqual(module.modmind.db_path, DEFAULT_DB_PATH)
        self.assertEqual(len(module.modmind.loom), 0)


class DependencyTests(unittest.TestCase):
    def test_package_uses_only_the_standard_library(self):
        allowed = set(sys.stdlib_module_names) | {"modmind", "__future__"}
        offenders = []
        for path in sorted(PACKAGE_DIR.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        root = alias.name.split(".")[0]
                        if root not in allowed:
                            offenders.append(f"{path.name}: {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    if node.level:
                        continue
                    root = (node.module or "").split(".")[0]
                    if root and root not in allowed:
                        offenders.append(f"{path.name}: {node.module}")

        self.assertEqual(offenders, [], "third-party imports: " + repr(offenders))

    def test_package_has_no_vendor_directory(self):
        directories = [
            path.name
            for path in PACKAGE_DIR.iterdir()
            if path.is_dir() and path.name != "__pycache__"
        ]
        self.assertEqual(directories, [])


class RepositoryRuleTests(unittest.TestCase):
    def test_no_em_dash_in_package_tests_or_architecture(self):
        paths = (
            sorted(PACKAGE_DIR.glob("*.py"))
            + sorted(TESTS_DIR.glob("test_*.py"))
            + [ARCHITECTURE]
        )
        self.assertGreaterEqual(len(paths), 10)
        for path in paths:
            self.assertTrue(path.exists(), str(path))
            self.assertNotIn("\u2014", path.read_text(encoding="utf-8"), str(path))

    def test_staging_archive_is_untouched(self):
        self.assertTrue(STAGING_ZIP.is_file())
        self.assertEqual(STAGING_ZIP.stat().st_size, STAGING_ZIP_SIZE)
        self.assertEqual(
            hashlib.sha256(STAGING_ZIP.read_bytes()).hexdigest(),
            STAGING_ZIP_SHA256,
        )

    def test_staging_sources_still_exist(self):
        required = [
            ROOT / "staging" / "modmind_governance.py",
            ROOT / "staging" / "ModMind-Adapter" / "modmind_adapter.py",
            ROOT / "staging" / "ModMind-Adapter" / "modmind_adapter_v_2.py",
            ROOT / "staging" / "modmind-shell" / "README.md",
            ROOT / "staging" / "modmind_dashboard" / "MANIFEST.json",
        ]
        for path in required:
            self.assertTrue(path.is_file(), str(path))

    def test_architecture_documents_the_boundary(self):
        text = ARCHITECTURE.read_text(encoding="utf-8")

        self.assertIn("Shell and dashboard boundary", text)
        self.assertIn("modmind-shell", text)
        self.assertIn("modmind_dashboard", text)
        self.assertRegex(text, re.compile(r"standard library", re.IGNORECASE))


if __name__ == "__main__":
    unittest.main()
