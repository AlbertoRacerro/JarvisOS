"""Evaluator-owned background pipe-case runs for a Design component (spec 216 contract 4).

A run executes one bounded pipe case (``execute_pipe_case``) off the request thread. Tool log lines and solver
residual rows are appended to ``events.jsonl`` at the moment they are produced, stamped with their emission time;
readers follow it by cursor. ``run.json`` holds the state. A stop is cooperative: the pinned tools see the
cancel event and end their process safely, and a stopped run is never reported as finished. ``live`` is true only
while this process runs the case; a record that claims to run but is not owned by this process was cut off by a
restart and is reported ``interrupted``. A retry is a new versioned run linked by ``retry_of``.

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
import io
import json
import math
import os
import re
import shutil
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

from app.core.paths import build_paths
from app.modules.bluecad.cfd_pipe import archive as cfd_archive
from app.modules.bluecad.cfd_pipe import light_execution, light_settings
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
from app.modules.bluecad.cfd_pipe.mesh_limits import (
    MeshLimitAdmission,
    MeshLimitError,
    admit_mesh_limits,
    read_host,
    run_limits,
)
from app.modules.bluecad.cfd_pipe.mesh_setup import admit_mesh_setup
from app.modules.bluecad.cfd_pipe.probe_results import ProbeResultError, laminar_comparison, turbulent_comparison
from app.modules.bluecad.cfd_pipe.region_mapping import RegionMappingError
from app.modules.bluecad.cfd_pipe.residuals import IterationResiduals
from app.modules.bluecad.cfd_pipe.run_coverage import contract_failure
from app.modules.bluecad.cfd_pipe.run_quality import run_quality
from app.modules.bluecad.cfd_pipe.snappy_execution import run_snappy_mesh
from app.modules.bluecad.cfd_pipe.snappy_settings import MeshSettingError
from app.modules.bluecad.cfd_pipe.streamline_case import VelocityError, read_source_velocity
from app.modules.bluecad.registry import RunLimits

MAX_ACTIVE_GLOBAL = 1
MAX_EVENTS = 20000
MAX_EVENT_BYTES = 8 * 1024 * 1024
MAX_EVENTS_PER_READ = 500
MAX_LINE_CHARS = 1000
RUN_RE = re.compile(r"[a-f0-9]{32}")
ACTIVE_STATES = {"queued", "running", "stopping"}
_INTERRUPTED = "The backend stopped while this case was running; no result was recorded."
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
    key = os.path.normpath(os.path.abspath(str(run_dir)))
    with _lock:
        lock = _postprocess_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _postprocess_locks[key] = lock
        return lock
_active: dict[str, threading.Event] = {}  # run_id -> stop request, only for runs this process is running
_keep_last: dict[str, threading.Event] = {}  # run_id -> cooperative stop-and-keep-last-state request


class CaseRunError(Exception):
    def __init__(self, code: str, message: str, status: int) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _write(path: Path, value: dict[str, Any]) -> None:
    cfd_archive.atomic_write_json(path, value)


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
    record = {**record, "state": "interrupted", "finished_at": _now(), "message": _INTERRUPTED}
    _write(path / "run.json", record)
    return record


def _settled_locked(path: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Reconcile interrupted runs and ``archive.json`` while caller holds ``_run_postprocess_lock(path)``."""
    if not RUN_RE.fullmatch(path.name):
        return record
    run_id = record.get("run_id")
    if record.get("state") in ACTIVE_STATES and run_id not in _active:
        with _lock:
            record = _read(path)
            if record.get("state") in ACTIVE_STATES and record.get("run_id") not in _active:
                record = _interrupt(path, record)
    archive_doc = cfd_archive.read_archive_record(path)
    if archive_doc is not None:
        if archive_doc.get("archive_status") in {"archiving", "cleaning"} and run_id not in _active:
            cfd_archive.recover_archive_state(path)
        with _lock:
            reconciled = cfd_archive.reconcile_run_json_from_archive(path, _read(path))
            if reconciled is not None:
                record = reconciled
    return record


