"""The steps before and beside a generic CFD run, as the Design page already does them: the project's parts, the study
of one smooth tube, and the mesh of a filled body. Called by ``generic_cfd_tool``; every write goes through the owner the
page uses, so what the page refuses is refused here with the same words."""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from pydantic import ValidationError

from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.contract import PipeStudyContract
from app.modules.workspaces import design_components, design_mesh

READ_OPS = frozenset({"list_parts", "get_tube", "get_tube_run", "get_mesh", "get_mesh_run"})
ACT_OPS = frozenset({"set_tube_study", "start_tube_run", "stop_tube_run", "set_mesh", "start_mesh"})
MAX_WAIT_S = 60
_RUN_KEYS = ("run_id", "state", "regime", "started_at", "finished_at", "iterations", "residual_converged", "mesh_status",
             "mesh_reason", "solver_status", "solver_reason", "quality", "measurement", "stale", "stale_reasons",
             "error", "reason", "result", "retry_of")


class StepRefused(ValueError):
    """What is missing or wrong, in words the model can act on."""


def list_parts(connection: sqlite3.Connection, workspace_id: str, project_id: str, version_id: str) -> dict[str, Any]:
    """Every part of the open version and which kind of flow simulation its geometry allows."""
    parts = []
    for row in connection.execute("SELECT id, name FROM design_components WHERE project_id = ? AND version_id = ? "
                                  "ORDER BY created_at, id", (project_id, version_id)).fetchall():
        domain, why = design_components._current_fluid_domain(connection, workspace_id, row["id"])
        parts.append({"component_id": row["id"], "name": row["name"], **(
            {"kind": "smooth tube: use the tube study", "inner_diameter_m": domain.inner_diameter_m, "length_m": domain.length_m}
            if domain else {"kind": "not one smooth tube: a filled body can be meshed, then simulated", "why": why})})
    return {"parts": parts}


def _run_read(record: dict[str, Any]) -> dict[str, Any]:
    return {key: record[key] for key in _RUN_KEYS if record.get(key) is not None}


def _wait(read: Any, seconds: Any) -> dict[str, Any]:
    """Read a run again until it ends or the wait is over, so that one question is enough."""
    if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 0 <= seconds <= MAX_WAIT_S):
        raise StepRefused(f"wait_seconds is a number from 0 to {MAX_WAIT_S}")
    until = time.monotonic() + float(seconds or 0)
    record = read()
    while record.get("state") in case_runs.ACTIVE_STATES and time.monotonic() < until:
        time.sleep(1)
        record = read()
    return {**_run_read(record), **({"still_running": True} if record.get("state") in case_runs.ACTIVE_STATES else {})}


def read_step(op: str, args: dict[str, Any], project_id: str, version_id: str, component_id: str) -> dict[str, Any]:
    ids = (project_id, version_id, component_id)
    if op == "get_tube":
        schema = PipeStudyContract.model_json_schema()
        schema.get("properties", {}).pop("domain", None)
        return {"tube": design_components.component_fluid_domain(*ids).model_dump(mode="json"),
                "studies": [item.model_dump(mode="json") for item in design_components.list_component_study_templates(*ids)],
                "runs": [_run_read(item) for item in design_components.list_component_cfd_runs(*ids)][:8],
                "study_schema": schema}
    if op == "get_mesh":
        return {"faces": design_mesh.component_mesh_faces(*ids), "schema": design_mesh.component_mesh_schema(*ids),
                "setup": design_mesh.get_component_mesh_setup(*ids),
                "runs": [_run_read(item) for item in design_mesh.list_component_mesh_runs(*ids)][:8]}
    run_id = args.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise StepRefused("run_id is needed: it is in the answer that started the run and in the list of runs")
    read = design_components.get_component_cfd_run if op == "get_tube_run" else design_mesh.get_component_mesh_run
    return {"run": _wait(lambda: read(*ids, run_id.strip()), args.get("wait_seconds"))}


