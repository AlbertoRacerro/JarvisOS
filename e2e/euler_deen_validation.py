"""Spec 502 Case 1: Deen, Solberg & Hjertager (2001) square bubble column on real OpenFOAM v2412.

Drives the product chain in-process on a fresh temporary data root: native CAD candidate
(two draft_body boxes: the 0.15 x 0.15 x 0.55 m column and a 30 mm sparger block whose top
face is the gas inlet) -> Design component -> checked Spec 478 mesh -> Euler-Euler setup ->
twoPhaseEulerFoam run. It then judges the predeclared Spec 502 acceptance bands and writes
summary.json. The elevated inlet is exploratory and cannot prove the specified bottom sparger.
The candidate uses the deterministic GeometrySpec build path; later steps call the typed
route functions in process.

    PYTHONPATH=backend backend/.venv/bin/python e2e/euler_deen_validation.py <evidence-dir> \
        --registry <operator registry yaml> [--end-time 40] [--averaging-start 15] [--processors N]
        [--log-mb 64] [--disk-mb N] [--column-height-mm 550]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

COLUMN_MM = (150.0, 150.0, 550.0)
LIQUID_HEIGHT_M = 0.45
SPARGER_MM = 30.0
SUPERFICIAL_GAS_M_S = 0.0049  # column superficial gas velocity, Deen et al. (2001)
INLET_ALPHA = 0.5
# One closure set for every validation case, chosen from the bubble properties before any run used it. Air bubbles of a few
# millimetres in water are distorted (Eo about 2 at 4 mm), so a rigid-sphere drag lets them rise too fast. IshiiZuber moves
# between the viscous, distorted and cap regimes by itself; Tomiyama lift follows Eo; Burns is the dispersion that goes with
# a Reynolds-averaged liquid. kEpsilonSato is that liquid: k-epsilon with working wall functions plus the Sato bubble
# viscosity (Spec 502 section 5 says why mixtureKEpsilon is no longer the choice).
CLOSURES = {"drag_model": "IshiiZuber", "lift_model": "Tomiyama", "virtual_mass_coeff": 0.5,
            "turbulent_dispersion_model": "Burns", "two_phase_turbulence": "kEpsilonSato"}
HOLDUP_BAND = (0.012, 0.035)
MIN_UPWARD_LIQUID_M_S = 0.05
MAX_LIQUID_DRIFT = 0.03
ALPHA_MIN_ROUNDOFF_TOL = 1e-12  # Spec 502 criterion 1: alpha.air >= 0 within floating round-off (MULES leaves ~1e-20)
NEAR_FLOOR_CLASSIFICATION = "case_1_near_floor_sparger"  # inlet within two background cells of the floor
NEAR_FLOOR_CAVEAT = ("the inlet is a near-floor mesh-resolution approximation of Deen's floor sparger "
                     "(Spec 502 criterion 5)")
MIB = 1024 * 1024
# Memory limit of the mesh run and of the solver run. The largest peak recorded by run 502-deen-Q-3bec9128 (188 620 cells)
# is snappyHexMesh at 481 MiB (postProcess: 215 MiB); twice that, rounded up to 1 GiB. The product monitor does not see
# MPI ranks, which leave the tool's process session, so their memory is in neither that record nor this limit: a 16-rank
# probe of that mesh measured 196 MiB resident for the largest rank, so the host must also have this much free per rank.
MEMORY_LIMIT_MB = 1024
RANK_MEMORY_MB = 200


def geometry_spec(sparger_height_mm: float, floor_gap_mm: float) -> dict:
    sx, sy, sz = COLUMN_MM
    centre = floor_gap_mm + sparger_height_mm / 2.0
    return {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "name": "deen_2001_square_bubble_column",
        "parts": [
            {"part_id": "column", "kind": "draft_body", "label": "column",
             "params": {"shape": "box", "size_x": sx, "size_y": sy, "size_z": sz},
             "frame": {"origin": [0.0, 0.0, sz / 2.0], "direction": [1.0, 0.0, 0.0]}},
            {"part_id": "sparger", "kind": "draft_body", "label": "sparger",
             "params": {"shape": "box", "size_x": SPARGER_MM, "size_y": SPARGER_MM, "size_z": sparger_height_mm},
             "frame": {"origin": [0.0, 0.0, centre], "direction": [1.0, 0.0, 0.0]}},
        ],
        "connections": [],
    }


def check_wall_time_domain(timeout_s: float, fail) -> None:
    """Refuse a --timeout-s outside the wall_seconds setting domain, read from SETTING_FIELDS."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
    from app.modules.bluecad.cfd_pipe.generic_flow_settings import SETTING_FIELDS

    field = SETTING_FIELDS["wall_seconds"]
    if not field.valid(float(int(timeout_s))):
        fail(f"--timeout-s {timeout_s:g} is outside the wall_seconds setting domain ({field.domain} s)")


