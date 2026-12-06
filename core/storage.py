"""Atomic JSON persistence and process-safe locks for application state."""
from contextlib import contextmanager
from contextlib import asynccontextmanager
import asyncio
import json
import os
from pathlib import Path
import tempfile
import threading
import time

_locks = {}
_registry_lock = threading.Lock()
_local = threading.local()


@contextmanager
def file_lock(path: Path):
    path = Path(path).resolve()
    key = str(path)
    with _registry_lock:
        lock = _locks.setdefault(key, threading.RLock())
    with lock:
        held = getattr(_local, 'held', set())
        if key in held:
            yield
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(str(path) + '.lock', 'a+b') as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b'\0')
                handle.flush()
            deadline = time.monotonic() + 30
            while True:
                try:
                    handle.seek(0)
                    if os.name == 'nt':
                        import msvcrt
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f'State file is busy: {path.name}')
                    time.sleep(0.05)
            _local.held = held | {key}
            try:
                yield
            finally:
                _local.held = held
                handle.seek(0)
                if os.name == 'nt':
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def atomic_json_write(path: Path, data):
    atomic_text_write(path, json.dumps(data, indent=4))


_REPLACE_RETRY_TIMEOUT = 3.0


def _replace_with_retry(source: str, target: Path) -> None:
    """`os.replace` with a brief retry for Windows sharing/permission races.

    A reader or scanner holding the destination open makes `MoveFileEx` fail
    with `WinError 5`/`32`; that lock is normally released within milliseconds.
    """
    deadline = time.monotonic() + _REPLACE_RETRY_TIMEOUT
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (5, 32):
                raise
            if time.monotonic() >= deadline:
                raise
        time.sleep(0.02)


def atomic_text_write(path: Path, value: str):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5  # An inaccessible process may still be alive.
        try:
            code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


@asynccontextmanager
async def async_file_lock(path, on_wait=None):
    """Hold an OS file lock across awaits without blocking the event loop."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + '.lock', 'a+b') as handle:
        if handle.tell() == 0:
            handle.write(b'\0')
            handle.flush()
        notified = False
        while True:
            try:
                handle.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if on_wait and not notified:
                    on_wait()
                    notified = True
                await asyncio.sleep(0.05)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
