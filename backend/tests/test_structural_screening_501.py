"""Spec 501: Closed-form structural screening engine, REST, Hermes, and 10x FEM checks."""
from __future__ import annotations

import json
import math
import sqlite3
import sys
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.main import app
from app.modules.agents.hermes import broker_mcp, provenance
from app.modules.agents.hermes.structural_screening_tool import (
    dispatch_structural_screening_read_tool,
)
from app.modules.agents.hermes.supervisor import (
    _TOOL_CAPABILITIES,
    HERMES_TOOL_ALLOWLIST,
    PRODUCTION_CAPABILITY_REGISTRY,
)
from app.modules.agents.hermes.tool_disclosure import TOOL_AREAS
from app.modules.agents.hermes.worker_shim import ADMITTED_TOOLS, pinned_config
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants, _turn_tools
from app.modules.bluecad.fem_verification_analytics import lame_open_end_bore_stresses
from app.modules.bluecad.structural_screening import (
    STANDARD_GRAVITY_M_S2,
    StructuralScreeningInput,
    evaluate_structural_screening,
)
from app.modules.materials.service import get_material, to_calculix_material
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

NOW = "2026-12-21T00:00:00+00:00"
DEADLINE = "2026-12-21T00:05:00+00:00"


def _make_ws() -> Any:
    uid = uuid4().hex[:8]
    return create_workspace(WorkspaceCreate(name=f"Screen-{uid}", slug=f"screen-{uid}"))


def _base_kwargs(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "member_orientation": "horizontal",
        "submergence_state": "fully_submerged",
        "motion_state": "stationary",
        "cross_section": "circular_uniform",
        "outer_diameter_m": 0.20,
        "wall_thickness_m": 0.010,
        "span_length_m": 4.0,
        "support_condition": "simply_supported",
        "fill_fraction": 1.0,
        "internal_fluid_density_kg_m3": 1000.0,
        "external_water_density_kg_m3": 1025.0,
        "extra_distributed_mass_kg_m": 2.0,
        "youngs_modulus_pa": 1.93e11,
        "poisson_ratio": 0.29,
        "density_kg_m3": 8000.0,
        "yield_strength_pa": 2.05e8,
        "ultimate_tensile_strength_pa": 5.15e8,
        "internal_pressure_pa": 5.0e5,
        "external_pressure_pa": 1.5e5,
        "pressure_end_condition": "closed_end",
        "safety_factor_static": 1.5,
    }
    data.update(overrides)
    return data


def _full_pass_kwargs(**overrides: Any) -> dict[str, Any]:
    data = _base_kwargs(
        wave_height_m=1.5,
        wave_period_s=7.0,
        water_depth_m=30.0,
        submergence_depth_m=5.0,
        wave_incidence="normal",
        drag_coeff_cd=1.0,
        inertia_coeff_cm=2.0,
        sn_curve_source="BS 7608 / DNV-RP-C203 Class C stainless baseline",
        sn_applicability="Seawater cathodic-protected / non-corrosive screening range",
        sn_slope_m=3.0,
        sn_reference_stress_pa=1.20e8,
        sn_reference_cycles=2.0e6,
        design_cycles=1.0e6,
    )
    data.update(overrides)
    return data


def _gate(gates: list[Any], name: str) -> Any:
    return next(g for g in gates if g.gate_name == name)


def _solve_wavelength(period_s: float, depth_m: float) -> float:
    omega = 2.0 * math.pi / period_s
    k = omega * omega / STANDARD_GRAVITY_M_S2
    for _ in range(60):
        f = k * math.tanh(k * depth_m) - omega * omega / STANDARD_GRAVITY_M_S2
        df = math.tanh(k * depth_m) + k * depth_m * (1.0 - math.tanh(k * depth_m) ** 2)
        k -= f / df
    return 2.0 * math.pi / k


