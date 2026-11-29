"""Private, atomic, crash-durable token storage (POSIX Docker/macOS)."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile
import threading


class TokenStore:
    """One file contains tokens, service binding and the persistent auth block.

    Writers hold the same advisory lock across refresh + save, so two processes
    cannot refresh the same rotating credential concurrently. No secret repr/logs.
    """
    _locks: dict[str, threading.RLock] = {}
    _registry_lock = threading.Lock()

    def __init__(self, path: str | Path):
        self.path = Path(path).absolute()
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise ValueError("token storage must not be a symlink")
        os.chmod(self.path.parent, 0o700)
        with self._registry_lock:
            self._lock = self._locks.setdefault(str(self.path), threading.RLock())

    @contextmanager
    def locked(self):
        with self._lock:
            fd = os.open(str(self.path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                os.fchmod(fd, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield self
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    def load_unlocked(self) -> dict:
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return {}
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            value = json.load(handle)
        if not isinstance(value, dict):
            raise ValueError("invalid token store")
        return value

    def save_unlocked(self, value: dict) -> None:
        if self.path.is_symlink():
            raise ValueError("token storage must not be a symlink")
        fd, name = tempfile.mkstemp(prefix=".tokens-", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                os.fchmod(handle.fileno(), 0o600)
                json.dump(value, handle, separators=(",", ":"), allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.path)
            directory = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def load(self) -> dict:
        with self.locked():
            return self.load_unlocked()

    def save(self, value: dict) -> None:
        with self.locked():
            self.save_unlocked(value)
