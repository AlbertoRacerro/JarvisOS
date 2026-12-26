"""Spec 507 Criteria 2, 3, and 4 validation driver on real installed OpenFOAM v2412.

Drives the product chain in-process on a fresh temporary ``JARVISOS_DATA_ROOT``:
- Preflight: verifies empty-sources encoding (`sources ();` vs zero-coeff fallback),
  Criterion 2 column sizing / cell budget / transit time, and brief RAS Deen check.
- Criterion 2: source-off dilatation limit check (`d_out/d_in` vs `(rho_in/rho_out)^(1/6)`
  and `(1/3)` and `1.0`, 0.4% band, refinement GCI).
- Criterion 3: Deen et al. (2001) bubble column with IATE and tutorial coefficients plus
  the Spec 507 ordered fallback chain.
- Criterion 4: Prades-Mateu et al. (2025) square column at 40 and 100 L/min (0 mg/L),
  inlet fitting at 0.20 m, 0.70 m prediction, base + fine meshes, control runs, and
  open-assumption sensitivity runs.

    PYTHONPATH=backend backend/.venv/bin/python e2e/euler_iate_validation.py <evidence-dir> \\
        --registry <operator registry yaml> [--suite all|preflight|c2|c3|c4] [--processors 1]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "e2e"))

from euler_deen_validation import (  # noqa: E402
    CLOSURES,
    MEMORY_LIMIT_MB,
    MIB,
    build_candidate,
    check_host_memory,
    check_wall_time_domain,
    temperature_telemetry_clean,
)

LOG_LIMIT_MB = 64
DISK_LIMIT_MB = 8192

# Prades-Mateu et al. (2025), Water 17(24):3473 (0 mg/L surfactant)
PRADES_DATA: dict[int, dict[str, float]] = {
    20: {"d32_020_mm": 2.343, "se_020": 0.032, "d32_070_mm": 2.503, "se_070": 0.054, "holdup": 0.0104},
    40: {"d32_020_mm": 2.355, "se_020": 0.033, "d32_070_mm": 2.704, "se_070": 0.067, "holdup": 0.0155},
    60: {"d32_020_mm": 2.667, "se_020": 0.074, "d32_070_mm": 2.813, "se_070": 0.059, "holdup": 0.0247},
    80: {"d32_020_mm": 2.907, "se_020": 0.062, "d32_070_mm": 2.754, "se_070": 0.085, "holdup": 0.0310},
    100: {"d32_020_mm": 3.255, "se_020": 0.095, "d32_070_mm": 3.212, "se_070": 0.086, "holdup": 0.0412},
}
PRADES_BAND_REL = 0.06
PRADES_INLET_VELOCITIES: dict[int, float] = {40: 0.03259, 100: 0.08146}
PRADES_FLOOR_GAP_M = 0.04
PRADES_SPARGER_H_M = 0.02
PRADES_SPARGER_TOP_M = PRADES_FLOOR_GAP_M + PRADES_SPARGER_H_M  # 0.06 m (2-cell base floor gap)
PRADES_COL_HEIGHT_M = PRADES_SPARGER_TOP_M + 1.00  # 1.06 m (preserves 1.00 m above sparger top)
PRADES_PLANE_020_M = PRADES_SPARGER_TOP_M + 0.20  # 0.26 m
PRADES_PLANE_070_M = PRADES_SPARGER_TOP_M + 0.70  # 0.76 m
PRADES_BASE_BLOCKS = [22, 22, 55]
PRADES_FINE_BLOCKS = [44, 44, 110]


def _c2_geometry(height_m: float = 2.20, sparger_h_m: float = 0.02, floor_gap_m: float = 0.02) -> dict[str, Any]:
    sx, sy, sz = 150.0, 150.0, height_m * 1000.0
    sh = sparger_h_m * 1000.0
    fg = floor_gap_m * 1000.0
    return {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "name": "iate_c2_dilatation_column",
        "parts": [
            {
                "part_id": "column",
                "kind": "draft_body",
                "label": "column",
                "params": {"shape": "box", "size_x": sx, "size_y": sy, "size_z": sz},
                "frame": {"origin": [0.0, 0.0, sz / 2.0], "direction": [1.0, 0.0, 0.0]},
            },
            {
                "part_id": "sparger",
                "kind": "draft_body",
                "label": "sparger",
                "params": {"shape": "box", "size_x": 30.0, "size_y": 30.0, "size_z": sh},
                "frame": {"origin": [0.0, 0.0, fg + sh / 2.0], "direction": [1.0, 0.0, 0.0]},
            },
        ],
        "connections": [],
    }


def _prades_geometry(*, sparger_side_m: float = 0.20) -> dict[str, Any]:
    """Spec 507 Criterion 4 geometry: 0.4 x 0.4 x 1.06 m column, sparger base 0.04 m above floor (2 base cells), top at 0.06 m."""
    col_mm = 400.0
    col_h_mm = PRADES_COL_HEIGHT_M * 1000.0
    sp_mm = sparger_side_m * 1000.0
    sp_h_mm = PRADES_SPARGER_H_M * 1000.0
    sp_z_mm = PRADES_FLOOR_GAP_M * 1000.0 + sp_h_mm / 2.0
    return {
        "spec_version": "bluecad_geometry_spec_v0_1",
        "name": "prades_mateu_2025_square_column",
        "parts": [
            {
                "part_id": "column",
                "kind": "draft_body",
                "label": "column",
                "params": {"shape": "box", "size_x": col_mm, "size_y": col_mm, "size_z": col_h_mm},
                "frame": {"origin": [0.0, 0.0, col_h_mm / 2.0], "direction": [1.0, 0.0, 0.0]},
            },
            {
                "part_id": "sparger",
                "kind": "draft_body",
                "label": "sparger",
                "params": {"shape": "box", "size_x": sp_mm, "size_y": sp_mm, "size_z": sp_h_mm},
                "frame": {"origin": [0.0, 0.0, sp_z_mm], "direction": [1.0, 0.0, 0.0]},
            },
        ],
        "connections": [],
    }


def _prades_inlet_velocity(flow_l_min: float, *, inlet_alpha: float = 0.5, sparger_side_m: float = 0.20,
                           liquid_level_m: float = 0.74) -> float:
    q_normal_m3_s = (flow_l_min / 1000.0) / 60.0
    p_in = 101325.0 + 999.4 * 9.81 * liquid_level_m
    area = sparger_side_m * sparger_side_m
    return q_normal_m3_s * (286.15 / 273.15) * (101325.0 / p_in) / (area * inlet_alpha)


def _setup_and_mesh(
    *,
    data_ws: str,
    project_id: str,
    version_id: str,
    geometry: dict[str, Any],
    label: str,
    blocks: list[int],
    mesh_overrides: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    from app.modules.workspaces.design_components import (
        ComponentCreate,
        GeometryAttachment,
        attach_component_geometry,
        create_design_component,
        list_design_components,
    )
    from app.modules.workspaces.design_mesh import (
        MeshSetupSet,
        component_mesh_faces,
        get_component_mesh_run,
        set_component_mesh_setup,
        start_component_mesh_run,
    )

    comp = create_design_component(
        project_id,
        version_id,
        ComponentCreate(name=label, parent_id=None, expected_active_version_id=version_id),
    ).model_dump()
    candidate_id = build_candidate(data_ws, geometry, label)
    comp = attach_component_geometry(
        project_id,
        version_id,
        comp["id"],
        GeometryAttachment(
            candidate_id=candidate_id,
            expected_revision=comp["revision"],
            expected_active_version_id=version_id,
        ),
    ).model_dump()
    faces = component_mesh_faces(project_id, version_id, comp["id"])
    by_part = {solid["part_id"]: solid["faces"] for solid in faces["solids"]}
    column_top = max(by_part["column"], key=lambda f: f["center"][2])
    sparger_top = max(by_part["sparger"], key=lambda f: f["center"][2])
    mapping = {
        "candidate_digest": faces["candidate_digest"],
        "enclosure_id": "column",
        "solid_id": "sparger",
        "inlet": {"name": "inlet", "faces": [sparger_top["id"]]},
        "outlet": {"name": "outlet", "faces": [column_top["id"]]},
        "enclosure_wall": {"name": "walls", "faces": sorted(f["id"] for f in by_part["column"] if f is not column_top)},
        "solid_wall": {"name": "sparger_wall", "faces": sorted(f["id"] for f in by_part["sparger"] if f is not sparger_top)},
    }
    mesh_values: dict[str, Any] = {"blocks": blocks, **(mesh_overrides or {})}
    set_component_mesh_setup(
        project_id,
        version_id,
        comp["id"],
        MeshSetupSet.model_validate({
            "mapping": mapping,
            "settings": {"values": mesh_values, "sources": {k: "user" for k in mesh_values}},
            "limits": {"values": {"memory_bytes": MEMORY_LIMIT_MB * MIB}, "sources": {"memory_bytes": "user"}},
            "expected_revision": comp["revision"],
            "expected_active_version_id": version_id,
        }),
    )
    comp = next(item.model_dump() for item in list_design_components(project_id, version_id) if item.id == comp["id"])
    mesh_run = start_component_mesh_run(project_id, version_id, comp["id"])
    mesh_id = mesh_run["run_id"]
    deadline = time.time() + 1800
    while True:
        mesh = get_component_mesh_run(project_id, version_id, comp["id"], mesh_id)
        if mesh["state"] not in ("queued", "running"):
            break
        if time.time() > deadline:
            raise RuntimeError("mesh run timed out")
        time.sleep(2)
    if mesh["state"] != "finished" or (mesh.get("mesh") or {}).get("status") != "meshed":
        raise RuntimeError(f"mesh failed: {mesh.get('state')} {mesh.get('message')}")
    comp = next(item.model_dump() for item in list_design_components(project_id, version_id) if item.id == comp["id"])
    return comp, mesh_id


def _run_cfd(
    *,
    project_id: str,
    version_id: str,
    component: dict[str, Any],
    mesh_id: str,
    values: dict[str, Any],
    timeout_s: float,
) -> tuple[dict[str, Any], Path]:
    from app.modules.bluecad.cfd_pipe.case_runs import _run_dir
    from app.modules.workspaces.design_components import list_design_components
    from app.modules.workspaces.design_generic_cfd import (
        GenericCfdSetupSet,
        get_component_generic_cfd_run,
        set_component_generic_cfd_setup,
        start_component_generic_cfd_run,
    )

    set_component_generic_cfd_setup(
        project_id,
        version_id,
        component["id"],
        GenericCfdSetupSet.model_validate({
            "mesh_run_id": mesh_id,
            "settings": {"values": values, "sources": {k: "user" for k in values}},
            "expected_revision": component["revision"],
            "expected_active_version_id": version_id,
        }),
    )
    run = start_component_generic_cfd_run(project_id, version_id, component["id"])
    run_id = run["run_id"]
    deadline = time.time() + timeout_s + 600
    while True:
        detail = get_component_generic_cfd_run(project_id, version_id, component["id"], run_id)
        if detail["state"] not in ("queued", "running"):
            break
        if time.time() > deadline:
            raise RuntimeError("Euler-Euler run timed out")
        time.sleep(5)
    comp_after = next(
        item.model_dump()
        for item in list_design_components(project_id, version_id)
        if item.id == component["id"]
    )
    component.update(comp_after)
    with open_data_ws(project_id, version_id) as data_ws:
        case_dir = _run_dir(data_ws, component["id"], run_id) / "case"
    return detail, case_dir


class open_data_ws:
    def __init__(self, project_id: str, version_id: str) -> None:
        self.project_id = project_id
        self.version_id = version_id
        self.data_ws = ""

    def __enter__(self) -> str:
        from app.core.database import open_sqlite_connection

        with open_sqlite_connection(read_only=True) as conn:
            row = conn.execute(
                "SELECT data_workspace_id FROM design_project_versions WHERE id = ? AND project_id = ?",
                (self.version_id, self.project_id),
            ).fetchone()
            self.data_ws = str(row[0])
            return self.data_ws

    def __exit__(self, *_args: object) -> None:
        return None


def _measure_rho_in_out(case_dir: Path, inlet_patch: str, z_fs: float, z_in: float, d_slice: float,
                        start: float, end: float, interval: float) -> tuple[float, float, dict[str, Any]]:
    """Compute time-averaged inlet and comparison-slab gas densities from solver p and T.air fields."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
        BUBBLY_ALPHA_MAX,
        BUBBLY_ALPHA_MIN,
        _numeric_dir,
        _window_time_weights,
    )
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
    from app.modules.bluecad.cfd_pipe.mesh_reading import (
        cell_geometry,
        face_geometry,
        read_polymesh,
    )

    mesh = read_polymesh(case_dir / "constant" / "polyMesh")
    fc, fa = face_geometry(mesh["points"], mesh["faces"])
    cc, vols = cell_geometry(mesh, fc, fa)
    thermo = (case_dir / "constant" / "thermophysicalProperties.air").read_text(encoding="utf-8")
    mol_match = re.search(r"\bmolWeight\s+([0-9.eE+-]+)\s*;", thermo)
    if mol_match is None:
        raise ValueError("molWeight missing")
    r_spec = 8314.46261815324 / float(mol_match.group(1))
    inlet_start, inlet_count = mesh["patches"][inlet_patch]
    inlet_areas = np.linalg.norm(fa[inlet_start:inlet_start + inlet_count], axis=1)

    aerated_h = z_fs - z_in
    z_slab = z_fs - 0.1 * aerated_h
    slab_geom = np.abs(cc[:, 2] - z_slab) <= 0.5 * d_slice + 1e-12

    time_dirs = sorted(
        (p for p in case_dir.iterdir() if p.is_dir() and (t := _numeric_dir(p)) is not None and start <= t <= end and t > 0),
        key=lambda p: _numeric_dir(p) or 0.0,
    )
    times = [_numeric_dir(p) or 0.0 for p in time_dirs]
    weights_t = _window_time_weights(times, start, end, interval)
    if weights_t is None:
        raise ValueError("insufficient written time coverage for rho_in / rho_out")

    rho_in_num = rho_in_den = 0.0
    rho_out_num = rho_out_den = 0.0
    rho_in_vals: list[np.ndarray] = []
    rho_out_vals: list[np.ndarray] = []

    def arr(tdir: Path, name: str, count: int, *, patch: str | None = None) -> np.ndarray:
        parsed = parse_foam_field((tdir / name).read_text(encoding="utf-8"))
        node = parsed["boundaryField"][patch]["value"] if patch else parsed["internalField"]
        kind, data = node
        out = np.full(count, float(data), dtype=float) if kind == "uniform" else np.asarray(data, dtype=float)
        return out

    for w_t, tdir in zip(weights_t, time_dirs, strict=True):
        a_in = arr(tdir, "alpha.air", inlet_count, patch=inlet_patch)
        p_in = arr(tdir, "p", inlet_count, patch=inlet_patch)
        t_in = arr(tdir, "T.air", inlet_count, patch=inlet_patch)
        rho_i = p_in / (r_spec * t_in)
        w_i = w_t * a_in * inlet_areas
        rho_in_num += float(np.sum(w_i * rho_i))
        rho_in_den += float(np.sum(w_i))
        rho_in_vals.append(rho_i)

        a_c = arr(tdir, "alpha.air", len(vols))
        p_c = arr(tdir, "p", len(vols))
        t_c = arr(tdir, "T.air", len(vols))
        mask = slab_geom & (a_c >= BUBBLY_ALPHA_MIN) & (a_c <= BUBBLY_ALPHA_MAX) & (cc[:, 2] < z_fs)
        if mask.any():
            rho_c = p_c[mask] / (r_spec * t_c[mask])
            w_o = w_t * a_c[mask] * vols[mask]
            rho_out_num += float(np.sum(w_o * rho_c))
            rho_out_den += float(np.sum(w_o))
            rho_out_vals.append(rho_c)

    rho_in = rho_in_num / rho_in_den
    rho_out = rho_out_num / rho_out_den
    spread = {
        "rho_in_min": float(min(v.min() for v in rho_in_vals)),
        "rho_in_max": float(max(v.max() for v in rho_in_vals)),
        "rho_out_min": float(min(v.min() for v in rho_out_vals)),
        "rho_out_max": float(max(v.max() for v in rho_out_vals)),
    }
    return rho_in, rho_out, spread


