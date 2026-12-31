"""Whole-tree pause/resume via dedicated delegated per-job cgroup v2 only (spec 522, Slice 2).

Strict safety contract:
- Never uses two-scan ``pidfd`` fallbacks, ``/proc`` scanning pause fallbacks, ``flock`` as freeze proof,
  bare numeric ``os.kill``/``killpg``, or privilege escalation (``sudo``, setuid, ``CAP_SYS_ADMIN`` helpers).
- Places only the job/tool tree (excluding wrapper, backend, ``serve``, and unrelated jobs) in a dedicated,
  already-delegated per-job leaf cgroup v2 when writable without privilege escalation.
- Verifies exclusive owned membership (no foreign processes, no controller PIDs, no child cgroups, no escape
  to sibling cgroups, no symlink/inode replacement).
- Freeze writes ``1`` to ``cgroup.freeze`` and confirms ``frozen 1`` in ``cgroup.events`` (rolling back to
  ``0`` on unconfirmed freeze). Resume writes ``0`` and confirms ``frozen 0``.
- On any refusal, leaves the calculation running untouched and emits an explicit, sanitized Italian Slack
  alert via ``scripts/relay_continuity_notify.py::Notifier``.

Stdlib only.
"""

from __future__ import annotations

import contextlib
import importlib.util
import os
import re
import stat
import sys
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DEFAULT_CGROUP_ROOT = Path("/sys/fs/cgroup")
CGROUP_PARENT_ENV = "JARVISOS_DELEGATED_CGROUP_V2"
LEAF_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
DEFAULT_CONFIRM_TIMEOUT_S = 2.0
POLL_INTERVAL_S = 0.02

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_TOKEN_PREFIX_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pous]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,})")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(api[_ -]?key|apikey|access_token|refresh_token|token|password|passwd|secret(?:_key)?|private_key|authorization)"
    r"\s*([:=])\s*(?:\"(?:[^\"\\]|\\.)*\"?|'(?:[^'\\]|\\.)*'?|[^\s,;'\"]+)"
)
_PATH_TEXT_RE = re.compile(
    r"(?:[A-Za-z]:[\\/][^\s'\"]+|\\\\[^\s'\"]+|"
    r"(?<![A-Za-z0-9._-])/(?:[^\s'\"/]+/)+[^\s'\"]*|"
    r"(?<![A-Za-z0-9._-])/[A-Za-z0-9._-]+(?![A-Za-z0-9._/-]))"
)
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")

PAUSE_UNSUPPORTED_REASONS_IT: dict[str, str] = {
    "cgroup_v2_unavailable": "cgroup v2 non disponibile su questo host",
    "cgroup_v2_not_delegated": "nessun cgroup v2 dedicato già delegato per il job (nessuna escalation dei privilegi tentata)",
    "cgroup_v2_not_writable": "cgroup v2 non scrivibile senza privilegi elevati",
    "cgroup_freeze_unavailable": "controllo cgroup.freeze o cgroup.events non disponibile",
    "cgroup_freeze_unwritable": "cgroup.freeze non scrivibile senza privilegi elevati",
    "cgroup_freeze_unconfirmed": (
        "conferma frozen 1 in cgroup.events non ricevuta entro il tempo di verifica "
        "(possibile processo in stato non interrompibile)"
    ),
    "cgroup_not_leaf": "il cgroup del job non è una foglia isolata (rilevati sotto-cgroup)",
    "cgroup_foreign_member": "membership esclusiva non dimostrata (rilevato processo estraneo nel cgroup)",
    "cgroup_contains_controller": "il cgroup contiene un processo di controllo (wrapper, backend o servizio)",
    "cgroup_member_unverified": "impossibile verificare l'appartenenza esclusiva di tutti i processi del cgroup",
    "cgroup_escape_detected": "rilevato un processo del job fuori dal cgroup dedicato",
    "cgroup_symlink": "il percorso cgroup è un collegamento simbolico non fidato",
    "cgroup_replaced": "l'identità del cgroup dedicato è cambiata rispetto all'avvio",
    "cgroup_unreadable": "file di controllo del cgroup illeggibili",
    "cgroup_empty": "nessun processo attivo rilevato nel cgroup dedicato",
    "cgroup_job_mismatch": "nessun cgroup v2 dedicato associato in modo univoco al job",
    "cgroup_resume_unconfirmed": "conferma frozen 0 in cgroup.events non ricevuta entro il tempo di verifica",
    "cgroup_resume_unwritable": "impossibile scrivere 0 in cgroup.freeze per riprendere il job",
    "platform_unsupported": "sistema operativo senza supporto cgroup v2",
    "job_not_running": "il job non è in esecuzione attiva",
}


