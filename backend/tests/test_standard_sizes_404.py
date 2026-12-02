"""Spec 404: standard pipe size snapping and pump-system operating point."""

from __future__ import annotations

import math
from typing import Any

import pytest
from fastapi.testclient import TestClient
from fluids.core import Reynolds
from fluids.friction import friction_factor
from test_process_stack_104 import _failure, _request, _run

from app.core.bootstrap import initialize_storage
from app.main import create_app
from app.modules.engineering import bench
from app.modules.process_stack.correlations import darcy_pipe_pressure_drop
from app.modules.process_stack.standard_sizes import (
    GRAVITY,
    PUMP_EVALUATOR_ID,
    STANDARD_PIPE_EVALUATOR_ID,
    PumpOperatingPointEvaluator,
    StandardPipeSizeEvaluator,
)
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

PIPE_EVALUATOR = StandardPipeSizeEvaluator()
PUMP_EVALUATOR = PumpOperatingPointEvaluator()


def workspace_id() -> str:
    initialize_storage(seed_default=True)
    workspace = create_workspace(WorkspaceCreate(name="Schede 404", slug="cards-404", status="active"))
    return workspace.id


def _pipe_inputs(**overrides: tuple[float, str]) -> dict[str, tuple[float, str]]:
    base: dict[str, tuple[float, str]] = {
        "inner_diameter": (0.05, "m"),
        "flow_rate": (0.002, "m**3/s"),
        "density": (998.2, "kg/m3"),
        "dynamic_viscosity": (0.001002, "Pa*s"),
        "length": (10.0, "m"),
        "roughness": (0.000045, "m"),
    }
    base.update(overrides)
    return base


def _pump_inputs(**overrides: tuple[float, str]) -> dict[str, tuple[float, str]]:
    base: dict[str, tuple[float, str]] = {
        "pump_flow_1": (0.0, "m**3/s"),
        "pump_head_1": (22.0, "m"),
        "pump_flow_2": (0.003, "m**3/s"),
        "pump_head_2": (18.0, "m"),
        "pump_flow_3": (0.006, "m**3/s"),
        "pump_head_3": (10.0, "m"),
        "static_head": (10.0, "m"),
        "minor_loss_coefficient": (2.5, "1"),
        "diameter": (0.05, "m"),
        "length": (20.0, "m"),
        "roughness": (0.000045, "m"),
        "density": (998.2, "kg/m3"),
        "dynamic_viscosity": (0.001002, "Pa*s"),
        "pump_efficiency": (70.0, "percent"),
    }
    base.update(overrides)
    return base


def _lagrange_quadratic(q: float, pts: list[tuple[float, float]]) -> float:
    total = 0.0
    for i, (qi, hi) in enumerate(pts):
        basis = 1.0
        for j, (qj, _hj) in enumerate(pts):
            if i != j:
                basis *= (q - qj) / (qi - qj)
        total += hi * basis
    return total


def test_standard_pipe_size_snaps_and_reruns_darcy() -> None:
    inputs = _pipe_inputs()
    result = _run(PIPE_EVALUATOR, _request(PIPE_EVALUATOR, inputs, options={"schedule": "40"}))
    out = {item.name: (item.value.value, item.value.unit) for item in result.outputs}

    assert out["nominal_size"] == (pytest.approx(2.0), "1")
    assert out["snapped_inner_diameter"] == (pytest.approx(0.05248), "m")
    assert out["snapped_outer_diameter"] == (pytest.approx(0.0603), "m")
    assert out["wall_thickness"] == (pytest.approx(0.00391), "m")

    q = inputs["flow_rate"][0]
    req_d = inputs["inner_diameter"][0]
    snap_d = out["snapped_inner_diameter"][0]
    req_v = q / (math.pi * req_d * req_d / 4.0)
    snap_v = q / (math.pi * snap_d * snap_d / 4.0)
    _, _, req_dp = darcy_pipe_pressure_drop(
        density=inputs["density"][0],
        dynamic_viscosity=inputs["dynamic_viscosity"][0],
        velocity=req_v,
        diameter=req_d,
        length=inputs["length"][0],
        roughness=inputs["roughness"][0],
    )
    _, _, snap_dp = darcy_pipe_pressure_drop(
        density=inputs["density"][0],
        dynamic_viscosity=inputs["dynamic_viscosity"][0],
        velocity=snap_v,
        diameter=snap_d,
        length=inputs["length"][0],
        roughness=inputs["roughness"][0],
    )
    assert out["requested_velocity"] == (pytest.approx(req_v, rel=1e-9), "m/s")
    assert out["snapped_velocity"] == (pytest.approx(snap_v, rel=1e-9), "m/s")
    assert out["requested_pressure_drop"] == (pytest.approx(req_dp, rel=1e-9), "Pa")
    assert out["snapped_pressure_drop"] == (pytest.approx(snap_dp, rel=1e-9), "Pa")
    assert out["pressure_drop_ratio"][0] < 1.0
    assert out["pressure_drop_ratio"] == (pytest.approx(snap_dp / req_dp, rel=1e-9), "1")


def test_standard_pipe_size_refuses_above_largest_schedule_size() -> None:
    result = _run(
        PIPE_EVALUATOR,
        _request(PIPE_EVALUATOR, _pipe_inputs(inner_diameter=(5.0, "m")), options={"schedule": "40"}),
    )
    assert _failure(result) == ("refused", "outside_validity_domain", "above_largest_standard_size")


