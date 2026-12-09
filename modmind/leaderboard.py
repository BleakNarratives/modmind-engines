"""Curated model leaderboard snapshot.

The leaderboard is a local, versioned snapshot of model scores. It does not
call the network. A scout callable supplies fresh entries. Every entry names
its source and measurement time, so a selection can explain its evidence.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from .atomic import atomic_write_json, read_json

LEADERBOARD_SCHEMA_VERSION = 1


class LeaderboardError(RuntimeError):
    """Raised when a leaderboard cannot be read or changed."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat(moment: datetime) -> str:
    if not isinstance(moment, datetime):
        raise TypeError("clock must return a datetime")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _parse_timestamp(value: str, name: str = "timestamp") -> datetime:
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


def _require_score(value: Any, name: str = "score") -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if number < 0 or number > 100:
        raise ValueError(f"{name} must be between 0 and 100")
    return number


def _require_int(value: Any, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _coerce_entry(value: Any) -> "LeaderboardEntry":
    if isinstance(value, LeaderboardEntry):
        return value
    if isinstance(value, Mapping):
        return LeaderboardEntry.from_dict(dict(value))
    raise TypeError("entry must be a LeaderboardEntry or a mapping")


@dataclass(frozen=True, slots=True)
class LeaderboardEntry:
    """One measured score for one model and metric.

    ``model`` uses the same ``provider/model`` key as :class:`ModelSpec`.
    ``score`` is 0 to 100, and a higher value is better. There is one entry
    per model and metric in a snapshot. The scout or caller merges sources.
    """

    model: str
    metric: str
    score: float
    source: str
    measured_at: str
    rank: int = 0
    sample_size: int = 0
    notes: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "model", _require_text(self.model, "model"))
        object.__setattr__(
            self,
            "metric",
            _require_text(self.metric, "metric").lower(),
        )
        object.__setattr__(self, "score", _require_score(self.score))
        object.__setattr__(self, "source", _require_text(self.source, "source"))
        measured_at = _require_text(self.measured_at, "measured_at")
        _parse_timestamp(measured_at, "measured_at")
        object.__setattr__(self, "measured_at", measured_at)
        object.__setattr__(self, "rank", _require_int(self.rank, "rank"))
        object.__setattr__(
            self,
            "sample_size",
            _require_int(self.sample_size, "sample_size"),
        )
        if not isinstance(self.notes, str):
            raise TypeError("notes must be a str")

    @property
    def key(self) -> tuple[str, str]:
        """Return the model and metric key."""
        return (self.model, self.metric)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the entry."""
        return {
            "model": self.model,
            "metric": self.metric,
            "score": self.score,
            "source": self.source,
            "measured_at": self.measured_at,
            "rank": self.rank,
            "sample_size": self.sample_size,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "LeaderboardEntry":
        """Build an entry from a JSON object."""
        if not isinstance(payload, dict):
            raise TypeError("entry must be a dict")
        return cls(
            model=payload["model"],
            metric=payload["metric"],
            score=payload["score"],
            source=payload["source"],
            measured_at=payload["measured_at"],
            rank=payload.get("rank", 0),
            sample_size=payload.get("sample_size", 0),
            notes=payload.get("notes", ""),
        )


class Leaderboard:
    """In-memory leaderboard snapshot with optional JSON persistence."""

    def __init__(
        self,
        entries: Iterable[LeaderboardEntry | Mapping[str, Any]] = (),
        *,
        fetched_at: str = "",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable or None")
        self._clock = clock or _utc_now
        self._entries: dict[tuple[str, str], LeaderboardEntry] = {}
        for entry in entries:
            self.add(entry)
        if fetched_at:
            fetched_at = _require_text(fetched_at, "fetched_at")
            _parse_timestamp(fetched_at, "fetched_at")
        else:
            fetched_at = _isoformat(self._clock())
        self.fetched_at = fetched_at

    def add(self, entry: LeaderboardEntry | Mapping[str, Any]) -> LeaderboardEntry:
        """Add one entry. Reject an entry older than the stored one."""
        item = _coerce_entry(entry)
        existing = self._entries.get(item.key)
        if existing is not None:
            old_time = _parse_timestamp(existing.measured_at)
            new_time = _parse_timestamp(item.measured_at)
            if new_time < old_time:
                raise LeaderboardError(
                    f"Entry is older than the stored entry: {item.key}"
                )
        self._entries[item.key] = item
        return item

    def entry(self, model: str, metric: str) -> LeaderboardEntry | None:
        """Return one entry by model and metric."""
        model = _require_text(model, "model")
        metric = _require_text(metric, "metric").lower()
        return self._entries.get((model, metric))

    def score(self, model: str, metric: str) -> float | None:
        """Return one score, or None when there is no entry."""
        item = self.entry(model, metric)
        return None if item is None else item.score

    def entries(
        self,
        *,
        model: str | None = None,
        metric: str | None = None,
        source: str | None = None,
    ) -> tuple[LeaderboardEntry, ...]:
        """Return entries in metric, score, and model order."""
        if model is not None:
            model = _require_text(model, "model")
        if metric is not None:
            metric = _require_text(metric, "metric").lower()
        if source is not None:
            source = _require_text(source, "source")
        result = []
        for item in self._entries.values():
            if model is not None and item.model != model:
                continue
            if metric is not None and item.metric != metric:
                continue
            if source is not None and item.source != source:
                continue
            result.append(item)
        result.sort(key=lambda item: (item.metric, -item.score, item.model))
        return tuple(result)

    def best(
        self,
        metric: str,
        *,
        limit: int | None = None,
        min_score: float = 0.0,
    ) -> tuple[LeaderboardEntry, ...]:
        """Return entries for one metric, best first."""
        metric = _require_text(metric, "metric").lower()
        threshold = _require_score(min_score, "min_score")
        if limit is not None:
            limit = _require_int(limit, "limit", 1)
        result = [
            item
            for item in self._entries.values()
            if item.metric == metric and item.score >= threshold
        ]
        result.sort(key=lambda item: (-item.score, item.model))
        if limit is not None:
            result = result[:limit]
        return tuple(result)

    def rank(self, model: str, metric: str) -> int | None:
        """Return the 1-based rank for one model and metric."""
        item = self.entry(model, metric)
        if item is None:
            return None
        for index, candidate in enumerate(self.best(metric), 1):
            if candidate.model == item.model:
                return index

    def count(self) -> int:
        """Return the number of entries."""
        return len(self._entries)

    def __len__(self) -> int:
        return self.count()

    def age_seconds(self, *, now: datetime | None = None) -> float:
        """Return the age of the snapshot in seconds."""
        moment = now if now is not None else self._clock()
        if not isinstance(moment, datetime):
            raise TypeError("now must be a datetime")
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        fetched = _parse_timestamp(self.fetched_at, "fetched_at")
        delta = moment.astimezone(timezone.utc) - fetched.astimezone(timezone.utc)
        return max(0.0, delta.total_seconds())

    def is_stale(
        self,
        max_age_seconds: float,
        *,
        now: datetime | None = None,
    ) -> bool:
        """Return True when the snapshot is older than the limit."""
        if isinstance(max_age_seconds, bool) or not isinstance(
            max_age_seconds,
            (int, float),
        ):
            raise TypeError("max_age_seconds must be a number")
        if max_age_seconds < 0:
            raise ValueError("max_age_seconds must not be negative")
        return self.age_seconds(now=now) > float(max_age_seconds)

    def refresh(
        self,
        scout: Callable[[], Iterable[LeaderboardEntry | Mapping[str, Any]]],
        *,
        now: datetime | None = None,
    ) -> int:
        """Replace the snapshot with the entries a scout returns."""
        if not callable(scout):
            raise TypeError("scout must be callable")
        raw = scout()
        if raw is None:
            raise TypeError("scout must return an iterable")
        try:
            items = list(raw)
        except TypeError as exc:
            raise TypeError("scout must return an iterable") from exc
        new = Leaderboard(
            items,
            clock=lambda: now if now is not None else self._clock(),
        )
        self._entries = new._entries
        self.fetched_at = new.fetched_at
        return len(self._entries)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the snapshot."""
        return {
            "schema_version": LEADERBOARD_SCHEMA_VERSION,
            "fetched_at": self.fetched_at,
            "entries": [item.to_dict() for item in self.entries()],
        }

    def save(self, path: str | Path) -> Path:
        """Write the snapshot with an atomic replace."""
        return atomic_write_json(path, self.to_dict())

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> "Leaderboard":
        """Read a snapshot file."""
        target = Path(path)
        try:
            payload = read_json(target)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise LeaderboardError(
                f"Leaderboard is not valid JSON: {target}"
            ) from exc
        if not isinstance(payload, dict):
            raise LeaderboardError("Leaderboard must be a JSON object")
        if payload.get("schema_version") != LEADERBOARD_SCHEMA_VERSION:
            raise LeaderboardError("Leaderboard has an unsupported schema_version")
        fetched_at = payload.get("fetched_at")
        if not isinstance(fetched_at, str) or not fetched_at.strip():
            raise LeaderboardError("Leaderboard has no fetched_at")
        items = payload.get("entries")
        if not isinstance(items, list):
            raise LeaderboardError("Leaderboard has no entry list")
        entries = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise LeaderboardError(f"Entry {index} is not a JSON object")
            try:
                entries.append(LeaderboardEntry.from_dict(item))
            except (KeyError, TypeError, ValueError) as exc:
                raise LeaderboardError(f"Entry {index} is invalid") from exc
        return cls(entries, fetched_at=fetched_at, clock=clock)


__all__ = [
    "LEADERBOARD_SCHEMA_VERSION",
    "Leaderboard",
    "LeaderboardEntry",
    "LeaderboardError",
]
