"""Single-instance protection for the autonomous Kxko runtime.

The sync manager already owns a manager mutex, but direct or scheduled
``kxko.py`` runs could previously coexist with it. Two agents sharing the same
SQLite journal, workspace, cycle folders and Studio bridge can perform
conflicting work even though SQLite prevents database corruption.
"""
from __future__ import annotations

import atexit
import os
from pathlib import Path
import tempfile

_HANDLE = None
_FILE_HANDLE = None


def _acquire_windows(name: str) -> bool:
    global _HANDLE
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_mutex = kernel32.CreateMutexW
    create_mutex.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    create_mutex.restype = wintypes.HANDLE
    wait_for_single_object = kernel32.WaitForSingleObject
    wait_for_single_object.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    wait_for_single_object.restype = wintypes.DWORD
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]

    handle = create_mutex(None, False, name)
    if not handle:
        return False
    result = wait_for_single_object(handle, 0)
    # WAIT_OBJECT_0 means acquired; WAIT_ABANDONED means the previous owner
    # crashed and we now own the abandoned mutex.
    if result in (0x00000000, 0x00000080):
        _HANDLE = handle
        return True
    close_handle(handle)
    return False


def _release_windows() -> None:
    global _HANDLE
    if not _HANDLE:
        return
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        release_mutex = kernel32.ReleaseMutex
        release_mutex.argtypes = [wintypes.HANDLE]
        release_mutex.restype = wintypes.BOOL
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        release_mutex(_HANDLE)
        close_handle(_HANDLE)
    finally:
        _HANDLE = None


def _lock_path(name: str) -> Path:
    safe = "".join(char if char.isalnum() or char in "-_." else "-" for char in name)
    return Path(tempfile.gettempdir()) / (safe + ".lock")


def _acquire_posix(name: str) -> bool:
    global _FILE_HANDLE
    import fcntl

    path = _lock_path(name)
    handle = path.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return False
    handle.seek(0)
    handle.truncate()
    handle.write(str(os.getpid()))
    handle.flush()
    _FILE_HANDLE = handle
    return True


def _release_posix() -> None:
    global _FILE_HANDLE
    if _FILE_HANDLE is None:
        return
    try:
        import fcntl

        fcntl.flock(_FILE_HANDLE.fileno(), fcntl.LOCK_UN)
    finally:
        _FILE_HANDLE.close()
        _FILE_HANDLE = None


def acquire_agent_instance(name: str = "KxkoAgentRuntime") -> bool:
    """Acquire the per-user runtime lock, returning False if another agent owns it."""
    if os.name == "nt":
        acquired = _acquire_windows("Local\\" + name)
    else:
        acquired = _acquire_posix(name)
    if acquired:
        atexit.register(release_agent_instance)
    return acquired


def release_agent_instance() -> None:
    if os.name == "nt":
        _release_windows()
    else:
        _release_posix()


def owner_pid(name: str = "KxkoAgentRuntime") -> str | None:
    """Best-effort diagnostic for the lock file on non-Windows systems."""
    try:
        return _lock_path(name).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None
