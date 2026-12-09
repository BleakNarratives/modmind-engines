"""Claims, evidence, and four-state verdicts.

A claim is a principle. Evidence is an attribute. A verdict is computed
from current evidence. The package never stores a verdict as truth.

The four states are yes, no, both, and unknown. This is software logic.
It is not a model of quantum physics.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .atomic import atomic_write_json, read_json
from .spine import Spine, SpineError

BELIEF_SCHEMA_VERSION = 1
SUPPORT = "support"
OPPOSE = "oppose"
STANCES = (SUPPORT, OPPOSE)
YES = "yes"
NO = "no"
BOTH = "both"
UNKNOWN = "unknown"
VERDICTS = (YES, NO, BOTH, UNKNOWN)


class BeliefError(RuntimeError):
    """Raised when a belief cannot be read or changed."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat(moment: datetime) -> str:
    if not isinstance(moment, datetime):
        raise TypeError("clock must return a datetime")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _parse_timestamp(value: str, name: str = "observed_at") -> datetime:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be ISO 8601") from exc
    if moment.tzinfo is None:
        raise ValueError(f"{name} must include a timezone")
    return moment


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must not be empty")
    return cleaned


def _require_weight(value: Any, name: str = "weight") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if number < 0 or number > 1:
        raise ValueError(f"{name} must be between 0 and 1")
    return number


def _coerce_evidence(value: Any) -> "Evidence":
    if isinstance(value, Evidence):
        return value
    if isinstance(value, Mapping):
        return Evidence.from_dict(dict(value))
    raise TypeError("evidence must be Evidence or a mapping")


def _coerce_claim(value: Any) -> "Claim":
    if isinstance(value, Claim):
        return value
    if isinstance(value, Mapping):
        return Claim.from_dict(dict(value))
    raise TypeError("claim must be a Claim or a mapping")


def _normalize_evidence(values: Any) -> tuple["Evidence", ...]:
    if values is None:
        return ()
    if isinstance(values, (Evidence, Mapping)):
        values = (values,)
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise TypeError("evidence must be an iterable") from exc
    result = []
    for value in iterator:
        result.append(_coerce_evidence(value))
    return tuple(result)


