"""Append-only event spine with token accounting.

The spine is the shared truth layer. Each event is one JSON line. Appends
use ``O_APPEND`` and ``fsync``. A trailing partial line is ignored on
replay and removed by :meth:`Spine.compact`. ``compact`` rewrites the log
with the atomic write policy.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .atomic import atomic_write_text

DEFAULT_SPINE_PATH = "data/spine/events.jsonl"
SPINE_SCHEMA_VERSION = 1
DEFAULT_TOKEN_DIVISOR = 4


class SpineError(RuntimeError):
    """Raised when the spine cannot be read or written."""


class TokenBudgetExceeded(SpineError):
    """Raised when a request does not fit in the token budget."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat(moment: datetime) -> str:
    if not isinstance(moment, datetime):
        raise TypeError("clock must return a datetime")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must not be empty")
    return cleaned


def _require_int(value: Any, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _require_timestamp(value: Any) -> str:
    if not isinstance(value, str):
        raise TypeError("timestamp must be a str")
    if not value.strip():
        raise ValueError("timestamp must not be empty")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("timestamp must be ISO 8601") from exc
    if moment.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return value


def estimate_tokens(text: str, *, divisor: int = DEFAULT_TOKEN_DIVISOR) -> int:
    """Estimate tokens from text length. This is not a model tokenizer."""
    if not isinstance(text, str):
        raise TypeError("text must be a str")
    if isinstance(divisor, bool) or not isinstance(divisor, int):
        raise TypeError("divisor must be an int")
    if divisor < 1:
        raise ValueError("divisor must be at least 1")
    if not text:
        return 0
    return max(1, (len(text) + divisor - 1) // divisor)


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Token counts for one model call."""

    prompt: int
    completion: int
    total: int
    limit: int = 0
    estimated: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "prompt", _require_int(self.prompt, "prompt"))
        object.__setattr__(
            self,
            "completion",
            _require_int(self.completion, "completion"),
        )
        object.__setattr__(self, "total", _require_int(self.total, "total"))
        object.__setattr__(self, "limit", _require_int(self.limit, "limit"))
        if self.total != self.prompt + self.completion:
            raise ValueError("total must equal prompt + completion")
        if not isinstance(self.estimated, bool):
            raise TypeError("estimated must be a bool")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the usage."""
        return {
            "prompt": self.prompt,
            "completion": self.completion,
            "total": self.total,
            "limit": self.limit,
            "estimated": self.estimated,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TokenUsage":
        """Build usage from a JSON object."""
        if not isinstance(payload, dict):
            raise TypeError("usage must be a dict")
        return cls(
            prompt=payload["prompt"],
            completion=payload["completion"],
            total=payload["total"],
            limit=payload.get("limit", 0),
            estimated=payload.get("estimated", True),
        )


@dataclass(slots=True)
class TokenBudget:
    """A token ceiling with a running count."""

    limit: int
    used: int = 0

    def __post_init__(self) -> None:
        self.limit = _require_int(self.limit, "limit")
        self.used = _require_int(self.used, "used")

    @property
    def remaining(self) -> int:
        """Return the tokens left, never below zero."""
        return max(0, self.limit - self.used)

    @property
    def over_budget(self) -> bool:
        """Return True when the used count is above the limit."""
        return self.used > self.limit

    def can_spend(self, tokens: int) -> bool:
        """Return True when the tokens fit in the remaining budget."""
        tokens = _require_int(tokens, "tokens")
        return tokens <= self.remaining

    def spend(self, tokens: int) -> int:
        """Add tokens to the used count and return the new count."""
        tokens = _require_int(tokens, "tokens")
        self.used += tokens
        return self.used

    def reset(self) -> None:
        """Set the used count back to zero."""
        self.used = 0

    def to_dict(self) -> dict[str, int]:
        """Return a JSON-safe view of the budget."""
        return {"limit": self.limit, "used": self.used}

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "TokenBudget":
        """Build a budget from a JSON object."""
        if not isinstance(payload, dict):
            raise TypeError("budget must be a dict")
        return cls(limit=payload["limit"], used=payload.get("used", 0))


@dataclass(frozen=True, slots=True)
class SpineEvent:
    """One append-only event."""

    event_id: str
    timestamp: str
    kind: str
    actor: str
    subject: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    tokens: TokenUsage | None = None
    parent_id: str = ""
    schema_version: int = SPINE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "event_id",
            _require_text(self.event_id, "event_id"),
        )
        object.__setattr__(
            self,
            "timestamp",
            _require_timestamp(self.timestamp),
        )
        object.__setattr__(self, "kind", _require_text(self.kind, "kind"))
        object.__setattr__(self, "actor", _require_text(self.actor, "actor"))
        if not isinstance(self.subject, str):
            raise TypeError("subject must be a str")
        if not isinstance(self.payload, dict):
            raise TypeError("payload must be a dict")
        object.__setattr__(self, "payload", dict(self.payload))
        if self.tokens is not None and not isinstance(self.tokens, TokenUsage):
            raise TypeError("tokens must be a TokenUsage or None")
        if not isinstance(self.parent_id, str):
            raise TypeError("parent_id must be a str")
        if isinstance(self.schema_version, bool) or not isinstance(
            self.schema_version, int
        ):
            raise TypeError("schema_version must be an int")
        if self.schema_version != SPINE_SCHEMA_VERSION:
            raise ValueError("schema_version is not supported")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the event."""
        return {
            "event_id": self.event_id,
            "timestamp": self.timestamp,
            "kind": self.kind,
            "actor": self.actor,
            "subject": self.subject,
            "payload": dict(self.payload),
            "tokens": self.tokens.to_dict() if self.tokens is not None else None,
            "parent_id": self.parent_id,
            "schema_version": self.schema_version,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SpineEvent":
        """Build an event from a JSON object."""
        if not isinstance(payload, dict):
            raise TypeError("event must be a dict")
        tokens = payload.get("tokens")
        if tokens is not None:
            if not isinstance(tokens, dict):
                raise TypeError("tokens must be a dict or None")
            tokens = TokenUsage.from_dict(tokens)
        return cls(
            event_id=payload["event_id"],
            timestamp=payload["timestamp"],
            kind=payload["kind"],
            actor=payload["actor"],
            subject=payload.get("subject", ""),
            payload=payload.get("payload", {}),
            tokens=tokens,
            parent_id=payload.get("parent_id", ""),
            schema_version=payload.get("schema_version", SPINE_SCHEMA_VERSION),
        )


class Spine:
    """Append-only JSON Lines event log."""

    def __init__(
        self,
        path: str | Path = DEFAULT_SPINE_PATH,
        *,
        clock: Callable[[], datetime] | None = None,
        id_factory: Callable[[], str] | None = None,
    ) -> None:
        self.path = Path(path)
        self._clock = clock or _utc_now
        self._id_factory = id_factory or (lambda: uuid.uuid4().hex)
        if not callable(self._clock):
            raise TypeError("clock must be callable")
        if not callable(self._id_factory):
            raise TypeError("id_factory must be callable")

    def append(
        self,
        kind: str,
        actor: str,
        subject: str = "",
        payload: dict[str, Any] | None = None,
        *,
        tokens: TokenUsage | None = None,
        parent_id: str = "",
    ) -> SpineEvent:
        """Append one event and return it."""
        event = SpineEvent(
            event_id=self._id_factory(),
            timestamp=_isoformat(self._clock()),
            kind=kind,
            actor=actor,
            subject=subject,
            payload={} if payload is None else payload,
            tokens=tokens,
            parent_id=parent_id,
        )
        try:
            line = json.dumps(
                event.to_dict(),
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
            ) + "\n"
        except (TypeError, ValueError) as exc:
            raise SpineError("Event is not JSON-safe") from exc
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(
                self.path,
                os.O_APPEND | os.O_CREAT | os.O_WRONLY,
                0o644,
            )
            with os.fdopen(descriptor, "ab", closefd=True) as handle:
                handle.write(line.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise SpineError(f"Could not append to spine: {self.path}") from exc
        return event

    def _iter_lines(self) -> Iterator[tuple[str, bool]]:
        with self.path.open("r", encoding="utf-8") as handle:
            current = handle.readline()
            while current:
                following = handle.readline()
                yield current, not following
                current = following

    def iter_events(self) -> Iterator[SpineEvent]:
        """Yield events in file order. Skip a trailing partial line."""
        if not self.path.exists():
            return
        try:
            for index, (line, is_last) in enumerate(self._iter_lines(), 1):
                text = line.strip()
                if not text:
                    continue
                try:
                    payload = json.loads(text)
                except json.JSONDecodeError as exc:
                    if is_last and not line.endswith("\n"):
                        continue
                    raise SpineError(
                        f"Spine line {index} is not valid JSON"
                    ) from exc
                try:
                    yield SpineEvent.from_dict(payload)
                except (KeyError, TypeError, ValueError) as exc:
                    raise SpineError(f"Spine line {index} is invalid") from exc
        except UnicodeDecodeError as exc:
            raise SpineError(f"Spine is not valid UTF-8: {self.path}") from exc

    def replay(
        self,
        *,
        kind: str | None = None,
        actor: str | None = None,
        subject: str | None = None,
        limit: int | None = None,
    ) -> list[SpineEvent]:
        """Return events in file order, with optional filters."""
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int):
                raise TypeError("limit must be an int or None")
            if limit < 1:
                raise ValueError("limit must be at least 1")
        events = []
        for event in self.iter_events():
            if kind is not None and event.kind != kind:
                continue
            if actor is not None and event.actor != actor:
                continue
            if subject is not None and event.subject != subject:
                continue
            events.append(event)
        if limit is not None:
            events = events[-limit:]
        return events

    def tail(self, limit: int = 50) -> list[SpineEvent]:
        """Return the newest events."""
        return self.replay(limit=limit)

    def count(self) -> int:
        """Return the number of valid events."""
        return sum(1 for _ in self.iter_events())

    def verify(self) -> bool:
        """Return True when every event id is unique."""
        seen: set[str] = set()
        for event in self.iter_events():
            if event.event_id in seen:
                return False
            seen.add(event.event_id)
        return True

    def compact(self) -> int:
        """Rewrite the log with valid events and drop a partial line."""
        events = self.replay()
        text = "".join(
            json.dumps(
                event.to_dict(),
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n"
            for event in events
        )
        atomic_write_text(self.path, text)
        return len(events)


__all__ = [
    "DEFAULT_SPINE_PATH",
    "DEFAULT_TOKEN_DIVISOR",
    "SPINE_SCHEMA_VERSION",
    "Spine",
    "SpineError",
    "SpineEvent",
    "TokenBudget",
    "TokenBudgetExceeded",
    "TokenUsage",
    "estimate_tokens",
]