def _seed_persisted_fem_run(
    connection: sqlite3.Connection,
    workspace_id: str,
    run_id: str,
    *,
    outer_d_mm: float = 200.0,
    wall_t_mm: float = 10.0,
    length_mm: float = 4000.0,
    bcs: list[dict[str, Any]] | None = None,
    loads: list[dict[str, Any]] | None = None,
    screening_case: dict[str, Any] | None = None,
    material: dict[str, Any] | None = None,
    fem_summary: dict[str, Any] | None = None,
    include_spec_artifact: bool = True,
) -> None:
    cand_id = f"cand-{run_id}"
    att_id = f"att-{run_id}"
    spec_art_id = f"spec-{run_id}"
    fem_art_id = f"fem-art-{run_id}"
    ev_id = f"ev-{run_id}"

    if include_spec_artifact:
        spec_doc = {
            "spec_version": "bluecad_geometry_spec_v0_1",
            "spec_id": "sha256:" + "0" * 64,
            "parts": [
                {
                    "part_id": "pipe1",
                    "kind": "tube_run",
                    "params": {
                        "outer_d": outer_d_mm,
                        "wall_t": wall_t_mm,
                        "length": length_mm,
                    },
                }
            ],
            "connections": [],
        }
        spec_path = build_paths().artifacts_dir / workspace_id / "bluecad" / spec_art_id / "spec.json"
        spec_path.parent.mkdir(parents=True, exist_ok=True)
        spec_path.write_text(json.dumps(spec_doc), encoding="utf-8")
        connection.execute(
            """
            INSERT INTO artifacts (
                id, workspace_id, filename, stored_path, artifact_type, mime_type,
                sha256, source_ref, status, created_at
            ) VALUES (?, ?, 'spec.json', ?, 'bluecad_spec', 'application/json', ?, NULL, 'registered', ?)
            """,
            (spec_art_id, workspace_id, str(spec_path), "a" * 64, NOW),
        )

    connection.execute(
        """
        INSERT INTO bluecad_candidates (
            id, workspace_id, brief_text, brief_digest, status, spec_artifact_id,
            origin, loop_config_json, created_at, updated_at
        ) VALUES (?, ?, 'pipe', ?, 'valid', ?, 'template', '{}', ?, ?)
        """,
        (cand_id, workspace_id, "sha256:" + "b" * 64, spec_art_id if include_spec_artifact else None, NOW, NOW),
    )
    connection.execute(
        """
        INSERT INTO bluecad_attempts (
            id, candidate_id, attempt_no, route_class, proposal_outcome,
            build_outcome, validation_verdict, spec_artifact_id, started_at, finished_at
        ) VALUES (?, ?, 1, 'auto', 'ok', 'pass', 'pass', ?, ?, ?)
        """,
        (att_id, cand_id, spec_art_id if include_spec_artifact else None, NOW, NOW),
    )

    analysis_spec = {
        "schema_version": "bluecad_analysis_spec_v0_1",
        "analysis_id": f"an-{run_id}",
        "analysis_type": "static",
        "material": material
        or {
            "name": "AISI_316L",
            "E": 193000.0,
            "nu": 0.29,
            "rho": 8.0e-9,
            "yield_strength": 205.0,
        },
        "bcs": bcs
        if bcs is not None
        else [
            {"port_label": "pipe1.port_a", "kind": "fixed"},
            {"port_label": "pipe1.port_b", "kind": "fixed"},
        ],
        "loads": loads
        if loads is not None
        else [{"port_label": "pipe1.bore", "type": "pressure", "pressure": 0.5}],
        "mesh": {"target_size": 5.0},
        "pass_criteria": [{"metric": "max_von_mises", "op": "<=", "value": 200.0}],
    }
    if screening_case is not None:
        analysis_spec["screening_case"] = screening_case

    connection.execute(
        """
        INSERT INTO simulation_runs (
            id, workspace_id, model_version_id, run_label, status,
            input_payload, parameter_payload, output_payload,
            started_at, completed_at, created_at, notes
        ) VALUES (?, ?, NULL, ?, 'completed', ?, ?, '{}', ?, ?, ?, 'test fem')
        """,
        (
            run_id,
            workspace_id,
            f"CalculiX-{run_id}",
            json.dumps({"candidate_id": cand_id, "attempt_id": att_id}),
            json.dumps(analysis_spec),
            NOW,
            NOW,
            NOW,
        ),
    )

    fem_payload = {
        "result_summary": fem_summary
        or {
            "schema_version": "bluecad_result_summary_v0_1",
            "verdict": "pass",
            "errors": [],
            "solver": {"tool_id": "calculix", "version": "2.21", "returncode": 0},
            "analysis_type": "static",
            "max_displacement": {"node_id": 1, "value": 0.01},
            "max_von_mises": {"element_id": 1, "node_id": 1, "value": 10.0},
        },
        "report": None,
    }
    fem_path = build_paths().artifacts_dir / workspace_id / "bluecad" / fem_art_id / "fem_result.json"
    fem_path.parent.mkdir(parents=True, exist_ok=True)
    fem_path.write_text(json.dumps(fem_payload), encoding="utf-8")
    connection.execute(
        """
        INSERT INTO artifacts (
            id, workspace_id, filename, stored_path, artifact_type, mime_type,
            sha256, source_ref, status, created_at
        ) VALUES (?, ?, 'fem_result.json', ?, 'bluecad_sim_report', 'application/json', ?, NULL, 'registered', ?)
        """,
        (fem_art_id, workspace_id, str(fem_path), "c" * 64, NOW),
    )
    connection.execute(
        """
        INSERT INTO evidence_records (
            id, workspace_id, kind, verdict, metrics_json, source_run_id,
            candidate_id, attempt_id, report_artifact_id, created_at
        ) VALUES (?, ?, 'fem_static_v0', 'pass', '{}', ?, ?, ?, ?, ?)
        """,
        (ev_id, workspace_id, run_id, cand_id, att_id, fem_art_id, NOW),
    )
    connection.commit()