@dataclass
class JobCgroupHandle:
    """Metadata for one dedicated, delegated per-job leaf cgroup v2."""

    job_id: str
    leaf_path: Path
    parent_path: Path
    cgroup_root: Path
    relative_path: str
    inode: tuple[int, int] | None = None
    controller_pids: tuple[int, ...] = ()
    owner_root_pid: int | None = None
    owner_root_identity: dict[str, Any] | None = None
    run_lock_target: tuple[int, int] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "cgroup_path": str(self.leaf_path),
            "cgroup_parent": str(self.parent_path),
            "cgroup_root": str(self.cgroup_root),
            "cgroup_relative_path": self.relative_path,
            "cgroup_inode": list(self.inode) if self.inode is not None else None,
            "controller_pids": list(self.controller_pids),
            "owner_root_pid": self.owner_root_pid,
            "owner_root_identity": dict(self.owner_root_identity) if self.owner_root_identity else None,
            "run_lock_target": list(self.run_lock_target) if self.run_lock_target is not None else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> JobCgroupHandle | None:
        raw_leaf = data.get("cgroup_path")
        raw_parent = data.get("cgroup_parent")
        raw_root = data.get("cgroup_root")
        job_id = data.get("job_id") or data.get("id")
        rel = data.get("cgroup_relative_path")
        if not all(isinstance(v, str) and v for v in (raw_leaf, raw_parent, raw_root, job_id, rel)):
            return None
        raw_inode = data.get("cgroup_inode")
        inode: tuple[int, int] | None = None
        if isinstance(raw_inode, (list, tuple)) and len(raw_inode) == 2 and all(type(x) is int for x in raw_inode):
            inode = (raw_inode[0], raw_inode[1])
        raw_target = data.get("run_lock_target")
        lock_target: tuple[int, int] | None = None
        if isinstance(raw_target, (list, tuple)) and len(raw_target) == 2 and all(type(x) is int for x in raw_target):
            lock_target = (raw_target[0], raw_target[1])
        controllers = tuple(int(p) for p in (data.get("controller_pids") or ()) if type(p) is int and p > 0)
        raw_root_pid = data.get("owner_root_pid")
        owner_root_pid = raw_root_pid if type(raw_root_pid) is int and raw_root_pid > 0 else None
        raw_ident = data.get("owner_root_identity")
        owner_root_identity = dict(raw_ident) if isinstance(raw_ident, dict) else None
        return cls(
            job_id=job_id,
            leaf_path=Path(raw_leaf),
            parent_path=Path(raw_parent),
            cgroup_root=Path(raw_root),
            relative_path=rel,
            inode=inode,
            controller_pids=controllers,
            owner_root_pid=owner_root_pid,
            owner_root_identity=owner_root_identity,
            run_lock_target=lock_target,
        )


def now_utc() -> datetime:
    return datetime.now(UTC)


def now_iso() -> str:
    return now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")


def current_boot_id(proc_root: Path = Path("/proc")) -> str | None:
    try:
        value = (proc_root / "sys/kernel/random/boot_id").read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None
    return value or None


def _leaf_name(job_id: str) -> str | None:
    candidate = f"job-{job_id}"
    if not LEAF_NAME_RE.fullmatch(candidate) or ".." in candidate:
        return None
    return candidate


def _is_cgroup2_mounted(cgroup_root: Path, proc_mounts: Path = Path("/proc/mounts")) -> bool:
    target = os.path.normpath(str(cgroup_root))
    try:
        lines = proc_mounts.read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return False
    for line in lines:
        parts = line.split()
        if len(parts) >= 3 and os.path.normpath(parts[1]) == target and parts[2] == "cgroup2":
            return True
    return False


