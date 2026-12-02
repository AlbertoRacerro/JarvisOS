from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.engineering import fmea_regulations


@pytest.fixture
def fmea_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    data_root = tmp_path / "jarvis_data"
    data_root.mkdir()
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    initialize_database()
    with TestClient(app) as client:
        project_id = client.post("/workspaces", json={"name": "Test Project", "slug": "fmea-test"}).json()["id"]
        versions = client.get(f"/workspaces/{project_id}/design-versions").json()
        version_id = versions["active_version_id"]
        version = next(item for item in versions["versions"] if item["id"] == version_id)
        workspace_id = version["data_workspace_id"]
        now = datetime.now(UTC).isoformat()
        pump_id, pipe_id, general_id = (str(uuid4()) for _ in range(3))
        candidate_id = str(uuid4())
        with open_sqlite_connection() as connection:
            for component_id, name in (
                (pump_id, "Cooling Pump"),
                (pipe_id, "Feed Pipe"),
                (general_id, "Unusual Assembly"),
            ):
                connection.execute(
                    "INSERT INTO design_components (id, project_id, version_id, name, revision, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, 1, ?, ?)",
                    (component_id, project_id, version_id, name, now, now),
                )
            connection.execute(
                "INSERT INTO bluecad_candidates (id, workspace_id, brief_text, brief_digest, status, "
                "loop_config_json, created_at, updated_at) VALUES (?, ?, 'generic candidate', 'digest', "
                "'completed', '{}', ?, ?)",
                (candidate_id, workspace_id, now, now),
            )
            connection.execute(
                "INSERT INTO design_component_geometry (component_id, candidate_id, updated_at) VALUES (?, ?, ?)",
                (pump_id, candidate_id, now),
            )
            connection.commit()
        yield {
            "client": client,
            "project_id": project_id,
            "version_id": version_id,
            "workspace_id": workspace_id,
            "pump_id": pump_id,
            "pipe_id": pipe_id,
            "general_id": general_id,
            "candidate_id": candidate_id,
            "now": now,
        }


def _insert_requirement(env: dict[str, Any], requirement_id: str, statement: str, status: str = "active") -> None:
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO requirements (id, workspace_id, statement, rationale, notes, status, basis_kind, "
            "created_at, updated_at) VALUES (?, ?, ?, NULL, NULL, ?, 'standard_regulation', ?, ?)",
            (requirement_id, env["workspace_id"], statement, status, env["now"], env["now"]),
        )
        connection.commit()


def _insert_decision(
    env: dict[str, Any], decision_id: str, title: str, text: str, lifecycle: str
) -> None:
    with open_sqlite_connection() as connection:
        connection.execute(
            "INSERT INTO decisions (id, workspace_id, title, decision_text, status, basis_lifecycle_state, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, 'accepted', ?, ?, ?)",
            (decision_id, env["workspace_id"], title, text, lifecycle, env["now"], env["now"]),
        )
        connection.commit()


def _hermes_call(arguments: dict[str, Any], workspace_id: str) -> StructuredToolCall:
    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.knowledge_read",
        grant_id="grant-test",
        correlation_id="corr-fmea-405",
        session_ref=AgentSessionRef(
            jarvis_thread_id="thread-fmea",
            hermes_session_id="hermes-fmea",
            profile_id="isaac",
            workspace_id=workspace_id,
            generation=1,
            upstream_revision="test-revision",
        ),
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    )


def test_classification_and_component_fmea_endpoints(fmea_env: dict[str, Any]) -> None:
    env = fmea_env
    client = env["client"]
    assert fmea_regulations.classify_component_types("Cooling Pump") == ("pump",)
    assert fmea_regulations.classify_component_types("Line", "PipeSegment") == ("pipe",)
    assert fmea_regulations.classify_component_types("Unusual Assembly") == ("general",)

    url = (f"/workspaces/{env['project_id']}/design-versions/{env['version_id']}"
           f"/components/{env['pump_id']}/fmea")
    listed = client.get(
        f"/workspaces/{env['project_id']}/design-versions/{env['version_id']}/components"
    )
    assert listed.status_code == 200, listed.text
    assert {item["id"] for item in listed.json()} >= {env["pump_id"], env["pipe_id"], env["general_id"]}
    pump = client.get(url)
    assert pump.status_code == 200, pump.text
    assert pump.json()["detected_types"] == ["pump"]
    pump_modes = {row["mode"] for row in pump.json()["fmea_checklist"]}
    assert {"Cavitation", "Seal leak", "Dry-run"} <= pump_modes

    pipe = client.get(
        f"/workspaces/{env['project_id']}/design-versions/{env['version_id']}"
        f"/components/{env['pipe_id']}/fmea"
    )
    assert pipe.status_code == 200, pipe.text
    assert {"Corrosion or wall thinning", "Pressure-drop fouling", "Joint leak"} <= {
        row["mode"] for row in pipe.json()["fmea_checklist"]
    }

    general = client.get(
        f"/workspaces/{env['project_id']}/design-versions/{env['version_id']}"
        f"/components/{env['general_id']}/fmea"
    )
    assert general.status_code == 200, general.text
    assert general.json()["detected_types"] == ["general"]
    invalid = client.get(url, params={"component_type": "reactor_vessel"})
    assert invalid.status_code == 422
    missing_component = client.get(
        f"/workspaces/{env['project_id']}/design-versions/{env['version_id']}/components/missing/fmea"
    )
    assert missing_component.status_code == 404
    missing_version = client.get(
        f"/workspaces/{env['project_id']}/design-versions/missing/components/{env['pump_id']}/fmea"
    )
    assert missing_version.status_code == 404