def test_independent_textbook_benchmarks_all_subchecks() -> None:
    """Independently derived textbook formulas match all sub-checks within 1e-6 rel tol."""
    inp = StructuralScreeningInput(**_full_pass_kwargs())
    res = evaluate_structural_screening(inp)

    d_o = 0.20
    t = 0.010
    r_o = 0.10
    r_i = 0.09
    l_m = 4.0
    e_pa = 1.93e11
    nu = 0.29
    rho_m = 8000.0
    p_i = 5.0e5
    p_o = 1.5e5

    # 1. Ring (Lame + closed_end + Roark)
    denom = r_o**2 - r_i**2
    exp_st_i = (p_i * (r_o**2 + r_i**2) - 2.0 * p_o * r_o**2) / denom
    exp_sr_i = -p_i
    exp_sz_closed = (p_i * r_i**2 - p_o * r_o**2) / denom
    exp_p_cr = 2.0 * e_pa / (1.0 - nu**2) * (t / d_o) ** 3

    assert res.ring.status == "pass"
    assert math.isclose(res.ring.sigma_theta_inner_pa, exp_st_i, rel_tol=1e-9)
    assert math.isclose(res.ring.sigma_r_inner_pa, exp_sr_i, rel_tol=1e-9)
    assert math.isclose(res.ring.sigma_z_pressure_pa, exp_sz_closed, rel_tol=1e-9)
    assert math.isclose(res.ring.roark_critical_collapse_pressure_pa or 0.0, exp_p_cr, rel_tol=1e-9)

    # Cross-check against bluecad lame_open_end_bore_stresses in mm/MPa
    open_res = evaluate_structural_screening(
        StructuralScreeningInput(**_full_pass_kwargs(external_pressure_pa=0.0, pressure_end_condition="open_end"))
    )
    lame_ref = lame_open_end_bore_stresses(inner_radius_mm=90.0, outer_radius_mm=100.0, pressure_mpa=0.5)
    assert open_res.ring.sigma_z_pressure_pa == 0.0
    assert math.isclose(open_res.ring.sigma_theta_inner_pa, lame_ref["sigma_theta_mpa"] * 1e6, rel_tol=1e-9)
    assert math.isclose(open_res.ring.sigma_r_inner_pa, lame_ref["sigma_r_mpa"] * 1e6, rel_tol=1e-9)

    # 2. Weight & Buoyancy
    a_s = math.pi * (r_o**2 - r_i**2)
    a_b = math.pi * r_i**2
    a_o = math.pi * r_o**2
    exp_w_dry = rho_m * a_s * STANDARD_GRAVITY_M_S2
    exp_w_fluid = 1.0 * 1000.0 * a_b * STANDARD_GRAVITY_M_S2
    exp_w_extra = 2.0 * STANDARD_GRAVITY_M_S2
    exp_w_tot = exp_w_dry + exp_w_fluid + exp_w_extra
    exp_b = 1025.0 * a_o * STANDARD_GRAVITY_M_S2
    exp_q_net = exp_w_tot - exp_b

    assert res.weight_and_buoyancy.status == "pass"
    assert math.isclose(res.weight_and_buoyancy.dry_weight_n_m, exp_w_dry, rel_tol=1e-9)
    assert math.isclose(res.weight_and_buoyancy.total_weight_n_m, exp_w_tot, rel_tol=1e-9)
    assert math.isclose(res.weight_and_buoyancy.buoyancy_n_m, exp_b, rel_tol=1e-9)
    assert math.isclose(res.weight_and_buoyancy.net_vertical_load_n_m, exp_q_net, rel_tol=1e-9)
    assert math.isclose(res.weight_and_buoyancy.buoyancy_to_weight_ratio, exp_b / exp_w_tot, rel_tol=1e-9)

    # 3. Static bending across all 3 support conditions
    i_m4 = math.pi * (r_o**4 - r_i**4) / 4.0
    z_m3 = i_m4 / r_o
    q_s = abs(exp_q_net)
    assert res.static_bending.status == "pass"
    assert math.isclose(res.static_bending.max_bending_moment_n_m or 0.0, q_s * l_m**2 / 8.0, rel_tol=1e-9)
    assert math.isclose(
        res.static_bending.max_deflection_m or 0.0, 5.0 * q_s * l_m**4 / (384.0 * e_pa * i_m4), rel_tol=1e-9
    )
    assert math.isclose(res.static_bending.max_bending_stress_pa or 0.0, (q_s * l_m**2 / 8.0) / z_m3, rel_tol=1e-9)

    fixed_res = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs(support_condition="fixed_fixed")))
    assert math.isclose(fixed_res.static_bending.max_bending_moment_n_m or 0.0, q_s * l_m**2 / 12.0, rel_tol=1e-9)
    assert math.isclose(fixed_res.static_bending.max_deflection_m or 0.0, q_s * l_m**4 / (384.0 * e_pa * i_m4), rel_tol=1e-9)

    cant_res = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs(support_condition="cantilever")))
    assert math.isclose(cant_res.static_bending.max_bending_moment_n_m or 0.0, q_s * l_m**2 / 2.0, rel_tol=1e-9)
    assert math.isclose(cant_res.static_bending.max_deflection_m or 0.0, q_s * l_m**4 / (8.0 * e_pa * i_m4), rel_tol=1e-9)

    # 4. Airy wave & Morison bound
    lam = _solve_wavelength(7.0, 30.0)
    k = 2.0 * math.pi / lam
    omega = 2.0 * math.pi / 7.0
    assert math.isclose(STANDARD_GRAVITY_M_S2 * k * math.tanh(k * 30.0), omega**2, rel_tol=1e-9)
    u_max = (math.pi * 1.5 / 7.0) * math.cosh(k * 25.0) / math.sinh(k * 30.0)
    a_max = omega * u_max
    q_d = 0.5 * 1025.0 * 1.0 * d_o * u_max**2
    q_i = 1025.0 * 2.0 * (math.pi * d_o**2 / 4.0) * a_max
    q_wb = abs(q_d) + abs(q_i)
    m_wb = q_wb * l_m**2 / 8.0
    sig_wb = m_wb / z_m3

    assert res.wave_bending.status == "pass"
    assert "conservative absolute bound" in res.wave_bending.conservative_bound_label.lower()
    assert "not a simultaneous physical peak" in res.wave_bending.conservative_bound_label.lower()
    assert math.isclose(res.wave_bending.wavelength_m or 0.0, lam, rel_tol=1e-7)
    assert math.isclose(res.wave_bending.q_wave_bound_n_m or 0.0, q_wb, rel_tol=1e-7)
    assert math.isclose(res.wave_bending.cyclic_bending_stress_amplitude_pa or 0.0, sig_wb, rel_tol=1e-7)

    # 5. Combined von Mises & Basquin + Goodman
    assert res.static_utilisation.status == "pass"
    assert res.cyclic_utilisation.status == "pass"
    sig_m = max(0.0, exp_sz_closed + (q_s * l_m**2 / 8.0) / z_m3)
    sig_ar = sig_wb / (1.0 - sig_m / 5.15e8)
    s_allow = 1.20e8 * (2.0e6 / 1.0e6) ** (1.0 / 3.0)
    assert math.isclose(res.cyclic_utilisation.goodman_equivalent_stress_pa or 0.0, sig_ar, rel_tol=1e-7)
    assert math.isclose(res.cyclic_utilisation.allowable_amplitude_at_design_cycles_pa or 0.0, s_allow, rel_tol=1e-7)
    assert math.isclose(res.cyclic_utilisation.stress_utilisation_ratio or 0.0, sig_ar / s_allow, rel_tol=1e-7)
    assert res.overall_verdict == "pass"
    assert res.recommendation == "proceed_to_fem"

    # Fatigue slope supplied via fatigue_strength_exponent_b = -1/3 matches sn_slope_m = 3.0
    b_res = evaluate_structural_screening(
        StructuralScreeningInput(**_full_pass_kwargs(sn_slope_m=None, fatigue_strength_exponent_b=-1.0 / 3.0))
    )
    assert math.isclose(
        b_res.cyclic_utilisation.stress_utilisation_ratio or 0.0,
        res.cyclic_utilisation.stress_utilisation_ratio or 0.0,
        rel_tol=1e-9,
    )


