"""Spec 410 — KPI-PREFERENCES-MEMORY-1: saved KPI preferences, revision history, Pareto integration, chat path."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database, open_sqlite_connection
from app.core.schema import CURRENT_SCHEMA_MIGRATION_ID
from app.main import app
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.agents.hermes.supervisor import UPSTREAM_REVISION, HermesSupervisor, dispatch_tool
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    StructuredToolCall,
)
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.ai.thread_service import (
    _install_surface_grants,
    _turn_tools,
    create_thread,
    submit_interaction,
)
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest, SurfaceRef
from app.modules.workspace_actions.service import (
    ActionError,
    apply,
    find_local_duplicate,
    submit,
    surface_brief,
    undo,
)
from app.modules.workspaces import kpi_preferences


def _insert_result(workspace_id: str, name: str, value: str, unit: str) -> None:
    now = datetime.now(UTC).isoformat()
    run_id, batch_id = str(uuid4()), str(uuid4())
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO simulation_runs (id, workspace_id, run_label, status, created_at) "
            "VALUES (?, ?, 'Run', 'completed', ?)",
            (run_id, workspace_id, now),
        )
        conn.execute(
            "INSERT INTO simulation_result_batches (id, workspace_id, run_id, source_payload_digest, "
            "extractor_version, created_at) VALUES (?, ?, ?, 'dig', 'ext', ?)",
            (batch_id, workspace_id, run_id, now),
        )
        conn.execute(
            "INSERT INTO simulation_result_values (id, batch_id, output_name, source_payload_digest, "
            "extractor_id, extractor_version, quantity, value_text, unit, conditions_json, status, "
            "created_at) VALUES (?, ?, ?, 'dig', 'ext', '1', 'q', ?, ?, '{}', 'passed', ?)",
            (str(uuid4()), batch_id, name, value, unit, now),
        )
        conn.commit()


@pytest.fixture
def env():
    initialize_database()
    ensure_ai_settings()
    with TestClient(app) as client:
        project = client.post("/workspaces", json={"name": "Reactor Design", "slug": "reactor-design"}).json()["id"]
        path = f"/workspaces/{project}/design-versions"
        active = project
        versions = client.get(path).json()["versions"]
        for label in ("Variant B", "Variant C"):
            created = client.post(path, json={"label": label, "expected_active_version_id": active, "mode": "empty"})
            assert created.status_code == 201, created.text
            versions = created.json()["versions"]
        by_label = {v["label"]: v for v in versions}
        rows = {"A": versions[0], "B": by_label["Variant B"], "C": by_label["Variant C"]}
        data = {"A": (10, 9), "B": (12, 7), "C": (8, 5)}
        for key, (cost, yld) in data.items():
            ws = rows[key]["data_workspace_id"]
            _insert_result(ws, "Cost Index", str(cost), "EUR")
            _insert_result(ws, "Yield", str(yld), "g")
        yield {
            "client": client,
            "project": project,
            "rows": rows,
            "prefs_url": f"{path}/kpi-preferences",
            "restore_url": f"{path}/kpi-preferences/restore",
            "pareto_url": f"{path}/pareto",
        }


OBJ_1 = [{"kpi": "cost index", "sense": "minimize", "weight": 1}]
OBJ_2 = [
    {"kpi": "cost index", "sense": "minimize", "weight": 2},
    {"kpi": "yield", "sense": "maximize", "weight": 1},
]


def _knowledge_call(arguments: dict[str, Any], workspace_id: str) -> StructuredToolCall:
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="t-410",
        hermes_session_id="h-410",
        profile_id="isaac",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision="r",
    )
    return StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.knowledge_read",
        grant_id="g-read",
        correlation_id="c-410",
        session_ref=session,
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    )


# ---- criterion 1 & 2: revision history, no-op deduplication, restore, version workspace resolution ----


def test_criterion_1_and_2_save_noop_history_and_restore(env) -> None:
    client = env["client"]
    project = env["project"]

    initial = client.get(env["prefs_url"])
    assert initial.status_code == 200, initial.text
    assert initial.json() == {"project_id": project, "current": None, "history": []}
    assert kpi_preferences.current(project) is None

    # Save revision 1
    r1 = client.put(env["prefs_url"], json={"objectives": OBJ_1, "note": "Cost focus"})
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1["current"]["revision"] == 1
    assert b1["current"]["origin"] == "user"
    assert b1["current"]["note"] == "Cost focus"
    assert b1["current"]["change_summary"] == "added cost index (minimise)"

    # Save different set -> revision 2
    r2 = client.put(env["prefs_url"], json={"objectives": OBJ_2})
    assert r2.status_code == 200, r2.text
    b2 = r2.json()
    assert b2["current"]["revision"] == 2
    assert b2["current"]["change_summary"] == "weight of cost index 1 → 2; added yield (maximise)"
    assert [item["revision"] for item in b2["history"]] == [2, 1]

    # Save identical set again -> no-op, returns revision 2 without creating revision 3
    r_same = client.put(
        env["prefs_url"],
        json={
            "objectives": [
                {"kpi": "cost index", "sense": "minimize", "weight": 2.0},
                {"kpi": "yield", "sense": "maximize", "weight": 1.0},
            ]
        },
    )
    assert r_same.status_code == 200
    assert r_same.json()["current"]["revision"] == 2
    assert len(r_same.json()["history"]) == 2

    # Criterion 2: Restore revision 1 -> creates revision 3 equal to revision 1
    r3 = client.post(env["restore_url"], json={"revision": 1})
    assert r3.status_code == 200, r3.text
    b3 = r3.json()
    assert b3["current"]["revision"] == 3
    assert b3["current"]["restored_from_revision"] == 1
    assert b3["current"]["objectives"] == b1["current"]["objectives"]
    assert b3["current"]["digest"] == b1["current"]["digest"]
    assert [item["revision"] for item in b3["history"]] == [3, 2, 1]

    # Version's data_workspace_id resolves to the parent Design project
    variant_ws = env["rows"]["B"]["data_workspace_id"]
    assert variant_ws != project
    via_variant = client.get(f"/workspaces/{variant_ws}/design-versions/kpi-preferences")
    assert via_variant.status_code == 200
    assert via_variant.json()["project_id"] == project
    assert via_variant.json()["current"]["revision"] == 3

    # Unknown project or unknown revision -> 404
    assert client.get("/workspaces/missing-project/design-versions/kpi-preferences").status_code == 404
    assert client.post(env["restore_url"], json={"revision": 99}).status_code == 404

    # History respects max 50 cap
    assert len(kpi_preferences.history(project, limit=2)) == 2


# ---- criterion 3: invalid sets are 422 and create no row ----


@pytest.mark.parametrize(
    "payload",
    [
        {"objectives": []},
        {"objectives": [{"kpi": f"k{i}", "sense": "minimize", "weight": 1} for i in range(9)]},
        {"objectives": [{"kpi": "cost index", "sense": "best", "weight": 1}]},
        {"objectives": [{"kpi": "cost index", "sense": "minimize", "weight": -1}]},
        {"objectives": [{"kpi": "cost index", "sense": "minimize", "weight": 0}]},
        {
            "objectives": [
                {"kpi": "cost index", "sense": "minimize", "weight": 1},
                {"kpi": "cost index", "sense": "maximize", "weight": 2},
            ]
        },
        {"objectives": OBJ_1, "note": "x" * 201},
        {"objectives": OBJ_1, "note": "api_key=sk-test-secret-1234abcd5678efgh"},
        {"objectives": OBJ_1, "note": "from /home/alice/secret.txt"},
    ],
)
def test_criterion_3_invalid_sets_return_422_and_write_nothing(env, payload: dict[str, Any]) -> None:
    client = env["client"]
    resp = client.put(env["prefs_url"], json=payload)
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    assert detail
    with open_sqlite_connection() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM design_kpi_preferences WHERE project_id = ?", (env["project"],)
        ).fetchone()[0]
    assert count == 0


# ---- criterion 4: Pareto uses stored set when objectives are absent/empty ----


def test_criterion_4_pareto_uses_stored_preferences_or_refuses(env) -> None:
    client = env["client"]

    # Neither stored nor request objectives -> 422 naming missing preferences
    missing = client.post(env["pareto_url"], json={"version_ids": None})
    assert missing.status_code == 422
    assert missing.json()["detail"]["code"] == "no_objectives"
    assert "preferences" in missing.json()["detail"]["reason"].lower()

    # Save revision 1
    saved = client.put(env["prefs_url"], json={"objectives": OBJ_2})
    assert saved.status_code == 200

    # Explicit objectives -> weights_source.kind == "request"
    explicit = client.post(env["pareto_url"], json={"version_ids": None, "objectives": OBJ_2})
    assert explicit.status_code == 200, explicit.text
    exp_body = explicit.json()
    assert exp_body["weights_source"] == {"kind": "request"}
    assert "Best by the weights in this request:" in exp_body["message"]

    # Absent objectives -> weights_source == {"kind": "stored", "revision": 1} and same front/ranking
    stored_omitted = client.post(env["pareto_url"], json={"version_ids": None})
    assert stored_omitted.status_code == 200, stored_omitted.text
    st_body = stored_omitted.json()
    assert st_body["weights_source"] == {"kind": "stored", "revision": 1}
    assert "Best by your saved weights (rev 1):" in st_body["message"]
    for key in ("front", "ranking", "objectives", "units", "incomplete", "available_kpis"):
        assert st_body[key] == exp_body[key]

    # Empty objectives list also uses stored preferences
    stored_empty = client.post(env["pareto_url"], json={"objectives": []})
    assert stored_empty.status_code == 200
    assert stored_empty.json() == st_body

    # Stored KPI absent from every version is reported as missing (refused too_few_comparable_versions)
    client.put(env["prefs_url"], json={"objectives": [{"kpi": "nonexistent_kpi", "sense": "maximize", "weight": 1}]})
    absent = client.post(env["pareto_url"], json={})
    assert absent.status_code == 422
    assert absent.json()["detail"]["code"] == "too_few_comparable_versions"


# ---- criterion 5: workspace-action surface `versions` (local immediate + undo, stale, relay confirm, Hermes) ----


def test_criterion_5_versions_workspace_action_and_hermes_tools(env) -> None:
    project = env["project"]

    thread = create_thread(AIThreadCreate(workspace_id=project, title="KPI chat"))
    turn1 = submit_interaction(
        workspace_id=project,
        thread_id=thread.id,
        payload=AIThreadSubmit(request_id="req-kpi-1", prompt="Compare versions"),
    ).interaction
    turn2 = submit_interaction(
        workspace_id=project,
        thread_id=thread.id,
        payload=AIThreadSubmit(request_id="req-kpi-2", prompt="Update KPI weights"),
    ).interaction
    turn3 = submit_interaction(
        workspace_id=project,
        thread_id=thread.id,
        payload=AIThreadSubmit(request_id="req-kpi-3", prompt="Update again"),
    ).interaction

    # Initial brief: base_revision is "none"
    brief0 = surface_brief(project, SurfaceRef(route_id="design-versions"))
    assert brief0.surface == "versions"
    assert brief0.base_revision == "none"
    assert "cost index" in brief0.text
    assert surface_brief(project, SurfaceRef(route_id="home")).surface == "none"

    # Seed revision 1 via user save
    rev1 = kpi_preferences.save(project, OBJ_1, origin="user", note="Initial")
    assert rev1.revision == 1
    brief1 = surface_brief(project, SurfaceRef(route_id="design-versions"))
    assert brief1.base_revision == "1"

    # Local immediate action with matching base_revision -> rev 2, origin="chat", action_id linked, undo available
    req_local = ActionRequest.model_validate(
        {
            "surface": "versions",
            "base_revision": "1",
            "actions": [{"op": "set_kpi_preferences", "objectives": OBJ_2, "note": "Also track yield"}],
        }
    )
    origin_local = ActionOrigin(kind="local", thread_id=thread.id, interaction_id=turn1.id)
    applied = submit(project, req_local, origin_local)
    assert applied.state == "applied", applied.reason
    assert applied.tier == "immediate"
    assert applied.undo_available is True
    assert applied.result_revision == "2"
    assert applied.summary == "Pesi KPI aggiornati (rev 2): weight of cost index 1 → 2; added yield (maximise)"

    curr2 = kpi_preferences.current(project)
    assert curr2 is not None and curr2.revision == 2
    assert curr2.origin == "chat" and curr2.action_id == applied.action_id

    # Duplicate call in same local turn deduplicates without creating a revision
    dup = find_local_duplicate(project, turn1.id, req_local)
    assert dup is not None and dup.action_id == applied.action_id
    assert submit(project, req_local, origin_local).action_id == applied.action_id
    assert kpi_preferences.current(project).revision == 2

    # Undo appends revision 3 equal to revision 1
    undone = undo(project, applied.action_id)
    assert undone.state == "undone"
    assert undone.undo_available is False
    curr3 = kpi_preferences.current(project)
    assert curr3 is not None and curr3.revision == 3
    assert curr3.restored_from_revision == 1
    assert curr3.objectives == rev1.objectives

    # Stale base_revision is refused without writing
    stale_req = ActionRequest.model_validate(
        {
            "surface": "versions",
            "base_revision": "1",
            "actions": [{"op": "set_kpi_preferences", "objectives": OBJ_2}],
        }
    )
    stale_out = submit(project, stale_req, ActionOrigin(kind="local", thread_id=thread.id, interaction_id=turn2.id))
    assert stale_out.state == "stale"
    assert kpi_preferences.current(project).revision == 3

    # Apply rev 4 via local chat, then advance manually to rev 5, then undo on rev 4 must fail as stale
    req4 = ActionRequest.model_validate(
        {
            "surface": "versions",
            "base_revision": "3",
            "actions": [{"op": "set_kpi_preferences", "objectives": OBJ_2}],
        }
    )
    out4 = submit(project, req4, ActionOrigin(kind="local", thread_id=thread.id, interaction_id=turn2.id))
    assert out4.state == "applied" and out4.result_revision == "4"
    kpi_preferences.save(project, [{"kpi": "yield", "sense": "maximize", "weight": 3}], origin="user")
    assert kpi_preferences.current(project).revision == 5
    with pytest.raises(ActionError) as exc_info:
        undo(project, out4.action_id)
    assert exc_info.value.code == "stale"
    assert kpi_preferences.current(project).revision == 5

    # Relay origin -> confirm tier proposal, writes nothing until Apply
    relay_req = ActionRequest.model_validate(
        {
            "surface": "versions",
            "base_revision": "5",
            "actions": [{"op": "set_kpi_preferences", "objectives": OBJ_1, "note": "Relay proposal"}],
        }
    )
    relay_prop = submit(
        project,
        relay_req,
        ActionOrigin(kind="relay", thread_id=thread.id, relay_run_id="relay-kpi-1", model="claude"),
    )
    assert relay_prop.state == "proposed" and relay_prop.tier == "confirm"
    assert kpi_preferences.current(project).revision == 5
    relay_applied = apply(project, relay_prop.action_id)
    assert relay_applied.state == "applied" and relay_applied.result_revision == "6"
    assert kpi_preferences.current(project).revision == 6

    # Secret-like note is refused and not persisted
    secret_req = ActionRequest.model_validate(
        {
            "surface": "versions",
            "base_revision": "6",
            "actions": [
                {"op": "set_kpi_preferences", "objectives": OBJ_2, "note": "token=sk-test-secret-1234abcd5678efgh"}
            ],
        }
    )
    secret_out = submit(project, secret_req, ActionOrigin(kind="local", thread_id=thread.id, interaction_id=turn3.id))
    assert secret_out.state == "refused" and secret_out.reason_code == "secret_detected"
    assert kpi_preferences.current(project).revision == 6

    # Hermes grants and tool dispatch on versions surface only
    assert "mcp__jarvis__jarvis_versions_read" in _turn_tools("versions")
    assert "mcp__jarvis__jarvis_versions_act" in _turn_tools("versions")
    assert "mcp__jarvis__jarvis_versions_act" not in _turn_tools("process")

    worker = HermesSupervisor(python="python3", network_isolation=False)
    brief6 = surface_brief(project, SurfaceRef(route_id="design-versions"))
    grant_text = _install_surface_grants(
        worker, project, thread.id, SurfaceRef(route_id="design-versions"), brief6
    )
    assert "jarvis_versions_read" in grant_text and "jarvis_versions_act" in grant_text
    versions_read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.versions_read")
    versions_act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.versions_act")

    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id=thread.id,
        hermes_session_id="hermes-410",
        profile_id="isaac",
        workspace_id=project,
        generation=1,
        upstream_revision=UPSTREAM_REVISION,
    )
    read_res = dispatch_tool(
        StructuredToolCall(
            call_id="call-read",
            capability_id="jarvis.versions_read",
            grant_id=versions_read_grant.grant_id,
            correlation_id="corr-read",
            session_ref=session,
            arguments={},
            requested_at=now,
            deadline_at=now + timedelta(seconds=60),
        ),
        live_grants=worker.live_grants,
        interaction_id=turn3.id,
    )
    assert read_res.status == "succeeded", read_res
    assert read_res.result["surface"] == "versions"
    assert read_res.result["base_revision"] == "6"

    act_res = dispatch_tool(
        StructuredToolCall(
            call_id="call-act",
            capability_id="jarvis.versions_act",
            grant_id=versions_act_grant.grant_id,
            correlation_id="corr-act",
            session_ref=session,
            arguments={"base_revision": "6", "actions": [{"op": "set_kpi_preferences", "objectives": OBJ_2}]},
            requested_at=now,
            deadline_at=now + timedelta(seconds=60),
        ),
        live_grants=worker.live_grants,
        interaction_id=turn3.id,
    )
    assert act_res.status == "succeeded", act_res
    assert act_res.result["applied"] is True
    assert act_res.result["result_revision"] == "7"
    assert kpi_preferences.current(project).revision == 7


# ---- criterion 6 & 7: Hermes knowledge_read views + migration id ----


def test_criterion_6_and_7_hermes_knowledge_read_and_migration(env) -> None:
    client = env["client"]
    project = env["project"]

    assert CURRENT_SCHEMA_MIGRATION_ID == "0041_design_kpi_preferences"
    with open_sqlite_connection() as conn:
        recorded = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE migration_id = ?", (CURRENT_SCHEMA_MIGRATION_ID,)
        ).fetchone()
    assert recorded is not None

    # Create 12 revisions to verify default limit 10
    for weight in range(1, 13):
        client.put(
            env["prefs_url"],
            json={"objectives": [{"kpi": "cost index", "sense": "minimize", "weight": weight}, OBJ_2[1]]},
        )
    route_prefs = client.get(env["prefs_url"]).json()

    prefs_view, err = dispatch_knowledge_read_tool(
        _knowledge_call({"view": "kpi_preferences", "workspace_id": project}, project),
        project,
        "tool_error",
    )
    assert prefs_view is not None, err
    assert prefs_view["view"] == "kpi_preferences"
    assert prefs_view["current"] == route_prefs["current"]
    assert len(prefs_view["history"]) == 10
    assert prefs_view["history"][0]["revision"] == 12

    route_pareto = client.post(env["pareto_url"], json={}).json()
    pareto_view, err = dispatch_knowledge_read_tool(
        _knowledge_call({"view": "version_pareto", "workspace_id": project}, project),
        project,
        "tool_error",
    )
    assert pareto_view is not None, err
    assert pareto_view["view"] == "version_pareto"
    for key in ("front", "ranking", "weights_source", "message", "incomplete", "available_kpis"):
        assert pareto_view[key] == route_pareto[key]