def _no_symlink_components(path: Path, stop_at: Path) -> bool:
    """True when ``path`` and every directory up to and including ``stop_at`` exist without symlinks."""
    stop_norm = os.path.normpath(str(stop_at))
    current = Path(os.path.normpath(str(path)))
    while True:
        try:
            st = os.lstat(current)
        except OSError:
            return False
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            return False
        if os.path.normpath(str(current)) == stop_norm:
            return True
        if current == current.parent:
            return False
        current = current.parent


def _is_regular_non_symlink(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode)


def _read_text_nofollow(path: Path) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(fd, encoding="ascii", errors="replace") as handle:
            return handle.read()
    except OSError:
        return None


def _write_text_nofollow(path: Path, content: str) -> str | None:
    """Write ``content`` without following symlinks. Returns None on success else reason code."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except PermissionError:
        return "permission"
    except OSError:
        return "io"
    try:
        payload = content.encode("ascii")
        written = os.write(fd, payload)
        if written != len(payload):
            return "io"
        return None
    except PermissionError:
        return "permission"
    except OSError:
        return "io"
    finally:
        os.close(fd)


def create_delegated_leaf(
    job_id: str,
    *,
    delegated_parent: Path | str | None = None,
    cgroup_root: Path = DEFAULT_CGROUP_ROOT,
    controller_pids: Iterable[int] = (),
    require_cgroup2_fs: bool | None = None,
    proc_mounts: Path = Path("/proc/mounts"),
) -> tuple[JobCgroupHandle | None, str | None]:
    """Create a dedicated per-job leaf cgroup v2 under an already-delegated parent without privilege escalation."""
    if not sys.platform.startswith("linux"):
        return None, "platform_unsupported"
    leaf_name = _leaf_name(job_id)
    if leaf_name is None:
        return None, "cgroup_job_mismatch"
    if delegated_parent is None:
        env_val = os.environ.get(CGROUP_PARENT_ENV, "").strip()
        if not env_val:
            return None, "cgroup_v2_not_delegated"
        parent = Path(env_val)
    else:
        parent = Path(delegated_parent)
    if not parent.is_absolute() or not cgroup_root.is_absolute():
        return None, "cgroup_v2_not_delegated"

    root_norm = Path(os.path.normpath(str(cgroup_root)))
    parent_norm = Path(os.path.normpath(str(parent)))
    check_fs = (root_norm == DEFAULT_CGROUP_ROOT) if require_cgroup2_fs is None else require_cgroup2_fs
    if check_fs and (not root_norm.is_dir() or not _is_cgroup2_mounted(root_norm, proc_mounts)):
        return None, "cgroup_v2_unavailable"
    if parent_norm == root_norm or not parent_norm.is_relative_to(root_norm):
        return None, "cgroup_v2_not_delegated"
    if not os.path.lexists(parent_norm):
        return None, "cgroup_v2_unavailable"
    if not _no_symlink_components(parent_norm, root_norm):
        return None, "cgroup_symlink"
    if not os.access(parent_norm, os.W_OK | os.X_OK):
        return None, "cgroup_v2_not_writable"

    leaf = parent_norm / leaf_name
    if os.path.lexists(leaf):
        if os.path.islink(leaf):
            return None, "cgroup_symlink"
        return None, "cgroup_replaced"
    try:
        os.mkdir(leaf, 0o755)
    except PermissionError:
        return None, "cgroup_v2_not_writable"
    except OSError:
        return None, "cgroup_v2_unavailable"

    def _abort(reason: str) -> tuple[None, str]:
        with contextlib.suppress(OSError):
            os.rmdir(leaf)
        return None, reason

    if not _no_symlink_components(leaf, root_norm):
        return _abort("cgroup_symlink")
    try:
        if any(entry.is_dir(follow_symlinks=False) for entry in os.scandir(leaf)):
            return _abort("cgroup_not_leaf")
    except OSError:
        return _abort("cgroup_unreadable")
    procs_file = leaf / "cgroup.procs"
    freeze_file = leaf / "cgroup.freeze"
    events_file = leaf / "cgroup.events"
    if not all(_is_regular_non_symlink(f) for f in (procs_file, freeze_file, events_file)):
        return _abort("cgroup_freeze_unavailable")
    if not os.access(freeze_file, os.W_OK):
        return _abort("cgroup_freeze_unwritable")
    if not os.access(events_file, os.R_OK) or not os.access(procs_file, os.R_OK):
        return _abort("cgroup_unreadable")
    try:
        st = os.lstat(leaf)
    except OSError:
        return _abort("cgroup_unreadable")

    rel = "/" + leaf.relative_to(root_norm).as_posix()
    controllers = tuple(sorted({int(p) for p in controller_pids if type(p) is int and p > 0}))
    return (
        JobCgroupHandle(
            job_id=job_id,
            leaf_path=leaf,
            parent_path=parent_norm,
            cgroup_root=root_norm,
            relative_path=rel,
            inode=(st.st_dev, st.st_ino),
            controller_pids=controllers,
        ),
        None,
    )


def open_procs_fd(leaf_path: Path) -> int:
    """Open ``cgroup.procs`` write-only with ``O_CLOEXEC | O_NOFOLLOW`` for pre-exec child enrollment."""
    return os.open(leaf_path / "cgroup.procs", os.O_WRONLY | os.O_CLOEXEC | os.O_NOFOLLOW)


def _read_cgroup_procs(leaf_path: Path) -> tuple[list[int] | None, str | None]:
    raw = _read_text_nofollow(leaf_path / "cgroup.procs")
    if raw is None:
        return None, "cgroup_unreadable"
    pids: list[int] = []
    for line in raw.splitlines():
        text = line.strip()
        if not text:
            continue
        if not text.isdigit():
            return None, "cgroup_unreadable"
        pid = int(text)
        if pid <= 0:
            return None, "cgroup_unreadable"
        pids.append(pid)
    return sorted(set(pids)), None


def enroll_pid(
    handle: JobCgroupHandle,
    pid: int,
    *,
    identity: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Enroll a single job/tool root PID (never wrapper/backend/serve) into the dedicated leaf cgroup."""
    forbidden = {os.getpid(), os.getppid(), *handle.controller_pids}
    if pid <= 1 or pid in forbidden:
        return False, "cgroup_contains_controller"
    err = _write_text_nofollow(handle.leaf_path / "cgroup.procs", f"{pid}\n")
    if err == "permission":
        return False, "cgroup_v2_not_writable"
    if err is not None:
        return False, "cgroup_unreadable"
    handle.owner_root_pid = pid
    if identity is not None:
        handle.owner_root_identity = dict(identity)
    return True, None