def test_pump_operating_point_matches_independent_head_and_power_check() -> None:
    inputs = _pump_inputs()
    result = _run(PUMP_EVALUATOR, _request(PUMP_EVALUATOR, inputs))
    out = {item.name: (item.value.value, item.value.unit) for item in result.outputs}

    q_op = out["operating_flow_rate"][0]
    h_op = out["operating_head"][0]
    d = inputs["diameter"][0]
    length = inputs["length"][0]
    roughness = inputs["roughness"][0]
    rho = inputs["density"][0]
    mu = inputs["dynamic_viscosity"][0]
    k_minor = inputs["minor_loss_coefficient"][0]
    h_stat = inputs["static_head"][0]
    eff = inputs["pump_efficiency"][0]

    pts = [
        (inputs["pump_flow_1"][0], inputs["pump_head_1"][0]),
        (inputs["pump_flow_2"][0], inputs["pump_head_2"][0]),
        (inputs["pump_flow_3"][0], inputs["pump_head_3"][0]),
    ]
    h_pump_indep = _lagrange_quadratic(q_op, pts)
    v_indep = q_op / (math.pi * d * d / 4.0)
    re_indep = float(Reynolds(V=v_indep, D=d, rho=rho, mu=mu))
    f_indep = float(friction_factor(Re=re_indep, eD=roughness / d, Method="Clamond"))
    h_sys_indep = h_stat + (f_indep * length / d + k_minor) * v_indep * v_indep / (2.0 * GRAVITY)

    assert re_indep >= 4000.0
    assert abs(h_pump_indep - h_sys_indep) / h_pump_indep < 1e-6
    assert out["operating_head"] == (pytest.approx(h_pump_indep, rel=1e-6), "m")
    assert out["velocity"] == (pytest.approx(v_indep, rel=1e-9), "m/s")
    assert out["reynolds_number"] == (pytest.approx(re_indep, rel=1e-9), "1")
    assert out["darcy_friction_factor"] == (pytest.approx(f_indep, rel=1e-9), "1")

    expected_hyd_power = rho * GRAVITY * q_op * h_op
    expected_shaft_power = expected_hyd_power / (eff / 100.0)
    assert out["hydraulic_power"] == (pytest.approx(expected_hyd_power, rel=1e-9), "W")
    assert out["shaft_power"] == (pytest.approx(expected_shaft_power, rel=1e-9), "W")
    assert result.numerical.converged is True
    assert result.numerical.iterations is not None and result.numerical.iterations > 0


@pytest.mark.parametrize(("overrides", "category", "code"), [
    ({"static_head": (25.0, "m")}, "outside_validity_domain", "no_flow_static_head"),
    ({"static_head": (0.0, "m"), "pump_head_3": (20.0, "m"), "pump_head_2": (21.0, "m")},
     "outside_validity_domain", "beyond_pump_curve_data"),
    ({"pump_flow_2": (0.0, "m**3/s")}, "invalid_input", "invalid_pump_curve"),
    ({"pump_flow_2": (0.007, "m**3/s")}, "invalid_input", "invalid_pump_curve"),
    ({"pump_head_2": (25.0, "m")}, "invalid_input", "invalid_pump_curve"),
    ({"pump_head_3": (19.0, "m")}, "invalid_input", "invalid_pump_curve"),
])
def test_pump_operating_point_refusals(
    overrides: dict[str, tuple[float, str]], category: str, code: str
) -> None:
    result = _run(PUMP_EVALUATOR, _request(PUMP_EVALUATOR, _pump_inputs(**overrides)))
    assert _failure(result) == ("refused", category, code)


def test_pump_operating_point_refuses_transitional_reynolds() -> None:
    # Choose high viscosity so Re at operating flow falls in [2040, 4000).
    result = _run(
        PUMP_EVALUATOR,
        _request(PUMP_EVALUATOR, _pump_inputs(dynamic_viscosity=(0.035, "Pa*s"))),
    )
    assert _failure(result) == ("refused", "outside_validity_domain", "transitional_regime")


def test_bench_cards_and_evaluators_routes_for_spec_404() -> None:
    assert STANDARD_PIPE_EVALUATOR_ID in bench.AGENT_RUNNABLE_EVALUATORS
    assert PUMP_EVALUATOR_ID in bench.AGENT_RUNNABLE_EVALUATORS

    ws = workspace_id()
    with TestClient(create_app()) as client:
        evals_resp = client.get(f"/workspaces/{ws}/engineering/evaluators")
        assert evals_resp.status_code == 200, evals_resp.text
        eval_ids = {item["evaluator_id"] for item in evals_resp.json()}
        assert STANDARD_PIPE_EVALUATOR_ID in eval_ids
        assert PUMP_EVALUATOR_ID in eval_ids

        cards_resp = client.get(f"/workspaces/{ws}/engineering/bench/cards")
        assert cards_resp.status_code == 200, cards_resp.text
        cards_by_id = {card["card_id"]: card for card in cards_resp.json()["cards"]}
        assert STANDARD_PIPE_EVALUATOR_ID in cards_by_id
        assert PUMP_EVALUATOR_ID in cards_by_id
        assert cards_by_id[STANDARD_PIPE_EVALUATOR_ID]["title"] == "Diametro commerciale più vicino"
        assert cards_by_id[PUMP_EVALUATOR_ID]["title"] == "Punto di lavoro della pompa"

        for card_id in (STANDARD_PIPE_EVALUATOR_ID, PUMP_EVALUATOR_ID):
            card = cards_by_id[card_id]
            inputs: dict[str, Any] = {field["name"]: field["default"] for field in card["fields"]}
            options: dict[str, str] = {opt["name"]: opt["default"] for opt in card["options"]}
            run_resp = client.post(
                f"/workspaces/{ws}/engineering/bench/runs",
                json={"card_id": card_id, "inputs": inputs, "options": options},
            )
            assert run_resp.status_code == 200, run_resp.text
            detail = run_resp.json()
            assert detail["status"] == "succeeded", detail
            assert detail["verdict"] == "usable", detail
            assert detail["outputs"]