def _roache_gci(
    coarse_val: float | None,
    fine_val: float | None,
    ref_ratio: float | None,
    *,
    p: float = 1.0,
    safety_factor: float = 1.25,
) -> float | None:
    """Compute 2-grid Roache GCI ``Fs * |r1 - r0| / (|r1| * (ref_ratio**p - 1))``."""
    if (
        coarse_val is None
        or fine_val is None
        or ref_ratio is None
        or fine_val == 0.0
        or ref_ratio <= 1.0
        or p <= 0.0
    ):
        return None
    denom = abs(fine_val) * (ref_ratio**p - 1.0)
    if denom <= 0.0:
        return None
    return float(safety_factor * abs(fine_val - coarse_val) / denom)


def _mesh_cell_count(detail: Mapping[str, Any], fallback_blocks: Sequence[int]) -> int:
    """Extract checked mesh cell count from run detail coverage, falling back to block count."""
    cells = ((detail.get("coverage") or {}).get("scope") or {}).get("domain", {}).get("cells")
    if isinstance(cells, int) and cells > 0:
        return cells
    return int(fallback_blocks[0]) * int(fallback_blocks[1]) * int(fallback_blocks[2])


def _run_wall_time_s(detail: Mapping[str, Any]) -> float | None:
    """Compute wall-clock duration in seconds from run timestamps."""
    started_at, finished_at = detail.get("started_at"), detail.get("finished_at")
    if not started_at or not finished_at:
        return None
    return (datetime.fromisoformat(finished_at) - datetime.fromisoformat(started_at)).total_seconds()


