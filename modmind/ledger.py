"""Governance ledger with atomic replacement.

The ledger is one JSON document. Each append reads the document, adds one
record, and writes the whole document through :func:`modmind.atomic.atomic_write_json`.
This keeps every read consistent, even after a crash.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .atomic import atomic_write_json, read_json

DEFAULT_LEDGER_PATH = "data/logs/governance_ledger.json"
SCHEMA_VERSION = 1


class LedgerError(RuntimeError):
    """Raised when the ledger cannot be read or written safely."""


class GovernanceLedger:
    """An ordered, append-only list of governance records."""

    def __init__(self, path: str | Path = DEFAULT_LEDGER_PATH) -> None:
        self.path = Path(path)

    def entries(self) -> list[dict[str, Any]]:
        """Return all records, oldest first.

        A missing ledger is an empty ledger. A corrupt ledger raises
        :class:`LedgerError` so that no record is lost by an overwrite.
        """
        try:
            payload = read_json(self.path)
        except FileNotFoundError:
            return []
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise LedgerError(f"Ledger is not valid JSON: {self.path}") from exc
        if not isinstance(payload, dict):
            raise LedgerError("Ledger must be a JSON object")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise LedgerError("Ledger has an unsupported schema_version")
        records = payload.get("entries")
        if not isinstance(records, list):
            raise LedgerError("Ledger has no entry list")
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                raise LedgerError(f"Ledger record {index} is not a JSON object")
        return [dict(record) for record in records]

    def append(self, record: Mapping[str, Any]) -> dict[str, Any]:
        """Append one record and return the stored copy."""
        if not isinstance(record, Mapping):
            raise TypeError("record must be a mapping")
        entry = dict(record)
        event = entry.get("event")
        if not isinstance(event, str) or not event.strip():
            raise ValueError("record needs a non-empty 'event'")
        records = self.entries()
        records.append(entry)
        try:
            atomic_write_json(
                self.path,
                {"schema_version": SCHEMA_VERSION, "entries": records},
            )
        except (OSError, TypeError, ValueError) as exc:
            raise LedgerError(f"Ledger write failed: {self.path}") from exc
        return entry

    def __len__(self) -> int:
        return len(self.entries())
