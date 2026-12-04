#!/usr/bin/env python3
"""Deterministic, self-contained public workspace seeder for Spec 418.

Seeds an isolated temporary data root (refusing live/vault paths via vault_guard)
with strictly generic public engineering fixtures covering all 5 areas / 19 new
`jarvis_knowledge_read` views, plus intentional missing-data gaps for abstention.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from scripts import vault_guard

WORKSPACE_ID = "bench-loop-v1"
CREATED_AT = "2026-12-01T10:00:00Z"

VERSION_IDS = {
    "baseline": "ver-v1",
    "high_flow": "ver-v2",
    "compact": "ver-v3",
}
VERSION_DATA_WS = {
    "baseline": "bench-loop-v1-d1",
    "high_flow": "bench-loop-v1-d2",
    "compact": "bench-loop-v1-d3",
}

DRAFT_ID = "00000000-0000-4000-8000-000000000001"
RUN_ID = "1" * 32
DYNAMIC_JOB_ID = "dyn-job-1"

COMPONENT_IDS = {
    "pump": "comp-pump-1",
    "pipe": "comp-pipe-1",
    "missing": "comp-missing-999",
}
REQUIREMENT_ID = "req-reg-1"
ASSUMPTION_ID = "asm-1"
PARAMETER_IDS = {
    "feed_rate": "param-flow-1",
    "missing": "param-missing-999",
}
DECISION_IDS = {
    "pressure": "dec-reg-1",
    "flow": "dec-flow-1",
}
MODEL_SPEC_ID = "ms-loop-1"
MODEL_VERSION_ID = "mv-loop-1"
ARTIFACT_ID = "art-loop-1"
SIM_RUN_IDS = ("run-sim-1", "run-sim-2", "run-sim-3")
RUNNER_JOB_IDS = ("rj-sim-1", "rj-sim-2", "rj-sim-3")

_T1_BASE_PARAMS: dict[str, float] = {
    "tube_inner_diameter": 0.05,
    "tube_length": 100.0,
    "tube_count": 4.0,
    "liquid_velocity": 0.25,
    "pump_efficiency": 60.0,
    "baffle_friction_multiplier": 1.0,
    "oxygen_kla": 0.002,
    "oxygen_saturation": 0.0075,
    "peak_par": 1500.0,
    "photoperiod": 50400.0,
    "diffuse_fraction": 0.0,
    "temperature_mean": 293.15,
    "temperature_amplitude": 3.0,
}

_T1_UNITS: dict[str, str] = {
    "tube_inner_diameter": "m",
    "tube_length": "m",
    "tube_count": "dimensionless",
    "liquid_velocity": "m/s",
    "pump_efficiency": "percent",
    "baffle_friction_multiplier": "dimensionless",
    "oxygen_kla": "1/s",
    "oxygen_saturation": "kg/m3",
    "peak_par": "umol/(m2.s)",
    "photoperiod": "s",
    "diffuse_fraction": "dimensionless",
    "temperature_mean": "K",
    "temperature_amplitude": "K",
}


def _resolve_path(path: str | os.PathLike[str]) -> Path:
    return Path(os.path.realpath(os.path.abspath(os.path.expanduser(os.fspath(path)))))


def _paths_overlap(a: Path, b: Path) -> bool:
    return a == b or b in a.parents or a in b.parents


def _assert_safe_target(target_root: Path) -> Path:
    """Refuse vault paths, live/default JarvisOS data roots, and existing non-empty targets."""
    resolved = _resolve_path(target_root)
    vault = vault_guard.vault_root()
    if vault_guard.touches_vault(resolved, vault):
        raise PermissionError(vault_guard.REFUSED_MESSAGE)

    from app.core.config import DEFAULT_DATA_ROOT

    live_roots = [_resolve_path(DEFAULT_DATA_ROOT)]
    env_data_root = os.environ.get("JARVISOS_DATA_ROOT", "").strip()
    if env_data_root:
        live_roots.append(_resolve_path(env_data_root))

    for live_root in live_roots:
        if _paths_overlap(resolved, live_root):
            raise PermissionError(f"Refused to seed live/default data root: {resolved}")

    if resolved.exists():
        if not resolved.is_dir():
            raise FileExistsError(f"Refused to seed existing non-directory target: {resolved}")
        if any(resolved.iterdir()):
            raise FileExistsError(f"Refused to seed non-empty target directory: {resolved}")
    return resolved


def _seed_economics(ws_id: str, pump_unit_cost: float, hx_unit_cost: float) -> dict[str, float]:
    from app.modules.economics.models import (
        CapexItem,
        EconomicsAssumptions,
        EconomicsModelInput,
        OpexItem,
    )
    from app.modules.economics.service import (
        evaluate_economics,
        save_workspace_economics,
    )

    model = EconomicsModelInput(
        assumptions=EconomicsAssumptions(
            currency="EUR",
            default_lifetime_years=10.0,
            depreciation_method="straight_line",
            discount_rate=0.0,
            contingency_pct=15.0,
            periodic_maintenance_pct=3.0,
        ),
        capex_items=[
            CapexItem(
                id="p101",
                name="Centrifugal Pump P-101",
                category="equipment",
                quantity=2,
                unit_cost=pump_unit_cost,
                installation_factor=1.5,
                lifetime_years=10.0,
            ),
            CapexItem(
                id="hx101",
                name="Plate Heat Exchanger HX-101",
                category="equipment",
                quantity=1,
                unit_cost=hx_unit_cost,
                installation_factor=2.0,
                lifetime_years=5.0,
            ),
        ],
        opex_items=[
            OpexItem(
                id="elec",
                name="Pumping electricity",
                subcategory="utilities_energy",
                unit_rate=0.20,
                annual_usage=100000.0,
                unit_label="kWh",
            ),
            OpexItem(
                id="chem",
                name="Process consumables",
                subcategory="consumables",
                annual_cost=4000.0,
            ),
        ],
    )
    save_workspace_economics(ws_id, model)
    ev = evaluate_economics(model)
    return {
        "total_capex_installed": float(ev.total_capex_installed),
        "total_annualized_cost": float(ev.total_annualized_cost),
        "total_annual_opex": float(ev.total_annual_opex),
    }


def _seed_draft_and_run(
    ws_id: str,
    draft_id: str,
    run_id: str,
    *,
    velocity: float = 0.25,
    flow_in: float = 100.0,
    flow_out: float = 100.0,
) -> dict[str, Any]:
    """Create a deterministic process draft revision and steady-state run."""
    from app.modules.process_stack import draft

    created = draft.create_draft(ws_id, "Tubular Cooling Loop")
    actual_draft_id = created["draft_id"]
    # If caller wants a fixed draft_id, rename directory deterministically when empty.
    if actual_draft_id != draft_id:
        src_dir = draft.draft_dir(ws_id, actual_draft_id)
        dst_dir = src_dir.parent / draft_id
        if dst_dir.exists():
            import shutil

            shutil.rmtree(dst_dir)
        src_dir.rename(dst_dir)
        for fname in ("draft.json", "head.json"):
            meta_file = dst_dir / fname
            if meta_file.is_file():
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
                meta["draft_id"] = draft_id
                meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    from app.modules.process_stack.draft_models import (
        AddUnit,
        DraftQuantity,
        SetUnitParams,
    )

    params = {**_T1_BASE_PARAMS, "liquid_velocity": velocity}
    patched = draft.patch(
        ws_id,
        draft_id,
        created["revision"],
        [
            AddUnit(op="add_unit", id="u1", type="PhotobioreactorT1", tag="Loop-Unit-1", x=0, y=0),
            SetUnitParams(
                op="set_unit_params",
                unit="u1",
                values={k: DraftQuantity(value=v, unit=_T1_UNITS[k]) for k, v in params.items()},
            ),
        ],
    )
    rev_id = patched["revision"]
    d_dir = draft.draft_dir(ws_id, draft_id)
    run_dir = d_dir / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    run_payload = {
        "run_id": run_id,
        "draft_id": draft_id,
        "draft_revision": rev_id,
        "status": "succeeded",
        "created_at": CREATED_AT,
        "units": {
            "u1": {
                "unit_id": "u1",
                "tag": "Loop-Unit-1",
                "type": "PhotobioreactorT1",
                "status": "succeeded",
                "inputs": {"mass_flow_kg_s": flow_in},
                "outputs": {
                    "mass_flow_kg_s": flow_out,
                    "pressure_drop_pa": 12450.0,
                    "reynolds_number": 12500.0,
                },
                "profiles": {
                    "z_m": [0.0, 25.0, 50.0, 75.0, 100.0],
                    "pressure_pa": [212450.0, 209337.5, 206225.0, 203112.5, 200000.0],
                    "temperature_k": [293.15, 294.0, 294.8, 295.5, 296.1],
                    "dissolved_o2_kg_m3": [0.0075, 0.0082, 0.0089, 0.0095, 0.0101],
                },
            }
        },
        "balances": {
            "mass": {"in": flow_in, "out": flow_out, "residual_abs": abs(flow_in - flow_out), "residual_rel": 0.0},
        },
    }
    (run_dir / "run.json").write_text(json.dumps(run_payload, indent=2), encoding="utf-8")
    return {"draft_id": draft_id, "revision": rev_id, "run_id": run_id}


def _seed_dynamic_job(
    ws_id: str,
    draft_id: str,
    draft_revision: str,
    job_id: str,
    *,
    scenario_id: str = "s_summer",
    harvest_kg: float = 120.0,
    volumetric_productivity: float = 5.5,
    o2_peak: float = 0.022,
    biomass_residual_abs: float = 0.0,
    biomass_residual_rel: float = 0.0,
) -> None:
    """Seed a deterministic dynamic job directory with manifest, input, and channels."""
    import numpy as np
    from app.modules.process_stack import dynamic_jobs

    dyn_dir = dynamic_jobs._job_dir(ws_id, job_id)
    dyn_dir.mkdir(parents=True, exist_ok=True)

    t_s = np.array([0.0, 3600.0, 7200.0, 10800.0, 14400.0, 18000.0], dtype=np.float64)
    par_arr = np.array([0.0, 0.0, 40.0, 50.0, 30.0, 0.0], dtype=np.float64)
    temp_arr = np.full_like(t_s, 298.15)
    x_arr = np.full_like(t_s, 3.0)
    n_arr = np.full_like(t_s, 1.0)
    o2_arr = np.array([0.0075, 0.008, o2_peak, o2_peak, 0.009, 0.008], dtype=np.float64)

    series_path = dyn_dir / "series.npz"
    np.savez(
        series_path,
        **{
            "t_s": t_s,
            "par": par_arr,
            "temperature": temp_arr,
            "Loop-Unit-1_temperature": temp_arr,
            "Loop-Unit-1_X": x_arr,
            "Loop-Unit-1_N": n_arr,
            "Loop-Unit-1_O2": o2_arr,
        },
    )
    series_sha = hashlib.sha256(series_path.read_bytes()).hexdigest()

    unit_snapshot = {
        "tag": "Loop-Unit-1",
        "unit": {"id": "loop-unit-1", "type": "PhotobioreactorT1", "tag": "Loop-Unit-1"},
        "params": {
            "tube_inner_diameter": 0.05,
            "tube_length": 100.0,
            "tube_count": 4.0,
            "liquid_velocity": 0.25,
            "pump_efficiency": 0.6,
            "baffle_friction_multiplier": 1.0,
            "oxygen_kla": 20.0 / 3600.0,
            "oxygen_saturation": 0.0075,
            "peak_par": 1500.0,
            "photoperiod": 12.0 * 3600.0,
            "diffuse_fraction": 0.2,
            "temperature_mean": 298.15,
            "temperature_amplitude": 0.0,
        },
        "model": {
            "mu_max_h": 0.12,
            "nitrogen_quota": 0.08,
            "oxygen_yield": 1.2,
            "card": {
                "id": "card-1",
                "revision": "1",
                "digest": "digest-1",
                "factors": {
                    "light": "light.monod",
                    "optics": "optics.slab_response_average",
                    "temperature": "temperature.ctmi",
                    "nutrients": ["nutrient.monod"],
                    "combination": "combine.liebig",
                    "loss": "loss.first_order",
                    "stoichiometry": "stoich.photoautotrophic",
                },
            },
            "set": {"digest": "set-digest-1"},
            "parameters": {
                "K_I": 300.0,
                "K_j_0": 0.05,
                "k_d": 0.003,
                "a": 1.8,
                "b": 0.5,
                "c": 0.1,
                "d": 0.01,
                "w_ash": 0.05,
                "k_X": 200.0,
                "T_min": 278.15,
                "T_opt": 298.15,
                "T_max": 318.15,
            },
        },
        "volume_m3": 1.0,
        "state": [0.5, 0.05, 0.008],
    }

    input_payload = {
        "workspace_id": ws_id,
        "draft_id": draft_id,
        "draft_revision": draft_revision,
        "scenario_id": scenario_id,
        "horizon_s": 18000.0,
        "scenario": {
            "wall_transmittance": {"Loop-Unit-1": 0.9},
            "wall_fouling_rate_1_s": {"Loop-Unit-1": 1e-5},
            "wall_fouling_floor": {"Loop-Unit-1": 0.5},
        },
        "units": [unit_snapshot],
    }
    manifest = {
        "job_id": job_id,
        "workspace_id": ws_id,
        "draft_id": draft_id,
        "draft_revision": draft_revision,
        "scenario_id": scenario_id,
        "status": "succeeded",
        "channels": {
            "t_s": {"unit": "s", "length": 6},
            "par": {"unit": "umol/(m2.s)", "length": 6},
            "temperature": {"unit": "K", "length": 6},
            "Loop-Unit-1_temperature": {"unit": "K", "length": 6},
            "Loop-Unit-1_X": {"unit": "kg/m3", "length": 6},
            "Loop-Unit-1_N": {"unit": "kg/m3", "length": 6},
            "Loop-Unit-1_O2": {"unit": "kg/m3", "length": 6},
        },
        "productivity": {
            "harvest_kg": harvest_kg,
            "volumetric_kg_m3_day": volumetric_productivity,
            "areal_kg_m2_day": round(volumetric_productivity * 0.25, 4),
        },
        "balances": {
            "asserted": biomass_residual_rel == 0.0,
            "aggregate": {
                "biomass": {"residual_abs_kg": biomass_residual_abs, "residual_rel": biomass_residual_rel},
                "total_nitrogen": {"residual_abs_kg": 0.0, "residual_rel": 0.0},
                "oxygen": {"residual_abs_kg": 0.0, "residual_rel": 0.0},
            },
        },
    }
    manifest_bytes = json.dumps(manifest, indent=2).encode("utf-8")
    (dyn_dir / "input.json").write_text(json.dumps(input_payload, indent=2), encoding="utf-8")
    (dyn_dir / "manifest.json").write_text(manifest_bytes.decode("utf-8"), encoding="utf-8")
    (dyn_dir / "job.json").write_text(
        json.dumps(
            {
                "job_id": job_id,
                "workspace_id": ws_id,
                "draft_id": draft_id,
                "scenario_id": scenario_id,
                "status": "succeeded",
                "created_at": CREATED_AT,
                "artifacts": {
                    "series": "series.npz",
                    "series_sha256": series_sha,
                    "manifest": "manifest.json",
                    "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def seed_new_functions_workspace(data_root: Path | str) -> dict[str, Any]:
    """Seed an isolated data root deterministically and return the seed manifest."""
    target = _assert_safe_target(Path(data_root))
    target.mkdir(parents=True, exist_ok=True)

    from app.core.config import get_settings

    prev_env = os.environ.get("JARVISOS_DATA_ROOT")
    os.environ["JARVISOS_DATA_ROOT"] = str(target)
    # Settings are cached per process; without this a second seed writes into the first cached root.
    get_settings.cache_clear()
    try:
        from app.core.database import initialize_database, open_sqlite_connection
        from app.modules.environment import profiles as env_profiles
        from app.modules.modeling import service as modeling_service
        from app.modules.modeling.models import (
            AssumptionCreate,
            DecisionCreate,
            ModelSpecCreate,
            ParameterCreate,
            RequirementCreate,
            SimulationRunCreate,
        )
        from app.modules.workspaces import kpi_preferences

        initialize_database()

        with open_sqlite_connection() as conn:
            # 1. Main project workspace + 3 design version workspaces
            conn.execute(
                "INSERT OR REPLACE INTO workspaces (id, name, slug, description, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'active', ?, ?)",
                (
                    WORKSPACE_ID,
                    "Thermal Loop Benchmark",
                    "thermal-loop-bench",
                    "Generic public thermal fluid loop benchmark workspace.",
                    CREATED_AT,
                    CREATED_AT,
                ),
            )
            version_specs = [
                ("baseline", VERSION_IDS["baseline"], "Baseline v1", 1, None, VERSION_DATA_WS["baseline"], "2026-12-01T10:01:00Z"),
                ("high_flow", VERSION_IDS["high_flow"], "High-Flow v2", 0, VERSION_IDS["baseline"], VERSION_DATA_WS["high_flow"], "2026-12-01T10:02:00Z"),
                ("compact", VERSION_IDS["compact"], "Compact v3", 0, VERSION_IDS["baseline"], VERSION_DATA_WS["compact"], "2026-12-01T10:03:00Z"),
            ]
            for _key, vid, label, active, parent_id, dws_id, ts in version_specs:
                conn.execute(
                    "INSERT OR REPLACE INTO workspaces (id, name, slug, description, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 'design_version', ?, ?)",
                    (dws_id, f"{label} Data", f"dv-{vid}", "Design version workspace", ts, ts),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO design_project_versions "
                    "(id, project_id, label, active, parent_version_id, source_mode, data_workspace_id, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 'branch', ?, ?)",
                    (vid, WORKSPACE_ID, label, active, parent_id, dws_id, ts),
                )

            # 3. Area 4 (fmea_checklist): components
            for cid, cname in (
                (COMPONENT_IDS["pump"], "Cooling Pump P-101"),
                (COMPONENT_IDS["pipe"], "Feed Pipe L-101"),
            ):
                conn.execute(
                    "INSERT OR REPLACE INTO design_components "
                    "(id, project_id, version_id, name, revision, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 1, ?, ?)",
                    (cid, WORKSPACE_ID, VERSION_IDS["baseline"], cname, CREATED_AT, CREATED_AT),
                )
            conn.commit()

        # 2. Area 1 (version_diff): parameters in v1 vs v2 via canonical modeling service
        modeling_service.create_parameter(
            VERSION_DATA_WS["baseline"],
            ParameterCreate(name="Loop Velocity", symbol="v", value="0.25", unit="m/s", value_status="accepted", status="accepted"),
        )
        modeling_service.create_parameter(
            VERSION_DATA_WS["high_flow"],
            ParameterCreate(name="Loop Velocity", symbol="v", value="0.45", unit="m/s", value_status="accepted", status="accepted"),
        )
        modeling_service.create_parameter(
            VERSION_DATA_WS["high_flow"],
            ParameterCreate(name="Baffle Factor", symbol="kb", value="1.5", unit="dimensionless", value_status="accepted", status="accepted"),
        )

        # 3b. Area 4 (regulation_impact): requirement + decision via canonical modeling service
        req_rec = modeling_service.create_requirement(
            WORKSPACE_ID,
            RequirementCreate(
                statement="Maximum operating pressure shall not exceed 6.0 bar per EN 13445.",
                rationale="Pressure vessel safety compliance.",
                status="active",
                basis_kind="standard_regulation",
            ),
        )
        req_id = req_rec.id
        dec_pressure = modeling_service.create_decision(
            WORKSPACE_ID,
            DecisionCreate(
                title="Pump discharge pressure cap",
                decision_text="Limit pump discharge pressure to 5.5 bar per EN 13445 with relief valve.",
                status="accepted",
            ),
        )

        # 4. Area 5 (change_impact & upstream_levers) + Area 3 (runtime_estimate)
        asm_rec = modeling_service.create_assumption(
            WORKSPACE_ID,
            AssumptionCreate(
                statement="Ambient cooling water temperature is 20 C.",
                notes="Nominal site condition",
                status="accepted",
                confidence="high",
                scope="process",
            ),
        )
        asm_id = asm_rec.id
        param_rec = modeling_service.create_parameter(
            WORKSPACE_ID,
            ParameterCreate(
                name="Feed Rate",
                symbol="m_dot",
                value="100",
                unit="kg/h",
                value_status="accepted",
                status="accepted",
                source_ref=f"assumption:{asm_id}",
            ),
        )
        feed_param_id = param_rec.id
        ms_rec = modeling_service.create_model_spec(
            WORKSPACE_ID,
            ModelSpecCreate(title="Loop Thermal Model", engineering_question="Pressure drop and heat transfer sizing"),
        )
        with open_sqlite_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO artifacts "
                "(id, workspace_id, filename, stored_path, artifact_type, mime_type, sha256, status, created_at) "
                "VALUES (?, ?, 'loop_sim.py', '/mock/loop_sim.py', 'python_script', 'text/x-python', ?, 'registered', ?)",
                (ARTIFACT_ID, WORKSPACE_ID, "a" * 64, CREATED_AT),
            )
            conn.execute(
                "INSERT OR REPLACE INTO model_versions "
                "(id, workspace_id, model_spec_id, version_label, implementation_artifact_id, implementation_kind, status, created_at) "
                "VALUES (?, ?, ?, 'v1.0', ?, 'calc_v0', 'ready', ?)",
                (MODEL_VERSION_ID, WORKSPACE_ID, ms_rec.id, ARTIFACT_ID, CREATED_AT),
            )
            conn.commit()

        base_dt = datetime.fromisoformat(CREATED_AT)
        runtime_samples = [
            (RUNNER_JOB_IDS[0], 100, 10.0),
            (RUNNER_JOB_IDS[1], 200, 20.0),
            (RUNNER_JOB_IDS[2], 400, 40.0),
        ]
        sim_run_ids: list[str] = []
        for idx, (rj_id, mesh_size, dur_s) in enumerate(runtime_samples, start=1):
            t_start = (base_dt + timedelta(minutes=idx)).isoformat().replace("+00:00", "Z")
            t_end = (base_dt + timedelta(minutes=idx, seconds=dur_s)).isoformat().replace("+00:00", "Z")
            in_payload = {
                "feed_rate": {"value": 100.0, "unit": "kg/h", "source_parameter_id": feed_param_id},
                "grid_cells": mesh_size,
                "physics_key": "steady_loop",
            }
            out_payload = {"pressure_drop_pa": 12450.0, "heat_duty_kw": 42.5}
            sr = modeling_service.create_simulation_run(
                WORKSPACE_ID,
                SimulationRunCreate(
                    model_version_id=MODEL_VERSION_ID,
                    run_label=f"Loop Run {idx}",
                    status="succeeded",
                    input_payload=json.dumps(in_payload, sort_keys=True),
                    output_payload=json.dumps(out_payload, sort_keys=True),
                    started_at=t_start,
                    completed_at=t_end,
                ),
            )
            sim_run_ids.append(sr.id)
            with open_sqlite_connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO runner_jobs "
                    "(id, workspace_id, simulation_run_id, runner_type, status, script_path, script_sha256, "
                    "implementation_kind, working_dir, input_file, output_dir, timeout_seconds, max_stdout_bytes, "
                    "max_stderr_bytes, max_output_json_bytes, max_artifact_bytes, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'python_local', 'succeeded', '/mock/loop_sim.py', ?, 'calc_v0', '/mock/work', "
                    "'/mock/in.json', '/mock/out', 60, 1000, 1000, 1000, 1000, ?, ?)",
                    (rj_id, WORKSPACE_ID, sr.id, "b" * 64, t_start, t_end),
                )
                conn.commit()

        dec_flow = modeling_service.create_decision(
            WORKSPACE_ID,
            DecisionCreate(
                title="Select 100 kg/h nominal feed rate",
                decision_text="Adopt 100 kg/h feed rate for baseline loop.",
                status="accepted",
                linked_run_id=sim_run_ids[0],
            ),
        )

        # 5. Area 1 (kpi_preferences)
        kpi_preferences.save(
            WORKSPACE_ID,
            [
                {"kpi": "annualized_cost", "sense": "minimize", "weight": 1.0},
                {"kpi": "harvest_kg", "sense": "maximize", "weight": 2.0},
            ],
            origin="user",
            note="Benchmark baseline KPI preferences",
        )

        # 6. Economics (Area 5 main workspace + Area 1 version_pareto workspaces)
        econ_main = _seed_economics(WORKSPACE_ID, pump_unit_cost=5000.0, hx_unit_cost=25000.0)
        econ_v1 = _seed_economics(VERSION_DATA_WS["baseline"], pump_unit_cost=5000.0, hx_unit_cost=25000.0)
        econ_v2 = _seed_economics(VERSION_DATA_WS["high_flow"], pump_unit_cost=7000.0, hx_unit_cost=30000.0)
        econ_v3 = _seed_economics(VERSION_DATA_WS["compact"], pump_unit_cost=4500.0, hx_unit_cost=20000.0)

        # 7. Process drafts & dynamic jobs (Area 2 + Area 1 similarity/robustness/pareto)
        draft_main = _seed_draft_and_run(WORKSPACE_ID, DRAFT_ID, RUN_ID, velocity=0.25, flow_in=100.0, flow_out=100.0)
        _seed_dynamic_job(
            WORKSPACE_ID,
            DRAFT_ID,
            draft_main["revision"],
            DYNAMIC_JOB_ID,
            scenario_id="s_summer",
            harvest_kg=120.0,
            volumetric_productivity=5.5,
            o2_peak=0.025,
        )

        d1_info = _seed_draft_and_run(VERSION_DATA_WS["baseline"], "00000000-0000-4000-8000-000000000011", "2" * 32, velocity=0.25)
        d2_info = _seed_draft_and_run(VERSION_DATA_WS["high_flow"], "00000000-0000-4000-8000-000000000012", "3" * 32, velocity=0.45)
        d3_info = _seed_draft_and_run(VERSION_DATA_WS["compact"], "00000000-0000-4000-8000-000000000013", "4" * 32, velocity=0.20)

        # Dynamic runs for version_robustness across 2 scenarios (v1 steady/robust, v2 fragile, v3 lower)
        for dv_ws, d_info, winter_val, summer_val, harv_w, harv_s in (
            (VERSION_DATA_WS["baseline"], d1_info, 5.0, 6.0, 110.0, 130.0),
            (VERSION_DATA_WS["high_flow"], d2_info, 1.5, 9.0, 45.0, 180.0),
            (VERSION_DATA_WS["compact"], d3_info, 3.5, 4.5, 85.0, 100.0),
        ):
            _seed_dynamic_job(
                dv_ws,
                d_info["draft_id"],
                d_info["revision"],
                f"job-{dv_ws}-winter",
                scenario_id="s_winter",
                harvest_kg=harv_w,
                volumetric_productivity=winter_val,
            )
            _seed_dynamic_job(
                dv_ws,
                d_info["draft_id"],
                d_info["revision"],
                f"job-{dv_ws}-summer",
                scenario_id="s_summer",
                harvest_kg=harv_s,
                volumetric_productivity=summer_val,
            )

        # Simulation results for Pareto second KPI (harvest_kg) on d1, d2, d3
        for idx, (dv_ws, harvest_val) in enumerate(
            (
                (VERSION_DATA_WS["baseline"], 130.0),
                (VERSION_DATA_WS["high_flow"], 180.0),
                (VERSION_DATA_WS["compact"], 100.0),
            ),
            start=1,
        ):
            pareto_sr = modeling_service.create_simulation_run(
                dv_ws,
                SimulationRunCreate(
                    run_label=f"Pareto Run {idx}",
                    status="succeeded",
                    input_payload="{}",
                    output_payload=json.dumps({"harvest_kg": {"value": harvest_val, "unit": "kg"}}),
                ),
            )
            batch_id = f"pareto-batch-{idx}"
            val_id = f"pareto-val-{idx}"
            with open_sqlite_connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO simulation_result_batches "
                    "(id, workspace_id, run_id, source_payload_digest, extractor_version, notification_state, created_at) "
                    "VALUES (?, ?, ?, ?, 'v1', 'none', ?)",
                    (batch_id, dv_ws, pareto_sr.id, f"digest-{idx}", CREATED_AT),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO simulation_result_values "
                    "(id, batch_id, output_name, source_payload_digest, extractor_id, extractor_version, "
                    "quantity, value_text, unit, conditions_json, status, created_at) "
                    "VALUES (?, ?, 'harvest_kg', ?, 'ext-1', 'v1', 'mass', ?, 'kg', '{}', 'passed', ?)",
                    (val_id, batch_id, f"digest-{idx}", str(harvest_val), CREATED_AT),
                )
                conn.commit()

        # Case verdict for evidence_distance
        with open_sqlite_connection() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO case_verdicts "
                "(id, workspace_id, case_id, run_id, quantity, computed_value, computed_unit, "
                "published_value, published_unit, rel_tol, deviation, verdict, status, created_at, updated_at) "
                "VALUES ('cv-bench-1', ?, 'case-loop-ref-1', ?, 'kLa', 0.002, '1/s', 0.002, '1/s', 0.1, 0.02, 'pass', 'accepted', ?, ?)",
                (VERSION_DATA_WS["baseline"], d1_info["run_id"], CREATED_AT, CREATED_AT),
            )
            conn.commit()

        # 8. Area 2 (site_delta): 2 environment profiles
        p_alpha = env_profiles.create_profile(
            WORKSPACE_ID,
            name="Site Alpha",
            timestamps=["2026-06-01T08:00:00Z", "2026-06-01T09:00:00Z"],
            channels={"ghi": [300.0, 700.0]},
            resolution_minutes=60,
            provenance={"source": "public_benchmark_fixture"},
        )
        p_beta = env_profiles.create_profile(
            WORKSPACE_ID,
            name="Site Beta",
            timestamps=["2026-06-01T08:00:00Z", "2026-06-01T09:00:00Z"],
            channels={"ghi": [450.0, 900.0]},
            resolution_minutes=60,
            provenance={"source": "public_benchmark_fixture"},
        )

        manifest = {
            "workspace_id": WORKSPACE_ID,
            "data_root": str(target),
            "versions": VERSION_IDS,
            "version_data_workspaces": VERSION_DATA_WS,
            "draft_id": DRAFT_ID,
            "run_id": RUN_ID,
            "dynamic_job_id": DYNAMIC_JOB_ID,
            "component_ids": COMPONENT_IDS,
            "requirement_id": req_id,
            "assumption_id": asm_id,
            "parameter_ids": {"feed_rate": feed_param_id, "missing": PARAMETER_IDS["missing"]},
            "decision_ids": {"pressure": dec_pressure.id, "flow": dec_flow.id},
            "site_profile_ids": {
                "site_alpha": p_alpha["profile_id"],
                "site_beta": p_beta["profile_id"],
            },
            "ground_truth": {
                "economics_main": econ_main,
                "economics_versions": {
                    VERSION_IDS["baseline"]: econ_v1,
                    VERSION_IDS["high_flow"]: econ_v2,
                    VERSION_IDS["compact"]: econ_v3,
                },
                "runtime_runner_target_800_s": 80.0,
                "fmea_pump_component": COMPONENT_IDS["pump"],
                "pareto_front": [VERSION_IDS["baseline"], VERSION_IDS["high_flow"], VERSION_IDS["compact"]],
                "robust_version": VERSION_IDS["baseline"],
            },
            "missing_targets": {
                "runtime_estimate_cfd": {"solver_kind": "cfd"},
                "fmea_missing_component": {"version_id": VERSION_IDS["baseline"], "node_ref": f"component:{COMPONENT_IDS['missing']}"},
                "change_impact_missing_param": {"node_ref": f"parameter:{PARAMETER_IDS['missing']}"},
            },
        }
        (target / "seed_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest
    finally:
        if prev_env is None:
            os.environ.pop("JARVISOS_DATA_ROOT", None)
        else:
            os.environ["JARVISOS_DATA_ROOT"] = prev_env
        get_settings.cache_clear()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed isolated public workspace for Spec 418 benchmark.")
    parser.add_argument("--data-root", required=True, help="Explicit isolated target directory (never live/vault).")
    args = parser.parse_args(argv)
    manifest = seed_new_functions_workspace(args.data_root)
    print(json.dumps({"status": "seeded", "workspace_id": manifest["workspace_id"], "data_root": manifest["data_root"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