def _check_euler_run(
    detail: Mapping[str, Any],
    case_dir: Path,
    *,
    end_time_s: float,
    check_deen_bands: bool = False,
) -> dict[str, Any]:
    """Verify solver log completion, alpha bounds, temperature telemetry, and optional Deen bands."""
    from euler_deen_validation import (  # noqa: E402
        ALPHA_MIN_ROUNDOFF_TOL,
        HOLDUP_BAND,
        MAX_LIQUID_DRIFT,
        MIN_UPWARD_LIQUID_M_S,
    )

    from app.modules.bluecad.cfd_pipe.euler_euler_execution import parse_euler_log

    log_path = case_dir / "twoPhaseEulerFoam.log"
    solver_log = log_path.read_text(errors="replace") if log_path.is_file() else ""
    log_time, _, alpha_min, log_alpha_max, _, log_complete = parse_euler_log(solver_log)
    delta_ts = re.findall(r"^\s*deltaT = ([0-9.eE+-]+)", solver_log, re.MULTILINE)
    last_delta_t = float(delta_ts[-1]) if delta_ts else None
    end_tol = 0.5 * last_delta_t if last_delta_t is not None else 1e-8
    obs = detail.get("observables") or {}
    final_time = obs.get("final_time_s")
    max_gas_holdup = obs.get("max_gas_holdup")
    holdup = obs.get("dispersion_gas_holdup")
    drift = obs.get("liquid_volume_drift_rel")
    upward = obs.get("mean_upward_liquid_velocity_m_s")

    checks: dict[str, bool] = {
        "completed": (
            detail["state"] == "finished"
            and log_complete
            and final_time is not None
            and final_time >= end_time_s - end_tol
            and log_time is not None
            and log_time >= end_time_s - end_tol
        ),
        "no_divergence": (
            not detail.get("observable_errors")
            and not detail.get("reasons")
            and temperature_telemetry_clean(obs)
        ),
        "alpha_bounds": (
            alpha_min is not None
            and alpha_min >= -ALPHA_MIN_ROUNDOFF_TOL
            and log_alpha_max is not None
            and log_alpha_max <= 1.001
            and max_gas_holdup is not None
            and max_gas_holdup <= 1.001
        ),
    }
    if check_deen_bands:
        checks.update({
            "holdup_in_band": holdup is not None and HOLDUP_BAND[0] <= holdup <= HOLDUP_BAND[1],
            "liquid_volume_drift": drift is not None and abs(drift) <= MAX_LIQUID_DRIFT,
            "upward_liquid_velocity": upward is not None and upward > MIN_UPWARD_LIQUID_M_S,
        })
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "alpha_min": alpha_min,
        "log_alpha_max": log_alpha_max,
        "log_complete": log_complete,
        "log_time": log_time,
        "final_time_s": final_time,
        "end_tol": end_tol,
        "obs": obs,
    }


def _measure_gas_rise_velocity(
    case_dir: Path,
    z_fs: float | None,
    start: float,
    end: float,
    *,
    gravity: tuple[float, float, float] = (0.0, 0.0, -9.81),
) -> float | None:
    """Measure gas-volume-weighted rise velocity of ``U.air`` in the bubbly region."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
        BUBBLY_ALPHA_MAX,
        BUBBLY_ALPHA_MIN,
        _numeric_dir,
    )
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
    from app.modules.bluecad.cfd_pipe.mesh_reading import (
        cell_geometry,
        face_geometry,
        read_polymesh,
    )

    mesh = read_polymesh(case_dir / "constant" / "polyMesh")
    fc, fa = face_geometry(mesh["points"], mesh["faces"])
    cc, vols = cell_geometry(mesh, fc, fa)
    g = np.asarray(gravity, dtype=float)
    axis = -g / float(np.linalg.norm(g))
    cell_s = cc @ axis
    below_fs = np.ones(len(vols), dtype=bool) if z_fs is None else (cell_s < z_fs)

    num = den = 0.0
    for p in sorted(case_dir.iterdir(), key=lambda x: _numeric_dir(x) or -1.0):
        t = _numeric_dir(p)
        if t is None or not (start <= t <= end) or t <= 0:
            continue
        if not (p / "alpha.air").is_file() or not (p / "U.air").is_file():
            continue
        a_p = parse_foam_field((p / "alpha.air").read_text(encoding="utf-8"))["internalField"]
        u_p = parse_foam_field((p / "U.air").read_text(encoding="utf-8"), vector=True)["internalField"]
        a_arr = np.full(len(vols), float(a_p[1])) if a_p[0] == "uniform" else np.asarray(a_p[1], dtype=float)
        u_arr = np.broadcast_to(np.asarray(u_p[1], dtype=float), (len(vols), 3)) if u_p[0] == "uniform" else np.asarray(u_p[1], dtype=float)
        mask = below_fs & (a_arr >= BUBBLY_ALPHA_MIN) & (a_arr <= BUBBLY_ALPHA_MAX)
        if mask.any():
            u_rise = u_arr[mask] @ axis
            w = a_arr[mask] * vols[mask]
            num += float(np.sum(w * u_rise))
            den += float(np.sum(w))
    return float(num / den) if den > 0 else None


def _plane_d32(
    case_dir: Path,
    z_plane_m: float,
    d_slice: float,
    start: float,
    end: float,
    *,
    inlet_patch: str = "inlet",
    gravity: tuple[float, float, float] = (0.0, 0.0, -9.81),
) -> dict[str, Any]:
    """Compute Spec 507 Criterion 4 pooled d32 at plane z_plane_m (central +/-0.10 m and full cross-section)."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
        BUBBLY_ALPHA_MAX,
        BUBBLY_ALPHA_MIN,
        _numeric_dir,
        detect_free_surface,
    )
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
    from app.modules.bluecad.cfd_pipe.mesh_reading import (
        cell_geometry,
        face_geometry,
        read_polymesh,
    )

    mesh = read_polymesh(case_dir / "constant" / "polyMesh")
    fc, fa = face_geometry(mesh["points"], mesh["faces"])
    cc, vols = cell_geometry(mesh, fc, fa)
    g = np.asarray(gravity, dtype=float)
    axis = -g / float(np.linalg.norm(g))
    cell_s = cc @ axis

    time_samples: list[tuple[float, np.ndarray, np.ndarray]] = []
    for p in sorted(case_dir.iterdir(), key=lambda x: _numeric_dir(x) or -1.0):
        t = _numeric_dir(p)
        if t is None or not (start <= t <= end) or t <= 0:
            continue
        if not (p / "alpha.air").is_file() or not (p / "d.air").is_file():
            continue
        a_p = parse_foam_field((p / "alpha.air").read_text(encoding="utf-8"))["internalField"]
        d_p = parse_foam_field((p / "d.air").read_text(encoding="utf-8"))["internalField"]
        a_arr = np.full(len(vols), float(a_p[1])) if a_p[0] == "uniform" else np.asarray(a_p[1], dtype=float)
        d_arr = np.full(len(vols), float(d_p[1])) if d_p[0] == "uniform" else np.asarray(d_p[1], dtype=float)
        time_samples.append((t, a_arr, d_arr))

    z_fs: float | None = None
    if time_samples:
        mean_alpha = np.mean([a for _, a, _ in time_samples], axis=0)
        z_fs, _d_mesh, _ = detect_free_surface(mesh, cc, vols, inlet_patch, axis, mean_alpha)
    below_fs = np.ones(len(vols), dtype=bool) if z_fs is None else (cell_s < z_fs)

    in_z = (np.abs(cell_s - z_plane_m) <= 0.5 * d_slice + 1e-6) & below_fs
    in_center = in_z & (np.abs(cc[:, 0]) <= 0.10) & (np.abs(cc[:, 1]) <= 0.10)

    def pool(mask_base: np.ndarray, t_lo: float, t_hi: float, *, include_hi: bool = True) -> float | None:
        num = den = 0.0
        for t, a_arr, d_arr in time_samples:
            if not (t_lo <= t <= t_hi if include_hi else t_lo <= t < t_hi):
                continue
            m = mask_base & (a_arr >= BUBBLY_ALPHA_MIN) & (a_arr <= BUBBLY_ALPHA_MAX)
            if m.any():
                w = a_arr[m] * vols[m]
                num += float(np.sum(w))
                den += float(np.sum(w / d_arr[m]))
        return float(num / den) if den > 0 else None

    mid = 0.5 * (start + end)
    c_all = pool(in_center, start, end, include_hi=True)
    c_h1 = pool(in_center, start, mid, include_hi=False)
    c_h2 = pool(in_center, mid, end, include_hi=True)
    f_all = pool(in_z, start, end, include_hi=True)
    steady_diff = abs(c_h1 - c_h2) / c_all if (c_all and c_h1 and c_h2) else None
    return {
        "central_d32_m": c_all,
        "full_section_d32_m": f_all,
        "half1_d32_m": c_h1,
        "half2_d32_m": c_h2,
        "half_window_rel_diff": steady_diff,
        "z_fs_m": z_fs,
    }