def test_regulations_match_type_name_material_and_geometry_edge(
    fmea_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = fmea_env
    by_type, by_name, by_material, by_edge, retired = (str(uuid4()) for _ in range(5))
    for requirement_id, text, status in (
        (by_type, "Pump equipment must meet the pressure standard.", "active"),
        (by_name, "Cooling Pump installation rule.", "active"),
        (by_material, "Stainless steel equipment requirements.", "active"),
        (by_edge, "General inspection schedule.", "active"),
        (retired, "Pump requirements are retired.", "retired"),
    ):
        _insert_requirement(env, requirement_id, text, status)
    monkeypatch.setattr(
        fmea_regulations,
        "build_flowsheet_graph_from_connection",
        lambda _connection, _workspace: SimpleNamespace(edges=[
            SimpleNamespace(upstream_ref=f"requirement:{by_edge}",
                            downstream_ref=f"bluecad_candidate:{env['candidate_id']}")
        ]),
    )

    response = env["client"].get(
        f"/workspaces/{env['project_id']}/design-versions/{env['version_id']}"
        f"/components/{env['pump_id']}/fmea",
        params={"material": "stainless steel"},
    )
    assert response.status_code == 200, response.text
    rows = {item["requirement_id"]: item for item in response.json()["governing_regulations"]}
    assert set(rows) == {by_type, by_name, by_material, by_edge}
    assert rows[by_type]["match_reasons"] == ["component_type"]
    assert rows[by_name]["match_reasons"] == ["component_name", "component_type"]
    assert rows[by_material]["match_reasons"] == ["material_match"]
    assert rows[by_edge]["match_reasons"] == ["flowsheet_edge"]


def test_regulation_impact_by_requirement_and_rule_text_excludes_retired_decisions(
    fmea_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    env = fmea_env
    requirement_id = str(uuid4())
    _insert_requirement(env, requirement_id, "Pump pressure and stainless steel requirements.")
    active_id, retired_id, text_id = (str(uuid4()) for _ in range(3))
    _insert_decision(env, active_id, "Pump material decision", "Use stainless steel for the pump.", "active")
    _insert_decision(env, retired_id, "Retired pump decision", "Pump pressure rule withdrawn.", "retired")
    _insert_decision(env, text_id, "Pipe pressure decision", "Review pipe pressure limits.", "active")
    monkeypatch.setattr(
        fmea_regulations,
        "preview_change_impact_from_connection",
        lambda _connection, _workspace, _node: SimpleNamespace(
            affected_decisions=[f"decision:{active_id}", f"decision:{retired_id}"]
        ),
    )

    route = f"/workspaces/{env['project_id']}/design-versions/{env['version_id']}/regulation-impact"
    by_requirement = env["client"].post(route, json={"requirement_id": requirement_id})
    assert by_requirement.status_code == 200, by_requirement.text
    req_result = by_requirement.json()
    assert req_result["requirement_id"] == requirement_id
    assert req_result["matched_component_types"] == ["pump"]
    assert req_result["matched_materials"] == ["stainless steel"]
    assert {item["component_id"] for item in req_result["affected_components"]} == {env["pump_id"]}
    active_decisions = {item["decision_id"]: item for item in req_result["affected_decisions"]}
    assert set(active_decisions) == {active_id, text_id}
    assert "flowsheet_edge" in active_decisions[active_id]["match_reasons"]

    by_text = env["client"].post(route, json={"rule_text": "Pipe pressure drop standard"})
    assert by_text.status_code == 200, by_text.text
    text_result = by_text.json()
    assert text_result["matched_component_types"] == ["pipe"]
    assert {item["component_id"] for item in text_result["affected_components"]} == {env["pipe_id"]}
    assert {item["decision_id"] for item in text_result["affected_decisions"]} == {text_id}
    empty = env["client"].post(route, json={})
    assert empty.status_code == 422
    missing_version = env["client"].post(
        f"/workspaces/{env['project_id']}/design-versions/missing/regulation-impact",
        json={"rule_text": "pump"},
    )
    assert missing_version.status_code == 404
    missing_requirement = env["client"].post(route, json={"requirement_id": "missing"})
    assert missing_requirement.status_code == 404


def test_hermes_fmea_and_regulation_impact_views(fmea_env: dict[str, Any]) -> None:
    env = fmea_env
    call = _hermes_call({
        "view": "fmea_checklist",
        "version_id": env["version_id"],
        "node_ref": f"component:{env['pump_id']}",
    }, env["project_id"])
    result, error = dispatch_knowledge_read_tool(call, env["project_id"], "default_error")
    assert error == "default_error"
    assert result is not None
    assert result["view"] == "fmea_checklist"
    assert result["detected_types"] == ["pump"]

    impact_call = _hermes_call({
        "view": "regulation_impact",
        "version_id": env["version_id"],
        "query": "Pump pressure limit",
    }, env["project_id"])
    impact, impact_error = dispatch_knowledge_read_tool(impact_call, env["project_id"], "default_error")
    assert impact_error == "default_error"
    assert impact is not None
    assert impact["view"] == "regulation_impact"
    assert {row["component_id"] for row in impact["affected_components"]} == {env["pump_id"]}


def test_hermes_fmea_views_require_typed_node_refs(fmea_env: dict[str, Any]) -> None:
    env = fmea_env
    for args in (
        {"view": "fmea_checklist", "version_id": env["version_id"]},
        {"view": "fmea_checklist", "version_id": env["version_id"], "node_ref": f"requirement:{env['pump_id']}"},
        {"view": "regulation_impact", "version_id": env["version_id"]},
        {"view": "regulation_impact", "version_id": env["version_id"], "node_ref": "component:x"},
    ):
        result, error = dispatch_knowledge_read_tool(_hermes_call(args, env["project_id"]), env["project_id"], "default_error")
        assert result is None
        assert error == "invalid_arguments"
