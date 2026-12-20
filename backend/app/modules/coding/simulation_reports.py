"""Spec 468: deterministic, workspace-scoped overnight simulation reports and notices.

Reads only from existing owner read APIs/records (CFD pipe cases, Process steady solves,
Process dynamic runs). Owner records remain authoritative for status, settings, validity/quality,
logs and results; this module maintains only a durable workspace-scoped run index and idempotent
notice acknowledgement state. No AI/model/provider calls are ever made here.
"""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel

from app.core.paths import build_paths
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.events.service import redact_event_payload
from app.modules.process_stack import draft, dynamic_jobs, solve_jobs
from app.modules.workspaces import service as workspace_service

SimulationKind = Literal["cfd_pipe", "cfd_generic_flow", "process_steady", "process_dynamic"]
NormalizedState = Literal["running", "finished", "failed", "stopped", "interrupted", "unknown"]
EvidenceStatus = Literal["available", "truncated", "missing", "unreadable", "inapplicable"]
CauseClass = Literal["result", "computation", "user_stopped", "undetermined", "running"]

_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_CFD_RUN_RE = re.compile(r"^[a-f0-9]{32}$")
_PATH_TEXT = re.compile(r"(?:[A-Za-z]:[\\/][^\s'\"]+|\\\\[^\s'\"]+|(?<![A-Za-z0-9._-])/(?:[^\s'\"/]+/)+[^\s'\"]*)")
_SECRET_KV_RE = re.compile(r"(?i)\b(api[_ -]?key|token|password|secret|bearer|authorization)\s*[:=]\s*\S+")
_lock = threading.RLock()

_CFD_ACTIVE = {"queued", "running", "stopping"}
_CFD_TERMINAL = {"finished", "failed", "stopped", "interrupted"}
_STEADY_ACTIVE = {"running", "stopping"}
_STEADY_TERMINAL = {"finished", "failed", "interrupted"}
_DYNAMIC_ACTIVE = {"queued", "running"}
_DYNAMIC_TERMINAL = {"succeeded", "failed", "cancelled"}

_KIND_LABELS: dict[SimulationKind, str] = {
    "cfd_pipe": "CFD tubo (Design)",
    "cfd_generic_flow": "CFD flusso/calore (Design)",
    "process_steady": "Process stazionario",
    "process_dynamic": "Process dinamico",
}

_STATE_LABELS: dict[NormalizedState, str] = {
    "running": "In corso",
    "finished": "Completato",
    "failed": "Non riuscito",
    "stopped": "Fermato",
    "interrupted": "Interrotto (riavvio backend)",
    "unknown": "Non verificabile",
}


class SimulationReportError(Exception):
    def __init__(self, code: str, message: str, status: int = 404) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class SimulationReportLink(BaseModel):
    kind: Literal["run", "result", "field", "series", "log"]
    label: str
    target: str


class SimulationNoticeItem(BaseModel):
    key: str
    kind: SimulationKind
    kind_label: str
    run_id: str
    owner_id: str
    owner_label: str
    state: NormalizedState
    state_label: str
    finished_at: str | None
    summary: str


class SimulationReportSummary(BaseModel):
    key: str
    workspace_id: str
    kind: SimulationKind
    kind_label: str
    run_id: str
    owner_type: Literal["design_component", "process_draft"]
    owner_id: str
    owner_label: str
    state: NormalizedState
    owner_state: str
    state_label: str
    is_running: bool
    is_terminal: bool
    started_at: str | None
    ended_at: str | None
    acknowledged: bool
    acknowledged_at: str | None
    summary: str
    links: list[SimulationReportLink]
    cause_class: CauseClass = "undetermined"
    cause_reason: str = ""


class SimulationReportLogs(BaseModel):
    status: EvidenceStatus
    note: str
    total_events: int | None = None
    truncated: bool = False
    tail_lines: list[str] = []


class SimulationReportDetail(SimulationReportSummary):
    inputs_status: EvidenceStatus
    inputs_note: str | None = None
    inputs: dict[str, Any] = {}
    outputs_status: EvidenceStatus
    outputs_note: str | None = None
    outputs: dict[str, Any] = {}
    validity_status: Literal["valid", "limited", "invalid", "unavailable", "running"]
    validity_label: str
    validity_reasons: list[str] = []
    error: str | None = None
    explanation: str | None = None
    logs: SimulationReportLogs


class SimulationReportListResponse(BaseModel):
    workspace_id: str
    workspace_name: str | None
    total: int
    limit: int
    offset: int
    has_more: bool
    unacknowledged_count: int
    unacknowledged_notices: list[SimulationNoticeItem]
    items: list[SimulationReportSummary]


class SimulationAcknowledgeResponse(BaseModel):
    workspace_id: str
    acknowledged_count: int
    acknowledged_at: str
    unacknowledged_count: int


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _validate_id(value: str, code: str, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value) or value in {".", ".."}:
        raise SimulationReportError(code, f"{label} was not found", 404)
    return value


def _scrub_text(value: Any, limit: int = 400) -> str:
    if value is None:
        return ""
    raw = str(redact_event_payload(str(value)))
    raw = _SECRET_KV_RE.sub(r"\1=[redacted]", raw)
    raw = _PATH_TEXT.sub("<path>", raw)
    clean = " ".join(raw.split())
    return clean if len(clean) <= limit else clean[: limit - 1] + "…"