def _set_tube_study(study: Any, ids: tuple[str, str, str], revision: int, actor: str) -> dict[str, Any]:
    if not isinstance(study, dict) or study.get("regime") not in {"laminar", "turbulent_rans"}:
        raise StepRefused("study needs regime 'laminar' or 'turbulent_rans' and the inlet; read get_tube for every field")
    if "domain" in study:
        raise StepRefused("leave domain out: the tube comes from the part's own geometry")
    regime = study["regime"]
    before = next((item.contract for item in design_components.list_component_study_templates(*ids)
                   if item.regime == regime), None)
    # What is not named keeps the value of the study already saved; a new one starts from the usual choices.
    base: dict[str, Any] = dict(before) if before else {
        "wall_treatment": "resolved" if regime == "laminar" else "low_re_resolved",
        **({} if regime == "laminar" else {"turbulence_model": "kOmegaSST"})}
    merged = {**base, **study, "domain": design_components.component_fluid_domain(*ids).model_dump(mode="json")}
    for part in ("fluid", "solver"):
        if isinstance(study.get(part), dict):
            merged[part] = {**(base.get(part) or {}), **study[part]}
    if isinstance(study.get("inlet"), dict):
        old = dict(base.get("inlet") or {})
        if {"mean_velocity_m_s", "flow_rate_m3_s"} & set(study["inlet"]):
            old = {key: value for key, value in old.items() if key not in {"mean_velocity_m_s", "flow_rate_m3_s"}}
        merged["inlet"] = {**old, **study["inlet"]}
    try:
        contract = PipeStudyContract.model_validate(merged)
    except ValidationError as error:
        raise StepRefused("; ".join((".".join(map(str, item["loc"])) + ": " if item["loc"] else "")
                                    + str(item["msg"]).removeprefix("Value error, ") for item in error.errors()[:4])) from error
    saved = design_components.record_study_template(*ids, contract, expected_revision=revision,
                                                    expected_active_version_id=ids[1], actor=actor)
    return {"study": saved.model_dump(mode="json"), "reynolds": round(contract.reynolds),
            "previous": {key: value for key, value in before.items() if key != "domain"} if before else None}


def act_step(op: str, args: dict[str, Any], project_id: str, version_id: str, component_id: str, revision: int,
             actor: str) -> dict[str, Any]:
    ids = (project_id, version_id, component_id)
    if op == "set_tube_study":
        return _set_tube_study(args.get("study"), ids, revision, actor)
    if op == "start_tube_run":
        regime = args.get("regime")
        if regime not in {"laminar", "turbulent_rans"}:
            raise StepRefused("regime is 'laminar' or 'turbulent_rans', the one of the saved study")
        processors = args.get("processors", 4 if regime == "turbulent_rans" else 1)
        if isinstance(processors, bool) or not isinstance(processors, int) or not 1 <= processors <= case_runs.MAX_PROCESSORS:
            raise StepRefused(f"processors is a whole number from 1 to {case_runs.MAX_PROCESSORS}")
        return {"run": _run_read(design_components.start_component_cfd_run(
            *ids, design_components.CfdRunStart(regime=regime, processors=processors)))}
    if op == "stop_tube_run":
        run_id = args.get("run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise StepRefused("run_id is needed to stop a run")
        return {"run": _run_read(design_components.stop_component_cfd_run(*ids, run_id.strip()))}
    if op == "start_mesh":
        return {"run": _run_read(design_mesh.start_component_mesh_run(*ids))}
    mesh = args.get("mesh")
    if not isinstance(mesh, dict) or not set(mesh) <= {"mapping", "settings", "limits", "bands", "point"}:
        raise StepRefused("mesh takes mapping (from get_mesh faces), settings, limits, bands and point")
    saved = design_mesh.get_component_mesh_setup(*ids)
    mapping = mesh.get("mapping") or (saved or {}).get("mapping")
    if not isinstance(mapping, dict):
        raise StepRefused("mapping is needed the first time: say which faces are inlet, outlet and wall")
    sourced = {}
    for part in ("settings", "limits", "bands"):
        given = mesh.get(part) or {}
        if not isinstance(given, dict):
            raise StepRefused(f"{part} is an object of values by name")
        old = (saved or {}).get(part) or {}
        sourced[part] = {"values": {**(old.get("values") or {}), **given},
                         "sources": {**{key: value for key, value in (old.get("sources") or {}).items()
                                        if key in (old.get("values") or {})}, **dict.fromkeys(given, "chat")}}
    location = {"point": mesh["point"], "source": "chat"} if mesh.get("point") else (
        saved["location"] if saved and (saved.get("location") or {}).get("point") else {})
    try:
        payload = design_mesh.MeshSetupSet.model_validate({
            "mapping": {**mapping, "candidate_digest": mapping.get("candidate_digest")
                        or design_mesh.component_mesh_faces(*ids)["candidate_digest"]},
            **sourced, "location": location, "expected_revision": revision, "expected_active_version_id": version_id})
    except ValidationError as error:
        raise StepRefused("; ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors()[:4])) from error
    return {"mesh": design_mesh.record_mesh_setup(*ids, payload, actor=actor)}
