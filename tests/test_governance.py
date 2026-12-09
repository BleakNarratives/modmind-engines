"""Tests for the governance pipeline."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from modmind.adapter import DEFAULT_DB_PATH, ModMindAdapter
from modmind.governance import (
    AUDIT_MARKER,
    DEFAULT_GEMINI_CMD,
    DEFAULT_LEDGER_PATH,
    DEFAULT_MOLT_PATH,
    EVOLUTION_APPLIED,
    EVOLUTION_REJECTED,
    AuditResult,
    GovernanceError,
    ModMindGovernance,
    Proposal,
)
from modmind.ledger import GovernanceLedger, LedgerError
from modmind.spine import Spine, SpineError

FIXED_TIME = "2026-12-09T00:00:00+00:00"
FIXED_DATETIME = datetime(2026, 12, 9, 0, 0, tzinfo=timezone.utc)


def completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(
        args=["command"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


class ScriptedRunner:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, command):
        self.calls.append(list(command))
        if not self.results:
            raise AssertionError("runner was called more times than expected")
        return self.results.pop(0)


class GovernanceTestBase(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.root = Path(self.temp_dir.name)
        self.adapter = ModMindAdapter(
            self.root / "memory.db",
            clock=lambda: FIXED_DATETIME,
        )
        self.ledger = GovernanceLedger(self.root / "ledger.json")
        self.ids = iter(["e1", "e2", "e3", "e4"])
        self.spine = Spine(
            self.root / "spine.jsonl",
            clock=lambda: FIXED_DATETIME,
            id_factory=lambda: next(self.ids),
        )
        self.proposal = Proposal(
            target="zeroclaw_core",
            content="--- a/core\n+++ b/core\n",
            created_at=FIXED_TIME,
        )

    def make_governance(self, runner):
        return ModMindGovernance(
            adapter=self.adapter,
            ledger=self.ledger,
            runner=runner,
            clock=lambda: FIXED_TIME,
            python_executable="python-test",
            gemini_cmd="gemini-test",
        )

    def make_governance_with_spine(self, runner):
        return ModMindGovernance(
            adapter=self.adapter,
            ledger=self.ledger,
            spine=self.spine,
            runner=runner,
            clock=lambda: FIXED_TIME,
            python_executable="python-test",
            gemini_cmd="gemini-test",
        )


class ProposalTests(unittest.TestCase):
    def test_fields_and_digest(self):
        proposal = Proposal(target="core", content="change", created_at=FIXED_TIME)

        self.assertEqual(proposal.target, "core")
        self.assertEqual(proposal.engine, "molt_v3")
        self.assertEqual(len(proposal.digest), 64)
        self.assertEqual(
            proposal.digest,
            hashlib.sha256(b"change").hexdigest(),
        )
        payload = proposal.to_dict()
        self.assertEqual(payload["digest"], proposal.digest)
        self.assertEqual(payload["target"], "core")

    def test_validation(self):
        with self.assertRaises(ValueError):
            Proposal(target="", content="change")
        with self.assertRaises(TypeError):
            Proposal(target="core", content=1)
        with self.assertRaises(ValueError):
            Proposal(target="core", content="change", engine="")
        with self.assertRaises(TypeError):
            Proposal(target="core", content="change", created_at=1)

    def test_empty_content_is_allowed(self):
        self.assertEqual(Proposal(target="core", content="").content, "")


class AuditResultTests(unittest.TestCase):
    def test_truthiness(self):
        self.assertTrue(AuditResult(approved=True, output="PASS", reason="ok"))
        self.assertFalse(AuditResult(approved=False, output="", reason="no"))

    def test_to_dict(self):
        result = AuditResult(approved=True, output="PASS", reason="ok")

        self.assertEqual(
            result.to_dict(),
            {"approved": True, "output": "PASS", "reason": "ok"},
        )


class ProposeTests(GovernanceTestBase):
    def test_builds_expected_command(self):
        runner = ScriptedRunner(completed(stdout="  diff --git a b\n"))
        governance = self.make_governance(runner)

        proposal = governance.propose_evolution("zeroclaw_core")

        self.assertEqual(
            runner.calls[0],
            ["python-test", DEFAULT_MOLT_PATH, "--target", "zeroclaw_core"],
        )
        self.assertEqual(proposal.target, "zeroclaw_core")
        self.assertEqual(proposal.content, "diff --git a b")
        self.assertEqual(proposal.engine, "molt_v3")
        self.assertEqual(proposal.created_at, FIXED_TIME)

    def test_failure_raises_with_stderr(self):
        runner = ScriptedRunner(completed(stderr="molt exploded", returncode=2))
        governance = self.make_governance(runner)

        with self.assertRaises(GovernanceError) as caught:
            governance.propose_evolution("core")

        self.assertIn("exit code 2", str(caught.exception))
        self.assertIn("molt exploded", str(caught.exception))

    def test_failure_without_output(self):
        runner = ScriptedRunner(completed(returncode=1))
        governance = self.make_governance(runner)

        with self.assertRaises(GovernanceError) as caught:
            governance.propose_evolution("core")

        self.assertIn("no output", str(caught.exception))

    def test_empty_target(self):
        runner = ScriptedRunner()
        governance = self.make_governance(runner)

        with self.assertRaises(ValueError):
            governance.propose_evolution("   ")

        self.assertEqual(runner.calls, [])

    def test_missing_command_is_wrapped(self):
        def missing(command):
            raise FileNotFoundError("no such file")

        governance = self.make_governance(missing)

        with self.assertRaises(GovernanceError) as caught:
            governance.propose_evolution("core")

        self.assertIn("python-test", str(caught.exception))
        self.assertIn("no such file", str(caught.exception))

    def test_rejects_non_string_target(self):
        governance = self.make_governance(ScriptedRunner())

        with self.assertRaises(TypeError):
            governance.propose_evolution(42)

    def test_empty_output_is_allowed(self):
        runner = ScriptedRunner(completed(stdout="\n"))
        governance = self.make_governance(runner)

        proposal = governance.propose_evolution("core")

        self.assertEqual(proposal.content, "")


class ValidateTests(GovernanceTestBase):
    def test_pass_marker_and_prompt(self):
        runner = ScriptedRunner(completed(stdout="analysis: PASS ready"))
        governance = self.make_governance(runner)

        result = governance.validate_evolution(self.proposal)

        self.assertTrue(result.approved)
        self.assertTrue(result)
        command = runner.calls[0]
        self.assertEqual(command[0], "gemini-test")
        self.assertEqual(command[1], "run")
        self.assertEqual(command[2], "--prompt")
        self.assertIn("Analyze the following code change", command[3])
        self.assertIn("multi-agent swarm ecosystem", command[3])
        self.assertTrue(command[3].endswith(self.proposal.content))

    def test_lowercase_pass_marker(self):
        runner = ScriptedRunner(completed(stdout="pass"))
        governance = self.make_governance(runner)

        self.assertTrue(governance.validate_evolution(self.proposal).approved)

    def test_missing_marker_rejects(self):
        runner = ScriptedRunner(completed(stdout="looks fine"))
        governance = self.make_governance(runner)

        result = governance.validate_evolution(self.proposal)

        self.assertFalse(result.approved)
        self.assertFalse(result)
        self.assertIn("no PASS marker", result.reason)

    def test_nonzero_exit_rejects(self):
        runner = ScriptedRunner(completed(stderr="quota", returncode=3))
        governance = self.make_governance(runner)

        result = governance.validate_evolution(self.proposal)

        self.assertFalse(result.approved)
        self.assertIn("exit code 3", result.reason)
        self.assertIn("quota", result.reason)

    def test_audit_marker_constant(self):
        self.assertEqual(AUDIT_MARKER, "PASS")

    def test_accepts_raw_string_for_old_call_style(self):
        runner = ScriptedRunner(completed(stdout="PASS"))
        governance = self.make_governance(runner)

        self.assertTrue(governance.validate_evolution("raw diff").approved)

    def test_rejects_wrong_type(self):
        runner = ScriptedRunner()
        governance = self.make_governance(runner)

        with self.assertRaises(TypeError):
            governance.validate_evolution(42)

        self.assertEqual(runner.calls, [])


class ApplyTests(GovernanceTestBase):
    def test_writes_anomaly_and_ledger_record(self):
        governance = self.make_governance(ScriptedRunner())

        record = governance.apply_evolution("zeroclaw_core", self.proposal)

        self.assertEqual(record["event"], EVOLUTION_APPLIED)
        self.assertEqual(record["target"], "zeroclaw_core")
        self.assertEqual(record["engine"], "molt_v3")
        self.assertEqual(record["digest"], self.proposal.digest)
        self.assertEqual(record["timestamp"], FIXED_TIME)
        self.assertEqual(len(record["loom_hash"]), 16)
        self.assertEqual(self.ledger.entries(), [record])

        rows = self.adapter.recent_anomalies()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event_type"], EVOLUTION_APPLIED)
        self.assertEqual(rows[0]["description"], "Applying change to zeroclaw_core")
        metadata = json.loads(rows[0]["metadata"])
        self.assertEqual(metadata["digest"], self.proposal.digest)
        self.assertEqual(metadata["engine"], "molt_v3")
        self.assertEqual(metadata["target"], "zeroclaw_core")

    def test_accepts_raw_string_proposal(self):
        governance = self.make_governance(ScriptedRunner())

        record = governance.apply_evolution("core", "diff")

        self.assertEqual(record["event"], EVOLUTION_APPLIED)
        self.assertEqual(record["digest"], Proposal(target="core", content="diff").digest)

    def test_rejects_target_mismatch(self):
        governance = self.make_governance(ScriptedRunner())

        with self.assertRaises(GovernanceError):
            governance.apply_evolution("other_core", self.proposal)

        self.assertEqual(self.ledger.entries(), [])
        self.assertEqual(self.adapter.recent_anomalies(), [])

    def test_rejects_empty_target(self):
        governance = self.make_governance(ScriptedRunner())

        with self.assertRaises(ValueError):
            governance.apply_evolution("", self.proposal)

    def test_rejects_non_string_target(self):
        governance = self.make_governance(ScriptedRunner())

        with self.assertRaises(TypeError):
            governance.apply_evolution(42, self.proposal)

    def test_rejects_wrong_proposal_type(self):
        governance = self.make_governance(ScriptedRunner())

        with self.assertRaises(TypeError):
            governance.apply_evolution("core", 42)

    def test_adapter_error_becomes_governance_error(self):
        governance = self.make_governance(ScriptedRunner())
        error = {"status": "error", "message": "DB Log failed: boom"}

        with mock.patch.object(self.adapter, "log_anomaly", return_value=error):
            with self.assertRaises(GovernanceError) as caught:
                governance.apply_evolution(self.proposal.target, self.proposal)

        self.assertIn("boom", str(caught.exception))
        self.assertEqual(self.ledger.entries(), [])

    def test_ledger_error_becomes_governance_error(self):
        governance = self.make_governance(ScriptedRunner())

        with mock.patch.object(
            self.ledger,
            "append",
            side_effect=LedgerError("write failed"),
        ):
            with self.assertRaises(GovernanceError) as caught:
                governance.apply_evolution(self.proposal.target, self.proposal)

        self.assertIn("write failed", str(caught.exception))
        self.assertEqual(len(self.adapter.recent_anomalies()), 1)


class RunTests(GovernanceTestBase):
    def test_approved_run(self):
        runner = ScriptedRunner(
            completed(stdout="diff --git a b"),
            completed(stdout="audit PASS"),
        )
        governance = self.make_governance(runner)

        decision = governance.run("zeroclaw_core")

        self.assertTrue(decision.applied)
        self.assertTrue(decision.audit)
        self.assertEqual(decision.proposal.content, "diff --git a b")
        self.assertEqual(decision.record["event"], EVOLUTION_APPLIED)
        self.assertEqual(self.ledger.entries(), [decision.record])
        self.assertEqual(len(self.adapter.recent_anomalies()), 1)
        self.assertEqual(len(runner.calls), 2)

    def test_rejected_run_records_reason_and_writes_no_event(self):
        runner = ScriptedRunner(
            completed(stdout="diff --git a b"),
            completed(stdout="audit FAIL"),
        )
        governance = self.make_governance(runner)

        decision = governance.run("zeroclaw_core")

        self.assertFalse(decision.applied)
        self.assertFalse(decision.audit)
        self.assertEqual(decision.record["event"], EVOLUTION_REJECTED)
        self.assertEqual(decision.record["reason"], decision.audit.reason)
        self.assertEqual(self.ledger.entries(), [decision.record])
        self.assertEqual(self.adapter.recent_anomalies(), [])

    def test_commands_run_in_order(self):
        runner = ScriptedRunner(
            completed(stdout="diff"),
            completed(stdout="PASS"),
        )
        governance = self.make_governance(runner)

        governance.run("core")

        self.assertEqual(runner.calls[0][0], "python-test")
        self.assertEqual(runner.calls[1][0], "gemini-test")
        self.assertEqual(runner.calls[0][3], "core")


class SpineIntegrationTests(GovernanceTestBase):
    def test_spine_validation(self):
        with self.assertRaises(TypeError):
            ModMindGovernance(
                adapter=self.adapter,
                ledger=self.ledger,
                spine="x",
                runner=ScriptedRunner(),
            )

    def test_propose_records_event(self):
        runner = ScriptedRunner(completed(stdout="diff --git a b"))
        governance = self.make_governance_with_spine(runner)

        proposal = governance.propose_evolution("zeroclaw_core")

        events = self.spine.replay()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].kind, "proposal")
        self.assertEqual(events[0].actor, "governance")
        self.assertEqual(events[0].subject, "zeroclaw_core")
        self.assertEqual(events[0].payload["digest"], proposal.digest)

    def test_run_approve_records_two_events(self):
        runner = ScriptedRunner(
            completed(stdout="diff"),
            completed(stdout="PASS"),
        )
        governance = self.make_governance_with_spine(runner)

        decision = governance.run("zeroclaw_core")

        events = self.spine.replay()
        self.assertEqual(
            [event.kind for event in events],
            ["proposal", "applied"],
        )
        self.assertEqual(
            events[1].payload["loom_hash"],
            decision.record["loom_hash"],
        )

    def test_run_reject_records_rejected(self):
        runner = ScriptedRunner(
            completed(stdout="diff"),
            completed(stdout="FAIL"),
        )
        governance = self.make_governance_with_spine(runner)

        decision = governance.run("zeroclaw_core")

        events = self.spine.replay()
        self.assertEqual(
            [event.kind for event in events],
            ["proposal", "rejected"],
        )
        self.assertEqual(
            events[1].payload["reason"],
            decision.audit.reason,
        )

    def test_spine_failure_becomes_governance_error(self):
        runner = ScriptedRunner(completed(stdout="diff"))
        governance = self.make_governance_with_spine(runner)

        with mock.patch.object(
            self.spine,
            "append",
            side_effect=SpineError("boom"),
        ):
            with self.assertRaises(GovernanceError):
                governance.propose_evolution("core")


class DefaultRunnerTests(GovernanceTestBase):
    def test_default_runner_and_clock(self):
        script = self.root / "molt.py"
        script.write_text("print('diff --git a b')\n", encoding="utf-8")
        governance = ModMindGovernance(
            adapter=self.adapter,
            ledger=self.ledger,
            molt_path=str(script),
            python_executable=sys.executable,
        )

        proposal = governance.propose_evolution("core")

        self.assertEqual(proposal.content, "diff --git a b")
        self.assertIsNotNone(datetime.fromisoformat(proposal.created_at).tzinfo)


class DefaultsTests(unittest.TestCase):
    def test_default_configuration(self):
        governance = ModMindGovernance()

        self.assertIsInstance(governance.adapter, ModMindAdapter)
        self.assertEqual(governance.adapter.db_path, DEFAULT_DB_PATH)
        self.assertEqual(governance.ledger.path, Path(DEFAULT_LEDGER_PATH))
        self.assertEqual(governance.molt_path, DEFAULT_MOLT_PATH)
        self.assertEqual(governance.gemini_cmd, DEFAULT_GEMINI_CMD)
        self.assertEqual(governance.python_executable, sys.executable)

    def test_custom_ledger_path(self):
        governance = ModMindGovernance(ledger_path="custom/ledger.json")

        self.assertEqual(governance.ledger.path, Path("custom/ledger.json"))


if __name__ == "__main__":
    unittest.main()
