"""Tests for the curated model leaderboard."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from modmind.leaderboard import (
    LEADERBOARD_SCHEMA_VERSION,
    Leaderboard,
    LeaderboardEntry,
    LeaderboardError,
)

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
FETCHED = "2026-12-09T11:00:00+00:00"
MEASURED = "2026-12-08T00:00:00+00:00"


def entry(model="google/gemini", metric="coding", score=90.0, **kwargs):
    values = {
        "model": model,
        "metric": metric,
        "score": score,
        "source": "board",
        "measured_at": MEASURED,
    }
    values.update(kwargs)
    return LeaderboardEntry(**values)


class EntryTests(unittest.TestCase):
    def test_normalizes_and_round_trips(self):
        item = LeaderboardEntry(
            model=" google/gemini ",
            metric=" Coding ",
            score=90,
            source=" lmsys ",
            measured_at=MEASURED,
            rank=1,
            sample_size=100,
            notes="clean",
        )

        self.assertEqual(item.model, "google/gemini")
        self.assertEqual(item.metric, "coding")
        self.assertEqual(item.score, 90.0)
        self.assertEqual(item.source, "lmsys")
        self.assertEqual(item.key, ("google/gemini", "coding"))
        self.assertEqual(LeaderboardEntry.from_dict(item.to_dict()), item)

    def test_rejects_bad_text(self):
        for field, value in (
            ("model", ""),
            ("metric", ""),
            ("source", ""),
            ("measured_at", ""),
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    entry(**{field: value})
        for field, value in (
            ("model", 1),
            ("metric", 1),
            ("source", 1),
            ("measured_at", 1),
        ):
            with self.subTest(field=field):
                with self.assertRaises(TypeError):
                    entry(**{field: value})

    def test_rejects_bad_score(self):
        for value in (-1, 101, float("inf"), float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    entry(score=value)
        for value in (True, "90"):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    entry(score=value)

    def test_rejects_bad_counts(self):
        with self.assertRaises(ValueError):
            entry(rank=-1)
        with self.assertRaises(ValueError):
            entry(sample_size=-1)
        with self.assertRaises(TypeError):
            entry(rank=True)
        with self.assertRaises(TypeError):
            entry(sample_size="1")

    def test_rejects_bad_notes(self):
        with self.assertRaises(TypeError):
            entry(notes=1)

    def test_rejects_bad_timestamps(self):
        with self.assertRaises(ValueError):
            entry(measured_at="now")
        with self.assertRaises(ValueError):
            entry(measured_at="2026-12-09T00:00:00")

    def test_rejects_non_dict(self):
        with self.assertRaises(TypeError):
            LeaderboardEntry.from_dict([])


class LeaderboardTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.clock = lambda: NOW

    def make(self, entries=None):
        if entries is None:
            entries = [entry()]
        return Leaderboard(entries, fetched_at=FETCHED, clock=self.clock)

    def test_add_score_entry_count(self):
        board = self.make([])

        board.add(entry(score=88))
        board.add({"model": "mistral/codestral", "metric": "coding", "score": 91,
                   "source": "board", "measured_at": MEASURED})

        self.assertEqual(board.count(), 2)
        self.assertEqual(len(board), 2)
        self.assertEqual(board.score("google/gemini", "coding"), 88.0)
        self.assertEqual(board.entry("mistral/codestral", "coding").score, 91.0)
        self.assertIsNone(board.score("missing/model", "coding"))

    def test_add_newer_replaces_and_older_raises(self):
        board = self.make([])
        early = "2026-12-07T00:00:00+00:00"
        late = "2026-12-09T00:00:00+00:00"
        board.add(entry(score=80, measured_at=early))
        board.add(entry(score=90, measured_at=late))
        self.assertEqual(board.score("google/gemini", "coding"), 90.0)

        with self.assertRaises(LeaderboardError):
            board.add(entry(score=85, measured_at="2026-12-08T00:00:00+00:00"))
        self.assertEqual(board.score("google/gemini", "coding"), 90.0)

    def test_add_rejects_non_entry(self):
        with self.assertRaises(TypeError):
            self.make([]).add(1)

    def test_entries_filters(self):
        board = self.make([
            entry(metric="coding", score=90),
            entry(metric="safety", score=95, source="safety"),
            entry(model="mistral/codestral", metric="coding", score=91),
        ])

        self.assertEqual(len(board.entries()), 3)
        self.assertEqual(len(board.entries(model="google/gemini")), 2)
        self.assertEqual(len(board.entries(metric="coding")), 2)
        self.assertEqual(len(board.entries(source="safety")), 1)
        with self.assertRaises(TypeError):
            board.entries(model=1)
        with self.assertRaises(TypeError):
            board.entries(metric=1)
        with self.assertRaises(TypeError):
            board.entries(source=1)

    def test_best(self):
        board = self.make([
            entry(model="a/one", score=90),
            entry(model="b/two", score=95),
            entry(model="c/three", score=80),
        ])

        best = board.best("coding")
        self.assertEqual([item.model for item in best], ["b/two", "a/one", "c/three"])
        self.assertEqual(len(board.best("coding", limit=2)), 2)
        self.assertEqual(len(board.best("coding", min_score=85)), 2)
        with self.assertRaises(ValueError):
            board.best("coding", limit=0)
        with self.assertRaises(TypeError):
            board.best("coding", limit=True)
        with self.assertRaises(ValueError):
            board.best("coding", min_score=101)
        with self.assertRaises(TypeError):
            board.best("coding", min_score=True)
        with self.assertRaises(TypeError):
            board.best(1)

    def test_rank(self):
        board = self.make([
            entry(model="a/one", score=90),
            entry(model="b/two", score=95),
        ])

        self.assertEqual(board.rank("b/two", "coding"), 1)
        self.assertEqual(board.rank("a/one", "coding"), 2)
        self.assertIsNone(board.rank("missing/model", "coding"))

    def test_age_and_stale(self):
        board = self.make()
        later = datetime(2026, 12, 9, 11, 1, tzinfo=timezone.utc)

        self.assertEqual(board.age_seconds(now=later), 60.0)
        self.assertFalse(board.is_stale(60, now=later))
        self.assertTrue(board.is_stale(59, now=later))
        self.assertEqual(board.age_seconds(now=datetime(2026, 12, 9, 11, 1)), 60.0)
        with self.assertRaises(TypeError):
            board.age_seconds(now=1)
        with self.assertRaises(TypeError):
            board.is_stale(True)
        with self.assertRaises(ValueError):
            board.is_stale(-1)

    def test_refresh_replaces(self):
        board = self.make([entry(model="old/model")])
        board.refresh(
            lambda: [
                entry(model="new/model", metric="coding", score=99),
                entry(model="new/model", metric="safety", score=98),
            ],
            now=NOW,
        )

        self.assertEqual(board.count(), 2)
        self.assertIsNone(board.score("old/model", "coding"))
        self.assertEqual(board.score("new/model", "coding"), 99.0)
        self.assertEqual(board.fetched_at, "2026-12-09T12:00:00+00:00")

    def test_refresh_failure_keeps_old(self):
        board = self.make([entry(score=90)])
        late = "2026-12-09T00:00:00+00:00"
        early = "2026-12-07T00:00:00+00:00"

        with self.assertRaises(LeaderboardError):
            board.refresh(lambda: [entry(score=95, measured_at=late),
                                   entry(score=80, measured_at=early)])
        self.assertEqual(board.score("google/gemini", "coding"), 90.0)

    def test_refresh_rejects_bad_scouts(self):
        board = self.make([])
        with self.assertRaises(TypeError):
            board.refresh(1)
        with self.assertRaises(TypeError):
            board.refresh(lambda: None)
        with self.assertRaises(TypeError):
            board.refresh(lambda: 5)

    def test_save_and_load(self):
        board = self.make([
            entry(score=90),
            entry(model="mistral/codestral", metric="safety", score=91),
        ])
        path = self.root / "leaderboard.json"

        board.save(path)
        loaded = Leaderboard.load(path)

        self.assertEqual(loaded.to_dict(), board.to_dict())
        self.assertEqual(loaded.fetched_at, FETCHED)

    def test_load_errors(self):
        path = self.root / "bad.json"
        path.write_text("not json", encoding="utf-8")
        with self.assertRaises(LeaderboardError):
            Leaderboard.load(path)

        path.write_text("[]", encoding="utf-8")
        with self.assertRaises(LeaderboardError):
            Leaderboard.load(path)

        path.write_text(json.dumps({"schema_version": 2}), encoding="utf-8")
        with self.assertRaises(LeaderboardError):
            Leaderboard.load(path)

        path.write_text(
            json.dumps({"schema_version": LEADERBOARD_SCHEMA_VERSION}),
            encoding="utf-8",
        )
        with self.assertRaises(LeaderboardError):
            Leaderboard.load(path)

        path.write_text(
            json.dumps({
                "schema_version": LEADERBOARD_SCHEMA_VERSION,
                "fetched_at": FETCHED,
                "entries": {},
            }),
            encoding="utf-8",
        )
        with self.assertRaises(LeaderboardError):
            Leaderboard.load(path)

        path.write_text(
            json.dumps({
                "schema_version": LEADERBOARD_SCHEMA_VERSION,
                "fetched_at": FETCHED,
                "entries": [1],
            }),
            encoding="utf-8",
        )
        with self.assertRaises(LeaderboardError):
            Leaderboard.load(path)

        path.write_text(
            json.dumps({
                "schema_version": LEADERBOARD_SCHEMA_VERSION,
                "fetched_at": FETCHED,
                "entries": [{"model": "a/b"}],
            }),
            encoding="utf-8",
        )
        with self.assertRaises(LeaderboardError):
            Leaderboard.load(path)

    def test_load_rejects_older_duplicate(self):
        path = self.root / "duplicate.json"
        path.write_text(
            json.dumps({
                "schema_version": LEADERBOARD_SCHEMA_VERSION,
                "fetched_at": FETCHED,
                "entries": [
                    entry(score=90, measured_at="2026-12-09T00:00:00+00:00").to_dict(),
                    entry(score=80, measured_at="2026-12-08T00:00:00+00:00").to_dict(),
                ],
            }),
            encoding="utf-8",
        )

        with self.assertRaises(LeaderboardError):
            Leaderboard.load(path)

    def test_default_and_naive_clocks(self):
        board = Leaderboard([])
        self.assertIsInstance(board.fetched_at, str)

        board = Leaderboard(
            [],
            clock=lambda: datetime(2026, 12, 9, 12, 0),
        )
        self.assertEqual(board.fetched_at, "2026-12-09T12:00:00+00:00")

    def test_constructor_validation(self):
        with self.assertRaises(TypeError):
            Leaderboard(clock=1)
        with self.assertRaises(TypeError):
            Leaderboard(clock=lambda: "now")
        with self.assertRaises(ValueError):
            Leaderboard(fetched_at="now")

    def test_to_dict_has_schema(self):
        payload = self.make().to_dict()

        self.assertEqual(payload["schema_version"], LEADERBOARD_SCHEMA_VERSION)
        self.assertEqual(payload["fetched_at"], FETCHED)
        self.assertEqual(len(payload["entries"]), 1)


if __name__ == "__main__":
    unittest.main()
