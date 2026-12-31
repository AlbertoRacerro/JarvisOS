#!/usr/bin/env python3
"""Durable registered jobs (spec 218): long, bounded, attributable work whose lifetime is not a coordinator turn.

The mission owner's reaper stops everything a finished turn left running (spec 195). A job registered here is the
one exception: its wrapper process records who asked for it, under which authority, from which commit and inputs,
and optional soft warning thresholds, and the reaper leaves that process tree alone while the record proves it is
still that wrapper or its surviving child. The wrapper tracks honest monotonic elapsed time and explicit user
cancellation (no clock-triggered destructive stops, even opt-in) and records the exit, so no turn and no owner tick
has to watch it. A later turn reads the result with `list`/`show`/`log`.

Compute jobs are launched by the job service (`serve`, its own systemd unit in the same sandbox) when it is up, so they
outlive a restart of the owner; workers, and every job without that service, live in the owner's process namespace.
Missing wrappers are never solver outcomes; a wrapper in another namespace is judged by the sign of life it writes.
Stdlib only.

For CPU-only work, use `start --job-type compute --cores N --gpus 0 -- COMMAND`.
Core and GPU values reserve admission capacity; they do not enforce OS CPU or GPU limits.
An unqualified legacy compute start reserves the full host conservatively.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


def _sibling(name: str) -> Any:
    # Callers load this file by path (relay_continuity_common.load_sibling), so scripts/ may not be on sys.path.
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / f"{name}.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


vault_guard = _sibling("vault_guard")
cgroup_pause = _sibling("cgroup_pause")

SCHEMA = "relay-jobs.v1"
DEFAULT_CONTROL = Path.home() / "jarvis-control" / "work" / "continuity"
ID_RE = re.compile(r"j-\d{8}T\d{6}Z-[0-9a-f]{6}")
ACTIVE = ("starting", "running")
UNRESOLVED = ("orphaned", "unknown")
TERMINAL = ("succeeded", "failed", "cancelled", "timeout", "interrupted", "lost")
MAX_WORKERS = 4  # maintainer, 2026-12-23: more in parallel burn a whole quota window in an hour
MAX_RUNNING = 4
MAX_CORES = 8  # maintainer, 2026-12-28: calculations share a third of the PC, which stays usable; the unit enforces it
MAX_GPUS = 1
MAX_WALL_HOURS = 24.0
STOP_GRACE = 30.0  # seconds a job gets to exit on SIGTERM before SIGKILL
POLL = 2.0
LOST_GRACE = timedelta(minutes=15)
BEAT_EVERY = 5.0
BEAT_LIMIT = 180.0  # seconds without a sign of life after which a job in a hidden sandbox is gone
RUNNER_BEAT_LIMIT = 15.0
SETTLE_RETRY_S = 30.0
RUNNER_CLAIM_S = 20  # shorter than the 30 s a `starting` record counts as active: a job given up is never started late
LABEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.:/+-]{0,79}")
POOL_RE = re.compile(r"[a-z][a-z0-9_-]*")
SESSION_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
RESUME_WITHIN = timedelta(hours=24)
RESUMED = "usage limit reset; resumes "


def control_root() -> Path:
    return Path(os.environ.get("RELAY_CONTINUITY_DIR", DEFAULT_CONTROL)).expanduser()


def jobs_dir(root: Path | None = None) -> Path:
    return (root or control_root()) / "jobs"


def allowed_roots() -> tuple[Path, ...]:
    home = Path.home()
    return (home / "src", home / "jarvis-control" / "work")


def now_utc() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def pid_start(pid: int, proc_root: Path = Path("/proc")) -> int | None:
    try:
        return int((proc_root / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "x", encoding="utf-8") as handle:
            json.dump(data, handle, indent=1, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def timing_path(job_id: str, root: Path | None = None) -> Path:
    if not ID_RE.fullmatch(job_id):
        raise ValueError(f"not a job id: {job_id!r}")
    return jobs_dir(root) / f"{job_id}.timing.json"


def read_timing(job_id: str, root: Path | None = None) -> dict[str, Any]:
    """Read the monotonic timing sidecar, or report legacy wall-clock uncertainty without fabricating elapsed time."""
    path = timing_path(job_id, root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("clock_basis") == "CLOCK_MONOTONIC":
            return {**data, "timing_source": "monotonic_sidecar"}
    except (OSError, ValueError):
        pass
    job = load(job_id, root) or {}
    return {
        "timing_source": "legacy_wall_clock_estimate",
        "clock_basis": None,
        "active_elapsed_s": None,
        "paused_elapsed_s": 0.0,
        "unobserved_gap_s": 0.0,
        "started_at": job.get("started_at") or job.get("created_at"),
        "last_observed_at": job.get("ended_at") or job.get("started_at") or job.get("created_at"),
        "ended_at": job.get("ended_at"),
    }


def write_timing(job_id: str, timing: dict[str, Any], root: Path | None = None) -> None:
    """Atomically persist the honest timing sidecar (temp + fsync + os.replace)."""
    payload: dict[str, Any] = {
        "clock_basis": "CLOCK_MONOTONIC",
        "active_elapsed_s": timing.get("active_elapsed_s"),
        "paused_elapsed_s": float(timing.get("paused_elapsed_s") or 0.0),
        "unobserved_gap_s": float(timing.get("unobserved_gap_s") or 0.0),
        "started_at": timing.get("started_at"),
        "last_observed_at": timing.get("last_observed_at"),
        "ended_at": timing.get("ended_at"),
    }
    for key in ("pause_started_mono", "pause_started_at", "pause_boot_id", "run_started_mono", "run_boot_id"):
        if timing.get(key) is not None:
            payload[key] = timing[key]
    write_json_atomic(timing_path(job_id, root), payload)


def _update_timing(job_id: str, root: Path | None = None, **updates: Any) -> dict[str, Any]:
    path = timing_path(job_id, root)
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(current, dict):
            current = {}
    except (OSError, ValueError):
        current = {}
    merged = {
        "clock_basis": "CLOCK_MONOTONIC",
        "active_elapsed_s": current.get("active_elapsed_s", 0.0),
        "paused_elapsed_s": float(current.get("paused_elapsed_s") or 0.0),
        "unobserved_gap_s": float(current.get("unobserved_gap_s") or 0.0),
        "started_at": current.get("started_at"),
        "last_observed_at": current.get("last_observed_at"),
        "ended_at": current.get("ended_at"),
        **{k: current[k] for k in ("pause_started_mono", "pause_started_at", "pause_boot_id", "run_started_mono", "run_boot_id") if k in current},
        **updates,
    }
    try:
        write_timing(job_id, merged, root)
    except OSError:
        pass
    return merged


def _read_timing_raw(job_id: str, root: Path | None = None) -> dict[str, Any]:
    try:
        data = json.loads(timing_path(job_id, root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _compute_active_elapsed(
    timing: dict[str, Any],
    now_mono: float,
    start_mono: float,
    boot_id: str | None,
) -> tuple[float, float, bool]:
    """Return ``(active_elapsed_s, total_paused_s, currently_paused)`` without counting paused time as active."""
    paused_done = float(timing.get("paused_elapsed_s") or 0.0)
    pause_mono = timing.get("pause_started_mono")
    pause_boot = timing.get("pause_boot_id")
    if isinstance(pause_mono, (int, float)) and (boot_id is None or pause_boot is None or pause_boot == boot_id):
        in_flight = max(now_mono - float(pause_mono), 0.0)
        frozen_active = timing.get("active_elapsed_s")
        if isinstance(frozen_active, (int, float)):
            return max(float(frozen_active), 0.0), paused_done + in_flight, True
        return max((float(pause_mono) - start_mono) - paused_done, 0.0), paused_done + in_flight, True
    return max((now_mono - start_mono) - paused_done, 0.0), paused_done, False


def job_path(job_id: str, root: Path | None = None) -> Path:
    if not ID_RE.fullmatch(job_id):
        raise ValueError(f"not a job id: {job_id!r}")
    return jobs_dir(root) / f"{job_id}.json"


def load(job_id: str, root: Path | None = None) -> dict[str, Any] | None:
    try:
        data = json.loads(job_path(job_id, root).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("schema") == SCHEMA and data.get("id") == job_id else None


def all_jobs(root: Path | None = None) -> list[dict[str, Any]]:
    found = []
    for path in sorted(jobs_dir(root).glob("j-*.json")):
        if (job := load(path.stem, root)) is not None:
            found.append(job)
    return found


def _worker_command_digest(argv: list[str]) -> str:
    return hashlib.sha256(json.dumps(argv, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _validated_worker_pool(job: dict[str, Any]) -> str | None:
    """Use admission evidence without consulting a mutable model catalog."""
    identity = job.get("worker_identity")
    argv = job.get("argv")
    if (job.get("job_type") != "worker" or job.get("worker_validated") is not True
            or not isinstance(identity, dict) or set(identity) != {"worker", "pool", "resolved_model", "argv_sha256"}
            or not isinstance(job.get("worker"), str) or not job["worker"]
            or job.get("cores") is not None or job.get("gpus") is not None
            or (job.get("resolved_model") is not None
                and (not isinstance(job["resolved_model"], str) or not job["resolved_model"].strip()))
            or not isinstance(identity.get("pool"), str) or not POOL_RE.fullmatch(identity["pool"])
            or not isinstance(argv, list) or not all(isinstance(arg, str) for arg in argv)
            or not isinstance(identity.get("argv_sha256"), str)
            or identity["worker"] != job["worker"] or identity["resolved_model"] != job.get("resolved_model")
            or identity["argv_sha256"] != _worker_command_digest(argv)):
        return None
    return identity["pool"]


# Cache only PID translations; every use revalidates identity. Missing mappings are
# rescanned at most once per 10 seconds, including when several readers poll a job.
_PID_CACHE: dict[tuple[str, str, int], tuple[float, int | None]] = {}
_VISIBLE_NAMESPACES: set[tuple[str, str, str]] = set()


def process_identity(pid: int, proc_root: Path = Path("/proc")) -> dict[str, Any]:
    base = proc_root / str(pid)
    try:
        return {"pid": pid, "pid_start": pid_start(pid, proc_root),
                "pid_namespace": os.readlink(base / "ns/pid"),
                "boot_id": (proc_root / "sys/kernel/random/boot_id").read_text().strip()}
    except OSError:
        return {"pid": pid, "pid_start": pid_start(pid, proc_root)}


def _matches(job: dict[str, Any], pid: int, proc_root: Path, *, child: bool = False) -> bool:
    identity = job.get("child", {}) if child else job
    if pid_start(pid, proc_root) != identity.get("pid_start") or identity.get("pid_start") is None:
        return False
    base = proc_root / str(pid)
    try:
        if identity.get("pid_namespace") and os.readlink(base / "ns/pid") != identity["pid_namespace"]:
            return False
        if identity.get("boot_id") and (proc_root / "sys/kernel/random/boot_id").read_text().strip() != identity["boot_id"]:
            return False
        if child:
            # Popen established lineage. Exec changes argv but preserves these
            # immutable kernel identifiers; cmdline must not revoke ownership.
            return bool(identity.get("pid_namespace") and identity.get("boot_id"))
        argv = (base / "cmdline").read_bytes().split(b"\0")
        # The script must be an argv element, not merely text embedded in another command.
        return any(Path(os.fsdecode(arg)).name == "relay_jobs.py" and argv[i + 1:i + 3] ==
                   [b"_run", job["id"].encode()] for i, arg in enumerate(argv))
    except (OSError, ValueError):
        return False


def _remember_namespace(identity: dict[str, Any], proc_root: Path) -> None:
    try:
        if identity.get("pid_namespace"):
            _VISIBLE_NAMESPACES.add((str(proc_root), os.readlink(proc_root / "self/ns/pid"), identity["pid_namespace"]))
    except OSError:
        return


def observed_pid(job: dict[str, Any], proc_root: Path = Path("/proc"), *, child: bool = False) -> int | None:
    identity = job.get("child", {}) if child else job
    pid = identity.get("pid")
    if not isinstance(pid, int) or not isinstance(identity.get("pid_start"), int):
        return None
    if _matches(job, pid, proc_root, child=child):
        _remember_namespace(identity, proc_root)
        return pid
    key = (str(proc_root), job["id"] + (":child" if child else ""), identity["pid_start"])
    stamp, cached = _PID_CACHE.get(key, (float("-inf"), None))
    if cached is not None and _matches(job, cached, proc_root, child=child):
        _remember_namespace(identity, proc_root)
        return cached
    if time.monotonic() - stamp < 10:
        return None
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            nspid = next(line.split()[1:] for line in (entry / "status").read_text().splitlines()
                         if line.startswith("NSpid:"))
        except (OSError, StopIteration):
            continue
        # NSpid alone never proves ownership: start time, namespace/boot (new
        # records) and the wrapper argv or child's pinned command must also match.
        if str(pid) in nspid and _matches(job, int(entry.name), proc_root, child=child):
            _remember_namespace(identity, proc_root)
            _PID_CACHE[key] = (time.monotonic(), int(entry.name))
            return int(entry.name)
    _PID_CACHE[key] = (time.monotonic(), None)
    return None


def _alive(pid: int, proc_root: Path) -> bool:
    try:
        return (proc_root / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except (OSError, IndexError):
        return False


def is_wrapper(job: dict[str, Any], proc_root: Path = Path("/proc")) -> bool:
    pid = observed_pid(job, proc_root)
    return pid is not None and _alive(pid, proc_root)


def _from_earlier_boot(job: dict[str, Any], proc_root: Path) -> bool:
    """No process survives a restart of the machine: another boot id proves the job is gone, in any namespace."""
    recorded = job.get("boot_id")
    if not isinstance(recorded, str) or not recorded.strip():
        return False
    try:
        current = (proc_root / "sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return False
    return bool(current) and current != recorded.strip()


def _write_beat(path: Path) -> None:
    """The kernel's monotonic clock is shared by every sandbox and stands still while the PC sleeps, unlike a date."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(f"{time.monotonic():020.3f}\n")
        os.replace(tmp, path)  # a reader never sees a half-written beat
    except OSError:  # a full disk, say: an ageing beat would call a live job lost, a missing one only says `unknown`
        for stale in (path, tmp):
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass


def _beat_age(path: Path) -> float | None:
    try:
        return max(time.monotonic() - float(path.read_text()), 0.0)
    except (OSError, ValueError):
        return None


def beat_path(job: dict[str, Any]) -> Path:
    return Path(str(job.get("log"))).with_suffix(".alive")


def effective_status(job: dict[str, Any], proc_root: Path = Path("/proc")) -> str:
    """Persistent outcomes prevail; absence never implies solver success/failure."""
    status = str(job.get("status"))
    if status not in ACTIVE + UNRESOLVED:
        return status
    if _from_earlier_boot(job, proc_root):
        return "lost"
    if is_wrapper(job, proc_root):
        return "running"
    child = observed_pid(job, proc_root, child=True)
    if child is not None and (_alive(child, proc_root) or _descendants(child, proc_root)):
        return "orphaned"
    if status == "starting":
        try:
            young = now_utc() - datetime.strptime(str(job.get("handed_at") or job.get("created_at")), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) < timedelta(seconds=30)
        except ValueError:
            young = False
        if young:
            return "starting"
    # A reader in another/hidden namespace cannot see the process: the sign of life its wrapper writes decides.
    # Records without one stay `unknown`, since absence alone proves nothing.
    if job.get("pid_namespace"):
        try:
            observer = os.readlink(proc_root / "self/ns/pid")
            hidden = observer != job["pid_namespace"] and (str(proc_root), observer, job["pid_namespace"]) not in _VISIBLE_NAMESPACES
        except OSError:
            hidden = True
        if hidden:
            age = _beat_age(beat_path(job)) if job.get("log") and job.get("boot_id") else None
            return "unknown" if age is None else "running" if age < BEAT_LIMIT else "lost"
    return "lost"


def parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        try:
            return datetime.fromisoformat(ts).astimezone(UTC)
        except ValueError:
            return None


def _is_stale_unknown(job: dict[str, Any], status: str, now: datetime) -> bool:
    """No clock-triggered deadline ends a job (spec 522), so an `unknown` record is never presumed dead on expiry."""
    del job, status, now
    return False