def test_validity_gate_boundaries_inside_on_outside() -> None:
    """Every source-backed gate passes inside/on (>=, <=) or fails on/outside (<) deterministically."""
    # 1. Ring D/t >= 10.0
    for dt, expect in ((10.05, True), (10.0, True), (9.95, False)):
        t = 0.20 / dt
        r = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs(wall_thickness_m=t)))
        assert _gate(r.ring.gates, "ring_thin_wall_d_over_t").passed is expect
        if not expect:
            assert r.ring.status == "not_evaluated"
            assert r.overall_verdict != "pass"

    # 2. Ring & Beam L/D >= 10.0
    for ld, expect in ((10.05, True), (10.0, True), (9.95, False)):
        r = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs(span_length_m=0.20 * ld)))
        assert _gate(r.ring.gates, "ring_long_span_l_over_d").passed is expect
        assert _gate(r.static_bending.gates, "beam_slenderness_l_over_d").passed is expect
        if not expect:
            assert r.ring.status == "not_evaluated"
            assert r.static_bending.status == "not_evaluated"
            assert r.overall_verdict != "pass"

    # 3. Ring elastic limit |sigma_theta| < sigma_y (strict inequality)
    r_o, r_i = 0.10, 0.09
    factor = (r_o**2 + r_i**2) / (r_o**2 - r_i**2)
    sy = 2.05e8
    for ratio, expect in ((0.999, True), (1.0, False), (1.001, False)):
        p_i = ratio * sy / factor
        r = evaluate_structural_screening(
            StructuralScreeningInput(**_full_pass_kwargs(internal_pressure_pa=p_i, external_pressure_pa=0.0))
        )
        assert _gate(r.ring.gates, "ring_elastic_limit").passed is expect
        if not expect:
            assert r.ring.status == "not_evaluated"
            assert r.overall_verdict != "pass"

    # 4. Static bending small deflection delta/L <= 0.02 (tune E to hit boundary cleanly)
    ref = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs()))
    q_s = ref.weight_and_buoyancy.net_vertical_load_n_m
    i_m4 = ref.static_bending.second_moment_of_area_m4
    l_m = 4.0
    e_boundary = 5.0 * abs(q_s) * l_m**3 / (384.0 * 0.02 * i_m4)
    for scale, expect in ((1.01, True), (1.0, True), (0.99, False)):
        r = evaluate_structural_screening(
            StructuralScreeningInput(**_full_pass_kwargs(youngs_modulus_pa=e_boundary * scale))
        )
        assert _gate(r.static_bending.gates, "beam_small_deflection_delta_over_l").passed is expect
        if not expect:
            assert r.static_bending.status == "not_evaluated"
            assert r.overall_verdict != "pass"

    # 5. Airy steepness H/lambda <= 0.05
    lam = _solve_wavelength(7.0, 30.0)
    for steep, expect in ((0.0499, True), (0.05, True), (0.0501, False)):
        r = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs(wave_height_m=steep * lam)))
        assert _gate(r.wave_bending.gates, "airy_wave_steepness").passed is expect
        if not expect:
            assert r.wave_bending.status == "not_evaluated"

    # 6. Airy relative depth d/lambda >= 0.05 (use T=20s and adjust depth)
    # Solve d where d / lambda(20s, d) == 0.05 -> kd = 2*pi*0.05 = 0.1*pi
    kd_exact = 0.1 * math.pi
    omega20 = 2.0 * math.pi / 20.0
    k_exact = omega20**2 / (STANDARD_GRAVITY_M_S2 * math.tanh(kd_exact))
    d_exact = math.nextafter(kd_exact / k_exact, math.inf)
    for d_val, expect in ((d_exact * 1.005, True), (d_exact, True), (d_exact * 0.995, False)):
        r = evaluate_structural_screening(
            StructuralScreeningInput(
                **_full_pass_kwargs(
                    wave_height_m=0.5,
                    wave_period_s=20.0,
                    water_depth_m=d_val,
                    submergence_depth_m=1.0,
                )
            )
        )
        assert _gate(r.wave_bending.gates, "airy_relative_depth").passed is expect

    # 7. Airy non-breaking H/d <= 0.55
    for hd, expect in ((0.549, True), (0.55, True), (0.551, False)):
        r = evaluate_structural_screening(
            StructuralScreeningInput(
                **_full_pass_kwargs(wave_height_m=hd * 10.0, wave_period_s=15.0, water_depth_m=10.0, submergence_depth_m=5.0)
            )
        )
        assert _gate(r.wave_bending.gates, "airy_non_breaking_depth").passed is expect

    # 8. Morison D/lambda <= 0.2
    for dl, expect in ((0.199, True), (0.2, True), (0.201, False)):
        d_test = dl * lam
        r = evaluate_structural_screening(
            StructuralScreeningInput(
                **_full_pass_kwargs(
                    outer_diameter_m=d_test,
                    wall_thickness_m=d_test / 20.0,
                    span_length_m=d_test * 12.0,
                )
            )
        )
        assert _gate(r.wave_bending.gates, "morison_slenderness_d_over_lambda").passed is expect

    # 9. Morison KC >= 2.0 (tune H linearly since u_max is proportional to H)
    lam7 = _solve_wavelength(7.0, 30.0)
    k7 = 2.0 * math.pi / lam7
    h_kc2 = (2.0 * 0.20 / 7.0) * (7.0 / math.pi) * math.sinh(k7 * 30.0) / math.cosh(k7 * 25.0)
    for scale, expect in ((1.005, True), (1.0, True), (0.995, False)):
        r = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs(wave_height_m=h_kc2 * scale)))
        assert _gate(r.wave_bending.gates, "morison_keulegan_carpenter").passed is expect

    # 10. Morison Re >= 1e4 (tune kinematic viscosity)
    u_ref = ref.wave_bending.orbital_velocity_max_m_s or 1.0
    nu_re_1e4 = u_ref * 0.20 / 1.0e4
    for scale, expect in ((0.995, True), (1.0, True), (1.005, False)):
        r = evaluate_structural_screening(
            StructuralScreeningInput(**_full_pass_kwargs(water_kinematic_viscosity_m2_s=nu_re_1e4 * scale))
        )
        assert _gate(r.wave_bending.gates, "morison_reynolds").passed is expect

    # 11. S-N cycle bounds (default 1e3 .. 1e7) and Goodman mean-stress < UTS
    for cyc, lo_exp, hi_exp in (
        (999.0, False, True),
        (1000.0, True, True),
        (1.0e7, True, True),
        (1.001e7, True, False),
    ):
        r = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs(design_cycles=cyc)))
        assert _gate(r.cyclic_utilisation.gates, "sn_cycle_lower_bound").passed is lo_exp
        assert _gate(r.cyclic_utilisation.gates, "sn_cycle_upper_bound").passed is hi_exp
        if not (lo_exp and hi_exp):
            assert r.cyclic_utilisation.status == "not_evaluated"
            assert r.overall_verdict != "pass"

    uts = 5.15e8
    for ratio, expect in ((0.999, True), (1.0, False), (1.001, False)):
        r = evaluate_structural_screening(
            StructuralScreeningInput(**_full_pass_kwargs(cyclic_mean_stress_pa=ratio * uts))
        )
        assert _gate(r.cyclic_utilisation.gates, "goodman_mean_stress_bound").passed is expect
        if not expect:
            assert r.cyclic_utilisation.status == "not_evaluated"


