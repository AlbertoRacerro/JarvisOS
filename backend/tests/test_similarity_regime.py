"""Offline tests for spec 399 — SIMILARITY-REGIME-1."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.main import app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import AddUnit, DraftQuantity, SetUnitParams
from app.modules.process_stack.pbr_unit import _parameters, hydraulics, water_properties
from app.modules.process_stack.similarity import compare_groups, reynolds_regime, unit_groups

BASE = {"tube_inner_diameter": 0.05, "tube_length": 100.0, "tube_count": 4.0, "liquid_velocity": 0.03,
        "pump_efficiency": 60.0, "baffle_friction_multiplier": 1.0, "oxygen_kla": 0.002,
        "oxygen_saturation": 0.0075, "peak_par": 1500.0, "photoperiod": 50400.0,
        "diffuse_fraction": 0.0, "temperature_mean": 293.15, "temperature_amplitude": 3.0}
UNITS = {"tube_inner_diameter": "m", "tube_length": "m", "tube_count": "dimensionless", "liquid_velocity": "m/s",
         "pump_efficiency": "percent", "baffle_friction_multiplier": "dimensionless", "oxygen_kla": "1/s",
         "oxygen_saturation": "kg/m3", "peak_par": "umol/(m2.s)", "photoperiod": "s",
         "diffuse_fraction": "dimensionless", "temperature_mean": "K", "temperature_amplitude": "K"}


def _groups(**changes: float) -> dict[str, Any]:
    params = {**BASE, **changes}
    return unit_groups(params, water_properties(params))


def _add_unit(workspace_id: str, draft_name: str, tag: str, omit: tuple[str, ...] = (), **changes: float) -> None:
    values = {key: value for key, value in {**BASE, **changes}.items() if key not in omit}
    created = draft.create_draft(workspace_id, draft_name)
    draft.patch(workspace_id, created["draft_id"], created["revision"], [
        AddUnit(op="add_unit", id="u1", type="PhotobioreactorT1", tag=tag, x=0, y=0),
        SetUnitParams(op="set_unit_params", unit="u1",
                      values={key: DraftQuantity(value=value, unit=UNITS[key]) for key, value in values.items()}),
    ])


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, str]:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    now = "2026-11-28T10:00:00Z"
    ids = {"project": "proj-1", "other": "proj-2", "ref": "ver-ref", "cand": "ver-cand", "foreign": "ver-foreign",
           "ref_ws": "ws-ref", "cand_ws": "ws-cand", "foreign_ws": "ws-foreign"}
    with open_sqlite_connection() as conn:
        for workspace_id, name, status in (("proj-1", "Alpha", "active"), ("proj-2", "Beta", "active"),
                                           ("ws-ref", "Alpha ref", "design_version"),
                                           ("ws-cand", "Alpha cand", "design_version"),
                                           ("ws-foreign", "Beta v", "design_version")):
            conn.execute("INSERT INTO workspaces (id, name, slug, description, status, created_at, updated_at) "
                         "VALUES (?, ?, ?, '', ?, ?, ?)", (workspace_id, name, f"slug-{workspace_id}", status, now, now))
        for version, project, workspace_id, active in (("ver-ref", "proj-1", "ws-ref", 1), ("ver-cand", "proj-1", "ws-cand", 0),
                                                       ("ver-foreign", "proj-2", "ws-foreign", 1)):
            conn.execute("INSERT INTO design_project_versions (id, project_id, data_workspace_id, parent_version_id, "
                         "label, active, created_at, source_mode) VALUES (?, ?, ?, NULL, ?, ?, ?, 'empty')",
                         (version, project, workspace_id, version, active, now))
        conn.commit()
    return ids


def _post(client: TestClient, env: dict[str, str], **body: Any) -> Any:
    payload = {"reference_version_id": env["ref"], "candidate_version_id": env["cand"], **body}
    return client.post(f"/workspaces/{env['project']}/design-versions/similarity", json=payload)


def test_prototype_laminar_against_full_scale_turbulent_lists_reynolds_first() -> None:
    reference = _groups(tube_inner_diameter=0.05, liquid_velocity=0.03)
    candidate = _groups(tube_inner_diameter=0.2, liquid_velocity=0.5)
    assert 1300 < reference["reynolds"]["value"] < 1700
    rows = compare_groups(reference, candidate, 0.1)
    assert rows[0]["group"] == "reynolds" and not rows[0]["preserved"]
    assert (rows[0]["reference_regime"], rows[0]["candidate_regime"]) == ("laminar", "turbulent")
    assert "laminar against turbulent" in rows[0]["reason"]


def test_identical_units_preserve_all_and_scaling_l_and_v_keeps_only_removal_number() -> None:
    reference = _groups()
    assert all(row["preserved"] for row in compare_groups(reference, _groups(), 0.1))
    scaled = _groups(tube_length=400.0, liquid_velocity=0.12)  # L and v x4, kLa and D unchanged
    by_group = {row["group"]: row for row in compare_groups(reference, scaled, 0.1)}
    assert by_group["oxygen_removal_number"]["preserved"]
    assert not by_group["aspect_ratio"]["preserved"]


def test_tolerance_is_honoured() -> None:
    reference = _groups()
    candidate = _groups(tube_length=108.0)  # aspect ratio 1.08, regime-free
    pick = lambda tol: next(r for r in compare_groups(reference, candidate, tol) if r["group"] == "aspect_ratio")  # noqa: E731
    assert pick(0.1)["preserved"] and not pick(0.05)["preserved"]


def test_reynolds_and_regime_equal_hydraulics() -> None:
    for diameter, velocity in ((0.05, 0.03), (0.05, 0.06), (0.2, 0.5)):
        params = _parameters({"params": {key: {"si": value} for key, value in
                                         {**BASE, "tube_inner_diameter": diameter, "liquid_velocity": velocity}.items()}})
        groups = unit_groups(params, water_properties(params))
        hydro = hydraulics(params)
        assert groups["reynolds"]["value"] == pytest.approx(hydro["reynolds_number"], rel=1e-12)
        assert groups["reynolds"]["regime"] == hydro["regime"]


def test_transitional_regime_and_thresholds_equal_hydraulics() -> None:
    assert reynolds_regime(2039.999) == "laminar"
    assert reynolds_regime(2040.0) == "transitional_regime"
    assert reynolds_regime(3999.999) == "transitional_regime"
    assert reynolds_regime(4000.0) == "turbulent"

    props = water_properties(BASE)
    diameter = BASE["tube_inner_diameter"]
    for target_re, expected_regime in (
        (2039.999, "laminar"),
        (2040.0 * (1.0 + 1e-12), "transitional_regime"),
        (3000.0, "transitional_regime"),
        (3999.999, "transitional_regime"),
        (4000.0 * (1.0 + 1e-12), "turbulent"),
    ):
        velocity = target_re * props["dynamic_viscosity"] / (props["density"] * diameter)
        params = _parameters({"params": {key: {"si": value} for key, value in
                                         {**BASE, "liquid_velocity": velocity}.items()}})
        groups = unit_groups(params, props)
        hydro = hydraulics(params)
        assert groups["reynolds"]["value"] == pytest.approx(hydro["reynolds_number"], rel=1e-12)
        assert groups["reynolds"]["regime"] == hydro["regime"] == expected_regime


def test_route_pairs_units_lists_unpaired_and_invalid(env: dict[str, str]) -> None:
    _add_unit(env["ref_ws"], "Train", "PBR-1")
    _add_unit(env["ref_ws"], "Extra", "PBR-X")
    _add_unit(env["cand_ws"], "Train", "PBR-1", tube_inner_diameter=0.2, liquid_velocity=0.5)
    _add_unit(env["cand_ws"], "Broken", "PBR-B", omit=("oxygen_kla",))
    with TestClient(app) as client:
        response = _post(client, env)
        assert response.status_code == 200
        body = response.json()
        assert body["paired_by"] == "name" and len(body["pairs"]) == 1
        assert body["pairs"][0]["comparison"][0]["group"] == "reynolds"
        assert "laminar against turbulent" in body["message"]
        assert body["only_in_reference"] == ["Extra:PBR-X"]
        assert body["invalid_parameters"][0]["version"] == "candidate"
        assert body["invalid_parameters"][0]["fields"] == ["oxygen_kla"]
        assert _post(client, env).json() == body  # deterministic


def test_single_unit_pairing_and_refusals(env: dict[str, str]) -> None:
    _add_unit(env["ref_ws"], "Proto", "A")
    with TestClient(app) as client:
        refused = _post(client, env)
        assert refused.status_code == 422 and "No pair" in refused.json()["detail"]
        _add_unit(env["cand_ws"], "Plant", "B", liquid_velocity=0.5)
        paired = _post(client, env)
        assert paired.status_code == 200 and paired.json()["paired_by"] == "single_unit"
        assert _post(client, env, tolerance=0).status_code == 422
        assert _post(client, env, tolerance=1.5).status_code == 422


def _digest(root: Path) -> dict[str, str]:
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file() and not path.name.endswith(("-wal", "-shm"))}


def test_route_is_read_only_and_scoped_to_project(env: dict[str, str]) -> None:
    _add_unit(env["ref_ws"], "Train", "PBR-1")
    _add_unit(env["cand_ws"], "Train", "PBR-1", liquid_velocity=0.5)
    root = build_paths().data_root
    with TestClient(app) as client:
        before = _digest(root)
        assert _post(client, env).status_code == 200
        assert _digest(root) == before
        assert _post(client, env, candidate_version_id=env["foreign"]).status_code == 404
        unknown = client.post("/workspaces/nope/design-versions/similarity", json={
            "reference_version_id": env["ref"], "candidate_version_id": env["cand"]})
        assert unknown.status_code == 404


def test_hermes_view_matches_route(env: dict[str, str]) -> None:
    _add_unit(env["ref_ws"], "Train", "PBR-1")
    _add_unit(env["cand_ws"], "Train", "PBR-1", tube_inner_diameter=0.2, liquid_velocity=0.5)
    now = datetime.now(UTC)
    call = StructuredToolCall(
        call_id=str(uuid4()), capability_id="jarvis.knowledge_read", grant_id="g", correlation_id="c",
        session_ref=AgentSessionRef(jarvis_thread_id="t", hermes_session_id="h", profile_id="isaac",
                                    workspace_id=env["project"], generation=1, upstream_revision="r"),
        arguments={"view": "version_similarity", "reference_version_id": env["ref"],
                   "candidate_version_id": env["cand"]},
        requested_at=now, deadline_at=now + timedelta(seconds=60))
    result, error = dispatch_knowledge_read_tool(call, env["project"], "default_err")
    assert error == "default_err" and result is not None
    with TestClient(app) as client:
        route = _post(client, env).json()
    assert result["view"] == "version_similarity"
    assert result["pairs"] == route["pairs"] and result["message"] == route["message"]
    bad = StructuredToolCall(**{**call.model_dump(), "arguments": {"view": "version_similarity"}})
    assert dispatch_knowledge_read_tool(bad, env["project"], "default_err") == (None, "invalid_arguments")