def _scrub_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _scrub_text(value, limit=300)
    if isinstance(value, dict):
        return {str(k): _scrub_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    return _scrub_text(value, limit=300)


def _index_path(workspace_id: str) -> Path:
    return build_paths().data_root / "simulation_reports" / f"{workspace_id}.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _resolve_workspace(workspace_id: str) -> str | None:
    _validate_id(workspace_id, "workspace_not_found", "Workspace")
    try:
        ws = workspace_service.get_workspace(workspace_id)
    except sqlite3.OperationalError:
        ws = None
    if ws is not None:
        return ws.name
    paths = build_paths()
    if (
        (paths.workspaces_dir / workspace_id).is_dir()
        or (paths.data_root / "process_dynamic" / workspace_id).is_dir()
        or _index_path(workspace_id).is_file()
    ):
        return workspace_id
    raise SimulationReportError("workspace_not_found", "Workspace was not found", 404)


def _load_index(workspace_id: str) -> dict[str, Any]:
    data = _read_json_safe(_index_path(workspace_id))
    if data and isinstance(data.get("runs"), dict):
        return data
    return {"version": 1, "workspace_id": workspace_id, "runs": {}}


def _run_key(kind: SimulationKind, run_id: str) -> str:
    return f"{kind}:{run_id}"


def register_run(
    workspace_id: str,
    kind: SimulationKind,
    run_id: str,
    owner_id: str,
    *,
    owner_label: str | None = None,
    queued_at: str | None = None,
    started_at: str | None = None,
) -> None:
    """Record a newly started simulation run in the durable workspace-scoped report index."""
    if not _ID_RE.fullmatch(workspace_id) or workspace_id in {".", ".."}:
        return
    if not _ID_RE.fullmatch(run_id) or run_id in {".", ".."}:
        return
    key = _run_key(kind, run_id)
    with _lock:
        index = _load_index(workspace_id)
        runs: dict[str, Any] = index["runs"]
        raw_existing = runs.get(key)
        existing: dict[str, Any] = raw_existing if isinstance(raw_existing, dict) else {}
        runs[key] = {
            "key": key,
            "kind": kind,
            "run_id": run_id,
            "owner_id": owner_id,
            "owner_label": owner_label or existing.get("owner_label") or owner_id,
            "queued_at": queued_at or existing.get("queued_at"),
            "started_at": started_at or existing.get("started_at"),
            "finished_at": existing.get("finished_at"),
            "terminal_state": existing.get("terminal_state"),
            "terminal_recorded_at": existing.get("terminal_recorded_at"),
            "acknowledged_at": existing.get("acknowledged_at"),
        }
        _atomic_write_json(_index_path(workspace_id), index)


def _component_label(workspace_id: str, component_id: str) -> str:
    # Avoid coupling to design_components SQLite if absent in unit tests; fall back cleanly.
    return component_id


def _draft_label(workspace_id: str, draft_id: str) -> str:
    draft_path = build_paths().workspaces_dir / workspace_id / "process" / "drafts" / draft_id
    meta = _read_json_safe(draft_path / "head.json") or _read_json_safe(draft_path / "draft.json")
    name = meta.get("name") if meta else None
    return _scrub_text(name, 80) if isinstance(name, str) and name.strip() else draft_id


def _discover_workspace_runs(workspace_id: str) -> list[dict[str, Any]]:
    """Scan all three owner stores for the workspace without inheriting owner list caps."""
    paths = build_paths()
    found: list[dict[str, Any]] = []

    cfd_base = paths.workspaces_dir / workspace_id / "design_cfd_runs"
    if cfd_base.is_dir():
        for run_json in sorted(cfd_base.glob("*/*/run.json")):
            component_id = run_json.parent.parent.name
            run_id = run_json.parent.name
            if not _CFD_RUN_RE.fullmatch(run_id):
                continue
            rec = _read_json_safe(run_json)
            if rec is None:
                continue
            rec_kind = rec.get("kind", "pipe")
            if rec_kind == "pipe":
                report_kind: SimulationKind = "cfd_pipe"
            elif rec_kind == "generic_flow":
                report_kind = "cfd_generic_flow"
            else:
                continue
            found.append({
                "key": _run_key(report_kind, run_id),
                "kind": report_kind,
                "run_id": run_id,
                "owner_id": component_id,
                "owner_label": _component_label(workspace_id, component_id),
                "queued_at": rec.get("queued_at"),
                "started_at": rec.get("started_at") or rec.get("queued_at"),
                "finished_at": rec.get("finished_at"),
            })

    drafts_base = paths.workspaces_dir / workspace_id / "process" / "drafts"
    if drafts_base.is_dir():
        for solve_json in sorted(drafts_base.glob("*/runs/*/solve.json")):
            draft_id = solve_json.parent.parent.parent.name
            run_id = solve_json.parent.name
            if not _CFD_RUN_RE.fullmatch(run_id):
                continue
            rec = _read_json_safe(solve_json)
            if rec is None:
                continue
            found.append({
                "key": _run_key("process_steady", run_id),
                "kind": "process_steady",
                "run_id": run_id,
                "owner_id": draft_id,
                "owner_label": _draft_label(workspace_id, draft_id),
                "queued_at": rec.get("started_at"),
                "started_at": rec.get("started_at"),
                "finished_at": rec.get("finished_at"),
            })

    dyn_base = paths.data_root / "process_dynamic" / workspace_id
    if dyn_base.is_dir():
        for job_json in sorted(dyn_base.glob("*/job.json")):
            job_id = job_json.parent.name
            if not _ID_RE.fullmatch(job_id) or job_id in {".", ".."}:
                continue
            rec = _read_json_safe(job_json)
            if rec is None or rec.get("workspace_id") != workspace_id:
                continue
            draft_id = str(rec.get("draft_id") or "")
            if not draft_id:
                continue
            found.append({
                "key": _run_key("process_dynamic", job_id),
                "kind": "process_dynamic",
                "run_id": job_id,
                "owner_id": draft_id,
                "owner_label": _draft_label(workspace_id, draft_id),
                "queued_at": rec.get("created_at"),
                "started_at": rec.get("started_at") or rec.get("created_at"),
                "finished_at": rec.get("finished_at"),
            })

    return found


def _sync_index(workspace_id: str) -> dict[str, Any]:
    with _lock:
        index = _load_index(workspace_id)
        runs: dict[str, Any] = index["runs"]
        changed = False
        for item in _discover_workspace_runs(workspace_id):
            key = item["key"]
            existing = runs.get(key)
            if not isinstance(existing, dict):
                runs[key] = {
                    **item,
                    "terminal_state": None,
                    "terminal_recorded_at": None,
                    "acknowledged_at": None,
                }
                changed = True
            else:
                for field in ("owner_id", "owner_label", "queued_at", "started_at", "finished_at"):
                    if item.get(field) and existing.get(field) != item.get(field):
                        existing[field] = item[field]
                        changed = True
        if changed or not _index_path(workspace_id).is_file():
            _atomic_write_json(_index_path(workspace_id), index)
        return index


def _update_terminal_index_state(
    workspace_id: str,
    entry: dict[str, Any],
    summary: SimulationReportSummary,
) -> dict[str, Any]:
    """Persist terminal transition timestamp once without clearing acknowledgement."""
    if not summary.is_terminal:
        return entry
    with _lock:
        index = _load_index(workspace_id)
        runs: dict[str, Any] = index["runs"]
        current = runs.get(entry["key"])
        if not isinstance(current, dict):
            current = dict(entry)
            runs[entry["key"]] = current
        dirty = False
        if current.get("terminal_state") != summary.state:
            current["terminal_state"] = summary.state
            if not current.get("terminal_recorded_at"):
                current["terminal_recorded_at"] = summary.ended_at or _now()
            dirty = True
        if summary.ended_at and current.get("finished_at") != summary.ended_at:
            current["finished_at"] = summary.ended_at
            dirty = True
        if summary.started_at and current.get("started_at") != summary.started_at:
            current["started_at"] = summary.started_at
            dirty = True
        if dirty:
            _atomic_write_json(_index_path(workspace_id), index)
        return dict(current)


def _cfd_links(component_id: str, run_id: str) -> list[SimulationReportLink]:
    base = f"/design/project?stage=cfd&component={component_id}&run={run_id}"
    return [
        SimulationReportLink(kind="run", label="Apri esecuzione CFD", target=base),
        SimulationReportLink(kind="field", label="Apri campo CFD", target=f"{base}#cfd-field"),
        SimulationReportLink(kind="log", label="Apri log CFD", target=f"{base}#cfd-log"),
    ]


def _steady_links(draft_id: str, run_id: str) -> list[SimulationReportLink]:
    base = f"/design/process?draft={draft_id}&run={run_id}"
    return [
        SimulationReportLink(kind="run", label="Apri bozza Process", target=base),
        SimulationReportLink(kind="result", label="Apri risultati solve", target=f"{base}#results"),
        SimulationReportLink(kind="log", label="Apri log iterazioni", target=f"{base}#solve-log"),
    ]


def _dynamic_links(draft_id: str, job_id: str) -> list[SimulationReportLink]:
    base = f"/design/process?draft={draft_id}&job={job_id}"
    return [
        SimulationReportLink(kind="run", label="Apri esecuzione dinamica", target=base),
        SimulationReportLink(kind="series", label="Apri serie temporali", target=f"{base}#series"),
        SimulationReportLink(kind="result", label="Apri manifesto risultati", target=f"{base}#manifest"),
    ]


def _read_cfd_logs(workspace_id: str, component_id: str, run_id: str, record: dict[str, Any]) -> SimulationReportLogs:
    truncated = bool(record.get("events_truncated"))
    total_events = record.get("events") if isinstance(record.get("events"), int) else None
    try:
        ev = case_runs.read_events(workspace_id, component_id, run_id, cursor=0)
        lines = [
            _scrub_text(f"[{row.get('stream', 'out')}] {row.get('line', '')}", limit=240)
            for row in (ev.get("events") or [])
            if row.get("kind") == "log"
        ]
        tail = lines[-25:]
        if truncated:
            return SimulationReportLogs(
                status="truncated",
                note="Log troncato al limite massimo di dimensione o eventi.",
                total_events=total_events,
                truncated=True,
                tail_lines=tail,
            )
        if tail or (total_events and total_events > 0):
            return SimulationReportLogs(
                status="available",
                note="Log ed eventi disponibili.",
                total_events=total_events,
                truncated=False,
                tail_lines=tail,
            )
        return SimulationReportLogs(
            status="missing",
            note="Nessuna riga di log registrata.",
            total_events=total_events or 0,
            truncated=False,
            tail_lines=[],
        )
    except case_runs.CaseRunError:
        return SimulationReportLogs(status="unreadable", note="Log eventi non leggibile.")


def _assemble_cfd(workspace_id: str, entry: dict[str, Any], *, include_detail: bool) -> SimulationReportDetail:
    run_id = str(entry["run_id"])
    component_id = str(entry["owner_id"])
    owner_label = str(entry.get("owner_label") or component_id)
    links = _cfd_links(component_id, run_id)
    ack_at = entry.get("acknowledged_at")

    try:
        record = case_runs.read_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as exc:
        return SimulationReportDetail(
            key=entry["key"],
            workspace_id=workspace_id,
            kind="cfd_pipe",
            kind_label=_KIND_LABELS["cfd_pipe"],
            run_id=run_id,
            owner_type="design_component",
            owner_id=component_id,
            owner_label=owner_label,
            state="unknown",
            owner_state="unreadable",
            state_label=_STATE_LABELS["unknown"],
            is_running=False,
            is_terminal=False,
            started_at=entry.get("started_at") or entry.get("queued_at"),
            ended_at=entry.get("finished_at"),
            acknowledged=bool(ack_at),
            acknowledged_at=ack_at,
            summary="Registro CFD mancante o illeggibile.",
            links=links,
            inputs_status="unreadable",
            inputs_note="Il registro della simulazione CFD non è leggibile.",
            outputs_status="unreadable",
            outputs_note="Nessun risultato leggibile.",
            validity_status="unavailable",
            validity_label="Non verificabile",
            error=_scrub_text(exc),
            logs=SimulationReportLogs(status="unreadable", note="Log non leggibile perché il record è assente."),
        )

    owner_state = str(record.get("state") or "unknown")
    is_running = owner_state in _CFD_ACTIVE
    if is_running:
        norm_state: NormalizedState = "running"
    elif owner_state in _CFD_TERMINAL:
        norm_state = owner_state  # type: ignore[assignment]
    else:
        norm_state = "unknown"

    started_at = record.get("started_at") or record.get("queued_at") or entry.get("started_at")
    ended_at = None if is_running else (record.get("finished_at") or entry.get("finished_at"))

    contract = record.get("contract") if record.get("contract_available") else None
    inputs: dict[str, Any] = {}
    if isinstance(contract, dict):
        raw_domain = contract.get("domain")
        raw_fluid = contract.get("fluid")
        raw_inlet = contract.get("inlet")
        domain: dict[str, Any] = raw_domain if isinstance(raw_domain, dict) else {}
        fluid: dict[str, Any] = raw_fluid if isinstance(raw_fluid, dict) else {}
        inlet: dict[str, Any] = raw_inlet if isinstance(raw_inlet, dict) else {}
        inputs = _scrub_value({
            "regime": contract.get("regime"),
            "inner_diameter_m": domain.get("inner_diameter_m"),
            "length_m": domain.get("length_m"),
            "mesh_level": contract.get("mesh_level"),
            "wall_treatment": contract.get("wall_treatment"),
            "mean_velocity_m_s": inlet.get("mean_velocity_m_s"),
            "flow_rate_m3_s": inlet.get("flow_rate_m3_s"),
            "fluid_name": fluid.get("name"),
            "density_kg_m3": fluid.get("density_kg_m3"),
            "dynamic_viscosity_pa_s": fluid.get("dynamic_viscosity_pa_s"),
            "solver": contract.get("solver"),
            "processors": record.get("processors"),
            "source": record.get("source"),
            "contract_digest": record.get("contract_digest"),
            "template_digest": record.get("template_digest"),
            "geometry_digest": record.get("geometry_digest"),
        })
        inputs_status: EvidenceStatus = "available"
        inputs_note = None
    else:
        inputs = _scrub_value({
            "regime": record.get("regime"),
            "processors": record.get("processors"),
            "source": record.get("source"),
            "contract_digest": record.get("contract_digest"),
        })
        inputs_status = "missing"
        inputs_note = "Contratto di ingresso non registrato o illeggibile."

    raw_measurement = record.get("measurement")
    measurement = raw_measurement if isinstance(raw_measurement, dict) else None
    raw_quality = record.get("quality")
    quality: dict[str, Any] = raw_quality if isinstance(raw_quality, dict) else {}
    outputs: dict[str, Any] = {}
    outputs_note: str | None = None
    if is_running:
        outputs_status: EvidenceStatus = "missing"
        outputs_note = "Esecuzione ancora in corso; nessun risultato finale."
    elif norm_state != "finished":
        outputs_status = "missing"
        outputs_note = f"Nessun risultato valido: stato finale '{owner_state}'."
    elif measurement and measurement.get("status") == "measured":
        outputs_status = "available"
        outputs = _scrub_value({
            "measurement_status": "measured",
            "pressure_gradient_pa_m": measurement.get("pressure_gradient_pa_m"),
            "wall_shear_pa": measurement.get("wall_shear_pa"),
            "wall_shear_method": measurement.get("wall_shear_method"),
            "reynolds": measurement.get("reynolds"),
            "cells": measurement.get("cells"),
            "mesh_level": measurement.get("mesh_level"),
            "iterations": record.get("iterations"),
            "residual_converged": record.get("residual_converged"),
            "mesh_status": record.get("mesh_status"),
            "solver_status": record.get("solver_status"),
            "tool_versions": measurement.get("tool_versions"),
        })
    else:
        outputs_status = "missing"
        reason = _scrub_text((measurement or {}).get("reason") or "Nessuna misura registrata.")
        outputs_note = f"Misura non registrata: {reason}"
        outputs = _scrub_value({
            "measurement_status": (measurement or {}).get("status") or "unmeasured",
            "iterations": record.get("iterations"),
            "residual_converged": record.get("residual_converged"),
            "mesh_status": record.get("mesh_status"),
            "solver_status": record.get("solver_status"),
        })

    q_label = _scrub_text(quality.get("label") or "")
    q_reasons = [_scrub_text(r) for r in (quality.get("reasons") or []) if _scrub_text(r)]
    if is_running:
        validity_status: Literal["valid", "limited", "invalid", "unavailable", "running"] = "running"
        validity_label = "In corso"
    elif norm_state == "finished" and outputs_status == "available" and record.get("residual_converged"):
        validity_status = "limited"
        validity_label = q_label or "Evidenza CFD (non qualifica la pubblicazione)"
    elif norm_state == "finished":
        validity_status = "limited"
        validity_label = q_label or "Completato con limiti"
    else:
        validity_status = "unavailable"
        validity_label = _STATE_LABELS[norm_state]

    raw_err = record.get("message") or record.get("solver_reason") or record.get("mesh_reason")
    error = _scrub_text(raw_err) if raw_err and norm_state in {"failed", "stopped", "interrupted"} else None
    explanation: str | None = None
    if norm_state == "interrupted":
        explanation = "Il backend si è arrestato o riavviato durante l'esecuzione CFD; nessun risultato registrato."
    elif norm_state == "stopped":
        explanation = error or "Esecuzione fermata dall'utente prima del completamento."
    elif norm_state == "failed":
        explanation = error or "Esecuzione CFD non riuscita."

    logs = _read_cfd_logs(workspace_id, component_id, run_id, record) if include_detail else SimulationReportLogs(
        status="missing", note="Nessun evento registrato."
    )

    if is_running:
        summary_text = f"Simulazione CFD in corso ({owner_state})."
    elif norm_state == "finished":
        summary_text = (
            f"Completato · dP/dx={outputs.get('pressure_gradient_pa_m')} Pa/m"
            if outputs_status == "available"
            else "Completato · misura non registrata"
        )
    else:
        summary_text = explanation or _STATE_LABELS[norm_state]

    return SimulationReportDetail(
        key=entry["key"],
        workspace_id=workspace_id,
        kind="cfd_pipe",
        kind_label=_KIND_LABELS["cfd_pipe"],
        run_id=run_id,
        owner_type="design_component",
        owner_id=component_id,
        owner_label=owner_label,
        state=norm_state,
        owner_state=owner_state,
        state_label=_STATE_LABELS[norm_state],
        is_running=is_running,
        is_terminal=not is_running and norm_state != "unknown",
        started_at=started_at,
        ended_at=ended_at,
        acknowledged=bool(ack_at),
        acknowledged_at=ack_at,
        summary=_scrub_text(summary_text, limit=200),
        links=links,
        inputs_status=inputs_status,
        inputs_note=inputs_note,
        inputs=inputs,
        outputs_status=outputs_status,
        outputs_note=outputs_note,
        outputs=outputs,
        validity_status=validity_status,
        validity_label=validity_label,
        validity_reasons=q_reasons,
        error=error,
        explanation=explanation,
        logs=logs,
    )


def _assemble_generic_cfd(workspace_id: str, entry: dict[str, Any], *, include_detail: bool) -> SimulationReportDetail:
    run_id = str(entry["run_id"])
    component_id = str(entry["owner_id"])
    owner_label = str(entry.get("owner_label") or component_id)
    links = _cfd_links(component_id, run_id)
    ack_at = entry.get("acknowledged_at")

    try:
        record = case_runs.read_generic_flow_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as exc:
        return SimulationReportDetail(
            key=entry["key"],
            workspace_id=workspace_id,
            kind="cfd_generic_flow",
            kind_label=_KIND_LABELS["cfd_generic_flow"],
            run_id=run_id,
            owner_type="design_component",
            owner_id=component_id,
            owner_label=owner_label,
            state="unknown",
            owner_state="unreadable",
            state_label=_STATE_LABELS["unknown"],
            is_running=False,
            is_terminal=False,
            started_at=entry.get("started_at") or entry.get("queued_at"),
            ended_at=entry.get("finished_at"),
            acknowledged=bool(ack_at),
            acknowledged_at=ack_at,
            summary="Registro CFD flusso/calore mancante o illeggibile.",
            links=links,
            inputs_status="unreadable",
            inputs_note="Il registro della simulazione CFD non è leggibile.",
            outputs_status="unreadable",
            outputs_note="Nessun risultato leggibile.",
            validity_status="unavailable",
            validity_label="Non verificabile",
            error=_scrub_text(exc),
            logs=SimulationReportLogs(status="unreadable", note="Log non leggibile perché il record è assente."),
        )

    owner_state = str(record.get("state") or "unknown")
    is_running = owner_state in _CFD_ACTIVE
    norm_state: NormalizedState = (
        "running" if is_running else owner_state if owner_state in _CFD_TERMINAL else "unknown"  # type: ignore[assignment]
    )
    started_at = record.get("started_at") or record.get("queued_at") or entry.get("started_at")
    ended_at = None if is_running else (record.get("finished_at") or entry.get("finished_at"))

    settings = record.get("settings") if isinstance(record.get("settings"), dict) else {}
    values = settings.get("values") if isinstance(settings.get("values"), dict) else {}
    inputs = _scrub_value({
        "solver_mode": record.get("solver_mode"),
        "mesh_run_id": record.get("mesh_run_id"),
        "setup_digest": record.get("setup_digest"),
        "candidate_digest": record.get("candidate_digest"),
        "mesh_setup_digest": record.get("mesh_setup_digest"),
        "source": record.get("source"),
        **values,
    })
    inputs_status: EvidenceStatus = "available" if values else "missing"
    inputs_note = None if values else "Impostazioni CFD non registrate."

    observables = record.get("observables") if isinstance(record.get("observables"), dict) else {}
    outputs: dict[str, Any] = {}
    outputs_note: str | None = None
    if is_running:
        outputs_status: EvidenceStatus = "missing"
        outputs_note = "Esecuzione ancora in corso; nessun risultato finale."
    elif norm_state != "finished":
        outputs_status = "missing"
        outputs_note = f"Nessun risultato valido: stato finale '{owner_state}'."
    elif observables:
        outputs_status = "available"
        outputs = _scrub_value({
            **observables,
            "iterations": len(record.get("iterations") or []),
            "residual_converged": bool(record.get("residual_converged")),
            "solver_mode": record.get("solver_mode"),
            "tool_versions": record.get("tool_versions"),
        })
    else:
        outputs_status = "missing"
        obs_err = record.get("observable_errors") or []
        outputs_note = _scrub_text("; ".join(str(item) for item in obs_err)) or "Nessuna grandezza osservabile registrata."

    if is_running:
        validity_status: Literal["valid", "limited", "invalid", "unavailable", "running"] = "running"
        validity_label = "In corso"
    elif norm_state == "finished" and outputs_status == "available" and record.get("residual_converged"):
        validity_status = "limited"
        validity_label = "Evidenza CFD flusso/calore (non qualifica la pubblicazione)"
    elif norm_state == "finished":
        validity_status = "limited"
        validity_label = "Completato con limiti"
    else:
        validity_status = "unavailable"
        validity_label = _STATE_LABELS[norm_state]

    raw_err = record.get("message") or "; ".join(str(r) for r in (record.get("reasons") or ()))
    error = _scrub_text(raw_err) if raw_err and norm_state in {"failed", "stopped", "interrupted"} else None
    explanation: str | None = None
    if norm_state == "interrupted":
        explanation = "Il backend si è arrestato o riavviato durante l'esecuzione CFD; nessun risultato registrato."
    elif norm_state == "stopped":
        explanation = error or "Esecuzione fermata dall'utente prima del completamento."
    elif norm_state == "failed":
        explanation = error or "Esecuzione CFD non riuscita."

    logs = _read_cfd_logs(workspace_id, component_id, run_id, record) if include_detail else SimulationReportLogs(
        status="missing", note="Nessun evento registrato."
    )
    if is_running:
        summary_text = f"Simulazione CFD in corso ({owner_state})."
    elif norm_state == "finished":
        dp = outputs.get("pressure_drop_pa")
        summary_text = (
            f"Completato ({record.get('solver_mode')}) · Δp={dp} Pa"
            if outputs_status == "available" and dp is not None
            else f"Completato ({record.get('solver_mode')})"
        )
    else:
        summary_text = explanation or _STATE_LABELS[norm_state]

    return SimulationReportDetail(
        key=entry["key"],
        workspace_id=workspace_id,
        kind="cfd_generic_flow",
        kind_label=_KIND_LABELS["cfd_generic_flow"],
        run_id=run_id,
        owner_type="design_component",
        owner_id=component_id,
        owner_label=owner_label,
        state=norm_state,
        owner_state=owner_state,
        state_label=_STATE_LABELS[norm_state],
        is_running=is_running,
        is_terminal=not is_running and norm_state != "unknown",
        started_at=started_at,
        ended_at=ended_at,
        acknowledged=bool(ack_at),
        acknowledged_at=ack_at,
        summary=_scrub_text(summary_text, limit=200),
        links=links,
        inputs_status=inputs_status,
        inputs_note=inputs_note,
        inputs=inputs,
        outputs_status=outputs_status,
        outputs_note=outputs_note,
        outputs=outputs,
        validity_status=validity_status,
        validity_label=validity_label,
        validity_reasons=[_scrub_text(r) for r in (record.get("observable_errors") or ()) if _scrub_text(r)],
        error=error,
        explanation=explanation,
        logs=logs,
    )


def _assemble_steady(workspace_id: str, entry: dict[str, Any], *, include_detail: bool) -> SimulationReportDetail:
    run_id = str(entry["run_id"])
    draft_id = str(entry["owner_id"])
    owner_label = str(entry.get("owner_label") or draft_id)
    links = _steady_links(draft_id, run_id)
    ack_at = entry.get("acknowledged_at")

    try:
        solve = solve_jobs.status(workspace_id, draft_id, run_id, after=0)
    except draft.DraftError as exc:
        return SimulationReportDetail(
            key=entry["key"],
            workspace_id=workspace_id,
            kind="process_steady",
            kind_label=_KIND_LABELS["process_steady"],
            run_id=run_id,
            owner_type="process_draft",
            owner_id=draft_id,
            owner_label=owner_label,
            state="unknown",
            owner_state="unreadable",
            state_label=_STATE_LABELS["unknown"],
            is_running=False,
            is_terminal=False,
            started_at=entry.get("started_at"),
            ended_at=entry.get("finished_at"),
            acknowledged=bool(ack_at),
            acknowledged_at=ack_at,
            summary="Record solve Process mancante o illeggibile.",
            links=links,
            inputs_status="unreadable",
            inputs_note="Il record del solve non è leggibile.",
            outputs_status="unreadable",
            outputs_note="Nessun risultato leggibile.",
            validity_status="unavailable",
            validity_label="Non verificabile",
            error=_scrub_text(exc),
            logs=SimulationReportLogs(status="unreadable", note="Log non leggibile."),
        )

    owner_state = str(solve.get("state") or "unknown")
    solve_status = str(solve.get("status") or "")
    is_running = owner_state in _STEADY_ACTIVE
    if is_running:
        norm_state: NormalizedState = "running"
    elif owner_state == "interrupted":
        norm_state = "interrupted"
    elif owner_state == "failed":
        norm_state = "failed"
    elif owner_state == "finished":
        if solve_status in {"stopped", "cancelled"}:
            norm_state = "stopped"
        elif solve_status in {"failed", "runtime_failed"}:
            norm_state = "failed"
        else:
            norm_state = "finished"
    else:
        norm_state = "unknown"

    started_at = solve.get("started_at") or entry.get("started_at")
    ended_at = None if is_running else (solve.get("finished_at") or entry.get("finished_at"))

    solver_settings = solve.get("solver")
    if isinstance(solver_settings, dict):
        inputs_status: EvidenceStatus = "available"
        inputs_note = None
        inputs = _scrub_value({
            "draft_revision": solve.get("draft_revision"),
            "iterations_observable": solve.get("iterations_observable"),
            "retry_of": solve.get("retry_of"),
            "solver": solver_settings,
        })
    else:
        inputs_status = "missing"
        inputs_note = "Impostazioni solver non registrate."
        inputs = _scrub_value({
            "draft_revision": solve.get("draft_revision"),
            "iterations_observable": solve.get("iterations_observable"),
            "retry_of": solve.get("retry_of"),
        })

    run_record: dict[str, Any] | None = None
    if not is_running and norm_state == "finished":
        try:
            run_record = draft.get_run(workspace_id, draft_id, run_id)
        except draft.DraftError:
            run_record = None

    outputs: dict[str, Any] = {}
    outputs_note: str | None = None
    validity_reasons: list[str] = []
    if is_running:
        outputs_status: EvidenceStatus = "missing"
        outputs_note = "Solve ancora in corso; nessun risultato finale."
        validity_status: Literal["valid", "limited", "invalid", "unavailable", "running"] = "running"
        validity_label = "In corso"
    elif norm_state != "finished":
        outputs_status = "missing"
        outputs_note = f"Nessun risultato valido: stato finale '{owner_state}'."
        validity_status = "unavailable"
        validity_label = _STATE_LABELS[norm_state]
    elif run_record is None:
        outputs_status = "missing"
        outputs_note = "Risultato del solve non registrato o non disponibile."
        validity_status = "unavailable"
        validity_label = "Risultato non registrato"
    else:
        raw_mixed = run_record.get("mixed_solve")
        mixed_solve: dict[str, Any] = raw_mixed if isinstance(raw_mixed, dict) else {}
        history = mixed_solve.get("history") if isinstance(mixed_solve.get("history"), list) else []
        final_res = history[-1].get("max_normalized_residual") if history and isinstance(history[-1], dict) else None
        converged = solve_status == "converged"
        outputs_status = "available"
        outputs = _scrub_value({
            "status": solve_status or run_record.get("status"),
            "method": mixed_solve.get("method"),
            "reason": mixed_solve.get("reason") or solve.get("reason"),
            "iterations": len(history) if history else None,
            "final_max_normalized_residual": final_res,
            "results_label": mixed_solve.get("results_label"),
            "streams_count": len(run_record.get("streams") or {}),
            "units_count": len(run_record.get("units") or {}),
        })
        if converged:
            validity_status = "valid"
            validity_label = "Convergente"
        else:
            validity_status = "limited"
            validity_label = f"Non convergente ({solve_status or 'stato limitato'})"
            if solve.get("reason"):
                validity_reasons.append(_scrub_text(solve.get("reason")))

    raw_err = solve.get("message") or solve.get("reason")
    error = _scrub_text(raw_err) if raw_err and norm_state in {"failed", "stopped", "interrupted"} else None
    explanation: str | None = None
    if norm_state == "interrupted":
        explanation = "Solve stazionario interrotto dal riavvio del backend; nessun risultato registrato."
    elif norm_state == "stopped":
        explanation = error or "Solve fermato prima della convergenza."
    elif norm_state == "failed":
        explanation = error or "Solve stazionario non riuscito."

    logs = SimulationReportLogs(status="missing", note="Nessuna iterazione registrata.")
    if include_detail:
        truncated = bool(solve.get("events_truncated"))
        total_events = solve.get("events") if isinstance(solve.get("events"), int) else None
        raw_events_val = solve.get("events")
        raw_events_list = solve.get("events_list")
        raw_events: list[Any] = (
            raw_events_val if isinstance(raw_events_val, list)
            else (raw_events_list if isinstance(raw_events_list, list) else [])
        )
        lines = [
            _scrub_text(
                f"iter={ev.get('iteration', '?')} max_res={ev.get('max_normalized_residual', 'n/d')}",
                limit=200,
            )
            for ev in raw_events[-25:]
            if isinstance(ev, dict)
        ]
        if truncated:
            logs = SimulationReportLogs(
                status="truncated",
                note="Log iterazioni troncato al limite massimo.",
                total_events=total_events if isinstance(total_events, int) else len(raw_events),
                truncated=True,
                tail_lines=lines,
            )
        elif lines or (isinstance(total_events, int) and total_events > 0):
            logs = SimulationReportLogs(
                status="available",
                note="Log iterazioni disponibile.",
                total_events=total_events if isinstance(total_events, int) else len(raw_events),
                truncated=False,
                tail_lines=lines,
            )
        else:
            logs = SimulationReportLogs(
                status="missing",
                note="Nessun evento di iterazione registrato.",
                total_events=0,
                truncated=False,
                tail_lines=[],
            )

    if is_running:
        summary_text = "Solve stazionario in corso."
    elif norm_state == "finished":
        summary_text = f"Completato ({solve_status or 'eseguito'})"
    else:
        summary_text = explanation or _STATE_LABELS[norm_state]

    return SimulationReportDetail(
        key=entry["key"],
        workspace_id=workspace_id,
        kind="process_steady",
        kind_label=_KIND_LABELS["process_steady"],
        run_id=run_id,
        owner_type="process_draft",
        owner_id=draft_id,
        owner_label=owner_label,
        state=norm_state,
        owner_state=owner_state,
        state_label=_STATE_LABELS[norm_state],
        is_running=is_running,
        is_terminal=not is_running and norm_state != "unknown",
        started_at=started_at,
        ended_at=ended_at,
        acknowledged=bool(ack_at),
        acknowledged_at=ack_at,
        summary=_scrub_text(summary_text, limit=200),
        links=links,
        inputs_status=inputs_status,
        inputs_note=inputs_note,
        inputs=inputs,
        outputs_status=outputs_status,
        outputs_note=outputs_note,
        outputs=outputs,
        validity_status=validity_status,
        validity_label=validity_label,
        validity_reasons=validity_reasons,
        error=error,
        explanation=explanation,
        logs=logs,
    )


def _assemble_generic_cfd(workspace_id: str, entry: dict[str, Any], *, include_detail: bool) -> SimulationReportDetail:
    run_id = str(entry["run_id"])
    component_id = str(entry["owner_id"])
    owner_label = str(entry.get("owner_label") or component_id)
    links = _cfd_links(component_id, run_id)
    ack_at = entry.get("acknowledged_at")

    try:
        record = case_runs.read_generic_flow_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as exc:
        return SimulationReportDetail(
            key=entry["key"],
            workspace_id=workspace_id,
            kind="cfd_generic_flow",
            kind_label=_KIND_LABELS["cfd_generic_flow"],
            run_id=run_id,
            owner_type="design_component",
            owner_id=component_id,
            owner_label=owner_label,
            state="unknown",
            owner_state="unreadable",
            state_label=_STATE_LABELS["unknown"],
            is_running=False,
            is_terminal=False,
            started_at=entry.get("started_at") or entry.get("queued_at"),
            ended_at=entry.get("finished_at"),
            acknowledged=bool(ack_at),
            acknowledged_at=ack_at,
            summary="Registro CFD flusso/calore mancante o illeggibile.",
            links=links,
            inputs_status="unreadable",
            inputs_note="Il registro della simulazione CFD non è leggibile.",
            outputs_status="unreadable",
            outputs_note="Nessun risultato leggibile.",
            validity_status="unavailable",
            validity_label="Non verificabile",
            error=_scrub_text(exc),
            logs=SimulationReportLogs(status="unreadable", note="Log non leggibile perché il record è assente."),
        )

    owner_state = str(record.get("state") or "unknown")
    is_running = owner_state in _CFD_ACTIVE
    norm_state: NormalizedState = (
        "running" if is_running else owner_state if owner_state in _CFD_TERMINAL else "unknown"  # type: ignore[assignment]
    )
    started_at = record.get("started_at") or record.get("queued_at") or entry.get("started_at")
    ended_at = None if is_running else (record.get("finished_at") or entry.get("finished_at"))

    settings = record.get("settings") if isinstance(record.get("settings"), dict) else {}
    values = settings.get("values") if isinstance(settings.get("values"), dict) else {}
    inputs = _scrub_value({
        "solver_mode": record.get("solver_mode"),
        "mesh_run_id": record.get("mesh_run_id"),
        "setup_digest": record.get("setup_digest"),
        "candidate_digest": record.get("candidate_digest"),
        "mesh_setup_digest": record.get("mesh_setup_digest"),
        "source": record.get("source"),
        **values,
    })
    inputs_status: EvidenceStatus = "available" if values else "missing"
    inputs_note = None if values else "Impostazioni CFD non registrate."

    observables = record.get("observables") if isinstance(record.get("observables"), dict) else {}
    outputs: dict[str, Any] = {}
    outputs_note: str | None = None
    if is_running:
        outputs_status: EvidenceStatus = "missing"
        outputs_note = "Esecuzione ancora in corso; nessun risultato finale."
    elif norm_state != "finished":
        outputs_status = "missing"
        outputs_note = f"Nessun risultato valido: stato finale '{owner_state}'."
    elif observables:
        outputs_status = "available"
        outputs = _scrub_value({
            **observables,
            "iterations": len(record.get("iterations") or []),
            "residual_converged": bool(record.get("residual_converged")),
            "solver_mode": record.get("solver_mode"),
            "tool_versions": record.get("tool_versions"),
        })
    else:
        outputs_status = "missing"
        obs_err = record.get("observable_errors") or []
        outputs_note = _scrub_text("; ".join(str(item) for item in obs_err)) or "Nessuna grandezza osservabile registrata."

    if is_running:
        validity_status: Literal["valid", "limited", "invalid", "unavailable", "running"] = "running"
        validity_label = "In corso"
    elif norm_state == "finished" and outputs_status == "available" and record.get("residual_converged"):
        validity_status = "limited"
        validity_label = "Evidenza CFD flusso/calore (non qualifica la pubblicazione)"
    elif norm_state == "finished":
        validity_status = "limited"
        validity_label = "Completato con limiti"
    else:
        validity_status = "unavailable"
        validity_label = _STATE_LABELS[norm_state]

    raw_err = record.get("message") or "; ".join(str(r) for r in (record.get("reasons") or ()))
    error = _scrub_text(raw_err) if raw_err and norm_state in {"failed", "stopped", "interrupted"} else None
    explanation: str | None = None
    if norm_state == "interrupted":
        explanation = "Il backend si è arrestato o riavviato durante l'esecuzione CFD; nessun risultato registrato."
    elif norm_state == "stopped":
        explanation = error or "Esecuzione fermata dall'utente prima del completamento."
    elif norm_state == "failed":
        explanation = error or "Esecuzione CFD non riuscita."

    logs = _read_cfd_logs(workspace_id, component_id, run_id, record) if include_detail else SimulationReportLogs(
        status="missing", note="Nessun evento registrato."
    )
    if is_running:
        summary_text = f"Simulazione CFD in corso ({owner_state})."
    elif norm_state == "finished":
        dp = outputs.get("pressure_drop_pa")
        summary_text = (
            f"Completato ({record.get('solver_mode')}) · Δp={dp} Pa"
            if outputs_status == "available" and dp is not None
            else f"Completato ({record.get('solver_mode')})"
        )
    else:
        summary_text = explanation or _STATE_LABELS[norm_state]

    return SimulationReportDetail(
        key=entry["key"],
        workspace_id=workspace_id,
        kind="cfd_generic_flow",
        kind_label=_KIND_LABELS["cfd_generic_flow"],
        run_id=run_id,
        owner_type="design_component",
        owner_id=component_id,
        owner_label=owner_label,
        state=norm_state,
        owner_state=owner_state,
        state_label=_STATE_LABELS[norm_state],
        is_running=is_running,
        is_terminal=not is_running and norm_state != "unknown",
        started_at=started_at,
        ended_at=ended_at,
        acknowledged=bool(ack_at),
        acknowledged_at=ack_at,
        summary=_scrub_text(summary_text, limit=200),
        links=links,
        inputs_status=inputs_status,
        inputs_note=inputs_note,
        inputs=inputs,
        outputs_status=outputs_status,
        outputs_note=outputs_note,
        outputs=outputs,
        validity_status=validity_status,
        validity_label=validity_label,
        validity_reasons=[_scrub_text(r) for r in (record.get("observable_errors") or ()) if _scrub_text(r)],
        error=error,
        explanation=explanation,
        logs=logs,
    )


def _assemble_dynamic(workspace_id: str, entry: dict[str, Any], *, include_detail: bool) -> SimulationReportDetail:
    job_id = str(entry["run_id"])
    draft_id = str(entry["owner_id"])
    owner_label = str(entry.get("owner_label") or draft_id)
    links = _dynamic_links(draft_id, job_id)
    ack_at = entry.get("acknowledged_at")

    try:
        record = dynamic_jobs.status(workspace_id, draft_id, job_id)
    except dynamic_jobs.DynamicJobError as exc:
        return SimulationReportDetail(
            key=entry["key"],
            workspace_id=workspace_id,
            kind="process_dynamic",
            kind_label=_KIND_LABELS["process_dynamic"],
            run_id=job_id,
            owner_type="process_draft",
            owner_id=draft_id,
            owner_label=owner_label,
            state="unknown",
            owner_state="unreadable",
            state_label=_STATE_LABELS["unknown"],
            is_running=False,
            is_terminal=False,
            started_at=entry.get("started_at") or entry.get("queued_at"),
            ended_at=entry.get("finished_at"),
            acknowledged=bool(ack_at),
            acknowledged_at=ack_at,
            summary="Record esecuzione dinamica mancante o illeggibile.",
            links=links,
            inputs_status="unreadable",
            inputs_note="Il record della simulazione dinamica non è leggibile.",
            outputs_status="unreadable",
            outputs_note="Nessun risultato leggibile.",
            validity_status="unavailable",
            validity_label="Non verificabile",
            error=_scrub_text(exc),
            logs=SimulationReportLogs(
                status="inapplicable",
                note="Le simulazioni dinamiche non producono un log testuale continuo.",
            ),
        )

    owner_state = str(record.get("status") or "unknown")
    raw_err_obj = record.get("error")
    err_obj: dict[str, Any] = raw_err_obj if isinstance(raw_err_obj, dict) else {}
    err_code = str(err_obj.get("code") or "")
    is_restart_interrupted = owner_state == "failed" and err_code == "JOB_INTERRUPTED_BY_RESTART"
    is_running = owner_state in _DYNAMIC_ACTIVE

    if is_running:
        norm_state: NormalizedState = "running"
    elif is_restart_interrupted:
        norm_state = "interrupted"
    elif owner_state == "succeeded":
        norm_state = "finished"
    elif owner_state == "cancelled":
        norm_state = "stopped"
    elif owner_state == "failed":
        norm_state = "failed"
    else:
        norm_state = "unknown"

    started_at = record.get("started_at") or record.get("created_at") or entry.get("started_at")
    ended_at = None if is_running else (record.get("finished_at") or entry.get("finished_at"))

    identity = record.get("identity") if isinstance(record.get("identity"), dict) else {}
    if identity:
        inputs_status: EvidenceStatus = "available"
        inputs_note = None
        inputs = _scrub_value({
            "scenario_id": record.get("scenario_id"),
            "draft_id": record.get("draft_id"),
            "draft_revision": identity.get("draft_revision"),
            "snapshot_digest": record.get("snapshot_digest") or identity.get("snapshot_digest"),
            "content_digest": identity.get("content_digest"),
            "current_with_draft": record.get("current"),
        })
    else:
        inputs_status = "missing"
        inputs_note = "Identità dello snapshot di ingresso non registrata."
        inputs = _scrub_value({"scenario_id": record.get("scenario_id"), "draft_id": record.get("draft_id")})

    outputs: dict[str, Any] = {}
    outputs_note: str | None = None
    validity_reasons: list[str] = []
    artifacts = record.get("artifacts") if isinstance(record.get("artifacts"), dict) else None

    if is_running:
        outputs_status: EvidenceStatus = "missing"
        outputs_note = "Simulazione dinamica ancora in corso; nessun risultato finale."
        validity_status: Literal["valid", "limited", "invalid", "unavailable", "running"] = "running"
        validity_label = "In corso"
    elif is_restart_interrupted:
        outputs_status = "missing"
        outputs_note = "Nessun risultato: esecuzione interrotta dal riavvio del backend."
        validity_status = "unavailable"
        validity_label = "Interrotto (riavvio backend)"
    elif artifacts is not None:
        try:
            manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)
            outputs_status = "available"
            outputs = _scrub_value({
                "rows": artifacts.get("rows"),
                "artifact_label": manifest.get("artifact_label"),
                "manifest": manifest,
                "current_with_draft": record.get("current"),
            })
            if norm_state == "finished":
                if record.get("current") is False:
                    validity_status = "limited"
                    validity_label = "Completato (bozza modificata dopo l'avvio)"
                    validity_reasons.append("La bozza Process è cambiata rispetto allo snapshot dell'esecuzione.")
                else:
                    validity_status = "valid"
                    validity_label = "Completato e verificato (SHA-256)"
            else:
                validity_status = "limited"
                validity_label = f"Artefatto diagnostico ({owner_state})"
        except dynamic_jobs.DynamicJobError as exc:
            outputs_status = "unreadable"
            outputs_note = f"Artefatto risultati non leggibile o non verificato ({exc.code})."
            validity_status = "invalid"
            validity_label = "Verifica artefatto fallita"
            validity_reasons.append(_scrub_text(exc))
    else:
        outputs_status = "missing"
        outputs_note = "Nessuna serie temporale o manifesto registrato."
        validity_status = "unavailable"
        validity_label = _STATE_LABELS[norm_state]

    raw_err_msg = err_obj.get("message")
    error_text = _scrub_text(f"{err_code}: {raw_err_msg}" if err_code and raw_err_msg else (raw_err_msg or err_code))
    error: str | None = error_text if error_text and norm_state != "finished" else None

    explanation: str | None = None
    if is_restart_interrupted:
        explanation = (
            "Esecuzione dinamica fallita per interruzione da riavvio del backend "
            "(JOB_INTERRUPTED_BY_RESTART); nessuna ripresa automatica e nessun risultato valido."
        )
    elif norm_state == "stopped":
        explanation = error or "Esecuzione dinamica annullata dall'utente."
    elif norm_state == "failed":
        explanation = error or "Esecuzione dinamica non riuscita."

    logs = SimulationReportLogs(
        status="inapplicable",
        note="Le simulazioni dinamiche non producono un log testuale continuo; consultare stato, errori e serie temporali.",
    )

    if is_running:
        pct = record.get("progress")
        pct_text = f" ({round(float(pct) * 100)}%)" if isinstance(pct, (int, float)) else ""
        summary_text = f"Simulazione dinamica in corso{pct_text}."
    elif is_restart_interrupted:
        summary_text = "Interrotto da riavvio backend (JOB_INTERRUPTED_BY_RESTART)."
    elif norm_state == "finished":
        rows_count = outputs.get("rows")
        summary_text = f"Completato · {rows_count} punti temporali" if rows_count is not None else "Completato"
    else:
        summary_text = explanation or _STATE_LABELS[norm_state]

    return SimulationReportDetail(
        key=entry["key"],
        workspace_id=workspace_id,
        kind="process_dynamic",
        kind_label=_KIND_LABELS["process_dynamic"],
        run_id=job_id,
        owner_type="process_draft",
        owner_id=draft_id,
        owner_label=owner_label,
        state=norm_state,
        owner_state=owner_state,
        state_label=_STATE_LABELS[norm_state],
        is_running=is_running,
        is_terminal=not is_running and norm_state != "unknown",
        started_at=started_at,
        ended_at=ended_at,
        acknowledged=bool(ack_at),
        acknowledged_at=ack_at,
        summary=_scrub_text(summary_text, limit=200),
        links=links,
        inputs_status=inputs_status,
        inputs_note=inputs_note,
        inputs=inputs,
        outputs_status=outputs_status,
        outputs_note=outputs_note,
        outputs=outputs,
        validity_status=validity_status,
        validity_label=validity_label,
        validity_reasons=validity_reasons,
        error=error,
        explanation=explanation,
        logs=logs,
    )