def _settled(path: Path, record: dict[str, Any]) -> dict[str, Any]:
    """A record claiming to run that this process does not run was cut off by a restart: say so, invent nothing."""
    if not RUN_RE.fullmatch(path.name):
        return record
    with _run_postprocess_lock(path):
        return _settled_locked(path, record)


def recover_interrupted() -> int:
    """Mark unfinished runs interrupted and reconcile archive state when the backend starts."""
    recovered = 0
    # Collect candidates without holding _lock across per-run lock acquisition.
    candidates = [
        path for path in build_paths().workspaces_dir.glob("*/design_cfd_runs/*/*/run.json")
        if RUN_RE.fullmatch(path.parent.name)
    ]
    for path in candidates:
        run_dir = path.parent
        with _run_postprocess_lock(run_dir):
            try:
                record = _read(run_dir)
            except CaseRunError:
                continue
            was_active = record.get("state") in ACTIVE_STATES
            if was_active:
                with _lock:
                    fresh = _read(run_dir)
                    if fresh.get("state") in ACTIVE_STATES and fresh.get("run_id") not in _active:
                        _interrupt(run_dir, fresh)
                        recovered += 1
            archive_doc = cfd_archive.read_archive_record(run_dir)
            if archive_doc is not None:
                cfd_archive.recover_archive_state(run_dir)
                with _lock:
                    try:
                        cfd_archive.reconcile_run_json_from_archive(run_dir, _read(run_dir))
                    except CaseRunError:
                        pass
    return recovered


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


def _pipe_run_limits(case_dir: Path, contract: PipeStudyContract) -> RunLimits | None:
    """Build ``RunLimits`` for a pipe run from host ceilings without relaxing safety bounds."""
    try:
        readings = read_host(build_paths().data_root)
        admitted = admit_mesh_limits(None, None, readings)
        return run_limits(admitted, case_dir, float(contract.solver.wall_time_limit_s))
    except (MeshLimitError, OSError):
        return None


def _archive_state_stamp() -> dict[str, Any]:
    if cfd_archive.is_archive_configured():
        return {"archive_enabled": True, "archive_status": "pending"}
    return {"archive_enabled": False, "archive_status": "disabled"}


def _archive_finished_run_locked(
    path: Path,
    run_id: str,
    *,
    postprocess_export_valid: bool | None = None,
    postprocess_setup_digest: str | None = None,
) -> None:
    """Run verified archival for a finished run while caller holds ``_run_postprocess_lock(path)``."""
    if not cfd_archive.is_archive_configured():
        return
    try:
        cfd_archive.archive_run_dir(
            path,
            run_id=run_id,
            postprocess_export_valid=postprocess_export_valid,
            postprocess_setup_digest=postprocess_setup_digest,
        )
    except Exception as exc:  # noqa: BLE001 - keep solver state='finished' intact on archival error
        safe = cfd_archive.redact_text(str(exc) or type(exc).__name__)
        with _lock:
            try:
                current = _read(path)
                _write(path / "run.json", {
                    **current,
                    "archive_enabled": True,
                    "archive_status": "failed",
                    "archive_error_code": getattr(exc, "code", "archive_failed"),
                    "archive_error": safe,
                })
            except CaseRunError:
                pass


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
                _write(path / "run.json", {**record, "state": "running", "started_at": _now()})
        if not pre_stopped:
            pipe_limits = _pipe_run_limits(path / "case", contract)
            execution = execute_pipe_case(contract, path / "case", cancel=stop, keep_last=keep_last,
                                          on_log=events.log, on_residual=events.residual, processors=processors,
                                          limits=pipe_limits)
            if execution.status == "finished":
                measurement = measure_run(contract, path / "case", execution)
    except Exception as exc:  # noqa: BLE001 - an unexpected failure ends the run truthfully, without a traceback
        execution = None
        measurement = None
        pre_stopped = False
        final = {"message": _plain(str(exc)) or type(exc).__name__}
    with _run_postprocess_lock(path):
        finished_ok = False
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
            final.setdefault("measurement", _unmeasured(f"the run is {final['state']}; it produced no measurement"))
            finished_ok = final.get("state") == "finished"
            archive_stamp = _archive_state_stamp() if finished_ok else {"archive_enabled": False, "archive_status": "disabled"}
            record = _read(path)
            _write(path / "run.json", {**record, **final, **archive_stamp, "finished_at": _now(),
                                       "events": events.count, "events_truncated": events.truncated})
            _active.pop(run_id, None)
            _keep_last.pop(run_id, None)
        if finished_ok:
            _archive_finished_run_locked(path, run_id)


