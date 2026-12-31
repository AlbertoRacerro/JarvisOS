"""Which backend owns a data root's CFD runs, and which processes of one run are still alive (specs 518 & 522).

Both are ``flock`` locks, which the kernel holds while any descriptor of the locked open file exists. The
owner descriptor is never inheritable. A run's descriptor is passed to every tool of the run via ``TOOL_FD``,
so its lock stays held until the last descendant exits; it is released only by closing, never with ``LOCK_UN``,
which would free it for the descendants too.

Per spec 522:
- Normal recovery, close, and post-process completion never signal surviving processes.
- Missing, unreadable, or unsupported lock state is conservatively uncertain (never silently ``interrupted``).
- Explicit user Stop signals only via an exclusively owned delegated per-job cgroup v2 or a pinned
  ``os.pidfd_open`` + ``signal.pidfd_send_signal`` whose descriptor-checked ``(starttime, pid_namespace, boot_id)``
  and ``FLOCK`` match on ``run.lock`` ``(st_dev, st_ino)`` hold immediately before signalling. Uncertain targets
  are refused without signalling (no bare numeric ``os.kill`` fallback).
"""

from __future__ import annotations

import os
import signal
import threading
import time
from pathlib import Path
from typing import Any, Literal

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

# Without flock and /proc (Windows, macOS) lock state is reported as "unsupported" (conservatively uncertain).
SUPPORTED = fcntl is not None and os.path.isdir("/proc/self/fdinfo")
OWNER_LOCK = "cfd-runs.lock"
RUN_LOCK = "run.lock"
TERM_GRACE_SECONDS = 2.0
KILL_WAIT_SECONDS = 5.0

LockState = Literal["held", "free", "missing", "unreadable", "unsupported"]

_mutex = threading.Lock()
_owner: tuple[Path, int] | None = None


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
    try:
        fd = _lock(path)
    except OSError:
        return False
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
        try:
            fd = _lock(path)
        except OSError:
            return False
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


def lock_state(run_dir: Path) -> LockState:
    """Classify ``run.lock`` without creating it or assuming missing/unreadable locks are free."""
    if not SUPPORTED:
        return "unsupported"
    path = run_dir / RUN_LOCK
    if not os.path.lexists(path):
        return "missing"
    if not path.is_file():
        return "unreadable"
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return "unreadable"
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return "held"
    except OSError:
        return "unreadable"
    finally:
        os.close(fd)  # never LOCK_UN, which would free the lock for descendants too
    return "free"


def is_held(run_dir: Path) -> bool:
    return lock_state(run_dir) == "held"


def _proc_identity(pid: int, proc_root: Path = Path("/proc")) -> tuple[int, str, str] | None:
    """Return ``(starttime, pid_namespace, boot_id)`` for ``pid``, or None if any field is unreadable."""
    base = proc_root / str(pid)
    try:
        stat_text = (base / "stat").read_text(encoding="ascii", errors="replace")
        starttime = int(stat_text.rsplit(")", 1)[1].split()[19])
        pid_ns = os.readlink(base / "ns/pid")
        boot_id = (proc_root / "sys/kernel/random/boot_id").read_text(encoding="ascii", errors="replace").strip()
    except (OSError, ValueError, IndexError):
        return None
    if not pid_ns or not boot_id:
        return None
    return (starttime, pid_ns, boot_id)


def _holds(pid: int, target: os.stat_result, proc_root: Path = Path("/proc")) -> bool:
    """True when a descriptor of ``pid`` carries the FLOCK of ``target``; having it open is not enough."""
    fdinfo_dir = proc_root / str(pid) / "fdinfo"
    try:
        descriptors = os.listdir(fdinfo_dir)
    except OSError:
        return False
    for fd in descriptors:
        try:
            opened = os.stat(proc_root / str(pid) / "fd" / fd)
            if (opened.st_dev, opened.st_ino) != (target.st_dev, target.st_ino):
                continue
            with open(fdinfo_dir / fd, encoding="ascii", errors="replace") as stream:
                if any(line.startswith("lock:") and " FLOCK " in line for line in stream):
                    return True
        except OSError:
            continue
    return False


def holders(run_dir: Path, *, proc_root: Path = Path("/proc")) -> list[int]:
    """Processes other than this one that hold the run's lock."""
    if not SUPPORTED:
        return []
    try:
        target = os.stat(run_dir / RUN_LOCK)
    except OSError:
        return []
    try:
        entries = list(os.scandir(proc_root))
    except OSError:
        return []
    return sorted(
        int(entry.name) for entry in entries
        if entry.name.isdigit() and int(entry.name) != os.getpid() and _holds(int(entry.name), target, proc_root)
    )


def _signal_holder_verified(
    pid: int,
    target: os.stat_result,
    sig: int,
    *,
    proc_root: Path = Path("/proc"),
) -> Literal["sent", "gone", "refused"]:
    """Signal ``pid`` only via pinned ``pidfd`` with descriptor-checked identity and FLOCK match."""
    if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
        return "refused"
    before = _proc_identity(pid, proc_root)
    if before is None or not _holds(pid, target, proc_root):
        return "refused"
    try:
        pidfd = os.pidfd_open(pid, 0)
    except ProcessLookupError:
        return "gone"
    except OSError:
        return "refused"
    try:
        after = _proc_identity(pid, proc_root)
        if after is None or after != before:
            return "refused"
        if not _holds(pid, target, proc_root):
            return "refused"
        signal.pidfd_send_signal(pidfd, sig)
        return "sent"
    except ProcessLookupError:
        return "gone"
    except OSError:
        return "refused"
    finally:
        os.close(pidfd)


