"""SQLite registry for workflows, transformations, prompts, katas, and pipelines.

The registry is a local index. It stores text and tags, and it returns
entries by name, kind, tag, or substring. It does not run a workflow.

Only the Python standard library is used. Each call opens one SQLite
connection. Use a file path for persistence. The ``:memory:`` path does not
persist between calls.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .atomic import atomic_write_json, read_json

DEFAULT_REGISTRY_PATH = "data/registry/registry.db"
SCHEMA_VERSION = 1

WORKFLOW = "workflow"
TRANSFORMATION = "transformation"
PROMPT = "prompt"
KATA = "kata"
PIPELINE = "pipeline"
KINDS = (WORKFLOW, TRANSFORMATION, PROMPT, KATA, PIPELINE)

SCHEMA = """
CREATE TABLE IF NOT EXISTS registry_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    name TEXT NOT NULL COLLATE NOCASE,
    description TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    checksum TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (kind, name)
);
CREATE TABLE IF NOT EXISTS registry_tags (
    entry_id INTEGER NOT NULL REFERENCES registry_entries(id) ON DELETE CASCADE,
    tag TEXT NOT NULL,
    PRIMARY KEY (entry_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_registry_entries_kind ON registry_entries(kind);
CREATE INDEX IF NOT EXISTS idx_registry_entries_name ON registry_entries(name);
CREATE INDEX IF NOT EXISTS idx_registry_tags_tag ON registry_tags(tag);
""".strip()

SELECT_ENTRY = """
SELECT e.*,
       (SELECT GROUP_CONCAT(t.tag, ',')
          FROM registry_tags t
         WHERE t.entry_id = e.id) AS tag_list
  FROM registry_entries e
""".strip()

INSERT_ENTRY = """
INSERT INTO registry_entries
    (kind, name, description, body, checksum, version, created_at, updated_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
""".strip()

UPDATE_ENTRY = """
UPDATE registry_entries
   SET description = ?, body = ?, checksum = ?, version = ?, updated_at = ?
 WHERE id = ?
""".strip()

Clock = Callable[[], datetime]


class RegistryError(RuntimeError):
    """Raised when a registry operation cannot continue."""


class DuplicateEntryError(RegistryError):
    """Raised when an entry exists and replace is False."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat(moment: datetime) -> str:
    if not isinstance(moment, datetime):
        raise TypeError("clock must return a datetime")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _checksum(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _require_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a str")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{name} must not be empty")
    return cleaned


def _normalize_kind(kind: Any) -> str:
    if not isinstance(kind, str):
        raise TypeError("kind must be a str")
    value = kind.strip().lower()
    if value not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    return value


def _normalize_tag(tag: Any) -> str:
    if not isinstance(tag, str):
        raise TypeError("tag must be a str")
    value = tag.strip().lower()
    if not value:
        raise ValueError("tag must not be empty")
    if "," in value:
        raise ValueError("tag must not contain a comma")
    return value


def _normalize_tags(tags: Any) -> tuple[str, ...]:
    if tags is None:
        return ()
    if isinstance(tags, str):
        tags = tags.split(",")
    try:
        iterator = iter(tags)
    except TypeError as exc:
        raise TypeError("tags must be an iterable of str") from exc
    cleaned: list[str] = []
    for tag in iterator:
        value = _normalize_tag(tag)
        if value not in cleaned:
            cleaned.append(value)
    return tuple(sorted(cleaned))


@dataclass(frozen=True, slots=True)
class RegistryEntry:
    """One workflow, transformation, prompt, kata, or pipeline."""

    kind: str
    name: str
    body: str
    id: int = 0
    description: str = ""
    tags: tuple[str, ...] = ()
    checksum: str = ""
    version: int = 1
    created_at: str = ""
    updated_at: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", _normalize_kind(self.kind))
        object.__setattr__(self, "name", _require_text(self.name, "name"))
        if not isinstance(self.body, str):
            raise TypeError("body must be a str")
        if not self.body.strip():
            raise ValueError("body must not be empty")
        if not isinstance(self.description, str):
            raise TypeError("description must be a str")
        object.__setattr__(self, "tags", _normalize_tags(self.tags))
        if isinstance(self.id, bool) or not isinstance(self.id, int):
            raise TypeError("id must be an int")
        if self.id < 0:
            raise ValueError("id must not be negative")
        if isinstance(self.version, bool) or not isinstance(self.version, int):
            raise TypeError("version must be an int")
        if self.version < 1:
            raise ValueError("version must be at least 1")
        if not isinstance(self.checksum, str):
            raise TypeError("checksum must be a str")
        if not isinstance(self.created_at, str):
            raise TypeError("created_at must be a str")
        if not isinstance(self.updated_at, str):
            raise TypeError("updated_at must be a str")

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-safe view of the entry."""
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "body": self.body,
            "description": self.description,
            "tags": list(self.tags),
            "checksum": self.checksum,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "RegistryEntry":
        """Build an entry from a JSON object."""
        if not isinstance(payload, dict):
            raise TypeError("entry must be a dict")
        tags = payload.get("tags", [])
        if not isinstance(tags, (list, tuple)):
            raise TypeError("tags must be a list")
        return cls(
            kind=payload["kind"],
            name=payload["name"],
            body=payload["body"],
            id=payload.get("id", 0),
            description=payload.get("description", ""),
            tags=tuple(tags),
            version=payload.get("version", 1),
            created_at=payload.get("created_at", ""),
            updated_at=payload.get("updated_at", ""),
        )


class ModMindRegistry:
    """SQLite index for reusable ModMind entries."""

    def __init__(
        self,
        db_path: str | Path = DEFAULT_REGISTRY_PATH,
        *,
        clock: Clock | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self._clock = clock or _utc_now

    def _prepare_parent(self) -> None:
        if self.db_path == ":memory:":
            return
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _ensure_schema(self, connection: sqlite3.Connection) -> None:
        connection.executescript(SCHEMA)

    def _entry_from_row(self, row: sqlite3.Row) -> RegistryEntry:
        tag_list = row["tag_list"] or ""
        tags = tuple(sorted(tag for tag in tag_list.split(",") if tag))
        return RegistryEntry(
            kind=row["kind"],
            name=row["name"],
            body=row["body"],
            id=row["id"],
            description=row["description"],
            tags=tags,
            checksum=row["checksum"],
            version=row["version"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _upsert(
        self,
        connection: sqlite3.Connection,
        entry: RegistryEntry,
        replace: bool,
        *,
        preserve_metadata: bool = False,
    ) -> RegistryEntry:
        now = _isoformat(self._clock())
        checksum = _checksum(entry.body)
        existing = connection.execute(
            "SELECT id, version, created_at FROM registry_entries "
            "WHERE kind = ? AND name = ?",
            (entry.kind, entry.name),
        ).fetchone()
        if existing is None:
            version = entry.version if preserve_metadata else 1
            created_at = (
                entry.created_at if preserve_metadata and entry.created_at else now
            )
            updated_at = (
                entry.updated_at if preserve_metadata and entry.updated_at else now
            )
            cursor = connection.execute(
                INSERT_ENTRY,
                (
                    entry.kind,
                    entry.name,
                    entry.description,
                    entry.body,
                    checksum,
                    version,
                    created_at,
                    updated_at,
                ),
            )
            entry_id = cursor.lastrowid
        else:
            if not replace:
                raise DuplicateEntryError(
                    f"Entry already exists: {entry.kind}/{entry.name}"
                )
            version = existing["version"] + 1
            if preserve_metadata and entry.version > version:
                version = entry.version
            connection.execute(
                UPDATE_ENTRY,
                (
                    entry.description,
                    entry.body,
                    checksum,
                    version,
                    now,
                    existing["id"],
                ),
            )
            entry_id = existing["id"]
        connection.execute(
            "DELETE FROM registry_tags WHERE entry_id = ?",
            (entry_id,),
        )
        connection.executemany(
            "INSERT INTO registry_tags (entry_id, tag) VALUES (?, ?)",
            [(entry_id, tag) for tag in entry.tags],
        )
        row = connection.execute(
            SELECT_ENTRY + " WHERE e.id = ?",
            (entry_id,),
        ).fetchone()
        return self._entry_from_row(row)

    def register(
        self,
        name: str,
        kind: str,
        body: str,
        *,
        description: str = "",
        tags: Iterable[str] | str | None = (),
        replace: bool = False,
    ) -> RegistryEntry:
        """Insert one entry, or update it when ``replace`` is True."""
        if not isinstance(replace, bool):
            raise TypeError("replace must be a bool")
        entry = RegistryEntry(
            kind=kind,
            name=name,
            body=body,
            description=description,
            tags=tags,
        )
        self._prepare_parent()
        with closing(self._connect()) as connection:
            self._ensure_schema(connection)
            with connection:
                return self._upsert(connection, entry, replace)

    def get(self, name: str, *, kind: str | None = None) -> RegistryEntry | None:
        """Read one entry by name. Give a kind when the name is shared."""
        name = _require_text(name, "name")
        normalized_kind = _normalize_kind(kind) if kind is not None else None
        self._prepare_parent()
        with closing(self._connect()) as connection:
            self._ensure_schema(connection)
            sql = SELECT_ENTRY + " WHERE e.name = ?"
            params: list[Any] = [name]
            if normalized_kind is not None:
                sql += " AND e.kind = ?"
                params.append(normalized_kind)
            rows = connection.execute(sql, params).fetchall()
        if not rows:
            return None
        if len(rows) > 1:
            raise RegistryError(f"Name is ambiguous, give a kind: {name}")
        return self._entry_from_row(rows[0])

    def list(
        self,
        *,
        kind: str | None = None,
        tag: str | None = None,
        limit: int | None = 100,
        offset: int = 0,
    ) -> list[RegistryEntry]:
        """Read entries in name order."""
        normalized_kind = _normalize_kind(kind) if kind is not None else None
        normalized_tag = _normalize_tag(tag) if tag is not None else None
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int):
                raise TypeError("limit must be an int or None")
            if limit < 1:
                raise ValueError("limit must be at least 1")
        if isinstance(offset, bool) or not isinstance(offset, int):
            raise TypeError("offset must be an int")
        if offset < 0:
            raise ValueError("offset must not be negative")
        clauses: list[str] = []
        params: list[Any] = []
        if normalized_kind is not None:
            clauses.append("e.kind = ?")
            params.append(normalized_kind)
        if normalized_tag is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM registry_tags t "
                "WHERE t.entry_id = e.id AND t.tag = ?)"
            )
            params.append(normalized_tag)
        sql = SELECT_ENTRY
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY e.name, e.kind"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        elif offset:
            sql += " LIMIT -1"
        if offset:
            sql += " OFFSET ?"
            params.append(offset)
        self._prepare_parent()
        with closing(self._connect()) as connection:
            self._ensure_schema(connection)
            rows = connection.execute(sql, params).fetchall()
        return [self._entry_from_row(row) for row in rows]

    def search(
        self,
        query: str,
        *,
        kind: str | None = None,
        tag: str | None = None,
        limit: int = 50,
    ) -> list[RegistryEntry]:
        """Search name, description, and body without case."""
        if not isinstance(query, str):
            raise TypeError("query must be a str")
        query = query.strip()
        if not query:
            raise ValueError("query must not be empty")
        normalized_kind = _normalize_kind(kind) if kind is not None else None
        normalized_tag = _normalize_tag(tag) if tag is not None else None
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("limit must be an int")
        if limit < 1:
            raise ValueError("limit must be at least 1")
        clauses = [
            "(instr(lower(e.name), lower(?)) > 0 "
            "OR instr(lower(e.description), lower(?)) > 0 "
            "OR instr(lower(e.body), lower(?)) > 0)"
        ]
        params: list[Any] = [query, query, query]
        if normalized_kind is not None:
            clauses.append("e.kind = ?")
            params.append(normalized_kind)
        if normalized_tag is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM registry_tags t "
                "WHERE t.entry_id = e.id AND t.tag = ?)"
            )
            params.append(normalized_tag)
        sql = (
            SELECT_ENTRY
            + " WHERE "
            + " AND ".join(clauses)
            + " ORDER BY e.name, e.kind LIMIT ?"
        )
        params.append(limit)
        self._prepare_parent()
        with closing(self._connect()) as connection:
            self._ensure_schema(connection)
            rows = connection.execute(sql, params).fetchall()
        return [self._entry_from_row(row) for row in rows]

    def count(self, *, kind: str | None = None, tag: str | None = None) -> int:
        """Count entries."""
        normalized_kind = _normalize_kind(kind) if kind is not None else None
        normalized_tag = _normalize_tag(tag) if tag is not None else None
        clauses: list[str] = []
        params: list[Any] = []
        if normalized_kind is not None:
            clauses.append("e.kind = ?")
            params.append(normalized_kind)
        if normalized_tag is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM registry_tags t "
                "WHERE t.entry_id = e.id AND t.tag = ?)"
            )
            params.append(normalized_tag)
        sql = "SELECT COUNT(*) AS total FROM registry_entries e"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        self._prepare_parent()
        with closing(self._connect()) as connection:
            self._ensure_schema(connection)
            row = connection.execute(sql, params).fetchone()
        return int(row["total"])

    def delete(self, name: str, *, kind: str) -> bool:
        """Remove one entry and its tags."""
        name = _require_text(name, "name")
        normalized_kind = _normalize_kind(kind)
        self._prepare_parent()
        with closing(self._connect()) as connection:
            self._ensure_schema(connection)
            with connection:
                cursor = connection.execute(
                    "DELETE FROM registry_entries WHERE kind = ? AND name = ?",
                    (normalized_kind, name),
                )
            return cursor.rowcount > 0

    def export_json(self, path: str | Path) -> Path:
        """Write all entries to one JSON file with an atomic replace."""
        entries = self.list(limit=None)
        payload = {
            "schema_version": SCHEMA_VERSION,
            "entries": [entry.to_dict() for entry in entries],
        }
        return atomic_write_json(path, payload)

    def import_json(self, path: str | Path, *, replace: bool = False) -> int:
        """Read a JSON export in one SQLite transaction."""
        if not isinstance(replace, bool):
            raise TypeError("replace must be a bool")
        try:
            payload = read_json(path)
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RegistryError(f"Registry import is not valid JSON: {path}") from exc
        if not isinstance(payload, dict):
            raise RegistryError("Registry import must be a JSON object")
        if payload.get("schema_version") != SCHEMA_VERSION:
            raise RegistryError("Registry import has an unsupported schema_version")
        items = payload.get("entries")
        if not isinstance(items, list):
            raise RegistryError("Registry import has no entry list")
        prepared: list[RegistryEntry] = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise RegistryError(f"Registry entry {index} is not a JSON object")
            try:
                prepared.append(RegistryEntry.from_dict(item))
            except (KeyError, TypeError, ValueError) as exc:
                raise RegistryError(f"Registry entry {index} is invalid") from exc
        self._prepare_parent()
        with closing(self._connect()) as connection:
            self._ensure_schema(connection)
            with connection:
                for entry in prepared:
                    self._upsert(
                        connection,
                        entry,
                        replace,
                        preserve_metadata=True,
                    )
        return len(prepared)


__all__ = [
    "DEFAULT_REGISTRY_PATH",
    "DuplicateEntryError",
    "KATA",
    "KINDS",
    "ModMindRegistry",
    "PIPELINE",
    "PROMPT",
    "RegistryEntry",
    "RegistryError",
    "SCHEMA_VERSION",
    "TRANSFORMATION",
    "WORKFLOW",
]
