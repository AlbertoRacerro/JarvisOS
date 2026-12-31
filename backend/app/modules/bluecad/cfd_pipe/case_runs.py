"""Evaluator-owned background pipe-case runs for a Design component (spec 216 contract 4).

A run executes one bounded pipe case (``execute_pipe_case``) off the request thread. Tool log lines and solver
residual rows are appended to ``events.jsonl`` at the moment they are produced, stamped with their emission time;
One backend per data root owns the runs and writes their directories; the others only read. Every tool of a run
inherits the run's lock (``run_ownership``, specs 518 & 522), so loss of a wrapper/backend never kills a surviving
process: lock-holding survivors stay ``orphaned`` and hold the run slot; active legacy records without a readable
``run.lock`` stay conservatively uncertain (``legacy_unverified``) until explicit operator verification. Only a
demonstrably free ``run.lock`` transitions to ``interrupted``. Explicit user Stop uses race-resistant identity and
refuses uncertain targets without signalling.

A mesh run (``kind`` "mesh", spec 478) shares this store, lock, events, stop and restart handling: it runs
``run_snappy_mesh`` from a saved Design mesh setup pinned into the run directory as ``setup.json`` with the
attached GeometrySpec as ``geometry_spec.json``. Records without ``kind`` are pipe runs; each list shows one kind.

A finished run also records a server-measured ``measurement`` (developed-section pressure gradient read from the
run's own probe files, or ``unmeasured`` with a plain reason) and keeps its exact ``contract.json``. A run record
grants no study qualification and no reduced-model publication authority (``qualifies_publication`` is always
false); publication is gated elsewhere, from these server records only.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

from app.core.paths import build_paths
from app.modules.bluecad.cfd_pipe import (
    calc_watch_checkpoint,
    light_execution,
    light_settings,
    run_ownership,
    run_timing,
)
from app.modules.bluecad.cfd_pipe.calc_watch_alerts import emit_pause_unsupported_watch_alert
from app.modules.bluecad.cfd_pipe.case_execution import execute_pipe_case
from app.modules.bluecad.cfd_pipe.casegen import MAX_PROCESSORS, SYMMETRY, manifest_digest
from app.modules.bluecad.cfd_pipe.contract import PipeStudyContract, contract_digest
from app.modules.bluecad.cfd_pipe.field_export import (
    read_field_slice,
    read_field_surfaces_3d,
    read_generic_field_surfaces_3d,
)
from app.modules.bluecad.cfd_pipe.generic_flow_execution import (
    execute_generic_flow,
    repostprocess_generic_flow,
    verify_checked_mesh,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    GenericFlowPostprocessAdmission,
    GenericFlowSettingsAdmission,
    admit_generic_flow_postprocess_settings,
)
from app.modules.bluecad.cfd_pipe.light_exposure import ExposureError, expose_tracks
from app.modules.bluecad.cfd_pipe.mesh_limits import MeshLimitAdmission, MeshLimitError, read_host
from app.modules.bluecad.cfd_pipe.mesh_setup import admit_mesh_setup
from app.modules.bluecad.cfd_pipe.probe_results import ProbeResultError, laminar_comparison, turbulent_comparison
from app.modules.bluecad.cfd_pipe.region_mapping import RegionMappingError
from app.modules.bluecad.cfd_pipe.residuals import IterationResiduals
from app.modules.bluecad.cfd_pipe.run_coverage import contract_failure
from app.modules.bluecad.cfd_pipe.run_quality import run_quality
from app.modules.bluecad.cfd_pipe.snappy_execution import run_snappy_mesh
from app.modules.bluecad.cfd_pipe.snappy_settings import MeshSettingError
from app.modules.bluecad.cfd_pipe.streamline_case import VelocityError, read_source_velocity
from app.modules.bluecad.registry import TOOL_FD

MAX_ACTIVE_GLOBAL = 1
MAX_EVENTS = 20000
MAX_EVENT_BYTES = 8 * 1024 * 1024
MAX_EVENTS_PER_READ = 500
MAX_LINE_CHARS = 1000
RUN_RE = re.compile(r"[a-f0-9]{32}")
ACTIVE_STATES = {"queued", "running", "stopping"}
UNCERTAIN_STATES = {"orphaned"}
BLOCKING_STATES = ACTIVE_STATES | UNCERTAIN_STATES
_INTERRUPTED = "The backend stopped while this case was running; no result was recorded."
OWNED_ELSEWHERE = ("Another Jarvis is running the calculations of this data: they can be read here, "
                   "not started, stopped or re-sampled.")
_PATH_TEXT = re.compile(
    r"(?:[A-Za-z]:[\\/][^\s'\"]+|\\\\[^\s'\"]+|"
    r"(?<![A-Za-z0-9._-])/(?:[^\s'\"/]+/)+[^\s'\"]*|"
    r"(?<![A-Za-z0-9._-])/[A-Za-z0-9._-]+(?![A-Za-z0-9._/-]))"
)
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_TOKEN_PREFIX_RE = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pous]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,})")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(api[_ -]?key|apikey|access_token|refresh_token|token|password|passwd|secret(?:_key)?|private_key|authorization)\s*([:=])\s*"
    r"(?:\"(?:[^\"\\]|\\.)*\"?|'(?:[^'\\]|\\.)*'?|[^\s,;'\"]+)"
)
_lock = threading.RLock()
_postprocess_locks: dict[str, threading.Lock] = {}
_executor = ThreadPoolExecutor(max_workers=MAX_ACTIVE_GLOBAL, thread_name_prefix="cfd-case")


def _run_postprocess_lock(run_dir: Path) -> threading.Lock:
    key = str(run_dir.resolve())
    with _lock:
        lock = _postprocess_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _postprocess_locks[key] = lock
        return lock
_active: dict[str, threading.Event] = {}  # run_id -> stop request, only for runs this process is running
_keep_last: dict[str, threading.Event] = {}  # run_id -> cooperative stop-and-keep-last-state request
_checkpoint_pause: dict[str, threading.Event] = {}  # run_id -> cooperative checkpoint writeNow pause request
_run_fds: dict[str, int] = {}  # run_id -> the run's lock descriptor, inherited by every tool of the run
_held: dict[str, Path] = {}  # run dirs holding admission (live lock survivor OR conservative legacy_unverified)
_recovered_root: Path | None = None  # the data root recovered since this process took its ownership
_refused_roots: set[Path] = set()
_reserved: dict[tuple[str, str], object] = {}  # (workspace_id, component_id) -> holder of the slot between runs
_holder: ContextVar[object | None] = ContextVar("cfd_slot_holder", default=None)
_start_mono: dict[str, float] = {}  # run_id -> monotonic start timestamp for honest timing sidecars


class CaseRunError(Exception):
    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _write(path: Path, value: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(value, sort_keys=True, allow_nan=False), encoding="utf-8")
    os.replace(tmp, path)


def _sanitize_log_line(value: str, limit: int = MAX_LINE_CHARS) -> str:
    text = _BEARER_RE.sub("Bearer [redacted]", value)
    text = _TOKEN_PREFIX_RE.sub("[redacted]", text)
    text = _SECRET_ASSIGN_RE.sub(r"\1\2[redacted]", text)
    text = _PATH_TEXT.sub("<path>", text)
    text = text.replace("\r", " ").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _plain(value: str, limit: int = 300) -> str:
    text = " ".join(_sanitize_log_line(value, limit=max(limit, len(value) + 32)).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _component_dir(workspace_id: str, component_id: str) -> Path:
    return build_paths().workspaces_dir / workspace_id / "design_cfd_runs" / component_id


def _run_dir(workspace_id: str, component_id: str, run_id: str) -> Path:
    if not RUN_RE.fullmatch(run_id):
        raise CaseRunError("cfd_run_not_found", "CFD run was not found", 404)
    return _component_dir(workspace_id, component_id) / run_id


def discard_run_dir(workspace_id: str, component_id: str, run_id: str) -> None:
    """Remove an uncommitted run directory when a database transaction fails after disk creation."""
    with _lock:
        shutil.rmtree(_run_dir(workspace_id, component_id, run_id), ignore_errors=True)


def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads((path / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: invalid JSON or invalid UTF-8
        raise CaseRunError("cfd_run_not_found", "CFD run was not found", 404) from exc
    if not isinstance(value, dict) or not isinstance(value.get("state"), str):
        raise CaseRunError("cfd_run_not_found", "CFD run was not found", 404)
    return value


def _interrupt(path: Path, record: dict[str, Any]) -> dict[str, Any]:
    now = _now()
    record = {**record, "state": "interrupted", "finished_at": now, "message": _INTERRUPTED,
              "ownership_status": "freed", "liveness_certainty": "confirmed_free"}
    _write(path / "run.json", record)
    run_timing.record_unobserved_gap(path, path.name, record)
    if run_timing.timing_path(path, path.name).is_file():
        run_timing.update_timing(path, path.name, last_observed_at=now, ended_at=now)
    return record


def _mark_orphaned(path: Path, record: dict[str, Any], *, state_kind: str) -> dict[str, Any]:
    """Preserve a surviving run (or uncertain legacy record) without signalling it."""
    if state_kind == "held":
        pids = run_ownership.holders(path)
        numbers = ", ".join(map(str, pids)) or "unknown"
        if record.get("state") in ACTIVE_STATES:
            updated = {
                **record,
                "state": "orphaned",
                "ownership_status": "orphaned",
                "liveness_certainty": "live_lock_held",
                "holder_pids": pids,
                "message": (
                    f"Processes of this run are still alive (process numbers: {numbers}); "
                    "survivor preserved as orphaned and keeps the run slot until verified free or stopped."
                ),
            }
            _write(path / "run.json", updated)
            run_timing.record_unobserved_gap(path, path.name, updated)
            return updated
        # Finished run whose orphan resampling tool still holds run.lock: preserve solve state!
        updated = {
            **record,
            "ownership_status": "orphaned",
            "liveness_certainty": "live_lock_held",
            "holder_pids": pids,
            "postprocess_export_valid": False,
            "postprocess_export_error": (
                f"Orphaned post-process tool still holds the run lock (process numbers: {numbers}); "
                "the finished solve state is preserved and the run slot stays held."
            ),
        }
        _write(path / "run.json", updated)
        return updated
    # Missing, unreadable, or unsupported lock state on an active record: conservatively uncertain!
    updated = {
        **record,
        "state": "orphaned",
        "ownership_status": "legacy_unverified",
        "liveness_certainty": "uncertain",
        "lock_state": state_kind,
        "message": (
            f"Run lock state is {state_kind}; liveness is uncertain. "
            "Not signalled and not marked interrupted; admission stays held until explicit operator verification."
        ),
    }
    _write(path / "run.json", updated)
    run_timing.record_unobserved_gap(path, path.name, updated)
    return updated


def _fail_submission(path: Path, record: dict[str, Any], exc: BaseException) -> None:
    """Record a submission failure so run.json is never left as a stale queued record."""
    message = _plain(f"Failed to submit run worker: {exc}") or type(exc).__name__
    _write(path / "run.json", {**record, "state": "failed", "finished_at": _now(), "message": message})


def _recover() -> int:
    """Scan runs without ever signalling survivors; reserve ``_held`` before admitting anything new."""
    recovered = 0
    data_root = build_paths().workspaces_dir
    for key, held_path in list(_held.items()):
        if not held_path.exists() or not held_path.resolve().is_relative_to(data_root.resolve()):
            del _held[key]
    for found in data_root.glob("*/design_cfd_runs/*/*/run.json"):
        path = found.parent
        if path.name in _active:
            continue
        try:
            record = _read(path)
        except CaseRunError:
            continue
        lock = run_ownership.lock_state(path)
        if lock == "held":
            _held[str(path)] = path
            _mark_orphaned(path, record, state_kind="held")
            recovered += 1
        elif lock in ("missing", "unreadable", "unsupported"):
            if record.get("state") in BLOCKING_STATES:
                _held[str(path)] = path
                _mark_orphaned(path, record, state_kind=lock)
                recovered += 1
            else:
                _held.pop(str(path), None)
        else:  # demonstrably "free" on a supported host
            _held.pop(str(path), None)
            if record.get("state") in BLOCKING_STATES:
                _interrupt(path, record)
                recovered += 1
    return recovered


def recover_interrupted() -> int:
    """At backend start (or late reacquisition): acquire owner lock and scan survivors without signalling."""
    global _recovered_root
    with _lock:
        root = build_paths().data_root.resolve()
        if not run_ownership.acquire_owner(root):
            _refused_roots.add(root)
            return 0
        _refused_roots.discard(root)
        recovered = _recover()
        _recovered_root = root
    return recovered


def _owns(*, retry: bool = True) -> bool:
    """Whether this process owns the data root's runs; every acquisition scans survivors first."""
    with _lock:
        root = build_paths().data_root.resolve()
        if not retry and root in _refused_roots:
            return False
        if root != _recovered_root:
            recover_interrupted()
        return root == _recovered_root