def live_roots(root: Path | None = None, proc_root: Path = Path("/proc")) -> set[int]:
    """Reaper exemptions are verified local process IDs, never stored namespace IDs."""
    roots = set()
    for job in all_jobs(root):
        if job.get("status") not in ACTIVE + UNRESOLVED:
            continue
        for child in (False, True):
            pid = observed_pid(job, proc_root, child=child)
            if pid is not None:
                if _alive(pid, proc_root):
                    roots.add(pid)
                elif child:
                    roots.update(_descendants(pid, proc_root))
    return roots


def _git_state(cwd: Path) -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return None
        return out.stdout.strip() if out.returncode == 0 else None
    head = git("rev-parse", "HEAD")
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"head": head, "dirty": None if status is None else bool(status)}


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            h.update(block)
    return "sha256:" + h.hexdigest()


def _within(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path == r or r in path.parents for r in (r.resolve() for r in roots))


def _path_arguments(argv: list[str]) -> list[str]:
    """Absolute paths named by a command, alone or as a --flag=/path value (spec 377)."""
    found = []
    for arg in argv:
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        if value.startswith(("/", "~")):
            found.append(value)
    return found


def ledger(kind: str, text: str, refs: dict[str, Any]) -> None:
    """Best effort: an attributable ledger line next to the job record (the record stays the authority)."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("devctx", Path(__file__).resolve().parent / "devctx.py")
        if spec is None or spec.loader is None:
            return
        devctx = sys.modules.get("devctx") or importlib.util.module_from_spec(spec)
        if "devctx" not in sys.modules:
            sys.modules["devctx"] = devctx
            spec.loader.exec_module(devctx)
        env = devctx.default_env(Path(refs.get("cwd") or "."))
        clean = {k: v for k, v in refs.items() if k in ("spec", "sha", "branch", "evidence") and v}
        devctx.append_entry(env, devctx.make_entry(env, kind, text, refs=clean, author=f"relay-jobs pid {os.getpid()}"))
    except Exception:  # noqa: BLE001 - the ledger line is a convenience, never a reason to fail the job
        pass


def start(argv: list[str], *, label: str, authority: str, cwd: Path, wall_hours: float | None = None,
          warn_after_s: float | None = None, spec: str | None = None,
          inputs: list[Path] | None = None, cores: int | None = None, root: Path | None = None,
          spawn: Callable[[list[str]], Any] | None = None, wait: float = 10.0, retry_reason: str | None = None,
          job_type: str | None = None, worker: str | None = None, resolved_model: str | None = None,
          gpus: int | None = None, outputs: list[str] | None = None) -> dict[str, Any]:
    """Register and launch one job. Raises ValueError on a refused request; returns the job record."""
    if not argv:
        raise ValueError("no command given")
    if outputs:
        if worker or len(outputs) > 8 or any(
            len(ref) > 200 or "/" not in ref or any(
                not re.fullmatch(r"[\w-][\w .-]*", part) or part.endswith((" ", "."))
                for part in ref.split("/")) for ref in outputs
        ):
            raise ValueError("expected up to eight compute output references in alias/file form")
    if not LABEL_RE.fullmatch(label):
        raise ValueError("label must be 1-80 characters of letters, digits, space and _.:/+-")
    if not authority.strip() or len(authority) > 300:
        raise ValueError("authority must name the spec/directive/ledger entry that authorizes this job (<= 300 chars)")
    if wall_hours is not None and (not (wall_hours > 0) or wall_hours == float("inf")):
        raise ValueError("wall-hours must be a positive finite number (warning threshold only; never kills)")
    if warn_after_s is not None and (not (warn_after_s > 0) or warn_after_s == float("inf")):
        raise ValueError("warn-after-s must be a positive finite number (warning threshold only; never kills)")
    effective_warn_s: float | None = (
        float(warn_after_s) if warn_after_s is not None else (float(wall_hours) * 3600.0 if wall_hours is not None else None)
    )
    if job_type not in (None, "compute") or (worker is not None and job_type is not None):
        raise ValueError("invalid job type")
    if resolved_model is not None and (not worker or not resolved_model.strip()):
        raise ValueError("resolved model requires a worker")
    if worker is not None and (cores is not None or gpus is not None):
        raise ValueError("worker jobs cannot reserve compute resources")
    if job_type == "compute":
        if type(cores) is not int or not 1 <= cores <= MAX_CORES or gpus is not None and (type(gpus) is not int or gpus not in (0, 1)):
            raise ValueError(f"compute requires 1-{MAX_CORES} cores and 0-1 GPUs")
    elif worker is None and (gpus is not None and (type(gpus) is not int or gpus not in (0, 1))
                             or cores is not None and (type(cores) is not int or not 1 <= cores <= MAX_CORES)):
        raise ValueError("invalid legacy compute resources")
    cwd = cwd.resolve()
    if not cwd.is_dir() or not _within(cwd, allowed_roots()):
        raise ValueError(f"cwd must be a directory under {', '.join(str(r) for r in allowed_roots())}")
    vault = vault_guard.vault_root()
    input_paths = [(cwd / item).resolve() if not item.is_absolute() else item.resolve() for item in inputs or []]
    if any(vault_guard.touches_vault(p, vault) for p in [cwd, *input_paths, *_path_arguments(argv)]):
        raise ValueError("job refused: a path touches the private vault")
    digests = {}
    for item, path in zip(inputs or [], input_paths, strict=True):
        if not path.is_file():
            raise ValueError(f"input is not a file: {item}")
        digests[str(path)] = _digest(path)
    if worker is not None and (len(input_paths) != 1 or len(digests) != 1):
        raise ValueError("worker requires exactly one input file")
    # A worker may re-enter only the session that was cut off in this very worktree, never another one.
    session = re.search(r" --resume (\S+) ", argv[2]) if worker is not None and len(argv) == 3 else None
    if session and not any(cut == session[1] and Path(j["cwd"]) == cwd for j, cut in cut_off_jobs(root)):
        raise ValueError("worker resume refused: no cut-off worker left that session in this worktree")
    created = now_utc()
    job_id = f"j-{created.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    log = jobs_dir(root) / f"{job_id}.log"
    job: dict[str, Any] = {
        "schema": SCHEMA, "id": job_id, "label": label, "authority": authority.strip(), "spec": spec,
        "argv": argv, "cwd": str(cwd), "git": _git_state(cwd), "inputs": digests,
        "cores": None if worker else cores if cores is not None else MAX_CORES,
        "job_type": "worker" if worker else "compute", "worker": worker, "resolved_model": resolved_model,
        "gpus": None if worker else gpus if gpus is not None else (0 if job_type == "compute" else MAX_GPUS),
        "wall_s": int(wall_hours * 3600) if wall_hours is not None else None,
        "warn_after_s": effective_warn_s,
        "created_at": iso(created),
        "deadline": None,
        "requester": f"pid {os.getppid()}", "log": str(log), "status": "starting",
        "pid": None, "pid_start": None, "exit_code": None, "ended_at": None, "retry_reason": retry_reason,
    }
    if outputs:
        job["outputs"] = list(outputs)
    jobs_dir(root).mkdir(parents=True, exist_ok=True)
    with open(jobs_dir(root) / ".admission.lock", "a+") as admission:
        # Counting and registering are one step: concurrent starts cannot both take the last slot. A fresh
        # `starting` record counts as active, so the slot stays reserved until its wrapper is up.
        fcntl.flock(admission, fcntl.LOCK_EX)
        previous = all_jobs(root)
        running = [j for j in previous if (status := effective_status(j)) in ACTIVE + UNRESOLVED
                   and not _is_stale_unknown(j, status, created)]
        duplicate = next((j for j in sorted(previous, key=lambda j: j not in running) if j.get("argv") == argv and j.get("cwd") == str(cwd)
                          and j.get("inputs") == digests and j.get("git") == job["git"]), None)
        if duplicate is not None and (duplicate in running or not retry_reason or not retry_reason.strip()):
            raise ValueError(f"matching job already running or recorded: {duplicate['id']} (inspect its evidence before retrying)")
        routing = _sibling("worker_routing")
        # A legacy or damaged worker reservation consumes compute capacity and one
        # reservation in every worker pool: its actual pool is no longer provable.
        classified = [(j, _validated_worker_pool(j)) for j in running]
        compute = [j for j, pool in classified if pool is None]
        unknown_workers = sum(1 for j, pool in classified if j.get("job_type") == "worker" and pool is None)
        if worker is not None:
            active_workers = sum(1 for j in running if j.get("job_type") == "worker")
            if active_workers >= MAX_WORKERS:
                raise ValueError(f"{active_workers} workers already running (limit {MAX_WORKERS}): start this one when one ends")
            try:
                models = {model.key: model for model in routing.all_models()}
                model = models.get(worker)
                active_in_pool = unknown_workers + sum(1 for _, pool in classified
                                                       if model is not None and pool == model.pool)
                admitted = (model is not None and POOL_RE.fullmatch(model.pool) is not None
                            and routing.admitted_worker_command(worker, resolved_model, argv, routing.read_pools(),
                                                                active_in_pool, model=model))
            except Exception:  # noqa: BLE001 - a broken quota reader cannot admit a worker
                admitted = False
            if not admitted:
                raise ValueError("worker command or live quota admission invalid")
            job["worker_validated"] = True
            job["worker_identity"] = {"worker": model.key, "pool": model.pool, "resolved_model": resolved_model,
                                      "argv_sha256": _worker_command_digest(argv)}
        else:
            if len(compute) >= MAX_RUNNING:
                raise ValueError(f"{len(compute)} compute jobs already running (limit {MAX_RUNNING})")
            # Unknown or malformed historical reservations occupy the full resource.
            def reservation(existing: dict[str, Any]) -> tuple[int, int]:
                core_count = existing.get("cores")
                gpu_count = existing.get("gpus")
                if (existing.get("job_type") != "compute" or type(core_count) is not int
                        or not 1 <= core_count <= MAX_CORES or type(gpu_count) is not int
                        or gpu_count not in (0, 1)):
                    return MAX_CORES, MAX_GPUS
                return core_count, gpu_count
            used_cores = sum(reservation(j)[0] for j in compute)
            used_gpus = sum(reservation(j)[1] for j in compute)
            requested_cores = cores if cores is not None else MAX_CORES
            requested_gpus = gpus if gpus is not None else (0 if job_type == "compute" else MAX_GPUS)
            if used_cores + requested_cores > MAX_CORES or used_gpus + requested_gpus > MAX_GPUS:
                raise ValueError(f"compute resources exhausted: {used_cores} of {MAX_CORES} cores and {used_gpus} of {MAX_GPUS} "
                                 "GPUs are taken. Go on with work that needs no long calculation; start this one when a job ends")
        # The runner lives in its own service, so a calculation outlives a restart of the supervisor.
        by_runner = spawn is None and worker is None and runner_alive(root)
        job.update(runner=by_runner, handed_at=iso(now_utc()))  # the git checks above may have taken long
        write_json_atomic(job_path(job_id, root), job)
    command = [sys.executable, "-I", str(Path(__file__).resolve()), "_run", job_id]
    env = dict(os.environ)
    if root is not None:
        env["RELAY_CONTINUITY_DIR"] = str(root)
    if spawn is not None:
        spawn(command)
    elif not by_runner:
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True, env=env, cwd=str(cwd))
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        current = load(job_id, root) or job
        if current.get("status") != "starting":
            job = current
            break
        time.sleep(0.1)
    warn_desc = f"warn after {effective_warn_s:g} s (no clock kill)" if effective_warn_s is not None else "no clock kill"
    ledger("attempt", f"Durable job {job_id} ({label}) started under {authority.strip()[:160]}: "
           f"{len(argv)}-arg command in {cwd}, {warn_desc}, log {log}.",
           {"spec": spec, "sha": job["git"].get("head"), "cwd": str(cwd), "evidence": str(log)})
    return job


def _signal_pid_verified(pid: int, identity: dict[str, Any], sig: int, proc_root: Path = Path("/proc")) -> bool:
    """Signal one process only via pinned pidfd with descriptor-checked starttime/pid_namespace/boot_id.

    Refuses uncertain targets without signalling (never falls back to bare numeric os.kill).
    """
    expected_start = identity.get("pid_start")
    expected_ns = identity.get("pid_namespace")
    expected_boot = identity.get("boot_id")
    if (not isinstance(expected_start, int) or not expected_ns or not expected_boot
            or not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal")):
        return False
    try:
        pidfd = os.pidfd_open(pid, 0)
    except OSError:
        return False
    try:
        base = proc_root / str(pid)
        actual_start = pid_start(pid, proc_root)
        actual_ns = os.readlink(base / "ns/pid")
        actual_boot = (proc_root / "sys/kernel/random/boot_id").read_text().strip()
        if actual_start != expected_start or actual_ns != expected_ns or actual_boot != expected_boot:
            return False
        signal.pidfd_send_signal(pidfd, sig)
        return True
    except ProcessLookupError:
        return True
    except OSError:
        return False
    finally:
        os.close(pidfd)


def run_wrapper(
    job_id: str,
    root: Path | None = None,
    *,
    poll: float = POLL,
    grace: float = STOP_GRACE,
    delegated_cgroup_parent: Path | str | None = None,
    cgroup_root: Path | None = None,
) -> int:
    """The job's own process: launch the command, track monotonic elapsed time and warnings, and handle explicit cancel.

    No clock-triggered destructive stops occur (even opt-in). Wrapper interruption leaves surviving children alive.
    When an already-delegated per-job cgroup v2 parent is available without privilege escalation, the child tree
    is placed into a dedicated leaf cgroup (excluding wrapper, backend, serve, and unrelated jobs).
    """
    job = load(job_id, root)
    if job is None or job.get("status") != "starting":
        return 2
    if not become_subreaper():
        # Subreaper is used for reaping/containment only, never pause coverage.
        job.update(status="failed", ended_at=iso(now_utc()), reason="cannot own descendants (PR_SET_CHILD_SUBREAPER)")
        write_json_atomic(job_path(job_id, root), job)
        return 1
    cancel_marker = jobs_dir(root) / f"{job_id}.cancel"
    stopping = {"why": None}
    signal.signal(signal.SIGTERM, lambda *_: stopping.update(why="wrapper_signal"))
    signal.signal(signal.SIGINT, lambda *_: stopping.update(why="wrapper_signal"))
    started_at = iso(now_utc())
    start_mono = time.monotonic()
    boot_id = cgroup_pause.current_boot_id()
    cg_handle, cg_reason = cgroup_pause.create_delegated_leaf(
        job_id,
        delegated_parent=delegated_cgroup_parent,
        cgroup_root=cgroup_root or cgroup_pause.DEFAULT_CGROUP_ROOT,
        controller_pids=(os.getpid(), os.getppid()),
    )
    job.update(**process_identity(os.getpid()), status="running", started_at=started_at,
               paused=False, pause_state="running", pause_unsupported_reason=cg_reason)
    if cg_handle is not None:
        job.update(cg_handle.to_dict())
    else:
        job.update(cgroup_path=None, cgroup_inode=None)
    write_json_atomic(job_path(job_id, root), job)
    _update_timing(job_id, root, started_at=started_at, active_elapsed_s=0.0, paused_elapsed_s=0.0,
                   unobserved_gap_s=0.0, last_observed_at=started_at, ended_at=None,
                   run_started_mono=start_mono, run_boot_id=boot_id)
    raw_warn = job.get("warn_after_s")
    if raw_warn is None and job.get("wall_s") is not None:
        raw_warn = job.get("wall_s")
    warn_after_s = float(raw_warn) if isinstance(raw_warn, (int, float)) and raw_warn > 0 else None
    warned = bool(job.get("wall_warning_emitted"))
    child_env = dict(os.environ)
    if job.get("job_type") == "worker":
        if _validated_worker_pool(job) is None or len(job.get("inputs", {})) != 1:
            job.update(status="failed", ended_at=iso(now_utc()), reason="invalid worker binding")
            write_json_atomic(job_path(job_id, root), job)
            _update_timing(job_id, root, active_elapsed_s=0.0, last_observed_at=iso(now_utc()), ended_at=iso(now_utc()))
            if cg_handle is not None:
                cgroup_pause.cleanup_job_cgroup(cg_handle)
            return 1
        child_env["TASK_FILE"] = next(iter(job["inputs"]))
        child_env["WORKTREE"] = job["cwd"]
    with open(job["log"], "ab") as log:
        procs_fd: int | None = None
        if cg_handle is not None:
            try:
                procs_fd = cgroup_pause.open_procs_fd(cg_handle.leaf_path)
            except OSError:
                cgroup_pause.cleanup_job_cgroup(cg_handle)
                cg_handle = None
                cg_reason = "cgroup_v2_not_writable"
                job.update(cgroup_path=None, cgroup_inode=None, pause_unsupported_reason=cg_reason)
                write_json_atomic(job_path(job_id, root), job)

        def _child_preexec() -> None:
            os.nice(10)
            if procs_fd is not None:
                try:
                    os.write(procs_fd, b"0\n")
                except OSError:
                    pass

        try:
            child = subprocess.Popen(job["argv"], cwd=job["cwd"], stdin=subprocess.DEVNULL, stdout=log,
                                     stderr=subprocess.STDOUT, start_new_session=True, env=child_env,
                                     preexec_fn=_child_preexec)  # noqa: PLW1509 - single-threaded before beat thread starts
        except OSError as exc:
            now_s = iso(now_utc())
            log.write(f"[relay-jobs] cannot start: {type(exc).__name__}: {exc}\n".encode())
            job.update(status="failed", exit_code=None, ended_at=now_s, reason="cannot start")
            write_json_atomic(job_path(job_id, root), job)
            _update_timing(job_id, root, active_elapsed_s=0.0, last_observed_at=now_s, ended_at=now_s)
            if cg_handle is not None:
                cgroup_pause.cleanup_job_cgroup(cg_handle)
            return 1
        finally:
            if procs_fd is not None:
                os.close(procs_fd)
        why: str | None = None
        leftovers = 0
        ended = threading.Event()
        last_timing_flush = start_mono
        try:
            child_ident = process_identity(child.pid)
            job["child"] = child_ident
            if cg_handle is not None:
                enrolled_pids, _ = cgroup_pause._read_cgroup_procs(cg_handle.leaf_path)
                if enrolled_pids and child.pid in enrolled_pids:
                    cg_handle.owner_root_pid = child.pid
                    cg_handle.owner_root_identity = dict(child_ident)
                    job.update(cg_handle.to_dict())
                else:
                    cgroup_pause.cleanup_job_cgroup(cg_handle)
                    cg_handle = None
                    job.update(cgroup_path=None, cgroup_inode=None, pause_unsupported_reason="cgroup_v2_not_writable")
            write_json_atomic(job_path(job_id, root), job)
            _write_beat(beat_path(job))
            threading.Thread(target=_beat_until, args=(beat_path(job), ended), daemon=True).start()
            while child.poll() is None:
                now_mono = time.monotonic()
                timing_now = _read_timing_raw(job_id, root)
                active_elapsed, _paused_total, is_paused = _compute_active_elapsed(
                    timing_now, now_mono, start_mono, boot_id
                )
                if stopping["why"]:
                    why = stopping["why"]
                    break
                if cancel_marker.exists():
                    why = "cancelled"
                    break
                if not is_paused and warn_after_s is not None and not warned and active_elapsed >= warn_after_s:
                    warned = True
                    warn_iso = iso(now_utc())
                    log.write(
                        f"[relay-jobs] warning: elapsed {active_elapsed:.1f}s reached warn_after_s {warn_after_s:g}s "
                        "(continuing; no clock-triggered stop)\n".encode()
                    )
                    log.flush()
                    job.update(wall_warning_emitted=True, warned_at=warn_iso, elapsed_s=round(active_elapsed, 3))
                    write_json_atomic(job_path(job_id, root), job)
                    _update_timing(job_id, root, active_elapsed_s=round(active_elapsed, 3), last_observed_at=warn_iso)
                    last_timing_flush = now_mono
                elif not is_paused and now_mono - last_timing_flush >= BEAT_EVERY:
                    _update_timing(job_id, root, active_elapsed_s=round(active_elapsed, 3), last_observed_at=iso(now_utc()))
                    last_timing_flush = now_mono
                time.sleep(poll)
        except Exception as exc:  # noqa: BLE001 - preserve surviving child on wrapper observation error
            why = "wrapper_error"
            job["reason"] = f"wrapper error: {type(exc).__name__}"
            log.write(f"[relay-jobs] {job['reason']}\n".encode())
        final_mono = time.monotonic()
        final_timing = _read_timing_raw(job_id, root)
        active_final_raw, paused_final_raw, was_paused = _compute_active_elapsed(
            final_timing, final_mono, start_mono, boot_id
        )
        elapsed_final = round(active_final_raw, 3)
        paused_final = round(paused_final_raw, 3)
        now_s = iso(now_utc())
        timing_close: dict[str, Any] = {
            "active_elapsed_s": elapsed_final,
            "paused_elapsed_s": paused_final,
            "last_observed_at": now_s,
        }
        if was_paused:
            timing_close.update(pause_started_mono=None, pause_started_at=None, pause_boot_id=None)
        if why == "cancelled":
            # Only explicit user cancellation stops the process tree.
            leftovers = _stop_tree(child, grace)
            code = child.wait()
            status = "cancelled"
            if leftovers:
                log.write(f"[relay-jobs] stopped {leftovers} leftover process(es)\n".encode())
            log.write(f"[relay-jobs] {status} (exit {code})\n".encode())
            job.update(status=status, exit_code=code, ended_at=now_s, elapsed_s=elapsed_final,
                       leftovers_stopped=leftovers, paused=False, pause_state="stopped")
            write_json_atomic(job_path(job_id, root), job)
            _update_timing(job_id, root, **timing_close, ended_at=now_s)
            if cg_handle is not None:
                cgroup_pause.cleanup_job_cgroup(cg_handle)
            cancel_marker.unlink(missing_ok=True)
            ended.set()
            ledger("finding", f"Durable job {job_id} ({job['label']}) ended {status} (exit {code}); log {job['log']}.",
                   {"spec": job.get("spec"), "sha": (job.get("git") or {}).get("head"), "cwd": job["cwd"],
                    "evidence": job["log"]})
            return 0
        if why in ("wrapper_signal", "wrapper_error"):
            # Loss of the wrapper never destroys a surviving calculation.
            child_live = child.poll() is None or bool(_descendants(child.pid))
            status = "orphaned" if child_live else "interrupted"
            reason = job.get("reason") or ("wrapper received signal; surviving child preserved" if child_live else "wrapper interrupted")
            log.write(f"[relay-jobs] {status}: {reason}\n".encode())
            job.update(status=status, elapsed_s=elapsed_final, reason=reason,
                       ended_at=None if child_live else now_s)
            write_json_atomic(job_path(job_id, root), job)
            _update_timing(job_id, root, active_elapsed_s=elapsed_final, paused_elapsed_s=paused_final,
                           last_observed_at=now_s, ended_at=None if child_live else now_s)
            if not child_live and cg_handle is not None:
                cgroup_pause.cleanup_job_cgroup(cg_handle)
            ended.set()
            return 0
        code = child.wait()
        status = "succeeded" if code == 0 else "failed"
        log.write(f"[relay-jobs] {status} (exit {code})\n".encode())
        job.update(status=status, exit_code=code, ended_at=now_s, elapsed_s=elapsed_final,
                   leftovers_stopped=0, paused=False, pause_state="stopped")
        write_json_atomic(job_path(job_id, root), job)
        _update_timing(job_id, root, **timing_close, ended_at=now_s)
        if cg_handle is not None:
            cgroup_pause.cleanup_job_cgroup(cg_handle)
        cancel_marker.unlink(missing_ok=True)
        ended.set()
        ledger("finding", f"Durable job {job_id} ({job['label']}) ended {status} (exit {code}); log {job['log']}.",
               {"spec": job.get("spec"), "sha": (job.get("git") or {}).get("head"), "cwd": job["cwd"],
                "evidence": job["log"]})
        return 0


def _beat_until(path: Path, ended: threading.Event) -> None:
    while not ended.wait(BEAT_EVERY):
        _write_beat(path)
    path.unlink(missing_ok=True)


def runner_alive(root: Path | None = None) -> bool:
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if (jobs_dir(root) / ".runner.boot").read_text().strip() != boot:
            return False
    except OSError:
        return False
    age = _beat_age(jobs_dir(root) / ".runner.alive")
    return age is not None and age < RUNNER_BEAT_LIMIT


def _settle_dead_wrapper(job_id: str, root: Path | None) -> None:
    """Loss of a wrapper never terminates a surviving child (spec 522).

    A live identified child stays `orphaned` with its slot reserved, `active_elapsed_s` frozen, and
    `unobserved_gap_s` accumulated. Only when no surviving child remains does the record become `interrupted`.
    """
    job = load(job_id, root)
    if job is None or job.get("status") not in ACTIVE:
        return
    now = now_utc()
    now_s = iso(now)
    timing = read_timing(job_id, root)
    gap = float(timing.get("unobserved_gap_s") or 0.0)
    last_obs = parse_iso(timing.get("last_observed_at") or job.get("started_at") or job.get("created_at"))
    if last_obs is not None:
        gap += max((now - last_obs).total_seconds(), 0.0)
    child = observed_pid(job, child=True)
    if child is not None and (_alive(child, Path("/proc")) or _descendants(child)):
        job.update(status="orphaned", reason="the job wrapper died; surviving child preserved")
        write_json_atomic(job_path(job_id, root), job)
        if timing.get("timing_source") == "monotonic_sidecar":
            _update_timing(job_id, root, unobserved_gap_s=round(gap, 3), ended_at=None)
        ledger("finding", f"Durable job {job_id} ({job['label']}) marked orphaned: its wrapper died, surviving child preserved; log {job['log']}.",
               {"spec": job.get("spec"), "cwd": job["cwd"], "evidence": job["log"]})
        return
    job.update(status="interrupted", ended_at=now_s, reason="the job wrapper died")
    write_json_atomic(job_path(job_id, root), job)
    if timing.get("timing_source") == "monotonic_sidecar":
        _update_timing(job_id, root, unobserved_gap_s=round(gap, 3), last_observed_at=now_s, ended_at=now_s)
    beat_path(job).unlink(missing_ok=True)
    ledger("finding", f"Durable job {job_id} ({job['label']}) ended interrupted: its wrapper died; log {job['log']}.",
           {"spec": job.get("spec"), "cwd": job["cwd"], "evidence": job["log"]})


def _contained(action: Callable[[], None], what: str) -> bool:
    """Leaving `serve` ends every calculation in its sandbox, so trouble with one job never does."""
    try:
        action()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"job service: {what}: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return False


def _refuse_launch(job: dict[str, Any], root: Path | None) -> None:
    job.update(status="failed", ended_at=iso(now_utc()), reason="cannot start: the job service cannot use its folder")
    write_json_atomic(job_path(job["id"], root), job)


def serve(root: Path | None = None, *, poll: float = 1.0, stop: Callable[[], bool] = lambda: False) -> int:
    """Launch the registered compute jobs from a service of its own, in the same sandbox as the supervisor.

    It admits nothing: `start` has already checked and reserved. A job inherits this service's environment."""
    jobs_dir(root).mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    if root is not None:
        env["RELAY_CONTINUITY_DIR"] = str(root)
    launched: dict[str, subprocess.Popen[bytes]] = {}
    refused: set[str] = set()
    retry_at: dict[str, float] = {}

    def launch(job: dict[str, Any]) -> None:
        launched[job["id"]] = subprocess.Popen(
            [sys.executable, "-I", str(Path(__file__).resolve()), "_run", job["id"]], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env, cwd=job["cwd"])

    def claim() -> None:
        recent = now_utc() - timedelta(seconds=RUNNER_CLAIM_S)
        for path in sorted(jobs_dir(root).glob("j-*.json"))[-20:]:  # names start with the date
            job = load(path.stem, root)
            if (job is None or job["id"] in launched or job["id"] in refused or job.get("status") != "starting"
                    or job.get("runner") is not True or (parse_iso(job.get("handed_at")) or recent) <= recent):
                continue
            if not _contained(lambda job=job: launch(job), f"cannot launch {job['id']}"):
                refused.add(job["id"])
                _contained(lambda job=job: _refuse_launch(job, root), f"cannot record {job['id']}")

    def settle_previous() -> None:
        # Only one service runs at a time: a job of an earlier one whose wrapper is not here ended with it.
        for job in all_jobs(root):
            if job.get("runner") is True and job.get("status") == "running" and not is_wrapper(job):
                _contained(lambda job=job: _settle_dead_wrapper(job["id"], root), f"cannot settle {job['id']}")

    with open(jobs_dir(root) / ".runner.lock", "a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("refused: another job runner is active", file=sys.stderr)
            return 3
        (jobs_dir(root) / ".runner.boot").write_text(Path("/proc/sys/kernel/random/boot_id").read_text())
        _contained(settle_previous, "cannot settle earlier jobs")
        while not stop():
            _write_beat(jobs_dir(root) / ".runner.alive")
            _contained(claim, "cannot read the register")
            for job_id, wrapper in list(launched.items()):
                if wrapper.poll() is None or time.monotonic() < retry_at.get(job_id, 0.0):
                    continue
                if _contained(lambda job_id=job_id: _settle_dead_wrapper(job_id, root), f"cannot settle {job_id}, will retry"):
                    del launched[job_id]
                else:
                    retry_at[job_id] = time.monotonic() + SETTLE_RETRY_S
            time.sleep(poll)
    return 0


def become_subreaper() -> bool:
    try:
        import ctypes
        return ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    except (OSError, AttributeError):
        return False


def _descendants(pid: int, proc_root: Path = Path("/proc")) -> set[int]:
    """Every process below `pid` that is still running (zombies excluded)."""
    found: set[int] = set()
    todo = [pid]
    while todo:
        try:
            tasks = list((proc_root / str(todo.pop()) / "task").iterdir())
        except OSError:
            continue
        for task in tasks:
            try:
                children = {int(c) for c in (task / "children").read_text().split()}
            except (OSError, ValueError):
                continue
            todo.extend(children - found)
            found |= children
    alive = set()
    for c in found:
        try:
            if (proc_root / str(c) / "stat").read_text().rsplit(")", 1)[1].split()[0] not in ("Z", "X"):
                alive.add(c)
        except (OSError, IndexError):
            pass
    return alive


def _stop_tree(child: subprocess.Popen[bytes], grace: float) -> int:
    """Explicit user cancellation only: stop every process below the wrapper with race-resistant pidfd identity.

    Uses pinned `os.pidfd_open` + `signal.pidfd_send_signal` with descriptor-checked `starttime`/`pid_namespace`/
    `boot_id` instead of bare numeric `os.kill`. Uncertain targets are refused without signalling.
    """
    others: set[int] = set()
    identities: dict[int, dict[str, Any]] = {}
    end, sig = time.monotonic() + grace, signal.SIGTERM
    for _ in range(int(grace * 10) + 300):
        child.poll()
        live = _descendants(os.getpid())
        if not live:
            break
        others |= live - {child.pid}
        any_sent = False
        for pid in live:
            ident = identities.get(pid)
            if ident is None:
                ident = process_identity(pid)
                identities[pid] = ident
            if _signal_pid_verified(pid, ident, sig):
                any_sent = True
        if not any_sent:
            break
        time.sleep(0.1)
        if time.monotonic() >= end:
            sig = signal.SIGKILL
    return len(others)


def quota_cut_session(job: dict[str, Any]) -> str | None:
    """The Claude session of a worker that the usage limit stopped mid-task, else None."""
    if job.get("job_type") != "worker" or job.get("status") != "failed":
        return None
    try:
        with open(job["log"], "rb") as log:
            log.seek(max(0, os.fstat(log.fileno()).st_size - (1 << 20)))
            lines = log.read().decode(errors="replace").splitlines()
    except (KeyError, OSError):
        return None
    for line in reversed(lines):
        if not line.startswith("{"):
            continue
        try:
            result = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(result, dict) and result.get("type") == "result":
            session = result.get("session_id")
            return session if (result.get("api_error") == "usage_limit_reached" and isinstance(session, str)
                               and SESSION_RE.fullmatch(session)) else None
    return None


def cut_off_jobs(root: Path | None = None) -> list[tuple[dict[str, Any], str]]:
    """Workers the usage limit stopped in the last day whose work nobody has taken over since: a later worker in the
    same worktree, or a fresh one on the same spec, already carries it on."""
    workers = sorted((j for j in all_jobs(root) if j.get("job_type") == "worker"), key=lambda j: str(j.get("created_at")))
    recent = now_utc() - RESUME_WITHIN

    def taken_over(job: dict[str, Any]) -> bool:
        return any(str(j.get("created_at")) >= str(job.get("ended_at")) and (j.get("cwd") == job.get("cwd") or (
            job.get("spec") and j.get("spec") == job["spec"] and not str(j.get("retry_reason") or "").startswith(RESUMED)))
            for j in workers if j.get("id") != job.get("id"))

    return [(j, session) for j in workers
            if (ended := parse_iso(j.get("ended_at"))) is not None and ended >= recent and Path(j.get("cwd") or "/nonexistent").is_dir()
            and not taken_over(j) and (session := quota_cut_session(j))]


def resume(job: dict[str, Any], session: str, root: Path | None = None, **kw: Any) -> dict[str, Any]:
    """Continue a cut-off worker in the same session and worktree, under the same authority and live admission."""
    routing = _sibling("worker_routing")
    model = next((m for m in routing.all_models() if m.key == job.get("worker")), None)
    if model is None or model.kind != "claude":
        raise ValueError(f"{job['id']} cannot be resumed: worker {job.get('worker')} is not available")
    if (until := routing.load_exclusions().get(model.pool)) is not None:
        raise ValueError(f"{job['id']} not resumed: {model.pool} is excluded until {until:%Y-%m-%d}")
    argv = ["bash", "-c", routing.bare_command(model, job.get("resolved_model"), session)]
    return start(argv, label=job["label"], authority=job["authority"], cwd=Path(job["cwd"]),
                 wall_hours=(job["wall_s"] / 3600) if job.get("wall_s") else None,
                 warn_after_s=job.get("warn_after_s"),
                 spec=job.get("spec"), inputs=[Path(p) for p in job["inputs"]], worker=job["worker"],
                 resolved_model=job.get("resolved_model"), root=root, retry_reason=RESUMED + job["id"], **kw)


def resume_cut_off(root: Path | None = None, **kw: Any) -> list[str]:
    """Resume every cut-off worker that live quota admits, oldest first; one line each."""
    lines = []
    for job, session in cut_off_jobs(root):
        try:
            lines.append(f"{job['id']} [{job['label']}] resumed as {resume(job, session, root, **kw)['id']}")
        except (KeyError, OSError, ValueError) as exc:
            lines.append(f"{job['id']} [{job.get('label')}] not resumed: {exc}")
    return lines


def _job_cgroup_handle(job: dict[str, Any]) -> Any | None:
    handle = cgroup_pause.JobCgroupHandle.from_dict(job)
    if handle is None:
        return None
    controllers = set(handle.controller_pids)
    wrapper_pid = job.get("pid")
    if type(wrapper_pid) is int and wrapper_pid > 0:
        controllers.add(wrapper_pid)
    handle.controller_pids = tuple(sorted(controllers))
    if handle.owner_root_pid is None and isinstance(job.get("child"), dict):
        child_pid = job["child"].get("pid")
        if type(child_pid) is int and child_pid > 0:
            handle.owner_root_pid = child_pid
            handle.owner_root_identity = dict(job["child"])
    return handle


def pause_whole_job(
    job_id: str,
    root: Path | None = None,
    *,
    notifier: Any | None = None,
    notify_sender: Callable[[str], str | None] | None = None,
    notify_log: Callable[[str], None] | None = None,
    confirm_timeout_s: float = cgroup_pause.DEFAULT_CONFIRM_TIMEOUT_S,
    poll_s: float = cgroup_pause.POLL_INTERVAL_S,
    proc_root: Path = Path("/proc"),
    check_proc_cgroup: bool | None = None,
    known_owned: tuple[tuple[int, int], ...] = (),
) -> dict[str, Any]:
    """Pause the whole job tree via dedicated delegated per-job cgroup v2 ONLY (spec 522, Slice 2).

    Refuses cleanly without privilege escalation, ``/proc`` scanning fallback, two-scan ``pidfd`` fallback,
    or ``flock`` freeze claims. On refusal, leaves the job running untouched and emits an explicit,
    sanitized Italian Slack alert via ``relay_continuity_notify.Notifier``.
    """
    job = load(job_id, root)
    if job is None:
        raise ValueError(f"unknown job {job_id}")
    status = effective_status(job, proc_root)
    if status not in ACTIVE + ("orphaned",):
        return {
            "paused": False,
            "frozen": None,
            "frozen_confirmed": False,
            "pause_method": None,
            "pause_unsupported_reason": "job_not_running",
            "job_status": status,
            "alert_sent": False,
            "alert_text": None,
        }
    if job.get("paused") is True and job.get("pause_state") == "frozen":
        return {
            "paused": True,
            "already_paused": True,
            "frozen": 1,
            "frozen_confirmed": True,
            "pause_method": job.get("pause_method") or "cgroup_v2",
            "pause_unsupported_reason": None,
            "job_status": status,
            "alert_sent": False,
            "alert_text": None,
        }

    def _refuse(reason: str) -> dict[str, Any]:
        job.update(paused=False, pause_state="refused", pause_unsupported_reason=reason)
        write_json_atomic(job_path(job_id, root), job)
        timing = read_timing(job_id, root)
        alert_sent, alert_text = cgroup_pause.emit_pause_unsupported_alert(
            job_id,
            reason,
            label=job.get("label"),
            timing=timing,
            notifier=notifier,
            notify_sender=notify_sender,
            notify_log=notify_log,
            now=now_utc(),
        )
        return {
            "paused": False,
            "frozen": None,
            "frozen_confirmed": False,
            "pause_method": None,
            "pause_unsupported_reason": reason,
            "job_status": status,
            "alert_sent": alert_sent,
            "alert_text": alert_text,
        }

    handle = _job_cgroup_handle(job)
    if handle is None:
        return _refuse(str(job.get("pause_unsupported_reason") or "cgroup_v2_not_delegated"))
    if handle.job_id != job_id:
        return _refuse("cgroup_job_mismatch")

    result = cgroup_pause.freeze_job_cgroup(
        handle,
        confirm_timeout_s=confirm_timeout_s,
        poll_s=poll_s,
        proc_root=proc_root,
        check_proc_cgroup=check_proc_cgroup,
        known_owned=known_owned,
    )
    if not result.get("paused"):
        return _refuse(str(result.get("pause_unsupported_reason") or "cgroup_freeze_unconfirmed"))

    timing_raw = _read_timing_raw(job_id, root)
    paused_at_mono = float(result["paused_at_mono"])
    boot_id = result.get("boot_id")
    paused_done = float(timing_raw.get("paused_elapsed_s") or 0.0)
    run_start_mono = timing_raw.get("run_started_mono")
    run_boot = timing_raw.get("run_boot_id")
    updates: dict[str, Any] = {
        "paused_elapsed_s": round(paused_done, 3),
        "pause_started_mono": paused_at_mono,
        "pause_started_at": result["paused_at"],
        "pause_boot_id": boot_id,
        "last_observed_at": result["paused_at"],
    }
    if isinstance(run_start_mono, (int, float)) and (boot_id is None or run_boot is None or run_boot == boot_id):
        updates["active_elapsed_s"] = round(max((paused_at_mono - float(run_start_mono)) - paused_done, 0.0), 3)
    _update_timing(job_id, root, **updates)

    job.update(
        paused=True,
        pause_state="frozen",
        pause_method="cgroup_v2",
        pause_unsupported_reason=None,
        pause_started_at=result["paused_at"],
    )
    write_json_atomic(job_path(job_id, root), job)
    return {**result, "job_status": status, "alert_sent": False, "alert_text": None}


def resume_whole_job(
    job_id: str,
    root: Path | None = None,
    *,
    confirm_timeout_s: float = cgroup_pause.DEFAULT_CONFIRM_TIMEOUT_S,
    poll_s: float = cgroup_pause.POLL_INTERVAL_S,
    proc_root: Path = Path("/proc"),
    check_proc_cgroup: bool | None = None,
    known_owned: tuple[tuple[int, int], ...] = (),
) -> dict[str, Any]:
    """Resume a frozen job via dedicated delegated per-job cgroup v2 and confirm ``frozen 0``."""
    job = load(job_id, root)
    if job is None:
        raise ValueError(f"unknown job {job_id}")
    handle = _job_cgroup_handle(job)
    if handle is None:
        return {
            "resumed": False,
            "frozen": None,
            "frozen_confirmed": False,
            "reason": str(job.get("pause_unsupported_reason") or "cgroup_v2_not_delegated"),
        }
    if handle.job_id != job_id:
        return {"resumed": False, "frozen": None, "frozen_confirmed": False, "reason": "cgroup_job_mismatch"}

    result = cgroup_pause.resume_job_cgroup(
        handle,
        confirm_timeout_s=confirm_timeout_s,
        poll_s=poll_s,
        proc_root=proc_root,
        check_proc_cgroup=check_proc_cgroup,
        known_owned=known_owned,
    )
    if not result.get("resumed"):
        job.update(pause_state="resume_failed", pause_unsupported_reason=result.get("reason"))
        write_json_atomic(job_path(job_id, root), job)
        return result

    timing_raw = _read_timing_raw(job_id, root)
    prev_paused = float(timing_raw.get("paused_elapsed_s") or 0.0)
    pause_mono = timing_raw.get("pause_started_mono")
    pause_boot = timing_raw.get("pause_boot_id")
    resumed_mono = float(result["resumed_at_mono"])
    resumed_boot = result.get("boot_id")
    cycle_s = 0.0
    if isinstance(pause_mono, (int, float)) and (
        resumed_boot is None or pause_boot is None or pause_boot == resumed_boot
    ):
        cycle_s = max(resumed_mono - float(pause_mono), 0.0)
    new_paused = round(prev_paused + cycle_s, 3)
    _update_timing(
        job_id,
        root,
        paused_elapsed_s=new_paused,
        pause_started_mono=None,
        pause_started_at=None,
        pause_boot_id=None,
        last_observed_at=result["resumed_at"],
    )
    job.update(
        paused=False,
        pause_state="running",
        pause_unsupported_reason=None,
        pause_started_at=None,
    )
    write_json_atomic(job_path(job_id, root), job)
    return {**result, "pause_cycle_s": round(cycle_s, 3), "paused_elapsed_s": new_paused}


def cancel(job_id: str, root: Path | None = None) -> str:
    job = load(job_id, root)
    if job is None:
        raise ValueError(f"unknown job {job_id}")
    status = effective_status(job)
    if status == "orphaned":
        child_pid = observed_pid(job, child=True)
        child_ident = job.get("child") or {}
        if child_pid is None or not _signal_pid_verified(child_pid, child_ident, signal.SIGTERM):
            return "refused_uncertain"
        return "cancelling"
    if status not in ACTIVE:
        return status
    (jobs_dir(root) / f"{job_id}.cancel").write_text(iso(now_utc()) + "\n")
    return "cancelling"


def summary(job: dict[str, Any], root: Path | None = None) -> str:
    status = effective_status(job)
    pause_tag = " [paused]" if job.get("paused") is True else ""
    code = "" if job.get("exit_code") is None else f" exit {job['exit_code']}"
    timing = read_timing(job["id"], root)
    elapsed = timing.get("active_elapsed_s")
    elapsed_txt = f" elapsed {elapsed:g}s" if isinstance(elapsed, (int, float)) else ""
    if job.get("ended_at"):
        when = job["ended_at"]
    elif job.get("warn_after_s") is not None:
        when = f"warn_after {job['warn_after_s']:g}s"
    elif job.get("deadline"):
        when = f"deadline {job['deadline']}"
    else:
        when = "no-clock-limit"
    return f"{job['id']} {status}{pause_tag}{code}{elapsed_txt} [{job.get('label')}] spec {job.get('spec') or '-'} {when} log {job.get('log')}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="relay_jobs.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start", help="register and launch a durable job: start [options] -- COMMAND ...")
    p.add_argument("--label", required=True)
    p.add_argument("--authority", required=True, help="spec / directive / ledger id that authorizes this job")
    p.add_argument("--spec")
    p.add_argument("--wall-hours", type=float, default=None, help="optional warning threshold in hours (never kills)")
    p.add_argument("--warn-after-s", type=float, default=None, help="optional warning threshold in seconds (never kills)")
    p.add_argument("--cwd", type=Path, default=Path.cwd())
    p.add_argument("--input", type=Path, action="append", default=[], help="input file to digest (repeatable)")
    p.add_argument("--output", action="append", help="expected local document alias/path (repeatable, metadata only)")
    p.add_argument("--retry-reason", help="technical reason for repeating a completed command/commit/input set")
    p.add_argument("--cores", type=int, help=f"CPU cores reserved at admission; all calculations together have {MAX_CORES}")
    p.add_argument("--gpus", type=int, help="GPUs reserved at admission (0 for CPU-only); no OS GPU enforcement")
    p.add_argument("--job-type", choices=("compute",),
                   help="compute lane; CPU-only: --job-type compute --cores N --gpus 0; reservations are not OS limits")
    p.add_argument("--worker", help="router worker key; command and live quota are checked at admission")
    p.add_argument("--resolved-model", help="exact model returned by the router")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("list", help="every job with its effective status")
    p.add_argument("--json", action="store_true")
    p.add_argument("--active", action="store_true", help="only running jobs")
    p = sub.add_parser("show", help="one job record")
    p.add_argument("id")
    p = sub.add_parser("log", help="last lines of a job's log")
    p.add_argument("id")
    p.add_argument("-n", type=int, default=40)
    p = sub.add_parser("cancel", help="stop a running job (SIGTERM, then SIGKILL)")
    p.add_argument("id")
    p = sub.add_parser("pause", help="pause a running job via dedicated delegated cgroup v2 only")
    p.add_argument("id")
    p = sub.add_parser("resume-job", help="resume a cgroup-v2-paused job")
    p.add_argument("id")
    sub.add_parser("resume", help="continue every worker the usage limit cut off, in its own session and worktree")
    sub.add_parser("serve", help="run the job service: compute jobs then outlive a supervisor restart")
    p = sub.add_parser("_run", help=argparse.SUPPRESS)
    p.add_argument("id")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "start":
            command = args.command[1:] if args.command[:1] == ["--"] else args.command
            job = start(command, label=args.label, authority=args.authority, cwd=args.cwd,
                        wall_hours=args.wall_hours, warn_after_s=args.warn_after_s, spec=args.spec, inputs=args.input, cores=args.cores,
                        retry_reason=args.retry_reason, job_type=args.job_type, worker=args.worker,
                        resolved_model=args.resolved_model, gpus=args.gpus, outputs=args.output)
            print(summary(job))
            return 1 if job.get("status") == "starting" else 0  # still starting: the wrapper never came up
        if args.cmd == "resume":
            print("\n".join(resume_cut_off()) or "no cut-off worker")
            return 0
        if args.cmd == "serve":
            return serve()
        if args.cmd == "_run":
            return run_wrapper(args.id)
        if args.cmd == "list":
            jobs = [j for j in all_jobs() if not args.active or effective_status(j) in ACTIVE + UNRESOLVED]
            if args.json:
                print(json.dumps([{**j, "effective_status": effective_status(j), "timing": read_timing(j["id"])} for j in jobs], indent=1))
            else:
                print("\n".join(summary(j) for j in jobs) or "no jobs")
            return 0
        if args.cmd == "show":
            job = load(args.id)
            if job is None:
                raise ValueError(f"unknown job {args.id}")
            print(json.dumps({**job, "effective_status": effective_status(job), "timing": read_timing(job["id"])}, indent=1, sort_keys=True))
            return 0
        if args.cmd == "log":
            job = load(args.id)
            if job is None:
                raise ValueError(f"unknown job {args.id}")
            try:
                lines = Path(job["log"]).read_text(errors="replace").splitlines()
            except OSError:
                lines = []
            print("\n".join(lines[-max(args.n, 1):]))
            return 0
        if args.cmd == "cancel":
            print(cancel(args.id))
            return 0
        if args.cmd == "pause":
            result = pause_whole_job(args.id)
            print(json.dumps(result, indent=1, sort_keys=True))
            return 0 if result.get("paused") else 1
        if args.cmd == "resume-job":
            result = resume_whole_job(args.id)
            print(json.dumps(result, indent=1, sort_keys=True))
            return 0 if result.get("resumed") else 1
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