def _proc_stat_info(pid: int, proc_root: Path) -> tuple[int, int] | None:
    """Return ``(ppid, starttime)`` from ``/proc/<pid>/stat``, or None if unreadable."""
    try:
        text = (proc_root / str(pid) / "stat").read_text(encoding="ascii", errors="replace")
        fields = text.rsplit(")", 1)[1].split()
        return int(fields[1]), int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def _proc_identity_fields(pid: int, proc_root: Path) -> tuple[int, int, str | None, str | None] | None:
    """Return ``(ppid, starttime, pid_namespace, boot_id)``; ``ppid`` and ``starttime`` must be readable."""
    st = _proc_stat_info(pid, proc_root)
    if st is None:
        return None
    ppid, starttime = st
    try:
        pid_ns = os.readlink(proc_root / str(pid) / "ns/pid")
    except OSError:
        pid_ns = None
    boot_id = current_boot_id(proc_root)
    return ppid, starttime, pid_ns, boot_id


def _proc_cgroup_v2_path(pid: int, proc_root: Path) -> str | None:
    try:
        lines = (proc_root / str(pid) / "cgroup").read_text(encoding="ascii", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("0::"):
            return line[3:].strip()
    return None


def _holds_lock_target(pid: int, target: tuple[int, int], proc_root: Path) -> bool:
    fdinfo_dir = proc_root / str(pid) / "fdinfo"
    try:
        descriptors = os.listdir(fdinfo_dir)
    except OSError:
        return False
    for fd in descriptors:
        try:
            opened = os.stat(proc_root / str(pid) / "fd" / fd)
            if (opened.st_dev, opened.st_ino) != target:
                continue
            with open(fdinfo_dir / fd, encoding="ascii", errors="replace") as stream:
                if any(line.startswith("lock:") and " FLOCK " in line for line in stream):
                    return True
        except OSError:
            continue
    return False


def _validate_leaf_structure(handle: JobCgroupHandle) -> str | None:
    root_norm = Path(os.path.normpath(str(handle.cgroup_root)))
    parent_norm = Path(os.path.normpath(str(handle.parent_path)))
    leaf_norm = Path(os.path.normpath(str(handle.leaf_path)))
    if not leaf_norm.is_absolute() or leaf_norm == root_norm or leaf_norm == parent_norm:
        return "cgroup_job_mismatch"
    if not leaf_norm.is_relative_to(root_norm) or not leaf_norm.is_relative_to(parent_norm):
        return "cgroup_job_mismatch"
    expected_name = _leaf_name(handle.job_id)
    if expected_name is None or leaf_norm.name != expected_name:
        return "cgroup_job_mismatch"
    if not os.path.lexists(leaf_norm):
        return "cgroup_v2_unavailable"
    if not _no_symlink_components(leaf_norm, root_norm):
        return "cgroup_symlink"
    try:
        st = os.lstat(leaf_norm)
    except OSError:
        return "cgroup_unreadable"
    if handle.inode is not None and (st.st_dev, st.st_ino) != handle.inode:
        return "cgroup_replaced"
    try:
        if any(entry.is_dir(follow_symlinks=False) for entry in os.scandir(leaf_norm)):
            return "cgroup_not_leaf"
    except OSError:
        return "cgroup_unreadable"
    for name in ("cgroup.procs", "cgroup.freeze", "cgroup.events"):
        if not _is_regular_non_symlink(leaf_norm / name):
            return "cgroup_freeze_unavailable"
    return None


def verify_exclusive_membership(
    handle: JobCgroupHandle,
    *,
    proc_root: Path = Path("/proc"),
    check_proc_cgroup: bool | None = None,
    known_owned: Iterable[tuple[int, int]] = (),
) -> tuple[bool, str | None, list[int]]:
    """Verify the leaf cgroup belongs exclusively to this job with no foreign members or escapes."""
    struct_err = _validate_leaf_structure(handle)
    if struct_err is not None:
        return False, struct_err, []

    pids, read_err = _read_cgroup_procs(handle.leaf_path)
    if read_err is not None or pids is None:
        return False, read_err or "cgroup_unreadable", []
    if not pids:
        return False, "cgroup_empty", []

    forbidden = {os.getpid(), os.getppid(), *handle.controller_pids}
    if any(pid in forbidden for pid in pids):
        return False, "cgroup_contains_controller", pids

    do_proc_cgroup = (
        Path(os.path.normpath(str(handle.cgroup_root))) == DEFAULT_CGROUP_ROOT
        if check_proc_cgroup is None
        else check_proc_cgroup
    )
    if do_proc_cgroup:
        for pid in pids:
            actual_cg = _proc_cgroup_v2_path(pid, proc_root)
            if actual_cg is None:
                return False, "cgroup_member_unverified", pids
            if actual_cg != handle.relative_path:
                return False, "cgroup_escape_detected", pids
        if handle.owner_root_pid is not None and handle.owner_root_pid not in pids:
            owner_info = _proc_identity_fields(handle.owner_root_pid, proc_root)
            if owner_info is not None:
                ident = handle.owner_root_identity or {}
                exp_start = ident.get("pid_start")
                if exp_start is None or owner_info[1] == exp_start:
                    owner_cg = _proc_cgroup_v2_path(handle.owner_root_pid, proc_root)
                    if owner_cg is not None and owner_cg != handle.relative_path:
                        return False, "cgroup_escape_detected", pids

    # Mode A: CFD run.lock FLOCK membership verification (liveness/membership ONLY, never freeze proof).
    if handle.run_lock_target is not None:
        for pid in pids:
            if not _holds_lock_target(pid, handle.run_lock_target, proc_root):
                return False, "cgroup_foreign_member", pids
        return True, None, pids

    # Mode B: Job/tool root identity + intra-cgroup ancestry verification.
    if handle.owner_root_pid is None and not known_owned:
        return False, "cgroup_member_unverified", pids
    ident = handle.owner_root_identity or {}
    exp_start = ident.get("pid_start")
    exp_ns = ident.get("pid_namespace")
    exp_boot = ident.get("boot_id")

    proc_info: dict[int, tuple[int, int, str | None, str | None]] = {}
    for pid in pids:
        info = _proc_identity_fields(pid, proc_root)
        if info is None:
            return False, "cgroup_member_unverified", pids
        if exp_ns is not None and info[2] != exp_ns:
            return False, "cgroup_foreign_member", pids
        if exp_boot is not None and info[3] != exp_boot:
            return False, "cgroup_foreign_member", pids
        proc_info[pid] = info

    owned: set[int] = set()
    if handle.owner_root_pid is not None and handle.owner_root_pid in proc_info:
        actual_start = proc_info[handle.owner_root_pid][1]
        if exp_start is not None and actual_start != exp_start:
            return False, "cgroup_foreign_member", pids
        owned.add(handle.owner_root_pid)
    for known_pid, known_start in known_owned:
        info = proc_info.get(known_pid)
        if info is not None and info[1] == known_start:
            owned.add(known_pid)
    if not owned:
        return False, "cgroup_member_unverified", pids

    changed = True
    while changed:
        changed = False
        for pid, (ppid, _start, _ns, _boot) in proc_info.items():
            if pid not in owned and ppid in owned:
                owned.add(pid)
                changed = True
    if set(pids) - owned:
        return False, "cgroup_foreign_member", pids
    return True, None, pids


def _read_frozen_event(events_path: Path) -> int | None:
    raw = _read_text_nofollow(events_path)
    if raw is None:
        return None
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == "frozen" and parts[1] in ("0", "1"):
            return int(parts[1])
    return None


def _wait_frozen(
    events_path: Path,
    expected: int,
    timeout_s: float,
    poll_s: float = POLL_INTERVAL_S,
) -> bool:
    deadline = time.monotonic() + max(timeout_s, 0.0)
    while True:
        if _read_frozen_event(events_path) == expected:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll_s)