def _assemble_generic_cfd(workspace_id: str, entry: dict[str, Any], *, include_detail: bool) -> SimulationReportDetail:
    run_id = str(entry["run_id"])
    component_id = str(entry["owner_id"])
    owner_label = str(entry.get("owner_label") or component_id)
    links = _cfd_links(component_id, run_id)
    ack_at = entry.get("acknowledged_at")

    try:
        record = case_runs.read_generic_flow_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as exc:
        return SimulationReportDetail(
            key=entry["key"],
            workspace_id=workspace_id,
            kind="cfd_generic_flow",
            kind_label=_KIND_LABELS["cfd_generic_flow"],
            run_id=run_id,
            owner_type="design_component",
            owner_id=component_id,
            owner_label=owner_label,
            state="unknown",
            owner_state="unreadable",
            state_label=_STATE_LABELS["unknown"],
            is_running=False,
            is_terminal=False,
            started_at=entry.get("started_at") or entry.get("queued_at"),
            ended_at=entry.get("finished_at"),
            acknowledged=bool(ack_at),
            acknowledged_at=ack_at,
            summary="Registro CFD flusso/calore mancante o illeggibile.",
            links=links,
            inputs_status="unreadable",
            inputs_note="Il registro della simulazione CFD non è leggibile.",
            outputs_status="unreadable",
            outputs_note="Nessun risultato leggibile.",
            validity_status="unavailable",
            validity_label="Non verificabile",
            error=_scrub_text(exc),
            logs=SimulationReportLogs(status="unreadable", note="Log non leggibile perché il record è assente."),
        )

    owner_state = str(record.get("state") or "unknown")
    is_running = owner_state in _CFD_ACTIVE
    norm_state: NormalizedState = (
        "running" if is_running else owner_state if owner_state in _CFD_TERMINAL else "unknown"  # type: ignore[assignment]
    )
    started_at = record.get("started_at") or record.get("queued_at") or entry.get("started_at")
    ended_at = None if is_running else (record.get("finished_at") or entry.get("finished_at"))

    settings = record.get("settings") if isinstance(record.get("settings"), dict) else {}
    values = settings.get("values") if isinstance(settings.get("values"), dict) else {}
    inputs = _scrub_value({
        "solver_mode": record.get("solver_mode"),
        "mesh_run_id": record.get("mesh_run_id"),
        "setup_digest": record.get("setup_digest"),
        "candidate_digest": record.get("candidate_digest"),
        "mesh_setup_digest": record.get("mesh_setup_digest"),
        "source": record.get("source"),
        **values,
    })
    inputs_status: EvidenceStatus = "available" if values else "missing"
    inputs_note = None if values else "Impostazioni CFD non registrate."

    observables = record.get("observables") if isinstance(record.get("observables"), dict) else {}
    outputs: dict[str, Any] = {}
    outputs_note: str | None = None
    if is_running:
        outputs_status: EvidenceStatus = "missing"
        outputs_note = "Esecuzione ancora in corso; nessun risultato finale."
    elif norm_state != "finished":
        outputs_status = "missing"
        outputs_note = f"Nessun risultato valido: stato finale '{owner_state}'."
    elif observables:
        outputs_status = "available"
        outputs = _scrub_value({
            **observables,
            "iterations": len(record.get("iterations") or []),
            "residual_converged": bool(record.get("residual_converged")),
            "solver_mode": record.get("solver_mode"),
            "tool_versions": record.get("tool_versions"),
        })
    else:
        outputs_status = "missing"
        obs_err = record.get("observable_errors") or []
        outputs_note = _scrub_text("; ".join(str(item) for item in obs_err)) or "Nessuna grandezza osservabile registrata."

    if is_running:
        validity_status: Literal["valid", "limited", "invalid", "unavailable", "running"] = "running"
        validity_label = "In corso"
    elif norm_state == "finished" and outputs_status == "available" and record.get("residual_converged"):
        validity_status = "limited"
        validity_label = "Evidenza CFD flusso/calore (non qualifica la pubblicazione)"
    elif norm_state == "finished":
        validity_status = "limited"
        validity_label = "Completato con limiti"
    else:
        validity_status = "unavailable"
        validity_label = _STATE_LABELS[norm_state]

    raw_err = record.get("message") or "; ".join(str(r) for r in (record.get("reasons") or ()))
    error = _scrub_text(raw_err) if raw_err and norm_state in {"failed", "stopped", "interrupted"} else None
    explanation: str | None = None
    if norm_state == "interrupted":
        explanation = "Il backend si è arrestato o riavviato durante l'esecuzione CFD; nessun risultato registrato."
    elif norm_state == "stopped":
        explanation = error or "Esecuzione fermata dall'utente prima del completamento."
    elif norm_state == "failed":
        explanation = error or "Esecuzione CFD non riuscita."

    logs = _read_cfd_logs(workspace_id, component_id, run_id, record) if include_detail else SimulationReportLogs(
        status="missing", note="Nessun evento registrato."
    )
    if is_running:
        summary_text = f"Simulazione CFD in corso ({owner_state})."
    elif norm_state == "finished":
        dp = outputs.get("pressure_drop_pa")
        summary_text = (
            f"Completato ({record.get('solver_mode')}) · Δp={dp} Pa"
            if outputs_status == "available" and dp is not None
            else f"Completato ({record.get('solver_mode')})"
        )
    else:
        summary_text = explanation or _STATE_LABELS[norm_state]

    return SimulationReportDetail(
        key=entry["key"],
        workspace_id=workspace_id,
        kind="cfd_generic_flow",
        kind_label=_KIND_LABELS["cfd_generic_flow"],
        run_id=run_id,
        owner_type="design_component",
        owner_id=component_id,
        owner_label=owner_label,
        state=norm_state,
        owner_state=owner_state,
        state_label=_STATE_LABELS[norm_state],
        is_running=is_running,
        is_terminal=not is_running and norm_state != "unknown",
        started_at=started_at,
        ended_at=ended_at,
        acknowledged=bool(ack_at),
        acknowledged_at=ack_at,
        summary=_scrub_text(summary_text, limit=200),
        links=links,
        inputs_status=inputs_status,
        inputs_note=inputs_note,
        inputs=inputs,
        outputs_status=outputs_status,
        outputs_note=outputs_note,
        outputs=outputs,
        validity_status=validity_status,
        validity_label=validity_label,
        validity_reasons=[_scrub_text(r) for r in (record.get("observable_errors") or ()) if _scrub_text(r)],
        error=error,
        explanation=explanation,
        logs=logs,
    )


