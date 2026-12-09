"""Headless in-process session for scouts and CLI runners.

A headless session attaches to the JSONL spine, writes start and end
records, and returns. It starts no TUI, no HTTP server, and no prompt.

Only the Python standard library is used.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .gate import DEFAULT_CRISIS_LOCK, WriteGate, WriteGateError
from .spine import DEFAULT_SPINE_PATH, Spine


class HeadlessError(RuntimeError):
    """Raised when a headless session cannot continue."""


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


class HeadlessSession:
    """One in-process session on the event spine.

    The default gate allows writes only under the spine directory. Pass a
    gate to inherit a stricter policy. In crisis mode the session is
    read-only, and it records no start or end event.
    """

    def __init__(
        self,
        spine_path: str | Path = DEFAULT_SPINE_PATH,
        *,
        actor: str = "headless",
        session_id: str | None = None,
        gate: WriteGate | None = None,
        write_roots: Iterable[str | Path] = (),
        read_roots: Iterable[str | Path] = (),
        crisis_lock: str | Path | None = DEFAULT_CRISIS_LOCK,
        metadata: Mapping[str, Any] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.spine_path = Path(spine_path).resolve()
        self.actor = _require_text(actor, "actor")
        if session_id is not None:
            session_id = _require_text(session_id, "session_id")
        self.session_id = session_id or uuid.uuid4().hex
        if gate is not None and not isinstance(gate, WriteGate):
            raise TypeError("gate must be a WriteGate or None")
        if gate is None:
            if write_roots is None:
                roots = ()
            elif isinstance(write_roots, (str, Path)):
                roots = (write_roots,)
            else:
                roots = tuple(write_roots)
            if not roots:
                roots = (self.spine_path.parent,)
            gate = WriteGate(
                write_roots=roots,
                read_roots=read_roots,
                crisis_lock=crisis_lock,
            )
        self.gate = gate
        if metadata is None:
            metadata = {}
        if not isinstance(metadata, Mapping):
            raise TypeError("metadata must be a mapping or None")
        self.metadata = dict(metadata)
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable or None")
        self._clock = clock or _utc_now
        self.spine = Spine(self.spine_path)
        self._entered = False
        self._closed = False
        self._started = False
        self._started_at = ""

    def __enter__(self) -> "HeadlessSession":
        if self._closed:
            raise HeadlessError("Session is closed")
        if self._entered:
            raise HeadlessError("Session is already open")
        self._entered = True
        if self.gate.read_only:
            return self
        try:
            self.gate.require_write(self.spine_path)
            started_at = _isoformat(self._clock())
            self.spine.append(
                "session_start",
                self.actor,
                subject=self.session_id,
                payload={
                    "metadata": self.metadata,
                    "gate": self.gate.status(),
                },
            )
        except Exception:
            self._entered = False
            raise
        self._started = True
        self._started_at = started_at
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if self._closed:
            return False
        error_type = exc_type.__name__ if exc_type is not None else ""
        try:
            self.close(
                status="error" if exc_type is not None else "ok",
                error_type=error_type,
            )
        except Exception:
            if exc_type is None:
                raise
        return False

    def append(
        self,
        kind: str,
        subject: str = "",
        payload: Mapping[str, Any] | None = None,
        *,
        tokens: Any = None,
    ) -> Any:
        """Append one event. The session actor is used."""
        if self._closed:
            raise HeadlessError("Session is closed")
        if not self._entered:
            raise HeadlessError("Session is not open")
        if self.gate.read_only:
            raise WriteGateError("Session is read-only")
        if payload is not None:
            if not isinstance(payload, Mapping):
                raise TypeError("payload must be a mapping or None")
            payload = dict(payload)
        self.gate.require_write(self.spine_path)
        return self.spine.append(
            kind,
            self.actor,
            subject=subject,
            payload=payload,
            tokens=tokens,
        )

    def replay(self, **filters: Any) -> list[Any]:
        """Read events in file order."""
        return self.spine.replay(**filters)

    def tail(self, limit: int = 50) -> list[Any]:
        """Read the last events."""
        return self.spine.tail(limit)

    def count(self) -> int:
        """Return the number of events."""
        return self.spine.count()

    def close(self, status: str = "ok", error_type: str = "") -> None:
        """Write the session end record and close the session."""
        if self._closed:
            return
        status = _require_text(status, "status")
        if not isinstance(error_type, str):
            raise TypeError("error_type must be a str")
        if not self._entered:
            self._closed = True
            return
        if self._started and not self.gate.read_only:
            self.gate.require_write(self.spine_path)
            payload: dict[str, Any] = {
                "status": status,
                "started_at": self._started_at,
                "ended_at": _isoformat(self._clock()),
                "events": self.spine.count(),
            }
            if error_type:
                payload["error_type"] = error_type
            self.spine.append(
                "session_end",
                self.actor,
                subject=self.session_id,
                payload=payload,
            )
        self._closed = True


def embed(
    scout_ctx: Mapping[str, Any] | None = None,
    **kwargs: Any,
) -> HeadlessSession:
    """Build a headless session from a scout context mapping."""
    if scout_ctx is None:
        values: dict[str, Any] = {}
    elif isinstance(scout_ctx, Mapping):
        values = dict(scout_ctx)
    else:
        raise TypeError("scout_ctx must be a mapping or None")
    values.update(kwargs)
    return HeadlessSession(**values)


__all__ = [
    "HeadlessError",
    "HeadlessSession",
    "embed",
]
