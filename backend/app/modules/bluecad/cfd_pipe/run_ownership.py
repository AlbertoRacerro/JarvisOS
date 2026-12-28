"""Which backend owns a data root's CFD runs, and which processes of one run are still alive (spec 518).

Both are ``flock`` locks, which the kernel holds while any descriptor of the locked open file exists. The
owner descriptor is never inheritable. A run's descriptor is passed to every tool of the run, so its lock
stays held until the last descendant exits; it is released only by closing, never with ``LOCK_UN``, which
would free it for the descendants too.
"""

from __future__ import annotations

import contextlib
import os
import signal
import threading
import time
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

# Without flock and /proc (Windows, macOS) nothing is locked and one backend is assumed, as before spec 518.
SUPPORTED = fcntl is not None and os.path.isdir("/proc/self/fdinfo")
OWNER_LOCK = "cfd-runs.lock"
RUN_LOCK = "run.lock"
TERM_GRACE_SECONDS = 2.0
KILL_WAIT_SECONDS = 5.0

_mutex = threading.Lock()
_owner: tuple[Path, int] | None = None
_kill = os.kill


def _lock(path: Path) -> int | None:
    """A new descriptor holding the lock of ``path`` (not inheritable), or None while another one holds it."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _locked(path: Path) -> bool:
    if not SUPPORTED or not path.is_file():
        return False
    fd = _lock(path)
    if fd is None:
        return True
    os.close(fd)
    return False


def acquire_owner(data_root: Path) -> bool:
    """Take, or keep, the owner lock of this data root for the life of the process."""
    global _owner
    if not SUPPORTED:
        return True
    path = data_root.resolve() / OWNER_LOCK
    with _mutex:
        if _owner is not None and _owner[0] == path:
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = _lock(path)
        if fd is None:
            return False
        if _owner is not None:
            os.close(_owner[1])  # a process serves one data root
        _owner = (path, fd)
        return True


def owned_elsewhere(data_root: Path) -> bool:
    path = data_root.resolve() / OWNER_LOCK
    with _mutex:
        return not (_owner is not None and _owner[0] == path) and _locked(path)


def lock_run(run_dir: Path) -> int | None:
    """The run's lock descriptor, for the tools to inherit; the caller closes it. None where unsupported."""
    if not SUPPORTED:
        return None
    fd = _lock(run_dir / RUN_LOCK)
    if fd is None:
        raise RuntimeError("the run lock is already held")
    return fd


def is_held(run_dir: Path) -> bool:
    return _locked(run_dir / RUN_LOCK)


def _holds(pid: int, target: os.stat_result) -> bool:
    """True when a descriptor of ``pid`` carries the FLOCK of the target file; having it open is not enough."""
    try:
        descriptors = os.listdir(f"/proc/{pid}/fdinfo")
    except OSError:
        return False
    for fd in descriptors:
        try:
            opened = os.stat(f"/proc/{pid}/fd/{fd}")
            if (opened.st_dev, opened.st_ino) != (target.st_dev, target.st_ino):
                continue
            with open(f"/proc/{pid}/fdinfo/{fd}", encoding="ascii", errors="replace") as stream:
                if any(line.startswith("lock:") and " FLOCK " in line for line in stream):
                    return True
        except OSError:
            continue
    return False


def holders(run_dir: Path) -> list[int]:
    """Processes other than this one that hold the run's lock."""
    if not SUPPORTED:
        return []
    try:
        target = os.stat(run_dir / RUN_LOCK)
    except OSError:
        return []
    return sorted(
        int(entry.name) for entry in os.scandir("/proc")
        if entry.name.isdigit() and int(entry.name) != os.getpid() and _holds(int(entry.name), target)
    )


def stop(run_dir: Path) -> bool:
    """SIGTERM then SIGKILL the holders; True once the lock is free, False when the bounded wait ends first."""
    started = time.monotonic()
    asked: set[int] = set()
    while is_held(run_dir):
        elapsed = time.monotonic() - started
        if elapsed >= TERM_GRACE_SECONDS + KILL_WAIT_SECONDS:
            return False
        sig = signal.SIGTERM if elapsed < TERM_GRACE_SECONDS else signal.SIGKILL
        target = os.stat(run_dir / RUN_LOCK)
        for pid in holders(run_dir):
            if sig == signal.SIGTERM and pid in asked:
                continue
            if _holds(pid, target):  # read again immediately before the signal: the pid may have been reused
                asked.add(pid)
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    _kill(pid, sig)
        time.sleep(0.05)
    return True
