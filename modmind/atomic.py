"""Atomic file writes for ModMind state files.

Each write goes to a sibling file with the ``.tmp`` suffix. The data is
flushed and synced, then moved onto the target with :func:`os.replace`.
A reader sees the old file or the new file, never a partial file.

Only the Python standard library is used.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

TMP_SUFFIX = ".tmp"
ENCODING = "utf-8"
DEFAULT_MODE = 0o644

_MISSING = object()


def _sync_directory(directory: Path) -> None:
    """Sync a directory entry when the platform supports it."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        descriptor = os.open(directory, flags)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        os.close(descriptor)


def _target_mode(target: Path, mode: int | None) -> int:
    """Return the explicit mode, the current mode, or the default mode."""
    if mode is not None:
        return mode
    try:
        return target.stat().st_mode & 0o777
    except FileNotFoundError:
        return DEFAULT_MODE


def atomic_write_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    mode: int | None = None,
) -> Path:
    """Write bytes to ``path`` through a ``.tmp`` file and ``os.replace``."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes")
    target = Path(path)
    directory = target.parent
    directory.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=TMP_SUFFIX,
        dir=directory,
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(bytes(data))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, _target_mode(target, mode))
        os.replace(temp_path, target)
    except BaseException:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass
        raise
    _sync_directory(directory)
    return target


def atomic_write_text(
    path: str | os.PathLike[str],
    text: str,
    *,
    encoding: str = ENCODING,
    errors: str = "strict",
    mode: int | None = None,
) -> Path:
    """Write text to ``path`` with the atomic ``.tmp`` and replace pattern."""
    if not isinstance(text, str):
        raise TypeError("text must be a str")
    return atomic_write_bytes(path, text.encode(encoding, errors), mode=mode)


def atomic_write_json(
    path: str | os.PathLike[str],
    payload: Any,
    *,
    indent: int | None = 2,
    sort_keys: bool = True,
    ensure_ascii: bool = False,
    mode: int | None = None,
) -> Path:
    """Serialize ``payload`` as strict JSON and write it atomically."""
    text = json.dumps(
        payload,
        indent=indent,
        sort_keys=sort_keys,
        ensure_ascii=ensure_ascii,
        allow_nan=False,
    )
    return atomic_write_text(path, text + "\n", mode=mode)


def read_json(path: str | os.PathLike[str], *, default: Any = _MISSING) -> Any:
    """Read JSON from ``path``.

    A missing file returns ``default`` when one is given, and raises
    :class:`FileNotFoundError` otherwise. Invalid JSON raises
    :class:`json.JSONDecodeError`.
    """
    target = Path(path)
    try:
        with target.open("r", encoding=ENCODING) as handle:
            return json.load(handle)
    except FileNotFoundError:
        if default is _MISSING:
            raise
        return default
