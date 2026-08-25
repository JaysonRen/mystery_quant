"""数据层单写者文件锁。"""

from __future__ import annotations

import ctypes
import os
import re
import time
from pathlib import Path
from uuid import uuid4

from mystery_quant.data.exceptions import DataError


class LockError(DataError):
    """无法取得或释放单写者锁。"""


class SingleWriterLock:
    """使用独占创建语义保护一个需要单写者访问的资源。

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
        if timeout_seconds < 0:
            raise ValueError("timeout_seconds must be non-negative")
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        self.path = path
        self.timeout_seconds = timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self._held = False

    def __enter__(self) -> SingleWriterLock:
        """取得锁并返回当前上下文。"""
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        """释放当前上下文持有的锁。"""
        self.release()

    def acquire(self) -> None:
        """以阻塞等待方式取得锁，超时后抛出锁异常。"""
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
        """释放当前上下文创建的锁文件。"""
        if not self._held:
            return
        try:
            self.path.unlink(missing_ok=True)
        except OSError as exc:
            raise LockError("single writer lock could not be released") from exc
        finally:
            self._held = False

    def _try_create_lock_file(self) -> bool:
        """原子创建锁文件并写入非敏感所有者标记。"""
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


def _process_is_alive(pid: int) -> bool:
    """Return true for a live or access-protected process."""
    if os.name == "nt":
        return _windows_process_is_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _windows_process_is_alive(pid: int) -> bool:
    """Check a Windows PID without sending it a termination signal."""
    windows_dll = getattr(ctypes, "WinDLL", None)
    if not callable(windows_dll):
        return False
    try:
        kernel32 = windows_dll("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        open_process.restype = ctypes.c_void_p
        get_exit_code = kernel32.GetExitCodeProcess
        get_exit_code.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        get_exit_code.restype = ctypes.c_bool
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [ctypes.c_void_p]
        close_handle.restype = ctypes.c_bool
        handle = open_process(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            exit_code = ctypes.c_uint32()
            if not get_exit_code(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == 259
        finally:
            close_handle(handle)
    except (AttributeError, OSError):
        return False
