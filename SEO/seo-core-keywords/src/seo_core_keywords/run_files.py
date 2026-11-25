"""Write run files atomically and maintain a shared run journal on POSIX."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import suppress
from pathlib import Path


def sync_directory(path: Path) -> None:
    """Flush directory changes to disk after a rename."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_file(path: Path, data: bytes, mode: int = 0o600) -> Path:
    """Write and flush a temporary file in the destination directory."""
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary


def atomic_write(path: Path, data: bytes) -> None:
    """Replace the file atomically and flush its parent directory."""
    temporary = stage_file(path, data)
    try:
        temporary.replace(path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def json_bytes(value: object) -> bytes:
    """Encode JSON as UTF-8 with a trailing newline."""
    return (
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode()


def append_summary(path: Path, summary: dict) -> None:
    """Append one record while holding an exclusive lock on the journal."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(summary, ensure_ascii=False, allow_nan=False) + "\n").encode()
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        end = os.lseek(fd, 0, os.SEEK_END)
        # An interrupted write can leave a partial record at the end of the journal.
        if end and os.pread(fd, 1, end - 1) != b"\n":
            tail = end
            while tail:
                start = max(0, tail - 4096)
                block = os.pread(fd, tail - start, start)
                last_newline = block.rfind(b"\n")
                if last_newline >= 0:
                    tail = start + last_newline + 1
                    break
                tail = start
            os.ftruncate(fd, tail)
            end = tail
        try:
            if os.write(fd, payload) != len(payload):
                raise OSError("short write")
            os.fsync(fd)
            sync_directory(path.parent)
        except OSError:
            with suppress(OSError):
                os.ftruncate(fd, end)
                os.fsync(fd)
            raise
    finally:
        os.close(fd)
