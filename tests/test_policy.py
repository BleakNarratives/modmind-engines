"""Tests for the role-based model policy."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from modmind.catalog import ModelSpec, ProviderCatalog
from modmind.leaderboard import Leaderboard, LeaderboardEntry
from modmind.policy import (
    AUDITOR,
    BUILDER,
    CRO,
    DEFAULT_ROLES,
    DEVILS_ADVOCATE,
    ModelPolicy,
    NoModelSelected,
    PolicyError,
    RankedModel,
    RoleProfile,
    Selection,
)
from modmind.spine import Spine, SpineError

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
FETCHED = "2026-12-09T11:00:00+00:00"
MEASURED = "2026-12-08T00:00:00+00:00"

SCORES = {
    "google/gemini": {
        "safety": 95,
        "reasoning": 85,
        "reliability": 90,
        "knowledge": 80,
        "coding": 80,
        "cost_efficiency": 60,
    },
    "mistral/codestral": {
        "safety": 80,
        "reasoning": 90,
        "reliability": 85,
        "knowledge": 100,
        "coding": 95,
        "cost_efficiency": 90,
    },
    "groq/llama": {
        "safety": 70,
        "reasoning": 80,
        "reliability": 75,
        "knowledge": 70,
        "coding": 85,
        "cost_efficiency": 95,
    },
}


def make_board(scores=None):
    data = SCORES if scores is None else scores
    entries = [
        LeaderboardEntry(
            model=model,
            metric=metric,
            score=score,
            source="board",
            measured_at=MEASURED,
        )
        for model, metrics in data.items()
        for metric, score in metrics.items()
    ]
    return Leaderboard(entries, fetched_at=FETCHED, clock=lambda: NOW)


class PolicyTestBase(unittest.TestCase):
    def setUp(self):
        self.board = make_board()
        self.specs = [
            ModelSpec(
                provider="google",
                model="gemini",
                capabilities=("reasoning", "text"),
            ),
            ModelSpec(
                provider="mistral",
                model="codestral",
                capabilities=("code", "text"),
            ),
            ModelSpec(
                provider="groq",
                model="llama",
                capabilities=("code", "text"),
            ),
        ]
        self.catalog = ProviderCatalog()
        for spec in self.specs:
            self.catalog.add(spec)
        self.local = ModelSpec(
            provider="local",
            model="ollama",
            capabilities=("text",),
            enabled=False,
        )
        self.catalog.add(self.local)

    def make(self, **kwargs):
        return ModelPolicy(self.board, clock=lambda: NOW, **kwargs)


class RoleProfileTests(unittest.TestCase):
    def test_normalizes_and_round_trips(self):
        profile = RoleProfile(
            " CRO ",
            "Find risk",
            (("Safety", 2), ("Reasoning", 1)),
            capabilities="Code, safety, code",
            min_score=50,
        )

        self.assertEqual(profile.name, "cro")
        self.assertEqual(profile.capabilities, ("code", "safety"))
        self.assertAlmostEqual(sum(weight for _, weight in profile.weights), 1.0)
        self.assertEqual(profile.weights[0], ("safety", 2 / 3))
        self.assertEqual(profile.to_dict()["name"], "cro")

    def test_rejects_bad_text(self):
        with self.assertRaises(ValueError):
            RoleProfile("", "objective", (("safety", 1),))
        with self.assertRaises(TypeError):
            RoleProfile(1, "objective", (("safety", 1),))
        with self.assertRaises(ValueError):
            RoleProfile("cro", "", (("safety", 1),))
        with self.assertRaises(TypeError):
            RoleProfile("cro", 1, (("safety", 1),))

    def test_rejects_bad_weight_containers(self):
        with self.assertRaises(TypeError):
            RoleProfile("cro", "objective", 1)
        with self.assertRaises(TypeError):
            RoleProfile("cro", "objective", "safety")
        with self.assertRaises(ValueError):
            RoleProfile("cro", "objective", ())

    def test_rejects_bad_weight_pairs(self):
        with self.assertRaises(TypeError):
            RoleProfile("cro", "objective", (("safety",),))
        with self.assertRaises(TypeError):
            RoleProfile("cro", "objective", ("safety",))

    def test_rejects_bad_weights(self):
        for value in (0, -1, float("inf"), float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    RoleProfile("cro", "objective", (("safety", value),))
        for value in (True, "1"):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    RoleProfile("cro", "objective", (("safety", value),))

    def test_rejects_duplicate_metric(self):
        with self.assertRaises(ValueError):
            RoleProfile(
                "cro",
                "objective",
                (("safety", 1), ("Safety", 1)),
            )

    def test_rejects_bad_min_score(self):
        with self.assertRaises(ValueError):
            RoleProfile("cro", "objective", (("safety", 1),), min_score=-1)
        with self.assertRaises(ValueError):
            RoleProfile("cro", "objective", (("safety", 1),), min_score=101)
        with self.assertRaises(TypeError):
            RoleProfile("cro", "objective", (("safety", 1),), min_score=True)
        with self.assertRaises(ValueError):
            RoleProfile(
                "cro",
                "objective",
                (("safety", 1),),
                min_score=float("inf"),
            )

    def test_optional_capabilities(self):
        profile = RoleProfile(
            "cro",
            "objective",
            (("safety", 1),),
            capabilities=None,
        )
        self.assertEqual(profile.capabilities, ())

        profile = RoleProfile(
            "cro",
            "objective",
            (("safety", 1),),
            capabilities=("code", " ", "safety"),
        )
        self.assertEqual(profile.capabilities, ("code", "safety"))

    def test_rejects_bad_capabilities(self):
        with self.assertRaises(TypeError):
            RoleProfile("cro", "objective", (("safety", 1),), capabilities=1)
        with self.assertRaises(TypeError):
            RoleProfile(
                "cro",
                "objective",
                (("safety", 1),),
                capabilities=("safety", 1),
            )

    def test_default_roles(self):
        self.assertEqual(
            set(DEFAULT_ROLES),
            {AUDITOR, BUILDER, CRO, DEVILS_ADVOCATE, "devil_advocate"},
        )
        for profile in DEFAULT_ROLES.values():
            self.assertAlmostEqual(
                sum(weight for _, weight in profile.weights),
                1.0,
            )


class PolicySelectionTests(PolicyTestBase):
    def test_cro_selects_risk_model(self):
        selection = self.make().select(CRO, self.specs)

        self.assertEqual(selection.role, "cro")
        self.assertEqual(selection.chosen.id, "google/gemini")
        self.assertAlmostEqual(selection.chosen.score, 91.0)
        self.assertEqual(selection.leaderboard_fetched_at, FETCHED)
        self.assertEqual(selection.as_of, "2026-12-09T12:00:00+00:00")
        self.assertEqual(
            [item.id for item in selection.alternatives],
            ["mistral/codestral", "groq/llama"],
        )
        self.assertIn("safety=95.0", selection.chosen.reasons[0])
        self.assertIn("weight 0.50", selection.chosen.reasons[0])

    def test_role_aliases(self):
        policy = self.make()

        self.assertEqual(policy.role("CRO").name, "cro")
        self.assertEqual(
            policy.select("devil's advocate", self.specs).chosen.id,
            "mistral/codestral",
        )
        self.assertEqual(
            policy.select("devil-advocate", self.specs).chosen.id,
            "mistral/codestral",
        )

    def test_devil_selects_different_model(self):
        selection = self.make().select(DEVILS_ADVOCATE, self.specs)

        self.assertEqual(selection.chosen.id, "mistral/codestral")
        self.assertNotEqual(selection.chosen.id, "google/gemini")

    def test_builder_and_auditor(self):
        policy = self.make()

        self.assertEqual(
            policy.select(BUILDER, self.specs).chosen.id,
            "mistral/codestral",
        )
        self.assertEqual(
            policy.select(AUDITOR, self.specs).chosen.id,
            "mistral/codestral",
        )

    def test_exclude_models_and_providers(self):
        policy = self.make()

        self.assertEqual(
            policy.select(CRO, self.specs, exclude_models="google/gemini").chosen.id,
            "mistral/codestral",
        )
        self.assertEqual(
            policy.select(
                CRO,
                self.specs,
                exclude_providers=("mistral", "groq"),
            ).chosen.id,
            "google/gemini",
        )
        self.assertEqual(
            policy.select(
                CRO,
                self.specs,
                exclude_models=None,
                exclude_providers="mistral",
            ).chosen.id,
            "google/gemini",
        )

    def test_max_alternatives(self):
        policy = self.make()

        self.assertEqual(policy.select(CRO, self.specs, max_alternatives=0).alternatives, ())
        self.assertEqual(
            len(policy.select(CRO, self.specs, max_alternatives=1).alternatives),
            1,
        )
        self.assertEqual(len(policy.select(CRO, self.specs).alternatives), 2)

    def test_disabled_candidate_is_skipped(self):
        policy = self.make()

        self.assertEqual(
            policy.select(CRO, self.catalog.list()).chosen.id,
            "google/gemini",
        )
        with self.assertRaises(NoModelSelected):
            policy.select(CRO, [self.local])

    def test_missing_metric_skips_candidate(self):
        scores = {
            model: dict(metrics) for model, metrics in SCORES.items()
        }
        del scores["groq/llama"]["safety"]
        board = make_board(scores)
        policy = ModelPolicy(board, clock=lambda: NOW)

        self.assertEqual(
            policy.select(CRO, self.specs).chosen.id,
            "google/gemini",
        )
        with self.assertRaises(NoModelSelected):
            policy.select(CRO, [self.specs[2]])

    def test_min_score(self):
        profile = RoleProfile(
            "strict",
            "Only the best.",
            (("safety", 1),),
            min_score=99,
        )

        with self.assertRaises(NoModelSelected):
            self.make().select(profile, self.specs)

    def test_capabilities(self):
        profile = RoleProfile(
            "coder",
            "Write code.",
            (("coding", 1),),
            capabilities=("code",),
        )
        policy = self.make()

        self.assertEqual(policy.select(profile, self.specs).chosen.id, "mistral/codestral")
        with self.assertRaises(NoModelSelected):
            policy.select(
                RoleProfile(
                    "vision",
                    "See images.",
                    (("coding", 1),),
                    capabilities=("vision",),
                ),
                self.specs,
            )

    def test_unknown_and_bad_role(self):
        with self.assertRaises(PolicyError):
            self.make().select("unknown", self.specs)
        with self.assertRaises(TypeError):
            self.make().select(1, self.specs)

    def test_bad_candidates(self):
        with self.assertRaises(TypeError):
            self.make().select(CRO, "x")
        with self.assertRaises(TypeError):
            self.make().select(CRO, [1])

    def test_bad_exclusions(self):
        with self.assertRaises(TypeError):
            self.make().select(CRO, self.specs, exclude_models=1)
        with self.assertRaises(TypeError):
            self.make().select(CRO, self.specs, exclude_providers=[1])

    def test_bad_max_alternatives(self):
        with self.assertRaises(TypeError):
            self.make().select(CRO, self.specs, max_alternatives=True)
        with self.assertRaises(ValueError):
            self.make().select(CRO, self.specs, max_alternatives=-1)

    def test_to_dict(self):
        selection = self.make().select(CRO, self.specs)
        payload = selection.to_dict()

        self.assertEqual(payload["role"], "cro")
        self.assertEqual(payload["chosen"]["id"], "google/gemini")
        self.assertEqual(payload["chosen"]["metrics"]["safety"], 95.0)
        self.assertEqual(payload["alternatives"][0]["id"], "mistral/codestral")
        self.assertEqual(payload["leaderboard_fetched_at"], FETCHED)

    def test_spine_records_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            spine = Spine(
                Path(temp) / "spine.jsonl",
                clock=lambda: NOW,
                id_factory=lambda: "e1",
            )
            selection = self.make(spine=spine).select(CRO, self.specs)
            events = spine.replay()

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "selection")
        self.assertEqual(events[0].actor, "policy")
        self.assertEqual(events[0].subject, selection.chosen.id)
        self.assertEqual(events[0].payload["role"], "cro")

    def test_spine_failure_becomes_policy_error(self):
        with tempfile.TemporaryDirectory() as temp:
            spine = Spine(Path(temp) / "spine.jsonl")
            policy = self.make(spine=spine)
            with mock.patch.object(
                spine,
                "append",
                side_effect=SpineError("boom"),
            ):
                with self.assertRaises(PolicyError):
                    policy.select(CRO, self.specs)

    def test_clock_must_return_datetime(self):
        policy = ModelPolicy(self.board, clock=lambda: "now")

        with self.assertRaises(TypeError):
            policy.select(CRO, self.specs)

    def test_default_and_naive_clocks(self):
        default = ModelPolicy(self.board)
        self.assertIsInstance(default.select(CRO, self.specs).as_of, str)

        naive = ModelPolicy(
            self.board,
            clock=lambda: datetime(2026, 12, 9, 12, 0),
        )
        self.assertEqual(
            naive.select(CRO, self.specs).as_of,
            "2026-12-09T12:00:00+00:00",
        )

    def test_constructor_validation(self):
        with self.assertRaises(TypeError):
            ModelPolicy("x")
        with self.assertRaises(TypeError):
            ModelPolicy(self.board, spine="x")
        with self.assertRaises(TypeError):
            ModelPolicy(self.board, clock=1)
        with self.assertRaises(TypeError):
            ModelPolicy(self.board, roles=[])
        with self.assertRaises(TypeError):
            ModelPolicy(self.board, roles={1: DEFAULT_ROLES[CRO]})
        with self.assertRaises(TypeError):
            ModelPolicy(self.board, roles={"cro": "x"})

    def test_duplicate_roles(self):
        first = RoleProfile("cro", "Risk.", (("safety", 1),))
        second = RoleProfile("other", "Other.", (("safety", 1),))

        with self.assertRaises(ValueError):
            ModelPolicy(self.board, roles={"cro": first, "CRO": second})

        with self.assertRaises(ValueError):
            ModelPolicy(
                self.board,
                roles={
                    "a": first,
                    "b": RoleProfile("cro", "Other.", (("safety", 1),)),
                },
            )

    def test_empty_roles(self):
        policy = ModelPolicy(self.board, roles={})

        with self.assertRaises(PolicyError):
            policy.role("cro")


if __name__ == "__main__":
    unittest.main()
