"""Spec 444: bench card for side-stream CO2 contactor hydraulics and carbon balance."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_process_stack_104 import _failure, _request, _run

from app.core.bootstrap import initialize_storage
from app.main import create_app
from app.modules.engineering import bench_cards
from app.modules.engineering.evaluator_contracts import result_verdict
from app.modules.process_stack.carbonate import co2_saturation_mol_m3
from app.modules.process_stack.sidestream_co2 import (
    ASSUMPTIONS_HINT,
    EVALUATOR_ID,
    M_C_G_MOL,
    P_ATM_PA,
    SidestreamCO2BalanceEvaluator,
)
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

EVALUATOR = SidestreamCO2BalanceEvaluator()
DEFAULT_INPUTS: dict[str, tuple[float, str]] = {
    "reactor_volume": (0.100, "m**3"),
    "contactor_volume": (0.008, "m**3"),
    "tube_inner_diameter": (0.10, "m"),
    "main_loop_flow": (0.0015, "m**3/s"),
    "sidestream_flow": (0.00008, "m**3/s"),
    "illuminated_area": (0.65, "m**2"),
    "target_areal_productivity": (18.0, "g/(m**2*d)"),
    "biomass_carbon_fraction": (0.50, "1"),
    "solar_day_hours": (10.0, "h"),
    "contactor_kla": (0.0030, "1/s"),
    "co2_gas_mole_fraction": (0.08, "1"),
    "contactor_pressure": (101325.0, "Pa"),
    "temperature": (293.15, "K"),
    "salinity": (0.0, "g/kg"),
    "bulk_co2_saturation_fraction": (0.75, "1"),
}
REPO_ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "sidestream_co2_cases_v1.json"


def workspace_id() -> str:
    initialize_storage(seed_default=True)
    workspace = create_workspace(WorkspaceCreate(name="Schede 444", slug="cards-444", status="active"))
    return workspace.id


def _hand_reference(inputs: dict[str, tuple[float, str]]) -> dict[str, float]:
    v = {k: val for k, (val, _unit) in inputs.items()}
    v_main = v["main_loop_flow"] / (math.pi * (v["tube_inner_diameter"] ** 2) / 4.0)
    t_main = v["reactor_volume"] / v["main_loop_flow"]
    t_side = v["reactor_volume"] / v["sidestream_flow"]
    t_cont = v["contactor_volume"] / v["sidestream_flow"]
    frac_min = (v["sidestream_flow"] * 60.0) / v["reactor_volume"]
    c_sat = co2_saturation_mol_m3(
        v["co2_gas_mole_fraction"] * v["contactor_pressure"] / P_ATM_PA,
        v["temperature"],
        v["salinity"],
    )
    driving_force = c_sat * (1.0 - v["bulk_co2_saturation_fraction"])
    r_co2 = v["contactor_kla"] * driving_force
    r_c = (v["target_areal_productivity"] * v["biomass_carbon_fraction"] * v["illuminated_area"]) / (
        M_C_G_MOL * v["reactor_volume"] * v["solar_day_hours"] * 3600.0
    )
    dtr = r_co2 / r_c
    sf = (r_co2 * v["contactor_volume"]) / (r_c * v["reactor_volume"])
    d2s = 1.0 / sf
    return {
        "main_loop_velocity": v_main,
        "main_loop_turnover_time": t_main,
        "sidestream_turnover_time": t_side,
        "contactor_residence_time": t_cont,
        "sidestream_volume_fraction_per_min": frac_min,
        "co2_saturation_concentration": c_sat,
        "co2_driving_force": driving_force,
        "co2_transfer_rate": r_co2,
        "carbon_uptake_rate": r_c,
        "detention_time_ratio": dtr,
        "carbon_safety_factor": sf,
        "carbon_demand_to_supply_ratio": d2s,
    }


def test_card_catalog_lists_sidestream_co2_card() -> None:
    ws = workspace_id()
    catalog = bench_cards.list_cards(ws)
    card = next(item for item in catalog["cards"] if item["card_id"] == EVALUATOR_ID)
    assert card["evaluator_id"] == EVALUATOR_ID
    assert card["title"] == "Bilancio CO₂ e colonna di scambio laterale"
    assert card["formula"] and card["validity"] and card["source"]
    assert [field["name"] for field in card["fields"]] == list(DEFAULT_INPUTS)
    assert len(card["fields"]) == 15
    assert all(field["label"] and field["unit"] for field in card["fields"])
    assert {field["name"]: field["default"] for field in card["fields"]} == {
        name: value for name, (value, _unit) in DEFAULT_INPUTS.items()
    }


def test_reference_calculation_matches_hand_derived_balance_within_1e6() -> None:
    descriptor = EVALUATOR.descriptor()
    assert descriptor.evaluator_id == EVALUATOR_ID
    assert descriptor.backend_kind == "specialist" and descriptor.backend_name == "sidestream_co2"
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
    assert checks["VALIDITY_RANGE"].actual == pytest.approx(ref["carbon_demand_to_supply_ratio"], rel=1e-6)
    assert checks["VALIDITY_RANGE"].limit == pytest.approx(1.0)
    assert checks["VALIDITY_RANGE"].hint == ASSUMPTIONS_HINT
    assert result_verdict(descriptor, result) == "usable"


def test_compatible_units_convert_and_carbon_limited_reports_without_refusal() -> None:
    alt_units = {
        **DEFAULT_INPUTS,
        "reactor_volume": (100.0, "L"),
        "contactor_volume": (8.0, "L"),
        "main_loop_flow": (0.0015 * 60000.0, "L/min"),
        "sidestream_flow": (0.00008 * 60000.0, "L/min"),
        "contactor_kla": (0.0030 * 60.0, "1/min"),
        "contactor_pressure": (1.01325, "bar"),
        "temperature": (20.0, "degC"),
    }
    res_si = _run(EVALUATOR, _request(EVALUATOR, DEFAULT_INPUTS))
    res_alt = _run(EVALUATOR, _request(EVALUATOR, alt_units))
    assert res_alt.status == "succeeded"
    out_si = {item.name: item.value.value for item in res_si.outputs}
    out_alt = {item.name: item.value.value for item in res_alt.outputs}
    for key, val in out_si.items():
        assert out_alt[key] == pytest.approx(val, rel=1e-6), key

    # Carbon-limited case (high f_bulk = 0.90 -> SF < 1.0, demand/supply > 1.0) reports actual > limit without refusal
    limited_inputs = {**DEFAULT_INPUTS, "bulk_co2_saturation_fraction": (0.90, "1")}
    res_limited = _run(EVALUATOR, _request(EVALUATOR, limited_inputs))
    assert res_limited.status == "succeeded"
    out_limited = {item.name: item.value.value for item in res_limited.outputs}
    validity = next(check for check in res_limited.checks if check.id == "VALIDITY_RANGE")
    assert validity.actual > validity.limit
    assert validity.actual == pytest.approx(out_limited["carbon_demand_to_supply_ratio"], rel=1e-9)
    assert validity.limit == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"reactor_volume": (0.0, "m**3")}, "input_non_positive"),
        ({"contactor_volume": (-0.001, "m**3")}, "input_non_positive"),
        ({"tube_inner_diameter": (0.0, "m")}, "input_non_positive"),
        ({"main_loop_flow": (0.0, "m**3/s")}, "input_non_positive"),
        ({"sidestream_flow": (-1e-5, "m**3/s")}, "input_non_positive"),
        ({"illuminated_area": (0.0, "m**2")}, "input_non_positive"),
        ({"target_areal_productivity": (0.0, "g/(m**2*d)")}, "input_non_positive"),
        ({"contactor_kla": (0.0, "1/s")}, "input_non_positive"),
        ({"contactor_pressure": (0.0, "Pa")}, "input_non_positive"),
        ({"biomass_carbon_fraction": (0.0, "1")}, "biomass_carbon_fraction_invalid"),
        ({"biomass_carbon_fraction": (1.1, "1")}, "biomass_carbon_fraction_invalid"),
        ({"solar_day_hours": (0.0, "h")}, "solar_day_hours_invalid"),
        ({"solar_day_hours": (25.0, "h")}, "solar_day_hours_invalid"),
        ({"co2_gas_mole_fraction": (0.0, "1")}, "co2_gas_mole_fraction_invalid"),
        ({"co2_gas_mole_fraction": (1.05, "1")}, "co2_gas_mole_fraction_invalid"),
        ({"temperature": (273.15, "K")}, "temperature_invalid"),
        ({"salinity": (-1.0, "g/kg")}, "salinity_invalid"),
        ({"bulk_co2_saturation_fraction": (-0.01, "1")}, "bulk_co2_saturation_fraction_invalid"),
        ({"bulk_co2_saturation_fraction": (1.0, "1")}, "bulk_co2_saturation_fraction_invalid"),
    ],
)
def test_invalid_and_out_of_domain_inputs_are_refused(
    overrides: dict[str, tuple[float, str]],
    code: str,
) -> None:
    result = _run(EVALUATOR, _request(EVALUATOR, {**DEFAULT_INPUTS, **overrides}))
    assert _failure(result) == ("refused", "invalid_input", code)
    assert result.checks == ()
    assert result_verdict(EVALUATOR.descriptor(), result) == "not_usable"


def test_bench_run_route_stores_sidestream_co2_run() -> None:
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
            json={"card_id": EVALUATOR_ID, "inputs": {**inputs, "bulk_co2_saturation_fraction": 1.0}, "options": {}},
        )
        assert refusal.status_code == 200, refusal.text
        refused = refusal.json()
        assert refused["status"] == "refused"
        assert refused["failure"] and refused["failure"].get("backend_code") == "bulk_co2_saturation_fraction_invalid"


def test_sidestream_co2_benchmark_cases_schema_reference_and_leak_guard() -> None:
    agent_eval_dir = str(REPO_ROOT / "scripts" / "benchmarks" / "agent_eval")
    if agent_eval_dir not in sys.path:
        sys.path.insert(0, agent_eval_dir)
    import standard

    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    assert data["standard"] == "bench-standard-v1"
    assert data["cloud_ok"] is True
    assert len(data["tasks"]) == 3
    assert standard.validate_task_file(data) is True

    # Offline reference recomputation for L2, L3, and deterministic quantities in L4
    r_l2 = _hand_reference(DEFAULT_INPUTS)
    l2_checks = data["tasks"][0]["checks"]
    assert l2_checks[0]["value"] == pytest.approx(r_l2["main_loop_velocity"], rel=1e-6)
    assert l2_checks[1]["value"] == pytest.approx(r_l2["main_loop_turnover_time"], rel=1e-6)
    assert l2_checks[2]["value"] == pytest.approx(r_l2["contactor_residence_time"], rel=1e-6)
    assert l2_checks[3]["value"] == pytest.approx(r_l2["sidestream_volume_fraction_per_min"], rel=1e-6)
    assert l2_checks[4]["value"] == pytest.approx(r_l2["co2_saturation_concentration"], rel=1e-6)
    assert l2_checks[5]["value"] == pytest.approx(r_l2["co2_transfer_rate"], rel=1e-6)
    assert l2_checks[6]["value"] == pytest.approx(r_l2["carbon_uptake_rate"], rel=1e-6)

    l3_inputs = {
        "reactor_volume": (0.250, "m**3"),
        "contactor_volume": (0.015, "m**3"),
        "tube_inner_diameter": (0.12, "m"),
        "main_loop_flow": (0.0030, "m**3/s"),
        "sidestream_flow": (0.00020, "m**3/s"),
        "illuminated_area": (1.80, "m**2"),
        "target_areal_productivity": (22.0, "g/(m**2*d)"),
        "biomass_carbon_fraction": (0.52, "1"),
        "solar_day_hours": (12.0, "h"),
        "contactor_kla": (0.0040, "1/s"),
        "co2_gas_mole_fraction": (0.05, "1"),
        "contactor_pressure": (120000.0, "Pa"),
        "temperature": (298.15, "K"),
        "salinity": (35.0, "g/kg"),
        "bulk_co2_saturation_fraction": (0.60, "1"),
    }
    r_l3 = _hand_reference(l3_inputs)
    l3_checks = data["tasks"][1]["checks"]
    assert l3_checks[0]["value"] == pytest.approx(r_l3["co2_saturation_concentration"], rel=1e-6)
    assert l3_checks[1]["value"] == pytest.approx(r_l3["co2_transfer_rate"], rel=1e-6)
    assert l3_checks[2]["value"] == pytest.approx(r_l3["carbon_uptake_rate"], rel=1e-6)
    assert l3_checks[3]["value"] == pytest.approx(r_l3["detention_time_ratio"], rel=1e-6)
    assert l3_checks[4]["value"] == pytest.approx(r_l3["carbon_safety_factor"], rel=1e-6)
    assert l3_checks[5]["value"] == pytest.approx(r_l3["carbon_demand_to_supply_ratio"], rel=1e-6)

    l4_inputs = {
        "reactor_volume": (0.120, "m**3"),
        "contactor_volume": (0.010, "m**3"),
        "tube_inner_diameter": (0.10, "m"),
        "main_loop_flow": (0.0018, "m**3/s"),
        "sidestream_flow": (0.00010, "m**3/s"),
        "illuminated_area": (0.80, "m**2"),
        "target_areal_productivity": (20.0, "g/(m**2*d)"),
        "biomass_carbon_fraction": (0.50, "1"),
        "solar_day_hours": (10.0, "h"),
        "contactor_kla": (0.0035, "1/s"),
        "co2_gas_mole_fraction": (0.06, "1"),
        "contactor_pressure": (101325.0, "Pa"),
        "temperature": (293.15, "K"),
        "salinity": (0.0, "g/kg"),
        "bulk_co2_saturation_fraction": (0.0, "1"),
    }
    r_l4 = _hand_reference(l4_inputs)
    l4_checks = data["tasks"][2]["rubric"][0]["checks"]
    assert l4_checks[0]["value"] == pytest.approx(r_l4["co2_saturation_concentration"], rel=1e-6)
    assert l4_checks[1]["value"] == pytest.approx(r_l4["carbon_uptake_rate"], rel=1e-6)

    # Public-set check: no fake-pack or private-path markers
    raw = CASES_PATH.read_text(encoding="utf-8").lower()
    for forbidden in ("zephyr", "/home/", "c:\\users\\"):
        assert forbidden not in raw