def freeze_job_cgroup(
    handle: JobCgroupHandle,
    *,
    confirm_timeout_s: float = DEFAULT_CONFIRM_TIMEOUT_S,
    poll_s: float = POLL_INTERVAL_S,
    proc_root: Path = Path("/proc"),
    check_proc_cgroup: bool | None = None,
    known_owned: Iterable[tuple[int, int]] = (),
) -> dict[str, Any]:
    """Freeze a verified dedicated per-job leaf cgroup v2 and confirm ``frozen 1`` in ``cgroup.events``."""
    ok, reason, pids = verify_exclusive_membership(
        handle,
        proc_root=proc_root,
        check_proc_cgroup=check_proc_cgroup,
        known_owned=known_owned,
    )
    if not ok:
        return {
            "paused": False,
            "frozen": None,
            "frozen_confirmed": False,
            "pause_method": None,
            "pause_unsupported_reason": reason,
            "member_pids": pids,
        }
    freeze_path = handle.leaf_path / "cgroup.freeze"
    events_path = handle.leaf_path / "cgroup.events"
    err = _write_text_nofollow(freeze_path, "1")
    if err is not None:
        return {
            "paused": False,
            "frozen": None,
            "frozen_confirmed": False,
            "pause_method": None,
            "pause_unsupported_reason": "cgroup_freeze_unwritable" if err == "permission" else "cgroup_freeze_unavailable",
            "member_pids": pids,
        }
    if not _wait_frozen(events_path, 1, confirm_timeout_s, poll_s):
        # Best-effort thaw rollback so a refused pause never leaves the job wedged.
        with contextlib.suppress(OSError):
            _write_text_nofollow(freeze_path, "0")
        return {
            "paused": False,
            "frozen": _read_frozen_event(events_path),
            "frozen_confirmed": False,
            "pause_method": None,
            "pause_unsupported_reason": "cgroup_freeze_unconfirmed",
            "member_pids": pids,
        }
    return {
        "paused": True,
        "frozen": 1,
        "frozen_confirmed": True,
        "pause_method": "cgroup_v2",
        "pause_unsupported_reason": None,
        "member_pids": pids,
        "paused_at_mono": time.monotonic(),
        "paused_at": now_iso(),
        "boot_id": current_boot_id(proc_root),
    }


