"""The steps before and beside a generic CFD run, as the Design page already does them: the project's parts, the study
of one smooth tube, and the mesh of a filled body. Called by ``generic_cfd_tool``; every write goes through the owner the
page uses, so what the page refuses is refused here with the same words."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import time
from typing import Any

from pydantic import ValidationError

from app.core.paths import build_paths
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.contract import LAMINAR_RE_MAX, TURBULENT_RE_MIN, Fluid, PipeStudyContract
from app.modules.workspaces import design_components, design_mesh

READ_OPS = frozenset({"list_parts", "get_tube", "get_tube_run", "get_mesh", "get_mesh_run"})
ACT_OPS = frozenset({"set_tube_study", "start_tube_run", "stop_tube_run", "set_mesh", "start_mesh"})
MAX_WAIT_S = 60
_RUN_KEYS = ("run_id", "state", "regime", "started_at", "finished_at", "iterations", "residual_converged", "mesh_status",
             "mesh_reason", "solver_status", "solver_reason", "quality", "measurement", "stale", "stale_reasons",
             "error", "reason", "result", "retry_of")


# What can be said about a tube study, one flat field each, and where the contract keeps it.
STUDY_FIELDS: dict[str, tuple[str, str]] = {
    "mean_velocity_m_s": ("inlet", "mean_velocity_m_s"), "flow_rate_m3_s": ("inlet", "flow_rate_m3_s"),
    "turbulence_intensity": ("inlet", "turbulence_intensity"), "mixing_length_over_d": ("inlet", "mixing_length_over_d"),
    "fluid_name": ("fluid", "name"), "density_kg_m3": ("fluid", "density_kg_m3"),
    "dynamic_viscosity_pa_s": ("fluid", "dynamic_viscosity_pa_s"),
    "regime": ("", "regime"), "mesh_level": ("", "mesh_level"), "turbulence_model": ("", "turbulence_model"),
    "wall_treatment": ("", "wall_treatment"), "outlet_pressure_pa": ("", "outlet_pressure_pa"),
    "max_iterations": ("solver", "max_iterations"), "residual_target": ("solver", "residual_target"),
    "wall_time_limit_s": ("solver", "wall_time_limit_s"),
}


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


def run_owner(connection: sqlite3.Connection, workspace_id: str, project_id: str, version_id: str,
              run_id: Any) -> tuple[str, str] | None:
    """The part a run belongs to and its kind ("pipe", "mesh", ...), so that its number is enough to read it."""
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id.strip()):
        return None
    for row in connection.execute("SELECT id FROM design_components WHERE project_id = ? AND version_id = ?",
                                  (project_id, version_id)).fetchall():
        path = build_paths().workspaces_dir / workspace_id / "design_cfd_runs" / row["id"] / run_id.strip() / "run.json"
        if path.is_file():
            return row["id"], str(json.loads(path.read_text(encoding="utf-8")).get("kind", "pipe"))
    return None


def _run_read(record: dict[str, Any]) -> dict[str, Any]:
    return {key: record[key] for key in _RUN_KEYS if record.get(key) is not None}


def other_runs(ids: tuple[str, str, str]) -> dict[str, Any]:
    """The runs of the other two kinds, so that an empty list never hides a finished one."""
    kinds = {"tube_runs": design_components.list_component_cfd_runs(*ids), "mesh_runs": design_mesh.list_component_mesh_runs(*ids)}
    return {name: [{key: item.get(key) for key in ("run_id", "state", "regime", "started_at") if item.get(key)} for item in runs[:8]]
            for name, runs in kinds.items() if runs}


def _check_wait(seconds: Any) -> None:
    if seconds is not None and (isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds < 0):
        raise StepRefused("wait_seconds is a number of seconds")


def _wait(read: Any, seconds: Any) -> dict[str, Any]:
    """Read a run again until it ends or the wait is over, so that one question is enough."""
    _check_wait(seconds)
    until = time.monotonic() + min(float(seconds or 0), MAX_WAIT_S)
    record = read()
    while record.get("state") in case_runs.ACTIVE_STATES and time.monotonic() < until:
        time.sleep(1)
        record = read()
    return {**_run_read(record), **({"still_running": True} if record.get("state") in case_runs.ACTIVE_STATES else {})}


def _solver(ids: tuple[str, str, str]) -> str:
    """Whether a run can start on this computer, so that nobody has to guess it."""
    tools = design_components.component_cfd_toolchain(*ids)
    return "ready" if tools.binary_verified else "not ready: " + ", ".join(
        f"{tool.tool_id} {tool.reason}" for tool in tools.tools if not tool.binary_verified)


def read_step(op: str, args: dict[str, Any], project_id: str, version_id: str, component_id: str) -> dict[str, Any]:
    ids = (project_id, version_id, component_id)
    if op == "get_tube":
        return {"tube": design_components.component_fluid_domain(*ids).model_dump(mode="json"), "solver": _solver(ids),
                "mesh_levels": "whole numbers from -2, coarse and done in seconds, to 4, the finest; 1 is usual",
                "studies": [item.model_dump(mode="json") for item in design_components.list_component_study_templates(*ids)],
                "runs": [_run_read(item) for item in design_components.list_component_cfd_runs(*ids)][:8]}
    if op == "get_mesh":
        return {"faces": design_mesh.component_mesh_faces(*ids), "schema": design_mesh.component_mesh_schema(*ids),
                "setup": design_mesh.get_component_mesh_setup(*ids),
                "runs": [_run_read(item) for item in design_mesh.list_component_mesh_runs(*ids)][:8]}
    run_id = args.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise StepRefused("run_id is needed: it is in the answer that started the run and in the list of runs")
    read = design_components.get_component_cfd_run if op == "get_tube_run" else design_mesh.get_component_mesh_run
    return {"run": _wait(lambda: read(*ids, run_id.strip()), args.get("wait_seconds"))}


def _regime(said: dict[str, dict[str, Any]], saved: dict[str, Any], diameter: float) -> str:
    """The regime the flow really has; between the two nobody knows, so the user chooses."""
    inlet = said["inlet"] or saved.get("inlet") or {}
    fluid = {**Fluid().model_dump(), **(saved.get("fluid") or {}), **said["fluid"]}
    try:
        flow = inlet.get("flow_rate_m3_s")
        speed = float(inlet["mean_velocity_m_s"]) if flow is None else float(flow) / (math.pi * diameter**2 / 4)
        reynolds = float(fluid["density_kg_m3"]) * speed * diameter / float(fluid["dynamic_viscosity_pa_s"])
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        raise StepRefused("say how fast the fluid enters: mean_velocity_m_s or flow_rate_m3_s") from None
    if reynolds <= LAMINAR_RE_MAX:
        return "laminar"
    if reynolds >= TURBULENT_RE_MIN:
        return "turbulent_rans"
    raise StepRefused(f"Reynolds is {reynolds:.0f}, between laminar and turbulent: change the flow, or say the regime")


def _set_tube_study(study: Any, ids: tuple[str, str, str], revision: int, actor: str) -> dict[str, Any]:
    fields = ", ".join(STUDY_FIELDS)
    if not isinstance(study, dict) or not study:
        raise StepRefused(f"study is an object with the fields to set: {fields}")
    unknown = sorted(set(study) - set(STUDY_FIELDS))
    if unknown:
        raise StepRefused(f"study has no {', '.join(unknown[:5])}; the tube's diameter and length come from the part. Its fields: {fields}")
    domain = design_components.component_fluid_domain(*ids)
    studies = design_components.list_component_study_templates(*ids)
    said: dict[str, dict[str, Any]] = {"inlet": {}, "fluid": {}, "solver": {}, "": {}}
    for key, value in study.items():
        group, name = STUDY_FIELDS[key]
        said[group][name] = value
    latest = max(studies, key=lambda item: item.updated_at, default=None)
    regime = said[""].get("regime") or _regime(said, dict(latest.contract) if latest else {}, domain.inner_diameter_m)
    before = next((item.contract for item in studies if item.regime == regime), None)
    # What is not named keeps the value of the study already saved; a new one starts from the usual choices.
    base: dict[str, Any] = dict(before) if before else {
        "wall_treatment": "resolved" if regime == "laminar" else "low_re_resolved",
        **({} if regime == "laminar" else {"turbulence_model": "kOmegaSST"})}
    old = dict(base.get("inlet") or {})
    if {"mean_velocity_m_s", "flow_rate_m3_s"} & set(said["inlet"]):
        old = {key: value for key, value in old.items() if key not in {"mean_velocity_m_s", "flow_rate_m3_s"}}
    merged = {**base, **said[""], "regime": regime, "domain": domain.model_dump(mode="json"), "inlet": {**old, **said["inlet"]},
              **{part: {**(base.get(part) or {}), **said[part]} for part in ("fluid", "solver") if base.get(part) or said[part]}}
    try:
        contract = PipeStudyContract.model_validate(merged)
    except ValidationError as error:
        raise StepRefused("; ".join((".".join(map(str, item["loc"])) + ": " if item["loc"] else "")
                                    + str(item["msg"]).removeprefix("Value error, ") for item in error.errors()[:4])) from error
    saved = design_components.record_study_template(*ids, contract, expected_revision=revision,
                                                    expected_active_version_id=ids[1], actor=actor)
    return {"study": saved.model_dump(mode="json"), "reynolds": round(contract.reynolds), "solver": _solver(ids),
            "previous": {key: value for key, value in before.items() if key != "domain"} if before else None}


def act_step(op: str, args: dict[str, Any], project_id: str, version_id: str, component_id: str, revision: int,
             actor: str) -> dict[str, Any]:
    ids = (project_id, version_id, component_id)
    study = {**(args.get("settings") or {}), **(args.get("study") or {})}
    if op == "set_tube_study":
        return _set_tube_study(study, ids, revision, actor)
    if op == "start_tube_run":
        studies = design_components.list_component_study_templates(*ids)
        latest = max(studies, key=lambda item: item.updated_at, default=None)
        regime = args.get("regime") or (latest.regime if latest else None)
        done: dict[str, Any] = {}
        if regime is None and not study:
            raise StepRefused("no study is saved for this tube: set_tube_study first")
        if study:
            done = _set_tube_study(study, ids, revision, actor)
            regime = done["study"]["regime"]
        if regime not in {"laminar", "turbulent_rans"}:
            raise StepRefused("regime is 'laminar' or 'turbulent_rans', the one of the saved study")
        processors = args.get("processors", 4 if regime == "turbulent_rans" else 1)
        if isinstance(processors, bool) or not isinstance(processors, int) or not 1 <= processors <= case_runs.MAX_PROCESSORS:
            raise StepRefused(f"processors is a whole number from 1 to {case_runs.MAX_PROCESSORS}")
        wait = args.get("wait_seconds", MAX_WAIT_S)
        _check_wait(wait)
        started = design_components.start_component_cfd_run(
            *ids, design_components.CfdRunStart.model_validate({"regime": regime, "processors": processors}))
        return {**done, "run": _wait(lambda: design_components.get_component_cfd_run(*ids, started["run_id"]), wait)}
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
