"""Offline tests for Spec 483 (ECON-UI-1): active version resolution, assistant undo, Hermes tools, and routing."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.main import create_app
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants, _turn_tools
from app.modules.economics.service import resolve_economics_workspace_id
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef


@pytest.fixture
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data-root"))
    monkeypatch.delenv("JARVISOS_PACK_PATH", raising=False)
    initialize_storage()
    app = create_app()
    with TestClient(app) as client:
        yield client


def _make_economics_call(
    *,
    capability_id: str,
    grant_id: str,
    workspace_id: str,
    thread_id: str,
    arguments: dict[str, object],
) -> StructuredToolCall:
    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id="call-econ-483",
        grant_id=grant_id,
        capability_id=capability_id,
        correlation_id="corr-483",
        session_ref=AgentSessionRef(
            jarvis_thread_id=thread_id,
            hermes_session_id="hermes-483",
            profile_id="isaac",
            workspace_id=workspace_id,
            generation=1,
            upstream_revision="test",
        ),
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(minutes=10),
    )


def test_resolve_economics_workspace_id_handles_direct_version_and_project(
    isolated_client: TestClient,
) -> None:
    ws_resp = isolated_client.post("/workspaces", json={"name": "Econ Versions", "slug": "econ-versions"})
    assert ws_resp.status_code == 201
    project_id = ws_resp.json()["id"]

    versions0 = isolated_client.get(f"/workspaces/{project_id}/design-versions").json()
    v1_id = versions0["active_version_id"]
    v1_data_ws = versions0["versions"][0]["data_workspace_id"]

    fork_resp = isolated_client.post(
        f"/workspaces/{project_id}/design-versions",
        json={"label": "V2", "expected_active_version_id": v1_id, "mode": "empty"},
    )
    assert fork_resp.status_code == 201
    versions1 = fork_resp.json()
    v2_id = next(v["id"] for v in versions1["versions"] if v["id"] != v1_id)
    act_resp = isolated_client.post(
        f"/workspaces/{project_id}/design-versions/activate",
        json={"version_id": v2_id, "expected_active_version_id": v1_id},
    )
    assert act_resp.status_code == 200
    versions2 = act_resp.json()
    v2_data_ws = next(v["data_workspace_id"] for v in versions2["versions"] if v["id"] == v2_id)
    assert v2_data_ws != project_id

    standalone_resp = isolated_client.post("/workspaces", json={"name": "Standalone", "slug": "standalone-econ"})
    assert standalone_resp.status_code == 201
    standalone_id = standalone_resp.json()["id"]

    with open_sqlite_connection(read_only=True) as conn:
        assert resolve_economics_workspace_id(conn, v2_data_ws) == v2_data_ws
        assert resolve_economics_workspace_id(conn, project_id) == v2_data_ws
        assert resolve_economics_workspace_id(conn, standalone_id) == standalone_id
        assert resolve_economics_workspace_id(conn, "unknown-ws") == "unknown-ws"
    # Verify inactive distinct version data_workspace_id still resolves to itself
    v3_created = isolated_client.post(
        f"/workspaces/{project_id}/design-versions",
        json={"label": "V3", "expected_active_version_id": v2_id, "mode": "empty"},
    ).json()
    v3_id = next(v["id"] for v in v3_created["versions"] if v["id"] not in {v1_id, v2_id})
    v3_act = isolated_client.post(
        f"/workspaces/{project_id}/design-versions/activate",
        json={"version_id": v3_id, "expected_active_version_id": v2_id},
    ).json()
    v3_data_ws = next(v["data_workspace_id"] for v in v3_act["versions"] if v["id"] == v3_id)
    with open_sqlite_connection(read_only=True) as conn:
        assert v1_data_ws == project_id
        assert resolve_economics_workspace_id(conn, v2_data_ws) == v2_data_ws
        assert resolve_economics_workspace_id(conn, project_id) == v3_data_ws


def test_assistant_write_provenance_undo_and_user_put_clears_undo(
    isolated_client: TestClient,
) -> None:
    ws_resp = isolated_client.post("/workspaces", json={"name": "Undo Plant", "slug": "undo-plant"})
    assert ws_resp.status_code == 201
    project_id = ws_resp.json()["id"]

    worker = SimpleNamespace(live_grants={})
    brief = SurfaceBrief(
        surface="none", route_id="none", workspace_id=project_id,
        summary="none", text="none", digest="sha256:" + "0" * 64,
    )
    _install_surface_grants(worker, project_id, "thread-undo", SurfaceRef(route_id="none"), brief,
                            question="check costs and CAPEX")
    act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.economics_act")

    # 1. Assistant write starting from empty (no model.json) -> undo deletes model.json
    res1 = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-undo",
            arguments={
                "op": "upsert_capex_item",
                "item": {"id": "p1", "name": "Pump A", "unit_cost": 12000.0},
            },
        ),
        live_grants=worker.live_grants,
    )
    assert res1.status == "succeeded", res1
    assert res1.result is not None
    token1 = res1.result["undo_token"]
    assert res1.result["written_by"] == "assistant"
    assert isinstance(token1, str) and len(token1) == 32

    get1 = isolated_client.get(f"/workspaces/{project_id}/economics")
    assert get1.status_code == 200
    assert get1.json()["written_by"] == "assistant"
    assert get1.json()["undo_token"] == token1
    assert len(get1.json()["model"]["capex_items"]) == 1

    # Wrong token returns 404
    assert isolated_client.post(f"/workspaces/{project_id}/economics/undo/wrong-token").status_code == 404

    # Valid undo restores empty model
    undo1 = isolated_client.post(f"/workspaces/{project_id}/economics/undo/{token1}")
    assert undo1.status_code == 200
    assert undo1.json()["written_by"] == "user"
    assert undo1.json()["undo_token"] is None
    assert undo1.json()["model"]["capex_items"] == []
    assert undo1.json()["updated_at"] is None
    assert not build_paths().economics_model_file(project_id).exists()

    # Reused token returns 404
    assert isolated_client.post(f"/workspaces/{project_id}/economics/undo/{token1}").status_code == 404

    # 2. User PUT creates baseline -> assistant writes -> undo restores exact prior user payload
    put_res = isolated_client.put(
        f"/workspaces/{project_id}/economics",
        json={
            "capex_items": [{"id": "tk1", "name": "Tank T-1", "unit_cost": 8000.0}],
            "opex_items": [],
        },
    )
    assert put_res.status_code == 200
    assert put_res.json()["written_by"] == "user"

    res2 = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-undo",
            arguments={
                "op": "set_assumptions",
                "assumptions": {"currency": "USD", "contingency_pct": 25.0},
            },
        ),
        live_grants=worker.live_grants,
    )
    assert res2.status == "succeeded"
    token2 = res2.result["undo_token"]
    assert isolated_client.get(f"/workspaces/{project_id}/economics").json()["model"]["assumptions"]["currency"] == "USD"

    undo2 = isolated_client.post(f"/workspaces/{project_id}/economics/undo/{token2}")
    assert undo2.status_code == 200
    assert undo2.json()["written_by"] == "user"
    assert undo2.json()["undo_token"] is None
    assert undo2.json()["model"]["assumptions"]["currency"] == "EUR"
    assert undo2.json()["model"]["capex_items"][0]["id"] == "tk1"

    # 3. User PUT clears any pending assistant undo snapshot
    res3 = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-undo",
            arguments={"op": "set_assumptions", "assumptions": {"currency": "GBP"}},
        ),
        live_grants=worker.live_grants,
    )
    assert res3.status == "succeeded"
    token3 = res3.result["undo_token"]
    assert isolated_client.put(
        f"/workspaces/{project_id}/economics",
        json={"capex_items": [{"id": "tk1", "name": "Tank T-1", "unit_cost": 9000.0}], "opex_items": []},
    ).status_code == 200
    assert isolated_client.get(f"/workspaces/{project_id}/economics").json()["written_by"] == "user"
    assert isolated_client.get(f"/workspaces/{project_id}/economics").json()["undo_token"] is None
    assert isolated_client.post(f"/workspaces/{project_id}/economics/undo/{token3}").status_code == 404

    # 4. Legacy model.json without written_by defaults cleanly to "user"
    model_path = build_paths().economics_model_file(project_id)
    legacy = json.loads(model_path.read_text(encoding="utf-8"))
    legacy.pop("written_by", None)
    model_path.write_text(json.dumps(legacy), encoding="utf-8")
    get_legacy = isolated_client.get(f"/workspaces/{project_id}/economics")
    assert get_legacy.status_code == 200
    assert get_legacy.json()["written_by"] == "user"
    assert get_legacy.json()["undo_token"] is None

    # Audit events logged
    with open_sqlite_connection(read_only=True) as conn:
        undone_rows = conn.execute(
            "SELECT actor FROM events WHERE workspace_id = ? AND event_type = 'EconomicsModelUndone'",
            (project_id,),
        ).fetchall()
        assistant_rows = conn.execute(
            "SELECT actor FROM events WHERE workspace_id = ? AND event_type = 'EconomicsModelUpdated' AND actor = 'assistant'",
            (project_id,),
        ).fetchall()
        assert len(undone_rows) == 2
        assert len(assistant_rows) == 3


def test_hermes_economics_read_and_act_all_ops_against_active_version(
    isolated_client: TestClient,
) -> None:
    ws_resp = isolated_client.post("/workspaces", json={"name": "Hermes Econ", "slug": "hermes-econ"})
    assert ws_resp.status_code == 201
    project_id = ws_resp.json()["id"]

    versions0 = isolated_client.get(f"/workspaces/{project_id}/design-versions").json()
    v1_id = versions0["active_version_id"]
    v2_created = isolated_client.post(
        f"/workspaces/{project_id}/design-versions",
        json={"label": "V2", "expected_active_version_id": v1_id, "mode": "empty"},
    ).json()
    v2_id = next(item["id"] for item in v2_created["versions"] if item["id"] != v1_id)
    v2 = isolated_client.post(
        f"/workspaces/{project_id}/design-versions/activate",
        json={"version_id": v2_id, "expected_active_version_id": v1_id},
    ).json()
    v2_data_ws = next(item["data_workspace_id"] for item in v2["versions"] if item["id"] == v2_id)

    comp = isolated_client.post(
        f"/workspaces/{project_id}/design-versions/{v2_id}/components",
        json={"name": "Reactor Unit R-1", "parent_id": None, "expected_active_version_id": v2_id},
    )
    assert comp.status_code == 201
    comp_id = comp.json()["id"]

    worker = SimpleNamespace(live_grants={})
    brief = SurfaceBrief(
        surface="none", route_id="none", workspace_id=project_id,
        summary="none", text="none", digest="sha256:" + "0" * 64,
    )
    _install_surface_grants(worker, project_id, "thread-ops", SurfaceRef(route_id="none"), brief,
                            question="check costs and CAPEX")
    read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.economics_read")
    act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.economics_act")

    # Read resolves active version (v2_data_ws) and includes Design components
    read_res = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_read",
            grant_id=read_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-ops",
            arguments={"include_components": True},
        ),
        live_grants=worker.live_grants,
    )
    assert read_res.status == "succeeded"
    assert read_res.result["workspace_id"] == v2_data_ws
    assert read_res.result["design_components"] == [{"id": comp_id, "name": "Reactor Unit R-1"}]

    # evaluate dry-run does not mutate
    eval_res = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-ops",
            arguments={
                "op": "evaluate",
                "model": {
                    "capex_items": [{"id": "c1", "name": "Reactor Unit R-1", "unit_cost": 50000.0, "component_id": comp_id}],
                    "opex_items": [],
                },
            },
        ),
        live_grants=worker.live_grants,
    )
    assert eval_res.status == "succeeded"
    assert eval_res.result["dry_run"] is True
    assert eval_res.result["workspace_id"] == v2_data_ws
    assert eval_res.result["evaluation"]["is_complete"] is True
    assert isolated_client.get(f"/workspaces/{v2_data_ws}/economics").json()["updated_at"] is None

    # set_assumptions -> upsert_capex_item -> upsert_opex_item -> remove_opex_item -> remove_capex_item -> replace_model
    for args in (
        {"op": "set_assumptions", "assumptions": {"contingency_pct": 10.0, "periodic_maintenance_pct": 2.0}},
        {"op": "upsert_capex_item", "item": {"id": "c1", "name": "Reactor Unit R-1", "unit_cost": 40000.0, "component_id": comp_id}},
        {"op": "upsert_opex_item", "item": {"id": "o1", "name": "Electricity", "subcategory": "utilities_energy", "unit_rate": 0.2, "annual_usage": 10000.0, "unit_label": "kWh"}},
    ):
        r = dispatch_tool(
            _make_economics_call(
                capability_id="jarvis.economics_act",
                grant_id=act_grant.grant_id,
                workspace_id=project_id,
                thread_id="thread-ops",
                arguments=args,
            ),
            live_grants=worker.live_grants,
        )
        assert r.status == "succeeded", (args, r)
        assert r.result["workspace_id"] == v2_data_ws
        assert r.result["written_by"] == "assistant"

    # Update existing CAPEX item by id
    upd = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-ops",
            arguments={"op": "upsert_capex_item", "item": {"id": "c1", "name": "Reactor Unit R-1", "unit_cost": 45000.0, "component_id": comp_id}},
        ),
        live_grants=worker.live_grants,
    )
    assert upd.status == "succeeded"
    assert len(upd.result["model"]["capex_items"]) == 1
    assert upd.result["model"]["capex_items"][0]["unit_cost"] == 45000.0

    # Remove OPEX and CAPEX items
    rem_o = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-ops",
            arguments={"op": "remove_opex_item", "item_id": "o1"},
        ),
        live_grants=worker.live_grants,
    )
    assert rem_o.status == "succeeded"
    assert rem_o.result["model"]["opex_items"] == []

    rem_c = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-ops",
            arguments={"op": "remove_capex_item", "item_id": "c1"},
        ),
        live_grants=worker.live_grants,
    )
    assert rem_c.status == "succeeded"
    assert rem_c.result["model"]["capex_items"] == []

    # Removing missing item is refused cleanly
    missing = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-ops",
            arguments={"op": "remove_capex_item", "item_id": "missing"},
        ),
        live_grants=worker.live_grants,
    )
    assert missing.status == "refused"
    assert missing.error_code == "not_found"

    # replace_model replaces entire model
    rep = dispatch_tool(
        _make_economics_call(
            capability_id="jarvis.economics_act",
            grant_id=act_grant.grant_id,
            workspace_id=project_id,
            thread_id="thread-ops",
            arguments={
                "op": "replace_model",
                "model": {
                    "assumptions": {"currency": "USD", "contingency_pct": 0.0, "periodic_maintenance_pct": 0.0},
                    "capex_items": [{"id": "c2", "name": "Reactor Unit R-1", "unit_cost": 30000.0, "component_id": comp_id}],
                    "opex_items": [{"id": "o2", "name": "Labor", "subcategory": "labor", "annual_cost": 6000.0}],
                },
            },
        ),
        live_grants=worker.live_grants,
    )
    assert rep.status == "succeeded"
    assert rep.result["evaluation"]["is_complete"] is True
    assert rep.result["evaluation"]["total_annualized_cost"] == 9000.0
    assert isolated_client.get(f"/workspaces/{v1_id}/economics").json()["updated_at"] is None


def test_surface_grants_and_turn_tools_economics_precedence() -> None:
    worker = SimpleNamespace(live_grants={})
    for surface in ("none", "process", "bluecad", "studio", "versions"):
        worker.live_grants.clear()
        brief = SurfaceBrief(
            surface=surface,
            route_id="none" if surface == "none" else f"design-{surface}",
            workspace_id="ws-1",
            base_revision="rev-1",
            draft_id="d-1" if surface in {"process", "studio"} else None,
            candidate_id="cand-1" if surface == "bluecad" else None,
            summary="s",
            text="t",
            digest="sha256:" + "0" * 64,
        )
        _install_surface_grants(worker, "ws-1", "t-1", SurfaceRef(route_id=brief.route_id), brief,
                                question="check costs and CAPEX")
        caps = {g.capability_id for g in worker.live_grants.values()}
        assert {"jarvis.calc_run", "jarvis.economics_read", "jarvis.economics_act"} <= caps

        if surface == "none":
            worker.live_grants.clear()
            _install_surface_grants(worker, "ws-1", "t-1", SurfaceRef(route_id=brief.route_id), brief, question="")
            assert {g.capability_id for g in worker.live_grants.values()} == {
                "jarvis.calc_run",
                "jarvis.bluecad_draft",
                "jarvis.freecad_params_read",
                "jarvis.freecad_params_act",
                "jarvis.materials_read",
                "jarvis.materials_act",
                "jarvis.records_read",
                "jarvis.records_act",
            }

        for prompt in (
            "What is the CAPEX and OPEX?",
            "Read the saved project cost record",
            "Retrieve workspace budget hotspots",
            "Quali sono i costi e l'ammortamento del progetto, anche rispetto a brevetti e codice?",
        ):
            tools = _turn_tools(surface, prompt)
            assert len(tools) <= 7
            assert "mcp__jarvis__jarvis_economics_read" in tools
            assert "mcp__jarvis__jarvis_economics_act" in tools
