"""Deterministic fiber chain for forensic correlation.

This module replaces the external DataLoom and DataFiber imports with a
small standard library implementation. The chain is a SHA-256 hash of the
seed and every fiber in order. The same fibers always give the same hash.

Only the Python standard library is used.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .atomic import atomic_write_json, read_json

GENESIS_SEED = "modmind-genesis"
SCHEMA_VERSION = 1
_DIGEST_SEPARATOR = "\x1f"


class LoomError(ValueError):
    """Raised when a loom snapshot cannot be read."""


class LoomIntegrityError(LoomError):
    """Raised when a loom snapshot does not match its hash chain."""


@dataclass(frozen=True, slots=True)
class DataFiber:
    """One forensic event in a loom."""

    data: str
    source: str = "modmind"

    def __post_init__(self) -> None:
        if not isinstance(self.data, str):
            raise TypeError("data must be a str")
        if not isinstance(self.source, str):
            raise TypeError("source must be a str")
        if not self.source:
            raise ValueError("source must not be empty")

    @property
    def digest(self) -> str:
        """Return the SHA-256 digest of the source and the data."""
        payload = f"{self.source}{_DIGEST_SEPARATOR}{self.data}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, str]:
        """Return a JSON-safe view of the fiber."""
        return {"data": self.data, "source": self.source, "digest": self.digest}


class Loom:
    """An ordered chain of fibers with a rolling collective hash."""

    def __init__(self, seed: str = GENESIS_SEED) -> None:
        if not isinstance(seed, str):
            raise TypeError("seed must be a str")
        if not seed:
            raise ValueError("seed must not be empty")
        self._seed = seed
        self._fibers: list[DataFiber] = []
        self._head = self._genesis_hash()

    def _genesis_hash(self) -> str:
        return hashlib.sha256(f"{self._seed}|genesis".encode("utf-8")).hexdigest()

    @property
    def seed(self) -> str:
        """Return the loom seed."""
        return self._seed

    @property
    def collective_hash(self) -> str:
        """Return the hash of the whole chain."""
        return self._head

    @property
    def fibers(self) -> tuple[DataFiber, ...]:
        """Return the fibers in insertion order."""
        return tuple(self._fibers)

    def __len__(self) -> int:
        return len(self._fibers)

    def add_fiber(self, fiber: DataFiber) -> str:
        """Append one fiber and return the new collective hash."""
        if not isinstance(fiber, DataFiber):
            raise TypeError("fiber must be a DataFiber")
        entry = hashlib.sha256(f"{self._head}|{fiber.digest}".encode("utf-8")).hexdigest()
        self._fibers.append(fiber)
        self._head = entry
        return self._head

    def verify(self) -> bool:
        """Rebuild the chain and compare it with the current head."""
        head = self._genesis_hash()
        for fiber in self._fibers:
            head = hashlib.sha256(f"{head}|{fiber.digest}".encode("utf-8")).hexdigest()
        return head == self._head

    def snapshot(self) -> dict[str, Any]:
        """Return a JSON-safe view of the whole loom."""
        return {
            "schema_version": SCHEMA_VERSION,
            "seed": self._seed,
            "head": self._head,
            "fibers": [fiber.to_dict() for fiber in self._fibers],
        }

    def save(self, path: str | Path) -> Path:
        """Write the snapshot atomically and return the path."""
        return atomic_write_json(path, self.snapshot())

    @classmethod
    def load(cls, path: str | Path) -> "Loom":
        """Load a snapshot and verify its hash chain."""
        try:
            payload = read_json(path)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise LoomError(f"Loom snapshot is not valid JSON: {path}") from exc
        if not isinstance(payload, dict):
            raise LoomError("Loom snapshot must be a JSON object")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise LoomError("Loom snapshot has an unsupported schema_version")
        seed = payload.get("seed")
        if not isinstance(seed, str) or not seed:
            raise LoomError("Loom snapshot has an invalid seed")
        entries = payload.get("fibers")
        if not isinstance(entries, list):
            raise LoomError("Loom snapshot has no fiber list")
        loom = cls(seed)
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise LoomError(f"Fiber {index} is not a JSON object")
            try:
                fiber = DataFiber(entry["data"], entry["source"])
            except (KeyError, TypeError, ValueError) as exc:
                raise LoomError(f"Fiber {index} is invalid") from exc
            if "digest" in entry and entry["digest"] != fiber.digest:
                raise LoomIntegrityError(f"Fiber {index} digest does not match its data")
            loom.add_fiber(fiber)
        if payload.get("head") != loom.collective_hash:
            raise LoomIntegrityError("Loom head does not match the fiber chain")
        return loom


# Compatibility name used by the staged adapter.
DataLoom = Loom
