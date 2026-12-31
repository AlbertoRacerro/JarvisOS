"""Durable, workspace-scoped jobs for Process dynamic simulations (spec 172)."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import re
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np

from app.core.paths import build_paths
from app.modules.process_stack import draft

# cap: per-workspace concurrency limit matching _executor ThreadPoolExecutor(max_workers=2)
MAX_ACTIVE_PER_WORKSPACE = 2
# cap: host-wide concurrency guard for background CVODE solver jobs (each allocates ODE state arrays)
MAX_ACTIVE_GLOBAL = 8
# cap: API downsampling bound for in-memory chart JSON responses (full series stays in .npz artifact)
MAX_SERIES_POINTS = 5000
DEFAULT_SERIES_POINTS = 2000
# cap: HTTP JSON response safety guard (full series stays in .npz artifact)
MAX_SERIES_BYTES = 8 * 1024 * 1024
_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_lock = threading.RLock()
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="process-dynamic")
_futures: dict[str, Future[None]] = {}
_cancel_events: dict[str, threading.Event] = {}


class DynamicJobError(ValueError):
    def __init__(self, code: str, message: str, status: int = 404,
                 detail: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code, self.status, self.detail = code, status, detail or {}


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _workspace_root(workspace_id: str) -> Path:
    if not _ID_RE.fullmatch(workspace_id) or workspace_id in {".", ".."}:
        raise DynamicJobError("workspace_not_found", "Workspace was not found")
    try:
        draft.drafts_root(workspace_id)
    except draft.DraftError as exc:
        raise DynamicJobError(exc.code, str(exc), exc.status) from exc
    return build_paths().data_root / "process_dynamic" / workspace_id


def _job_dir(workspace_id: str, job_id: str) -> Path:
    if not _ID_RE.fullmatch(job_id) or job_id in {".", ".."}:
        raise DynamicJobError("job_not_found", "Dynamic run was not found")
    return _workspace_root(workspace_id) / job_id


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DynamicJobError("ARTIFACT_CORRUPT", "Dynamic run record is unreadable", 409) from exc
    if not isinstance(value, dict):
        raise DynamicJobError("ARTIFACT_CORRUPT", "Dynamic run record is invalid", 409)
    return value


def _record(workspace_id: str, job_id: str) -> tuple[Path, dict[str, Any]]:
    directory = _job_dir(workspace_id, job_id)
    if not (directory / "job.json").is_file():
        raise DynamicJobError("job_not_found", "Dynamic run was not found")
    record = _read_json(directory / "job.json")
    if record.get("workspace_id") != workspace_id:
        raise DynamicJobError("job_not_found", "Dynamic run was not found")
    return directory, record


def _engine() -> Any:
    # Resolve through sys.modules (not the package attribute) so the engine can be substituted in tests.
    return importlib.import_module("app.modules.process_stack.dynamic_engine")


def _error_payload(exc: BaseException) -> dict[str, Any]:
    return {"code": getattr(exc, "code", "DYNAMIC_RUN_FAILED"), "message": str(exc),
            "detail": getattr(exc, "detail", {})}


def _write_artifacts(directory: Path, series: dict[str, np.ndarray], manifest: dict[str, Any]) -> dict[str, str | int] | None:
    arrays: dict[str, Any] = {str(name): np.asarray(values, dtype=np.float64) for name, values in series.items()}
    lengths = {len(values) for values in arrays.values()}
    if len(lengths) > 1:
        raise ValueError("Engine returned unequal series lengths")
    rows = next(iter(lengths), 0)
    if rows <= 0:
        return None
    npz_path = directory / "series.npz"
    tmp = directory / f".series.{uuid4().hex}.tmp"
    try:
        with tmp.open("wb") as stream:
            np.savez_compressed(stream, **arrays)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, npz_path)
    finally:
        tmp.unlink(missing_ok=True)
    manifest_path = directory / "manifest.json"
    _atomic_json(manifest_path, manifest)
    return {"series_sha256": hashlib.sha256(npz_path.read_bytes()).hexdigest(),
            "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(), "rows": rows}


def _run_job(workspace_id: str, job_id: str, snapshot_digest: str) -> None:
    directory, _ = _record(workspace_id, job_id)
    event = _cancel_events[job_id]
    try:
        engine = _engine()
        snapshot = engine.Snapshot(_read_json(directory / "input.json"), snapshot_digest)
        with _lock:
            record = _read_json(directory / "job.json")
            if record["status"] == "cancelled":
                return
            record["status"] = "running"
            record["started_at"] = _now()
            _atomic_json(directory / "job.json", record)

        written = [0.0]

        def progress(value: float) -> None:
            value = min(1.0, max(0.0, float(value)))
            if value - written[0] < 0.01:  # each write fsyncs job.json; a 30-day run has >1000 segments
                return
            with _lock:
                current = _read_json(directory / "job.json")
                if current["status"] == "running":
                    current["progress"] = value
                    _atomic_json(directory / "job.json", current)
                    written[0] = value

        sampler = None
        if getattr(snapshot, "payload", {}).get("scenario", {}).get("downstream_cadence_s"):
            from app.modules.process_stack.dynamic_downstream import build_sampler

            sampler = build_sampler(snapshot)
        result = _engine().run(snapshot, cancelled=event.is_set, progress=progress, sampler=sampler)
        status = result.status
        if status not in {"succeeded", "failed", "cancelled"}:
            raise ValueError(f"Invalid dynamic engine status: {status}")
        diagnostic = status != "succeeded"
        manifest = dict(result.manifest)
        if diagnostic:
            manifest["artifact_label"] = f"diagnostic_{status}"
        artifact = _write_artifacts(directory, result.series, manifest)
        with _lock:
            current = _read_json(directory / "job.json")
            # Engine terminal truth wins over a late cancellation request.
            current.update(status=status, progress=1.0 if status == "succeeded" else current.get("progress", 0.0),
                           finished_at=_now(), error=result.error)
            if current.get("cancel_requested") and status == "succeeded":
                current["cancel_outcome"] = "too_late"
            if artifact:
                current["artifacts"] = artifact
            _atomic_json(directory / "job.json", current)
    except BaseException as exc:  # persist worker failure as a terminal job outcome
        with _lock:
            current = _read_json(directory / "job.json")
            if current["status"] not in {"cancelled", "succeeded"}:
                current.update(status="failed", finished_at=_now(), error=_error_payload(exc))
                _atomic_json(directory / "job.json", current)
    finally:
        with _lock:
            _futures.pop(job_id, None)
            _cancel_events.pop(job_id, None)


def start(workspace_id: str, draft_id: str, scenario_id: str) -> dict[str, Any]:
    root = _workspace_root(workspace_id)
    engine = _engine()
    try:
        snapshot = engine.prepare(workspace_id, draft_id, scenario_id)
    except engine.DynamicError as exc:
        raise DynamicJobError(exc.code, str(exc), 422, getattr(exc, "detail", {})) from exc
    with _lock:
        active = 0
        global_active = 0
        for path in root.glob("*/job.json"):
            try:
                record = _read_json(path)
            except DynamicJobError:
                continue
            active += record.get("status") in {"queued", "running"}
            global_active += record.get("status") in {"queued", "running"}
        if active >= MAX_ACTIVE_PER_WORKSPACE:
            raise DynamicJobError("ACTIVE_JOB_LIMIT", "Workspace already has the maximum active dynamic runs", 409)
        for path in build_paths().data_root.glob("process_dynamic/*/*/job.json"):
            if path.parent.parent.name == workspace_id:
                continue
            try:
                record = _read_json(path)
            except DynamicJobError:
                continue
            global_active += record.get("status") in {"queued", "running"}
        if global_active >= MAX_ACTIVE_GLOBAL:
            raise DynamicJobError("GLOBAL_ACTIVE_JOB_LIMIT", "Dynamic run capacity is full", 409)
        job_id = str(uuid4())
        directory = root / job_id
        payload = getattr(snapshot, "payload", {})
        identity = {
            "workspace_id": workspace_id, "draft_id": draft_id,
            "draft_revision": payload.get("revision"),
            "content_digest": payload.get("content_digest"),
            **({"run_content_digest": payload["run_content_digest"]}
               if payload.get("run_content_digest") is not None else {}),
            "snapshot_digest": getattr(snapshot, "digest", None),
            "scenario_id": scenario_id,
            "card_refs": [{"tag": unit.get("tag"), "card_id": unit.get("model", {}).get("card", {}).get("id"),
                           "card_revision": unit.get("model", {}).get("card", {}).get("revision"),
                           "card_digest": unit.get("model", {}).get("card", {}).get("digest"),
                           "parameter_set_digest": unit.get("model", {}).get("set", {}).get("digest")}
                          for unit in payload.get("units", [])],
            "profile_refs": [{"profile_id": item.get("ref", {}).get("profile_id"),
                              "digest": item.get("ref", {}).get("digest")}
                             for item in payload.get("profiles", [])],
        }
        _atomic_json(directory / "input.json", payload)
        record = {"job_id": job_id, "workspace_id": workspace_id, "draft_id": draft_id,
                  "scenario_id": scenario_id, "status": "queued", "progress": 0.0,
                  "created_at": _now(), "snapshot_digest": getattr(snapshot, "digest", None),
                  "identity": identity}
        _atomic_json(directory / "job.json", record)
        from app.modules.coding.simulation_reports import register_run

        register_run(workspace_id, "process_dynamic", job_id, draft_id, queued_at=record["created_at"])
        _cancel_events[job_id] = threading.Event()
        _futures[job_id] = _executor.submit(_run_job, workspace_id, job_id, getattr(snapshot, "digest", ""))
    return {"job_id": job_id, "status": "queued"}


def _owned(workspace_id: str, draft_id: str, job_id: str) -> tuple[Path, dict[str, Any]]:
    directory, record = _record(workspace_id, job_id)
    if record.get("draft_id") != draft_id:
        raise DynamicJobError("job_not_found", "Dynamic run was not found")
    return directory, record


def _current(workspace_id: str, draft_id: str, record: dict[str, Any]) -> bool | None:
    try:
        directory = draft.draft_dir(workspace_id, draft_id)
        document = draft.load_revision(directory, draft._head(directory)["revision"])["document"]
    except draft.DraftError as exc:
        if exc.code in {"draft_not_found", "workspace_not_found"}:
            return False
        raise
    identity = record.get("identity", {})
    run_bound = identity.get("run_content_digest")
    if run_bound is not None:
        scenario_id = record.get("scenario_id") or identity.get("scenario_id")
        if not scenario_id:
            return False
        scoped = draft.scenario_content_digest(document, scenario_id)
        if scoped is None or scoped != run_bound:
            return False
    else:
        bound = identity.get("content_digest")
        if bound is None:
            return None
        if draft.content_digest(document) != bound:
            return False
    from app.modules.process_stack import cfd_binding

    return not cfd_binding.not_current(document, workspace_id)


def status(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    _, record = _owned(workspace_id, draft_id, job_id)
    return {**record, "current": _current(workspace_id, draft_id, record)}


def list_jobs(workspace_id: str, draft_id: str, limit: int | None = None) -> list[dict[str, Any]]:
    if limit is not None and limit < 1:
        raise DynamicJobError("INVALID_LIMIT", "limit must be positive", 422)
    root = _workspace_root(workspace_id)
    rows = []
    for path in root.glob("*/job.json"):
        try:
            record = _read_json(path)
        except DynamicJobError:
            continue
        if record.get("draft_id") == draft_id and record.get("workspace_id") == workspace_id:
            rows.append(record)
    rows.sort(key=lambda item: (item.get("created_at", ""), item.get("job_id", "")), reverse=True)
    # cap: optional caller-supplied pagination limit; default None returns all jobs
    return rows if limit is None else rows[:limit]


def list_recent(limit: int | None = None) -> list[dict[str, Any]]:
    """Newest job records across every workspace and draft (read only); reads at most ``limit`` files when given."""
    base = build_paths().data_root / "process_dynamic"
    newest = sorted(base.glob("*/*/job.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    if limit is not None:
        # cap: optional caller-supplied pagination limit; default None returns all jobs
        newest = newest[:limit]
    rows = []
    for path in newest:
        try:
            rows.append(_read_json(path))
        except DynamicJobError:
            continue
    return rows


def cancel(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    with _lock:
        directory, record = _owned(workspace_id, draft_id, job_id)
        if record["status"] in {"succeeded", "failed", "cancelled"}:
            if record["status"] == "succeeded":
                record["cancel_requested"] = True
                record["cancel_outcome"] = "too_late"
                _atomic_json(directory / "job.json", record)
            return record
        record["cancel_requested"] = True
        if record["status"] == "queued":
            record.update(status="cancelled", finished_at=_now(),
                          error={"code": "CANCELLED", "message": "Run cancelled before starting", "detail": {}})
        _atomic_json(directory / "job.json", record)
        event = _cancel_events.get(job_id)
        if event:
            event.set()
        return record


def _verify(directory: Path, record: dict[str, Any], kind: str) -> Path:
    artifacts = record.get("artifacts", {})
    filename = "series.npz" if kind == "series" else "manifest.json"
    digest_key = "series_sha256" if kind == "series" else "manifest_sha256"
    path = directory / filename
    try:
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as exc:
        raise DynamicJobError("ARTIFACT_NOT_FOUND", "Dynamic run artifact is unavailable", 404) from exc
    if digest != artifacts.get(digest_key):
        raise DynamicJobError("ARTIFACT_DIGEST_MISMATCH", "Dynamic run artifact failed digest verification", 409)
    return path


def read_manifest(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    directory, record = _owned(workspace_id, draft_id, job_id)
    _verify(directory, record, "manifest")
    return _read_json(directory / "manifest.json")


def read_series(workspace_id: str, draft_id: str, job_id: str, *, channels: list[str] | None = None,
                start_s: float | None = None, end_s: float | None = None,
                max_points: int = DEFAULT_SERIES_POINTS) -> dict[str, Any]:
    if max_points < 1:
        raise DynamicJobError("INVALID_SERIES_QUERY", "max_points must be positive", 422)
    max_points = min(max_points, MAX_SERIES_POINTS)
    directory, record = _owned(workspace_id, draft_id, job_id)
    path = _verify(directory, record, "series")
    try:
        with np.load(path, allow_pickle=False) as loaded:
            names = list(loaded.files)
            selected = channels or names
            if any(name not in names for name in selected):
                raise DynamicJobError("UNKNOWN_CHANNEL", "Requested dynamic series channel does not exist", 422)
            if "t_s" not in selected:
                selected = ["t_s", *selected]
            arrays = {name: loaded[name] for name in selected}
    except (OSError, ValueError) as exc:
        if isinstance(exc, DynamicJobError):
            raise
        raise DynamicJobError("ARTIFACT_CORRUPT", "Dynamic series artifact is unreadable", 409) from exc
    t = arrays["t_s"]
    mask = np.ones(len(t), dtype=bool)
    if start_s is not None:
        mask &= t >= start_s
    if end_s is not None:
        mask &= t <= end_s
    indices = np.flatnonzero(mask)
    stride = max(1, int(np.ceil(len(indices) / max_points)))
    indices = indices[::stride]
    response = {name: values[indices].tolist() for name, values in arrays.items()}
    encoded_size = sum(len(json.dumps(values, separators=(",", ":"))) for values in response.values())
    if encoded_size > MAX_SERIES_BYTES:
        raise DynamicJobError("SERIES_TOO_LARGE", "Requested dynamic series exceeds the response byte cap", 413)
    return {"job_id": job_id, "channels": response, "returned_points": len(indices),
            "total_points": int(mask.sum()), "stride": stride}


def read_full_channels(workspace_id: str, draft_id: str, job_id: str, channels: list[str]) -> dict[str, np.ndarray]:
    """Every row of ``t_s`` and the named channels of a succeeded run, digest verified, nothing written."""
    directory, record = _owned(workspace_id, draft_id, job_id)
    if record.get("status") != "succeeded":
        raise DynamicJobError("RUN_NOT_SUCCEEDED", "Only a succeeded dynamic run can be analysed", 409)
    path = _verify(directory, record, "series")
    try:
        with np.load(path, allow_pickle=False) as loaded:
            if any(name not in loaded.files for name in channels):
                raise DynamicJobError("UNKNOWN_CHANNEL", "Requested dynamic series channel does not exist", 422)
            return {name: loaded[name] for name in dict.fromkeys(["t_s", *channels])}
    except (OSError, ValueError, KeyError) as exc:
        if isinstance(exc, DynamicJobError):
            raise
        raise DynamicJobError("ARTIFACT_CORRUPT", "Dynamic series artifact is unreadable", 409) from exc


def read_start_epoch(workspace_id: str, draft_id: str, job_id: str) -> float:
    """UTC seconds of the run start, from the pinned input snapshot."""
    directory, _ = _owned(workspace_id, draft_id, job_id)
    value = _read_json(directory / "input.json").get("start_epoch")
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise DynamicJobError("RUN_START_UNKNOWN", "The run does not record its start time", 422)
    return float(value)


def read_input(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    """Read-only access to the pinned input snapshot of a verified succeeded dynamic run."""
    directory, record = _owned(workspace_id, draft_id, job_id)
    if record.get("status") != "succeeded":
        raise DynamicJobError("RUN_NOT_SUCCEEDED", "Only a succeeded dynamic run can be analysed", 409)
    return _read_json(directory / "input.json")


def _evaluate_dynamic_channel_limit(
    quantity: str,
    limit_dict: dict[str, Any],
    *,
    tag: str,
    object_id: str,
    scope: str,
    times_s: list[float] | None,
    channels_data: dict[str, np.ndarray],
    thermal_mode: str,
    carbon_mode: str,
    salinity_g_kg: Any,
    channel_units: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from app.modules.process_stack.quantity_limits import evaluate_quantity_limit

    if quantity == "dissolved_oxygen":
        ch = f"{tag}_O2"
        if ch in channels_data and times_s is not None:
            return evaluate_quantity_limit(
                quantity, limit_dict, channels_data[ch].tolist(), times_s=times_s,
                scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            )
        return evaluate_quantity_limit(
            quantity, limit_dict, None, scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            reason=f"Channel {ch} not present in run series",
        )

    if quantity == "temperature":
        ch = f"{tag}_T_K" if thermal_mode == "state" else f"{tag}_temperature"
        if ch in channels_data and times_s is not None:
            return evaluate_quantity_limit(
                quantity, limit_dict, channels_data[ch].tolist(), times_s=times_s,
                scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            )
        return evaluate_quantity_limit(
            quantity, limit_dict, None, scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            reason=f"Channel {ch} not present in run series",
        )

    if quantity == "ph":
        if carbon_mode != "state":
            return evaluate_quantity_limit(
                quantity, limit_dict, None, scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
                reason="pH not computed in this run (carbon_mode != state)",
            )
        ch = f"{tag}_pH"
        if ch in channels_data and times_s is not None:
            return evaluate_quantity_limit(
                quantity, limit_dict, channels_data[ch].tolist(), times_s=times_s,
                scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            )
        return evaluate_quantity_limit(
            quantity, limit_dict, None, scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            reason=f"Channel {ch} not present in run series",
        )

    if quantity == "salinity":
        if isinstance(salinity_g_kg, (int, float)) and not isinstance(salinity_g_kg, bool):
            return evaluate_quantity_limit(
                quantity, limit_dict, float(salinity_g_kg),
                scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            )
        return evaluate_quantity_limit(
            quantity, limit_dict, None, scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            reason="salinity_g_kg not present in scenario",
        )

    if quantity == "wall_shear_stress":
        return evaluate_quantity_limit(
            quantity, limit_dict, None, scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
            reason="wall_shear_stress not computed by dynamic engine; see Spec 469",
        )

    ch = f"{tag}_{quantity}"
    if ch in channels_data and times_s is not None:
        values = channels_data[ch].tolist()
        channel_unit = (channel_units or {}).get(ch)
        if isinstance(channel_unit, str) and channel_unit.strip():
            from pint import DimensionalityError, UndefinedUnitError

            from app.modules.process_kernel.errors import ProcessKernelError
            from app.modules.process_kernel.units import parse_unit_token, unit_registry

            registry = unit_registry()
            target_unit = limit_dict.get("canonical_unit")
            try:
                src_token = parse_unit_token(channel_unit.strip())
                if isinstance(target_unit, str) and target_unit.strip():
                    dst_token = parse_unit_token(target_unit.strip())
                    values = registry.Quantity(channels_data[ch], src_token).to(dst_token).magnitude.tolist()
                else:
                    values = registry.Quantity(channels_data[ch], src_token).to_base_units().magnitude.tolist()
            except (ProcessKernelError, UndefinedUnitError, DimensionalityError, ValueError, TypeError) as exc:
                return evaluate_quantity_limit(
                    quantity, limit_dict, None, scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
                    reason=f"Channel {ch} unit {channel_unit!r} incompatible with limit: {exc}",
                )
        return evaluate_quantity_limit(
            quantity, limit_dict, values, times_s=times_s,
            scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
        )
    return evaluate_quantity_limit(
        quantity, limit_dict, None, scope=scope, object_id=object_id, object_tag=tag,  # type: ignore[arg-type]
        reason=f"{quantity} not computed by dynamic engine",
    )


def read_shear_exposure(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    """Evaluate dynamic ShearExposure units strictly from the run's digest-verified manifest.json."""
    from app.modules.process_stack import shear_exposure

    manifest = read_manifest(workspace_id, draft_id, job_id)
    pinned_map = manifest.get("shear_exposures") or {}
    raw_duration = manifest.get("shear_exposure_duration_s")
    if isinstance(raw_duration, (int, float)) and not isinstance(raw_duration, bool):
        duration_s: float | None = max(0.0, float(raw_duration))
    else:
        pin_durations = [
            float(pin["duration_s"])
            for pin in pinned_map.values()
            if isinstance(pin, dict)
            and isinstance(pin.get("duration_s"), (int, float))
            and not isinstance(pin.get("duration_s"), bool)
        ]
        duration_s = max(0.0, pin_durations[0]) if pin_durations else None

    needs_legacy_input = (
        duration_s is None
        or not manifest.get("scenario_id")
        or (
            bool(pinned_map)
            and any(not isinstance(pin, dict) or "topology_flow_m3_s" not in pin for pin in pinned_map.values())
        )
    )
    input_payload = read_input(workspace_id, draft_id, job_id) if needs_legacy_input else {}
    scenario_id = str(manifest.get("scenario_id") or input_payload.get("scenario_id") or "")
    if duration_s is None:
        start_epoch = float(input_payload.get("start_epoch") or 0.0)
        end_epoch = float(input_payload.get("end_epoch") or start_epoch)
        duration_s = max(0.0, end_epoch - start_epoch)
    exposure_hours = duration_s / 3600.0

    if "shear_exposures" not in manifest:
        return {
            "job_id": job_id,
            "draft_id": draft_id,
            "scenario_id": scenario_id,
            "status": "legacy_unpinned",
            "exposure_hours": exposure_hours,
            "units": {},
            "summary": {
                "evaluated": 0,
                "refused": 0,
                "missing_data": 0,
                "not_evaluated": 0,
                "culture_penalised_units": 0,
                "harvest_only_units": 0,
                "combined_culture_surviving_fraction": None,
            },
        }

    if not pinned_map:
        return {
            "job_id": job_id,
            "draft_id": draft_id,
            "scenario_id": scenario_id,
            "status": "not_applicable",
            "exposure_hours": exposure_hours,
            "units": {},
            "summary": {
                "evaluated": 0,
                "refused": 0,
                "missing_data": 0,
                "not_evaluated": 0,
                "culture_penalised_units": 0,
                "harvest_only_units": 0,
                "combined_culture_surviving_fraction": None,
            },
        }

    flow_log = manifest.get("hydraulics") if isinstance(manifest.get("hydraulics"), list) else None
    topology_flows = (input_payload.get("topology") or {}).get("flows") or {}
    units_out: dict[str, dict[str, Any]] = {}
    counts = {"evaluated": 0, "refused": 0, "missing_data": 0, "not_evaluated": 0}
    culture_penalised_units = 0
    harvest_only_units = 0
    combined_survival: float | None = 1.0
    culture_block = False

    for tag in sorted(pinned_map):
        pin = pinned_map[tag]
        res = shear_exposure.evaluate_pinned_dynamic(
            pin,
            flow_log=flow_log,
            topology_flows=topology_flows,
            duration_s=duration_s,
        )
        units_out[tag] = res
        status = str(res.get("status") or "not_evaluated")
        if status in counts:
            counts[status] += 1
        if res.get("returns_to_culture"):
            if res.get("culture_viability_penalty_applied") and res.get("surviving_fraction") is not None:
                culture_penalised_units += 1
                if combined_survival is not None:
                    combined_survival *= float(res["surviving_fraction"])
            if status in {"refused", "missing_data", "not_evaluated"} or res.get("surviving_fraction") is None:
                culture_block = True
        else:
            harvest_only_units += 1

    if culture_block:
        combined_survival = None

    return {
        "job_id": job_id,
        "draft_id": draft_id,
        "scenario_id": scenario_id,
        "status": "ok",
        "exposure_hours": exposure_hours,
        "units": units_out,
        "summary": {
            **counts,
            "culture_penalised_units": culture_penalised_units,
            "harvest_only_units": harvest_only_units,
            "combined_culture_surviving_fraction": combined_survival,
        },
    }


