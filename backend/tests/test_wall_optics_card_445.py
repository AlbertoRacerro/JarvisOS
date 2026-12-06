"""Spec 445: bench card for transparent wall transmittance, fouling loss, and cleaning recovery."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_process_stack_104 import _failure, _request, _run

from app.core.bootstrap import initialize_storage
from app.main import create_app
from app.modules.bio_models.slab import wall_transmission_factor
from app.modules.engineering import bench_cards
from app.modules.engineering.evaluator_contracts import result_verdict
from app.modules.process_stack.wall_optics import (
    ASSUMPTIONS_HINT,
    EVALUATOR_ID,
    SECONDS_PER_DAY,
    WallOpticsFoulingEvaluator,
)
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

EVALUATOR = WallOpticsFoulingEvaluator()
DEFAULT_INPUTS: dict[str, tuple[float, str]] = {
    "incident_par": (500.0, "umol/(m**2*s)"),
    "virgin_transmittance": (0.92, "1"),
    "exposure_days": (70.0, "d"),
    "fouling_rate": (0.037, "1/d"),
    "fouling_floor": (0.50, "1"),
    "cleaning_recovery_fraction": (0.97, "1"),
    "min_acceptable_transmittance": (0.80, "1"),
}
REPO_ROOT = Path(__file__).resolve().parents[2]
CASES_PATH = REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "wall_optics_cases_v1.json"


def workspace_id() -> str:
    initialize_storage(seed_default=True)
    workspace = create_workspace(WorkspaceCreate(name="Schede 445", slug="cards-445", status="active"))
    return workspace.id


def _hand_reference(inputs: dict[str, tuple[float, str]]) -> dict[str, float]:
    v = {k: val for k, (val, _unit) in inputs.items()}
    i_0 = v["incident_par"]
    t_0 = v["virgin_transmittance"]
    t_fouled = wall_transmission_factor(
        elapsed_s=v["exposure_days"] * SECONDS_PER_DAY,
        base_transmittance=t_0,
        fouling_rate_1_s=v["fouling_rate"] / SECONDS_PER_DAY,
        fouling_floor=v["fouling_floor"],
    )
    loss_f = t_0 - t_fouled
    rel_loss_f = loss_f / t_0
    t_clean = t_fouled + v["cleaning_recovery_fraction"] * loss_f
    loss_perm = t_0 - t_clean
    rel_loss_perm = loss_perm / t_0
    return {
        "fouled_transmittance": t_fouled,
        "fouled_transmission_loss": loss_f,
        "fouled_relative_loss": rel_loss_f,
        "post_cleaning_transmittance": t_clean,
        "permanent_transmission_loss": loss_perm,
        "permanent_relative_loss": rel_loss_perm,
        "virgin_delivered_par": i_0 * t_0,
        "fouled_delivered_par": i_0 * t_fouled,
        "post_cleaning_delivered_par": i_0 * t_clean,
        "cleaning_par_recovery": i_0 * (t_clean - t_fouled),
        "permanent_par_loss": i_0 * loss_perm,
    }


def test_card_catalog_lists_wall_optics_card() -> None:
    ws = workspace_id()
    catalog = bench_cards.list_cards(ws)
    card = next(item for item in catalog["cards"] if item["card_id"] == EVALUATOR_ID)
    assert card["evaluator_id"] == EVALUATOR_ID
    assert card["title"] == "Trasmissione ottica parete, sporcamento e pulizia"
    assert card["formula"] and card["validity"] and card["source"]
    assert [field["name"] for field in card["fields"]] == list(DEFAULT_INPUTS)
    assert len(card["fields"]) == 7
    assert all(field["label"] and field["unit"] for field in card["fields"])
    assert {field["name"]: field["default"] for field in card["fields"]} == {
        name: value for name, (value, _unit) in DEFAULT_INPUTS.items()
    }


def test_reference_calculation_matches_slab_and_par_within_1e6() -> None:
    descriptor = EVALUATOR.descriptor()
    assert descriptor.evaluator_id == EVALUATOR_ID
    assert descriptor.backend_kind == "specialist" and descriptor.backend_name == "wall_optics"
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
    expected_ratio = DEFAULT_INPUTS["min_acceptable_transmittance"][0] / ref["post_cleaning_transmittance"]
    assert checks["VALIDITY_RANGE"].actual == pytest.approx(expected_ratio, rel=1e-6)
    assert checks["VALIDITY_RANGE"].actual <= checks["VALIDITY_RANGE"].limit
    assert checks["VALIDITY_RANGE"].limit == pytest.approx(1.0)
    assert checks["VALIDITY_RANGE"].hint == ASSUMPTIONS_HINT
    assert result_verdict(descriptor, result) == "usable"


def test_compatible_units_zero_transmittance_and_below_min_validity() -> None:
    alt_units = {
        "incident_par": (500.0e-6, "mol/(m**2*s)"),
        "virgin_transmittance": (92.0, "percent"),
        "exposure_days": (70.0 * 24.0, "h"),
        "fouling_rate": (0.037 / SECONDS_PER_DAY, "1/s"),
        "fouling_floor": (50.0, "percent"),
        "cleaning_recovery_fraction": (97.0, "percent"),
        "min_acceptable_transmittance": (80.0, "percent"),
    }
    res_si = _run(EVALUATOR, _request(EVALUATOR, DEFAULT_INPUTS))
    res_alt = _run(EVALUATOR, _request(EVALUATOR, alt_units))
    assert res_alt.status == "succeeded"
    out_si = {item.name: item.value.value for item in res_si.outputs}
    out_alt = {item.name: item.value.value for item in res_alt.outputs}
    for key, val in out_si.items():
        assert out_alt[key] == pytest.approx(val, rel=1e-6), key

    # Below-threshold post-cleaning transmittance reports actual > limit without refusal
    below_min_inputs = {**DEFAULT_INPUTS, "cleaning_recovery_fraction": (0.10, "1")}
    res_below = _run(EVALUATOR, _request(EVALUATOR, below_min_inputs))
    assert res_below.status == "succeeded"
    out_below = {item.name: item.value.value for item in res_below.outputs}
    validity = next(check for check in res_below.checks if check.id == "VALIDITY_RANGE")
    assert validity.actual > validity.limit
    assert validity.actual == pytest.approx(
        below_min_inputs["min_acceptable_transmittance"][0] / out_below["post_cleaning_transmittance"], rel=1e-9
    )

    # Zero post-cleaning transmittance edge case (f_min=0, r_clean=0, high k_f*t) avoids ZeroDivisionError and stays finite
    zero_inputs = {
        **DEFAULT_INPUTS,
        "exposure_days": (10000.0, "d"),
        "fouling_rate": (1.0, "1/d"),
        "fouling_floor": (0.0, "1"),
        "cleaning_recovery_fraction": (0.0, "1"),
    }
    res_zero = _run(EVALUATOR, _request(EVALUATOR, zero_inputs))
    assert res_zero.status == "succeeded"
    checks_zero = {check.id: check for check in res_zero.checks}
    assert checks_zero["FINITE_OUTPUTS"].status == "pass"
    assert checks_zero["VALIDITY_RANGE"].actual > checks_zero["VALIDITY_RANGE"].limit


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"incident_par": (0.0, "umol/(m**2*s)")}, "incident_par_invalid"),
        ({"incident_par": (-10.0, "umol/(m**2*s)")}, "incident_par_invalid"),
        ({"virgin_transmittance": (0.0, "1")}, "virgin_transmittance_invalid"),
        ({"virgin_transmittance": (1.05, "1")}, "virgin_transmittance_invalid"),
        ({"exposure_days": (-1.0, "d")}, "exposure_days_invalid"),
        ({"fouling_rate": (-0.01, "1/d")}, "fouling_rate_invalid"),
        ({"fouling_floor": (-0.01, "1")}, "fouling_floor_invalid"),
        ({"fouling_floor": (1.01, "1")}, "fouling_floor_invalid"),
        ({"cleaning_recovery_fraction": (-0.01, "1")}, "cleaning_recovery_fraction_invalid"),
        ({"cleaning_recovery_fraction": (1.01, "1")}, "cleaning_recovery_fraction_invalid"),
        ({"min_acceptable_transmittance": (0.0, "1")}, "min_acceptable_transmittance_invalid"),
        ({"min_acceptable_transmittance": (1.01, "1")}, "min_acceptable_transmittance_invalid"),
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


def test_bench_run_route_stores_wall_optics_run() -> None:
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
            json={"card_id": EVALUATOR_ID, "inputs": {**inputs, "cleaning_recovery_fraction": 1.2}, "options": {}},
        )
        assert refusal.status_code == 200, refusal.text
        refused = refusal.json()
        assert refused["status"] == "refused"
        assert refused["failure"] and refused["failure"].get("backend_code") == "cleaning_recovery_fraction_invalid"


def test_wall_optics_benchmark_cases_schema_reference_and_leak_guard() -> None:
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
    assert l2_checks[0]["value"] == pytest.approx(r_l2["fouled_transmittance"], rel=1e-6)
    assert l2_checks[1]["value"] == pytest.approx(r_l2["fouled_relative_loss"], rel=1e-6)
    assert l2_checks[2]["value"] == pytest.approx(r_l2["post_cleaning_transmittance"], rel=1e-6)
    assert l2_checks[3]["value"] == pytest.approx(r_l2["fouled_delivered_par"], rel=1e-6)
    assert l2_checks[4]["value"] == pytest.approx(r_l2["post_cleaning_delivered_par"], rel=1e-6)
    assert l2_checks[5]["value"] == pytest.approx(r_l2["cleaning_par_recovery"], rel=1e-6)
    assert l2_checks[6]["value"] == pytest.approx(r_l2["permanent_par_loss"], rel=1e-6)

    l3_a = _hand_reference(
        {
            "incident_par": (600.0, "umol/(m**2*s)"),
            "virgin_transmittance": (0.92, "1"),
            "exposure_days": (90.0, "d"),
            "fouling_rate": (0.030, "1/d"),
            "fouling_floor": (0.55, "1"),
            "cleaning_recovery_fraction": (0.96, "1"),
            "min_acceptable_transmittance": (0.80, "1"),
        }
    )
    l3_b = _hand_reference(
        {
            "incident_par": (600.0, "umol/(m**2*s)"),
            "virgin_transmittance": (0.88, "1"),
            "exposure_days": (90.0, "d"),
            "fouling_rate": (0.045, "1/d"),
            "fouling_floor": (0.40, "1"),
            "cleaning_recovery_fraction": (0.88, "1"),
            "min_acceptable_transmittance": (0.80, "1"),
        }
    )
    l3_checks = data["tasks"][1]["checks"]
    assert l3_checks[0]["value"] == pytest.approx(l3_a["fouled_transmittance"], rel=1e-6)
    assert l3_checks[1]["value"] == pytest.approx(l3_a["post_cleaning_transmittance"], rel=1e-6)
    assert l3_checks[2]["value"] == pytest.approx(l3_a["permanent_par_loss"], rel=1e-6)
    assert l3_checks[3]["value"] == pytest.approx(l3_b["fouled_transmittance"], rel=1e-6)
    assert l3_checks[4]["value"] == pytest.approx(l3_b["post_cleaning_transmittance"], rel=1e-6)
    assert l3_checks[5]["value"] == pytest.approx(l3_b["permanent_par_loss"], rel=1e-6)
    assert l3_checks[6]["value"] == pytest.approx(
        l3_b["permanent_par_loss"] - l3_a["permanent_par_loss"], rel=1e-6
    )

    l4_det = _hand_reference(
        {
            "incident_par": (500.0, "umol/(m**2*s)"),
            "virgin_transmittance": (0.90, "1"),
            "exposure_days": (60.0, "d"),
            "fouling_rate": (0.040, "1/d"),
            "fouling_floor": (0.50, "1"),
            "cleaning_recovery_fraction": (1.0, "1"),
            "min_acceptable_transmittance": (0.80, "1"),
        }
    )
    l4_checks = data["tasks"][2]["rubric"][0]["checks"]
    assert l4_checks[0]["value"] == pytest.approx(l4_det["fouled_transmittance"], rel=1e-6)
    assert l4_checks[1]["value"] == pytest.approx(l4_det["fouled_delivered_par"], rel=1e-6)

    # Public-set check: no fake-pack or private-path markers
    raw = CASES_PATH.read_text(encoding="utf-8").lower()
    for forbidden in ("zephyr", "/home/", "c:\\users\\"):
        assert forbidden not in raw