_COMPUTATION_SIGNALS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)mesh"), "problema di mesh"),
    (re.compile(r"(?i)time-?out|timed out|tempo scaduto|deadline"), "tempo scaduto"),
    (re.compile(r"(?i)converg|diverg|residu"), "mancata convergenza"),
    (re.compile(r"(?i)solver|runtime_failed"), "errore del solver"),
    (re.compile(r"(?i)internal|interno|exception|traceback"), "errore interno"),
)


def classify_cause(report: SimulationReportDetail) -> tuple[CauseClass, str]:
    """Deterministic cause class of a run, from fields the assembled report already holds."""
    state = report.state
    if state == "running":
        return "running", "Esecuzione in corso."
    if state == "interrupted":
        return "computation", "Interrotta dal riavvio del backend."
    # Only the owner's own error text: the explanation falls back to fixed copy ("fermato prima della
    # convergenza") that would turn a user stop into a non-convergence.
    detail_text = " ".join(str(v) for v in (report.error, report.outputs.get("reason")) if v)
    if state == "finished":
        outputs = report.outputs
        converged = (
            outputs.get("residual_converged") is True if report.kind in {"cfd_pipe", "cfd_generic_flow"}
            else outputs.get("status") == "converged" if report.kind == "process_steady"
            else True
        )
        if report.outputs_status == "available" and converged:
            return "result", "Ha prodotto un risultato."
        if report.outputs_status == "available":
            return "computation", "Terminata senza convergenza: risultato non utilizzabile."
        return "computation", "Terminata senza risultati utilizzabili."
    signal = next((label for pattern, label in _COMPUTATION_SIGNALS if pattern.search(detail_text)), None)
    if state == "stopped":
        if signal:
            return "computation", _scrub_text(f"Fermata dal sistema: {signal}.", limit=200)
        return "user_stopped", "Fermata dall'utente."
    if state == "failed" and signal:
        return "computation", _scrub_text(f"Non riuscita: {signal}.", limit=200)
    return "undetermined", "Causa non determinata."


