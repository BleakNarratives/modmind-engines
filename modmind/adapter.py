"""ModMind adapter for anomaly and FEP event recording.

This is the consolidated adapter for the version 1 and version 2 staging
files. It keeps the public shape of the old module: the
:class:`ModMindAdapter` class, the ``log_anomaly`` method, and the module
level ``modmind`` instance. The external DataLoom and Syntax-AI imports are
replaced by :class:`modmind.loom.Loom`.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .atomic import atomic_write_text
from .loom import DataFiber, Loom

DEFAULT_DB_PATH = "hotseat/memory.db"
DEFAULT_LOOM_SOURCE = "modmind"

SCHEMA = """
CREATE TABLE IF NOT EXISTS anomaly_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    description TEXT NOT NULL,
    metadata TEXT NOT NULL DEFAULT ''
)
""".strip()

INSERT_EVENT = """
INSERT INTO anomaly_log (timestamp, event_type, description, metadata)
VALUES (?, ?, ?, ?)
""".strip()

SELECT_EVENTS = """
SELECT id, timestamp, event_type, description, metadata
FROM anomaly_log
ORDER BY id
""".strip()

Clock = Callable[[], datetime]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _isoformat(moment: datetime) -> str:
    """Return an ISO 8601 timestamp in UTC."""
    if not isinstance(moment, datetime):
        raise TypeError("clock must return a datetime")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def _metadata_text(metadata: Any) -> str:
    """Turn metadata into the text stored in the database."""
    if metadata is None:
        return ""
    if isinstance(metadata, str):
        return metadata
    if isinstance(metadata, Mapping):
        return json.dumps(metadata, ensure_ascii=False, sort_keys=True, default=str)
    if isinstance(metadata, (list, tuple)):
        return json.dumps(list(metadata), ensure_ascii=False, sort_keys=True, default=str)
    return str(metadata)


class ModMindAdapter:
    """Record ModMind events in SQLite and in a forensic loom.

    The adapter opens a connection for each call, so it holds no database
    handle between calls. A failed database write returns an error record
    and does not touch the loom.
    """

    def __init__(
        self,
        db_path: str | Path = DEFAULT_DB_PATH,
        *,
        loom: Loom | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.loom = loom if loom is not None else Loom()
        self._clock = clock or _utc_now

    def _prepare_parent(self) -> None:
        if self.db_path == ":memory:":
            return
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def log_anomaly(
        self,
        event_type: str,
        description: str,
        metadata: Any = "",
    ) -> dict[str, str]:
        """Record one anomaly or FEP event.

        A successful call returns ``status``, ``timestamp`` and
        ``loom_hash``. A database failure returns ``status`` and
        ``message``, and leaves the loom unchanged.
        """
        if not isinstance(event_type, str):
            raise TypeError("event_type must be a str")
        if not event_type.strip():
            raise ValueError("event_type must not be empty")
        if not isinstance(description, str):
            raise TypeError("description must be a str")

        timestamp = _isoformat(self._clock())
        metadata_text = _metadata_text(metadata)
        try:
            self._prepare_parent()
            with closing(self._connect()) as connection:
                with connection:
                    connection.execute(SCHEMA)
                    connection.execute(
                        INSERT_EVENT,
                        (timestamp, event_type, description, metadata_text),
                    )
        except (sqlite3.Error, OSError) as exc:
            return {"status": "error", "message": f"DB Log failed: {exc}"}

        fiber = DataFiber(
            f"[{event_type}] {description} | {metadata_text}",
            DEFAULT_LOOM_SOURCE,
        )
        self.loom.add_fiber(fiber)
        return {
            "status": "success",
            "timestamp": timestamp,
            "loom_hash": self.loom.collective_hash[:16],
        }

    def _select_events(self) -> list[dict[str, Any]]:
        self._prepare_parent()
        with closing(self._connect()) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.execute(SCHEMA)
            rows = connection.execute(SELECT_EVENTS).fetchall()
        return [dict(row) for row in rows]

    def recent_anomalies(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return the newest events first."""
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("limit must be an int")
        if limit < 1:
            raise ValueError("limit must be at least 1")
        return list(reversed(self._select_events()))[:limit]

    def export_jsonl(self, path: str | Path) -> Path:
        """Write all events to a JSON Lines file with an atomic replace."""
        rows = self._select_events()
        payload = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows
        )
        return atomic_write_text(path, payload)


# Module level instance kept for the old ``from modmind_adapter import modmind``
# call style. Creating the instance does not touch the filesystem.
modmind = ModMindAdapter()
