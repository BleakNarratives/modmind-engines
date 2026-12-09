"""Governance pipeline: propose, audit, then apply.

The pipeline keeps the three steps of the staged governance file:

1. ``propose_evolution`` calls the Molt engine for one target module.
2. ``validate_evolution`` sends the proposal to the Gemini audit command.
3. ``apply_evolution`` records the approved change in the ledger and the
   adapter log.

External commands run through an injectable runner, so tests do not need
the real ``molt_v3.py`` file or the Gemini CLI. The code uses only the
standard library.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from .adapter import ModMindAdapter
from .ledger import DEFAULT_LEDGER_PATH, GovernanceLedger, LedgerError
from .spine import Spine, SpineError

DEFAULT_MOLT_PATH = "./molt_v3_engine/molt_v3.py"
DEFAULT_GEMINI_CMD = "gemini"
AUDIT_MARKER = "PASS"
EVOLUTION_APPLIED = "EVOLUTION_APPLIED"
EVOLUTION_REJECTED = "EVOLUTION_REJECTED"
MOLT_ENGINE = "molt_v3"

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class GovernanceError(RuntimeError):
    """Raised when the governance pipeline cannot continue."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_runner(command: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(list(command), capture_output=True, text=True, check=False)


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str")
    if not value.strip():
        raise ValueError(f"{name} must not be empty")
    return value


@dataclass(frozen=True, slots=True)
class Proposal:
    """One code change proposed by the Molt engine."""

    target: str
    content: str
    engine: str = MOLT_ENGINE
    created_at: str = ""

    def __post_init__(self) -> None:
        _require_text(self.target, "target")
        if not isinstance(self.content, str):
            raise TypeError("content must be a str")
        _require_text(self.engine, "engine")
        if not isinstance(self.created_at, str):
            raise TypeError("created_at must be a str")

    @property
    def digest(self) -> str:
        """Return the SHA-256 digest of the proposal content."""
        return hashlib.sha256(self.content.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, str]:
        """Return a JSON-safe view of the proposal."""
        return {
            "target": self.target,
            "content": self.content,
            "engine": self.engine,
            "created_at": self.created_at,
            "digest": self.digest,
        }