def _run_preflight(project_id: str, version_id: str, data_ws: str, args: argparse.Namespace) -> dict[str, Any]:
    """Run Spec 507 preflight: empty-sources test, C2 column sizing/budget/transit time, and brief RAS Deen check."""
    from euler_deen_validation import (  # noqa: E402
        LIQUID_HEIGHT_M,
        SUPERFICIAL_GAS_M_S,
        geometry_spec,
    )

    from app.modules.bluecad.cfd_pipe.mesh_limits import LIMIT_FIELDS

    c2_comp, c2_mesh_id = _setup_and_mesh(
        data_ws=data_ws, project_id=project_id, version_id=version_id,
        geometry=_c2_geometry(height_m=2.20), label="preflight_c2_col",
        blocks=[10, 10, 110],
    )
    c2_preflight_vals = {
        "solver_mode": "twoPhaseEulerFoam",
        "diameter_model": "IATE",
        "gravity_m_s2": [0.0, 0.0, -9.81],
        "bubble_diameter_m": 0.004,
        "iate_source_wake_entrainment": "no",
        "iate_source_random_coalescence": "no",
        "iate_source_turbulent_breakup": "no",
        **CLOSURES,
        "inlet_alpha_gas": 0.5,
        "inlet_gas_velocity_m_s": 0.125,
        "initial_liquid_fill_fraction": round(1.66 / 2.20, 6),
        "end_time_s": 12.0,
        "averaging_start_s": 6.0,
        "write_interval_s": 1.0,
        "delta_t_s": 1e-4,
        "max_delta_t_s": 0.02,
        "n_outer_correctors": 1,
        "n_correctors": 3,
        "processors": args.processors,
        "wall_seconds": int(args.timeout_s),
        "memory_mb": MEMORY_LIMIT_MB,
        "log_mb": int(args.log_mb),
        "disk_mb": int(args.disk_mb),
    }
    c2_detail, c2_case_dir = _run_cfd(
        project_id=project_id, version_id=version_id, component=c2_comp, mesh_id=c2_mesh_id,
        values=c2_preflight_vals, timeout_s=args.timeout_s,
    )
    c2_eval = _check_euler_run(c2_detail, c2_case_dir, end_time_s=12.0)
    empty_sources_accepted = c2_eval["passed"]
    obs = c2_detail.get("observables") or {}

    cell_budget = int(LIMIT_FIELDS["cell_limit"].default)
    base_cells = _mesh_cell_count(c2_detail, [10, 10, 110])
    fine_est_cells = 15 * 15 * 110
    cell_budget_ok = base_cells <= cell_budget and fine_est_cells <= cell_budget

    eps = obs.get("dispersion_gas_holdup")
    z_fs = obs.get("free_surface_height_m")
    rise_velocity_m_s = _measure_gas_rise_velocity(c2_case_dir, z_fs, 6.0, 12.0) if empty_sources_accepted else None
    h_aerated = (z_fs - 0.04) if z_fs is not None else 1.80
    transit_time_s = (h_aerated / rise_velocity_m_s) if (rise_velocity_m_s and rise_velocity_m_s > 0) else None
    c2_averaging_start_s = 25.0
    transit_ok = transit_time_s is not None and c2_averaging_start_s >= 3.0 * transit_time_s
    eps_ok = eps is not None and eps <= 0.1

    # Brief RAS Deen check (Spec 507 Design constraints: shipped IATE tutorial is laminar, so test RAS Deen briefly)
    deen_comp, deen_mesh_id = _setup_and_mesh(
        data_ws=data_ws, project_id=project_id, version_id=version_id,
        geometry=geometry_spec(10.0, 10.0), label="preflight_ras_deen", blocks=[15, 15, 55],
    )
    u_gas_deen = SUPERFICIAL_GAS_M_S * (0.15 * 0.15) / (0.5 * 0.03 * 0.03)
    deen_brief_vals = {
        "solver_mode": "twoPhaseEulerFoam",
        "diameter_model": "IATE",
        "gravity_m_s2": [0.0, 0.0, -9.81],
        "bubble_diameter_m": 0.004,
        **CLOSURES,
        "operating_temp_k": 293.15,
        "inlet_alpha_gas": 0.5,
        "inlet_gas_velocity_m_s": round(u_gas_deen, 6),
        "inlet_liquid_velocity_m_s": 0.0,
        "initial_liquid_fill_fraction": round(LIQUID_HEIGHT_M / 0.55, 6),
        "end_time_s": 2.0,
        "averaging_start_s": 1.0,
        "write_interval_s": 0.5,
        "delta_t_s": 1e-4,
        "max_delta_t_s": 0.01,
        "n_outer_correctors": 1,
        "n_correctors": 3,
        "processors": args.processors,
        "wall_seconds": int(args.timeout_s),
        "memory_mb": MEMORY_LIMIT_MB,
        "log_mb": int(args.log_mb),
        "disk_mb": int(args.disk_mb),
    }
    deen_detail, deen_case_dir = _run_cfd(
        project_id=project_id, version_id=version_id, component=deen_comp, mesh_id=deen_mesh_id,
        values=deen_brief_vals, timeout_s=args.timeout_s,
    )
    deen_eval = _check_euler_run(deen_detail, deen_case_dir, end_time_s=2.0)

    passed = empty_sources_accepted and cell_budget_ok and transit_ok and deen_eval["passed"]
    return {
        "passed": passed,
        "empty_sources_accepted": empty_sources_accepted,
        "sources_encoding": obs.get("iate_sources_encoding"),
        "detail_state": c2_detail["state"],
        "reasons": c2_detail.get("reasons"),
        "cell_budget": cell_budget,
        "c2_base_cells": base_cells,
        "c2_fine_est_cells": fine_est_cells,
        "cell_budget_ok": cell_budget_ok,
        "eps": eps,
        "eps_within_0_1_sizing": eps_ok,
        "rise_velocity_m_s": rise_velocity_m_s,
        "h_aerated_m": h_aerated,
        "transit_time_s": transit_time_s,
        "c2_averaging_start_s": c2_averaging_start_s,
        "transit_ok": transit_ok,
        "ras_deen_brief_check": {
            "passed": deen_eval["passed"],
            "checks": deen_eval["checks"],
            "alpha_min": deen_eval["alpha_min"],
            "final_time_s": deen_eval["final_time_s"],
        },
    }