@dataclass(frozen=True, slots=True)
class Evidence:
    """One observation for or against a claim.

    A weight is 0 to 1. A source and time are required. The evidence is an
    attribute, not the claim itself.
    """

    source: str
    stance: str
    observed_at: str
    weight: float = 1.0
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "source", _require_text(self.source, "source"))
        stance = _require_text(self.stance, "stance").lower()
        if stance not in STANCES:
            raise ValueError(f"stance must be one of {', '.join(STANCES)}")
        object.__setattr__(self, "stance", stance)
        observed_at = _require_text(self.observed_at, "observed_at")
        _parse_timestamp(observed_at, "observed_at")
        object.__setattr__(self, "observed_at", observed_at)
        object.__setattr__(
            self,
            "weight",
            _require_weight(self.weight, "weight"),
        )
        if not isinstance(self.note, str):
            raise TypeError("note must be a str")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the evidence."""
        return {
            "source": self.source,
            "stance": self.stance,
            "observed_at": self.observed_at,
            "weight": self.weight,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Evidence":
        """Build evidence from a JSON object."""
        if not isinstance(payload, dict):
            raise TypeError("evidence must be a dict")
        return cls(
            source=payload["source"],
            stance=payload["stance"],
            observed_at=payload["observed_at"],
            weight=payload.get("weight", 1.0),
            note=payload.get("note", ""),
        )


@dataclass(frozen=True, slots=True)
class Claim:
    """One claim and its current evidence.

    The verdict is a property. It is not stored in the claim. This keeps
    the answer live when the evidence changes.
    """

    claim_id: str
    statement: str
    subject: str = ""
    evidence: tuple[Evidence, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "claim_id",
            _require_text(self.claim_id, "claim_id"),
        )
        object.__setattr__(
            self,
            "statement",
            _require_text(self.statement, "statement"),
        )
        if not isinstance(self.subject, str):
            raise TypeError("subject must be a str")
        object.__setattr__(self, "subject", self.subject.strip())
        object.__setattr__(self, "evidence", _normalize_evidence(self.evidence))

    @property
    def support_weight(self) -> float:
        """Return the total weight of supporting evidence."""
        return sum(
            item.weight for item in self.evidence if item.stance == SUPPORT
        )

    @property
    def oppose_weight(self) -> float:
        """Return the total weight of opposing evidence."""
        return sum(
            item.weight for item in self.evidence if item.stance == OPPOSE
        )

    @property
    def verdict(self) -> str:
        """Return the current four-state verdict."""
        support = self.support_weight
        oppose = self.oppose_weight
        if support == 0 and oppose == 0:
            return UNKNOWN
        if support > 0 and oppose > 0:
            return BOTH
        return YES if support > 0 else NO

    @property
    def confidence(self) -> float:
        """Return the distance between the two sides, from 0 to 1."""
        total = self.support_weight + self.oppose_weight
        if total == 0:
            return 0.0
        return abs(self.support_weight - self.oppose_weight) / total

    def with_evidence(self, evidence: Evidence | Mapping[str, Any]) -> "Claim":
        """Return a new claim with one more observation."""
        item = _coerce_evidence(evidence)
        return replace(self, evidence=self.evidence + (item,))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view. It has no verdict field."""
        return {
            "claim_id": self.claim_id,
            "statement": self.statement,
            "subject": self.subject,
            "evidence": [item.to_dict() for item in self.evidence],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Claim":
        """Build a claim from a JSON object. Reject saved verdicts."""
        if not isinstance(payload, dict):
            raise TypeError("claim must be a dict")
        if "verdict" in payload or "confidence" in payload:
            raise ValueError("saved verdicts are not allowed")
        evidence = payload.get("evidence", [])
        if not isinstance(evidence, (list, tuple)):
            raise TypeError("evidence must be a list")
        return cls(
            claim_id=payload["claim_id"],
            statement=payload["statement"],
            subject=payload.get("subject", ""),
            evidence=tuple(Evidence.from_dict(item) for item in evidence),
        )


class BeliefBook:
    """In-memory claims with optional spine records and JSON persistence."""

    def __init__(
        self,
        claims: Iterable[Claim | Mapping[str, Any]] = (),
        *,
        spine: Spine | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if spine is not None and not isinstance(spine, Spine):
            raise TypeError("spine must be a Spine or None")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable or None")
        self.spine = spine
        self._clock = clock or _utc_now
        self._claims: dict[str, Claim] = {}
        for claim in claims:
            item = _coerce_claim(claim)
            if item.claim_id in self._claims:
                raise BeliefError(f"Duplicate claim: {item.claim_id}")
            self._claims[item.claim_id] = item

    def _record(self, kind: str, subject: str, payload: dict[str, Any]) -> None:
        if self.spine is None:
            return
        try:
            self.spine.append(kind, "belief", subject=subject, payload=payload)
        except SpineError as exc:
            raise BeliefError(f"Could not record {kind}: {exc}") from exc

    def add_claim(self, claim: Claim | Mapping[str, Any]) -> Claim:
        """Add one claim, or raise when its id exists."""
        item = _coerce_claim(claim)
        if item.claim_id in self._claims:
            raise BeliefError(f"Duplicate claim: {item.claim_id}")
        self._record("belief_claim", item.claim_id, item.to_dict())
        self._claims[item.claim_id] = item
        return item

    def add_evidence(
        self,
        claim_id: str,
        evidence: Evidence | Mapping[str, Any],
    ) -> Claim:
        """Add one observation to a claim and return the new claim."""
        claim = self._require(claim_id)
        item = _coerce_evidence(evidence)
        updated = claim.with_evidence(item)
        self._record("belief_evidence", claim.claim_id, item.to_dict())
        self._claims[claim.claim_id] = updated
        return updated

    def _require(self, claim_id: str) -> Claim:
        claim_id = _require_text(claim_id, "claim_id")
        try:
            return self._claims[claim_id]
        except KeyError as exc:
            raise BeliefError(f"Unknown claim: {claim_id}") from exc

    def get(self, claim_id: str) -> Claim | None:
        """Return one claim, or None."""
        claim_id = _require_text(claim_id, "claim_id")
        return self._claims.get(claim_id)

    def verdict(self, claim_id: str) -> str:
        """Return the live verdict for one claim."""
        return self._require(claim_id).verdict

    def confidence(self, claim_id: str) -> float:
        """Return the live confidence for one claim."""
        return self._require(claim_id).confidence

    def list(self) -> tuple[Claim, ...]:
        """Return claims in id order."""
        return tuple(
            self._claims[key] for key in sorted(self._claims)
        )

    def count(self) -> int:
        """Return the number of claims."""
        return len(self._claims)

    def __len__(self) -> int:
        return self.count()

    def clear(self) -> None:
        """Remove all claims."""
        self._claims.clear()

    def report(self) -> dict[str, Any]:
        """Return a JSON-safe report with live verdicts."""
        return {
            "schema_version": BELIEF_SCHEMA_VERSION,
            "generated_at": _isoformat(self._clock()),
            "claims": [
                {
                    "claim": claim.to_dict(),
                    "verdict": claim.verdict,
                    "confidence": round(claim.confidence, 4),
                }
                for claim in self.list()
            ],
        }

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view. It has no verdicts."""
        return {
            "schema_version": BELIEF_SCHEMA_VERSION,
            "claims": [claim.to_dict() for claim in self.list()],
        }

    def save(self, path: str | Path) -> Path:
        """Write claims with an atomic replace. Verdicts are not saved."""
        return atomic_write_json(path, self.to_dict())

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        spine: Spine | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> "BeliefBook":
        """Read claims from a file. Verdicts are computed again."""
        target = Path(path)
        try:
            payload = read_json(target)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise BeliefError(f"Belief is not valid JSON: {target}") from exc
        if not isinstance(payload, dict):
            raise BeliefError("Belief must be a JSON object")
        if payload.get("schema_version") != BELIEF_SCHEMA_VERSION:
            raise BeliefError("Belief has an unsupported schema_version")
        items = payload.get("claims")
        if not isinstance(items, list):
            raise BeliefError("Belief has no claim list")
        claims = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise BeliefError(f"Claim {index} is not a JSON object")
            try:
                claims.append(Claim.from_dict(item))
            except (KeyError, TypeError, ValueError) as exc:
                raise BeliefError(f"Claim {index} is invalid") from exc
        return cls(claims, spine=spine, clock=clock)


__all__ = [
    "BELIEF_SCHEMA_VERSION",
    "BOTH",
    "BeliefBook",
    "BeliefError",
    "Claim",
    "Evidence",
    "NO",
    "OPPOSE",
    "STANCES",
    "SUPPORT",
    "UNKNOWN",
    "VERDICTS",
    "YES",
]
