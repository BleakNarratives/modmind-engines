"""Read-only path gate and crisis lock for field use.

The gate is a policy object. It does not write files. It decides whether a
path is inside a read root or a write root. A crisis lock file makes every
write path read-only while reads remain available.

Only the Python standard library is used.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Iterable

from .atomic import atomic_write_text

DEFAULT_CRISIS_LOCK = "CRISIS.lock"


class WriteGateError(RuntimeError):
    """Raised when a path is not allowed by the gate."""


def _require_path(value: Any, name: str) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise TypeError(f"{name} must be a path")
    return Path(value)


def _resolve_roots(roots: Any, name: str) -> tuple[Path, ...]:
    if roots is None:
        return ()
    if isinstance(roots, (str, os.PathLike)):
        roots = (roots,)
    try:
        iterator = iter(roots)
    except TypeError as exc:
        raise TypeError(f"{name} must be an iterable of paths") from exc
    result: list[Path] = []
    for value in iterator:
        resolved = _require_path(value, name).resolve()
        if resolved not in result:
            result.append(resolved)
    return tuple(result)


class CrisisLock:
    """A single flag file that puts the system in read-only mode."""

    def __init__(self, path: str | os.PathLike[str] = DEFAULT_CRISIS_LOCK) -> None:
        self.path = _require_path(path, "path").resolve()

    @property
    def active(self) -> bool:
        """Return True when the lock file exists."""
        return self.path.exists()

    def engage(self) -> Path:
        """Create the lock file."""
        return atomic_write_text(self.path, "crisis\n")

    def release(self) -> Path:
        """Remove the lock file. A missing lock is not an error."""
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        return self.path

    def status(self) -> dict[str, Any]:
        """Return a JSON-safe view of the lock."""
        return {"path": str(self.path), "active": self.active}


class WriteGate:
    """Decide which paths may be read or written.

    An empty ``write_roots`` tuple denies every write. An empty
    ``read_roots`` tuple allows reads anywhere. This keeps the safe default
    for writes and stays useful for read-only scouts.
    """

    def __init__(
        self,
        *,
        write_roots: Iterable[str | os.PathLike[str]] = (),
        read_roots: Iterable[str | os.PathLike[str]] = (),
        crisis_lock: CrisisLock | str | os.PathLike[str] | None = None,
        dry_run: bool = False,
    ) -> None:
        self.write_roots = _resolve_roots(write_roots, "write_roots")
        self.read_roots = _resolve_roots(read_roots, "read_roots")
        if crisis_lock is not None and not isinstance(crisis_lock, CrisisLock):
            crisis_lock = CrisisLock(crisis_lock)
        if not isinstance(dry_run, bool):
            raise TypeError("dry_run must be a bool")
        self.crisis = crisis_lock
        self.dry_run = dry_run

    @property
    def crisis_active(self) -> bool:
        """Return True when the crisis lock exists."""
        return self.crisis is not None and self.crisis.active

    @property
    def read_only(self) -> bool:
        """Return True when writes are blocked."""
        return self.dry_run or self.crisis_active

    def _target(self, path: str | os.PathLike[str]) -> Path:
        return _require_path(path, "path").resolve()

    @staticmethod
    def _within(target: Path, roots: tuple[Path, ...]) -> bool:
        return any(target == root or root in target.parents for root in roots)

    def can_read(self, path: str | os.PathLike[str]) -> bool:
        """Return True when a read is allowed."""
        target = self._target(path)
        if not self.read_roots:
            return True
        return self._within(target, self.read_roots)

    def can_write(self, path: str | os.PathLike[str]) -> bool:
        """Return True when a write is allowed."""
        target = self._target(path)
        if self.read_only:
            return False
        return self._within(target, self.write_roots)

    def require_read(self, path: str | os.PathLike[str]) -> Path:
        """Return the resolved path, or raise when a read is denied."""
        target = self._target(path)
        if self.read_roots and not self._within(target, self.read_roots):
            raise WriteGateError(f"Read denied: {target}")
        return target

    def require_write(self, path: str | os.PathLike[str]) -> Path:
        """Return the resolved path, or raise when a write is denied."""
        target = self._target(path)
        if self.crisis_active:
            raise WriteGateError("Crisis mode is active")
        if self.dry_run:
            raise WriteGateError("Write gate is in dry-run mode")
        if not self.write_roots:
            raise WriteGateError("No write roots are configured")
        if not self._within(target, self.write_roots):
            raise WriteGateError(f"Write denied: {target}")
        return target

    def status(self) -> dict[str, Any]:
        """Return a JSON-safe view of the gate."""
        return {
            "crisis_active": self.crisis_active,
            "dry_run": self.dry_run,
            "read_only": self.read_only,
            "write_roots": [str(path) for path in self.write_roots],
            "read_roots": [str(path) for path in self.read_roots],
        }


__all__ = [
    "DEFAULT_CRISIS_LOCK",
    "CrisisLock",
    "WriteGate",
    "WriteGateError",
]
