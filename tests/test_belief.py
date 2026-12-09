"""Tests for claims, evidence, and four-state verdicts."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from modmind.belief import (
    BELIEF_SCHEMA_VERSION,
    BOTH,
    NO,
    OPPOSE,
    SUPPORT,
    UNKNOWN,
    VERDICTS,
    YES,
    BeliefBook,
    BeliefError,
    Claim,
    Evidence,
)
from modmind.spine import Spine, SpineError

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
TIME = "2026-12-09T01:00:00+00:00"


def evidence(
    stance=SUPPORT,
    weight=1.0,
    source="field note",
    observed_at=TIME,
    note="",
):
    return Evidence(
        source=source,
        stance=stance,
        observed_at=observed_at,
        weight=weight,
        note=note,
    )


def claim(claim_id="c1", statement="The sky is blue", evidence_items=()):
    return Claim(
        claim_id=claim_id,
        statement=statement,
        evidence=tuple(evidence_items),
    )


class EvidenceTests(unittest.TestCase):
    def test_normalizes_and_round_trips(self):
        item = Evidence(" field note ", " SUPPORT ", TIME)

        self.assertEqual(item.source, "field note")
        self.assertEqual(item.stance, "support")
        self.assertEqual(Evidence.from_dict(item.to_dict()), item)
        self.assertEqual(
            set(item.to_dict()),
            {"source", "stance", "observed_at", "weight", "note"},
        )

    def test_bad_text(self):
        with self.assertRaises(ValueError):
            Evidence("", "support", TIME)
        with self.assertRaises(ValueError):
            Evidence("note", "", TIME)
        with self.assertRaises(ValueError):
            Evidence("note", "support", "")
        with self.assertRaises(TypeError):
            Evidence(1, "support", TIME)
        with self.assertRaises(TypeError):
            Evidence("note", 1, TIME)
        with self.assertRaises(TypeError):
            Evidence("note", "support", 1)

    def test_bad_stance(self):
        with self.assertRaises(ValueError):
            evidence(stance="neutral")

    def test_bad_timestamp(self):
        with self.assertRaises(ValueError):
            evidence(observed_at="now")
        with self.assertRaises(ValueError):
            evidence(observed_at="2026-12-09T01:00:00")

    def test_bad_weight(self):
        for value in (-0.1, 1.1, float("inf"), float("nan")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    evidence(weight=value)
        for value in (True, "1"):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    evidence(weight=value)

    def test_zero_weight_is_valid(self):
        self.assertEqual(evidence(weight=0).weight, 0.0)

    def test_bad_note(self):
        with self.assertRaises(TypeError):
            evidence(note=1)

    def test_from_dict_bad_shapes(self):
        with self.assertRaises(TypeError):
            Evidence.from_dict([])
        with self.assertRaises(KeyError):
            Evidence.from_dict({})


class ClaimTests(unittest.TestCase):
    def test_empty_claim_is_unknown(self):
        item = claim()

        self.assertEqual(item.verdict, UNKNOWN)
        self.assertEqual(item.confidence, 0.0)
        self.assertEqual(item.support_weight, 0.0)
        self.assertEqual(item.oppose_weight, 0.0)

    def test_support_is_yes(self):
        item = claim(evidence_items=[evidence()])

        self.assertEqual(item.verdict, YES)
        self.assertEqual(item.confidence, 1.0)

    def test_oppose_is_no(self):
        item = claim(evidence_items=[evidence(stance=OPPOSE)])

        self.assertEqual(item.verdict, NO)
        self.assertEqual(item.confidence, 1.0)

    def test_conflict_is_both(self):
        item = claim(evidence_items=[evidence(), evidence(stance=OPPOSE)])

        self.assertEqual(item.verdict, BOTH)
        self.assertEqual(item.confidence, 0.0)

    def test_weighted_conflict_is_both(self):
        item = claim(
            evidence_items=[
                evidence(weight=2 / 3),
                evidence(stance=OPPOSE, weight=1 / 3),
            ]
        )

        self.assertEqual(item.verdict, BOTH)
        self.assertAlmostEqual(item.confidence, 1 / 3)

    def test_zero_weights_are_unknown(self):
        item = claim(evidence_items=[evidence(weight=0), evidence(stance=OPPOSE, weight=0)])

        self.assertEqual(item.verdict, UNKNOWN)

    def test_with_evidence_returns_new_claim(self):
        item = claim()
        updated = item.with_evidence(evidence())

        self.assertEqual(item.verdict, UNKNOWN)
        self.assertEqual(updated.verdict, YES)
        self.assertEqual(len(updated.evidence), 1)

    def test_single_evidence_and_mapping_are_accepted(self):
        single = Claim("c1", "statement", evidence=evidence())
        mapping = Claim(
            "c1",
            "statement",
            evidence={
                "source": "note",
                "stance": "support",
                "observed_at": TIME,
            },
        )

        self.assertEqual(len(single.evidence), 1)
        self.assertEqual(len(mapping.evidence), 1)
        self.assertEqual(Claim("c1", "statement", evidence=None).evidence, ())

    def test_to_dict_has_no_verdict(self):
        payload = claim(evidence_items=[evidence()]).to_dict()

        self.assertNotIn("verdict", payload)
        self.assertNotIn("confidence", payload)
        self.assertEqual(payload["claim_id"], "c1")

    def test_from_dict_round_trips(self):
        item = claim(evidence_items=[evidence()])

        self.assertEqual(Claim.from_dict(item.to_dict()), item)
        self.assertEqual(
            Claim.from_dict({"claim_id": "c1", "statement": "s"}).evidence,
            (),
        )

    def test_from_dict_rejects_saved_verdict(self):
        for key in ("verdict", "confidence"):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    Claim.from_dict({
                        "claim_id": "c1",
                        "statement": "statement",
                        key: "yes",
                    })

    def test_from_dict_bad_shapes(self):
        with self.assertRaises(TypeError):
            Claim.from_dict([])
        with self.assertRaises(TypeError):
            Claim.from_dict({
                "claim_id": "c1",
                "statement": "statement",
                "evidence": "bad",
            })
        with self.assertRaises(TypeError):
            Claim.from_dict({
                "claim_id": "c1",
                "statement": "statement",
                "evidence": [1],
            })
        with self.assertRaises(KeyError):
            Claim.from_dict({"statement": "statement"})

    def test_validation(self):
        with self.assertRaises(ValueError):
            Claim("", "statement")
        with self.assertRaises(ValueError):
            Claim("c1", "")
        with self.assertRaises(TypeError):
            Claim("c1", "statement", subject=1)
        with self.assertRaises(TypeError):
            Claim("c1", "statement", evidence=1)
        with self.assertRaises(TypeError):
            Claim("c1", "statement", evidence=[1])

    def test_subject_is_optional_and_stripped(self):
        self.assertEqual(Claim("c1", "statement").subject, "")
        self.assertEqual(Claim("c1", "statement", subject=" topic ").subject, "topic")

    def test_verdict_values(self):
        self.assertEqual(set(VERDICTS), {YES, NO, BOTH, UNKNOWN})


class BeliefBookTests(unittest.TestCase):
    def make(self, claims=None):
        if claims is None:
            claims = [claim()]
        return BeliefBook(claims, clock=lambda: NOW)

    def test_empty_book(self):
        book = BeliefBook(clock=lambda: NOW)

        self.assertEqual(book.count(), 0)
        self.assertEqual(len(book), 0)
        self.assertEqual(book.list(), ())
        self.assertIsNone(book.get("c1"))
        self.assertEqual(book.report()["claims"], [])

    def test_add_claim_and_evidence(self):
        book = BeliefBook(clock=lambda: NOW)
        item = book.add_claim(claim())

        self.assertEqual(book.count(), 1)
        self.assertEqual(book.get("c1"), item)
        self.assertEqual(book.verdict("c1"), UNKNOWN)
        self.assertEqual(book.confidence("c1"), 0.0)

        book.add_evidence("c1", evidence())
        self.assertEqual(book.verdict("c1"), YES)
        self.assertEqual(book.confidence("c1"), 1.0)

        book.add_evidence("c1", {
            "source": "second note",
            "stance": "oppose",
            "observed_at": TIME,
        })
        self.assertEqual(book.verdict("c1"), BOTH)

    def test_add_claim_mapping(self):
        book = BeliefBook()
        book.add_claim({
            "claim_id": "c1",
            "statement": "statement",
        })

        self.assertEqual(book.get("c1").statement, "statement")
        self.assertTrue(book.report()["generated_at"].endswith("+00:00"))

    def test_duplicate_and_unknown(self):
        book = self.make()

        with self.assertRaises(BeliefError):
            book.add_claim(claim())
        with self.assertRaises(BeliefError):
            book.add_evidence("missing", evidence())
        with self.assertRaises(BeliefError):
            book.verdict("missing")
        with self.assertRaises(BeliefError):
            book.confidence("missing")
        with self.assertRaises(ValueError):
            book.get("")
        with self.assertRaises(TypeError):
            book.get(1)

    def test_constructor_validation(self):
        with self.assertRaises(TypeError):
            BeliefBook(spine="spine")
        with self.assertRaises(TypeError):
            BeliefBook(clock=1)
        with self.assertRaises(BeliefError):
            BeliefBook([claim(), claim()])
        with self.assertRaises(TypeError):
            BeliefBook([1])

    def test_list_is_sorted(self):
        book = BeliefBook([claim("c2"), claim("c1")])

        self.assertEqual([item.claim_id for item in book.list()], ["c1", "c2"])

    def test_report_has_live_verdicts(self):
        book = self.make([claim(evidence_items=[evidence()])])
        report = book.report()

        self.assertEqual(report["schema_version"], BELIEF_SCHEMA_VERSION)
        self.assertEqual(report["generated_at"], "2026-12-09T12:00:00+00:00")
        self.assertEqual(report["claims"][0]["verdict"], YES)
        self.assertEqual(report["claims"][0]["confidence"], 1.0)
        self.assertNotIn("verdict", book.to_dict()["claims"][0])

    def test_naive_clock(self):
        book = BeliefBook(clock=lambda: datetime(2026, 12, 9, 12, 0))

        self.assertEqual(
            book.report()["generated_at"],
            "2026-12-09T12:00:00+00:00",
        )

    def test_bad_clock(self):
        book = BeliefBook(clock=lambda: "now")

        with self.assertRaises(TypeError):
            book.report()

    def test_save_and_load(self):
        book = self.make([claim(evidence_items=[evidence()])])
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "belief.json"
            saved = book.save(path)
            text = path.read_text(encoding="utf-8")
            loaded = BeliefBook.load(path, clock=lambda: NOW)

        self.assertEqual(Path(saved), path)
        self.assertNotIn('"verdict"', text)
        self.assertEqual(loaded.to_dict(), book.to_dict())
        self.assertEqual(loaded.verdict("c1"), YES)

    def test_load_errors(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "bad.json"
            path.write_text("not json", encoding="utf-8")
            with self.assertRaises(BeliefError):
                BeliefBook.load(path)

            path.write_bytes(b"\xff")
            with self.assertRaises(BeliefError):
                BeliefBook.load(path)

            path.write_text("[]", encoding="utf-8")
            with self.assertRaises(BeliefError):
                BeliefBook.load(path)

            path.write_text('{"schema_version": 2}', encoding="utf-8")
            with self.assertRaises(BeliefError):
                BeliefBook.load(path)

            path.write_text(
                '{"schema_version": 1, "claims": "bad"}',
                encoding="utf-8",
            )
            with self.assertRaises(BeliefError):
                BeliefBook.load(path)

            path.write_text(
                '{"schema_version": 1, "claims": [1]}',
                encoding="utf-8",
            )
            with self.assertRaises(BeliefError):
                BeliefBook.load(path)

            path.write_text(
                '{"schema_version": 1, "claims": [{}]}',
                encoding="utf-8",
            )
            with self.assertRaises(BeliefError):
                BeliefBook.load(path)

            path.write_text(
                '{"schema_version": 1, "claims": [{"claim_id": "c1", '
                '"statement": "s", "verdict": "yes"}]}',
                encoding="utf-8",
            )
            with self.assertRaises(BeliefError):
                BeliefBook.load(path)

    def test_spine_records_and_load_does_not_repeat(self):
        with tempfile.TemporaryDirectory() as temp:
            spine = Spine(Path(temp) / "spine.jsonl", clock=lambda: NOW)
            book = BeliefBook(spine=spine, clock=lambda: NOW)
            book.add_claim(claim())
            book.add_evidence("c1", evidence())

            events = spine.replay(actor="belief")
            self.assertEqual(
                [event.kind for event in events],
                ["belief_claim", "belief_evidence"],
            )
            self.assertNotIn("verdict", events[0].payload)
            self.assertNotIn("verdict", events[1].payload)

            path = Path(temp) / "belief.json"
            book.save(path)
            loaded = BeliefBook.load(path, spine=spine, clock=lambda: NOW)
            self.assertEqual(loaded.verdict("c1"), YES)
            self.assertEqual(len(spine.replay(actor="belief")), 2)

    def test_spine_failure_does_not_store(self):
        with tempfile.TemporaryDirectory() as temp:
            spine = Spine(Path(temp) / "spine.jsonl", clock=lambda: NOW)
            book = BeliefBook(spine=spine, clock=lambda: NOW)
            with mock.patch.object(
                spine,
                "append",
                side_effect=SpineError("no"),
            ):
                with self.assertRaises(BeliefError):
                    book.add_claim(claim())
            self.assertEqual(book.count(), 0)

            book.add_claim(claim())
            with mock.patch.object(
                spine,
                "append",
                side_effect=SpineError("no"),
            ):
                with self.assertRaises(BeliefError):
                    book.add_evidence("c1", evidence())
            self.assertEqual(book.verdict("c1"), UNKNOWN)

    def test_clear(self):
        book = self.make()
        book.clear()

        self.assertEqual(book.count(), 0)


if __name__ == "__main__":
    unittest.main()