def test_fail_closed_missing_wave_or_fatigue_prevents_overall_pass() -> None:
    """Missing wave or S-N/UTS/cycle history fails closed as not_evaluated and blocks overall pass."""
    no_wave = evaluate_structural_screening(StructuralScreeningInput(**_base_kwargs()))
    assert no_wave.ring.status == "pass"
    assert no_wave.static_bending.status == "pass"
    assert no_wave.static_utilisation.status == "pass"
    assert no_wave.wave_bending.status == "not_evaluated"
    assert no_wave.cyclic_utilisation.status == "not_evaluated"
    assert no_wave.overall_verdict == "not_evaluated"
    assert no_wave.recommendation == "resolve_unvalidated_assumptions"

    # Wave present, fatigue omitted -> cyclic not_evaluated ("manca il dato") blocks overall pass
    no_fatigue = evaluate_structural_screening(
        StructuralScreeningInput(
            **_base_kwargs(
                wave_height_m=1.5,
                wave_period_s=7.0,
                water_depth_m=30.0,
                submergence_depth_m=5.0,
                drag_coeff_cd=1.0,
                inertia_coeff_cm=2.0,
            )
        )
    )
    assert no_fatigue.wave_bending.status == "pass"
    assert no_fatigue.cyclic_utilisation.status == "not_evaluated"
    assert "manca il dato" in (no_fatigue.cyclic_utilisation.reason or "")
    assert no_fatigue.overall_verdict == "not_evaluated"

    # Fatigue without UTS or without sn_curve_source/applicability -> not_evaluated
    no_uts = evaluate_structural_screening(
        StructuralScreeningInput(**_full_pass_kwargs(ultimate_tensile_strength_pa=None))
    )
    assert no_uts.cyclic_utilisation.status == "not_evaluated"
    assert no_uts.overall_verdict != "pass"

    no_src = evaluate_structural_screening(
        StructuralScreeningInput(**_full_pass_kwargs(sn_curve_source="   "))
    )
    assert no_src.cyclic_utilisation.status == "not_evaluated"
    assert no_src.overall_verdict != "pass"