def resume_job_cgroup(
    handle: JobCgroupHandle,
    *,
    confirm_timeout_s: float = DEFAULT_CONFIRM_TIMEOUT_S,
    poll_s: float = POLL_INTERVAL_S,
    proc_root: Path = Path("/proc"),
    check_proc_cgroup: bool | None = None,
    known_owned: Iterable[tuple[int, int]] = (),
) -> dict[str, Any]:
    """Thaw a verified dedicated per-job leaf cgroup v2 and confirm ``frozen 0`` in ``cgroup.events``."""
    struct_err = _validate_leaf_structure(handle)
    if struct_err is not None:
        return {"resumed": False, "frozen": None, "frozen_confirmed": False, "reason": struct_err, "member_pids": []}
    pids, read_err = _read_cgroup_procs(handle.leaf_path)
    if read_err is not None or pids is None:
        return {
            "resumed": False,
            "frozen": None,
            "frozen_confirmed": False,
            "reason": read_err or "cgroup_unreadable",
            "member_pids": [],
        }
    if pids:
        ok, reason, verified_pids = verify_exclusive_membership(
            handle,
            proc_root=proc_root,
            check_proc_cgroup=check_proc_cgroup,
            known_owned=known_owned,
        )
        if not ok:
            return {
                "resumed": False,
                "frozen": _read_frozen_event(handle.leaf_path / "cgroup.events"),
                "frozen_confirmed": False,
                "reason": reason,
                "member_pids": verified_pids,
            }
    freeze_path = handle.leaf_path / "cgroup.freeze"
    events_path = handle.leaf_path / "cgroup.events"
    err = _write_text_nofollow(freeze_path, "0")
    if err is not None:
        return {
            "resumed": False,
            "frozen": _read_frozen_event(events_path),
            "frozen_confirmed": False,
            "reason": "cgroup_resume_unwritable" if err == "permission" else "cgroup_freeze_unavailable",
            "member_pids": pids,
        }
    if not _wait_frozen(events_path, 0, confirm_timeout_s, poll_s):
        return {
            "resumed": False,
            "frozen": _read_frozen_event(events_path),
            "frozen_confirmed": False,
            "reason": "cgroup_resume_unconfirmed",
            "member_pids": pids,
        }
    return {
        "resumed": True,
        "frozen": 0,
        "frozen_confirmed": True,
        "reason": None,
        "member_pids": pids,
        "resumed_at_mono": time.monotonic(),
        "resumed_at": now_iso(),
        "boot_id": current_boot_id(proc_root),
    }