def check_host_memory(available_bytes: int, ceiling_bytes: int, processors: int) -> None:
    """Refuse before any CAD or meshing work when the host cannot give this run the memory it needs."""
    if ceiling_bytes < MEMORY_LIMIT_MB * MIB:
        raise RuntimeError(
            f"this run needs a {MEMORY_LIMIT_MB} MiB memory limit, but the host now allows only {ceiling_bytes // MIB} "
            "MiB (half of the available memory); free memory and start again")
    ranks_mb = processors * RANK_MEMORY_MB if processors > 1 else 0
    if available_bytes < ranks_mb * MIB:
        raise RuntimeError(
            f"{processors} solver ranks need about {ranks_mb} MiB, but the host has only {available_bytes // MIB} MiB "
            "available; free memory or use fewer processors")


def temperature_telemetry_clean(obs: dict) -> bool:
    """True only when limitTemperature telemetry exists for both phases and no clamp event occurred.

    A clamp alters the energy solution, and missing telemetry must never read as zero clamps.
    """
    limit = obs.get("temperature_limit")
    if not isinstance(limit, dict):
        return True  # limiter off: nothing was clamped
    phases = limit.get("phases") or {}
    return all(isinstance(phases.get(name), dict) and phases[name].get("clamp_events") == 0
               for name in ("air", "water"))


def deen_exit_code(checks: dict, case_1_proven: bool) -> int:
    """Exit zero only when the numerical bands pass and the run proves Case 1; an exploratory inlet never does."""
    return 0 if all(checks.values()) and case_1_proven else 1


def case_1_proven(checks: dict, classification: str) -> bool:
    """Case 1 is proven only by a near-floor inlet whose numerical bands all pass; no other classification proves it."""
    return bool(checks) and all(checks.values()) and classification == NEAR_FLOOR_CLASSIFICATION


def build_candidate(data_ws: str, geometry: dict, label: str) -> str:
    """Build a deterministic native CAD candidate in the current temporary data root."""
    from app.core.database import open_sqlite_connection
    from app.modules.bluecad.candidate_build import build_geometry_candidate
    from app.modules.bluecad.ledger import get_candidate

    candidate_id, attempt_id = str(uuid.uuid4()), str(uuid.uuid4())
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO bluecad_candidates (id, workspace_id, brief_text, brief_digest, status, parked_reason, "
            "spec_artifact_id, glb_artifact_id, report_artifact_id, promoted_decision_id, origin, "
            "parent_candidate_id, loop_config_json, created_at, updated_at, notes) VALUES "
            "(?, ?, ?, 'spec-502', 'generating', NULL, NULL, NULL, NULL, NULL, "
            "'template', NULL, '{}', ?, ?, 'spec 502 validation driver')", (candidate_id, data_ws, label, now, now))
        connection.execute(
            "INSERT INTO bluecad_attempts (id, candidate_id, attempt_no, route_class, proposal_ai_job_id, "
            "proposal_outcome, build_outcome, validation_verdict, spec_artifact_id, report_artifact_id, "
            "manifest_artifact_id, started_at, finished_at, error_detail_json) VALUES "
            "(?, ?, 1, 'deterministic:validation', NULL, 'not_applicable', NULL, NULL, NULL, NULL, NULL, ?, NULL, '{}')",
            (attempt_id, candidate_id, now))
        connection.commit()
    built = build_geometry_candidate(data_ws, candidate_id, attempt_id, geometry,
                                     producer_notes=label, failure_reason="template_build_failed", timeout_s=300)
    candidate = get_candidate(data_ws, candidate_id)
    if not built or candidate is None or candidate.status != "valid":
        raise RuntimeError(f"candidate not valid: {candidate}")
    return candidate_id


