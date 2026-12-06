"""Spec 443: bench card for gas-permeable wall oxygen transfer and lumped steady-state balance."""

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
from app.modules.photobioreactor import axial_oxygen
from app.modules.process_stack.wall_oxygen import (
    ASSUMPTIONS_HINT,
    EVALUATOR_ID,
    WallOxygenTransferEvaluator,
)
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

EVALUATOR = WallOxygenTransferEvaluator()
DEFAULT_INPUTS: dict[str, tuple[float, str]] = {
    "wall_mass_transfer_coeff": (0.000025, "m/s"),
    "wall_area": (0.27, "m**2"),
    "reactor_volume": (0.0054, "m**3"),
    "control_kla": (0.000055, "1/s"),
    "oxygen_production_rate": (0.0007125, "mol/(m**3*s)"),
    "saturation_concentration": (0.258, "mol/m**3"),
    "max_saturation_fraction": (2.0, "1"),
}
REPO_ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "wall_oxygen_cases_v1.json"


def workspace_id() -> str:
    initialize_storage(seed_default=True)
    workspace = create_workspace(WorkspaceCreate(name="Schede 443", slug="cards-443", status="active"))
    return workspace.id


def _hand_reference(inputs: dict[str, tuple[float, str]]) -> dict[str, float]:
    v = {k: val for k, (val, _unit) in inputs.items()}
    a = v["wall_area"] / v["reactor_volume"]
    wall_kla = v["wall_mass_transfer_coeff"] * a
    wall_kla_per_min = wall_kla * 60.0
    kla_ratio = wall_kla / v["control_kla"]
    c_ss = v["saturation_concentration"] + v["oxygen_production_rate"] / wall_kla
    f_ss = c_ss / v["saturation_concentration"]
    c_ctrl = v["saturation_concentration"] + v["oxygen_production_rate"] / v["control_kla"]
    f_ctrl = c_ctrl / v["saturation_concentration"]
    c_ratio = c_ss / c_ctrl
    excess_ratio = v["control_kla"] / wall_kla
    r_max = wall_kla * (v["max_saturation_fraction"] - 1.0) * v["saturation_concentration"]
    a_req = v["oxygen_production_rate"] / (
        v["wall_mass_transfer_coeff"] * (v["max_saturation_fraction"] - 1.0) * v["saturation_concentration"]
    )
    return {
        "specific_interfacial_area": a,
        "wall_kla": wall_kla,
        "wall_kla_per_min": wall_kla_per_min,
        "kla_ratio": kla_ratio,
        "steady_state_oxygen_concentration": c_ss,
        "steady_state_saturation_fraction": f_ss,
        "control_steady_state_concentration": c_ctrl,
        "control_steady_state_saturation_fraction": f_ctrl,
        "steady_state_oxygen_ratio": c_ratio,
        "excess_oxygen_ratio": excess_ratio,
        "max_allowable_oxygen_production": r_max,
        "required_specific_area": a_req,
    }


def test_axial_oxygen_steady_state_concentration_validates_and_matches_asymptote() -> None:
    c_ss = axial_oxygen.steady_state_concentration(
        r_o2_mol_m3_s=0.0007125,
        k_la_wall_s=0.00125,
        c_sat_mol_m3=0.258,
    )
    assert c_ss == pytest.approx(0.828, rel=1e-12)

    for kwargs in (
        {"r_o2_mol_m3_s": 0.0, "k_la_wall_s": 0.001, "c_sat_mol_m3": 0.25},
        {"r_o2_mol_m3_s": -1e-4, "k_la_wall_s": 0.001, "c_sat_mol_m3": 0.25},
        {"r_o2_mol_m3_s": 1e-4, "k_la_wall_s": 0.0, "c_sat_mol_m3": 0.25},
        {"r_o2_mol_m3_s": 1e-4, "k_la_wall_s": 0.001, "c_sat_mol_m3": 0.0},
        {"r_o2_mol_m3_s": math.nan, "k_la_wall_s": 0.001, "c_sat_mol_m3": 0.25},
    ):
        with pytest.raises(axial_oxygen.AxialOxygenRefused):
            axial_oxygen.steady_state_concentration(**kwargs)


def test_card_catalog_lists_wall_oxygen_card() -> None:
    ws = workspace_id()
    catalog = bench_cards.list_cards(ws)
    card = next(item for item in catalog["cards"] if item["card_id"] == EVALUATOR_ID)
    assert card["evaluator_id"] == EVALUATOR_ID
    assert card["title"] == "Rimozione di ossigeno attraverso parete permeabile"
    assert card["formula"] and card["validity"] and card["source"]
    assert [field["name"] for field in card["fields"]] == list(DEFAULT_INPUTS)
    assert len(card["fields"]) == 7
    assert all(field["label"] and field["unit"] for field in card["fields"])
    assert {field["name"]: field["default"] for field in card["fields"]} == {
        name: value for name, (value, _unit) in DEFAULT_INPUTS.items()
    }


