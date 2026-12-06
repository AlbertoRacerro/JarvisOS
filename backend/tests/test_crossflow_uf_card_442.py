"""Spec 442: bench card for cross-flow ultrafiltration mass and energy balance."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fluids.core import K_from_f, Reynolds, dP_from_K
from fluids.friction import friction_factor
from test_process_stack_104 import _failure, _request, _run

from app.core.bootstrap import initialize_storage
from app.main import create_app
from app.modules.engineering import bench_cards
from app.modules.engineering.evaluator_contracts import result_verdict
from app.modules.process_stack.correlations import TURBULENT_RE_MIN
from app.modules.process_stack.crossflow_uf import (
    ASSUMPTIONS_SUFFIX,
    EVALUATOR_ID,
    GRAVITY,
    CrossflowUltrafiltrationEvaluator,
)
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

EVALUATOR = CrossflowUltrafiltrationEvaluator()
DEFAULT_INPUTS: dict[str, tuple[float, str]] = {
    "feed_volume": (0.45, "m**3"),
    "feed_concentration": (0.50, "kg/m**3"),
    "concentration_factor": (20.0, "1"),
    "biomass_recovery": (1.0, "1"),
    "membrane_area": (1.0, "m**2"),
    "permeate_flux": (16.0, "L/(m**2*h)"),
    "crossflow_velocity": (1.2, "m/s"),
    "crossflow_area": (0.0003, "m**2"),
    "loop_pipe_diameter": (0.015, "m"),
    "loop_equivalent_length": (3.5, "m"),
    "pipe_roughness": (0.000015, "m"),
    "elevation_head": (1.0, "m"),
    "fluid_density": (1000.0, "kg/m**3"),
    "fluid_viscosity": (0.001, "Pa*s"),
    "pump_efficiency": (0.60, "1"),
    "backflush_volume": (0.09, "m**3"),
    "backflush_pressure": (121000.0, "Pa"),
}
REPO_ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "crossflow_uf_cases_v1.json"


def workspace_id() -> str:
    initialize_storage(seed_default=True)
    workspace = create_workspace(WorkspaceCreate(name="Schede 442", slug="cards-442", status="active"))
    return workspace.id


def _hand_reference(inputs: dict[str, tuple[float, str]]) -> dict[str, float]:
    v = {k: val for k, (val, _unit) in inputs.items()}
    retentate = v["feed_volume"] * v["biomass_recovery"] / v["concentration_factor"]
    permeate = v["feed_volume"] - retentate
    c_final = v["feed_concentration"] * v["concentration_factor"]
    mass = v["feed_volume"] * v["feed_concentration"] * v["biomass_recovery"]
    duration = (permeate * 1000.0) / (v["permeate_flux"] * v["membrane_area"])
    rate = (mass * 1000.0) / (v["membrane_area"] * duration)
    q_cf = v["crossflow_velocity"] * v["crossflow_area"]
    u_loop = q_cf / (math.pi * v["loop_pipe_diameter"] ** 2 / 4.0)
    re = float(Reynolds(V=u_loop, D=v["loop_pipe_diameter"], rho=v["fluid_density"], mu=v["fluid_viscosity"]))
    f_d = float(friction_factor(Re=re, eD=v["pipe_roughness"] / v["loop_pipe_diameter"], Method="Clamond"))
    dp = float(
        dP_from_K(
            K=K_from_f(fd=f_d, L=v["loop_equivalent_length"], D=v["loop_pipe_diameter"]),
            rho=v["fluid_density"],
            V=u_loop,
        )
    )
    head_loss = dp / (v["fluid_density"] * GRAVITY)
    power = q_cf * (dp + v["fluid_density"] * GRAVITY * v["elevation_head"]) / v["pump_efficiency"]
    e_bf = (v["backflush_volume"] * v["backflush_pressure"] / v["pump_efficiency"]) / 3.6e6
    e_tot = (power / 1000.0) * duration + e_bf
    return {
        "retentate_volume": retentate,
        "permeate_volume": permeate,
        "final_concentration": c_final,
        "harvested_biomass": mass,
        "cycle_duration": duration,
        "harvesting_rate": rate,
        "crossflow_rate": q_cf,
        "loop_velocity": u_loop,
        "loop_reynolds_number": re,
        "loop_friction_factor": f_d,
        "loop_pressure_drop": dp,
        "loop_head_loss": head_loss,
        "recirculation_power": power,
        "backflush_energy": e_bf,
        "cycle_energy": e_tot,
        "energy_per_volume": e_tot / v["feed_volume"],
        "energy_per_mass": e_tot / mass,
    }


def test_card_catalog_lists_crossflow_uf_card() -> None:
    ws = workspace_id()
    catalog = bench_cards.list_cards(ws)
    card = next(item for item in catalog["cards"] if item["card_id"] == EVALUATOR_ID)
    assert card["evaluator_id"] == EVALUATOR_ID
    assert card["title"] == "Ultrafiltrazione tangenziale (bilancio massa-energia)"
    assert card["formula"] and card["validity"] and card["source"]
    assert [field["name"] for field in card["fields"]] == list(DEFAULT_INPUTS)
    assert len(card["fields"]) == 17
    assert all(field["label"] and field["unit"] for field in card["fields"])
    assert {field["name"]: field["default"] for field in card["fields"]} == {
        name: value for name, (value, _unit) in DEFAULT_INPUTS.items()
    }


def test_default_run_matches_hand_derived_reference_within_1e6() -> None:
    descriptor = EVALUATOR.descriptor()
    assert descriptor.evaluator_id == EVALUATOR_ID
    assert descriptor.backend_kind == "specialist" and descriptor.backend_name == "crossflow_uf"
    assert descriptor.fidelity == "screening"
    assert descriptor.required_checks == ("VALIDITY_RANGE", "FINITE_OUTPUTS")
    assert EVALUATOR.availability().state == "available"

    result = _run(EVALUATOR, _request(EVALUATOR, DEFAULT_INPUTS))
    out = {item.name: item.value.value for item in result.outputs}
    ref = _hand_reference(DEFAULT_INPUTS)
    assert set(out) == set(ref)
    for key, expected in ref.items():
        assert out[key] == pytest.approx(expected, rel=1e-6), key

    checks = {check.id: check for check in result.checks}
    assert set(checks) == {"VALIDITY_RANGE", "FINITE_OUTPUTS"}
    assert all(check.status == "pass" for check in checks.values())
    assert checks["VALIDITY_RANGE"].actual == pytest.approx(ref["loop_reynolds_number"], rel=1e-6)
    assert checks["VALIDITY_RANGE"].limit == pytest.approx(TURBULENT_RE_MIN)
    assert ASSUMPTIONS_SUFFIX in checks["VALIDITY_RANGE"].hint
    assert result_verdict(descriptor, result) == "usable"


@pytest.mark.parametrize(
    ("overrides", "category", "code"),
    [
        ({"feed_volume": (0.0, "m**3")}, "invalid_input", "input_non_positive"),
        ({"feed_concentration": (-0.1, "kg/m**3")}, "invalid_input", "input_non_positive"),
        ({"membrane_area": (0.0, "m**2")}, "invalid_input", "input_non_positive"),
        ({"permeate_flux": (0.0, "L/(m**2*h)")}, "invalid_input", "input_non_positive"),
        ({"crossflow_velocity": (-1.0, "m/s")}, "invalid_input", "input_non_positive"),
        ({"crossflow_area": (0.0, "m**2")}, "invalid_input", "input_non_positive"),
        ({"loop_pipe_diameter": (0.0, "m")}, "invalid_input", "input_non_positive"),
        ({"loop_equivalent_length": (0.0, "m")}, "invalid_input", "input_non_positive"),
        ({"fluid_density": (0.0, "kg/m**3")}, "invalid_input", "input_non_positive"),
        ({"fluid_viscosity": (0.0, "Pa*s")}, "invalid_input", "input_non_positive"),
        ({"biomass_recovery": (0.0, "1")}, "invalid_input", "input_non_positive"),
        ({"pump_efficiency": (0.0, "1")}, "invalid_input", "input_non_positive"),
        ({"pipe_roughness": (-1e-5, "m")}, "invalid_input", "input_negative"),
        ({"elevation_head": (-0.5, "m")}, "invalid_input", "input_negative"),
        ({"backflush_volume": (-0.01, "m**3")}, "invalid_input", "input_negative"),
        ({"backflush_pressure": (-100.0, "Pa")}, "invalid_input", "input_negative"),
        ({"concentration_factor": (1.0, "1")}, "invalid_input", "concentration_factor_invalid"),
        ({"concentration_factor": (0.5, "1")}, "invalid_input", "concentration_factor_invalid"),
        ({"biomass_recovery": (1.05, "1")}, "invalid_input", "biomass_recovery_invalid"),
        ({"pump_efficiency": (1.1, "1")}, "invalid_input", "pump_efficiency_invalid"),
        ({"crossflow_velocity": (0.12, "m/s")}, "outside_validity_domain", "transitional_regime"),
        ({"pipe_roughness": (0.001, "m")}, "outside_validity_domain", "relative_roughness_range"),
    ],
)
def test_invalid_and_out_of_domain_inputs_are_refused(
    overrides: dict[str, tuple[float, str]],
    category: str,
    code: str,
) -> None:
    result = _run(EVALUATOR, _request(EVALUATOR, {**DEFAULT_INPUTS, **overrides}))
    assert _failure(result) == ("refused", category, code)
    assert result.checks == ()
    assert result_verdict(EVALUATOR.descriptor(), result) == "not_usable"


def test_bench_run_route_stores_crossflow_uf_run() -> None:
    ws = workspace_id()
    with TestClient(create_app()) as client:
        base = f"/workspaces/{ws}/engineering/bench"
        catalog = client.get(f"{base}/cards")
        assert catalog.status_code == 200, catalog.text
        assert EVALUATOR_ID in {card["card_id"] for card in catalog.json()["cards"]}

        inputs: dict[str, Any] = {name: value for name, (value, _unit) in DEFAULT_INPUTS.items()}
        response = client.post(f"{base}/runs", json={"card_id": EVALUATOR_ID, "inputs": inputs, "options": {}})
        assert response.status_code == 200, response.text
        detail = response.json()
        assert detail["run_id"].startswith("run_")
        assert detail["evaluator_id"] == EVALUATOR_ID
        assert detail["status"] == "succeeded"
        assert detail["verdict"] == "usable"

        refusal = client.post(
            f"{base}/runs",
            json={"card_id": EVALUATOR_ID, "inputs": {**inputs, "concentration_factor": 1.0}, "options": {}},
        )
        assert refusal.status_code == 200, refusal.text
        refused = refusal.json()
        assert refused["status"] == "refused"
        assert refused["failure"] and refused["failure"].get("backend_code") == "concentration_factor_invalid"


def test_crossflow_uf_benchmark_cases_schema_reference_and_leak_guard() -> None:
    agent_eval_dir = str(REPO_ROOT / "scripts" / "benchmarks" / "agent_eval")
    if agent_eval_dir not in sys.path:
        sys.path.insert(0, agent_eval_dir)
    import standard

    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    assert data["standard"] == "bench-standard-v1"
    assert data["cloud_ok"] is True
    assert len(data["tasks"]) == 3
    assert standard.validate_task_file(data) is True

    # Offline reference recomputation for L2 and L3 cases
    r_l2 = _hand_reference(DEFAULT_INPUTS)
    l2_checks = data["tasks"][0]["checks"]
    assert l2_checks[0]["value"] == pytest.approx(r_l2["permeate_volume"], rel=1e-4)
    assert l2_checks[1]["value"] == pytest.approx(r_l2["harvested_biomass"], rel=1e-4)
    assert l2_checks[2]["value"] == pytest.approx(r_l2["cycle_duration"], rel=1e-4)
    assert l2_checks[3]["value"] == pytest.approx(r_l2["loop_reynolds_number"], rel=1e-4)
    assert l2_checks[4]["value"] == pytest.approx(r_l2["loop_pressure_drop"], rel=1e-4)
    assert l2_checks[5]["value"] == pytest.approx(r_l2["cycle_energy"], rel=1e-4)
    assert l2_checks[6]["value"] == pytest.approx(r_l2["energy_per_volume"], rel=1e-4)
    assert l2_checks[7]["value"] == pytest.approx(r_l2["energy_per_mass"], rel=1e-4)

    case_a = {
        "feed_volume": (0.60, "m**3"),
        "feed_concentration": (0.80, "kg/m**3"),
        "concentration_factor": (15.0, "1"),
        "biomass_recovery": (0.95, "1"),
        "membrane_area": (1.5, "m**2"),
        "permeate_flux": (12.0, "L/(m**2*h)"),
        "crossflow_velocity": (1.0, "m/s"),
        "crossflow_area": (0.0004, "m**2"),
        "loop_pipe_diameter": (0.015, "m"),
        "loop_equivalent_length": (4.0, "m"),
        "pipe_roughness": (0.000015, "m"),
        "elevation_head": (1.2, "m"),
        "fluid_density": (1000.0, "kg/m**3"),
        "fluid_viscosity": (0.001, "Pa*s"),
        "pump_efficiency": (0.65, "1"),
        "backflush_volume": (0.06, "m**3"),
        "backflush_pressure": (100000.0, "Pa"),
    }
    case_b = {**case_a, "permeate_flux": (24.0, "L/(m**2*h)"), "loop_pipe_diameter": (0.025, "m")}
    ra, rb = _hand_reference(case_a), _hand_reference(case_b)
    pct = (ra["energy_per_volume"] - rb["energy_per_volume"]) / ra["energy_per_volume"] * 100.0
    l3_checks = data["tasks"][1]["checks"]
    assert l3_checks[0]["value"] == pytest.approx(ra["cycle_duration"], rel=1e-4)
    assert l3_checks[1]["value"] == pytest.approx(rb["cycle_duration"], rel=1e-4)
    assert l3_checks[2]["value"] == pytest.approx(ra["loop_pressure_drop"], rel=1e-4)
    assert l3_checks[3]["value"] == pytest.approx(rb["loop_pressure_drop"], rel=1e-4)
    assert l3_checks[4]["value"] == pytest.approx(ra["energy_per_volume"], rel=1e-4)
    assert l3_checks[5]["value"] == pytest.approx(rb["energy_per_volume"], rel=1e-4)
    assert l3_checks[6]["value"] == pytest.approx(pct, rel=1e-4)

    # Leak guard: no private project/organism/pack terms
    raw = CASES_PATH.read_text(encoding="utf-8").lower()
    for forbidden in ("spirulina", "arthrospira", "zephyr", "algos", "thera"):
        assert forbidden not in raw
