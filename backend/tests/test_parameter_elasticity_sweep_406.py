"""Tests for Spec 406 — PARAMETER-ELASTICITY-SWEEP-1."""
from __future__ import annotations

import math
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import create_app
from app.modules.agents.hermes import broker_mcp
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    CapabilityGrantRef,
    CapabilityScope,
    StructuredToolCall,
)
from app.modules.engineering.elasticity_sweep import (
    ElasticitySweepRequest,
    list_sweepable_cards,
    run_elasticity_sweep,
)
from app.modules.engineering.evaluator_contracts import (
    EvaluationRequest,
    EvaluationResult,
    EvaluatorAvailability,
    EvaluatorDescriptor,
    NamedQuantity,
    ResultCheck,
)
from app.modules.engineering.refs import EvaluationResultRef, Quantity
from app.modules.workspaces.service import create_workspace, default_workspace_payload


@pytest.fixture
def ws_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    data_root = tmp_path / "jarvis_data"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    initialize_database()
    ws = create_workspace(default_workspace_payload())
    app = create_app()
    client = TestClient(app)
    return ws.id, client, data_root


def test_velocity_sweep_darcy_scaling_and_sorting(ws_env) -> None:
    ws_id, client, data_root = ws_env
    resp = client.post(
        f"/workspaces/{ws_id}/engineering/bench/elasticity-sweep",
        json={
            "card_id": "fluids.pipe_pressure_drop",
            "sweep_parameter": "velocity",
            "min_factor": 0.5,
            "max_factor": 2.0,
            "num_points": 5,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["card_id"] == "fluids.pipe_pressure_drop"
    assert body["point_count"] == 5
    assert body["usable_point_count"] == 5
    assert body["failed_point_count"] == 0
    factors = [p["factor"] for p in body["points"]]
    assert factors == sorted(factors)
    assert math.isclose(factors[0], 0.5)
    assert math.isclose(factors[-1], 2.0)
    assert any(math.isclose(f, 1.0) for f in factors)

    by_name = {item["output_name"]: item for item in body["elasticities"]}
    dp = by_name["pressure_drop"]
    re_out = by_name["reynolds_number"]
    assert 1.7 <= dp["local_elasticity"] <= 2.05
    assert dp["method"] == "log_log"
    assert math.isclose(re_out["local_elasticity"], 1.0, rel_tol=1e-4)
    assert math.isclose(re_out["at_max_factor"]["ratio"], 2.0, rel_tol=1e-4)
    assert re_out["monotonic"] == "increasing"

    # Sorted by abs(local_elasticity) descending (None last)
    abs_vals = [abs(item["local_elasticity"]) for item in body["elasticities"] if item["local_elasticity"] is not None]
    assert abs_vals == sorted(abs_vals, reverse=True)

    # Pure read-only: no bench run artifacts written
    bench_dir = data_root / "workspaces" / ws_id / "bench"
    assert not bench_dir.exists() or not any(bench_dir.iterdir())


def test_diameter_sweep_negative_elasticity_and_validation_422(ws_env) -> None:
    ws_id, client, _ = ws_env
    resp = client.post(
        f"/workspaces/{ws_id}/engineering/bench/elasticity-sweep",
        json={
            "card_id": "fluids.pipe_pressure_drop",
            "sweep_parameter": "diameter",
            "min_factor": 0.5,
            "max_factor": 2.0,
            "num_points": 5,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by_name = {item["output_name"]: item for item in body["elasticities"]}
    assert by_name["pressure_drop"]["local_elasticity"] < -0.9
    assert body["min_factor_headline"].startswith("Con diameter ×0.50:")
    assert body["max_factor_headline"].startswith("Con diameter ×2.00:")
    assert "×" in body["min_factor_headline"] or "÷" in body["min_factor_headline"]

    # Unknown workspace -> 404
    assert (
        client.post(
            "/workspaces/nonexistent-ws/engineering/bench/elasticity-sweep",
            json={"card_id": "fluids.pipe_pressure_drop", "sweep_parameter": "velocity"},
        ).status_code
        == 404
    )

    # Validation errors -> 422
    bad_payloads = [
        {"card_id": "unknown.card", "sweep_parameter": "velocity"},
        {"card_id": "fluids.pipe_pressure_drop", "sweep_parameter": "unknown_param"},
        {"card_id": "fluids.pipe_pressure_drop", "sweep_parameter": "velocity", "min_factor": 1.0},
        {"card_id": "fluids.pipe_pressure_drop", "sweep_parameter": "velocity", "max_factor": 1.0},
        {
            "card_id": "fluids.pipe_pressure_drop",
            "sweep_parameter": "velocity",
            "base_inputs": {"velocity": 0.0},
        },
        {
            "card_id": "fluids.pipe_pressure_drop",
            "sweep_parameter": "velocity",
            "base_inputs": {"velocity": True},
        },
    ]
    for bad in bad_payloads:
        r = client.post(f"/workspaces/{ws_id}/engineering/bench/elasticity-sweep", json=bad)
        assert r.status_code == 422, f"Expected 422 for {bad}, got {r.status_code}: {r.text}"


def test_out_of_validity_transitional_reynolds_honest_exclusion(ws_env) -> None:
    ws_id, client, _ = ws_env
    # Default Re at velocity=1.0, D=0.05, rho=997, mu=0.00089 is ~56,011.
    # At velocity=0.06 m/s (Re ~ 3360), transitional zone 2100 <= Re < 4000 is not_usable.
    # Sweeping velocity=0.06 with min_factor=0.5 (Re~1680 laminar, usable), 1.0 (Re~3360, not_usable),
    # or sweeping velocity=0.12 (Re~6721, usable) with min_factor=0.5 (Re~3360, not_usable)
    resp = client.post(
        f"/workspaces/{ws_id}/engineering/bench/elasticity-sweep",
        json={
            "card_id": "fluids.pipe_pressure_drop",
            "sweep_parameter": "velocity",
            "base_inputs": {"velocity": 0.12},
            "min_factor": 0.5,
            "max_factor": 2.0,
            "num_points": 5,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["failed_point_count"] >= 1
    assert body["usable_point_count"] < body["point_count"]
    not_usable_pts = [p for p in body["points"] if not p["usable"]]
    assert any(p["verdict"] == "not_usable" for p in not_usable_pts)
    # min_factor point (0.5 -> v=0.06, Re~3360) is not_usable -> at_min_factor is n/d
    by_name = {item["output_name"]: item for item in body["elasticities"]}
    assert by_name["pressure_drop"]["at_min_factor"]["scaling_label"] == "n/d"
    assert by_name["pressure_drop"]["at_min_factor"]["value"] is None


def test_normalized_slope_and_evaluator_exception_handling(ws_env) -> None:
    ws_id, _, _ = ws_env

    class _ZeroCrossingEvaluator:
        def descriptor(self) -> EvaluatorDescriptor:
            return EvaluatorDescriptor(
                evaluator_id="fluids.pipe_pressure_drop",
                backend_kind="process_kernel",
                backend_name="test_eval",
                backend_version="test.1",
                fidelity="screening",
                required_checks=("OK",),
            )

        def availability(self) -> EvaluatorAvailability:
            return EvaluatorAvailability(evaluator_id="fluids.pipe_pressure_drop", state="available")

        def evaluate(self, request: EvaluationRequest) -> EvaluationResult:
            inputs = {item.name: item.value.value for item in request.inputs}
            v = inputs["velocity"]
            if v > 1.5:
                raise RuntimeError("boom_above_1_5")
            # Crosses zero around v=0.75: y = v - 0.75
            return EvaluationResult(
                result_ref=EvaluationResultRef(
                    authority_owner="correlation_cards",
                    object_type="evaluation_result",
                    object_id=f"res-{uuid4().hex[:8]}",
                    workspace_id=ws_id,
                    revision="1",
                ),
                request_ref=request.request_ref,
                evaluator_id=request.evaluator_id,
                backend_version="test.1",
                status="succeeded",
                fidelity="screening",
                outputs=(
                    NamedQuantity(name="signed_delta", value=Quantity(value=v - 0.75, unit="1")),
                ),
                checks=(
                    ResultCheck(id="OK", family="plausibility", status="pass", hint="ok", source="physical_limit"),
                ),
                completed_at=datetime.now(UTC),
            )

    req = ElasticitySweepRequest(
        card_id="fluids.pipe_pressure_drop",
        sweep_parameter="velocity",
        min_factor=0.5,
        max_factor=2.0,
        num_points=5,
    )
    resp = run_elasticity_sweep(ws_id, req, registry={"fluids.pipe_pressure_drop": _ZeroCrossingEvaluator()})
    assert resp.failed_point_count == 1
    assert resp.usable_point_count == 4
    assert resp.elasticities[0].method == "normalized_slope"
    assert resp.elasticities[0].local_elasticity is not None
    assert resp.elasticities[0].at_max_factor.scaling_label == "n/d"


def test_hermes_parameter_elasticity_view_and_schema_budget(ws_env) -> None:
    ws_id, _, _ = ws_env
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="thread-406",
        hermes_session_id="hermes-406",
        profile_id="isaac",
        workspace_id=ws_id,
        generation=1,
        upstream_revision="2bd378ed1b8d6bf2192cb26e0a55ff3091e6bd19",
    )
    grant = CapabilityGrantRef(
        grant_id="grant-406",
        capability_id="jarvis.knowledge_read",
        issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=ws_id, jarvis_thread_id="thread-406"),
        issued_at=now,
        expires_at=now.replace(year=now.year + 1),
    )

    def _call(args: dict) -> tuple[dict | None, str]:
        call = StructuredToolCall(
            call_id=str(uuid4()),
            capability_id="jarvis.knowledge_read",
            grant_id="grant-406",
            correlation_id="corr-406",
            session_ref=session,
            arguments=args,
            requested_at=now,
            deadline_at=now.replace(year=now.year + 1),
        )
        return dispatch_knowledge_read_tool(call, ws_id, "invalid_arguments", grant=grant)

    # 1. Catalog mode (no node_ref)
    cat, err = _call({"grant_id": "grant-406", "view": "parameter_elasticity"})
    assert cat is not None, err
    assert cat["mode"] == "catalog"
    card_ids = {c["card_id"] for c in cat["cards"]}
    assert card_ids == {c["card_id"] for c in list_sweepable_cards()}

    # 2. Sweep mode with ;key=value overrides
    res, err = _call(
        {
            "grant_id": "grant-406",
            "view": "parameter_elasticity",
            "node_ref": "fluids.pipe_pressure_drop",
            "query": "velocity;diameter=0.1;min_factor=0.5;max_factor=2.0",
            "limit": 5,
        }
    )
    assert res is not None, err
    assert res["mode"] == "sweep"
    assert res["card_id"] == "fluids.pipe_pressure_drop"
    assert res["sweep_parameter"] == "velocity"
    assert res["point_count"] == 5
    assert any(item["output_name"] == "pressure_drop" for item in res["elasticities"])

    # 3. Invalid query / zero baseline
    bad, bad_err = _call(
        {
            "grant_id": "grant-406",
            "view": "parameter_elasticity",
            "node_ref": "fluids.pipe_pressure_drop",
            "query": "velocity;velocity=0",
        }
    )
    assert bad is None
    assert bad_err == "invalid_arguments"

    # 4. Zero new properties added to jarvis_knowledge_read MCP schema
    props = broker_mcp._KNOWLEDGE_READ_TOOL["inputSchema"]["properties"]
    assert "parameter_elasticity" in props["view"]["enum"]
    assert "sweep_parameter" not in props
    assert "min_factor" not in props
    assert "max_factor" not in props
