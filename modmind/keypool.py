"""In-memory API key pool with rotation and rate-limit cooldowns.

Secrets stay in memory. The pool never writes a secret to disk. Load keys
from environment variables or from the Vault concierge valet layer.

Only the Python standard library is used.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

MINUTE_SECONDS = 60.0
DAY_SECONDS = 86400.0


class KeyPoolError(RuntimeError):
    """Raised when a key cannot be added or used."""


class NoKeyAvailable(KeyPoolError):
    """Raised when no key can serve a request now."""


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must not be empty")
    return cleaned


def _require_limit(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    if value < 0:
        raise ValueError(f"{name} must not be negative")
    return value


def _require_time(value: Any, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number or None")
    if value < 0:
        raise ValueError(f"{name} must not be negative")
    return float(value)


@dataclass(slots=True)
class Key:
    """One API key. The secret is hidden from repr and snapshots."""

    key_id: str
    provider: str
    secret: str = field(repr=False)
    label: str = ""
    enabled: bool = True
    requests_per_minute: int = 0
    requests_per_day: int = 0
    minute_start: float | None = None
    minute_count: int = 0
    day_start: float | None = None
    day_count: int = 0
    cooldown_until: float = 0.0
    failures: int = 0
    last_used_at: float = 0.0
    total_requests: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "key_id",
            _require_text(self.key_id, "key_id"),
        )
        object.__setattr__(
            self,
            "provider",
            _require_text(self.provider, "provider").lower(),
        )
        if not isinstance(self.secret, str):
            raise TypeError("secret must be a str")
        if not self.secret:
            raise ValueError("secret must not be empty")
        if not isinstance(self.label, str):
            raise TypeError("label must be a str")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a bool")
        object.__setattr__(
            self,
            "requests_per_minute",
            _require_limit(self.requests_per_minute, "requests_per_minute"),
        )
        object.__setattr__(
            self,
            "requests_per_day",
            _require_limit(self.requests_per_day, "requests_per_day"),
        )
        object.__setattr__(
            self,
            "minute_start",
            _require_time(self.minute_start, "minute_start"),
        )
        object.__setattr__(
            self,
            "minute_count",
            _require_limit(self.minute_count, "minute_count"),
        )
        object.__setattr__(
            self,
            "day_start",
            _require_time(self.day_start, "day_start"),
        )
        object.__setattr__(
            self,
            "day_count",
            _require_limit(self.day_count, "day_count"),
        )
        object.__setattr__(
            self,
            "cooldown_until",
            _require_time(self.cooldown_until, "cooldown_until") or 0.0,
        )
        object.__setattr__(
            self,
            "failures",
            _require_limit(self.failures, "failures"),
        )
        object.__setattr__(
            self,
            "last_used_at",
            _require_time(self.last_used_at, "last_used_at") or 0.0,
        )
        object.__setattr__(
            self,
            "total_requests",
            _require_limit(self.total_requests, "total_requests"),
        )

    def to_snapshot(self) -> dict[str, Any]:
        """Return a JSON-safe view without the secret."""
        return {
            "key_id": self.key_id,
            "provider": self.provider,
            "label": self.label,
            "enabled": self.enabled,
            "requests_per_minute": self.requests_per_minute,
            "requests_per_day": self.requests_per_day,
            "minute_count": self.minute_count,
            "day_count": self.day_count,
            "cooldown_until": self.cooldown_until,
            "failures": self.failures,
            "last_used_at": self.last_used_at,
            "total_requests": self.total_requests,
        }


class KeyPool:
    """Rotate keys and track their rate-limit windows."""

    def __init__(self, *, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.monotonic
        self._keys: dict[str, Key] = {}

    def add(
        self,
        key_id: str,
        provider: str,
        secret: str,
        *,
        label: str = "",
        requests_per_minute: int = 0,
        requests_per_day: int = 0,
        enabled: bool = True,
    ) -> Key:
        """Add one key. The secret stays in memory."""
        key_id = _require_text(key_id, "key_id")
        if key_id in self._keys:
            raise KeyPoolError(f"Key already exists: {key_id}")
        key = Key(
            key_id=key_id,
            provider=provider,
            secret=secret,
            label=label,
            requests_per_minute=requests_per_minute,
            requests_per_day=requests_per_day,
            enabled=enabled,
        )
        self._keys[key.key_id] = key
        return key

    def add_from_env(
        self,
        key_id: str,
        provider: str,
        env_name: str,
        *,
        environ: Mapping[str, str] | None = None,
        **kwargs: Any,
    ) -> Key:
        """Add one key from an environment variable."""
        env_name = _require_text(env_name, "env_name")
        env = os.environ if environ is None else environ
        if env_name not in env:
            raise KeyPoolError(f"Environment variable is not set: {env_name}")
        secret = env[env_name]
        if not secret:
            raise KeyPoolError(f"Environment variable is empty: {env_name}")
        return self.add(key_id, provider, secret, **kwargs)

    def remove(self, key_id: str) -> bool:
        """Remove one key. Return True when it existed."""
        key_id = _require_text(key_id, "key_id")
        return self._keys.pop(key_id, None) is not None

    def get(self, key_id: str) -> Key | None:
        """Read one key by id."""
        key_id = _require_text(key_id, "key_id")
        return self._keys.get(key_id)

    def keys(self, *, provider: str | None = None) -> list[Key]:
        """Return keys in id order."""
        if provider is not None:
            provider = _require_text(provider, "provider").lower()
        result = [
            key
            for key in self._keys.values()
            if provider is None or key.provider == provider
        ]
        return sorted(result, key=lambda key: key.key_id)

    def available(self, *, provider: str | None = None) -> list[Key]:
        """Return keys that can serve a request now."""
        now = self._clock()
        result = []
        for key in self.keys(provider=provider):
            self._refresh(key, now)
            if (
                key.enabled
                and key.cooldown_until <= now
                and self._under_limits(key)
            ):
                result.append(key)
        return sorted(result, key=lambda key: (key.last_used_at, key.key_id))

    def acquire(self, *, provider: str | None = None) -> Key:
        """Take the least recently used key and count the request."""
        candidates = self.available(provider=provider)
        if not candidates:
            label = provider or "any provider"
            raise NoKeyAvailable(f"No key is available for {label}")
        key = candidates[0]
        now = self._clock()
        self._refresh(key, now)
        key.minute_count += 1
        key.day_count += 1
        key.total_requests += 1
        key.last_used_at = now
        return key

    def record_success(self, key_id: str) -> None:
        """Clear failures and cooldown after a good call."""
        key = self._require(key_id)
        key.failures = 0
        key.cooldown_until = 0.0

    def record_rate_limit(
        self,
        key_id: str,
        retry_after: float = 60.0,
    ) -> None:
        """Cool a key after a 429 response."""
        key = self._require(key_id)
        retry_after = self._require_delay(retry_after, "retry_after")
        key.failures += 1
        key.cooldown_until = self._clock() + retry_after

    def record_failure(self, key_id: str, cooldown: float = 5.0) -> None:
        """Cool a key after a failed call."""
        key = self._require(key_id)
        cooldown = self._require_delay(cooldown, "cooldown")
        key.failures += 1
        key.cooldown_until = self._clock() + cooldown

    def snapshot(self) -> list[dict[str, Any]]:
        """Return key state without secrets."""
        now = self._clock()
        result = []
        for key in self.keys():
            self._refresh(key, now)
            result.append(key.to_snapshot())
        return result

    def _require(self, key_id: str) -> Key:
        key_id = _require_text(key_id, "key_id")
        key = self._keys.get(key_id)
        if key is None:
            raise KeyPoolError(f"Unknown key: {key_id}")
        return key

    def _require_delay(self, value: Any, name: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{name} must be a number")
        if value < 0:
            raise ValueError(f"{name} must not be negative")
        return float(value)

    def _refresh(self, key: Key, now: float) -> None:
        if key.minute_start is None or now - key.minute_start >= MINUTE_SECONDS:
            key.minute_start = now
            key.minute_count = 0
        if key.day_start is None or now - key.day_start >= DAY_SECONDS:
            key.day_start = now
            key.day_count = 0

    def _under_limits(self, key: Key) -> bool:
        if (
            key.requests_per_minute
            and key.minute_count >= key.requests_per_minute
        ):
            return False
        if key.requests_per_day and key.day_count >= key.requests_per_day:
            return False
        return True


__all__ = [
    "DAY_SECONDS",
    "Key",
    "KeyPool",
    "KeyPoolError",
    "MINUTE_SECONDS",
    "NoKeyAvailable",
]
