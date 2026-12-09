"""Model catalog for free and paid providers.

The catalog is the API map. It stores the provider, model, tier, limits,
and the name of the environment variable that holds the key. It does not
store secrets.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .atomic import atomic_write_json, read_json

CATALOG_SCHEMA_VERSION = 1
FREE = "free"
PAID = "paid"
TIERS = (FREE, PAID)


class CatalogError(RuntimeError):
    """Raised when the catalog cannot be read or changed."""


class DuplicateModelError(CatalogError):
    """Raised when a model exists and replace is False."""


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


def _normalize_capabilities(values: Any) -> tuple[str, ...]:
    if values is None:
        return ()
    if isinstance(values, str):
        values = values.split(",")
    try:
        iterator = iter(values)
    except TypeError as exc:
        raise TypeError("capabilities must be an iterable of str") from exc
    cleaned: list[str] = []
    for value in iterator:
        if not isinstance(value, str):
            raise TypeError("each capability must be a str")
        item = value.strip().lower()
        if not item:
            continue
        if item not in cleaned:
            cleaned.append(item)
    return tuple(sorted(cleaned))


@dataclass(frozen=True, slots=True)
class ModelSpec:
    """One model in the API map."""

    provider: str
    model: str
    tier: str = FREE
    endpoint: str = ""
    key_env: str = ""
    requests_per_minute: int = 0
    requests_per_day: int = 0
    context_window: int = 0
    capabilities: tuple[str, ...] = ()
    notes: str = ""
    enabled: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "provider",
            _require_text(self.provider, "provider").lower(),
        )
        object.__setattr__(self, "model", _require_text(self.model, "model"))
        tier = _require_text(self.tier, "tier").lower()
        if tier not in TIERS:
            raise ValueError(f"tier must be one of {', '.join(TIERS)}")
        object.__setattr__(self, "tier", tier)
        if not isinstance(self.endpoint, str):
            raise TypeError("endpoint must be a str")
        if not isinstance(self.key_env, str):
            raise TypeError("key_env must be a str")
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
            "context_window",
            _require_limit(self.context_window, "context_window"),
        )
        object.__setattr__(
            self,
            "capabilities",
            _normalize_capabilities(self.capabilities),
        )
        if not isinstance(self.notes, str):
            raise TypeError("notes must be a str")
        if not isinstance(self.enabled, bool):
            raise TypeError("enabled must be a bool")

    @property
    def id(self) -> str:
        """Return the stable provider and model key."""
        return f"{self.provider}/{self.model}"

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the model."""
        return {
            "provider": self.provider,
            "model": self.model,
            "tier": self.tier,
            "endpoint": self.endpoint,
            "key_env": self.key_env,
            "requests_per_minute": self.requests_per_minute,
            "requests_per_day": self.requests_per_day,
            "context_window": self.context_window,
            "capabilities": list(self.capabilities),
            "notes": self.notes,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ModelSpec":
        """Build a model from a JSON object."""
        if not isinstance(payload, dict):
            raise TypeError("model must be a dict")
        capabilities = payload.get("capabilities", [])
        if not isinstance(capabilities, (list, tuple)):
            raise TypeError("capabilities must be a list")
        return cls(
            provider=payload["provider"],
            model=payload["model"],
            tier=payload.get("tier", FREE),
            endpoint=payload.get("endpoint", ""),
            key_env=payload.get("key_env", ""),
            requests_per_minute=payload.get("requests_per_minute", 0),
            requests_per_day=payload.get("requests_per_day", 0),
            context_window=payload.get("context_window", 0),
            capabilities=tuple(capabilities),
            notes=payload.get("notes", ""),
            enabled=payload.get("enabled", True),
        )


class ProviderCatalog:
    """In-memory API map with optional JSON persistence."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self._specs: dict[str, ModelSpec] = {}
        if self.path is not None and self.path.exists():
            self.load()

    def add(self, spec: ModelSpec, *, replace: bool = False) -> ModelSpec:
        """Add one model, or replace it when ``replace`` is True."""
        if not isinstance(spec, ModelSpec):
            raise TypeError("spec must be a ModelSpec")
        if spec.id in self._specs and not replace:
            raise DuplicateModelError(f"Model already exists: {spec.id}")
        self._specs[spec.id] = spec
        return spec

    def get(self, provider: str, model: str) -> ModelSpec | None:
        """Read one model by provider and model name."""
        provider = _require_text(provider, "provider").lower()
        model = _require_text(model, "model")
        return self._specs.get(f"{provider}/{model}")

    def require(self, provider: str, model: str) -> ModelSpec:
        """Read one model, or raise when it is missing."""
        spec = self.get(provider, model)
        if spec is None:
            raise CatalogError(f"Unknown model: {provider}/{model}")
        return spec

    def list(
        self,
        *,
        provider: str | None = None,
        tier: str | None = None,
        capability: str | None = None,
        enabled: bool | None = None,
    ) -> list[ModelSpec]:
        """Return models in provider and model order."""
        if provider is not None:
            provider = _require_text(provider, "provider").lower()
        if tier is not None:
            tier = _require_text(tier, "tier").lower()
            if tier not in TIERS:
                raise ValueError(f"tier must be one of {', '.join(TIERS)}")
        if capability is not None:
            capability = _require_text(capability, "capability").lower()
        if enabled is not None and not isinstance(enabled, bool):
            raise TypeError("enabled must be a bool")
        result = []
        for spec in self._specs.values():
            if provider is not None and spec.provider != provider:
                continue
            if tier is not None and spec.tier != tier:
                continue
            if capability is not None and capability not in spec.capabilities:
                continue
            if enabled is not None and spec.enabled != enabled:
                continue
            result.append(spec)
        return sorted(result, key=lambda spec: (spec.provider, spec.model))

    def remove(self, provider: str, model: str) -> bool:
        """Remove one model. Return True when it existed."""
        provider = _require_text(provider, "provider").lower()
        model = _require_text(model, "model")
        return self._specs.pop(f"{provider}/{model}", None) is not None

    def count(self) -> int:
        """Return the number of models."""
        return len(self._specs)

    def merge(
        self,
        specs: Iterable[ModelSpec],
        *,
        replace: bool = False,
    ) -> int:
        """Merge models. Return the number added or updated."""
        changed = 0
        for spec in specs:
            if not isinstance(spec, ModelSpec):
                raise TypeError("each spec must be a ModelSpec")
            if spec.id in self._specs and not replace:
                continue
            self._specs[spec.id] = spec
            changed += 1
        return changed

    def refresh(
        self,
        scout: Callable[[], Iterable[ModelSpec]],
        *,
        replace: bool = False,
    ) -> int:
        """Merge the models that a scout returns."""
        if not callable(scout):
            raise TypeError("scout must be callable")
        return self.merge(scout(), replace=replace)

    def validate(
        self,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """Return key binding status without reading secret values."""
        if environ is not None and not isinstance(environ, Mapping):
            raise TypeError("environ must be a mapping or None")
        env = os.environ if environ is None else environ
        result = []
        for spec in self.list():
            if not spec.key_env:
                status = "NOT_REQUIRED"
            elif env.get(spec.key_env):
                status = "BOUND"
            else:
                status = "UNBOUND"
            result.append(
                {
                    "id": spec.id,
                    "provider": spec.provider,
                    "model": spec.model,
                    "tier": spec.tier,
                    "enabled": spec.enabled,
                    "key_env": spec.key_env,
                    "status": status,
                }
            )
        return result

    def unbound(
        self,
        *,
        environ: Mapping[str, str] | None = None,
    ) -> list[str]:
        """Return model ids with a missing key binding."""
        return [
            item["id"]
            for item in self.validate(environ=environ)
            if item["status"] == "UNBOUND"
        ]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the catalog."""
        return {
            "schema_version": CATALOG_SCHEMA_VERSION,
            "models": [spec.to_dict() for spec in self.list()],
        }

    def save(self, path: str | Path | None = None) -> Path:
        """Write the catalog with an atomic replace."""
        target = Path(path) if path is not None else self.path
        if target is None:
            raise CatalogError("No catalog path is set")
        return atomic_write_json(target, self.to_dict())

    def load(self, path: str | Path | None = None) -> int:
        """Read a catalog file and replace the current map."""
        target = Path(path) if path is not None else self.path
        if target is None:
            raise CatalogError("No catalog path is set")
        try:
            payload = read_json(target)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise CatalogError(f"Catalog is not valid JSON: {target}") from exc
        if not isinstance(payload, dict):
            raise CatalogError("Catalog must be a JSON object")
        if payload.get("schema_version") != CATALOG_SCHEMA_VERSION:
            raise CatalogError("Catalog has an unsupported schema_version")
        items = payload.get("models")
        if not isinstance(items, list):
            raise CatalogError("Catalog has no model list")
        specs: dict[str, ModelSpec] = {}
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise CatalogError(f"Model {index} is not a JSON object")
            try:
                spec = ModelSpec.from_dict(item)
            except (KeyError, TypeError, ValueError) as exc:
                raise CatalogError(f"Model {index} is invalid") from exc
            specs[spec.id] = spec
        self._specs = specs
        return len(specs)


__all__ = [
    "CATALOG_SCHEMA_VERSION",
    "CatalogError",
    "DuplicateModelError",
    "FREE",
    "ModelSpec",
    "PAID",
    "ProviderCatalog",
    "TIERS",
]