def _assemble(workspace_id: str, entry: dict[str, Any], *, include_detail: bool) -> SimulationReportDetail:
    kind = entry.get("kind")
    if kind == "cfd_pipe":
        detail = _assemble_cfd(workspace_id, entry, include_detail=include_detail)
    elif kind == "cfd_generic_flow":
        detail = _assemble_generic_cfd(workspace_id, entry, include_detail=include_detail)
    elif kind == "process_steady":
        detail = _assemble_steady(workspace_id, entry, include_detail=include_detail)
    elif kind == "process_dynamic":
        detail = _assemble_dynamic(workspace_id, entry, include_detail=include_detail)
    else:
        raise SimulationReportError("report_not_found", "Simulation report was not found", 404)
    detail.cause_class, detail.cause_reason = classify_cause(detail)
    _update_terminal_index_state(workspace_id, entry, detail)
    return detail


def _to_summary(detail: SimulationReportDetail) -> SimulationReportSummary:
    return SimulationReportSummary(
        key=detail.key,
        workspace_id=detail.workspace_id,
        kind=detail.kind,
        kind_label=detail.kind_label,
        run_id=detail.run_id,
        owner_type=detail.owner_type,
        owner_id=detail.owner_id,
        owner_label=detail.owner_label,
        state=detail.state,
        owner_state=detail.owner_state,
        state_label=detail.state_label,
        is_running=detail.is_running,
        is_terminal=detail.is_terminal,
        started_at=detail.started_at,
        ended_at=detail.ended_at,
        acknowledged=detail.acknowledged,
        acknowledged_at=detail.acknowledged_at,
        summary=detail.summary,
        links=detail.links,
        cause_class=detail.cause_class,
        cause_reason=detail.cause_reason,
    )