def evaluate_dynamic_limit_checks(workspace_id: str, draft_id: str, job_id: str) -> dict[str, Any]:
    from app.modules.process_stack.quantity_limits import (
        EXPECTED_ORGANISM_LIMITS,
        LimitCheckRead,
        evaluate_quantity_limit,
        summarize_limit_checks,
    )

    manifest = read_manifest(workspace_id, draft_id, job_id)
    input_payload = read_input(workspace_id, draft_id, job_id)

    if "card_limits_pin" not in manifest:
        legacy_reason = "Legacy dynamic run lacks pinned card_limits_pin; rerun to evaluate quantity limits"
        legacy_checks = [
            LimitCheckRead(
                scope="organism_card",
                object_id=str(unit.get("card_id") or unit.get("tag") or ""),
                object_tag=str(unit.get("tag") or ""),
                quantity="quantity_limits",
                verdict="not_evaluated",
                ui_tone="neutral",
                message=f"Not evaluated: {legacy_reason}",
                reason=legacy_reason,
            ).model_dump()
            for unit in (manifest.get("units") or [])
        ]
        return {"job_id": job_id, "checks": legacy_checks, "summary": summarize_limit_checks(legacy_checks)}

    card_limits_pin: dict[str, dict[str, Any]] = manifest.get("card_limits_pin") or {}
    object_limits_pin: dict[str, dict[str, Any]] = manifest.get("object_limits_pin") or {}
    scenario = input_payload.get("scenario") or {}
    thermal_mode = str(scenario.get("thermal_mode", "prescribed"))
    carbon_mode = str(scenario.get("carbon_mode", "off"))
    salinity_g_kg = scenario.get("salinity_g_kg")

    channel_units: dict[str, Any] = manifest.get("channels") or {}
    available_channels = set(channel_units.keys())
    candidate_channels: list[str] = []
    for tag in sorted(set(card_limits_pin) | set(object_limits_pin)):
        for suffix in ("_O2", "_T_K", "_temperature", "_pH"):
            ch = f"{tag}{suffix}"
            if ch in available_channels:
                candidate_channels.append(ch)
        custom_limits = set(object_limits_pin.get(tag, {}).get("limits") or {})
        custom_limits.update(card_limits_pin.get(tag, {}).get("quantity_limits") or {})
        for qty in sorted(custom_limits):
            ch = f"{tag}_{qty}"
            if ch in available_channels:
                candidate_channels.append(ch)

    channels_data: dict[str, np.ndarray] = {}
    times_s: list[float] | None = None
    if available_channels:
        channels_data = read_full_channels(workspace_id, draft_id, job_id, candidate_channels)
        if "t_s" in channels_data:
            times_s = channels_data["t_s"].tolist()

    checks: list[dict[str, Any]] = []
    for tag in sorted(card_limits_pin):
        pin = card_limits_pin[tag]
        q_limits = pin.get("quantity_limits") or {}
        unit_id = str(pin.get("unit_id") or pin.get("card_id") or tag)
        for qty in EXPECTED_ORGANISM_LIMITS:
            if qty not in q_limits:
                checks.append(
                    evaluate_quantity_limit(
                        qty, None, None, scope="organism_card", object_id=unit_id, object_tag=tag
                    )
                )
            else:
                checks.append(
                    _evaluate_dynamic_channel_limit(
                        qty,
                        q_limits[qty],
                        tag=tag,
                        object_id=unit_id,
                        scope="organism_card",
                        times_s=times_s,
                        channels_data=channels_data,
                        thermal_mode=thermal_mode,
                        carbon_mode=carbon_mode,
                        salinity_g_kg=salinity_g_kg,
                        channel_units=channel_units,
                    )
                )
        for qty in sorted(set(q_limits) - set(EXPECTED_ORGANISM_LIMITS)):
            checks.append(
                _evaluate_dynamic_channel_limit(
                    qty,
                    q_limits[qty],
                    tag=tag,
                    object_id=unit_id,
                    scope="organism_card",
                    times_s=times_s,
                    channels_data=channels_data,
                    thermal_mode=thermal_mode,
                    carbon_mode=carbon_mode,
                    salinity_g_kg=salinity_g_kg,
                    channel_units=channel_units,
                )
            )

    for tag in sorted(object_limits_pin):
        pin = object_limits_pin[tag]
        limits = pin.get("limits") or {}
        obj_id = str(pin.get("object_id") or tag)
        scope = "stream" if pin.get("kind") == "stream" else "unit"
        for qty, limit_dict in sorted(limits.items()):
            checks.append(
                _evaluate_dynamic_channel_limit(
                    qty,
                    limit_dict,
                    tag=tag,
                    object_id=obj_id,
                    scope=scope,
                    times_s=times_s,
                    channels_data=channels_data,
                    thermal_mode=thermal_mode,
                    carbon_mode=carbon_mode,
                    salinity_g_kg=salinity_g_kg,
                    channel_units=channel_units,
                )
            )

    shear_checks: list[dict[str, Any]] = []
    if manifest.get("shear_exposures"):
        shear_report = read_shear_exposure(workspace_id, draft_id, job_id)
        for unit_res in shear_report.get("units", {}).values():
            lc = unit_res.get("limit_check")
            if isinstance(lc, dict):
                shear_checks.append(lc)
    if shear_checks:
        evaluated_shear = any(c.get("verdict") in {"within", "exceeded"} for c in shear_checks)
        if evaluated_shear:
            checks = [
                c
                for c in checks
                if not (
                    c.get("quantity") == "wall_shear_stress"
                    and c.get("verdict") == "not_evaluated"
                    and "Spec 469" in str(c.get("reason") or "")
                )
            ]
        checks.extend(shear_checks)

    return {"job_id": job_id, "checks": checks, "summary": summarize_limit_checks(checks)}


def recover_interrupted() -> int:
    """Mark persisted nonterminal records interrupted after process restart."""
    root = build_paths().data_root / "process_dynamic"
    recovered = 0
    with _lock:
        for path in root.glob("*/*/job.json"):
            try:
                record = _read_json(path)
            except DynamicJobError:
                continue
            if record.get("status") not in {"queued", "running"}:
                continue
            record.update(status="failed", finished_at=_now(),
                          error={"code": "JOB_INTERRUPTED_BY_RESTART",
                                 "message": "Dynamic run was interrupted by process restart", "detail": {}})
            record.pop("artifacts", None)
            (path.parent / "series.npz").unlink(missing_ok=True)
            (path.parent / "manifest.json").unlink(missing_ok=True)
            _atomic_json(path, record)
            recovered += 1
    return recovered
