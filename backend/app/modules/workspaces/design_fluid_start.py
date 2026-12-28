"""One start for the Fluid journey: the saved mesh setup, a checked mesh, then one generic flow run (spec 518).

The chain lives in this process and is not resumed after a restart. Its identity and requested values are
stored on the run records, from which its state is read back once it is no longer in memory. Every save and
start is the existing function of its owner; this module only orders them.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from functools import partial
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.database import open_sqlite_connection
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.events.service import utc_now
from app.modules.workspaces import design_generic_cfd, design_mesh
from app.modules.workspaces.design_components import _component, _data_workspace_id

router = APIRouter(
    prefix="/workspaces/{project_id}/design-versions/{version_id}/components",
    tags=["design"],
)


class FluidStartRequest(BaseModel):
    model_config = {"extra": "forbid"}
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,64}$")
    mesh_setup: design_mesh.MeshSetupValues
    flow: design_generic_cfd.SourcedValues = Field(default_factory=design_generic_cfd.SourcedValues)
    postprocess: design_generic_cfd.SourcedValues | None = None  # absent: the saved settings stay
    source_run_id: str | None = None  # the shown generic run this one was started from
    expected_revision: int
    expected_active_version_id: str


class FluidStopRequest(BaseModel):
    model_config = {"extra": "forbid"}
    keep_last_state: bool = False


@dataclass
class _Sequence:
    project_id: str
    version_id: str
    component_id: str
    workspace_id: str
    actor: str
    entry: dict[str, Any]  # request_id, request_digest, source_run_id, flow, postprocess, at
    step: str = "mesh_setup"
    mesh_run_id: str | None = None
    flow_run_id: str | None = None
    pending: bool = False  # the flow is still to be started by this process
    stop_requested: bool = False
    error: tuple[str, str] | None = None  # (code, message) of the refusal at ``step``
    expected_revision: int | None = None  # tracked across the sequence's own saves to catch concurrent edits


# Held while a sequence is started, stepped from mesh to flow, or stopped: that serialises Stop with the step.
_lock = threading.RLock()
_sequences: dict[tuple[str, str], _Sequence] = {}  # (component_id, request_id)
_latest: dict[str, _Sequence] = {}


def _workspace(project_id: str, version_id: str, component_id: str) -> str:
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        return _data_workspace_id(connection, project_id, version_id)


def _refused(error: case_runs.CaseRunError) -> HTTPException:
    return HTTPException(error.status, detail={"code": error.code, "message": error.message})


def _failure(error: Exception) -> tuple[str, str]:
    if isinstance(error, case_runs.CaseRunError):
        return error.code, error.message
    detail = error.detail if isinstance(error, HTTPException) else None
    if isinstance(detail, dict):
        return str(detail.get("code") or "refused"), str(detail.get("message") or detail)
    if detail is not None:
        return "refused", str(detail)
    return "internal_error", f"{type(error).__name__}: the start could not continue"


def _from_records(project_id: str, version_id: str, component_id: str, workspace_id: str,
                  request_id: str | None) -> _Sequence | None:
    """The sequence of ``request_id`` (else the last one) as its runs record it, after it left memory."""
    found: dict[str, tuple[dict[str, Any], str | None, str | None]] = {}  # id -> entry, mesh run, flow run
    for mesh in case_runs.list_mesh_runs(workspace_id, component_id, limit=None):
        for entry in mesh.get("start_requests") or []:
            found[entry["request_id"]] = (entry, mesh["run_id"], None)
    for flow in case_runs.list_generic_flow_runs(workspace_id, component_id, limit=None):
        identity = flow.get("request_id")
        if not identity:
            continue
        entry = found[identity][0] if identity in found else {
            "request_id": identity, "request_digest": flow.get("request_digest"), "at": flow.get("queued_at"),
            "source_run_id": flow.get("started_from_run_id"), "flow": flow.get("settings"),
            "postprocess": flow.get("postprocess_settings"),
        }
        found[identity] = (entry, flow.get("mesh_run_id"), flow["run_id"])
    if request_id is None and found:
        request_id = max(found, key=lambda key: found[key][0].get("at") or "")
    if request_id not in found:
        return None
    entry, mesh_run_id, flow_run_id = found[request_id]
    return _Sequence(project_id, version_id, component_id, workspace_id, "local-user", entry,
                     step="flow" if flow_run_id else "mesh", mesh_run_id=mesh_run_id, flow_run_id=flow_run_id)


def _run(read, seq: _Sequence, run_id: str | None) -> dict[str, Any] | None:
    if run_id is None:
        return None
    try:
        return read(seq.workspace_id, seq.component_id, run_id)
    except case_runs.CaseRunError:
        return None


def _reason(record: dict[str, Any]) -> str:
    mesh = record.get("mesh")
    reasons = record.get("reasons") or (mesh.get("reasons") if isinstance(mesh, dict) else None) or []
    return str(record.get("message") or "; ".join(map(str, reasons)) or f"the run is {record['state']}")


def _mesh_reusable(seq: _Sequence) -> bool:
    if seq.mesh_run_id is None:
        return False
    try:
        mesh = design_mesh.get_component_mesh_run(seq.project_id, seq.version_id, seq.component_id, seq.mesh_run_id)
    except HTTPException:
        return False
    return _meshed(mesh) and not mesh["stale"]


def _meshed(record: dict[str, Any]) -> bool:
    return record["state"] == "finished" and (record.get("mesh") or {}).get("status") == "meshed"


def _state(seq: _Sequence) -> dict[str, Any]:
    mesh = _run(case_runs.read_mesh_run, seq, seq.mesh_run_id)
    flow = _run(case_runs.read_generic_flow_run, seq, seq.flow_run_id)
    mesh_state = mesh["state"] if mesh else None
    flow_state = flow["state"] if flow else None
    if flow is not None:
        active = flow_state in case_runs.ACTIVE_STATES
    else:
        active = mesh_state in case_runs.ACTIVE_STATES or seq.pending
    step = "flow" if flow is not None else seq.step
    failed_step = code = reason = None
    if seq.error is not None:
        failed_step, (code, reason) = step, seq.error
    elif flow is not None and flow_state in {"failed", "interrupted"}:
        failed_step, reason = "flow", _reason(flow)
    elif flow is None and not active and mesh is not None and mesh_state in {"failed", "interrupted"}:
        failed_step, reason = "mesh", _reason(mesh)
    current = flow or mesh or {}
    holder_pids = current.get("holder_pids") or []
    if holder_pids:
        reason = current["message"]
    return {
        "request_id": seq.entry["request_id"],
        "source_run_id": seq.entry.get("source_run_id"),
        "active": active,
        "step": step,
        "mesh_run_id": seq.mesh_run_id,
        "mesh_state": mesh_state,
        "flow_run_id": seq.flow_run_id,
        "flow_state": flow_state,
        "failed_step": failed_step,
        "code": code,
        "reason": reason,
        "holder_pids": holder_pids,
        "stop_requested": seq.stop_requested or bool(current.get("stop_requested_at")),
        "continue_possible": not active and flow is None and mesh is not None,
        "mesh_reusable": _mesh_reusable(seq),
        "requested": {"flow": seq.entry.get("flow"), "postprocess": seq.entry.get("postprocess")},
        "owned_elsewhere": case_runs.owned_elsewhere(),
    }


def _start_flow(seq: _Sequence) -> None:
    """Save the flow and post-process settings against the finished mesh and start one flow; holds ``_lock``."""
    seq.step = "flow_setup"
    assert seq.mesh_run_id is not None
    assert seq.expected_revision is not None
    saved_flow = design_generic_cfd.record_generic_cfd_setup(
        seq.project_id, seq.version_id, seq.component_id,
        design_generic_cfd.GenericCfdSetupSet(
            mesh_run_id=seq.mesh_run_id, settings=seq.entry["flow"],
            expected_revision=seq.expected_revision, expected_active_version_id=seq.version_id),
        actor=seq.actor)
    seq.expected_revision = int(saved_flow["revision"])
    if seq.entry["postprocess"] is not None:
        seq.step = "postprocess"
        saved_post = design_generic_cfd.record_generic_cfd_postprocess_setup(
            seq.project_id, seq.version_id, seq.component_id,
            design_generic_cfd.GenericCfdPostprocessSetupSet(
                settings=seq.entry["postprocess"], expected_revision=seq.expected_revision,
                expected_active_version_id=seq.version_id),
            actor=seq.actor, only_if_changed=True)
        seq.expected_revision = int(saved_post["revision"])
    seq.step = "flow"
    record = design_generic_cfd.start_saved_generic_cfd_run(
        seq.project_id, seq.version_id, seq.component_id,
        extra={"request_id": seq.entry["request_id"], "request_digest": seq.entry["request_digest"],
               "started_from_run_id": seq.entry["source_run_id"]})
    seq.flow_run_id = record["run_id"]


def _after_mesh(seq: _Sequence) -> None:
    """Called by the mesh worker: step to the flow unless a stop came first or the mesh did not pass."""
    with _lock:
        try:
            mesh = _run(case_runs.read_mesh_run, seq, seq.mesh_run_id)
            if mesh is not None and _meshed(mesh) and not seq.stop_requested:
                with case_runs.holding_slot(seq):
                    _start_flow(seq)
        except Exception as error:  # noqa: BLE001 - the worker has no caller: the sequence reports it
            seq.error = _failure(error)
        finally:
            seq.pending = False
            case_runs.release_slot(seq)


def _launch(seq: _Sequence, mesh_setup: design_mesh.MeshSetupSet) -> None:
    saved_mesh = design_mesh.record_mesh_setup(seq.project_id, seq.version_id, seq.component_id, mesh_setup,
                                               actor=seq.actor, only_if_changed=True)
    seq.expected_revision = int(saved_mesh["revision"])
    seq.step = "mesh"
    current = design_mesh.find_current_checked_mesh_run(seq.project_id, seq.version_id, seq.component_id)
    if current is not None:
        case_runs.add_start_request(seq.workspace_id, seq.component_id, current["run_id"], seq.entry)
        seq.mesh_run_id = current["run_id"]
        _start_flow(seq)
        return
    seq.pending = True
    record = design_mesh.start_saved_mesh_run(
        seq.project_id, seq.version_id, seq.component_id,
        extra={"start_requests": [seq.entry], "started_from_run_id": seq.entry["source_run_id"]},
        then=partial(_after_mesh, seq))
    seq.mesh_run_id = record["run_id"]


@router.post("/{component_id}/fluid-starts", status_code=202)
def start_component_fluid(project_id: str, version_id: str, component_id: str,
                          payload: FluidStartRequest) -> dict[str, Any]:
    """Start the chain once; a repeat of the request, or any start while one is active, returns that one."""
    workspace_id = _workspace(project_id, version_id, component_id)
    settings = payload.model_dump(mode="json", include={"mesh_setup", "flow", "postprocess", "source_run_id"})
    digest = "sha256:" + hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    scope = (project_id, version_id, component_id, workspace_id)
    with _lock:
        try:
            case_runs.require_owner()
            if payload.source_run_id is not None:
                case_runs.read_generic_flow_run(workspace_id, component_id, payload.source_run_id)
        except case_runs.CaseRunError as error:
            raise _refused(error) from error
        known = _sequences.get((component_id, payload.request_id)) or _from_records(*scope, payload.request_id)
        if known is not None:
            if known.entry.get("request_digest") != digest:
                raise HTTPException(409, detail={"code": "fluid_request_mismatch", "message":
                                                 "This start identity was already used with other settings."})
            return _state(known)
        last = _latest.get(component_id) or _from_records(*scope, None)
        if last is not None and (state := _state(last))["active"]:
            return state
        entry = {"request_id": payload.request_id, "request_digest": digest, "at": utc_now(),
                 "source_run_id": payload.source_run_id, "flow": settings["flow"],
                 "postprocess": settings["postprocess"]}
        seq = _Sequence(project_id, version_id, component_id, workspace_id, "local-user", entry,
                        expected_revision=payload.expected_revision)
        mesh_setup = design_mesh.MeshSetupSet(
            **settings["mesh_setup"], expected_revision=payload.expected_revision,
            expected_active_version_id=payload.expected_active_version_id)
        try:  # before any save: a start that cannot get a run changes nothing
            case_runs.reserve_slot(workspace_id, component_id, seq)
        except case_runs.CaseRunError as error:
            raise _refused(error) from error
        _sequences[(component_id, payload.request_id)] = _latest[component_id] = seq
        try:
            with case_runs.holding_slot(seq):
                _launch(seq, mesh_setup)
        except (HTTPException, case_runs.CaseRunError) as error:
            seq.error, seq.pending = _failure(error), False
        except Exception as error:
            seq.error, seq.pending = _failure(error), False
            raise
        finally:
            if not seq.pending:  # a pending mesh keeps the slot until its worker steps to the flow
                case_runs.release_slot(seq)
        return _state(seq)


@router.get("/{component_id}/fluid-starts/latest")
def get_component_fluid_start(project_id: str, version_id: str, component_id: str,
                              request_id: str | None = None) -> dict[str, Any] | None:
    """State of the last start of this component, or of ``request_id``; null when there is none."""
    workspace_id = _workspace(project_id, version_id, component_id)
    with _lock:
        seq = (_latest.get(component_id) if request_id is None else _sequences.get((component_id, request_id)))
        seq = seq or _from_records(project_id, version_id, component_id, workspace_id, request_id)
        return _state(seq) if seq is not None else None


@router.post("/{component_id}/fluid-starts/{request_id}/stop")
def stop_component_fluid(project_id: str, version_id: str, component_id: str, request_id: str,
                         body: FluidStopRequest | None = None) -> dict[str, Any]:
    """Stop the sequence: before the step to the flow it prevents the flow, after it stops the flow."""
    workspace_id = _workspace(project_id, version_id, component_id)
    with _lock:
        try:
            case_runs.require_owner()
            seq = (_sequences.get((component_id, request_id))
                   or _from_records(project_id, version_id, component_id, workspace_id, request_id))
            if seq is None:
                raise HTTPException(404, detail={"code": "fluid_start_not_found", "message": "Start was not found."})
            run_id = seq.flow_run_id or seq.mesh_run_id
            if seq.pending:
                seq.stop_requested = True
            if run_id is not None:
                case_runs.request_stop(workspace_id, component_id, run_id,
                                       keep_last_state=bool(body and body.keep_last_state))
        except case_runs.CaseRunError as error:
            raise _refused(error) from error
        return _state(seq)