def cleanup_job_cgroup(handle: JobCgroupHandle) -> bool:
    """Remove an empty, still-matching per-job leaf cgroup directory without signalling anything."""
    if _validate_leaf_structure(handle) is not None:
        return False
    pids, err = _read_cgroup_procs(handle.leaf_path)
    if err is not None or pids:
        return False
    try:
        os.rmdir(handle.leaf_path)
        return True
    except OSError:
        return False


def sanitize_alert_field(value: Any) -> str:
    """Strip secrets, absolute paths, private IPs, and Slack control characters from alert text."""
    text = str(value or "")
    text = _BEARER_RE.sub("Bearer [redacted]", text)
    text = _TOKEN_PREFIX_RE.sub("[redacted]", text)
    text = _SECRET_ASSIGN_RE.sub(r"\1\2[redacted]", text)
    text = _PATH_TEXT_RE.sub("<path>", text)
    text = _IPV4_RE.sub("<ip>", text)
    text = text.replace("<", "‹").replace(">", "›").replace("@", "(at)").replace("\r", " ").replace("\n", " ")
    return " ".join(text.split())


def format_pause_unsupported_alert_it(
    job_id: str,
    reason_code: str,
    *,
    label: str | None = None,
    timing: dict[str, Any] | None = None,
    checkpoint_note: str | None = None,
) -> str:
    """Compose a sanitized Italian Slack alert explaining why whole-tree pause was safely refused."""
    safe_id = sanitize_alert_field(job_id) or "job"
    safe_label = sanitize_alert_field(label) if label else safe_id
    safe_reason_code = sanitize_alert_field(reason_code) or "cgroup_v2_unavailable"
    reason_it = PAUSE_UNSUPPORTED_REASONS_IT.get(
        reason_code,
        "verifica del cgroup v2 dedicato non superata",
    )
    lines = [
        f"Avviso calcolo: pausa dell'intero albero non supportata per {safe_label} ({safe_id}).",
        f"Motivo: {reason_it} ({safe_reason_code}).",
        "Stato: il calcolo prosegue in sicurezza senza alcuna interruzione né segnale inviato.",
        (
            "Nota: non viene usato alcun fallback di scansione /proc o pidfd né escalation dei privilegi; "
            "il lock flock non dimostra il congelamento dei processi."
        ),
    ]
    if isinstance(timing, dict):
        active = timing.get("active_elapsed_s")
        paused = timing.get("paused_elapsed_s")
        gap = timing.get("unobserved_gap_s")
        active_txt = f"{active:g}s" if isinstance(active, (int, float)) else "n/d"
        paused_txt = f"{paused:g}s" if isinstance(paused, (int, float)) else "0s"
        gap_txt = f"{gap:g}s" if isinstance(gap, (int, float)) else "0s"
        lines.append(f"Tempi misurati: attivo {active_txt}, in pausa {paused_txt}, non osservato {gap_txt}.")
    checkpoint_alt = (
        sanitize_alert_field(checkpoint_note)
        if checkpoint_note
        else "Pausa cooperativa tramite checkpoint verificato (solo se supportata e dimostrata per il solver)."
    )
    lines.extend(
        [
            "Alternative disponibili:",
            f"1. {checkpoint_alt}",
            "2. Continuare l'osservazione del calcolo attivo senza intervenire.",
            "3. Arresto esplicito dell'utente (Stop) tramite il proprietario verificato.",
        ]
    )
    return "\n".join(lines)