def _admit_start(workspace_id: str, component_id: str) -> None:
    """One active run of any kind per component, and the global capacity; call under ``_lock``."""
    for record in _records(workspace_id, component_id):
        if record["state"] in ACTIVE_STATES:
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
            raise CaseRunError("cfd_run_active", f"A {what} of this component is already running "
                               f"({record['run_id']}); stop it or wait for it to end", 409)
    if len(_active) >= MAX_ACTIVE_GLOBAL:
        raise CaseRunError("cfd_run_capacity", "Too many CFD cases are running; try again shortly", 429)


def _perform_mesh(path: Path, run_id: str, setup: dict[str, Any], geometry_spec: dict[str, Any],
                  stop: threading.Event) -> None:
    events = _Events(path)
    try:
        with _lock:
            record = _read(path)
            if stop.is_set():
                final: dict[str, Any] = {"state": "stopped", "message": "Stopped before the mesh run started."}
            else:
                _write(path / "run.json", {**record, "state": "running", "started_at": _now()})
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
    with _run_postprocess_lock(path):
        with _lock:
            finished_ok = final.get("state") == "finished"
            archive_stamp = _archive_state_stamp() if finished_ok else {"archive_enabled": False, "archive_status": "disabled"}
            record = _read(path)
            _write(path / "run.json", {**record, **final, **archive_stamp, "finished_at": _now(),
                                       "events": events.count, "events_truncated": events.truncated})
            _active.pop(run_id, None)
        if finished_ok:
            _archive_finished_run_locked(path, run_id)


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
            _executor.submit(_perform_mesh, path, run_id, setup, geometry_spec, stop)
        except RuntimeError:
            _active.pop(run_id, None)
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
                _write(path / "run.json", {**record, "state": "running", "started_at": _now()})
        if not pre_stopped and pre_execute_check is not None:
            stale_reason = pre_execute_check()
            if stale_reason:
                final = {
                    "status": "refused",
                    "reasons": ["SETUP_CHANGED_BEFORE_START"],
                    "message": _plain(stale_reason),
                }
        if not pre_stopped and not final:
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
                on_log=events.log,
                on_residual=events.residual,
                on_progress=lambda values: events.emit("progress", **values),
            )
    except Exception as exc:  # noqa: BLE001 - an unexpected failure ends the run truthfully, without a traceback
        execution = None
        pre_stopped = False
        final = {"message": _plain(str(exc)) or type(exc).__name__}
    with _run_postprocess_lock(path):
        with _lock:
            if not pre_stopped:
                if execution is not None:
                    payload = _finite(execution.model_dump(mode="json"))
                    kept_stop = bool(keep_last is not None and keep_last.is_set())
                    if stop.is_set():
                        state = "stopped"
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
                else:
                    final["state"] = "stopped" if stop.is_set() else "failed"
            finished_ok = final.get("state") == "finished"
            archive_stamp = _archive_state_stamp() if finished_ok else {"archive_enabled": False, "archive_status": "disabled"}
            record = _read(path)
            _write(path / "run.json", {**record, **final, **archive_stamp, "finished_at": _now(),
                                       "events": events.count, "events_truncated": events.truncated})
            _active.pop(run_id, None)
            _keep_last.pop(run_id, None)
        if finished_ok:
            _archive_finished_run_locked(
                path,
                run_id,
                postprocess_export_valid=final.get("postprocess_export_valid"),
                postprocess_setup_digest=final.get("postprocess_setup_digest"),
            )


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
        keep_last = None if admission.values["solver_mode"] == "twoPhaseEulerFoam" else threading.Event()
        _active[run_id] = stop
        if keep_last is not None:
            _keep_last[run_id] = keep_last
        try:
            _executor.submit(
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
            )
        except RuntimeError:
            _active.pop(run_id, None)
            _keep_last.pop(run_id, None)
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
    record = _settled_locked(path, _read(path))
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
        "archive_last_valid_export_revision": record.get("archive_last_valid_export_revision"),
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
    last_valid_rev = record.get("archive_last_valid_export_revision")
    if (record.get("postprocess_export_valid") is False or (
        record.get("postprocess_export_valid") is None and last_postprocess_failed
    )) and last_valid_rev is None:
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
    raw_case = path / "case"
    if raw_case.is_symlink():
        return {
            **provenance,
            "status": "unavailable",
            "source_files": [],
            "reason": "the run case directory must not be a symlink",
        }
    case = raw_case.resolve()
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

    def _read_from(target_case: Path) -> dict[str, Any]:
        return read_generic_field_surfaces_3d(
            target_case,
            final_time=str(record["final_time"]),
            solver_mode=str(solver_mode or ""),
            simulation_type=str(settings_values.get("simulationType", "RAS")),
            patches=record.get("patches") or {},
            cutting_planes=postprocess_values.get("cutting_planes") or (),
            include_geometry=include_geometry,
        )

    if case.is_dir() and any(case.iterdir()) and record.get("postprocess_export_valid") is not False:
        result = _read_from(case)
    elif cfd_archive.has_verified_archive(path):
        rev_to_read = int(last_valid_rev) if last_valid_rev is not None else None
        try:
            with tempfile.TemporaryDirectory(prefix="jarvis_arch_f3d_") as tmp_dir:
                tmp_case = Path(tmp_dir) / "case"
                cfd_archive.extract_archived_case_to_staging(path, tmp_case, revision=rev_to_read)
                result = _read_from(tmp_case)
        except cfd_archive.ArchiveMountUnavailableError as exc:
            return {
                **provenance,
                "status": "unavailable",
                "code": cfd_archive.ARCHIVE_MOUNT_UNAVAILABLE,
                "source_files": [],
                "reason": exc.message,
            }
        except cfd_archive.ArchiveError as exc:
            return {
                **provenance,
                "status": "unavailable",
                "code": exc.code,
                "source_files": [],
                "reason": exc.message,
            }
    elif record.get("postprocess_export_valid") is False:
        return {
            **provenance,
            "status": "unavailable",
            "source_files": [],
            "reason": _plain(str(record.get("postprocess_export_error") or
                                 "3D surface re-sampling did not complete; the export provenance is unavailable")),
        }
    else:
        result = _read_from(case)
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
    path = _run_dir(workspace_id, component_id, run_id)
    with _run_postprocess_lock(path):
        record = _settled_locked(path, _read(path))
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
        local_case = path / "case"
        if local_case.is_symlink():
            raise CaseRunError("cfd_postprocess_unsafe_case", "Run case directory must not be a symlink.", 409)
        using_staging = False
        work_subdir_name = "case"
        work_case_dir = local_case
        if (not local_case.is_dir() or not any(local_case.iterdir())) and cfd_archive.has_verified_archive(path):
            work_subdir_name = f".repost_work.{uuid4().hex}"
            work_case_dir = path / work_subdir_name
            last_valid_rev = record.get("archive_last_valid_export_revision")
            try:
                cfd_archive.extract_archived_case_to_staging(
                    path,
                    work_case_dir,
                    revision=int(last_valid_rev) if last_valid_rev is not None else None,
                )
            except cfd_archive.ArchiveMountUnavailableError as exc:
                raise CaseRunError(exc.code, exc.message, 503) from exc
            except cfd_archive.ArchiveError as exc:
                raise CaseRunError(exc.code, exc.message, exc.status) from exc
            using_staging = True

        # Only invalidate existing 3D exports once preconditions pass and we are about to clean/resample.
        invalidated = False

        def _invalidate_export() -> None:
            nonlocal invalidated
            with _lock:
                _write(path / "run.json", {**record, "postprocess_export_valid": False})
            invalidated = True

        def _cleanup_staging_work_dir() -> None:
            if not using_staging:
                return
            try:
                rfd = cfd_archive._open_dir_nofollow(path)
                try:
                    cfd_archive._rmtree_dir_fd_safe(rfd, work_subdir_name)
                finally:
                    os.close(rfd)
            except OSError:
                pass

        try:
            res = repostprocess_generic_flow(
                admission,
                postprocess,
                patches=patches,
                case_dir=work_case_dir,
                final_time=record.get("final_time"),
                before_run=_invalidate_export,
            )
        except ValueError as exc:
            _cleanup_staging_work_dir()
            raise CaseRunError("cfd_postprocess_invalid_patches", _plain(str(exc)), 409) from exc

        if res.get("status") != "finished":
            reason = _plain(str(res.get("reason") or "3D post-process re-sampling failed"))
            # Remove any postProcess3d-*.log written on failure/refusal after recording its digest in tool_runs.
            if not using_staging:
                for run_info in res.get("tool_runs") or ():
                    log_name = run_info.get("log") if isinstance(run_info, dict) else None
                    if isinstance(log_name, str) and log_name.startswith("postProcess3d-") and log_name.endswith(".log"):
                        log_path = work_case_dir / log_name
                        try:
                            if not log_path.is_symlink() and log_path.is_file():
                                log_path.unlink()
                        except OSError:
                            pass
            _cleanup_staging_work_dir()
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
                if cfd_archive.has_verified_archive(path):
                    cfd_archive.record_failed_repostprocess_export(path, reason)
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

        if cfd_archive.is_archive_configured():
            try:
                arch = cfd_archive.archive_run_dir(
                    path,
                    run_id=run_id,
                    case_subdir=work_subdir_name,
                    postprocess_export_valid=True,
                    postprocess_setup_digest=str(res["postprocess_setup_digest"]),
                )
            except cfd_archive.ArchiveMountUnavailableError as exc:
                _cleanup_staging_work_dir()
                if cfd_archive.has_verified_archive(path):
                    cfd_archive.record_failed_repostprocess_export(path, exc.message)
                raise CaseRunError(exc.code, exc.message, 503) from exc
            if arch.get("archive_status") == "failed":
                _cleanup_staging_work_dir()
                if arch.get("archive_error_code") == cfd_archive.ARCHIVE_MOUNT_UNAVAILABLE:
                    raise CaseRunError(
                        cfd_archive.ARCHIVE_MOUNT_UNAVAILABLE,
                        str(arch.get("archive_error") or "Archive mount is unavailable."),
                        503,
                    )
            with _lock:
                updated = _read(path)
        else:
            _cleanup_staging_work_dir()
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
                _write(path / "run.json", {**record, "state": "running", "started_at": _now()})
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
                velocity_bytes, velocity_rec = read_source_velocity(flow_run_record, flow_case_dir, mesh_run_record)
            except cfd_archive.ArchiveMountUnavailableError as exc:
                final = {
                    "state": "failed",
                    "status": "refused",
                    "reasons": [f"{exc.code}: {exc.message}"],
                    "message": _plain(exc.message),
                }
            except (ValueError, VelocityError, cfd_archive.ArchiveError) as exc:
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
                    disk_root=path / "case",
                    velocity_bytes=velocity_bytes,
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
                            disk_root=path / "case",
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
    with _run_postprocess_lock(path):
        with _lock:
            finished_ok = final.get("state") == "finished"
            archive_stamp = _archive_state_stamp() if finished_ok else {"archive_enabled": False, "archive_status": "disabled"}
            record = _read(path)
            _write(path / "run.json", {
                **record, **final, **archive_stamp, "finished_at": _now(), "events": events.count, "events_truncated": events.truncated,
            })
            _active.pop(run_id, None)
        if finished_ok:
            _archive_finished_run_locked(path, run_id)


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
            _executor.submit(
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
        except RuntimeError:
            _active.pop(run_id, None)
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
    with _run_postprocess_lock(path):
        record = _settled_locked(path, _read(path))
        if record.get("kind") != "light_history":
            raise CaseRunError("cfd_run_not_found", "Light history run was not found", 404)
        out = {**record, "live": record["state"] in ACTIVE_STATES}
        if include_results and (path / "results.json").is_file():
            try:
                out["results"] = json.loads((path / "results.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                out["results"] = None
        if include_field:
            try:
                field_bytes = cfd_archive.read_light_history_field_bytes(path, record)
            except cfd_archive.ArchiveMountUnavailableError as exc:
                out["field_g_w_m2"] = None
                out["field_status"] = "unavailable"
                out["code"] = cfd_archive.ARCHIVE_MOUNT_UNAVAILABLE
                out["field_reason"] = exc.message
                out["field_unavailable"] = {
                    "status": "unavailable",
                    "code": cfd_archive.ARCHIVE_MOUNT_UNAVAILABLE,
                    "reason": exc.message,
                }
            except cfd_archive.ArchiveError as exc:
                out["field_g_w_m2"] = None
                out["field_status"] = "unavailable"
                out["code"] = exc.code
                out["field_reason"] = exc.message
                out["field_unavailable"] = {
                    "status": "unavailable",
                    "code": exc.code,
                    "reason": exc.message,
                }
            else:
                if field_bytes is not None:
                    try:
                        out["field_g_w_m2"] = _finite(np.load(io.BytesIO(field_bytes)).tolist())
                        out["field_status"] = "available"
                    except (OSError, ValueError):
                        out["field_g_w_m2"] = None
                        out["field_status"] = "unavailable"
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
    with _run_postprocess_lock(parent_path):
        parent_field_path = parent_path / "field_g_w_m2.npy"
        local_field_bytes: bytes | None = None
        parent_field_ref: dict[str, Any] | None = None
        if parent_field_path.is_file() and not parent_field_path.is_symlink():
            local_field_bytes = parent_field_path.read_bytes()
        else:
            existing_ref = parent.get("parent_field_archive_ref")
            if isinstance(existing_ref, dict):
                parent_field_ref = copy.deepcopy(existing_ref)
            else:
                parent_field_ref = cfd_archive.build_parent_field_archive_ref(parent_path, parent_run_id)
        with _lock:
            run_id = uuid4().hex
            path = _component_dir(workspace_id, component_id) / run_id
            path.mkdir(parents=True, exist_ok=False)
            if local_field_bytes is not None:
                (path / "field_g_w_m2.npy").write_bytes(local_field_bytes)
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
            excluded_keys = {
                "run_id", "queued_at", "started_at", "finished_at", "events", "events_truncated",
                "threshold_rerun_of", "exposure_digest", "setup_digest", "settings", "track_summaries",
                "distribution", "source", "live", "coverage",
            } | set(cfd_archive.MUTABLE_ARCHIVE_FIELDS)
            archive_stamp = _archive_state_stamp()
            record = {
                **{k: v for k, v in parent.items() if k not in excluded_keys},
                **archive_stamp,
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
            if parent_field_ref is not None:
                record["parent_field_archive_ref"] = parent_field_ref
            _write(path / "setup.json", record["settings"])
            _write(path / "run.json", record)
            (path / "events.jsonl").touch()
    if parent_field_ref is not None:
        cfd_archive.record_parent_field_ref(path, parent_field_ref)
    if cfd_archive.is_archive_configured():
        with _run_postprocess_lock(path):
            _archive_finished_run_locked(path, run_id)
            with _lock:
                record = _read(path)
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
            _executor.submit(_perform, path, run_id, contract, stop, processors, keep_last)
        except RuntimeError:
            _active.pop(run_id, None)
            _keep_last.pop(run_id, None)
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
    with _run_postprocess_lock(path):
        record = _settled_locked(path, _read(path))
        if record["state"] != "finished":
            return {"status": "unavailable", "run_id": run_id,
                    "reason": f"the run is {record['state']}; fields exist only for a finished run"}
        raw_case = path / "case"
        if raw_case.is_symlink():
            return {"status": "unavailable", "run_id": run_id,
                    "reason": "the run case directory must not be a symlink"}
        case = raw_case.resolve()
        if not case.is_relative_to(path.resolve()):
            return {"status": "unavailable", "run_id": run_id, "reason": "the run case directory is not inside the run"}
        if case.is_dir() and any(case.iterdir()):
            return {"run_id": run_id, **read_field_slice(case)}
        if cfd_archive.has_verified_archive(path):
            try:
                with tempfile.TemporaryDirectory(prefix="jarvis_arch_slice_") as tmp_dir:
                    tmp_case = Path(tmp_dir) / "case"
                    cfd_archive.extract_archived_case_to_staging(path, tmp_case)
                    return {"run_id": run_id, **read_field_slice(tmp_case)}
            except cfd_archive.ArchiveMountUnavailableError as exc:
                return {"status": "unavailable", "code": cfd_archive.ARCHIVE_MOUNT_UNAVAILABLE,
                        "run_id": run_id, "reason": exc.message}
            except cfd_archive.ArchiveError as exc:
                return {"status": "unavailable", "code": exc.code, "run_id": run_id, "reason": exc.message}
        return {"run_id": run_id, **read_field_slice(case)}


def read_run_fields_3d(workspace_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    """Computed 3D surfaces of a finished, symmetry-qualified run."""
    path = _run_dir(workspace_id, component_id, run_id)
    with _run_postprocess_lock(path):
        record = _settled_locked(path, _read(path))
        if record["state"] != "finished":
            return {"status": "unavailable", "run_id": run_id,
                    "reason": f"the run is {record['state']}; fields exist only for a finished run"}
        symmetry = record.get("symmetry")
        if symmetry != SYMMETRY:
            return {"status": "unavailable", "run_id": run_id,
                    "reason": "the run has no supported quarter-domain symmetry record"}
        raw_case = path / "case"
        if raw_case.is_symlink():
            return {"status": "unavailable", "run_id": run_id,
                    "reason": "the run case directory must not be a symlink"}
        case = raw_case.resolve()
        if not case.is_relative_to(path.resolve()):
            return {"status": "unavailable", "run_id": run_id, "reason": "the run case directory is not inside the run"}
        if case.is_dir() and any(case.iterdir()):
            return {"run_id": run_id, "symmetry": symmetry, **read_field_surfaces_3d(case)}
        if cfd_archive.has_verified_archive(path):
            try:
                with tempfile.TemporaryDirectory(prefix="jarvis_arch_p3d_") as tmp_dir:
                    tmp_case = Path(tmp_dir) / "case"
                    cfd_archive.extract_archived_case_to_staging(path, tmp_case)
                    return {"run_id": run_id, "symmetry": symmetry, **read_field_surfaces_3d(tmp_case)}
            except cfd_archive.ArchiveMountUnavailableError as exc:
                return {"status": "unavailable", "code": cfd_archive.ARCHIVE_MOUNT_UNAVAILABLE,
                        "run_id": run_id, "symmetry": symmetry, "reason": exc.message}
            except cfd_archive.ArchiveError as exc:
                return {"status": "unavailable", "code": exc.code,
                        "run_id": run_id, "symmetry": symmetry, "reason": exc.message}
        return {"run_id": run_id, "symmetry": symmetry, **read_field_surfaces_3d(case)}


def restore_run_from_archive(
    workspace_id: str,
    component_id: str,
    run_id: str,
    *,
    revision: int | None = None,
) -> dict[str, Any]:
    """Explicitly restore a run's archived ``case/`` and root payloads into the local run directory."""
    path = _run_dir(workspace_id, component_id, run_id)
    with _run_postprocess_lock(path):
        _read(path)
        try:
            result = cfd_archive.restore_run_archive(path, revision=revision)
        except cfd_archive.ArchiveError as exc:
            raise CaseRunError(exc.code, exc.message, exc.status) from exc
        with _lock:
            record = _read(path)
        return {**record, "live": record["state"] in ACTIVE_STATES, "restore": result}


def read_run_contract(workspace_id: str, component_id: str, run_id: str) -> PipeStudyContract:
    """The exact contract the run was started with; raises ``CaseRunError`` when absent or unreadable."""
    path = _run_dir(workspace_id, component_id, run_id)
    try:
        return PipeStudyContract.model_validate_json((path / "contract.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CaseRunError("cfd_run_contract_missing", "CFD run has no readable contract", 404) from exc


def request_stop(
    workspace_id: str,
    component_id: str,
    run_id: str,
    *,
    keep_last_state: bool = False,
) -> dict[str, Any]:
    path = _run_dir(workspace_id, component_id, run_id)
    with _run_postprocess_lock(path):
        record = _settled_locked(path, _read(path))
        with _lock:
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
