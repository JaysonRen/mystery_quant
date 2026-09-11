"""Single-writer file lock used by data-layer file operations."""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from uuid import uuid4

from mystery_quant.data.exceptions import DataError
from mystery_quant.data.lock_process import is_process_alive as _process_is_alive


class LockError(DataError):
    """A single-writer lock could not be acquired or released."""


class SingleWriterLock:
    """Protect a resource with exclusive file creation semantics.

    Attributes:
        path: 锁文件路径。
        timeout_seconds: 等待已有锁释放的最长时间。
        poll_interval_seconds: 重试之间的等待时间。

    """

    def __init__(
        self,
        path: Path,
        *,
        timeout_seconds: float = 0.0,
        poll_interval_seconds: float = 0.1,
    ) -> None:
        """Initialize a lock with bounded polling.

        Args:
            path: Lock file path.
            timeout_seconds: Maximum time to wait for an existing lock.
            poll_interval_seconds: Delay between acquisition attempts.

        """
        if timeout_seconds < 0:
            raise ValueError("timeout_seconds must be non-negative")
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        self.path = path
        self.timeout_seconds = timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self._held = False

    def __enter__(self) -> SingleWriterLock:
        """Acquire the lock and return this context manager."""
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        """Release the lock held by this context manager."""
        self.release()

    def acquire(self) -> None:
        """Acquire the lock, waiting until the configured timeout."""
        if self._held:
            raise LockError("single writer lock is already held by this context")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_seconds
        while True:
            if self._try_create_lock_file():
                self._held = True
                return
            if time.monotonic() >= deadline:
                raise LockError("single writer lock is already held")
            time.sleep(self.poll_interval_seconds)

    def release(self) -> None:
        """Release the lock file created by this context."""
        if not self._held:
            return
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            raise LockError("single writer lock could not be released") from exc
        finally:
            self._held = False

    def _try_create_lock_file(self) -> bool:
        """Atomically create the lock file and write a non-sensitive owner marker."""
        try:
            descriptor = os.open(
                self.path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            )
        except FileExistsError:
            if _remove_dead_lock(self.path):
                return self._try_create_lock_file()
            return False
        except OSError as exc:
            raise LockError("single writer lock could not be created") from exc

        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as stream:
                stream.write(f"pid={os.getpid()} owner={uuid4().hex}\n")
        except OSError as exc:
            self.path.unlink(missing_ok=True)
            raise LockError("single writer lock could not be initialized") from exc
        return True


def _remove_dead_lock(path: Path) -> bool:
    """Remove a lock only when its recorded owner is no longer alive."""
    try:
        content = path.read_text(encoding="ascii")
    except OSError:
        return False
    match = re.fullmatch(r"pid=(\d+) owner=[0-9a-f]+\n?", content)
    if match is None:
        return False
    pid = int(match.group(1))
    if _process_is_alive(pid):
        return False
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True