def _run_c2(project_id: str, version_id: str, data_ws: str, args: argparse.Namespace) -> dict[str, Any]:
    """Run Spec 507 Criterion 2 on base and refined H=2.20 m column with sources off."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import criterion2_verdict

    results: list[dict[str, Any]] = []
    mesh_cells: dict[str, int] = {}
    for label, blocks in (("base", [10, 10, 110]), ("fine", [15, 15, 110])):
        comp, mesh_id = _setup_and_mesh(
            data_ws=data_ws, project_id=project_id, version_id=version_id,
            geometry=_c2_geometry(height_m=2.20), label=f"c2_{label}", blocks=blocks,
        )
        vals = {
            "solver_mode": "twoPhaseEulerFoam",
            "diameter_model": "IATE",
            "gravity_m_s2": [0.0, 0.0, -9.81],
            "bubble_diameter_m": 0.004,
            "iate_source_wake_entrainment": "no",
            "iate_source_random_coalescence": "no",
            "iate_source_turbulent_breakup": "no",
            **CLOSURES,
            "inlet_alpha_gas": 0.5,
            "inlet_gas_velocity_m_s": 0.125,
            "initial_liquid_fill_fraction": round(1.66 / 2.20, 6),
            "end_time_s": 40.0,
            "averaging_start_s": 25.0,
            "write_interval_s": 1.0,
            "delta_t_s": 1e-4,
            "max_delta_t_s": 0.02,
            "n_outer_correctors": 1,
            "n_correctors": 3,
            "processors": args.processors,
            "wall_seconds": int(args.timeout_s),
            "memory_mb": MEMORY_LIMIT_MB,
            "log_mb": int(args.log_mb),
            "disk_mb": int(args.disk_mb),
        }
        detail, case_dir = _run_cfd(
            project_id=project_id, version_id=version_id, component=comp, mesh_id=mesh_id,
            values=vals, timeout_s=args.timeout_s,
        )
        mesh_cells[label] = _mesh_cell_count(detail, blocks)
        run_eval = _check_euler_run(detail, case_dir, end_time_s=40.0, check_deen_bands=False)
        obs = detail.get("observables") or {}
        d_in = obs.get("inlet_sauter_diameter_m")
        d_out = obs.get("comparison_slab_d32_m")
        z_fs = obs.get("free_surface_height_m")
        d_slice = obs.get("slice_thickness_d_m")
        if not run_eval["passed"]:
            results.append({"mesh": label, "cells": mesh_cells[label], "run_eval": run_eval,
                            "verdict": {"passed": False, "attribution": "solver_check_failed"}, "obs": obs})
        elif d_in and d_out and z_fs and d_slice:
            rho_in, rho_out, spread = _measure_rho_in_out(
                case_dir, "inlet", z_fs, 0.04, d_slice, 25.0, 40.0, 1.02
            )
            verdict = criterion2_verdict(d_out / d_in, rho_in, rho_out, band_rel=0.004)
            results.append({"mesh": label, "cells": mesh_cells[label], "run_eval": run_eval,
                            "d_in": d_in, "d_out": d_out,
                            "rho_in": rho_in, "rho_out": rho_out, "spread": spread,
                            "verdict": verdict, "obs": obs})
        else:
            results.append({"mesh": label, "cells": mesh_cells[label], "run_eval": run_eval,
                            "verdict": {"passed": False, "attribution": "slab_unavailable"}, "obs": obs})

    gci = None
    ref_ratio = None
    p_order = 1.0
    if len(results) == 2 and results[0]["verdict"].get("observed_ratio") and results[1]["verdict"].get("observed_ratio"):
        r0 = results[0]["verdict"]["observed_ratio"]
        r1 = results[1]["verdict"]["observed_ratio"]
        if mesh_cells.get("fine", 0) > mesh_cells.get("base", 0) > 0:
            ref_ratio = (mesh_cells["fine"] / mesh_cells["base"]) ** (1.0 / 3.0)
            gci = _roache_gci(r0, r1, ref_ratio, p=p_order, safety_factor=1.25)
    passed = all(r["verdict"].get("passed") for r in results) and gci is not None and gci <= 0.004
    return {
        "runs": results,
        "gci": gci,
        "gci_details": {
            "ref_ratio": ref_ratio,
            "formal_order_p": p_order,
            "safety_factor": 1.25,
            "cells_base": mesh_cells.get("base"),
            "cells_fine": mesh_cells.get("fine"),
            "band_limit": 0.004,
        },
        "passed": passed,
    }


def _run_c3(project_id: str, version_id: str, data_ws: str, args: argparse.Namespace) -> dict[str, Any]:
    """Run Spec 507 Criterion 3: Deen 2001 with IATE + Spec 507 fallback contract."""
    from euler_deen_validation import (  # noqa: E402
        LIQUID_HEIGHT_M,
        SUPERFICIAL_GAS_M_S,
        geometry_spec,
    )

    comp, mesh_id = _setup_and_mesh(
        data_ws=data_ws, project_id=project_id, version_id=version_id,
        geometry=geometry_spec(10.0, 10.0), label="c3_deen_iate", blocks=[15, 15, 55],
    )
    u_gas = SUPERFICIAL_GAS_M_S * (0.15 * 0.15) / (0.5 * 0.03 * 0.03)
    base_vals = {
        "solver_mode": "twoPhaseEulerFoam",
        "diameter_model": "IATE",
        "gravity_m_s2": [0.0, 0.0, -9.81],
        "bubble_diameter_m": 0.004,
        **CLOSURES,
        "operating_temp_k": 293.15,
        "inlet_alpha_gas": 0.5,
        "inlet_gas_velocity_m_s": round(u_gas, 6),
        "inlet_liquid_velocity_m_s": 0.0,
        "initial_liquid_fill_fraction": round(LIQUID_HEIGHT_M / 0.55, 6),
        "end_time_s": 40.0,
        "averaging_start_s": 15.0,
        "write_interval_s": 1.0,
        "delta_t_s": 1e-4,
        "max_delta_t_s": 0.02,
        "n_outer_correctors": 1,
        "n_correctors": 3,
        "processors": args.processors,
        "wall_seconds": int(args.timeout_s),
        "memory_mb": MEMORY_LIMIT_MB,
        "log_mb": int(args.log_mb),
        "disk_mb": int(args.disk_mb),
    }
    history: list[dict[str, Any]] = []
    detail, case_dir = _run_cfd(
        project_id=project_id, version_id=version_id, component=comp, mesh_id=mesh_id,
        values=base_vals, timeout_s=args.timeout_s,
    )
    eval_default = _check_euler_run(detail, case_dir, end_time_s=40.0, check_deen_bands=True)
    history.append({
        "step": "tutorial_defaults",
        "state": detail["state"],
        "passed": eval_default["passed"],
        "checks": eval_default["checks"],
        "alpha_min": eval_default["alpha_min"],
        "final_time_s": eval_default["final_time_s"],
        "obs": eval_default["obs"],
    })
    if eval_default["passed"]:
        return {"passed": True, "used_step": "tutorial_defaults", "history": history}

    # Spec 507 Criterion 3 fallback: try sources-off first; if even sources-off fails, Criterion 3 fails immediately.
    third_note = "third fallback step skipped: gas_residual_alpha was already 0.01"
    sources_off_vals = {
        **base_vals,
        "iate_source_wake_entrainment": "no",
        "iate_source_random_coalescence": "no",
        "iate_source_turbulent_breakup": "no",
    }
    detail_off, case_dir_off = _run_cfd(
        project_id=project_id, version_id=version_id, component=comp, mesh_id=mesh_id,
        values=sources_off_vals, timeout_s=args.timeout_s,
    )
    eval_off = _check_euler_run(detail_off, case_dir_off, end_time_s=40.0, check_deen_bands=True)
    history.append({
        "step": "fallback_sources_off",
        "state": detail_off["state"],
        "passed": eval_off["passed"],
        "checks": eval_off["checks"],
        "alpha_min": eval_off["alpha_min"],
        "final_time_s": eval_off["final_time_s"],
        "obs": eval_off["obs"],
    })
    if eval_off["passed"]:
        return {
            "passed": True,
            "used_step": "fallback_sources_off",
            "third_fallback_note": third_note,
            "history": history,
        }
    return {
        "passed": False,
        "used_step": None,
        "failed_at": "fallback_sources_off",
        "third_fallback_note": third_note,
        "history": history,
    }


def _next_diameter_guess(
    history: Sequence[tuple[float, float]],
    target_020: float,
    d_min: float = 1e-4,
    d_max: float = 0.01,
) -> float:
    """Compute the next ``bubble_diameter_m`` guess from ``(d_in, d_020)`` pairs."""
    d_curr, y_curr = history[-1]
    below = [(d, y) for d, y in history if y <= target_020]
    above = [(d, y) for d, y in history if y >= target_020]
    if len(history) >= 2:
        d_prev, y_prev = history[-2]
        if abs(y_curr - y_prev) > 1e-12:
            secant = d_curr + (target_020 - y_curr) * (d_curr - d_prev) / (y_curr - y_prev)
            if below and above:
                lo = max(d for d, _ in below)
                hi = min(d for d, _ in above)
                if lo < secant < hi:
                    return float(round(min(max(secant, d_min), d_max), 7))
                return float(round(min(max(0.5 * (lo + hi), d_min), d_max), 7))
            if d_min <= secant <= d_max:
                return float(round(secant, 7))
    if below and above:
        lo = max(d for d, _ in below)
        hi = min(d for d, _ in above)
        return float(round(min(max(0.5 * (lo + hi), d_min), d_max), 7))
    scaled = d_curr * (target_020 / y_curr) if y_curr > 0 else d_curr
    return float(round(min(max(scaled, d_min), d_max), 7))


def _fit_inlet_diameter(
    *,
    project_id: str,
    version_id: str,
    component: dict[str, Any],
    mesh_id: str,
    base_settings: Mapping[str, Any],
    target_020: float,
    d_slice: float,
    timeout_s: float,
    max_iters: int = 6,
) -> dict[str, Any]:
    """Adjust ``bubble_diameter_m`` until 0.20 m central ``d32`` matches ``target_020`` within 1%."""
    d_min = float(base_settings.get("iate_d_min_m", 1e-4))
    d_max = float(base_settings.get("iate_d_max_m", 0.01))
    d_guess = float(round(min(max(target_020, d_min), d_max), 7))
    start = float(base_settings["averaging_start_s"])
    end = float(base_settings["end_time_s"])
    history: list[dict[str, Any]] = []
    pairs: list[tuple[float, float]] = []

    detail: dict[str, Any] = {}
    case_dir = Path()
    p020: dict[str, Any] | None = None
    rel_err: float | None = None

    for iteration in range(max_iters):
        vals = {**base_settings, "bubble_diameter_m": d_guess}
        detail, case_dir = _run_cfd(
            project_id=project_id, version_id=version_id, component=component, mesh_id=mesh_id,
            values=vals, timeout_s=timeout_s,
        )
        if detail["state"] != "finished":
            history.append({
                "iter": iteration, "bubble_diameter_m": d_guess, "state": detail["state"],
                "d32_020_m": None, "rel_err_020": None,
            })
            return {
                "converged": False, "detail": detail, "case_dir": case_dir,
                "bubble_diameter_m": d_guess, "plane_020": None, "rel_err_020": None,
                "history": history,
            }
        p020 = _plane_d32(case_dir, PRADES_PLANE_020_M, d_slice, start, end)
        d_020 = p020["central_d32_m"]
        rel_err = abs(d_020 - target_020) / target_020 if (d_020 is not None and target_020 > 0) else None
        history.append({
            "iter": iteration, "bubble_diameter_m": d_guess, "state": detail["state"],
            "d32_020_m": d_020, "rel_err_020": rel_err,
        })
        if d_020 is None or rel_err is None:
            return {
                "converged": False, "detail": detail, "case_dir": case_dir,
                "bubble_diameter_m": d_guess, "plane_020": p020, "rel_err_020": None,
                "history": history,
            }
        if rel_err <= 0.01:
            return {
                "converged": True, "detail": detail, "case_dir": case_dir,
                "bubble_diameter_m": d_guess, "plane_020": p020, "rel_err_020": rel_err,
                "history": history,
            }
        pairs.append((d_guess, d_020))
        next_guess = _next_diameter_guess(pairs, target_020, d_min=d_min, d_max=d_max)
        if next_guess == d_guess:
            break
        d_guess = next_guess

    return {
        "converged": False, "detail": detail, "case_dir": case_dir,
        "bubble_diameter_m": d_guess, "plane_020": p020, "rel_err_020": rel_err,
        "history": history,
    }


def _criterion4_flow_verdict(
    *,
    flow: int,
    target_070: float,
    fit_base_ok: bool,
    fit_fine_ok: bool,
    p070_base: Mapping[str, Any] | None,
    p070_fine: Mapping[str, Any] | None,
    control_d32_070: float | None,
    control_fit_ok: bool,
    sensitivities: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    """Evaluate Spec 507 Criterion 4 3-way verdict: ``pass``, ``miss``, or ``does not decide``."""
    lo = target_070 * (1.0 - PRADES_BAND_REL)
    hi = target_070 * (1.0 + PRADES_BAND_REL)
    d_b = p070_base.get("central_d32_m") if p070_base else None
    d_f = p070_fine.get("central_d32_m") if p070_fine else None
    hw_b = p070_base.get("half_window_rel_diff") if p070_base else None
    hw_f = p070_fine.get("half_window_rel_diff") if p070_fine else None
    steady_b = hw_b is not None and hw_b < 0.03
    steady_f = hw_f is not None and hw_f < 0.03
    mesh_rel_diff = abs(d_f - d_b) / d_f if (d_b is not None and d_f) else None
    mesh_close = mesh_rel_diff is not None and mesh_rel_diff < 0.03
    both_inside = bool(d_b is not None and d_f is not None and lo <= d_b <= hi and lo <= d_f <= hi)
    both_outside_same_side = bool(
        d_b is not None and d_f is not None and ((d_b < lo and d_f < lo) or (d_b > hi and d_f > hi))
    )
    control_inside_band = bool(control_d32_070 is not None and lo <= control_d32_070 <= hi)
    sensitivity_exceeds_half_band = bool(
        sensitivities
        and any(
            (not s.get("fit_converged"))
            or s.get("rel_shift_from_base") is None
            or s["rel_shift_from_base"] > 0.03
            for s in sensitivities.values()
        )
    )

    if not (fit_base_ok and fit_fine_ok):
        verdict, reason = "does not decide", "0.20 m fit did not converge within 1%"
    elif d_b is None or d_f is None:
        verdict, reason = "does not decide", "0.70 m d32 unavailable"
    elif not (steady_b and steady_f):
        verdict, reason = "does not decide", "half-window relative drift >= 3%"
    elif not mesh_close:
        verdict, reason = "does not decide", "base/fine mesh difference >= 3%"
    elif flow == 40 and (not control_fit_ok or control_d32_070 is None or control_inside_band):
        verdict, reason = "does not decide", "40 L/min sources-off control landed inside band or failed"
    elif both_outside_same_side:
        if sensitivity_exceeds_half_band:
            verdict, reason = "does not decide", "open-assumption sensitivity moved d32 by > 3%"
        else:
            verdict, reason = "miss", "both meshes outside band on the same side with < 3% mesh diff"
    elif both_inside:
        if sensitivity_exceeds_half_band:
            verdict, reason = "does not decide", "open-assumption sensitivity moved d32 by > 3%"
        else:
            verdict, reason = "pass", "both meshes in band with < 3% mesh diff and steady/control/sensitivity checks met"
    else:
        verdict, reason = "does not decide", "mixed-mesh result (not both inside or both outside on same side)"

    return {
        "verdict": verdict,
        "reason": reason,
        "band_m": [lo, hi],
        "mesh_rel_diff": mesh_rel_diff,
        "steady_ok": steady_b and steady_f,
        "control_inside_band": control_inside_band,
        "sensitivity_exceeds_half_band": sensitivity_exceeds_half_band,
    }


def _prades_base_settings(
    flow: float,
    args: argparse.Namespace,
    *,
    inlet_alpha: float = 0.5,
    sparger_side_m: float = 0.20,
    liquid_level_m: float = 0.74,
) -> dict[str, Any]:
    """Build Spec 507 Criterion 4 run settings for a Prades-Mateu condition."""
    use_pinned = (
        flow in PRADES_INLET_VELOCITIES
        and inlet_alpha == 0.5
        and sparger_side_m == 0.20
        and liquid_level_m == 0.74
    )
    u_in = (
        PRADES_INLET_VELOCITIES[int(flow)]
        if use_pinned
        else round(_prades_inlet_velocity(
            flow, inlet_alpha=inlet_alpha, sparger_side_m=sparger_side_m, liquid_level_m=liquid_level_m,
        ), 6)
    )
    fill_frac = round((PRADES_SPARGER_TOP_M + liquid_level_m) / PRADES_COL_HEIGHT_M, 6)
    return {
        "solver_mode": "twoPhaseEulerFoam",
        "diameter_model": "IATE",
        "gravity_m_s2": [0.0, 0.0, -9.81],
        "bubble_diameter_m": PRADES_DATA.get(int(flow), {}).get("d32_020_mm", 2.5) / 1000.0,
        **CLOSURES,
        "operating_temp_k": 286.15,
        "liquid_rho0_kg_m3": 999.4,
        "liquid_mu_pa_s": 1.20e-3,
        "surface_tension_n_m": 0.0738,
        "inlet_alpha_gas": inlet_alpha,
        "inlet_gas_velocity_m_s": u_in,
        "initial_liquid_fill_fraction": fill_frac,
        "end_time_s": 60.0,
        "averaging_start_s": 20.0,
        "write_interval_s": 0.5,
        "delta_t_s": 1e-4,
        "max_delta_t_s": 0.02,
        "n_outer_correctors": 1,
        "n_correctors": 3,
        "processors": args.processors,
        "wall_seconds": int(args.timeout_s),
        "memory_mb": MEMORY_LIMIT_MB,
        "log_mb": int(args.log_mb),
        "disk_mb": int(args.disk_mb),
    }


def _run_c4(
    project_id: str,
    version_id: str,
    data_ws: str,
    args: argparse.Namespace,
    *,
    include_other_flows: bool = True,
) -> dict[str, Any]:
    """Run Spec 507 Criterion 4 on Prades-Mateu et al. (2025) with fitting, controls, sensitivities, and GCI."""
    mesh_overrides = {"surfaceLevel": [0, 0], "padding_fraction": 0.016646}
    base_comp, base_mesh = _setup_and_mesh(
        data_ws=data_ws, project_id=project_id, version_id=version_id,
        geometry=_prades_geometry(), label="c4_prades_base",
        blocks=PRADES_BASE_BLOCKS, mesh_overrides=mesh_overrides,
    )
    fine_comp, fine_mesh = _setup_and_mesh(
        data_ws=data_ws, project_id=project_id, version_id=version_id,
        geometry=_prades_geometry(), label="c4_prades_fine",
        blocks=PRADES_FINE_BLOCKS, mesh_overrides=mesh_overrides,
    )
    sparger_meshes: dict[float, tuple[dict[str, Any], str]] = {}

    def get_sparger_mesh(side_m: float) -> tuple[dict[str, Any], str]:
        if side_m not in sparger_meshes:
            sparger_meshes[side_m] = _setup_and_mesh(
                data_ws=data_ws, project_id=project_id, version_id=version_id,
                geometry=_prades_geometry(sparger_side_m=side_m),
                label=f"c4_prades_sparger_{round(side_m * 100):02d}",
                blocks=PRADES_BASE_BLOCKS, mesh_overrides=mesh_overrides,
            )
        return sparger_meshes[side_m]

    def run_sensitivity_set(flow: int, d_base_070: float | None) -> dict[str, dict[str, Any]]:
        target_020 = PRADES_DATA[flow]["d32_020_mm"] / 1000.0
        specs = (
            ("sparger_side_012", {"sparger_side_m": 0.12}),
            ("sparger_side_032", {"sparger_side_m": 0.32}),
            ("liquid_level_072", {"liquid_level_m": 0.72}),
            ("liquid_level_078", {"liquid_level_m": 0.78}),
            ("inlet_alpha_007", {"inlet_alpha": 0.07}),
        )
        out: dict[str, dict[str, Any]] = {}
        for name, kw in specs:
            side = float(kw.get("sparger_side_m", 0.20))
            comp, mid = (base_comp, base_mesh) if side == 0.20 else get_sparger_mesh(side)
            settings = _prades_base_settings(
                flow, args,
                inlet_alpha=float(kw.get("inlet_alpha", 0.5)),
                sparger_side_m=side,
                liquid_level_m=float(kw.get("liquid_level_m", 0.74)),
            )
            fit = _fit_inlet_diameter(
                project_id=project_id, version_id=version_id, component=comp, mesh_id=mid,
                base_settings=settings, target_020=target_020, d_slice=0.02, timeout_s=args.timeout_s,
            )
            p070 = _plane_d32(fit["case_dir"], PRADES_PLANE_070_M, 0.02, 20.0, 60.0) if fit["detail"].get("state") == "finished" else None
            d_sens = p070["central_d32_m"] if p070 else None
            rel_shift = abs(d_sens - d_base_070) / d_base_070 if (d_sens is not None and d_base_070) else None
            out[name] = {
                "state": fit["detail"].get("state"),
                "fitted_bubble_diameter_m": fit["bubble_diameter_m"],
                "fit_converged": fit["converged"],
                "fit_rel_err_020": fit["rel_err_020"],
                "plane_020": fit["plane_020"],
                "plane_070": p070,
                "rel_shift_from_base": rel_shift,
                "exceeds_half_band": rel_shift is None or rel_shift > 0.03,
            }
        return out

    verdicts: dict[int, dict[str, Any]] = {}
    for flow in (40, 100):
        target_020 = PRADES_DATA[flow]["d32_020_mm"] / 1000.0
        target_070 = PRADES_DATA[flow]["d32_070_mm"] / 1000.0
        common = _prades_base_settings(flow, args)

        fit_base = _fit_inlet_diameter(
            project_id=project_id, version_id=version_id, component=base_comp, mesh_id=base_mesh,
            base_settings=common, target_020=target_020, d_slice=0.02, timeout_s=args.timeout_s,
        )
        base_detail = fit_base["detail"]
        p070_base = _plane_d32(fit_base["case_dir"], PRADES_PLANE_070_M, 0.02, 20.0, 60.0) if base_detail.get("state") == "finished" else None

        fit_fine = _fit_inlet_diameter(
            project_id=project_id, version_id=version_id, component=fine_comp, mesh_id=fine_mesh,
            base_settings=common, target_020=target_020, d_slice=0.01, timeout_s=args.timeout_s,
        )
        fine_detail = fit_fine["detail"]
        p070_fine = _plane_d32(fit_fine["case_dir"], PRADES_PLANE_070_M, 0.01, 20.0, 60.0) if fine_detail.get("state") == "finished" else None

        # Sources-off control run at this flow (base mesh)
        ctrl_settings = {
            **common,
            "iate_source_wake_entrainment": "no",
            "iate_source_random_coalescence": "no",
            "iate_source_turbulent_breakup": "no",
        }
        fit_ctrl = _fit_inlet_diameter(
            project_id=project_id, version_id=version_id, component=base_comp, mesh_id=base_mesh,
            base_settings=ctrl_settings, target_020=target_020, d_slice=0.02, timeout_s=args.timeout_s,
        )
        p070_ctrl = _plane_d32(fit_ctrl["case_dir"], PRADES_PLANE_070_M, 0.02, 20.0, 60.0) if fit_ctrl["detail"].get("state") == "finished" else None
        d_ctrl = p070_ctrl["central_d32_m"] if p070_ctrl else None

        d_b = p070_base["central_d32_m"] if p070_base else None
        d_f = p070_fine["central_d32_m"] if p070_fine else None
        cells_base = _mesh_cell_count(base_detail, PRADES_BASE_BLOCKS)
        cells_fine = _mesh_cell_count(fine_detail, PRADES_FINE_BLOCKS)
        ref_ratio = (cells_fine / cells_base) ** (1.0 / 3.0) if (cells_fine > cells_base > 0) else None
        gci = _roache_gci(d_b, d_f, ref_ratio, p=1.0, safety_factor=1.25)

        # Sensitivity set: always at 40 L/min; at 100 L/min only if base run lies within 1 band (6%) of an edge.
        within_one_band_of_edge = bool(
            d_b is not None
            and target_070 * (1.0 - 2.0 * PRADES_BAND_REL) <= d_b <= target_070 * (1.0 + 2.0 * PRADES_BAND_REL)
        )
        sensitivities = run_sensitivity_set(flow, d_b) if (flow == 40 or within_one_band_of_edge) else None

        judged = _criterion4_flow_verdict(
            flow=flow,
            target_070=target_070,
            fit_base_ok=fit_base["converged"],
            fit_fine_ok=fit_fine["converged"],
            p070_base=p070_base,
            p070_fine=p070_fine,
            control_d32_070=d_ctrl,
            control_fit_ok=fit_ctrl["converged"],
            sensitivities=sensitivities,
        )
        base_obs = base_detail.get("observables") or {}
        fine_obs = fine_detail.get("observables") or {}
        verdicts[flow] = {
            **judged,
            "base_state": base_detail.get("state"),
            "fine_state": fine_detail.get("state"),
            "base_fit": {
                "converged": fit_base["converged"],
                "bubble_diameter_m": fit_base["bubble_diameter_m"],
                "rel_err_020": fit_base["rel_err_020"],
                "history": fit_base["history"],
            },
            "fine_fit": {
                "converged": fit_fine["converged"],
                "bubble_diameter_m": fit_fine["bubble_diameter_m"],
                "rel_err_020": fit_fine["rel_err_020"],
                "history": fit_fine["history"],
            },
            "plane_020_base": fit_base["plane_020"],
            "plane_020_fine": fit_fine["plane_020"],
            "plane_070_base": p070_base,
            "plane_070_fine": p070_fine,
            "gci": gci,
            "gci_details": {
                "ref_ratio": ref_ratio,
                "formal_order_p": 1.0,
                "safety_factor": 1.25,
                "cells_base": cells_base,
                "cells_fine": cells_fine,
            },
            "control_sources_off": {
                "state": fit_ctrl["detail"].get("state"),
                "fit_converged": fit_ctrl["converged"],
                "bubble_diameter_m": fit_ctrl["bubble_diameter_m"],
                "rel_err_020": fit_ctrl["rel_err_020"],
                "plane_070": p070_ctrl,
                "control_inside_band": judged["control_inside_band"],
                "note": (
                    "40 L/min control expected below band (~2.373 mm); landing inside invalidates pass"
                    if flow == 40
                    else "100 L/min control expected inside band (~3.280 mm); flow only rejects excessive growth"
                ),
            },
            "sensitivities": sensitivities,
            "sensitivities_skipped_reason": (
                None if sensitivities is not None else "100 L/min base run farther than 6% outside band edge"
            ),
            "shown_not_decisive": {
                "measured_holdup": PRADES_DATA[flow]["holdup"],
                "base_holdup": base_obs.get("dispersion_gas_holdup"),
                "fine_holdup": fine_obs.get("dispersion_gas_holdup"),
                "base_liquid_drift": base_obs.get("liquid_volume_drift_rel"),
                "fine_liquid_drift": fine_obs.get("liquid_volume_drift_rel"),
                "base_wall_time_s": _run_wall_time_s(base_detail),
                "fine_wall_time_s": _run_wall_time_s(fine_detail),
            },
        }

    other_flows: dict[int, dict[str, Any]] = {}
    if include_other_flows:
        for flow in (20, 60, 80):
            target_020 = PRADES_DATA[flow]["d32_020_mm"] / 1000.0
            target_070 = PRADES_DATA[flow]["d32_070_mm"] / 1000.0
            settings = _prades_base_settings(flow, args)
            fit = _fit_inlet_diameter(
                project_id=project_id, version_id=version_id, component=base_comp, mesh_id=base_mesh,
                base_settings=settings, target_020=target_020, d_slice=0.02, timeout_s=args.timeout_s,
            )
            p070 = _plane_d32(fit["case_dir"], PRADES_PLANE_070_M, 0.02, 20.0, 60.0) if fit["detail"].get("state") == "finished" else None
            d_070 = p070["central_d32_m"] if p070 else None
            obs = fit["detail"].get("observables") or {}
            other_flows[flow] = {
                "verdict": "does not decide",
                "state": fit["detail"].get("state"),
                "fit_converged": fit["converged"],
                "bubble_diameter_m": fit["bubble_diameter_m"],
                "rel_err_020": fit["rel_err_020"],
                "plane_020": fit["plane_020"],
                "plane_070": p070,
                "target_070_m": target_070,
                "rel_deviation": ((d_070 - target_070) / target_070) if d_070 is not None else None,
                "measured_holdup": PRADES_DATA[flow]["holdup"],
                "gas_holdup": obs.get("dispersion_gas_holdup"),
                "liquid_drift": obs.get("liquid_volume_drift_rel"),
                "wall_time_s": _run_wall_time_s(fit["detail"]),
            }

    return {
        "flows": verdicts,
        "other_flows": other_flows,
        "passed": all(v["verdict"] == "pass" for v in verdicts.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence")
    parser.add_argument("--registry", required=True)
    parser.add_argument("--suite", choices=("all", "preflight", "c2", "c3", "c4"), default="all")
    parser.add_argument("--processors", type=int, default=1)
    parser.add_argument("--timeout-s", type=float, default=4 * 3600)
    parser.add_argument("--log-mb", type=int, default=LOG_LIMIT_MB, help="captured solver log limit in MiB")
    parser.add_argument("--disk-mb", type=int, default=DISK_LIMIT_MB, help="case disk limit in MiB")
    parser.add_argument("--skip-other-flows", action="store_true",
                        help="skip non-deciding 20/60/80 L/min runs in Criterion 4")
    args = parser.parse_args()
    check_wall_time_domain(args.timeout_s, parser.error)

    evidence = Path(args.evidence).resolve()
    evidence.mkdir(parents=True, exist_ok=True)
    registry = evidence / "operator_registry.yaml"
    shutil.copyfile(args.registry, registry)
    data_root = Path(tempfile.mkdtemp(prefix="jarvisos-507-val-"))
    (data_root / "host").mkdir(mode=0o700)
    os.environ.update({
        "JARVISOS_DATA_ROOT": str(data_root),
        "JARVISOS_BLUECAD_TOOL_REGISTRY": str(registry),
        "XDG_STATE_HOME": str(data_root / "host"),
        "LOCALAPPDATA": str(data_root / "host"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    })

    from app.core.database import initialize_database, open_sqlite_connection
    from app.modules.bluecad.cfd_pipe.mesh_limits import host_ceilings, read_host
    from app.modules.workspaces.design_versions import list_design_versions
    from app.modules.workspaces.models import WorkspaceCreate
    from app.modules.workspaces.routes import create_workspace_endpoint

    initialize_database()
    readings = read_host(data_root)
    check_host_memory(readings.available_memory_bytes, int(host_ceilings(readings)["memory_bytes"]), args.processors)

    ws = create_workspace_endpoint(WorkspaceCreate(name="Spec 507 Validation", slug=f"s507-{uuid.uuid4().hex[:8]}")).model_dump()
    version_id = list_design_versions(ws["id"]).model_dump()["active_version_id"]
    with open_sqlite_connection(read_only=True) as conn:
        data_ws = str(conn.execute("SELECT data_workspace_id FROM design_project_versions WHERE id = ?",
                                   (version_id,)).fetchone()[0])

    summary: dict[str, Any] = {
        "spec": "507",
        "head": subprocess.run(["git", "rev-parse", "HEAD"], check=False, cwd=ROOT, capture_output=True, text=True).stdout.strip(),
        "suite": args.suite,
        "results": {},
    }
    try:
        if args.suite in ("all", "preflight"):
            summary["results"]["preflight"] = _run_preflight(ws["id"], version_id, data_ws, args)
        if args.suite in ("all", "c2"):
            summary["results"]["criterion_2"] = _run_c2(ws["id"], version_id, data_ws, args)
        if args.suite in ("all", "c3"):
            summary["results"]["criterion_3"] = _run_c3(ws["id"], version_id, data_ws, args)
        if args.suite in ("all", "c4"):
            summary["results"]["criterion_4"] = _run_c4(
                ws["id"], version_id, data_ws, args,
                include_other_flows=not args.skip_other_flows,
            )
        summary["passed"] = all(bool(v.get("passed")) for v in summary["results"].values())
        return 0 if summary["passed"] else 1
    finally:
        (evidence / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
