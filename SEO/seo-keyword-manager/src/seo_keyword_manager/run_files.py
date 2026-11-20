"""Write run artifacts and protect updates to the keyword core on POSIX."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path


class RunFailure(Exception):
    """Carry a reason code that is safe to include in diagnostics."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@contextmanager
def core_lock(core: Path) -> Iterator[None]:
    """Acquire the persistent lock file without waiting for a competing run."""
    path = core.with_name(f".{core.name}.lock")
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunFailure("core_locked") from None
        yield
    finally:
        os.close(descriptor)


def digest(data: bytes) -> str:
    """Return the SHA-256 digest used to verify the saved bytes."""
    return hashlib.sha256(data).hexdigest()


def _version(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


@dataclass(frozen=True)
class CoreFile:
    """Keep file contents and metadata together for identity and checksum checks."""

    data: bytes
    stat: os.stat_result

    @classmethod
    def read(cls, path: Path) -> CoreFile:
        """Read a regular file and detect changes made during the read."""
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise RunFailure("invalid_inputs")
            data = stream.read()
            after = os.fstat(stream.fileno())
        if _version(before) != _version(after) or _version(after) != _version(
            path.lstat()
        ):
            raise RunFailure("core_changed")
        return cls(data, after)

    def matches(self, other: CoreFile) -> bool:
        """Compare bytes and metadata to detect replacement even with identical data."""
        return _version(self.stat) == _version(other.stat) and self.data == other.data

    def identity(self) -> dict:
        """Return the checksum, device and inode used to identify a replacement."""
        return {
            "sha256": digest(self.data),
            "device": self.stat.st_dev,
            "inode": self.stat.st_ino,
        }


def sync_directory(path: Path) -> None:
    """Flush the directory entry to disk after a rename."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_file(path: Path, data: bytes, mode: int = 0o600) -> Path:
    """Write and sync a temporary file in the target directory."""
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
    """Replace the file atomically after writing the staged contents."""
    temporary = stage_file(path, data)
    try:
        temporary.replace(path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def json_bytes(value: object) -> bytes:
    """Encode JSON as UTF-8, preserving Unicode and appending a newline."""
    return (
        json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode()


def append_summary(path: Path, summary: dict) -> None:
    """Append one summary line under the exclusive lock used by all writers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(summary, ensure_ascii=False, allow_nan=False) + "\n").encode()
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        end = os.lseek(fd, 0, os.SEEK_END)
        # An interrupted writer may have left a partial line.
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
