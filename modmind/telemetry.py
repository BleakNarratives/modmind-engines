"""Model call telemetry and availability reports.

The telemetry records our own calls only. It stores the provider, model,
outcome, latency, retry hint, error type, and time. It does not store a
prompt, an answer, a key, or a user id.

It can show when our calls fail or slow down. It cannot see provider-wide
load. Do not present it as a full provider status feed.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .atomic import atomic_write_json, read_json

TELEMETRY_SCHEMA_VERSION = 1
OUTCOMES = ("success", "failure", "rate_limit", "no_key")


class TelemetryError(RuntimeError):
    """Raised when telemetry cannot be read or changed."""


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


def _require_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    if number < 0:
        raise ValueError(f"{name} must not be negative")
    return number


def _require_int(value: Any, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


def _coerce_attempt(value: Any) -> "Attempt":
    if isinstance(value, Attempt):
        return value
    if isinstance(value, Mapping):
        return Attempt.from_dict(dict(value))
    raise TypeError("record must be an Attempt or a mapping")


@dataclass(frozen=True, slots=True)
class Attempt:
    """One model call result. It holds no prompt and no key."""

    timestamp: str
    provider: str
    model: str
    outcome: str
    latency_seconds: float = 0.0
    retry_after: float = 0.0
    error_type: str = ""

    def __post_init__(self) -> None:
        timestamp = _require_text(self.timestamp, "timestamp")
        _parse_timestamp(timestamp, "timestamp")
        object.__setattr__(self, "timestamp", timestamp)
        object.__setattr__(
            self,
            "provider",
            _require_text(self.provider, "provider").lower(),
        )
        object.__setattr__(self, "model", _require_text(self.model, "model"))
        outcome = _require_text(self.outcome, "outcome").lower()
        if outcome not in OUTCOMES:
            raise ValueError(f"outcome must be one of {', '.join(OUTCOMES)}")
        object.__setattr__(self, "outcome", outcome)
        object.__setattr__(
            self,
            "latency_seconds",
            _require_number(self.latency_seconds, "latency_seconds"),
        )
        object.__setattr__(
            self,
            "retry_after",
            _require_number(self.retry_after, "retry_after"),
        )
        if not isinstance(self.error_type, str):
            raise TypeError("error_type must be a str")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the attempt."""
        return {
            "timestamp": self.timestamp,
            "provider": self.provider,
            "model": self.model,
            "outcome": self.outcome,
            "latency_seconds": self.latency_seconds,
            "retry_after": self.retry_after,
            "error_type": self.error_type,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "Attempt":
        """Build an attempt from a JSON object."""
        if not isinstance(payload, dict):
            raise TypeError("record must be a dict")
        return cls(
            timestamp=payload["timestamp"],
            provider=payload["provider"],
            model=payload["model"],
            outcome=payload["outcome"],
            latency_seconds=payload.get("latency_seconds", 0.0),
            retry_after=payload.get("retry_after", 0.0),
            error_type=payload.get("error_type", ""),
        )


@dataclass(frozen=True, slots=True)
class ModelSummary:
    """Aggregated results for one provider and model."""

    provider: str
    model: str
    attempts: int
    successes: int
    failures: int
    rate_limits: int
    no_key: int
    success_rate: float
    average_latency_seconds: float
    p95_latency_seconds: float
    peak_hour_utc: int
    peak_hour_attempts: int
    last_seen: str

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the summary."""
        return {
            "provider": self.provider,
            "model": self.model,
            "attempts": self.attempts,
            "successes": self.successes,
            "failures": self.failures,
            "rate_limits": self.rate_limits,
            "no_key": self.no_key,
            "success_rate": round(self.success_rate, 4),
            "average_latency_seconds": round(self.average_latency_seconds, 4),
            "p95_latency_seconds": round(self.p95_latency_seconds, 4),
            "peak_hour_utc": self.peak_hour_utc,
            "peak_hour_attempts": self.peak_hour_attempts,
            "last_seen": self.last_seen,
        }


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = math.ceil(len(ordered) * fraction) - 1
    return ordered[max(0, min(index, len(ordered) - 1))]


class Telemetry:
    """In-memory model telemetry with optional JSON persistence."""

    def __init__(
        self,
        records: Iterable[Attempt | Mapping[str, Any]] = (),
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable or None")
        self._clock = clock or _utc_now
        self._records: list[Attempt] = []
        for record in records:
            self._records.append(_coerce_attempt(record))

    def record(
        self,
        provider: str,
        model: str,
        outcome: str,
        *,
        latency_seconds: float = 0.0,
        retry_after: float = 0.0,
        error_type: str = "",
    ) -> Attempt:
        """Record one attempt and return it."""
        attempt = Attempt(
            timestamp=_isoformat(self._clock()),
            provider=provider,
            model=model,
            outcome=outcome,
            latency_seconds=latency_seconds,
            retry_after=retry_after,
            error_type=error_type,
        )
        self._records.append(attempt)
        return attempt

    def attempts(self) -> tuple[Attempt, ...]:
        """Return all attempts in insertion order."""
        return tuple(self._records)

    def count(self) -> int:
        """Return the number of attempts."""
        return len(self._records)

    def __len__(self) -> int:
        return self.count()

    def clear(self) -> None:
        """Remove all attempts."""
        self._records.clear()

    def summaries(self) -> tuple[ModelSummary, ...]:
        """Return one summary per provider and model."""
        groups: dict[tuple[str, str], list[Attempt]] = {}
        for attempt in self._records:
            groups.setdefault((attempt.provider, attempt.model), []).append(attempt)
        result = []
        for (provider, model), items in groups.items():
            attempts = len(items)
            successes = sum(1 for item in items if item.outcome == "success")
            failures = sum(1 for item in items if item.outcome == "failure")
            rate_limits = sum(1 for item in items if item.outcome == "rate_limit")
            no_key = sum(1 for item in items if item.outcome == "no_key")
            latencies = [item.latency_seconds for item in items]
            hours: dict[int, int] = {}
            for item in items:
                hour = _parse_timestamp(item.timestamp).hour
                hours[hour] = hours.get(hour, 0) + 1
            peak_hour, peak_count = max(
                hours.items(),
                key=lambda entry: (entry[1], -entry[0]),
            )
            last_seen = max(
                items,
                key=lambda item: _parse_timestamp(item.timestamp),
            ).timestamp
            result.append(
                ModelSummary(
                    provider=provider,
                    model=model,
                    attempts=attempts,
                    successes=successes,
                    failures=failures,
                    rate_limits=rate_limits,
                    no_key=no_key,
                    success_rate=successes / attempts,
                    average_latency_seconds=sum(latencies) / attempts,
                    p95_latency_seconds=_percentile(latencies, 0.95),
                    peak_hour_utc=peak_hour,
                    peak_hour_attempts=peak_count,
                    last_seen=last_seen,
                )
            )
        result.sort(key=lambda item: (-item.attempts, item.provider, item.model))
        return tuple(result)

    def hourly(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        outcome: str | None = None,
    ) -> dict[int, int]:
        """Return attempt counts by UTC hour."""
        if provider is not None:
            provider = _require_text(provider, "provider").lower()
        if model is not None:
            model = _require_text(model, "model")
        if outcome is not None:
            outcome = _require_text(outcome, "outcome").lower()
            if outcome not in OUTCOMES:
                raise ValueError(f"outcome must be one of {', '.join(OUTCOMES)}")
        counts: dict[int, int] = {}
        for attempt in self._records:
            if provider is not None and attempt.provider != provider:
                continue
            if model is not None and attempt.model != model:
                continue
            if outcome is not None and attempt.outcome != outcome:
                continue
            hour = _parse_timestamp(attempt.timestamp).hour
            counts[hour] = counts.get(hour, 0) + 1
        return {hour: counts[hour] for hour in sorted(counts)}

    def peak_hours(
        self,
        limit: int = 3,
        *,
        provider: str | None = None,
        model: str | None = None,
        outcome: str | None = None,
    ) -> tuple[tuple[int, int], ...]:
        """Return the busiest UTC hours, highest count first."""
        limit = _require_int(limit, "limit", 1)
        counts = self.hourly(provider=provider, model=model, outcome=outcome)
        ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        return tuple(ordered[:limit])

    def report(self) -> dict[str, Any]:
        """Return a JSON-safe availability report."""
        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "generated_at": _isoformat(self._clock()),
            "records": self.count(),
            "models": [summary.to_dict() for summary in self.summaries()],
            "peak_hours_utc": [
                {"hour": hour, "attempts": attempts}
                for hour, attempts in self.peak_hours()
            ],
        }

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the telemetry."""
        return {
            "schema_version": TELEMETRY_SCHEMA_VERSION,
            "records": [attempt.to_dict() for attempt in self._records],
        }

    def save(self, path: str | Path) -> Path:
        """Write telemetry with an atomic replace."""
        return atomic_write_json(path, self.to_dict())

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> "Telemetry":
        """Read a telemetry file."""
        target = Path(path)
        try:
            payload = read_json(target)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise TelemetryError(f"Telemetry is not valid JSON: {target}") from exc
        if not isinstance(payload, dict):
            raise TelemetryError("Telemetry must be a JSON object")
        if payload.get("schema_version") != TELEMETRY_SCHEMA_VERSION:
            raise TelemetryError("Telemetry has an unsupported schema_version")
        items = payload.get("records")
        if not isinstance(items, list):
            raise TelemetryError("Telemetry has no record list")
        records = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise TelemetryError(f"Record {index} is not a JSON object")
            try:
                records.append(Attempt.from_dict(item))
            except (KeyError, TypeError, ValueError) as exc:
                raise TelemetryError(f"Record {index} is invalid") from exc
        return cls(records, clock=clock)


__all__ = [
    "Attempt",
    "ModelSummary",
    "OUTCOMES",
    "TELEMETRY_SCHEMA_VERSION",
    "Telemetry",
    "TelemetryError",
]