def _load_notify_module() -> Any | None:
    if "relay_continuity_notify" in sys.modules:
        return sys.modules["relay_continuity_notify"]
    notify_path = Path(__file__).resolve().parent / "relay_continuity_notify.py"
    if not notify_path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("relay_continuity_notify", notify_path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules["relay_continuity_notify"] = module
        spec.loader.exec_module(module)
        return module
    except Exception:  # noqa: BLE001 - alert helper must never crash a live calculation
        return None


def emit_pause_unsupported_alert(
    job_id: str,
    reason_code: str,
    *,
    label: str | None = None,
    timing: dict[str, Any] | None = None,
    checkpoint_note: str | None = None,
    notifier: Any | None = None,
    notify_sender: Callable[[str], str | None] | None = None,
    notify_log: Callable[[str], None] | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Emit the explicit sanitized Italian unsupported-pause alert via ``relay_continuity_notify.Notifier``."""
    text = format_pause_unsupported_alert_it(
        job_id,
        reason_code,
        label=label,
        timing=timing,
        checkpoint_note=checkpoint_note,
    )
    active_notifier = notifier
    if active_notifier is None and notify_sender is not None:
        notify_mod = _load_notify_module()
        if notify_mod is not None and hasattr(notify_mod, "Notifier"):
            state: dict[str, Any] = {"notify": {"sent": {}, "window": []}}
            active_notifier = notify_mod.Notifier(
                state,
                sender=notify_sender,
                log=notify_log or (lambda _msg: None),
            )
    if active_notifier is None:
        return False, text
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", str(job_id))
    safe_reason = re.sub(r"[^A-Za-z0-9._-]", "_", str(reason_code))
    kind = f"alert|pause_unsupported|{safe_id}|{safe_reason}"
    try:
        sent = bool(active_notifier.send_text(kind, text, now or now_utc()))
    except Exception:  # noqa: BLE001 - notification failure must never stop or disturb live compute
        sent = False
    return sent, text