def _sort_key(item: SimulationReportSummary) -> tuple[str, str]:
    return (item.started_at or item.ended_at or "", item.key)


def list_reports(
    workspace_id: str,
    *,
    limit: int = 20,
    offset: int = 0,
    kind: SimulationKind | None = None,
) -> SimulationReportListResponse:
    workspace_name = _resolve_workspace(workspace_id)
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    index = _sync_index(workspace_id)
    entries = [
        entry
        for entry in index["runs"].values()
        if isinstance(entry, dict) and (kind is None or entry.get("kind") == kind)
    ]

    summaries: list[SimulationReportSummary] = []
    notices: list[SimulationNoticeItem] = []
    for entry in entries:
        detail = _assemble(workspace_id, entry, include_detail=False)
        summary = _to_summary(detail)
        summaries.append(summary)
        if summary.is_terminal and not summary.acknowledged:
            notices.append(
                SimulationNoticeItem(
                    key=summary.key,
                    kind=summary.kind,
                    kind_label=summary.kind_label,
                    run_id=summary.run_id,
                    owner_id=summary.owner_id,
                    owner_label=summary.owner_label,
                    state=summary.state,
                    state_label=summary.state_label,
                    finished_at=summary.ended_at,
                    summary=summary.summary,
                )
            )

    summaries.sort(key=_sort_key, reverse=True)
    notices.sort(key=lambda n: (n.finished_at or "", n.key), reverse=True)
    page = summaries[offset : offset + limit]
    return SimulationReportListResponse(
        workspace_id=workspace_id,
        workspace_name=workspace_name,
        total=len(summaries),
        limit=limit,
        offset=offset,
        has_more=offset + len(page) < len(summaries),
        unacknowledged_count=len(notices),
        unacknowledged_notices=notices,
        items=page,
    )