@dataclass(frozen=True, slots=True)
class AuditResult:
    """The result of one Gemini audit."""

    approved: bool
    output: str
    reason: str

    def __bool__(self) -> bool:
        return self.approved

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the audit result."""
        return {
            "approved": self.approved,
            "output": self.output,
            "reason": self.reason,
        }


@dataclass(frozen=True, slots=True)
class Decision:
    """The full outcome of one governance run."""

    proposal: Proposal
    audit: AuditResult
    applied: bool
    record: dict[str, Any]


class ModMindGovernance:
    """Coordinate Molt proposals, Gemini audits, and the ledger."""

    def __init__(
        self,
        *,
        adapter: ModMindAdapter | None = None,
        ledger: GovernanceLedger | None = None,
        molt_path: str = DEFAULT_MOLT_PATH,
        gemini_cmd: str = DEFAULT_GEMINI_CMD,
        python_executable: str | None = None,
        ledger_path: str = DEFAULT_LEDGER_PATH,
        spine: Spine | None = None,
        runner: Runner | None = None,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self.adapter = adapter if adapter is not None else ModMindAdapter()
        self.ledger = (
            ledger if ledger is not None else GovernanceLedger(ledger_path)
        )
        self.molt_path = str(molt_path)
        self.gemini_cmd = str(gemini_cmd)
        if spine is not None and not isinstance(spine, Spine):
            raise TypeError("spine must be a Spine or None")
        self.python_executable = python_executable or sys.executable
        self.spine = spine
        self._runner = runner or _default_runner
        self._clock = clock or _now_iso

    def _execute(self, command: Sequence[str]) -> "subprocess.CompletedProcess[str]":
        try:
            return self._runner(list(command))
        except OSError as exc:
            raise GovernanceError(
                f"Could not start command {command[0]!r}: {exc}"
            ) from exc

    def propose_evolution(self, target_module: str) -> Proposal:
        """Ask the Molt engine for one proposal."""
        target = _require_text(target_module, "target_module")
        command = [self.python_executable, self.molt_path, "--target", target]
        result = self._execute(command)
        output = (result.stdout or "").strip()
        if result.returncode != 0:
            detail = (result.stderr or "").strip() or output or "no output"
            raise GovernanceError(
                f"Molt engine failed with exit code {result.returncode}: {detail}"
            )
        proposal = Proposal(
            target=target,
            content=output,
            engine=MOLT_ENGINE,
            created_at=self._clock(),
        )
        self._record(
            "proposal",
            target,
            {"engine": MOLT_ENGINE, "digest": proposal.digest},
        )
        return proposal

    def _audit_prompt(self, content: str) -> str:
        return (
            "Analyze the following code change for stability and compatibility "
            "with a multi-agent swarm ecosystem:\n\n" + content
        )

    def validate_evolution(self, proposal: Proposal | str) -> AuditResult:
        """Audit a proposal and return a truthy result when it passes.

        A plain string is accepted for the old version 1 call style, where
        the proposal was the raw Molt output.
        """
        if isinstance(proposal, Proposal):
            content = proposal.content
        elif isinstance(proposal, str):
            content = proposal
        else:
            raise TypeError("proposal must be a Proposal or a str")
        prompt = self._audit_prompt(content)
        command = [self.gemini_cmd, "run", "--prompt", prompt]
        result = self._execute(command)
        output = result.stdout or ""
        if result.returncode != 0:
            detail = (result.stderr or "").strip() or "no output"
            return AuditResult(
                approved=False,
                output=output,
                reason=(
                    f"Audit command failed with exit code "
                    f"{result.returncode}: {detail}"
                ),
            )
        approved = AUDIT_MARKER in output.upper()
        reason = (
            "Audit output contains PASS"
            if approved
            else "Audit output has no PASS marker"
        )
        return AuditResult(approved=approved, output=output, reason=reason)

    def _bind_proposal(self, proposal: Proposal | str, target: str) -> Proposal:
        if isinstance(proposal, Proposal):
            return proposal
        if isinstance(proposal, str):
            return Proposal(
                target=target,
                content=proposal,
                engine=MOLT_ENGINE,
                created_at=self._clock(),
            )
        raise TypeError("proposal must be a Proposal or a str")

    def _append_record(self, record: dict[str, Any]) -> dict[str, Any]:
        try:
            return self.ledger.append(record)
        except LedgerError as exc:
            raise GovernanceError(f"Could not write governance ledger: {exc}") from exc

    def _record(
        self,
        kind: str,
        subject: str,
        payload: dict[str, Any],
    ) -> None:
        if self.spine is None:
            return
        try:
            self.spine.append(
                kind,
                "governance",
                subject=subject,
                payload=payload,
            )
        except SpineError as exc:
            raise GovernanceError(
                f"Could not record {kind} event: {exc}"
            ) from exc

    def apply_evolution(
        self,
        target_module: str,
        proposal: Proposal | str,
    ) -> dict[str, Any]:
        """Record an approved change in the adapter log and the ledger."""
        target = _require_text(target_module, "target_module")
        bound = self._bind_proposal(proposal, target)
        if bound.target != target:
            raise GovernanceError(
                f"Proposal target {bound.target!r} does not match {target!r}"
            )
        response = self.adapter.log_anomaly(
            EVOLUTION_APPLIED,
            f"Applying change to {target}",
            metadata={
                "target": target,
                "engine": bound.engine,
                "digest": bound.digest,
            },
        )
        if response.get("status") != "success":
            message = response.get("message", "unknown adapter error")
            raise GovernanceError(
                f"Adapter could not record the evolution: {message}"
            )
        record = {
            "event": EVOLUTION_APPLIED,
            "target": target,
            "engine": bound.engine,
            "digest": bound.digest,
            "timestamp": self._clock(),
            "loom_hash": response.get("loom_hash", ""),
        }
        stored = self._append_record(record)
        self._record(
            "applied",
            target,
            {
                "digest": bound.digest,
                "loom_hash": stored.get("loom_hash", ""),
            },
        )
        return stored

    def run(self, target_module: str) -> Decision:
        """Propose, audit, and apply or reject one change."""
        proposal = self.propose_evolution(target_module)
        audit = self.validate_evolution(proposal)
        if not audit.approved:
            record = {
                "event": EVOLUTION_REJECTED,
                "target": proposal.target,
                "engine": proposal.engine,
                "digest": proposal.digest,
                "timestamp": self._clock(),
                "reason": audit.reason,
            }
            stored = self._append_record(record)
            self._record(
                "rejected",
                proposal.target,
                {
                    "digest": proposal.digest,
                    "reason": audit.reason,
                },
            )
            return Decision(
                proposal=proposal,
                audit=audit,
                applied=False,
                record=stored,
            )
        record = self.apply_evolution(proposal.target, proposal)
        return Decision(
            proposal=proposal,
            audit=audit,
            applied=True,
            record=record,
        )