def test_reference_calculation_matches_hand_derived_balance_within_1e6() -> None:
    descriptor = EVALUATOR.descriptor()
    assert descriptor.evaluator_id == EVALUATOR_ID
    assert descriptor.backend_kind == "specialist" and descriptor.backend_name == "wall_oxygen"
    assert descriptor.fidelity == "screening"
    assert descriptor.required_checks == ("VALIDITY_RANGE", "FINITE_OUTPUTS")
    assert EVALUATOR.availability().state == "available"

    within_limit_inputs = {**DEFAULT_INPUTS, "max_saturation_fraction": (4.0, "1")}
    result = _run(EVALUATOR, _request(EVALUATOR, within_limit_inputs))
    out = {item.name: item.value.value for item in result.outputs}
    ref = _hand_reference(within_limit_inputs)
    assert set(out) == set(ref)
    for key, expected in ref.items():
        assert out[key] == pytest.approx(expected, rel=1e-6), key

    checks = {check.id: check for check in result.checks}
    assert set(checks) == {"VALIDITY_RANGE", "FINITE_OUTPUTS"}
    assert all(check.status == "pass" for check in checks.values())
    assert checks["VALIDITY_RANGE"].actual == pytest.approx(ref["steady_state_saturation_fraction"], rel=1e-6)
    assert checks["VALIDITY_RANGE"].limit == pytest.approx(4.0)
    assert checks["VALIDITY_RANGE"].hint == ASSUMPTIONS_HINT
    assert result_verdict(descriptor, result) == "usable"


def test_compatible_units_convert_and_exceeding_fmax_reports_without_refusal() -> None:
    alt_units = {
        **DEFAULT_INPUTS,
        "wall_mass_transfer_coeff": (0.000025 * 60.0, "m/min"),
        "reactor_volume": (5.4, "L"),
        "control_kla": (0.000055 * 60.0, "1/min"),
    }
    res_si = _run(EVALUATOR, _request(EVALUATOR, DEFAULT_INPUTS))
    res_alt = _run(EVALUATOR, _request(EVALUATOR, alt_units))
    assert res_alt.status == "succeeded"
    out_si = {item.name: item.value.value for item in res_si.outputs}
    out_alt = {item.name: item.value.value for item in res_alt.outputs}
    for key, val in out_si.items():
        assert out_alt[key] == pytest.approx(val, rel=1e-9), key

    # Default f_max = 2.0 is exceeded (f_ss ~= 3.209), reported by VALIDITY_RANGE without refusal
    validity = next(check for check in res_si.checks if check.id == "VALIDITY_RANGE")
    assert validity.actual > validity.limit
    assert validity.actual == pytest.approx(out_si["steady_state_saturation_fraction"], rel=1e-9)
    assert validity.limit == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"wall_mass_transfer_coeff": (0.0, "m/s")}, "input_non_positive"),
        ({"wall_mass_transfer_coeff": (-1e-5, "m/s")}, "input_non_positive"),
        ({"wall_area": (0.0, "m**2")}, "input_non_positive"),
        ({"reactor_volume": (0.0, "m**3")}, "input_non_positive"),
        ({"control_kla": (-1e-5, "1/s")}, "input_non_positive"),
        ({"oxygen_production_rate": (0.0, "mol/(m**3*s)")}, "input_non_positive"),
        ({"saturation_concentration": (0.0, "mol/m**3")}, "input_non_positive"),
        ({"max_saturation_fraction": (1.0, "1")}, "max_saturation_fraction_invalid"),
        ({"max_saturation_fraction": (0.8, "1")}, "max_saturation_fraction_invalid"),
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


def test_bench_run_route_stores_wall_oxygen_run() -> None:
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
            json={"card_id": EVALUATOR_ID, "inputs": {**inputs, "max_saturation_fraction": 1.0}, "options": {}},
        )
        assert refusal.status_code == 200, refusal.text
        refused = refusal.json()
        assert refused["status"] == "refused"
        assert refused["failure"] and refused["failure"].get("backend_code") == "max_saturation_fraction_invalid"


def test_wall_oxygen_benchmark_cases_schema_reference_and_leak_guard() -> None:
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
    assert l2_checks[0]["value"] == pytest.approx(r_l2["specific_interfacial_area"], rel=1e-6)
    assert l2_checks[1]["value"] == pytest.approx(r_l2["wall_kla"], rel=1e-6)
    assert l2_checks[2]["value"] == pytest.approx(r_l2["kla_ratio"], rel=1e-6)
    assert l2_checks[3]["value"] == pytest.approx(r_l2["steady_state_oxygen_concentration"], rel=1e-6)
    assert l2_checks[4]["value"] == pytest.approx(r_l2["steady_state_saturation_fraction"], rel=1e-6)
    assert l2_checks[5]["value"] == pytest.approx(r_l2["control_steady_state_concentration"], rel=1e-6)
    assert l2_checks[6]["value"] == pytest.approx(r_l2["steady_state_oxygen_ratio"], rel=1e-6)

    l3_inputs = {
        "wall_mass_transfer_coeff": (0.000030, "m/s"),
        "wall_area": (0.80, "m**2"),
        "reactor_volume": (0.010, "m**3"),
        "control_kla": (0.000060, "1/s"),
        "oxygen_production_rate": (0.00060, "mol/(m**3*s)"),
        "saturation_concentration": (0.25, "mol/m**3"),
        "max_saturation_fraction": (2.0, "1"),
    }
    r_l3 = _hand_reference(l3_inputs)
    l3_checks = data["tasks"][1]["checks"]
    assert l3_checks[0]["value"] == pytest.approx(r_l3["required_specific_area"], rel=1e-6)
    assert l3_checks[1]["value"] == pytest.approx(r_l3["required_specific_area"] * 0.010, rel=1e-6)
    assert l3_checks[2]["value"] == pytest.approx(r_l3["wall_kla"], rel=1e-6)
    assert l3_checks[3]["value"] == pytest.approx(r_l3["kla_ratio"], rel=1e-6)
    assert l3_checks[4]["value"] == pytest.approx(r_l3["steady_state_oxygen_concentration"], rel=1e-6)

    # Public-set check: no fake-pack or private-path markers
    raw = CASES_PATH.read_text(encoding="utf-8").lower()
    for forbidden in ("zephyr", "/home/", "c:\\users\\"):
        assert forbidden not in raw