def _verify_and_kill_cgroup(
    cgroup_path: Path,
    target: os.stat_result,
    *,
    proc_root: Path = Path("/proc"),
) -> tuple[bool, str | None]:
    """Kill an exclusively owned delegated per-job leaf cgroup v2; refuse if any member is foreign or unverified."""
    procs_file = cgroup_path / "cgroup.procs"
    kill_file = cgroup_path / "cgroup.kill"
    if not procs_file.is_file() or not kill_file.is_file():
        return False, "cgroup_unavailable"
    try:
        # Must be a leaf cgroup with no unexpected child cgroups.
        if any(entry.is_dir() for entry in cgroup_path.iterdir()):
            return False, "cgroup_not_leaf"
        raw_pids = [int(line.strip()) for line in procs_file.read_text(encoding="ascii").splitlines() if line.strip()]
    except (OSError, ValueError):
        return False, "cgroup_unreadable"
    if not raw_pids:
        return True, None
    for pid in raw_pids:
        if pid == os.getpid() or not _holds(pid, target, proc_root):
            return False, "cgroup_foreign_member"
    try:
        kill_file.write_text("1", encoding="ascii")
    except OSError:
        return False, "cgroup_kill_unwritable"
    return True, None


def stop_verified(
    run_dir: Path,
    *,
    cgroup_path: Path | None = None,
    proc_root: Path = Path("/proc"),
) -> dict[str, Any]:
    """Race-resistant explicit user Stop for a verified owner. Refuses uncertain targets without signalling."""
    state = lock_state(run_dir)
    if state == "free":
        return {"stopped": True, "status": "freed", "reason": None, "signalled_pids": [], "refused_pids": []}
    if state != "held":
        return {"stopped": False, "status": "refused", "reason": f"run_lock_{state}", "signalled_pids": [], "refused_pids": []}
    try:
        target = os.stat(run_dir / RUN_LOCK)
    except OSError:
        return {"stopped": False, "status": "refused", "reason": "run_lock_unreadable", "signalled_pids": [], "refused_pids": []}

    signalled_pids: list[int] = []
    refused_pids: list[int] = []
    if cgroup_path is not None:
        ok, reason = _verify_and_kill_cgroup(cgroup_path, target, proc_root=proc_root)
        if not ok:
            return {"stopped": False, "status": "refused", "reason": reason, "signalled_pids": [], "refused_pids": []}
        started = time.monotonic()
        while lock_state(run_dir) == "held":
            if time.monotonic() - started >= TERM_GRACE_SECONDS + KILL_WAIT_SECONDS:
                return {"stopped": False, "status": "timeout", "reason": "cgroup_wait_timeout",
                        "signalled_pids": [], "refused_pids": []}
            time.sleep(0.05)
        return {"stopped": True, "status": "freed", "reason": None, "signalled_pids": [], "refused_pids": []}

    started = time.monotonic()
    asked: set[int] = set()
    while lock_state(run_dir) == "held":
        elapsed = time.monotonic() - started
        if elapsed >= TERM_GRACE_SECONDS + KILL_WAIT_SECONDS:
            return {"stopped": False, "status": "timeout", "reason": "stop_wait_timeout",
                    "signalled_pids": sorted(set(signalled_pids)), "refused_pids": sorted(set(refused_pids))}
        sig = signal.SIGTERM if elapsed < TERM_GRACE_SECONDS else signal.SIGKILL
        try:
            current_target = os.stat(run_dir / RUN_LOCK)
        except OSError:
            return {"stopped": False, "status": "refused", "reason": "run_lock_unreadable",
                    "signalled_pids": sorted(set(signalled_pids)), "refused_pids": sorted(set(refused_pids))}
        if (current_target.st_dev, current_target.st_ino) != (target.st_dev, target.st_ino):
            return {"stopped": False, "status": "refused", "reason": "run_lock_replaced",
                    "signalled_pids": sorted(set(signalled_pids)), "refused_pids": sorted(set(refused_pids))}
        pids = holders(run_dir, proc_root=proc_root)
        if not pids:
            return {"stopped": False, "status": "refused", "reason": "holder_unverified",
                    "signalled_pids": sorted(set(signalled_pids)), "refused_pids": sorted(set(refused_pids))}
        sent_any = False
        for pid in pids:
            if sig == signal.SIGTERM and pid in asked:
                sent_any = True
                continue
            outcome = _signal_holder_verified(pid, current_target, sig, proc_root=proc_root)
            if outcome == "sent":
                asked.add(pid)
                signalled_pids.append(pid)
                sent_any = True
            elif outcome == "gone":
                sent_any = True
            else:
                refused_pids.append(pid)
        if not sent_any:
            return {"stopped": False, "status": "refused", "reason": "identity_unverified",
                    "signalled_pids": sorted(set(signalled_pids)), "refused_pids": sorted(set(refused_pids))}
        time.sleep(0.05)
    return {"stopped": True, "status": "freed", "reason": None,
            "signalled_pids": sorted(set(signalled_pids)), "refused_pids": sorted(set(refused_pids))}


def stop(run_dir: Path, *, cgroup_path: Path | None = None, proc_root: Path = Path("/proc")) -> bool:
    """Explicit user Stop helper delegating strictly to ``stop_verified`` (never bare numeric ``os.kill``)."""
    return bool(stop_verified(run_dir, cgroup_path=cgroup_path, proc_root=proc_root)["stopped"])