def test_materials_library_resolution_and_calculix_si_to_mm_n_s() -> None:
    """Resolve Spec 500 material card and verify exact SI <-> mm-N-s conversion against to_calculix_material."""
    initialize_storage()
    with open_sqlite_connection() as conn:
        ws = _make_ws()
        card = get_material(conn, ws.id, "aisi-316l")
        ccx_expected = to_calculix_material(card)

    with TestClient(app) as client:
        resp = client.post(
            f"/workspaces/{ws.id}/bluecad/structural-screening",
            json=_full_pass_kwargs(
                material_id="aisi-316l",
                youngs_modulus_pa=None,
                poisson_ratio=None,
                density_kg_m3=None,
                yield_strength_pa=None,
                ultimate_tensile_strength_pa=None,
            ),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["material"]["mode"] == "materials_library"
        assert body["material"]["material_id"] == "aisi-316l"
        assert body["material"]["calculix_mm_n_s"] == ccx_expected
        assert math.isclose(body["material"]["youngs_modulus_pa"], ccx_expected["E"] * 1e6, rel_tol=1e-12)
        assert math.isclose(body["material"]["density_kg_m3"], ccx_expected["rho"] * 1e12, rel_tol=1e-12)
        assert math.isclose(body["material"]["yield_strength_pa"], ccx_expected["yield_strength"] * 1e6, rel_tol=1e-12)
        # UTS pulled from Spec 500 card automatically
        assert math.isclose(body["material"]["ultimate_tensile_strength_pa"], 5.15e8, rel_tol=1e-12)
        assert body["overall_verdict"] == "pass"

        # borosilicate-glass lacks yield_strength in Spec 500 seed -> fails closed (422) without inventing defaults
        bad_mat = client.post(
            f"/workspaces/{ws.id}/bluecad/structural-screening",
            json=_full_pass_kwargs(
                material_id="borosilicate-glass",
                youngs_modulus_pa=None,
                poisson_ratio=None,
                density_kg_m3=None,
                yield_strength_pa=None,
                ultimate_tensile_strength_pa=None,
            ),
        )
        assert bad_mat.status_code == 422


def test_fem_x10_check_matched_edge_cases_and_fail_closed_negatives() -> None:
    """Verify workspace-scoped FEM 10x cross-check, exact 10x/zero edges, and strict negative guards."""
    initialize_storage()
    ws = _make_ws()
    other_ws = _make_ws()

    # BLUECAD v0 FEM applies only bore pressure (no gravity, no end caps), so a
    # matched screening case is open-ended, has no external pressure and no net
    # line load. Exact dyadic dimensions make the net load exactly zero:
    # D=0.50, t=0.03125 -> 8000*(r_o^2 - r_i^2) == 1875.0*r_o^2.
    base_case = _base_kwargs(
        material_id="aisi-316l",
        youngs_modulus_pa=None,
        poisson_ratio=None,
        density_kg_m3=None,
        yield_strength_pa=None,
        ultimate_tensile_strength_pa=None,
        support_condition="fixed_fixed",
        outer_diameter_m=0.50,
        wall_thickness_m=0.03125,
        span_length_m=5.0,
        fill_fraction=0.0,
        extra_distributed_mass_kg_m=0.0,
        external_water_density_kg_m3=1875.0,
        external_pressure_pa=0.0,
        pressure_end_condition="open_end",
    )
    est_res = evaluate_structural_screening(
        StructuralScreeningInput(**{**base_case, "material_id": None, "youngs_modulus_pa": 1.93e11, "poisson_ratio": 0.29, "density_kg_m3": 8000.0, "yield_strength_pa": 2.05e8})
    )
    assert est_res.static_bending.distributed_load_n_m == 0.0
    est_inner_top_pa = est_res.static_utilisation.locations_von_mises_pa["inner_top"]
    est_inner_top_mpa = est_inner_top_pa / 1.0e6

    matching_case_meta = {
        "internal_pressure_pa": 5.0e5,
        "external_pressure_pa": 0.0,
        "pressure_end_condition": "open_end",
        "wave_included": False,
        "support_condition": "fixed_fixed",
    }
    geom = {"outer_d_mm": 500.0, "wall_t_mm": 31.25, "length_mm": 5000.0}

    with open_sqlite_connection() as conn:
        # 1. Matched run (within 10x)
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-match",
            **geom,
            screening_case=matching_case_meta,
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": est_inner_top_mpa * 1.2},
                    {"location": "outer_top", "stress_measure": "von_mises", "value_mpa": 1.0},
                ],
            },
        )
        # 2. Exact 10.0x boundary -> False
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-exact-10x",
            **geom,
            screening_case=matching_case_meta,
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": est_inner_top_mpa * 10.0}
                ],
            },
        )
        # 3. Over 10x -> True
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-over-10x",
            **geom,
            screening_case=matching_case_meta,
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": est_inner_top_mpa * 10.05}
                ],
            },
        )
        # 4. Global-only peak without sample_location -> not_evaluated
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-global-only",
            **geom,
            screening_case=matching_case_meta,
        )
        # 5. Mismatched geometry -> not_evaluated
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-bad-geom",
            outer_d_mm=250.0,
            wall_t_mm=31.25,
            length_mm=5000.0,
            screening_case=matching_case_meta,
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": est_inner_top_mpa}
                ],
            },
        )
        # 6. Cross-workspace run -> not_evaluated
        _seed_persisted_fem_run(
            conn,
            other_ws.id,
            "run-other-ws",
            **geom,
            screening_case=matching_case_meta,
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": est_inner_top_mpa}
                ],
            },
        )
        # 7. Zero FEM stress when estimate > 0 -> ratio=None, discrepancy_over_10x=True
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-zero-fem",
            **geom,
            screening_case=matching_case_meta,
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": 0.0}
                ],
            },
        )
        # 8. Zero estimate vs zero FEM (equal densities -> net_vertical_load = 0, P=0 -> 0 stress)
        zero_case_meta = {
            "internal_pressure_pa": 0.0,
            "external_pressure_pa": 0.0,
            "pressure_end_condition": "open_end",
            "wave_included": False,
            "support_condition": "fixed_fixed",
        }
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-zero-zero",
            outer_d_mm=500.0,
            wall_t_mm=31.25,
            length_mm=5000.0,
            loads=[{"port_label": "pipe1.bore", "type": "pressure", "pressure": 0.0}],
            screening_case=zero_case_meta,
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": 0.0}
                ],
            },
        )
        # 9. Descriptive metadata claims a load case the solver did not run
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-meta-lies-load",
            **geom,
            screening_case={**matching_case_meta, "external_pressure_pa": 1.0e5, "pressure_end_condition": "closed_end"},
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": est_inner_top_mpa}
                ],
            },
        )
        # 11. Malformed screening_case metadata fails closed instead of crashing
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-meta-not-object",
            **geom,
            screening_case="x",  # type: ignore[arg-type]
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": est_inner_top_mpa}
                ],
            },
        )
        # 10. Support metadata contradicts the actual boundary conditions
        _seed_persisted_fem_run(
            conn,
            ws.id,
            "run-meta-lies-support",
            **geom,
            bcs=[{"port_label": "pipe1.port_a", "kind": "fixed"}],
            screening_case=matching_case_meta,
            fem_summary={
                "schema_version": "bluecad_result_summary_v0_1",
                "verdict": "pass",
                "analysis_type": "static",
                "sampled_locations": [
                    {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": est_inner_top_mpa}
                ],
            },
        )

    with TestClient(app) as client:
        r_match = client.post(
            f"/workspaces/{ws.id}/bluecad/structural-screening",
            json={**base_case, "fem_comparison": {"run_id": "run-match", "sample_location": "inner_top"}},
        )
        assert r_match.status_code == 200
        fx = r_match.json()["fem_x10_check"]
        assert fx["status"] == "pass"
        assert fx["discrepancy_over_10x"] is False
        assert math.isclose(fx["ratio"], 1.2, rel_tol=1e-6)
        assert all(fx["metadata_checks"].values())

        r_exact = client.post(
            f"/workspaces/{ws.id}/bluecad/structural-screening",
            json={**base_case, "fem_comparison": {"run_id": "run-exact-10x", "sample_location": "inner_top"}},
        ).json()["fem_x10_check"]
        assert math.isclose(r_exact["ratio"], 10.0, rel_tol=1e-9)
        assert r_exact["discrepancy_over_10x"] is False
        assert r_exact["status"] == "pass"

        r_over = client.post(
            f"/workspaces/{ws.id}/bluecad/structural-screening",
            json={**base_case, "fem_comparison": {"run_id": "run-over-10x", "sample_location": "inner_top"}},
        ).json()["fem_x10_check"]
        assert r_over["discrepancy_over_10x"] is True
        assert r_over["status"] == "warning"

        for bad_run_id in (
            "run-global-only", "run-bad-geom", "run-other-ws", "nonexistent-run",
            "run-meta-lies-load", "run-meta-lies-support", "run-meta-not-object",
        ):
            res_bad = client.post(
                f"/workspaces/{ws.id}/bluecad/structural-screening",
                json={**base_case, "fem_comparison": {"run_id": bad_run_id}},
            ).json()
            assert res_bad["fem_x10_check"]["status"] == "not_evaluated"
            assert res_bad["overall_verdict"] != "pass"

        r_zero_fem = client.post(
            f"/workspaces/{ws.id}/bluecad/structural-screening",
            json={**base_case, "fem_comparison": {"run_id": "run-zero-fem", "sample_location": "inner_top"}},
        ).json()["fem_x10_check"]
        assert r_zero_fem["ratio"] is None
        assert r_zero_fem["discrepancy_over_10x"] is True
        assert r_zero_fem["status"] == "warning"

        # 0 estimate vs 0 FEM -> ratio = 1.0, discrepancy_over_10x = False
        # Exact IEEE-754 dyadic dimensions: D=0.50, t=0.03125 (r_o=0.25, r_i=0.21875),
        # so 8000*(r_o^2 - r_i^2) == 1875.0*r_o^2 with zero rounding residual.
        r_zz = client.post(
            f"/workspaces/{ws.id}/bluecad/structural-screening",
            json={
                **base_case,
                "internal_pressure_pa": 0.0,
                "fem_comparison": {"run_id": "run-zero-zero", "sample_location": "inner_top"},
            },
        ).json()["fem_x10_check"]
        assert r_zz["screening_estimate_pa"] == 0.0
        assert r_zz["fem_peak_pa"] == 0.0
        assert r_zz["ratio"] == 1.0
        assert r_zz["discrepancy_over_10x"] is False
        assert r_zz["status"] == "pass"

        # Forged caller peak stress or match flags strictly rejected (422)
        for forged in (
            {"run_id": "run-match", "peak_stress_mpa": 10.0},
            {"run_id": "run-match", "geometry_match": True},
            {"run_id": "run-match", "load_case_match": True},
            {"run_id": "run-match", "support_match": True},
            {"run_id": "run-match", "location_match": True},
        ):
            r_forged = client.post(
                f"/workspaces/{ws.id}/bluecad/structural-screening",
                json={**base_case, "fem_comparison": forged},
            )
            assert r_forged.status_code == 422


def test_invalid_inputs_rejected() -> None:
    """Reject 2*t >= D, non-positive/non-finite dimensions, partial waves, and unsupported domain literals."""
    bad_cases: list[dict[str, Any]] = [
        _base_kwargs(wall_thickness_m=0.10),  # 2*t == D
        _base_kwargs(wall_thickness_m=0.11),  # 2*t > D
        _base_kwargs(outer_diameter_m=0.0),
        _base_kwargs(span_length_m=-1.0),
        _base_kwargs(outer_diameter_m=float("nan")),
        _base_kwargs(member_orientation="vertical"),
        _base_kwargs(submergence_state="partially_submerged"),
        _base_kwargs(motion_state="moving"),
        _base_kwargs(cross_section="rectangular"),
        _base_kwargs(wave_height_m=1.5),  # partial wave inputs
        _full_pass_kwargs(wave_incidence="oblique"),
    ]
    for bad in bad_cases:
        with pytest.raises((ValidationError, ValueError)):
            StructuralScreeningInput(**bad)


def test_rest_and_hermes_tool_parity_and_wiring() -> None:
    """REST endpoint and Hermes jarvis_structural_screening_read produce identical deterministic payloads."""
    initialize_storage()
    ws = _make_ws()

    # Hermes wiring checks
    tool_names = {t["name"] for t in broker_mcp._TOOLS}
    assert "jarvis_structural_screening_read" in tool_names
    assert "mcp__jarvis__jarvis_structural_screening_read" in HERMES_TOOL_ALLOWLIST
    assert "mcp__jarvis__jarvis_structural_screening_read" in ADMITTED_TOOLS
    assert _TOOL_CAPABILITIES["jarvis_structural_screening_read"] == "jarvis.structural_screening_read"
    assert "jarvis_structural_screening_read" in set(TOOL_AREAS["cad_fem"]["tools"])
    reg_caps = {cap.capability_id for cap in PRODUCTION_CAPABILITY_REGISTRY.for_route("ai-threads")}
    assert "jarvis.structural_screening_read" in reg_caps
    mcp_include = set(pinned_config("http://127.0.0.1:1/v1", "key", "model")["mcp_servers"]["jarvis"]["tools"]["include"])
    assert "jarvis_structural_screening_read" in mcp_include
    assert "jarvis_structural_screening_read" in provenance._READ_TOOL_NAMES
    sref, route = provenance.derive_source_ref_and_route("jarvis_structural_screening_read", "call-501", {})
    assert sref == "structural_screening:call-501" and route == "/design/project"

    from app.modules.agents.hermes.supervisor import HermesSupervisor

    worker = HermesSupervisor(sys.executable)
    brief = SurfaceBrief(
        surface="none",
        route_id="design-mechanics",
        workspace_id=ws.id,
        summary="Mechanics",
        text="",
        digest="sha256:" + "0" * 64,
    )
    grant_text = _install_surface_grants(
        worker,
        ws.id,
        "thread-501",
        SurfaceRef(route_id="design-mechanics"),
        brief,
        question="Run pre-FEM structural screening for bending and buckling",
    )
    assert "jarvis_structural_screening_read" in grant_text
    assert "mcp__jarvis__jarvis_structural_screening_read" in _turn_tools(
        "none", "Run pre-FEM structural screening for bending and buckling"
    )

    payload = _full_pass_kwargs(
        material_id="aisi-316l",
        youngs_modulus_pa=None,
        poisson_ratio=None,
        density_kg_m3=None,
        yield_strength_pa=None,
        ultimate_tensile_strength_pa=None,
    )

    with TestClient(app) as client:
        rest_res = client.post(f"/workspaces/{ws.id}/bluecad/structural-screening", json=payload)
        assert rest_res.status_code == 200
        rest_json = rest_res.json()

    call = StructuredToolCall(
        call_id="call-501",
        capability_id="jarvis.structural_screening_read",
        grant_id="grant-501",
        correlation_id="corr-501",
        requested_at=NOW,
        deadline_at=DEADLINE,
        arguments={k: v for k, v in payload.items() if v is not None},
    )
    hermes_json, err = dispatch_structural_screening_read_tool(call, ws.id, "")
    assert err == ""
    assert hermes_json == rest_json

    # Hermes rejects forged FEM match flags cleanly
    bad_call = StructuredToolCall(
        call_id="call-501-bad",
        capability_id="jarvis.structural_screening_read",
        grant_id="grant-501",
        correlation_id="corr-501",
        requested_at=NOW,
        deadline_at=DEADLINE,
        arguments={**{k: v for k, v in payload.items() if v is not None}, "fem_comparison": {"run_id": "x", "geometry_match": True}},
    )
    bad_res, bad_err = dispatch_structural_screening_read_tool(bad_call, ws.id, "")
    assert bad_res is None and bad_err == "invalid_arguments"


def test_deep_water_airy_wave_no_overflow() -> None:
    """Deep-water wave (k*d > 700) evaluates without cosh/sinh OverflowError."""
    res = evaluate_structural_screening(
        StructuralScreeningInput(
            **_base_kwargs(
                wave_height_m=0.25,
                wave_period_s=2.0,
                water_depth_m=1000.0,
                submergence_depth_m=1.0,
                drag_coeff_cd=1.0,
                inertia_coeff_cm=2.0,
            )
        )
    )
    assert res.wave_bending.orbital_velocity_max_m_s is not None
    assert math.isfinite(res.wave_bending.orbital_velocity_max_m_s)
    assert res.wave_bending.orbital_velocity_max_m_s > 0.0


def test_wave_crest_breaching_tube_top_is_never_a_pass() -> None:
    """Review regression: the submergence gate uses the crest (SWL + H/2), not still water."""
    breaching = evaluate_structural_screening(
        StructuralScreeningInput(**_full_pass_kwargs(wave_height_m=0.30, submergence_depth_m=0.11))
    )
    assert breaching.wave_bending.status != "pass"
    assert breaching.overall_verdict != "pass"
    gate = next(g for g in breaching.wave_bending.gates if g.gate_name == "wave_submergence_below_swl")
    assert gate.passed is False and math.isclose(gate.threshold, 0.10 + 0.15)

    clear = evaluate_structural_screening(
        StructuralScreeningInput(**_full_pass_kwargs(wave_height_m=0.30, submergence_depth_m=0.25))
    )
    gate = next(g for g in clear.wave_bending.gates if g.gate_name == "wave_submergence_below_swl")
    assert gate.passed is True


def test_supplied_zero_cyclic_range_cannot_hide_wave_cycling() -> None:
    """Review regression: the larger of supplied and computed wave amplitude governs fatigue."""
    wave_only = evaluate_structural_screening(StructuralScreeningInput(**_full_pass_kwargs()))
    wave_amp = wave_only.wave_bending.cyclic_bending_stress_amplitude_pa
    assert wave_only.wave_bending.status == "pass" and wave_amp and wave_amp > 0.0

    with_zero = evaluate_structural_screening(
        StructuralScreeningInput(**_full_pass_kwargs(cyclic_stress_range_pa=0.0))
    )
    assert with_zero.cyclic_utilisation.stress_amplitude_pa == wave_amp

    larger = evaluate_structural_screening(
        StructuralScreeningInput(**_full_pass_kwargs(cyclic_stress_range_pa=4.0 * wave_amp))
    )
    assert math.isclose(larger.cyclic_utilisation.stress_amplitude_pa, 2.0 * wave_amp)


def test_calculix_parser_samples_bore_crown_only_with_proven_location() -> None:
    """The FEM parser labels inner_top only from mesh coordinates on a single bore set."""
    from app.modules.bluecad.fem_adapter_base import _sample_bore_midspan

    coords: dict[int, tuple[float, float, float]] = {}
    stress: dict[int, list[float]] = {}
    node = 0
    for x in (0.0, 500.0, 1000.0):  # tube along X, Z up, bore radius 45 mm
        for angle in range(0, 360, 30):
            node += 1
            a = math.radians(angle)
            coords[node] = (x, 45.0 * math.cos(a), 45.0 * math.sin(a))
            stress[node] = [float(node), 0.0, 0.0, 0.0, 0.0, 0.0]
    crown = next(n for n, (x, y, z) in coords.items() if x == 500.0 and math.isclose(z, 45.0))
    mesh = {"node_coordinates": coords, "node_sets": {"LOAD_tube1_bore": set(coords)}}

    samples = _sample_bore_midspan(stress, mesh)
    assert len(samples) == 1
    assert samples[0]["location"] == "inner_top" and samples[0]["node_id"] == crown
    assert samples[0]["value_mpa"] == pytest.approx(float(crown))

    vertical = {n: (y, z, x) for n, (x, y, z) in coords.items()}
    assert _sample_bore_midspan(stress, {"node_coordinates": vertical, "node_sets": mesh["node_sets"]}) == []
    two_sets = {"LOAD_a_bore": set(coords), "LOAD_b_bore": set(coords)}
    assert _sample_bore_midspan(stress, {"node_coordinates": coords, "node_sets": two_sets}) == []
    assert _sample_bore_midspan(stress, {"node_coordinates": coords, "node_sets": {}}) == []