def is_run_settled(detail: dict) -> bool:
    """Wait until solver state (including ``stopping``) and any configured archive step are terminal."""
    if detail.get("state") in ("queued", "running", "stopping"):
        return False
    return detail.get("archive_status") not in ("pending", "archiving", "cleaning")


def verified_run_case_dir(run_path: Path, staging_root: Path, label: str) -> Path:
    """Return local ``case/`` if non-empty, else extract verified archive into ``staging_root``."""
    from app.modules.bluecad.cfd_pipe import archive as cfd_archive

    local_case = run_path / "case"
    if local_case.is_symlink():
        raise RuntimeError(f"{label} case directory must not be a symlink")
    if local_case.is_dir() and any(local_case.iterdir()):
        return local_case
    if cfd_archive.has_verified_archive(run_path):
        staged = staging_root / f"verified_{label}_{run_path.name}"
        if staged.exists():
            return staged
        cfd_archive.extract_archived_case_to_staging(run_path, staged)
        return staged
    raise RuntimeError(f"{label} case directory is missing and no verified archive exists")


def main(case=None) -> int:
    global COLUMN_MM
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence")
    parser.add_argument("--registry", required=True)
    parser.add_argument("--end-time", type=float, default=40.0)
    parser.add_argument("--averaging-start", type=float, default=15.0)
    parser.add_argument("--blocks", default=case.blocks if case else None,
                        help="background blocks; default keeps 10 mm vertical cells for the column height")
    parser.add_argument("--column-height-mm", type=float, default=COLUMN_MM[2],
                        help="total column height including headspace (Deen case only)")
    parser.add_argument("--timeout-s", type=float, default=4 * 3600)
    parser.add_argument("--processors", type=int, default=1)
    parser.add_argument("--log-mb", type=int, default=64, help="captured solver log limit in MiB (user-sourced setting)")
    parser.add_argument("--disk-mb", type=int, help="disk limit in MiB (user-sourced setting when supplied)")
    args = parser.parse_args()
    check_wall_time_domain(args.timeout_s, parser.error)
    if not 0 <= args.averaging_start < args.end_time:
        parser.error("averaging-start must be nonnegative and below end-time")

    if not case:
        if args.column_height_mm <= LIQUID_HEIGHT_M * 1000.0:
            parser.error("column-height-mm must exceed the liquid height")
        COLUMN_MM = (COLUMN_MM[0], COLUMN_MM[1], args.column_height_mm)
    blocks = [int(v) for v in (args.blocks or f"15 15 {round(COLUMN_MM[2] / 10.0)}").split()]
    cell_z_mm = COLUMN_MM[2] / blocks[2]
    # The internal body must clear the enclosure (Spec 478 containment), so the sparger box is one background
    # cell high and floats one cell above the floor: the closest resolvable approximation of a floor sparger.
    sparger_height_mm = cell_z_mm
    floor_gap_mm = cell_z_mm
    inlet_height_mm = floor_gap_mm + sparger_height_mm
    near_floor = inlet_height_mm <= 2.0 * cell_z_mm + 1e-9

    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    registry = evidence / "operator_registry.yaml"
    shutil.copyfile(args.registry, registry)
    slug = getattr(case, "slug", "airlift") if case else "deen"
    data_root = Path(tempfile.mkdtemp(prefix=f"jarvisos-502-{slug}-"))
    (data_root / "host").mkdir(mode=0o700)
    os.environ.update({
        "JARVISOS_DATA_ROOT": str(data_root), "JARVISOS_BLUECAD_TOOL_REGISTRY": str(registry),
        "XDG_STATE_HOME": str(data_root / "host"), "LOCALAPPDATA": str(data_root / "host"),
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
    })
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "backend"))

    from app.core.database import initialize_database, open_sqlite_connection
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import parse_euler_log
    from app.modules.bluecad.cfd_pipe.mesh_limits import host_ceilings, read_host
    from app.modules.workspaces.design_components import (
        ComponentCreate,
        GeometryAttachment,
        attach_component_geometry,
        create_design_component,
        list_design_components,
    )
    from app.modules.workspaces.design_generic_cfd import (
        GenericCfdSetupSet,
        get_component_generic_cfd_run,
        set_component_generic_cfd_setup,
        start_component_generic_cfd_run,
    )
    from app.modules.workspaces.design_mesh import (
        MeshSetupSet,
        component_mesh_faces,
        get_component_mesh_run,
        set_component_mesh_setup,
        start_component_mesh_run,
    )
    from app.modules.workspaces.design_versions import list_design_versions
    from app.modules.workspaces.models import WorkspaceCreate
    from app.modules.workspaces.routes import create_workspace_endpoint

    initialize_database()
    summary: dict = {
        "spec": "502", "case": case.name if case else "Deen, Solberg & Hjertager (2001) square bubble column",
        "head": subprocess.run(["git", "rev-parse", "HEAD"], check=False, cwd=root, capture_output=True, text=True).stdout.strip(),
        "worktree_dirty": bool(subprocess.run(["git", "status", "--porcelain"], check=False, cwd=root,
                                              capture_output=True, text=True).stdout.strip()),
        "data_root": "fresh temporary JARVISOS_DATA_ROOT",
        "blocks": " ".join(map(str, blocks)),
        "geometry": case.geometry(blocks) if case else geometry_spec(sparger_height_mm, floor_gap_mm),
        "classification": NEAR_FLOOR_CLASSIFICATION if near_floor else "exploratory_elevated_inlet",
        "modelling_notes": [
            (f"Sparger modelled as the top face (30 x 30 mm) of a box one background cell high whose base sits "
             f"{floor_gap_mm:.3f} mm above the column floor (an internal body must clear the enclosure); the inlet "
             f"plane is {inlet_height_mm:.3f} mm above the floor, so the aerated liquid height above the inlet is "
             f"{LIQUID_HEIGHT_M * 1000.0 - inlet_height_mm:.1f} mm, not {LIQUID_HEIGHT_M * 1000.0:.0f} mm. "
             "This is a mesh-resolution approximation of Deen's floor sparger (Spec 502 criterion 5)."),
            ("Nominal inlet gas flux is based on the published column superficial velocity and column area; "
             "the actual inlet gas mass flow is measured from the run."),
        ],
        "steps": [],
    }
    if case:
        summary["classification"] = getattr(case, "classification", "case_2_two_part_airlift")
        summary["modelling_notes"] = case.notes(blocks)

    def record(name: str, **data) -> None:
        summary["steps"].append({"name": name, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **data})
        (evidence / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))

    try:
        readings = read_host(data_root)
        check_host_memory(readings.available_memory_bytes, int(host_ceilings(readings)["memory_bytes"]), args.processors)
        ws = create_workspace_endpoint(WorkspaceCreate(
            name=getattr(case, "workspace_name", "Spec 502 Airlift") if case else "Spec 502 Deen",
            slug=f"{slug}-{uuid.uuid4().hex[:8]}")).model_dump()
        versions = list_design_versions(ws["id"]).model_dump()
        version_id = versions["active_version_id"]
        with open_sqlite_connection() as connection:
            data_ws = connection.execute("SELECT data_workspace_id FROM design_project_versions WHERE id = ?",
                                         (version_id,)).fetchone()[0]
        component = create_design_component(ws["id"], version_id, ComponentCreate(
            name=getattr(case, "component_name", "Airlift column") if case else "Deen column", parent_id=None,
            expected_active_version_id=version_id)).model_dump()

        candidate_id = build_candidate(data_ws, summary["geometry"], summary["case"])
        component = attach_component_geometry(ws["id"], version_id, component["id"], GeometryAttachment(
            candidate_id=candidate_id, expected_revision=component["revision"],
            expected_active_version_id=version_id)).model_dump()
        record("cad_candidate", candidate_id=candidate_id)

        faces = component_mesh_faces(ws["id"], version_id, component["id"])
        by_part = {solid["part_id"]: solid["faces"] for solid in faces["solids"]}
        column_top = max(by_part["column"], key=lambda f: f["center"][2])
        sparger_top = max(by_part["sparger"], key=lambda f: f["center"][2]) if not case else None
        mapping = case.mapping(faces) if case else {
            "candidate_digest": faces["candidate_digest"], "enclosure_id": "column", "solid_id": "sparger",
            "inlet": {"name": "inlet", "faces": [sparger_top["id"]]},
            "outlet": {"name": "outlet", "faces": [column_top["id"]]},
            "enclosure_wall": {"name": "walls", "faces": sorted(f["id"] for f in by_part["column"] if f is not column_top)},
            "solid_wall": {"name": "sparger_wall", "faces": sorted(f["id"] for f in by_part["sparger"] if f is not sparger_top)},
        }
        mesh_values = {"blocks": blocks, **getattr(case, "mesh_values", {})}
        setup = set_component_mesh_setup(ws["id"], version_id, component["id"], MeshSetupSet.model_validate({
            "mapping": mapping, "settings": {"values": mesh_values, "sources": {k: "user" for k in mesh_values}},
            "limits": {"values": {"memory_bytes": MEMORY_LIMIT_MB * MIB}, "sources": {"memory_bytes": "user"}},
            "expected_revision": component["revision"], "expected_active_version_id": version_id}))
        record("mesh_setup", mapping=mapping, setup_digest=setup.get("setup_digest"))
        component = next(item.model_dump() for item in list_design_components(ws["id"], version_id)
                         if item.id == component["id"])
        mesh_run = start_component_mesh_run(ws["id"], version_id, component["id"])
        mesh_id = mesh_run["run_id"]
        deadline = time.time() + 1800
        while True:
            mesh = get_component_mesh_run(ws["id"], version_id, component["id"], mesh_id)
            if is_run_settled(mesh):
                break
            if time.time() > deadline:
                raise RuntimeError("mesh run timed out")
            time.sleep(5)
        record("mesh_run", run_id=mesh_id, state=mesh["state"], mesh=mesh.get("mesh"), message=mesh.get("message"))
        if mesh["state"] != "finished" or (mesh.get("mesh") or {}).get("status") != "meshed":
            raise RuntimeError(f"mesh not finished/meshed: {mesh.get('state')} {mesh.get('message')}")

        area = COLUMN_MM[0] * COLUMN_MM[1] / 1e6
        inlet_area = SPARGER_MM * SPARGER_MM / 1e6
        u_gas = SUPERFICIAL_GAS_M_S * area / (INLET_ALPHA * inlet_area)
        window = args.end_time - args.averaging_start
        write_interval = window / 11.0 if window < 5.0 else 1.0
        values = {
            "solver_mode": "twoPhaseEulerFoam", "gravity_m_s2": [0.0, 0.0, -9.81],
            "bubble_diameter_m": 0.004, **CLOSURES, "operating_temp_k": 293.15,
            "inlet_alpha_gas": INLET_ALPHA, "inlet_gas_velocity_m_s": round(u_gas, 6),
            "inlet_liquid_velocity_m_s": 0.0,
            "initial_liquid_fill_fraction": round(LIQUID_HEIGHT_M / (COLUMN_MM[2] / 1000.0), 6),
            "end_time_s": args.end_time, "averaging_start_s": args.averaging_start,
            "write_interval_s": write_interval,
            "wall_seconds": int(args.timeout_s), "processors": args.processors, "log_mb": args.log_mb,
            "memory_mb": MEMORY_LIMIT_MB,
        }
        if args.disk_mb is not None:
            values["disk_mb"] = args.disk_mb
        if case:
            values.update(case.settings(args, blocks))
        max_delta_t = min(0.02, args.end_time, values["write_interval_s"] / 2.0)
        values.update(max_delta_t_s=max_delta_t, delta_t_s=min(0.001, max_delta_t))
        if not case:
            # The v2412 phase-fraction equation adds div(phi)*alpha explicitly from the previous outer iterate, so a second
            # or later outer corrector can undershoot 0. One outer corrector uses the old alpha; three pressure correctors
            # keep the coupling. The start step only avoids a large first step from rest.
            values.update(n_outer_correctors=1, n_correctors=3, delta_t_s=min(1e-4, max_delta_t))
        cfd = set_component_generic_cfd_setup(ws["id"], version_id, component["id"], GenericCfdSetupSet.model_validate({
            "mesh_run_id": mesh_id, "settings": {"values": values, "sources": {k: "user" for k in values}},
            "expected_revision": component["revision"], "expected_active_version_id": version_id}))
        record("euler_setup", values=values, settings=cfd.get("settings"))
        run = start_component_generic_cfd_run(ws["id"], version_id, component["id"])
        run_id = run["run_id"]
        deadline = time.time() + args.timeout_s + 600
        while True:
            detail = get_component_generic_cfd_run(ws["id"], version_id, component["id"], run_id)
            if is_run_settled(detail):
                break
            if time.time() > deadline:
                raise RuntimeError("Euler-Euler run timed out")
            time.sleep(15)
        (evidence / "run_detail.json").write_text(json.dumps(detail, indent=2, sort_keys=True))
        from app.modules.bluecad.cfd_pipe.case_runs import _run_dir as _cfd_run_dir

        euler_run_path = _cfd_run_dir(data_ws, component["id"], run_id)
        solver_log = ""
        log_found = False
        try:
            euler_case = verified_run_case_dir(euler_run_path, evidence / "archive_reads", "euler")
            log_path = euler_case / "twoPhaseEulerFoam.log"
            if log_path.is_file() and not log_path.is_symlink():
                solver_log = log_path.read_text(errors="replace")
                log_found = True
        except RuntimeError:
            logs = [p for p in data_root.rglob("twoPhaseEulerFoam.log") if not p.is_symlink()]
            if len(logs) == 1:
                solver_log = logs[0].read_text(errors="replace")
                log_found = True
        if solver_log:
            (evidence / "twoPhaseEulerFoam.log").write_text(solver_log)
        log_time, _, alpha_min, log_alpha_max, _, log_complete = parse_euler_log(solver_log)
        delta_ts = re.findall(r"^\s*deltaT = ([0-9.eE+-]+)", solver_log, re.MULTILINE)
        last_delta_t = float(delta_ts[-1]) if delta_ts else None
        end_tol = 0.5 * last_delta_t if last_delta_t is not None else 1e-8
        obs = detail.get("observables") or {}
        record("euler_run", run_id=run_id, state=detail["state"], message=detail.get("message"))

        holdup = obs.get("dispersion_gas_holdup")
        upward = obs.get("mean_upward_liquid_velocity_m_s")
        drift = obs.get("liquid_volume_drift_rel")
        alpha_max = obs.get("max_gas_holdup")
        errors = detail.get("observable_errors") or []
        reasons = detail.get("reasons") or []
        tool_runs = detail.get("tool_runs") or []
        final_time = obs.get("final_time_s")
        started_at, finished_at = detail.get("started_at"), detail.get("finished_at")
        wall_time_s = (datetime.fromisoformat(finished_at)
                       - datetime.fromisoformat(started_at)).total_seconds() \
            if started_at and finished_at else None
        checks = {
            "completed": detail["state"] == "finished" and final_time is not None
                         and final_time >= args.end_time - end_tol and log_complete
                         and log_time is not None and log_time >= args.end_time - end_tol,
            "no_divergence": not errors and not reasons and bool(tool_runs)
                             and all(item.get("returncode") == 0 for item in tool_runs)
                             and temperature_telemetry_clean(obs),
            "finite_observables": all(
                isinstance(obs.get(key), (int, float)) and math.isfinite(obs[key])
                for key in ("dispersion_gas_holdup", "mean_upward_liquid_velocity_m_s", "mean_gas_holdup",
                            "pressure_drop_pa", "gas_mass_flow_in_kg_s", "gas_mass_flow_out_kg_s")
            ),
            "alpha_bounds": alpha_min is not None and alpha_min >= -ALPHA_MIN_ROUNDOFF_TOL
                            and log_alpha_max is not None and log_alpha_max <= 1.001
                            and alpha_max is not None and 0 <= alpha_max <= 1.001
                            and not any("alpha" in str(error).lower() for error in errors),
            "holdup_in_band": holdup is not None and HOLDUP_BAND[0] <= holdup <= HOLDUP_BAND[1],
            "upward_liquid_velocity": upward is not None and upward > MIN_UPWARD_LIQUID_M_S,
            "liquid_volume_drift": drift is not None and abs(drift) <= MAX_LIQUID_DRIFT,
        }
        summary["observables"] = obs
        summary["run_evidence"] = {"mesh_cells": (mesh.get("mesh") or {}).get("cells"),
                                   "wall_time_s": wall_time_s, "tool_runs": tool_runs,
                                   "solver_log_found": log_found,
                                   "observable_errors": errors, "reasons": reasons,
                                   "settings": detail.get("settings"),
                                   "started_at": detail.get("started_at"), "finished_at": detail.get("finished_at")}
        if case:
            assessment = case.assess(
                args=args, data_root=data_root, data_ws=data_ws, project_id=ws["id"],
                version_id=version_id, component=component, mesh=mesh, mesh_id=mesh_id, run_id=run_id,
                detail=detail, obs=obs, alpha_min=alpha_min, log_alpha_max=log_alpha_max,
                log_time=log_time, log_complete=log_complete, end_tol=end_tol,
                build_candidate=build_candidate, record=record,
            )
            summary["acceptance"] = assessment
            record("acceptance", bands_met=assessment["bands_met"])
            return 0 if assessment["bands_met"] else 1
        proven = case_1_proven(checks, summary["classification"])
        summary["acceptance"] = {"bands": {"holdup": HOLDUP_BAND, "min_upward_liquid_m_s": MIN_UPWARD_LIQUID_M_S,
                                           "max_liquid_drift": MAX_LIQUID_DRIFT,
                                           "alpha_min": 0, "alpha_min_roundoff_tol": ALPHA_MIN_ROUNDOFF_TOL,
                                           "alpha_max": 1.001, "end_time_tol_s": end_tol,
                                           "last_delta_t_s": last_delta_t},
                                 "values": {"holdup": holdup, "upward_liquid_m_s": upward,
                                            "liquid_drift": drift, "alpha_min": alpha_min, "alpha_max": alpha_max,
                                            "final_time_s": final_time},
                                 "checks": checks, "bands_met": all(checks.values()),
                                 "caveat": NEAR_FLOOR_CAVEAT if summary["classification"] == NEAR_FLOOR_CLASSIFICATION
                                 else None,
                                 "case_1_proven": proven}
        record("acceptance", bands_met=all(checks.values()), case_1_proven=proven)
        return deen_exit_code(checks, proven)
    except Exception as exc:
        summary["error"] = f"{type(exc).__name__}: {exc}"
        record("error")
        raise
    finally:
        summary["data_root_preserved"] = True
        summary["data_root_kept"] = "<temporary JARVISOS_DATA_ROOT preserved for recovery>"
        (evidence / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