def get_report(workspace_id: str, kind: SimulationKind, run_id: str) -> SimulationReportDetail:
    _resolve_workspace(workspace_id)
    _validate_id(run_id, "report_not_found", "Simulation report")
    index = _sync_index(workspace_id)
    key = _run_key(kind, run_id)
    entry = index["runs"].get(key)
    if not isinstance(entry, dict):
        raise SimulationReportError("report_not_found", "Simulation report was not found", 404)
    return _assemble(workspace_id, entry, include_detail=True)


def acknowledge_notices(workspace_id: str, keys: list[str] | None = None) -> SimulationAcknowledgeResponse:
    """Idempotently acknowledge terminal simulation notices without deleting any report."""
    _resolve_workspace(workspace_id)
    index = _sync_index(workspace_id)
    now = _now()
    key_set = set(keys) if keys is not None else None
    acked = 0
    remaining = 0

    with _lock:
        index = _load_index(workspace_id)
        runs: dict[str, Any] = index["runs"]
        dirty = False
        for key, entry in list(runs.items()):
            if not isinstance(entry, dict):
                continue
            detail = _assemble(workspace_id, entry, include_detail=False)
            if not detail.is_terminal:
                continue
            current = runs[key]
            if current.get("terminal_state") != detail.state:
                current["terminal_state"] = detail.state
                if not current.get("terminal_recorded_at"):
                    current["terminal_recorded_at"] = detail.ended_at or now
                dirty = True
            if detail.ended_at and current.get("finished_at") != detail.ended_at:
                current["finished_at"] = detail.ended_at
                dirty = True
            if detail.started_at and current.get("started_at") != detail.started_at:
                current["started_at"] = detail.started_at
                dirty = True
            if current.get("acknowledged_at"):
                continue
            if key_set is None or key in key_set:
                current["acknowledged_at"] = now
                acked += 1
                dirty = True
            else:
                remaining += 1
        if dirty:
            _atomic_write_json(_index_path(workspace_id), index)

    return SimulationAcknowledgeResponse(
        workspace_id=workspace_id,
        acknowledged_count=acked,
        acknowledged_at=now,
        unacknowledged_count=remaining,
    )
