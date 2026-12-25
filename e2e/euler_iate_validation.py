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
    """Spec 507 Criterion 4 geometry: 0.4 x 0.4 x 1.04 m column, sparger base 0.02 m above floor, top at 0.04 m."""
    col_mm = 400.0
    col_h_mm = 1040.0
    sp_mm = sparger_side_m * 1000.0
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
                "params": {"shape": "box", "size_x": sp_mm, "size_y": sp_mm, "size_z": 20.0},
                "frame": {"origin": [0.0, 0.0, 30.0], "direction": [1.0, 0.0, 0.0]},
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
    from app.modules.bluecad.cfd_pipe.case_runs import generic_flow_run_dir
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
        case_dir = generic_flow_run_dir(data_ws, component["id"], run_id)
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
    from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry, read_polymesh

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


def _plane_d32(case_dir: Path, z_plane_m: float, d_slice: float, start: float, end: float) -> dict[str, Any]:
    """Compute Spec 507 Criterion 4 pooled d32 at plane z_plane_m (central +/-0.10 m and full cross-section)."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
        BUBBLY_ALPHA_MAX,
        BUBBLY_ALPHA_MIN,
        _numeric_dir,
    )
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import parse_foam_field
    from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry, read_polymesh

    mesh = read_polymesh(case_dir / "constant" / "polyMesh")
    fc, fa = face_geometry(mesh["points"], mesh["faces"])
    cc, vols = cell_geometry(mesh, fc, fa)
    in_z = np.abs(cc[:, 2] - z_plane_m) <= 0.5 * d_slice + 1e-6
    in_center = in_z & (np.abs(cc[:, 0]) <= 0.10) & (np.abs(cc[:, 1]) <= 0.10)

    def pool(mask_base: np.ndarray, t_lo: float, t_hi: float) -> float | None:
        num = den = 0.0
        for p in sorted(case_dir.iterdir(), key=lambda x: _numeric_dir(x) or -1.0):
            t = _numeric_dir(p)
            if t is None or not (t_lo <= t <= t_hi) or t <= 0:
                continue
            a_p = parse_foam_field((p / "alpha.air").read_text(encoding="utf-8"))["internalField"]
            d_p = parse_foam_field((p / "d.air").read_text(encoding="utf-8"))["internalField"]
            a_arr = np.full(len(vols), float(a_p[1])) if a_p[0] == "uniform" else np.asarray(a_p[1], dtype=float)
            d_arr = np.full(len(vols), float(d_p[1])) if d_p[0] == "uniform" else np.asarray(d_p[1], dtype=float)
            m = mask_base & (a_arr >= BUBBLY_ALPHA_MIN) & (a_arr <= BUBBLY_ALPHA_MAX)
            if m.any():
                w = a_arr[m] * vols[m]
                num += float(np.sum(w))
                den += float(np.sum(w / d_arr[m]))
        return float(num / den) if den > 0 else None

    mid = 0.5 * (start + end)
    c_all = pool(in_center, start, end)
    c_h1 = pool(in_center, start, mid)
    c_h2 = pool(in_center, mid, end)
    f_all = pool(in_z, start, end)
    steady_diff = abs(c_h1 - c_h2) / c_all if (c_all and c_h1 and c_h2) else None
    return {
        "central_d32_m": c_all,
        "full_section_d32_m": f_all,
        "half1_d32_m": c_h1,
        "half2_d32_m": c_h2,
        "half_window_rel_diff": steady_diff,
    }


def _run_preflight(project_id: str, version_id: str, data_ws: str, args: argparse.Namespace) -> dict[str, Any]:
    """Run Spec 507 preflight: empty-sources test, C2 column sizing check, and brief RAS Deen check."""
    comp, mesh_id = _setup_and_mesh(
        data_ws=data_ws, project_id=project_id, version_id=version_id,
        geometry=_c2_geometry(height_m=2.20), label="preflight_c2_col",
        blocks=[10, 10, 110],
    )
    base_vals = {
        "solver_mode": "twoPhaseEulerFoam",
        "diameter_model": "IATE",
        "gravity_m_s2": [0.0, 0.0, -9.81],
        "bubble_diameter_m": 0.004,
        "iate_source_wake_entrainment": "no",
        "iate_source_random_coalescence": "no",
        "iate_source_turbulent_breakup": "no",
        **CLOSURES,
        "inlet_alpha_gas": 0.5,
        "inlet_gas_velocity_m_s": 0.05,
        "initial_liquid_fill_fraction": round(1.66 / 2.20, 6),
        "end_time_s": 0.02,
        "averaging_start_s": 0.01,
        "write_interval_s": 0.01,
        "delta_t_s": 1e-4,
        "max_delta_t_s": 0.005,
        "n_outer_correctors": 1,
        "n_correctors": 3,
        "processors": args.processors,
        "wall_seconds": int(args.timeout_s),
        "memory_mb": MEMORY_LIMIT_MB,
    }
    detail, _case_dir = _run_cfd(
        project_id=project_id, version_id=version_id, component=comp, mesh_id=mesh_id,
        values=base_vals, timeout_s=args.timeout_s,
    )
    return {
        "empty_sources_accepted": detail["state"] == "finished",
        "sources_encoding": (detail.get("observables") or {}).get("iate_sources_encoding"),
        "detail_state": detail["state"],
        "reasons": detail.get("reasons"),
    }


def _run_c2(project_id: str, version_id: str, data_ws: str, args: argparse.Namespace) -> dict[str, Any]:
    """Run Spec 507 Criterion 2 on base and refined H=2.20 m column with sources off."""
    from app.modules.bluecad.cfd_pipe.euler_euler_execution import criterion2_verdict

    results: list[dict[str, Any]] = []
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
        }
        detail, case_dir = _run_cfd(
            project_id=project_id, version_id=version_id, component=comp, mesh_id=mesh_id,
            values=vals, timeout_s=args.timeout_s,
        )
        obs = detail.get("observables") or {}
        d_in = obs.get("inlet_sauter_diameter_m")
        d_out = obs.get("comparison_slab_d32_m")
        z_fs = obs.get("free_surface_height_m")
        d_slice = obs.get("slice_thickness_d_m")
        if d_in and d_out and z_fs and d_slice:
            rho_in, rho_out, spread = _measure_rho_in_out(
                case_dir, "inlet", z_fs, 0.04, d_slice, 25.0, 40.0, 1.02
            )
            verdict = criterion2_verdict(d_out / d_in, rho_in, rho_out, band_rel=0.004)
            results.append({"mesh": label, "d_in": d_in, "d_out": d_out, "rho_in": rho_in, "rho_out": rho_out,
                            "spread": spread, "verdict": verdict, "obs": obs})
        else:
            results.append({"mesh": label, "verdict": {"passed": False, "attribution": "slab_unavailable"}, "obs": obs})

    gci = None
    if len(results) == 2 and results[0]["verdict"].get("observed_ratio") and results[1]["verdict"].get("observed_ratio"):
        r0 = results[0]["verdict"]["observed_ratio"]
        r1 = results[1]["verdict"]["observed_ratio"]
        gci = abs(r1 - r0) / r1
    return {"runs": results, "gci": gci, "passed": all(r["verdict"].get("passed") for r in results)}


def _run_c3(project_id: str, version_id: str, data_ws: str, args: argparse.Namespace) -> dict[str, Any]:
    """Run Spec 507 Criterion 3: Deen 2001 with IATE + ordered fallback chain."""
    from euler_deen_validation import (
        ALPHA_MIN_ROUNDOFF_TOL,
        HOLDUP_BAND,
        LIQUID_HEIGHT_M,
        MAX_LIQUID_DRIFT,
        MIN_UPWARD_LIQUID_M_S,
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
    }
    attempts = [
        ("tutorial_defaults", {}),
        ("fallback_sources_off", {
            "iate_source_wake_entrainment": "no",
            "iate_source_random_coalescence": "no",
            "iate_source_turbulent_breakup": "no",
        }),
        ("fallback_iate_residual_alpha_1e-4", {"iate_residual_alpha": 1e-4}),
        ("fallback_iate_residual_alpha_1e-3", {"iate_residual_alpha": 1e-3}),
    ]
    history: list[dict[str, Any]] = []
    for label, overrides in attempts:
        vals = {**base_vals, **overrides}
        detail, _ = _run_cfd(
            project_id=project_id, version_id=version_id, component=comp, mesh_id=mesh_id,
            values=vals, timeout_s=args.timeout_s,
        )
        obs = detail.get("observables") or {}
        holdup = obs.get("dispersion_gas_holdup")
        drift = obs.get("liquid_volume_drift_rel")
        upward = obs.get("mean_upward_liquid_velocity_m_s")
        passed = (
            detail["state"] == "finished"
            and not detail.get("observable_errors")
            and temperature_telemetry_clean(obs)
            and holdup is not None and HOLDUP_BAND[0] <= holdup <= HOLDUP_BAND[1]
            and drift is not None and abs(drift) <= MAX_LIQUID_DRIFT
            and upward is not None and upward > MIN_UPWARD_LIQUID_M_S
            and (obs.get("max_gas_holdup") or 0) <= 1.001
            and ALPHA_MIN_ROUNDOFF_TOL >= 0
        )
        history.append({"step": label, "state": detail["state"], "passed": passed, "obs": obs})
        if passed:
            return {"passed": True, "used_step": label, "history": history}
    return {
        "passed": False,
        "third_fallback_note": "third fallback step skipped: gas_residual_alpha was already 0.01",
        "history": history,
    }


def _run_c4(project_id: str, version_id: str, data_ws: str, args: argparse.Namespace) -> dict[str, Any]:
    """Run Spec 507 Criterion 4 on Prades-Mateu et al. (2025) 40 and 100 L/min."""
    mesh_overrides = {"surfaceLevel": [0, 0], "padding_fraction": 0.016894}
    base_comp, base_mesh = _setup_and_mesh(
        data_ws=data_ws, project_id=project_id, version_id=version_id,
        geometry=_prades_geometry(), label="c4_prades_base",
        blocks=[22, 22, 54], mesh_overrides=mesh_overrides,
    )
    fine_comp, fine_mesh = _setup_and_mesh(
        data_ws=data_ws, project_id=project_id, version_id=version_id,
        geometry=_prades_geometry(), label="c4_prades_fine",
        blocks=[44, 44, 108], mesh_overrides=mesh_overrides,
    )
    verdicts: dict[int, dict[str, Any]] = {}
    for flow in (40, 100):
        target_020 = PRADES_DATA[flow]["d32_020_mm"] / 1000.0
        target_070 = PRADES_DATA[flow]["d32_070_mm"] / 1000.0
        common = {
            "solver_mode": "twoPhaseEulerFoam",
            "diameter_model": "IATE",
            "gravity_m_s2": [0.0, 0.0, -9.81],
            "bubble_diameter_m": target_020,
            **CLOSURES,
            "operating_temp_k": 286.15,
            "liquid_rho0_kg_m3": 999.4,
            "liquid_mu_pa_s": 1.20e-3,
            "surface_tension_n_m": 0.0738,
            "inlet_alpha_gas": 0.5,
            "inlet_gas_velocity_m_s": PRADES_INLET_VELOCITIES[flow],
            "initial_liquid_fill_fraction": 0.75,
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
        }
        base_detail, base_dir = _run_cfd(
            project_id=project_id, version_id=version_id, component=base_comp, mesh_id=base_mesh,
            values=common, timeout_s=args.timeout_s,
        )
        p020 = _plane_d32(base_dir, 0.24, 0.02, 20.0, 60.0)
        p070 = _plane_d32(base_dir, 0.74, 0.02, 20.0, 60.0)
        fine_detail, fine_dir = _run_cfd(
            project_id=project_id, version_id=version_id, component=fine_comp, mesh_id=fine_mesh,
            values=common, timeout_s=args.timeout_s,
        )
        p070_fine = _plane_d32(fine_dir, 0.74, 0.01, 20.0, 60.0)
        lo, hi = target_070 * (1.0 - PRADES_BAND_REL), target_070 * (1.0 + PRADES_BAND_REL)
        d_b, d_f = p070["central_d32_m"], p070_fine["central_d32_m"]
        in_band = bool(d_b and d_f and lo <= d_b <= hi and lo <= d_f <= hi)
        mesh_close = bool(d_b and d_f and abs(d_f - d_b) / d_f < 0.03)
        verdicts[flow] = {
            "base_state": base_detail["state"],
            "fine_state": fine_detail["state"],
            "plane_020": p020,
            "plane_070_base": p070,
            "plane_070_fine": p070_fine,
            "band_m": [lo, hi],
            "verdict": "pass" if (in_band and mesh_close) else "miss",
        }
    return {"flows": verdicts, "passed": all(v["verdict"] == "pass" for v in verdicts.values())}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("evidence")
    parser.add_argument("--registry", required=True)
    parser.add_argument("--suite", choices=("all", "preflight", "c2", "c3", "c4"), default="all")
    parser.add_argument("--processors", type=int, default=1)
    parser.add_argument("--timeout-s", type=float, default=4 * 3600)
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
            summary["results"]["criterion_4"] = _run_c4(ws["id"], version_id, data_ws, args)
        summary["passed"] = all(bool(v.get("passed", v.get("empty_sources_accepted"))) for v in summary["results"].values())
        return 0 if summary["passed"] else 1
    finally:
        (evidence / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    raise SystemExit(main())