def require_owner() -> None:
    if not _owns():
        raise CaseRunError("cfd_runs_owned_elsewhere", OWNED_ELSEWHERE, 409)


def owned_elsewhere() -> str | None:
    """The message for readers while another backend owns the runs."""
    return OWNED_ELSEWHERE if run_ownership.owned_elsewhere(build_paths().data_root) else None


def _retest_held() -> None:
    """Release the slot of every held run whose lock is now demonstrably free; call under ``_lock`` as owner."""
    for key, path in list(_held.items()):
        lock = run_ownership.lock_state(path)
        if lock == "held" or lock in ("missing", "unreadable", "unsupported"):
            continue
        del _held[key]
        try:
            record = _read(path)
        except CaseRunError:
            continue
        if record.get("state") in BLOCKING_STATES:
            _interrupt(path, record)


def _settled(path: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Never kill or fabricate results; only a demonstrably free ``run.lock`` becomes ``interrupted``."""
    with _lock:
        if record.get("state") in ACTIVE_STATES and record["run_id"] not in _active and _owns(retry=False):
            record = _read(path)  # the worker may have finished between the caller's read and this lock
            if record.get("state") in ACTIVE_STATES and record["run_id"] not in _active:
                lock = run_ownership.lock_state(path)
                if lock == "held":
                    _held[str(path)] = path
                    return _mark_orphaned(path, record, state_kind="held")
                if lock in ("missing", "unreadable", "unsupported"):
                    _held[str(path)] = path
                    return _mark_orphaned(path, record, state_kind=lock)
                _held.pop(str(path), None)
                record = _interrupt(path, record)
        elif record.get("state") in UNCERTAIN_STATES and record["run_id"] not in _active and _owns(retry=False):
            lock = run_ownership.lock_state(path)
            if lock == "free":
                _held.pop(str(path), None)
                record = _interrupt(path, record)
            elif lock == "held" or lock in ("missing", "unreadable", "unsupported"):
                _held[str(path)] = path
    return record


def _begin_timing(path: Path, run_id: str, started_at: str) -> None:
    start_m = time.monotonic()
    _start_mono[run_id] = start_m
    run_timing.write_timing(
        path,
        run_id,
        {
            "active_elapsed_s": 0.0,
            "paused_elapsed_s": 0.0,
            "unobserved_gap_s": 0.0,
            "started_at": started_at,
            "last_observed_at": started_at,
            "ended_at": None,
            "run_started_mono": start_m,
            "run_boot_id": calc_watch_checkpoint._read_boot_id(),
        },
    )


def _touch_timing(path: Path, run_id: str, *, ended: bool = False) -> None:
    start_m = _start_mono.get(run_id)
    if start_m is None:
        return
    now = _now()
    current = run_timing.read_timing(path, run_id)
    paused_done = float(current.get("paused_elapsed_s") or 0.0)
    run_start_m = current.get("run_started_mono")
    boot_id = calc_watch_checkpoint._read_boot_id()
    same_boot = boot_id is not None and current.get("run_boot_id") == boot_id
    if isinstance(run_start_m, (int, float)) and not isinstance(run_start_m, bool) and same_boot:
        elapsed = round(max((time.monotonic() - float(run_start_m)) - paused_done, 0.0), 3)
    elif current.get("run_boot_id") is None and run_id in _start_mono:
        elapsed = round(max(time.monotonic() - start_m, 0.0), 3)
    else:
        # A persisted monotonic origin from another boot has no duration meaning here.
        run_timing.record_unobserved_gap(path, run_id)
        current = run_timing.read_timing(path, run_id)
        elapsed = current.get("active_elapsed_s")
    run_timing.update_timing(
        path,
        run_id,
        active_elapsed_s=elapsed,
        paused_elapsed_s=round(paused_done, 3),
        last_observed_at=now,
        ended_at=now if ended else None,
    )
    if ended:
        _start_mono.pop(run_id, None)


def read_run_timing(workspace_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    path = _run_dir(workspace_id, component_id, run_id)
    record = _read(path)
    return run_timing.read_timing(path, run_id, record)


def _with_run_lock(run_id: str, perform: Callable[..., None], *args: Any, **kwargs: Any) -> None:
    token = TOOL_FD.set(_run_fds.get(run_id))
    try:
        perform(*args, **kwargs)
    finally:
        TOOL_FD.reset(token)
        if (fd := _run_fds.pop(run_id, None)) is not None:
            os.close(fd)


def _submit(path: Path, run_id: str, perform: Callable[..., None], *args: Any, **kwargs: Any) -> None:
    """Queue one run worker holding the run's lock."""
    fd = run_ownership.lock_run(path)
    if fd is not None:
        _run_fds[run_id] = fd
    try:
        _executor.submit(_with_run_lock, run_id, perform, *args, **kwargs)
    except RuntimeError:
        if (fd := _run_fds.pop(run_id, None)) is not None:
            os.close(fd)
        raise


def _close_run(path: Path, run_id: str, *, paused: bool = False) -> bool:
    """Before a final state: close our own run-lock fd (never ``LOCK_UN``) and check without signalling.

    Returns False when a descendant still holds ``run.lock`` or lock state is uncertain: the survivor is
    preserved as ``orphaned`` (never killed), writes no final state, and keeps the run slot.
    """
    TOOL_FD.set(None)  # the number may be reused once closed
    if (fd := _run_fds.pop(run_id, None)) is not None:
        os.close(fd)  # never LOCK_UN, which would free the lock for the descendants too
    lock = run_ownership.lock_state(path)
    if lock == "free":
        if paused:
            run_timing.record_pause_started(
                path,
                run_id,
                paused_at_mono=time.monotonic(),
                boot_id=calc_watch_checkpoint._read_boot_id(),
            )
            _start_mono.pop(run_id, None)
        else:
            _touch_timing(path, run_id, ended=True)
        return True
    _touch_timing(path, run_id, ended=False)
    _start_mono.pop(run_id, None)
    with _lock:
        _held[str(path)] = path
        _active.pop(run_id, None)
        _keep_last.pop(run_id, None)
        _checkpoint_pause.pop(run_id, None)
        try:
            record = _read(path)
            _mark_orphaned(path, record, state_kind=lock)
        except CaseRunError:
            pass
    return False


def resolve_legacy_run(
    workspace_id: str,
    component_id: str,
    run_id: str,
    *,
    verified_not_running: bool,
    operator_note: str = "",
) -> dict[str, Any]:
    """Explicit operator resolution for a ``legacy_unverified`` active record (never signals any process)."""
    require_owner()
    if not verified_not_running:
        raise CaseRunError("cfd_legacy_unverified", "Operator must confirm the run is not running before resolving.", 409)
    path = _run_dir(workspace_id, component_id, run_id)
    with _lock:
        record = _read(path)
        if record.get("ownership_status") != "legacy_unverified":
            raise CaseRunError("cfd_legacy_resolution_invalid", "Run is not in legacy_unverified state.", 409)
        now = _now()
        note = _plain(operator_note) or "Operator confirmed process is no longer running."
        updated = {
            **record,
            "state": "interrupted",
            "ownership_status": "operator_resolved",
            "liveness_certainty": "operator_verified_stopped",
            "finished_at": now,
            "message": f"Resolved by operator verification: {note}",
        }
        _write(path / "run.json", updated)
        _held.pop(str(path), None)
        return {**updated, "live": False}


class _Events:
    def __init__(self, path: Path) -> None:
        self.path, self.count, self.size, self.truncated = path / "events.jsonl", 0, 0, False
        self._lock = threading.Lock()  # tool output may arrive from several reader threads

    def emit(self, kind: str, **fields: Any) -> None:
        with self._lock:
            if self.count >= MAX_EVENTS or self.truncated:
                self.truncated = True
                return
            event = {"seq": self.count + 1, "kind": kind, "emitted_at": _now(), **fields}
            line = json.dumps(event, sort_keys=True, allow_nan=False) + "\n"
            if self.size + len(line) > MAX_EVENT_BYTES:
                self.truncated = True
                return
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
            self.count += 1
            self.size += len(line)

    def log(self, stream: str, line: str) -> None:
        self.emit("log", stream=stream[:40], line=_sanitize_log_line(line, limit=MAX_LINE_CHARS))  # longest tool id is 30

    def residual(self, row: IterationResiduals) -> None:
        # A non-finite residual (a diverging solver prints nan) is not valid JSON: report null, invent no number.
        value = _finite(row.model_dump(mode="json"))
        self.emit("residual", **value, max_normalized_residual=_finite(row.max_normalized_residual))


def _finite(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, list):
        return [_finite(item) for item in value]
    if isinstance(value, tuple):
        return [_finite(item) for item in value]
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    return value


PROBE_DIR = Path("postProcessing") / "pipe_probes"


def _unmeasured(reason: str) -> dict[str, Any]:
    return {"status": "unmeasured", "reason": _plain(reason) or "no result was measured"}


def _probe_texts(case: Path) -> tuple[str, str]:
    """The final-time pressure and velocity probe files of the case's own ``pipe_probes`` function object."""
    times = []
    for directory in (case / PROBE_DIR).glob("*") if (case / PROBE_DIR).is_dir() else []:
        try:
            times.append((float(directory.name), directory))
        except ValueError:
            continue
    for _, directory in sorted(times, key=lambda item: item[0], reverse=True):
        if (directory / "p").is_file() and (directory / "U").is_file():
            return (directory / "p").read_text(encoding="utf-8"), (directory / "U").read_text(encoding="utf-8")
    raise ProbeResultError("the case wrote no pressure and velocity probe files")


def measure_run(contract: PipeStudyContract, case: Path, execution: Any) -> dict[str, Any]:
    """Developed-section measurement of a finished case from its own probe files; never raises."""
    try:
        pressure, velocity = _probe_texts(case)
        compare = laminar_comparison if contract.regime == "laminar" else turbulent_comparison
        comparison = compare(contract, pressure, velocity)
        manifest = execution.mesh.case_manifest
        check = execution.mesh.check
        report = getattr(check, "report", None)
        cells = report.cells if report is not None else getattr(getattr(check, "plan", None), "cell_count", None)
        versions = {str(k): str(v) for k, v in ((manifest or {}).get("tool_versions") or {}).items()}
        if execution.solver is not None and execution.solver.solver_version:
            versions["openfoam_simplefoam"] = execution.solver.solver_version
        gradient = _finite(comparison["pressure_gradient_pa_m"])
        if gradient is None:
            raise ValueError("pressure gradient is not finite")
        return {"status": "measured", "reason": None, "regime": contract.regime,
                "pressure_gradient_pa_m": gradient,
                "wall_shear_pa": gradient * contract.diameter_m / 4.0,
                "wall_shear_method": "developed_pipe_force_balance",
                "reynolds": contract.reynolds,
                "mesh_level": contract.mesh_level, "cells": cells,
                "case_manifest_digest": manifest_digest(manifest) if manifest else None,
                "tool_versions": dict(sorted(versions.items())), "comparison": _finite(comparison)}
    except (ProbeResultError, OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return _unmeasured(f"probe results could not be read: {exc}")


def _perform(path: Path, run_id: str, contract: PipeStudyContract, stop: threading.Event,
             processors: int = 1, keep_last: threading.Event | None = None) -> None:
    events = _Events(path)
    execution: Any = None
    measurement: dict[str, Any] | None = None
    pre_stopped = False
    final: dict[str, Any] = {}
    try:
        with _lock:
            record = _read(path)
            if stop.is_set() or (keep_last is not None and keep_last.is_set()):  # stopped while queued: never start tools
                final = {"state": "stopped", "message": "Stopped before the case started."}
                pre_stopped = True
            else:
                started_at = _now()
                _write(path / "run.json", {**record, "state": "running", "started_at": started_at})
                _begin_timing(path, run_id, started_at)
        if not pre_stopped:
            execution = execute_pipe_case(contract, path / "case", cancel=stop, keep_last=keep_last,
                                          on_log=events.log, on_residual=events.residual, processors=processors)
            if execution.status == "finished":
                measurement = measure_run(contract, path / "case", execution)
    except Exception as exc:  # noqa: BLE001 - an unexpected failure ends the run truthfully, without a traceback
        execution = None
        measurement = None
        pre_stopped = False
        final = {"message": _plain(str(exc)) or type(exc).__name__}
    with _lock:
        if not pre_stopped:
            if execution is not None:
                kept_stop = bool(keep_last is not None and keep_last.is_set())
                if stop.is_set():
                    state = "stopped"
                elif execution.status == "finished":
                    state = "finished"
                elif kept_stop and (
                    (execution.solver is None and "CANCELLED" in (execution.mesh.reason or ""))
                    or (execution.solver is not None and execution.solver.reason == "CANCELLED")
                ):
                    state = "stopped"
                else:
                    state = execution.status
                user_stopped_kept = state == "finished" and bool(execution.solver and execution.solver.user_stopped_kept)
                residual_converged = (
                    False
                    if (user_stopped_kept or state != "finished")
                    else bool(execution.solver and execution.solver.residual_converged)
                )
                summary = {
                    "case_status": execution.status,
                    "mesh_status": execution.mesh.status,
                    "mesh_reason": _plain(execution.mesh.reason or "") or None,
                    "solver_status": execution.solver.status if execution.solver else None,
                    "solver_reason": _plain(execution.solver.reason or "") or None if execution.solver else None,
                    "residual_converged": residual_converged,
                    "user_stopped_kept": user_stopped_kept,
                    "iterations": len(execution.solver.iterations) if execution.solver else 0,
                }
                final = {"state": state, **summary}
                if state == "finished" and measurement is not None:
                    final["measurement"] = measurement
            else:
                final["state"] = "stopped" if stop.is_set() else "failed"
        if not _close_run(path, run_id):
            return
        final.setdefault("measurement", _unmeasured(f"the run is {final['state']}; it produced no measurement"))
        record = _read(path)
        _write(path / "run.json", {**record, **final, "finished_at": _now(), "events": events.count,
                                   "events_truncated": events.truncated})
        _active.pop(run_id, None)
        _keep_last.pop(run_id, None)


def _admit_start(workspace_id: str, component_id: str) -> None:
    """One active/orphaned/uncertain run per component, and the global capacity; call under ``_lock``."""
    require_owner()
    _retest_held()
    others = {key: owner for key, owner in _reserved.items() if owner is not _holder.get()}
    for record in _records(workspace_id, component_id):
        if record["state"] in BLOCKING_STATES:
            kind = record.get("kind")
            what = (
                "mesh run"
                if kind == "mesh"
                else "generic flow run"
                if kind == "generic_flow"
                else "light history run"
                if kind == "light_history"
                else "CFD case"
            )
            detail = f"; {record['message']}" if record.get("state") in UNCERTAIN_STATES and record.get("message") else ""
            raise CaseRunError("cfd_run_active", f"A {what} of this component is already running or held "
                               f"({record['run_id']}); stop or verify it before starting another{detail}", 409)
    comp_prefix = _component_dir(workspace_id, component_id).resolve()
    if any(p.resolve().is_relative_to(comp_prefix) for p in _held.values()):
        raise CaseRunError("cfd_run_active", "An orphaned or unverified run of this component still holds the slot; "
                           "verify or stop it before starting another", 409)
    if (workspace_id, component_id) in others:
        raise CaseRunError("cfd_run_active", "A CFD operation or Fluid start of this component is in progress; "
                           "stop it or wait for it to end", 409)
    active_and_held = set(_active) | {p.name for p in _held.values()}
    if len(active_and_held) + len(others) >= MAX_ACTIVE_GLOBAL:
        raise CaseRunError("cfd_run_capacity", "Too many CFD cases are running; try again shortly", 429)


def reserve_slot(workspace_id: str, component_id: str, holder: object) -> None:
    """Admit ``holder`` and keep the run slot for it, so that nothing it writes before a run can be refused one."""
    with _lock:
        _admit_start(workspace_id, component_id)
        _reserved[(workspace_id, component_id)] = holder


def release_slot(holder: object) -> None:
    with _lock:
        for key in [key for key, owner in _reserved.items() if owner is holder]:
            del _reserved[key]


@contextmanager
def holding_slot(holder: object) -> Iterator[None]:
    """Starts made inside are admitted into the slot ``holder`` reserved."""
    token = _holder.set(holder)
    try:
        yield
    finally:
        _holder.reset(token)


def _perform_mesh(path: Path, run_id: str, setup: dict[str, Any], geometry_spec: dict[str, Any],
                  stop: threading.Event) -> None:
    events = _Events(path)
    try:
        with _lock:
            record = _read(path)
            if stop.is_set():
                final: dict[str, Any] = {"state": "stopped", "message": "Stopped before the mesh run started."}
            else:
                started_at = _now()
                _write(path / "run.json", {**record, "state": "running", "started_at": started_at})
                _begin_timing(path, run_id, started_at)
                final = {}
        if not final:
            try:
                admitted = admit_mesh_setup(setup, geometry_spec, read_host(build_paths().data_root))
            except (RegionMappingError, MeshSettingError, MeshLimitError, OSError) as exc:
                final = {"state": "stopped" if stop.is_set() else "failed", "message": _plain(str(exc)),
                         "refused_at": "admission"}
            else:
                if stop.is_set():
                    raise RuntimeError("Stopped before the mesh tools started.")
                (path / "case").mkdir()
                execution = run_snappy_mesh(admitted.region, admitted.settings, admitted.limits, path / "case",
                                            location_point=admitted.location_point, cancel=stop,
                                            on_log=events.log, bands=admitted.bands)
                state = "stopped" if stop.is_set() else "finished" if execution.status == "meshed" else "failed"
                final = {"state": state, "mesh": _finite(execution.model_dump(mode="json"))}
    except Exception as exc:  # noqa: BLE001 - an unexpected failure ends the run truthfully, without a traceback
        final = {"state": "stopped" if stop.is_set() else "failed",
                 "message": _plain(str(exc)) or type(exc).__name__}
    if not _close_run(path, run_id):
        return
    with _lock:
        record = _read(path)
        _write(path / "run.json", {**record, **final, "finished_at": _now(), "events": events.count,
                                   "events_truncated": events.truncated})
        _active.pop(run_id, None)


def start_mesh_run(workspace_id: str, component_id: str, setup: dict[str, Any], setup_digest: str,
                   candidate_digest: str, geometry_spec: dict[str, Any], source: str = "unknown") -> dict[str, Any]:
    """Queue one mesh run of a saved setup; the caller has checked the setup against the current attachment."""
    with _lock:
        _admit_start(workspace_id, component_id)
        run_id = uuid4().hex
        path = _component_dir(workspace_id, component_id) / run_id
        path.mkdir(parents=True, exist_ok=False)
        record = {"run_id": run_id, "component_id": component_id, "kind": "mesh", "state": "queued",
                  "setup_digest": setup_digest, "candidate_digest": candidate_digest,
                  "setup_file_digest": _json_digest(setup),
                  "source": source if source in {"user", "agent"} else "unknown", "queued_at": _now(),
                  "authority": "mesh evidence only; not a validated flow result and no Process field"}
        _write(path / "setup.json", setup)
        _write(path / "geometry_spec.json", geometry_spec)
        _write(path / "run.json", record)
        (path / "events.jsonl").touch()
        stop = threading.Event()
        _active[run_id] = stop
        try:
            _submit(path, run_id, _perform_mesh, path, run_id, setup, geometry_spec, stop)
        except (OSError, RuntimeError) as exc:
            _active.pop(run_id, None)
            _fail_submission(path, record, exc)
            raise
    return {**record, "live": True}


def _json_digest(value: Any) -> str:
    """Digest of ``setup.json`` as pinned, so a historical run's setup can be checked without reshaping it."""
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


def read_mesh_run(workspace_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    path = _run_dir(workspace_id, component_id, run_id)
    record = _settled(path, _read(path))
    if record.get("kind") != "mesh":
        raise CaseRunError("cfd_run_not_found", "Mesh run was not found", 404)
    try:
        setup = json.loads((path / "setup.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        setup = None
    return {**record, "live": record["state"] in ACTIVE_STATES, "setup": setup}


def _perform_generic_flow(
    path: Path,
    run_id: str,
    admission: GenericFlowSettingsAdmission,
    mesh_run_id: str,
    mesh_run_record: dict[str, Any],
    mesh_setup: dict[str, Any],
    mesh_case_dir: Path,
    candidate_digest: str,
    mesh_setup_digest: str,
    stop: threading.Event,
    pre_execute_check: Callable[[], str | None] | None = None,
    keep_last: threading.Event | None = None,
    postprocess: GenericFlowPostprocessAdmission | None = None,
    checkpoint_pause: threading.Event | None = None,
    resume_from_checkpoint: bool = False,
) -> None:
    events = _Events(path)
    execution: Any = None
    pre_stopped = False
    final: dict[str, Any] = {}
    try:
        with _lock:
            record = _read(path)
            if stop.is_set() or (keep_last is not None and keep_last.is_set()):
                final = {"state": "stopped", "message": "Stopped before the generic flow run started."}
                pre_stopped = True
            else:
                started_at = _now()
                _write(path / "run.json", {**record, "state": "running", "started_at": started_at})
                if resume_from_checkpoint:
                    current_t = run_timing.read_timing(path, run_id, record)
                    if current_t.get("timing_source") == "monotonic_sidecar":
                        anchor = time.monotonic() - float(current_t.get("active_elapsed_s") or 0.0) - float(
                            current_t.get("paused_elapsed_s") or 0.0
                        )
                        run_timing.update_timing(
                            path, run_id, run_started_mono=anchor,
                            run_boot_id=calc_watch_checkpoint._read_boot_id(),
                        )
                        _start_mono[run_id] = anchor
                    else:
                        _begin_timing(path, run_id, started_at)
                else:
                    _begin_timing(path, run_id, started_at)
        if not pre_stopped and pre_execute_check is not None:
            stale_reason = pre_execute_check()
            if stale_reason:
                final = {
                    "status": "refused",
                    "reasons": ["SETUP_CHANGED_BEFORE_START"],
                    "message": _plain(stale_reason),
                }
        if not pre_stopped and not final:
            if not resume_from_checkpoint:
                (path / "case").mkdir()
            execution = execute_generic_flow(
                admission,
                mesh_run_id=mesh_run_id,
                mesh_run_record=mesh_run_record,
                mesh_setup=mesh_setup,
                mesh_case_dir=mesh_case_dir,
                case_dir=path / "case",
                current_candidate_digest=candidate_digest,
                current_mesh_setup_digest=mesh_setup_digest,
                expected_setup_digest=admission.setup_digest,
                postprocess=postprocess,
                cancel=stop,
                keep_last=keep_last,
                checkpoint_pause=checkpoint_pause,
                resume_from_checkpoint=resume_from_checkpoint,
                manifest_dir=path,
                on_log=events.log,
                on_residual=events.residual,
                on_progress=lambda values: events.emit("progress", **values),
            )
    except Exception as exc:  # noqa: BLE001 - an unexpected failure ends the run truthfully, without a traceback
        execution = None
        pre_stopped = False
        final = {"message": _plain(str(exc)) or type(exc).__name__}
    with _lock:
        is_paused = False
        if not pre_stopped:
            if execution is not None:
                payload = _finite(execution.model_dump(mode="json"))
                kept_stop = bool(keep_last is not None and keep_last.is_set())
                if stop.is_set():
                    state = "stopped"
                elif execution.status == "paused" and execution.checkpoint_paused:
                    state = "paused"
                    is_paused = True
                elif execution.status == "finished":
                    state = "finished"
                elif kept_stop and "CANCELLED" in execution.reasons:
                    state = "stopped"
                else:
                    state = "failed"
                user_stopped_kept = state == "finished" and bool(execution.user_stopped_kept)
                payload["user_stopped_kept"] = user_stopped_kept
                if user_stopped_kept or state != "finished":
                    payload["residual_converged"] = False
                final = {"state": state, **payload}
                if state in {"failed", "stopped"} and execution.reasons:
                    final["message"] = _plain("; ".join(execution.reasons))
                elif is_paused:
                    final["paused_at"] = _now()
                    final["message"] = f"Paused at verified checkpoint time {execution.checkpoint_time}."
            else:
                final["state"] = "stopped" if stop.is_set() else "failed"
        if not _close_run(path, run_id, paused=is_paused):
            return
        record = _read(path)
        write_payload = {
            **record,
            **final,
            "events": events.count,
            "events_truncated": events.truncated,
        }
        if not is_paused:
            write_payload["finished_at"] = _now()
        _write(path / "run.json", write_payload)
        _active.pop(run_id, None)
        _keep_last.pop(run_id, None)
        _checkpoint_pause.pop(run_id, None)


def start_generic_flow_run(
    workspace_id: str,
    component_id: str,
    admission: GenericFlowSettingsAdmission,
    *,
    mesh_run_id: str,
    mesh_run_record: dict[str, Any],
    mesh_setup: dict[str, Any],
    mesh_case_dir: Path | None = None,
    candidate_digest: str,
    mesh_setup_digest: str,
    source: str = "unknown",
    pre_execute_check: Callable[[], str | None] | None = None,
    postprocess: GenericFlowPostprocessAdmission | None = None,
) -> dict[str, Any]:
    """Queue one Spec 491 generic flow/heat run on a verified Spec 478 mesh."""
    resolved_mesh_case_dir = (
        mesh_case_dir if mesh_case_dir is not None else (_run_dir(workspace_id, component_id, mesh_run_id) / "case")
    )
    resolved_post = admit_generic_flow_postprocess_settings(None, None) if postprocess is None else postprocess
    settings_payload = {"values": dict(admission.values), "sources": dict(admission.sources)}
    postprocess_payload = {"values": dict(resolved_post.values), "sources": dict(resolved_post.sources)}
    with _lock:
        _admit_start(workspace_id, component_id)
        run_id = uuid4().hex
        path = _component_dir(workspace_id, component_id) / run_id
        path.mkdir(parents=True, exist_ok=False)
        record = {
            "run_id": run_id,
            "component_id": component_id,
            "kind": "generic_flow",
            "state": "queued",
            "solver_mode": admission.values["solver_mode"],
            "settings": _finite(settings_payload),
            "setup_digest": admission.setup_digest,
            "postprocess_settings": _finite(postprocess_payload),
            "postprocess_setup_digest": resolved_post.postprocess_setup_digest,
            "mesh_run_id": mesh_run_id,
            "candidate_digest": candidate_digest,
            "mesh_setup_digest": mesh_setup_digest,
            "source": source if source in {"user", "agent"} else "unknown",
            "queued_at": _now(),
            "qualifies_publication": False,
            "authority": "generic CFD flow/heat evidence only; grants no reduced-model publication",
        }
        _write(
            path / "setup.json",
            {
                "mesh_run_id": mesh_run_id,
                "settings": _finite(settings_payload),
                "setup_digest": admission.setup_digest,
                "postprocess_settings": _finite(postprocess_payload),
                "postprocess_setup_digest": resolved_post.postprocess_setup_digest,
                "candidate_digest": candidate_digest,
                "mesh_setup_digest": mesh_setup_digest,
            },
        )
        _write(path / "run.json", record)
        (path / "events.jsonl").touch()
        from app.modules.coding.simulation_reports import register_run

        register_run(
            workspace_id,
            "cfd_generic_flow",
            run_id,
            component_id,
            queued_at=record["queued_at"] if isinstance(record["queued_at"], str) else None,
        )
        stop = threading.Event()
        solver_mode = admission.values["solver_mode"]
        cp_supported, _cp_code, _cp_en, _cp_it = calc_watch_checkpoint.checkpoint_support(solver_mode)
        keep_last = None if solver_mode == "twoPhaseEulerFoam" else threading.Event()
        checkpoint_pause = threading.Event() if cp_supported else None
        _active[run_id] = stop
        if keep_last is not None:
            _keep_last[run_id] = keep_last
        if checkpoint_pause is not None:
            _checkpoint_pause[run_id] = checkpoint_pause
        try:
            _submit(
                path,
                run_id,
                _perform_generic_flow,
                path,
                run_id,
                admission,
                mesh_run_id,
                mesh_run_record,
                mesh_setup,
                resolved_mesh_case_dir,
                candidate_digest,
                mesh_setup_digest,
                stop,
                pre_execute_check,
                keep_last,
                resolved_post,
                checkpoint_pause,
            )
        except (OSError, RuntimeError) as exc:
            _active.pop(run_id, None)
            _keep_last.pop(run_id, None)
            _checkpoint_pause.pop(run_id, None)
            _fail_submission(path, record, exc)
            raise
    return {**record, "live": True}


def read_generic_flow_run(workspace_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    path = _run_dir(workspace_id, component_id, run_id)
    record = _settled(path, _read(path))
    if record.get("kind") != "generic_flow":
        raise CaseRunError("cfd_run_not_found", "Generic CFD run was not found", 404)
    return {**record, "live": record["state"] in ACTIVE_STATES}


def read_generic_flow_run_fields_3d(
    workspace_id: str,
    component_id: str,
    run_id: str,
    *,
    include_geometry: bool = True,
) -> dict[str, Any]:
    """Read a complete export and its matching provenance under the per-run lock."""
    path = _run_dir(workspace_id, component_id, run_id)
    with _run_postprocess_lock(path):
        return _read_generic_flow_run_fields_3d(path, run_id, include_geometry=include_geometry)


def _read_generic_flow_run_fields_3d(
    path: Path, run_id: str, *, include_geometry: bool = True
) -> dict[str, Any]:
    record = _settled(path, _read(path))
    if record.get("kind") != "generic_flow":
        raise CaseRunError("cfd_run_not_found", "Generic CFD run was not found", 404)

    solver_mode = record.get("solver_mode")
    settings_values = (record.get("settings") or {}).get("values") or {}
    postprocess_settings = record.get("postprocess_settings") or {}
    postprocess_values = postprocess_settings.get("values") or {}
    provenance = {
        "run_id": run_id,
        "solver_mode": solver_mode,
        "final_time": record.get("final_time"),
        "mesh_run_id": record.get("mesh_run_id"),
        "candidate_digest": record.get("candidate_digest"),
        "mesh_setup_digest": record.get("mesh_setup_digest"),
        "setup_digest": record.get("setup_digest"),
        "postprocess_setup_digest": record.get("postprocess_setup_digest"),
        "postprocess_settings": postprocess_settings,
        "rho_ref_kg_m3": settings_values.get("rho_ref"),
        "tool_versions": record.get("tool_versions") or {},
        "residual_converged": bool(record.get("residual_converged", False)),
        "user_stopped_kept": bool(record.get("user_stopped_kept", False)),
        "coverage": record.get("coverage") or {},
    }

    if solver_mode == "twoPhaseEulerFoam":
        return {
            **provenance,
            "status": "unavailable",
            "source_files": [],
            "reason": "3D surface field export is not supported for twoPhaseEulerFoam yet.",
        }
    if record["state"] != "finished":
        return {
            **provenance,
            "status": "unavailable",
            "source_files": [],
            "reason": f"the run is {record['state']}; 3D fields exist only for a finished run",
        }
    postprocess_runs = [
        run for run in record.get("tool_runs") or ()
        if isinstance(run, dict) and run.get("tool") == "openfoam_postprocess"
    ]
    last_postprocess_failed = bool(postprocess_runs) and (
        postprocess_runs[-1].get("returncode") != 0
        or postprocess_runs[-1].get("code") is not None
        or bool(postprocess_runs[-1].get("survivors"))
    )
    if record.get("postprocess_export_valid") is False or (
        record.get("postprocess_export_valid") is None and last_postprocess_failed
    ):
        return {
            **provenance,
            "status": "unavailable",
            "source_files": [],
            "reason": _plain(str(record.get("postprocess_export_error") or
                                 "3D surface re-sampling did not complete; the export provenance is unavailable")),
        }
    if postprocess_values.get("surfaces_enabled") is False:
        return {
            **provenance,
            "status": "unavailable",
            "source_files": [],
            "reason": "3D surface export is disabled (surfaces_enabled=false) for this run",
        }
    case = (path / "case").resolve()
    if not case.is_relative_to(path.resolve()):
        return {
            **provenance,
            "status": "unavailable",
            "source_files": [],
            "reason": "the run case directory is not inside the run",
        }

    if not record.get("final_time"):
        return {**provenance, "status": "unavailable", "source_files": [],
                "reason": "the run has no recorded final solver time"}

    result = read_generic_field_surfaces_3d(
        case,
        final_time=str(record["final_time"]),
        solver_mode=str(solver_mode or ""),
        simulation_type=str(settings_values.get("simulationType", "RAS")),
        patches=record.get("patches") or {},
        cutting_planes=postprocess_values.get("cutting_planes") or (),
        include_geometry=include_geometry,
    )
    if isinstance(result.get("reason"), str):
        result = {**result, "reason": _plain(result["reason"])}
    source_files: list[str] = []
    if result.get("status") == "available":
        seen: set[str] = set()
        for surf in result.get("surfaces") or ():
            for fname in surf.get("source_files") or ():
                if fname not in seen:
                    seen.add(fname)
                    source_files.append(fname)
    return {**provenance, "source_files": source_files, **result}


def repostprocess_generic_flow_run(
    workspace_id: str,
    component_id: str,
    run_id: str,
    postprocess: GenericFlowPostprocessAdmission,
) -> dict[str, Any]:
    """Re-sample 3D surfaces on a finished steady generic CFD run without re-running the solver."""
    require_owner()
    path = _run_dir(workspace_id, component_id, run_id)
    with _run_postprocess_lock(path):
        if run_ownership.is_held(path) or str(path) in _held:
            raise CaseRunError(
                "cfd_run_active",
                "Processes of this run still hold its lock; wait for them to end or stop them explicitly before re-sampling.",
                409,
            )
        record = _settled(path, _read(path))
        if record.get("kind") != "generic_flow":
            raise CaseRunError("cfd_run_not_found", "Generic CFD run was not found", 404)
        if record["state"] != "finished":
            raise CaseRunError(
                "cfd_run_not_finished",
                f"Run is {record['state']}; 3D post-process re-sampling requires a finished run.",
                409,
            )
        solver_mode = record.get("solver_mode")
        if solver_mode not in {"simpleFoam", "buoyantBoussinesqSimpleFoam"}:
            raise CaseRunError(
                "cfd_postprocess_unsupported",
                f"3D post-process re-sampling is not supported for {solver_mode}.",
                409,
            )
        patches = record.get("patches")
        if not isinstance(patches, dict):
            raise CaseRunError(
                "cfd_postprocess_invalid_patches",
                "Run record has malformed patches for 3D post-process re-sampling.",
                409,
            )
        settings_obj = record.get("settings") or {}
        admission = GenericFlowSettingsAdmission(
            values=dict(settings_obj.get("values") or {}),
            sources=dict(settings_obj.get("sources") or {}),
            setup_digest=str(record.get("setup_digest") or ""),
        )
        # Only invalidate existing 3D exports once preconditions pass and we are about to clean/resample.
        invalidated = False

        def _invalidate_export() -> None:
            nonlocal invalidated
            with _lock:
                fresh = _read(path)
                _write(path / "run.json", {**fresh, "postprocess_export_valid": False})
            invalidated = True

        slot_holder = object()
        reserve_slot(workspace_id, component_id, slot_holder)
        try:
            fd = run_ownership.lock_run(path)
            token = TOOL_FD.set(fd)
            try:
                res = repostprocess_generic_flow(
                    admission,
                    postprocess,
                    patches=patches,
                    case_dir=path / "case",
                    final_time=record.get("final_time"),
                    before_run=_invalidate_export,
                )
            except ValueError as exc:
                raise CaseRunError("cfd_postprocess_invalid_patches", _plain(str(exc)), 409) from exc
            finally:
                TOOL_FD.reset(token)
                if fd is not None:
                    os.close(fd)
                # Spec 522: never call run_ownership.stop() on post-close; preserve survivors as orphaned.
                lock = run_ownership.lock_state(path)
                freed = lock == "free"
                if not freed:
                    with _lock:
                        _held[str(path)] = path
                        fresh = _read(path)
                        _mark_orphaned(path, fresh, state_kind=lock)
            if not freed:
                res = {**res, "status": "refused", "reason": "Orphaned post-process tool still holds the run lock; finished solve state preserved."}

            if res.get("status") != "finished":
                reason = _plain(str(res.get("reason") or "3D post-process re-sampling failed"))
                precondition_failed = bool(res.get("precondition_failed")) and not invalidated
                if not precondition_failed or res.get("tool_runs") or res.get("tool_versions"):
                    with _lock:
                        fresh = _read(path)
                        merged_versions = {**(fresh.get("tool_versions") or {}), **(res.get("tool_versions") or {})}
                        merged_tool_runs = [*(fresh.get("tool_runs") or []), *(res.get("tool_runs") or [])]
                        update: dict[str, Any] = {
                            **fresh,
                            "tool_versions": merged_versions,
                            "tool_runs": merged_tool_runs,
                        }
                        if not precondition_failed:
                            update["postprocess_export_valid"] = False
                            update["postprocess_export_error"] = reason
                        _write(path / "run.json", update)
                raise CaseRunError("cfd_postprocess_failed", reason, 409)
            with _lock:
                fresh = _read(path)
                merged_versions = {**(fresh.get("tool_versions") or {}), **(res.get("tool_versions") or {})}
                merged_tool_runs = [*(fresh.get("tool_runs") or []), *(res.get("tool_runs") or [])]
                updated = {
                    **fresh,
                    "postprocess_settings": _finite(res["postprocess_settings"]),
                    "postprocess_setup_digest": res["postprocess_setup_digest"],
                    "postprocess_export_valid": True,
                    "postprocess_export_error": None,
                    "tool_versions": merged_versions,
                    "tool_runs": merged_tool_runs,
                }
                _write(path / "run.json", updated)
        finally:
            release_slot(slot_holder)
    return {**updated, "live": False}


def light_history_coverage(
    *,
    mesh_run_id: str,
    flow_run_id: str,
    candidate_digest: str,
    velocity_sha256: str,
    tracks_admission: light_settings.LightAdmission,
    light_admission: light_settings.LightAdmission | None,
    exposure_admission: light_settings.LightAdmission | None,
    patches: dict[str, str],
) -> dict[str, Any]:
    """Emit a Spec 470 coverage manifest for a Spec 504 light history run."""
    entries: list[dict[str, Any]] = [
        {
            "id": "solved_domain",
            "category": "solved_domain",
            "label": "solved domain",
            "state": "known",
            "status": "covered",
            "detail": (
                f"checked Spec 478 mesh {mesh_run_id} and steady flow {flow_run_id} "
                f"(U sha256 {velocity_sha256[:12]}; patches: {', '.join(sorted(patches.values()))})"
            ),
            "source": f"mesh_run_id {mesh_run_id}; flow_run_id {flow_run_id}; candidate_digest {candidate_digest}",
            "affected_outputs": [],
        },
        {
            "id": "modelled_physics",
            "category": "modelled_physics",
            "label": "modelled physics",
            "state": "known",
            "status": "covered",
            "detail": (
                "massless forward particle tracks in mean velocity U"
                + (
                    "; collimated Beer-Lambert absorbing light rays along backward beam paths"
                    if light_admission is not None
                    else "; tracks only (no light configured)"
                )
                + (
                    "; linear-in-time radiant exposure and dark-spell threshold"
                    if light_admission is not None and exposure_admission is not None
                    else ""
                )
            ),
            "source": f"algorithm {light_settings.ALGORITHM}; tracks {tracks_admission.digest}",
            "affected_outputs": [],
        },
        {
            "id": "unmodelled.turbulent_dispersion",
            "category": "unmodelled_physics",
            "label": "turbulent dispersion",
            "state": "known",
            "status": "skipped",
            "detail": light_settings.TURBULENCE_NOTE,
            "source": f"spec 504; algorithm {light_settings.ALGORITHM}",
            "affected_outputs": ["dark_time_s", "longest_dark_s", "transitions", "dose_j_m2"],
        },
    ]
    for item in light_settings.NOT_INCLUDED:
        entries.append({
            "id": f"unmodelled.{re.sub(r'[^a-z0-9]+', '_', item.lower()).strip('_')}",
            "category": "unmodelled_physics",
            "label": item,
            "state": "known",
            "status": "skipped",
            "detail": f"{item} is not included in the Beer-Lambert ray model",
            "source": f"spec 504; algorithm {light_settings.ALGORITHM}",
            "affected_outputs": ["g_w_m2", "dose_j_m2", "mean_w_m2", "dark_time_s"],
        })
    entries.append({
        "id": "unmodelled.inertial_and_kinetics",
        "category": "unmodelled_physics",
        "label": "inertial particles, flow feedback, transient/multiphase flow, and growth kinetics",
        "state": "known",
        "status": "skipped",
        "detail": "not in scope: inertial particles, feedback on the flow, transient or multiphase flow, and biological growth models",
        "source": f"spec 504; algorithm {light_settings.ALGORITHM}",
        "affected_outputs": ["tracks", "dose_j_m2"],
    })
    return {
        "state": "known",
        "reason": None,
        "basis": "verified",
        "scope": {
            "domain": {
                "kind": "checked_spec_478_mesh_and_491_flow",
                "mesh_run_id": mesh_run_id,
                "flow_run_id": flow_run_id,
                "velocity_sha256": velocity_sha256,
                "patches": dict(patches),
            },
            "physics": {
                "algorithm": light_settings.ALGORITHM,
                "tracks": True,
                "collimated_light": light_admission is not None,
                "exposure": light_admission is not None and exposure_admission is not None,
            },
        },
        "entries": entries,
    }


def _exposure_scalars(exp: dict[str, Any] | None) -> dict[str, Any] | None:
    if exp is None:
        return None
    return {
        "duration_s": _finite(exp["duration_s"]),
        "dose_j_m2": _finite(exp["dose_j_m2"]),
        "mean_w_m2": _finite(exp["mean_w_m2"]),
        "dark_time_s": _finite(exp["dark_time_s"]),
        "longest_dark_s": _finite(exp["longest_dark_s"]),
        "transitions": int(exp["transitions"]),
    }


def _field_summary(light_res: light_execution.LightExecution | None) -> dict[str, Any] | None:
    if light_res is None:
        return None
    field_g = light_res.field_g_w_m2
    if field_g is None:
        return {
            "available": False,
            "count": 0,
            "min_w_m2": None,
            "max_w_m2": None,
            "mean_w_m2": None,
            "shadow_count": None,
            "field_rays": int(light_res.field_rays),
            "field_refusal": light_res.field_refusal,
        }
    arr = np.asarray(field_g, dtype=float)
    return {
        "available": True,
        "count": int(len(arr)),
        "min_w_m2": _finite(float(arr.min())) if len(arr) else None,
        "max_w_m2": _finite(float(arr.max())) if len(arr) else None,
        "mean_w_m2": _finite(float(arr.mean())) if len(arr) else None,
        "shadow_count": int((arr == 0.0).sum()) if len(arr) else 0,
        "field_rays": int(light_res.field_rays),
        "field_refusal": light_res.field_refusal,
    }


def _serialize_light_payload(
    tracks: list[dict[str, Any]],
    dropped_seeds: list[dict[str, Any]],
    stagnation_floor_m_s: float | None,
    light_res: light_execution.LightExecution | None,
    exposure_out: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any] | None, dict[str, Any] | None]:
    exp_by_index: dict[int, dict[str, Any]] = {}
    if exposure_out is not None:
        for item in exposure_out["tracks"]:
            exp_by_index[int(item["seed_index"])] = item["exposure"]

    summary_tracks: list[dict[str, Any]] = []
    full_tracks: list[dict[str, Any]] = []
    for idx, track in enumerate(tracks):
        pts = np.asarray(track["points"], dtype=float)
        spd = np.asarray(track["speeds"], dtype=float)
        tms = np.asarray(track["times"], dtype=float)
        duration_s = float(tms[-1] - tms[0]) if len(tms) else None
        g_arr = np.asarray(light_res.track_g_w_m2[idx], dtype=float) if light_res and idx < len(light_res.track_g_w_m2) else None
        s_arr = np.asarray(light_res.track_shift_m[idx], dtype=float) if light_res and idx < len(light_res.track_shift_m) else None
        exp = exp_by_index.get(int(track["seed_index"]))
        exp_scalar = _exposure_scalars(exp)
        base_summary = {
            "seed_index": int(track["seed_index"]),
            "seed": _finite([float(v) for v in track["seed"]]),
            "end": track["end"],
            "end_patch": track.get("end_patch"),
            "complete": bool(track["complete"]),
            "samples": int(track["samples"]),
            "retained_samples": int(len(pts)),
            "timed_samples": int(len(tms)),
            "duration_s": _finite(duration_s),
        }
        if exp_scalar is not None:
            base_summary["exposure"] = exp_scalar
        summary_tracks.append(base_summary)

        full_entry: dict[str, Any] = {
            **base_summary,
            "points": _finite(pts.tolist()),
            "speeds": _finite(spd.tolist()),
            "times": _finite(tms.tolist()),
        }
        if g_arr is not None:
            full_entry["g_w_m2"] = _finite(g_arr.tolist())
        if s_arr is not None:
            full_entry["shift_m"] = _finite(s_arr.tolist())
        if exp is not None:
            full_entry["exposure"] = {
                **(exp_scalar or {}),
                "cumulative_j_m2": _finite(np.asarray(exp["cumulative_j_m2"], dtype=float).tolist()),
            }
        full_tracks.append(full_entry)

    dist = _finite(exposure_out["distribution"]) if exposure_out is not None else None
    field_sum = _field_summary(light_res)
    results_doc = {
        "tracks": full_tracks,
        "dropped_seeds": _finite(dropped_seeds),
        "stagnation_floor_m_s": _finite(stagnation_floor_m_s),
        "distribution": dist,
        "field": field_sum,
    }
    return summary_tracks, results_doc, dist, field_sum


def _perform_light_history(
    path: Path,
    run_id: str,
    *,
    workspace_id: str,
    component_id: str,
    flow_run_id: str,
    flow_run_record: dict[str, Any],
    flow_case_dir: Path,
    mesh_run_id: str,
    mesh_run_record: dict[str, Any],
    mesh_setup: dict[str, Any],
    mesh_case_dir: Path,
    candidate_digest: str,
    mesh_setup_digest: str,
    flow_setup_digest: str,
    tracks_admission: light_settings.LightAdmission,
    light_admission: light_settings.LightAdmission | None,
    exposure_admission: light_settings.LightAdmission | None,
    limits: MeshLimitAdmission,
    stop: threading.Event,
    pre_execute_check: Callable[[], str | None] | None = None,
) -> None:
    events = _Events(path)
    try:
        with _lock:
            record = _read(path)
            if stop.is_set():
                final: dict[str, Any] = {"state": "stopped", "status": "refused",
                                          "message": "Stopped before the light history run started."}
            else:
                started_at = _now()
                _write(path / "run.json", {**record, "state": "running", "started_at": started_at})
                _begin_timing(path, run_id, started_at)
                final = {}
        if not final and pre_execute_check is not None:
            stale_reason = pre_execute_check()
            if stale_reason:
                final = {
                    "state": "failed",
                    "status": "refused",
                    "reasons": ["SETUP_CHANGED_BEFORE_START"],
                    "message": _plain(stale_reason),
                }
        if not final:
            try:
                patches, mesh, _fc, _fa, polymesh_bytes = verify_checked_mesh(
                    mesh_run_record,
                    mesh_setup,
                    mesh_case_dir,
                    current_candidate_digest=candidate_digest,
                    current_mesh_setup_digest=mesh_setup_digest,
                )
                _, velocity_rec = read_source_velocity(flow_run_record, flow_case_dir, mesh_run_record)
            except (ValueError, VelocityError) as exc:
                final = {"state": "failed", "status": "refused", "reasons": [str(exc)], "message": _plain(str(exc))}
            else:
                inlet_speed = light_execution.mean_inlet_speed(
                    flow_run_record["settings"]["values"], mesh, patches["inlet"]
                )
                events.emit("progress", stage="tracks", message="Running native particle tracks")
                track_res = light_execution.execute_tracks(
                    tracks_admission,
                    patches=patches,
                    mesh=mesh,
                    polymesh=polymesh_bytes,
                    flow_case_dir=flow_case_dir,
                    velocity_time=str(velocity_rec["time"]),
                    velocity_sha256=str(velocity_rec["sha256"]),
                    inlet_speed_m_s=inlet_speed,
                    case_dir=path / "case" / "tracks",
                    limits=limits,
                    cancel=stop,
                    on_log=events.log,
                )
                tool_versions = dict(track_res.tool_versions)
                tool_runs = list(track_res.tool_runs)
                files = {f"tracks/{k}": v for k, v in track_res.files.items()}
                coverage = light_history_coverage(
                    mesh_run_id=mesh_run_id,
                    flow_run_id=flow_run_id,
                    candidate_digest=candidate_digest,
                    velocity_sha256=str(velocity_rec["sha256"]),
                    tracks_admission=tracks_admission,
                    light_admission=light_admission,
                    exposure_admission=exposure_admission,
                    patches=patches,
                )
                if track_res.status != "finished":
                    state = "stopped" if stop.is_set() else "failed"
                    final = {
                        "state": state,
                        "status": "refused",
                        "reasons": list(track_res.reasons),
                        "limit": _finite(track_res.limit),
                        "patches": patches,
                        "velocity": velocity_rec,
                        "polymesh_sha256": track_res.polymesh_sha256,
                        "tool_versions": tool_versions,
                        "tool_runs": _finite(tool_runs),
                        "files": files,
                        "notes": list(track_res.notes),
                        "not_included": list(light_settings.NOT_INCLUDED),
                        "coverage": coverage,
                        "message": _plain("; ".join(track_res.reasons)),
                    }
                else:
                    light_res: light_execution.LightExecution | None = None
                    exposure_out: dict[str, Any] | None = None
                    if light_admission is not None:
                        events.emit("progress", stage="light", message="Tracing collimated light rays")
                        light_res = light_execution.execute_light(
                            light_admission,
                            track_points=[t["points"] for t in track_res.tracks],
                            mesh=mesh,
                            polymesh=polymesh_bytes,
                            case_dir=path / "case" / "light",
                            limits=limits,
                            cancel=stop,
                            on_log=events.log,
                        )
                        tool_versions.update(light_res.tool_versions)
                        tool_runs.extend(light_res.tool_runs)
                        files.update({f"light/{k}": v for k, v in light_res.files.items()})
                        if light_res.status != "finished":
                            summary_tracks, results_doc, dist, field_sum = _serialize_light_payload(
                                track_res.tracks, track_res.dropped_seeds, track_res.stagnation_floor_m_s, None, None
                            )
                            _write(path / "results.json", results_doc)
                            state = "stopped" if stop.is_set() else "failed"
                            final = {
                                "state": state,
                                "status": "refused",
                                "reasons": list(light_res.reasons),
                                "limit": _finite(light_res.limit),
                                "patches": patches,
                                "velocity": velocity_rec,
                                "polymesh_sha256": track_res.polymesh_sha256,
                                "tool_versions": tool_versions,
                                "tool_runs": _finite(tool_runs),
                                "files": files,
                                "dropped_seeds": _finite(track_res.dropped_seeds),
                                "stagnation_floor_m_s": _finite(track_res.stagnation_floor_m_s),
                                "track_summaries": summary_tracks,
                                "notes": list(track_res.notes),
                                "not_included": list(light_settings.NOT_INCLUDED),
                                "coverage": coverage,
                                "message": _plain("; ".join(light_res.reasons)),
                            }
                    if not final:
                        if light_res is not None and exposure_admission is not None:
                            events.emit("progress", stage="exposure", message="Computing radiant exposure")
                            exposure_out = expose_tracks(
                                track_res.tracks,
                                light_res.track_g_w_m2,
                                exposure_admission.values["dark_threshold_w_m2"],
                                dropped_seeds=len(track_res.dropped_seeds),
                            )
                        summary_tracks, results_doc, dist, field_sum = _serialize_light_payload(
                            track_res.tracks, track_res.dropped_seeds, track_res.stagnation_floor_m_s,
                            light_res, exposure_out,
                        )
                        _write(path / "results.json", results_doc)
                        if light_res is not None and light_res.field_g_w_m2 is not None:
                            np.save(path / "field_g_w_m2.npy", np.asarray(light_res.field_g_w_m2, dtype=float))
                        final = {
                            "state": "stopped" if stop.is_set() else "finished",
                            "status": "refused" if stop.is_set() else "finished",
                            "patches": patches,
                            "velocity": velocity_rec,
                            "polymesh_sha256": track_res.polymesh_sha256,
                            "tool_versions": tool_versions,
                            "tool_runs": _finite(tool_runs),
                            "files": files,
                            "dropped_seeds": _finite(track_res.dropped_seeds),
                            "stagnation_floor_m_s": _finite(track_res.stagnation_floor_m_s),
                            "track_summaries": summary_tracks,
                            "distribution": dist,
                            "field_summary": field_sum,
                            "tracks_only": light_res is None,
                            "notes": list(track_res.notes),
                            "not_included": list(light_settings.NOT_INCLUDED),
                            "coverage": coverage,
                        }
    except Exception as exc:  # noqa: BLE001
        final = {
            "state": "stopped" if stop.is_set() else "failed",
            "status": "refused",
            "reasons": [str(exc) or type(exc).__name__],
            "message": _plain(str(exc)) or type(exc).__name__,
        }
    with _lock:
        if not _close_run(path, run_id):
            return
        record = _read(path)
        _write(path / "run.json", {
            **record, **final, "finished_at": _now(), "events": events.count, "events_truncated": events.truncated,
        })
        _active.pop(run_id, None)


def start_light_history_run(
    workspace_id: str,
    component_id: str,
    *,
    flow_run_id: str,
    flow_run_record: dict[str, Any],
    mesh_run_id: str,
    mesh_run_record: dict[str, Any],
    mesh_setup: dict[str, Any],
    candidate_digest: str,
    mesh_setup_digest: str,
    flow_setup_digest: str,
    setup_digest: str,
    tracks_admission: light_settings.LightAdmission,
    light_admission: light_settings.LightAdmission | None,
    exposure_admission: light_settings.LightAdmission | None,
    limits: MeshLimitAdmission,
    velocity: dict[str, Any],
    source: str = "unknown",
    pre_execute_check: Callable[[], str | None] | None = None,
) -> dict[str, Any]:
    """Queue one Spec 504 particle-track, collimated-light, and exposure run."""
    flow_case_dir = _run_dir(workspace_id, component_id, flow_run_id) / "case"
    mesh_case_dir = _run_dir(workspace_id, component_id, mesh_run_id) / "case"
    settings_payload = {
        "tracks": {"values": dict(tracks_admission.values), "sources": dict(tracks_admission.sources)},
        "light": (
            {"values": dict(light_admission.values), "sources": dict(light_admission.sources)}
            if light_admission is not None
            else None
        ),
        "exposure": (
            {"values": dict(exposure_admission.values), "sources": dict(exposure_admission.sources)}
            if exposure_admission is not None
            else None
        ),
        "limits": {"values": dict(limits.values), "sources": dict(limits.sources)},
    }
    with _lock:
        _admit_start(workspace_id, component_id)
        run_id = uuid4().hex
        path = _component_dir(workspace_id, component_id) / run_id
        path.mkdir(parents=True, exist_ok=False)
        record = {
            "run_id": run_id,
            "workspace_id": workspace_id,
            "component_id": component_id,
            "kind": "light_history",
            "state": "queued",
            "algorithm": light_settings.ALGORITHM,
            "flow_run_id": flow_run_id,
            "flow_setup_digest": flow_setup_digest,
            "mesh_run_id": mesh_run_id,
            "mesh_setup_digest": mesh_setup_digest,
            "candidate_digest": candidate_digest,
            "velocity": dict(velocity),
            "setup_digest": setup_digest,
            "tracks_digest": tracks_admission.digest,
            "light_digest": light_admission.digest if light_admission is not None else None,
            "exposure_digest": exposure_admission.digest if exposure_admission is not None else None,
            "settings": _finite(settings_payload),
            "read_only_settings": dict(light_settings.READ_ONLY_SETTINGS),
            "threshold_rerun_of": None,
            "source": source if source in {"user", "agent"} else "unknown",
            "queued_at": _now(),
            "qualifies_publication": False,
            "authority": "light history evidence along mean velocity tracks; grants no Process or growth authority",
        }
        _write(path / "setup.json", record["settings"])
        _write(path / "run.json", record)
        (path / "events.jsonl").touch()
        stop = threading.Event()
        _active[run_id] = stop
        try:
            _submit(
                path,
                run_id,
                _perform_light_history,
                path,
                run_id,
                workspace_id=workspace_id,
                component_id=component_id,
                flow_run_id=flow_run_id,
                flow_run_record=flow_run_record,
                flow_case_dir=flow_case_dir,
                mesh_run_id=mesh_run_id,
                mesh_run_record=mesh_run_record,
                mesh_setup=mesh_setup,
                mesh_case_dir=mesh_case_dir,
                candidate_digest=candidate_digest,
                mesh_setup_digest=mesh_setup_digest,
                flow_setup_digest=flow_setup_digest,
                tracks_admission=tracks_admission,
                light_admission=light_admission,
                exposure_admission=exposure_admission,
                limits=limits,
                stop=stop,
                pre_execute_check=pre_execute_check,
            )
        except (OSError, RuntimeError) as exc:
            _active.pop(run_id, None)
            _fail_submission(path, record, exc)
            raise
    return {**record, "live": True}


def read_light_history_run(
    workspace_id: str,
    component_id: str,
    run_id: str,
    *,
    include_results: bool = True,
    include_field: bool = False,
) -> dict[str, Any]:
    path = _run_dir(workspace_id, component_id, run_id)
    record = _settled(path, _read(path))
    if record.get("kind") != "light_history":
        raise CaseRunError("cfd_run_not_found", "Light history run was not found", 404)
    out = {**record, "live": record["state"] in ACTIVE_STATES}
    if include_results and (path / "results.json").is_file():
        try:
            out["results"] = json.loads((path / "results.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            out["results"] = None
    if include_field and (path / "field_g_w_m2.npy").is_file():
        try:
            out["field_g_w_m2"] = _finite(np.load(path / "field_g_w_m2.npy").tolist())
        except (OSError, ValueError):
            out["field_g_w_m2"] = None
    return out


def list_light_history_runs(workspace_id: str, component_id: str, limit: int = 30) -> list[dict[str, Any]]:
    rows = [row for row in _records(workspace_id, component_id) if row.get("kind") == "light_history"][:limit]
    return [{**row, "live": row["state"] in ACTIVE_STATES} for row in rows]


def rerun_light_history_threshold(
    workspace_id: str,
    component_id: str,
    parent_run_id: str,
    exposure_admission: light_settings.LightAdmission,
    *,
    setup_digest: str,
    source: str = "user",
) -> dict[str, Any]:
    """Recompute only exposure & dark-spell metrics for a new threshold, keeping tracks and G untouched."""
    parent_path = _run_dir(workspace_id, component_id, parent_run_id)
    parent = _settled(parent_path, _read(parent_path))
    if parent.get("kind") != "light_history":
        raise CaseRunError("cfd_run_not_found", "Light history run was not found", 404)
    if parent.get("state") != "finished" or parent.get("status") != "finished":
        raise CaseRunError("light_run_not_finished", "Threshold rerun requires a finished light history run", 409)
    if not parent.get("light_digest"):
        raise CaseRunError("light_not_computed", "This run has tracks only; configure and run light before threshold rerun", 409)
    try:
        parent_results = json.loads((parent_path / "results.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CaseRunError("light_results_missing", "Stored track and irradiance results are missing or unreadable", 409) from exc

    raw_tracks = parent_results.get("tracks") or []
    tracks_np: list[dict[str, Any]] = []
    g_list: list[np.ndarray] = []
    for item in raw_tracks:
        if "g_w_m2" not in item:
            raise CaseRunError("light_results_missing", "Stored track irradiance G is missing from parent run", 409)
        tracks_np.append({
            "seed_index": int(item["seed_index"]),
            "seed": item["seed"],
            "end": item["end"],
            "end_patch": item.get("end_patch"),
            "complete": bool(item["complete"]),
            "samples": int(item["samples"]),
            "points": np.asarray(item["points"], dtype=float),
            "speeds": np.asarray(item["speeds"], dtype=float),
            "times": np.asarray(item["times"], dtype=float),
        })
        g_list.append(np.asarray(item["g_w_m2"], dtype=float))

    dropped_seeds = parent.get("dropped_seeds") or []
    try:
        exposure_out = expose_tracks(
            tracks_np,
            g_list,
            exposure_admission.values["dark_threshold_w_m2"],
            dropped_seeds=len(dropped_seeds),
        )
    except ExposureError as exc:
        raise CaseRunError("exposure_error", str(exc), 422) from exc

    exp_by_index = {int(item["seed_index"]): item["exposure"] for item in exposure_out["tracks"]}
    new_summary_tracks: list[dict[str, Any]] = []
    new_full_tracks: list[dict[str, Any]] = []
    for item in raw_tracks:
        exp = exp_by_index[int(item["seed_index"])]
        exp_scalar = _exposure_scalars(exp)
        new_summary_tracks.append({
            "seed_index": int(item["seed_index"]),
            "seed": item["seed"],
            "end": item["end"],
            "end_patch": item.get("end_patch"),
            "complete": bool(item["complete"]),
            "samples": int(item["samples"]),
            "retained_samples": int(item.get("retained_samples", len(item["points"]))),
            "timed_samples": int(item.get("timed_samples", len(item["times"]))),
            "duration_s": item.get("duration_s"),
            "exposure": exp_scalar,
        })
        new_full_tracks.append({
            **item,
            "exposure": {
                **(exp_scalar or {}),
                "cumulative_j_m2": _finite(np.asarray(exp["cumulative_j_m2"], dtype=float).tolist()),
            },
        })

    dist = _finite(exposure_out["distribution"])
    new_results = {
        **parent_results,
        "tracks": new_full_tracks,
        "distribution": dist,
    }
    now = _now()
    with _lock:
        run_id = uuid4().hex
        path = _component_dir(workspace_id, component_id) / run_id
        path.mkdir(parents=True, exist_ok=False)
        if (parent_path / "field_g_w_m2.npy").is_file():
            (path / "field_g_w_m2.npy").write_bytes((parent_path / "field_g_w_m2.npy").read_bytes())
        _write(path / "results.json", new_results)
        new_settings = {
            **dict(parent.get("settings") or {}),
            "exposure": {"values": dict(exposure_admission.values), "sources": dict(exposure_admission.sources)},
        }
        updated_coverage = copy.deepcopy(parent.get("coverage")) if isinstance(parent.get("coverage"), dict) else None
        if isinstance(updated_coverage, dict):
            scope = updated_coverage.get("scope")
            if isinstance(scope, dict) and isinstance(scope.get("physics"), dict):
                scope["physics"]["exposure"] = True
            entries = updated_coverage.get("entries")
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("id") == "modelled_physics":
                        detail = str(entry.get("detail") or "")
                        if "dark-spell threshold" not in detail:
                            entry["detail"] = detail + "; linear-in-time radiant exposure and dark-spell threshold"
        record = {
            **{k: v for k, v in parent.items() if k not in {
                "run_id", "queued_at", "started_at", "finished_at", "events", "events_truncated",
                "threshold_rerun_of", "exposure_digest", "setup_digest", "settings", "track_summaries",
                "distribution", "source", "live", "coverage",
            }},
            "run_id": run_id,
            "threshold_rerun_of": parent_run_id,
            "setup_digest": setup_digest,
            "exposure_digest": exposure_admission.digest,
            "settings": _finite(new_settings),
            "track_summaries": new_summary_tracks,
            "distribution": dist,
            "coverage": updated_coverage,
            "source": source if source in {"user", "agent"} else "unknown",
            "queued_at": now,
            "started_at": now,
            "finished_at": now,
            "events": 0,
            "events_truncated": False,
        }
        _write(path / "setup.json", record["settings"])
        _write(path / "run.json", record)
        (path / "events.jsonl").touch()
    return {**record, "live": False, "results": new_results}


def start_run(workspace_id: str, component_id: str, regime: str, contract: PipeStudyContract, template_digest: str,
              retry_of: str | None = None, processors: int = 1, source: str = "unknown") -> dict[str, Any]:
    """Queue one run; ``processors`` (MPI ranks) is an execution resource, never part of the contract digest."""
    if isinstance(processors, bool) or not isinstance(processors, int) or not 1 <= processors <= MAX_PROCESSORS:
        raise CaseRunError("cfd_processors_invalid", f"processors must be an integer from 1 to {MAX_PROCESSORS}", 422)
    if retry_of is not None:
        parent = _read(_run_dir(workspace_id, component_id, retry_of)) if RUN_RE.fullmatch(retry_of) else None
        if parent is None or parent.get("regime") != regime:
            raise CaseRunError("cfd_retry_parent_invalid", "retry_of must name an earlier run of this component "
                               "and regime", 422)
    with _lock:
        _admit_start(workspace_id, component_id)
        run_id = uuid4().hex
        path = _component_dir(workspace_id, component_id) / run_id
        path.mkdir(parents=True, exist_ok=False)
        record = {"run_id": run_id, "component_id": component_id, "regime": regime, "state": "queued",
                  "template_digest": template_digest, "source": source if source in {"user", "agent"} else "unknown",
                  "geometry_digest": contract.domain.geometry_digest,
                  "contract_digest": contract_digest(contract), "processors": processors, "queued_at": _now(), "retry_of": retry_of, "qualifies_publication": False,
                  "symmetry": SYMMETRY,
                  "authority": "evidence only; grants no study qualification or reduced-model publication"}
        _write(path / "contract.json", contract.model_dump(mode="json"))
        _write(path / "run.json", record)
        (path / "events.jsonl").touch()
        from app.modules.coding.simulation_reports import register_run

        register_run(
            workspace_id,
            "cfd_pipe",
            run_id,
            component_id,
            queued_at=record["queued_at"] if isinstance(record["queued_at"], str) else None,
        )
        stop = threading.Event()
        keep_last = threading.Event()
        _active[run_id] = stop
        _keep_last[run_id] = keep_last
        try:
            _submit(path, run_id, _perform, path, run_id, contract, stop, processors, keep_last)
        except (OSError, RuntimeError) as exc:
            _active.pop(run_id, None)
            _keep_last.pop(run_id, None)
            _fail_submission(path, record, exc)
            raise
    return {**record, "live": True}


def read_events(workspace_id: str, component_id: str, run_id: str, cursor: int = 0) -> dict[str, Any]:
    path = _run_dir(workspace_id, component_id, run_id)
    record = _settled(path, _read(path))
    after = max(0, int(cursor))
    rows: list[dict[str, Any]] = []
    try:
        with (path / "events.jsonl").open(encoding="utf-8") as stream:
            for line in stream:
                if not line.endswith("\n"):
                    break  # a line still being written is read on the next poll
                event = json.loads(line)
                if event["seq"] > after:
                    rows.append(event)
                    if len(rows) >= MAX_EVENTS_PER_READ:
                        break
    except FileNotFoundError:
        pass
    return {"run_id": run_id, "state": record["state"], "live": record["state"] in ACTIVE_STATES,
            "events": rows, "cursor": rows[-1]["seq"] if rows else after}


def _quality(workspace_id: str, component_id: str, record: dict[str, Any]) -> dict[str, Any]:
    try:
        contract: PipeStudyContract | None = read_run_contract(workspace_id, component_id, str(record.get("run_id")))
    except CaseRunError as exc:
        return run_quality(record, None, contract_failure(exc.__cause__))
    return run_quality(record, contract)


def read_run(workspace_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    path = _run_dir(workspace_id, component_id, run_id)
    record = _settled(path, _read(path))
    if record.get("kind", "pipe") != "pipe":
        raise CaseRunError("cfd_run_not_found", "CFD run was not found", 404)
    try:
        typed = read_run_contract(workspace_id, component_id, run_id)
    except CaseRunError:
        typed = None  # an absent or unreadable contract never fails the run view
    contract = typed.model_dump(mode="json") if typed else None
    # The digest stored with the run stays visible (spec 470): a recomputed one would hide a mismatch.
    digests = {"contract_digest": record.get("contract_digest") or contract_digest(typed)} if typed else {}
    return {**record, **digests, "source": record.get("source") if record.get("source") in {"user", "agent"} else "unknown", "live": record["state"] in ACTIVE_STATES, "quality": _quality(workspace_id, component_id, record),
            "contract": contract, "contract_available": contract is not None}


def read_run_fields(workspace_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    """Pressure and velocity slice of a finished run's own case; unavailable (never invented) otherwise."""
    path = _run_dir(workspace_id, component_id, run_id)
    record = _settled(path, _read(path))
    if record["state"] != "finished":
        return {"status": "unavailable", "run_id": run_id,
                "reason": f"the run is {record['state']}; fields exist only for a finished run"}
    case = (path / "case").resolve()
    if not case.is_relative_to(path.resolve()):
        return {"status": "unavailable", "run_id": run_id, "reason": "the run case directory is not inside the run"}
    return {"run_id": run_id, **read_field_slice(case)}


def read_run_fields_3d(workspace_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    """Computed 3D surfaces of a finished, symmetry-qualified run."""
    path = _run_dir(workspace_id, component_id, run_id)
    record = _settled(path, _read(path))
    if record["state"] != "finished":
        return {"status": "unavailable", "run_id": run_id,
                "reason": f"the run is {record['state']}; fields exist only for a finished run"}
    symmetry = record.get("symmetry")
    if symmetry != SYMMETRY:
        return {"status": "unavailable", "run_id": run_id,
                "reason": "the run has no supported quarter-domain symmetry record"}
    case = (path / "case").resolve()
    if not case.is_relative_to(path.resolve()):
        return {"status": "unavailable", "run_id": run_id, "reason": "the run case directory is not inside the run"}
    return {"run_id": run_id, "symmetry": symmetry, **read_field_surfaces_3d(case)}


def read_run_contract(workspace_id: str, component_id: str, run_id: str) -> PipeStudyContract:
    """The exact contract the run was started with; raises ``CaseRunError`` when absent or unreadable."""
    path = _run_dir(workspace_id, component_id, run_id)
    try:
        return PipeStudyContract.model_validate_json((path / "contract.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CaseRunError("cfd_run_contract_missing", "CFD run has no readable contract", 404) from exc


def _run_solver_mode_for_checkpoint(record: dict[str, Any]) -> str:
    kind = str(record.get("kind") or "pipe")
    if kind == "generic_flow":
        return str(record.get("solver_mode") or "")
    if kind == "pipe":
        return "simpleFoam"
    return kind


def request_checkpoint_pause(
    workspace_id: str,
    component_id: str,
    run_id: str,
    *,
    notifier: Any | None = None,
    notify_sender: Callable[[str], str | None] | None = None,
    notify_log: Callable[[str], None] | None = None,
    bot: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Request cooperative ``writeNow`` checkpoint pause through the deterministic owner.

    Independent of delegated cgroup v2 availability. For unsupported solvers/tools
    (``twoPhaseEulerFoam``, ``mesh``, static FEM), leaves the run completely untouched (never
    signalling or cancelling) and emits the explicit safe Italian unsupported alert.
    """
    require_owner()
    path = _run_dir(workspace_id, component_id, run_id)
    with _lock:
        record = _settled(path, _read(path))
        solver_mode = _run_solver_mode_for_checkpoint(record)
        supported, reason_code, detail_en, detail_it = calc_watch_checkpoint.checkpoint_support(solver_mode)
        timing_snapshot = run_timing.read_timing(path, run_id, record)
        if not supported:
            alert = emit_pause_unsupported_watch_alert(
                run_id=run_id,
                reason_code=reason_code or calc_watch_checkpoint.CHECKPOINT_UNSUPPORTED_CODE,
                reason_it=detail_it,
                timing=timing_snapshot,
                checkpoint_available=False,
                notifier=notifier,
                notify_sender=notify_sender,
                notify_log=notify_log,
                bot=bot,
                now=now,
            )
            return {
                **record,
                "live": record["state"] in ACTIVE_STATES,
                "paused": False,
                "pause": "refused",
                "pause_method": None,
                "pause_unsupported_reason": reason_code or calc_watch_checkpoint.CHECKPOINT_UNSUPPORTED_CODE,
                "reason": detail_en,
                "alert_sent": bool(alert.get("sent")),
                "alert_text": alert.get("text"),
            }
        if record["state"] == "running" and run_id in _checkpoint_pause:
            _checkpoint_pause[run_id].set()
            updated = {
                **record,
                "pause_requested_at": _now(),
                "pause_method": "checkpoint",
                "stop_mode": "checkpoint_pause",
            }
            _write(path / "run.json", updated)
            return {
                **updated,
                "live": True,
                "paused": True,
                "pause": "requested",
                "pause_method": "checkpoint",
                "pause_unsupported_reason": None,
                "alert_sent": False,
            }
        alert = emit_pause_unsupported_watch_alert(
            run_id=run_id,
            reason_code="checkpoint_pause_unavailable",
            reason_it="il calcolo non è attualmente gestito con pausa cooperativa attiva in questo processo",
            timing=timing_snapshot,
            checkpoint_available=True,
            notifier=notifier,
            notify_sender=notify_sender,
            notify_log=notify_log,
            bot=bot,
            now=now,
        )
        return {
            **record,
            "live": record["state"] in ACTIVE_STATES,
            "paused": False,
            "pause": "refused",
            "pause_method": None,
            "pause_unsupported_reason": "checkpoint_pause_unavailable",
            "reason": "run is not an active checkpoint-pausable run owned by this process",
            "alert_sent": bool(alert.get("sent")),
            "alert_text": alert.get("text"),
        }


def resume_checkpoint_run(
    workspace_id: str,
    component_id: str,
    run_id: str,
    *,
    mesh_run_record: dict[str, Any] | None = None,
    mesh_setup: dict[str, Any] | None = None,
    mesh_case_dir: Path | None = None,
    postprocess: GenericFlowPostprocessAdmission | None = None,
    end_time: int | float | None = None,
    resumed_at_mono: float | None = None,
    restart_worker: bool = True,
) -> dict[str, Any]:
    """Verify ``checkpoint_manifest.json`` fail-closed, switch to ``latestTime``, and preserve timing."""
    require_owner()
    path = _run_dir(workspace_id, component_id, run_id)
    with _lock:
        record = _settled(path, _read(path))
        solver_mode = _run_solver_mode_for_checkpoint(record)
        if record.get("state") != "paused":
            raise CaseRunError(
                "cfd_checkpoint_not_paused",
                f"Run is {record.get('state')}; checkpoint resume requires a paused run.",
                409,
            )
        if not restart_worker:
            raise CaseRunError("cfd_checkpoint_worker_required", "Checkpoint resume requires a solver worker.", 409)
        if record.get("kind") != "generic_flow" or mesh_run_record is None or mesh_setup is None:
            raise CaseRunError("cfd_checkpoint_inputs_missing", "Verified generic mesh inputs are required to resume.", 409)
        _admit_start(workspace_id, component_id)
        settings_obj = record.get("settings") or {}
        admission = GenericFlowSettingsAdmission(
            values=dict(settings_obj.get("values") or {}),
            sources=dict(settings_obj.get("sources") or {}),
            setup_digest=str(record.get("setup_digest") or ""),
        )
        resolved_post = (
            admit_generic_flow_postprocess_settings(
                (record.get("postprocess_settings") or {}).get("values"),
                (record.get("postprocess_settings") or {}).get("sources"),
            )
            if postprocess is None
            else postprocess
        )
        mesh_run_id = str(record.get("mesh_run_id") or "")
        resolved_mesh_case_dir = (
            mesh_case_dir if mesh_case_dir is not None else (_run_dir(workspace_id, component_id, mesh_run_id) / "case")
        )
        case_dir = path / "case"
        control_path = case_dir / "system" / "controlDict"
        if control_path.is_symlink():
            raise CaseRunError("cfd_checkpoint_invalid", "Checkpoint resume refused: control_dict_symlink", 409)
        try:
            prior_control = control_path.read_bytes()
        except (OSError, UnicodeError) as exc:
            raise CaseRunError("cfd_checkpoint_invalid", "Checkpoint resume refused: control_dict_unreadable", 409) from exc
        prior_timing = run_timing.read_timing(path, run_id, record)
        res = calc_watch_checkpoint.resume_from_checkpoint(
            case_dir,
            solver_mode=solver_mode,
            manifest_dir=path,
            end_time=end_time,
            timing_dir=path,
            timing_id=run_id,
            resumed_at_mono=resumed_at_mono,
        )
        if not res["resumed"]:
            raise CaseRunError(
                "cfd_checkpoint_invalid",
                f"Checkpoint resume refused: {res['reason']}",
                409,
            )
        timing_snapshot = res["timing"] or run_timing.read_timing(path, run_id, record)
        boot_id = calc_watch_checkpoint._read_boot_id()
        # Rebase the cumulative active/paused duration onto this worker's clock.
        timing_snapshot = run_timing.update_timing(
            path, run_id,
            run_started_mono=time.monotonic() - float(timing_snapshot.get("active_elapsed_s") or 0.0)
            - float(timing_snapshot.get("paused_elapsed_s") or 0.0),
            run_boot_id=boot_id,
        )
        updated = {
            **record,
            "resumed_at": _now(),
            "checkpoint_time": res["checkpoint_time"],
            "pause_method": "checkpoint",
            "timing": {
                "active_elapsed_s": timing_snapshot.get("active_elapsed_s"),
                "paused_elapsed_s": timing_snapshot.get("paused_elapsed_s"),
                "unobserved_gap_s": timing_snapshot.get("unobserved_gap_s"),
            },
        }
        updated["state"] = "queued"
        stop = threading.Event()
        keep_last = threading.Event()
        checkpoint_pause = threading.Event()
        _active[run_id] = stop
        _keep_last[run_id] = keep_last
        _checkpoint_pause[run_id] = checkpoint_pause
        try:
            _submit(
                path,
                run_id,
                _perform_generic_flow,
                path,
                run_id,
                admission,
                mesh_run_id,
                mesh_run_record,
                mesh_setup,
                resolved_mesh_case_dir,
                str(record.get("candidate_digest") or ""),
                str(record.get("mesh_setup_digest") or ""),
                stop,
                None,
                keep_last,
                resolved_post,
                checkpoint_pause,
                True,
            )
        except (OSError, RuntimeError):
            _active.pop(run_id, None)
            _keep_last.pop(run_id, None)
            _checkpoint_pause.pop(run_id, None)
            calc_watch_checkpoint._atomic_write_text(
                control_path, prior_control.decode("utf-8")
            )
            run_timing.write_timing(path, run_id, prior_timing)
            raise
        _write(path / "run.json", updated)
    return {**updated, "live": True, "resumed": True, "manifest": res["manifest"]}


def deliver_ai_pause_proposal(
    workspace_id: str,
    component_id: str,
    run_id: str,
    proposal: dict[str, Any],
    *,
    fresh_signal_report: dict[str, Any],
    ai_pause_policy: str = "off",
    cooldown_elapsed: bool = True,
    whole_job_pauser: Callable[[], dict[str, Any]] | None = None,
    notifier: Any | None = None,
    notify_sender: Callable[[str], str | None] | None = None,
    notify_log: Callable[[str], None] | None = None,
    bot: dict[str, str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Route a validated advisory AI pause proposal through the deterministic owner gate.

    Works independently of delegated cgroup v2 availability for supported cooperative checkpoint
    solvers (``simpleFoam``, ``buoyantBoussinesqSimpleFoam``). Never grants cancel/kill/stop authority.
    """
    path = _run_dir(workspace_id, component_id, run_id)
    record = _settled(path, _read(path))
    solver_mode = _run_solver_mode_for_checkpoint(record)
    cp_supported, _code, _en, _it = calc_watch_checkpoint.checkpoint_support(solver_mode)
    timing_snapshot = run_timing.read_timing(path, run_id, record)

    def _checkpoint_pauser() -> dict[str, Any]:
        return request_checkpoint_pause(
            workspace_id,
            component_id,
            run_id,
            notifier=notifier,
            notify_sender=notify_sender,
            notify_log=notify_log,
            bot=bot,
            now=now,
        )

    from app.modules.bluecad.cfd_pipe import calc_watch_ai

    return calc_watch_ai.deliver_proposal_to_owner(
        proposal,
        run_id=run_id,
        run_state=str(record.get("state") or "unknown"),
        fresh_signal_report=fresh_signal_report,
        ai_pause_policy=ai_pause_policy,
        cooldown_elapsed=cooldown_elapsed,
        whole_job_pauser=whole_job_pauser,
        checkpoint_pauser=_checkpoint_pauser if cp_supported else None,
        checkpoint_available=cp_supported,
        timing=timing_snapshot,
        notifier=notifier,
        notify_sender=notify_sender,
        notify_log=notify_log,
        bot=bot,
        now=now,
    )


def request_stop(
    workspace_id: str,
    component_id: str,
    run_id: str,
    *,
    keep_last_state: bool = False,
) -> dict[str, Any]:
    require_owner()
    path = _run_dir(workspace_id, component_id, run_id)
    with _lock:
        record = _settled(path, _read(path))
        if keep_last_state and record.get("kind") == "generic_flow" and record.get("solver_mode") == "twoPhaseEulerFoam":
            raise CaseRunError(
                "cfd_keep_last_unsupported",
                "Keeping the last state is not supported for transient twoPhaseEulerFoam runs; use hard stop instead.",
                409,
            )
        if record["state"] in {"queued", "running"} and run_id in _active:
            if keep_last_state and record["state"] == "running" and run_id in _keep_last:
                _keep_last[run_id].set()
                record = {**record, "state": "stopping", "stop_requested_at": _now(), "stop_mode": "keep_last_state"}
            else:
                _active[run_id].set()
                record = {**record, "state": "stopping", "stop_requested_at": _now(), "stop_mode": "discard"}
            _write(path / "run.json", record)
            return {**record, "live": True, "stop": "requested"}
        if (
            not keep_last_state
            and record["state"] == "stopping"
            and record.get("stop_mode") == "keep_last_state"
            and run_id in _active
        ):
            _active[run_id].set()
            record = {**record, "state": "stopping", "stop_requested_at": _now(), "stop_mode": "discard"}
            _write(path / "run.json", record)
            return {**record, "live": True, "stop": "requested"}
        left_over = str(path) in _held or record.get("state") in UNCERTAIN_STATES
    if left_over:
        outcome = run_ownership.stop_verified(path)
        with _lock:
            _retest_held()
            fresh = _read(path)
        if not outcome["stopped"]:
            return {
                **fresh,
                "live": True,
                "stop": "refused",
                "reason": outcome["reason"],
                "stop_verification": outcome,
            }
        return {**fresh, "live": False, "stop": "stopped", "stop_verification": outcome}
    return {**record, "live": record["state"] in ACTIVE_STATES, "stop": "noop"}


def _records(workspace_id: str, component_id: str, *, settle: bool = True) -> list[dict[str, Any]]:
    root = _component_dir(workspace_id, component_id)
    rows = []
    for path in root.glob("*/run.json") if root.exists() else []:
        try:
            record = _read(path.parent)
            rows.append(_settled(path.parent, record) if settle else record)
        except CaseRunError:
            if not settle:
                raise
            continue
    return sorted(rows, key=lambda row: row.get("queued_at") or "", reverse=True)


def list_runs(workspace_id: str, component_id: str, limit: int | None = 20, *, settle: bool = True) -> list[dict[str, Any]]:
    rows = [row for row in _records(workspace_id, component_id, settle=settle) if row.get("kind", "pipe") == "pipe"][:limit]
    return [{**row, "live": row["state"] in ACTIVE_STATES, "quality": _quality(workspace_id, component_id, row)}
            for row in rows]


def list_mesh_runs(workspace_id: str, component_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = [row for row in _records(workspace_id, component_id) if row.get("kind") == "mesh"][:limit]
    return [{**row, "live": row["state"] in ACTIVE_STATES} for row in rows]


def list_generic_flow_runs(workspace_id: str, component_id: str, limit: int | None = 20, *, settle: bool = True) -> list[dict[str, Any]]:
    rows = [row for row in _records(workspace_id, component_id, settle=settle) if row.get("kind") == "generic_flow"][:limit]
    return [{**row, "live": row["state"] in ACTIVE_STATES} for row in rows]


def list_workspace_pipe_runs(workspace_id: str) -> list[dict[str, Any]]:
    """List all pipe CFD runs across all Design components in a workspace (spec 469)."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", workspace_id) or workspace_id in {".", ".."}:
        raise CaseRunError("workspace_not_found", "Workspace was not found", 404)
    base = build_paths().workspaces_dir / workspace_id / "design_cfd_runs"
    if not base.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for run_json in sorted(base.glob("*/*/run.json")):
        component_id = run_json.parent.parent.name
        run_id = run_json.parent.name
        if not RUN_RE.fullmatch(run_id):
            continue
        try:
            record = _settled(run_json.parent, _read(run_json.parent))
        except CaseRunError:
            continue
        if record.get("kind", "pipe") != "pipe":
            continue
        quality = _quality(workspace_id, component_id, record)
        raw_measurement = record.get("measurement")
        measurement: dict[str, Any] = raw_measurement if isinstance(raw_measurement, dict) else {}
        rows.append({
            "component_id": component_id,
            "run_id": run_id,
            "state": record.get("state"),
            "regime": record.get("regime"),
            "live": record.get("state") in ACTIVE_STATES,
            "wall_shear_pa": measurement.get("wall_shear_pa"),
            "wall_shear_method": measurement.get("wall_shear_method"),
            "reynolds": measurement.get("reynolds"),
            "measurement_status": measurement.get("status"),
            "quality_label": quality.get("label"),
            "contract_digest": record.get("contract_digest"),
            "geometry_digest": record.get("geometry_digest"),
            "queued_at": record.get("queued_at"),
            "finished_at": record.get("finished_at"),
        })
    rows.sort(
        key=lambda row: (row.get("queued_at") or "", row.get("component_id") or "", row.get("run_id") or ""),
        reverse=True,
    )
    return rows
