"""Spec 491 Slice 2: Ordinary-turn Hermes tools jarvis_generic_cfd_read and jarvis_generic_cfd_act."""

from __future__ import annotations

import sys
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes import broker_mcp, provenance
from app.modules.agents.hermes.supervisor import (
    _TOOL_CAPABILITIES,
    HERMES_TOOL_ALLOWLIST,
    PRODUCTION_CAPABILITY_REGISTRY,
    HermesSupervisor,
    dispatch_tool,
)
from app.modules.agents.hermes.tool_disclosure import TOOL_AREAS
from app.modules.agents.hermes.worker_shim import ADMITTED_TOOLS, pinned_config
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants, _turn_tools
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.generic_flow_execution import GenericFlowExecution
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef
from app.modules.workspaces import design_generic_cfd, design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_mesh_setup import SPEC, _mapping

HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-12-20T00:00:00+00:00", "test meminfo", "test disk")


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(design_generic_cfd, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def test_generic_cfd_tools_wired_across_hermes_and_provenance() -> None:
    tool_names = {t["name"] for t in broker_mcp._TOOLS}
    assert {"jarvis_generic_cfd_read", "jarvis_generic_cfd_act"} <= tool_names
    assert {"mcp__jarvis__jarvis_generic_cfd_read", "mcp__jarvis__jarvis_generic_cfd_act"} <= HERMES_TOOL_ALLOWLIST
    assert {"mcp__jarvis__jarvis_generic_cfd_read", "mcp__jarvis__jarvis_generic_cfd_act"} <= ADMITTED_TOOLS
    assert _TOOL_CAPABILITIES["jarvis_generic_cfd_read"] == "jarvis.generic_cfd_read"
    assert _TOOL_CAPABILITIES["jarvis_generic_cfd_act"] == "jarvis.generic_cfd_act"
    assert {"jarvis_generic_cfd_read", "jarvis_generic_cfd_act"} <= set(TOOL_AREAS["cad_fem"]["tools"])
    reg_caps = {cap.capability_id for cap in PRODUCTION_CAPABILITY_REGISTRY.for_route("ai-threads")}
    assert {"jarvis.generic_cfd_read", "jarvis.generic_cfd_act"} <= reg_caps

    mcp_include = set(pinned_config("http://127.0.0.1:1/v1", "key", "model")["mcp_servers"]["jarvis"]["tools"]["include"])
    assert {"jarvis_generic_cfd_read", "jarvis_generic_cfd_act"} <= mcp_include

    assert "jarvis_generic_cfd_read" in provenance._READ_TOOL_NAMES
    sref, route = provenance.derive_source_ref_and_route("jarvis_generic_cfd_read", "call-1", {"op": "get_setup"})
    assert sref == "generic_cfd:call-1" and route == "/design/project"
    ev = provenance.extract_tool_numeric_evidence(
        tool_name="jarvis_generic_cfd_read",
        call_id="call-2",
        result={"run": {"observables": {"pressure_drop_pa": 14.2}}},
    )
    assert any(item.value == 14.2 and item.source_ref == "generic_cfd:call-2" for item in ev)

    # Ordinary turn (surface='none', no bluecad gate) gets grants and tool selection on CFD/heat prompt
    worker = HermesSupervisor(sys.executable)
    brief = SurfaceBrief(
        surface="none",
        route_id="none",
        workspace_id="ws-any",
        summary="Home",
        text="",
        digest="sha256:" + "0" * 64,
    )
    grant_text = _install_surface_grants(
        worker,
        "ws-any",
        "thread-491",
        SurfaceRef(route_id="none"),
        brief,
        question="Configure buoyantBoussinesqSimpleFoam heat transfer setup and run CFD",
    )
    assert "jarvis_generic_cfd_read" in grant_text
    assert "jarvis_generic_cfd_act" in grant_text
    caps = {g.capability_id for g in worker.live_grants.values()}
    assert {"jarvis.generic_cfd_read", "jarvis.generic_cfd_act"} <= caps

    tools = _turn_tools("none", "Run turbulent flow and heat transfer CFD simulation")
    assert "mcp__jarvis__jarvis_generic_cfd_read" in tools
    assert "mcp__jarvis__jarvis_generic_cfd_act" in tools


def test_ordinary_turn_read_act_chat_attribution_undo_and_deferred_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "gcfd-tool")
        _add_candidate(project_id, "cand-tool", SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="cand-tool")
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        rev = client.get(base).json()[0]["revision"]
        assert client.put(
            f"{base}/{component_id}/cfd-mesh/setup",
            json={
                "mapping": _mapping(faces),
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200
        monkeypatch.setattr(
            case_runs,
            "run_snappy_mesh",
            lambda *_a, **_kw: SnappyMeshExecution(status="meshed", settings={"values": {}}, limits={"values": {}}, cells=100),
        )
        mesh_run_id = client.post(f"{base}/{component_id}/cfd-mesh-runs").json()["run_id"]
        deadline = time.time() + 10
        while time.time() < deadline:
            if client.get(f"{base}/{component_id}/cfd-mesh-runs/{mesh_run_id}").json()["state"] == "finished":
                break
            time.sleep(0.02)

        # Create a second non-active version? No, test resolving via active project_id with ordinary-turn grants
        worker = HermesSupervisor("unused")
        brief = SurfaceBrief(
            surface="none",
            route_id="none",
            workspace_id=project_id,
            summary="none",
            text="",
            digest="sha256:" + "0" * 64,
        )
        _install_surface_grants(
            worker,
            project_id,
            "thread-491-act",
            SurfaceRef(route_id="none"),
            brief,
            question="Update CFD turbulence and heat flux setup",
        )
        read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.generic_cfd_read")
        act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.generic_cfd_act")
        session = AgentSessionRef(
            jarvis_thread_id="thread-491-act",
            hermes_session_id="hermes-491",
            profile_id="isaac",
            workspace_id=project_id,
            generation=1,
            upstream_revision="test",
        )
        now = datetime.now(UTC)

        def call_tool(cap: str, grant_id: str, arguments: dict, call_id: str):
            return dispatch_tool(
                StructuredToolCall(
                    call_id=call_id,
                    capability_id=cap,
                    grant_id=grant_id,
                    correlation_id=f"corr-{call_id}",
                    session_ref=session,
                    arguments=arguments,
                    requested_at=now,
                    deadline_at=now + timedelta(seconds=60),
                ),
                live_grants=worker.live_grants,
                ai_job_id="ai-job-491",
            )

        # 1. get_schema + get_setup (none yet)
        res_schema = call_tool("jarvis.generic_cfd_read", read_grant.grant_id, {"op": "get_schema"}, "r1")
        assert res_schema.status == "succeeded"
        assert "solver_mode" in res_schema.result["settings"]

        res_empty = call_tool("jarvis.generic_cfd_read", read_grant.grant_id, {"op": "get_setup"}, "r2")
        assert res_empty.status == "succeeded"
        assert res_empty.result["setup"] is None

        # 2. Deferred setting refused fail-closed
        res_deferred = call_tool(
            "jarvis.generic_cfd_act",
            act_grant.grant_id,
            {"op": "set_setup", "mesh_run_id": mesh_run_id, "settings": {"fvOptions": True}},
            "a1",
        )
        assert res_deferred.status == "refused"
        assert res_deferred.error_code == "setting_deferred"

        # 3. User sets endTime=300 first, then chat modifies solver_mode & thermal BC -> preserves user source, marks modified as "chat"
        rev_now = client.get(base).json()[0]["revision"]
        assert client.put(
            f"{base}/{component_id}/generic-cfd-setup",
            json={
                "mesh_run_id": mesh_run_id,
                "settings": {"values": {"endTime": 300}, "sources": {"endTime": "user"}},
                "expected_revision": rev_now,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200

        res_set = call_tool(
            "jarvis.generic_cfd_act",
            act_grant.grant_id,
            {
                "op": "set_setup",
                "settings": {
                    "solver_mode": "buoyantBoussinesqSimpleFoam",
                    "solid_wall_thermal_mode": "fixed_heat_flux",
                    "solid_wall_heat_flux_w_m2": 15000.0,
                },
            },
            "a2",
        )
        assert res_set.status == "succeeded", res_set
        assert res_set.result["undo_token"]
        sources = res_set.result["settings"]["sources"]
        assert sources["solver_mode"] == "chat"
        assert sources["solid_wall_thermal_mode"] == "chat"
        assert sources["solid_wall_heat_flux_w_m2"] == "chat"
        assert sources["endTime"] == "user"
        assert sources["relax_p"] == "default"
        assert res_set.result["source"] == "agent"

        # 4. start_run + list_runs + get_run + stop_run
        monkeypatch.setattr(
            case_runs,
            "execute_generic_flow",
            lambda admission, **kwargs: GenericFlowExecution(
                status="finished",
                solver_mode=admission.values["solver_mode"],
                settings={"values": dict(admission.values), "sources": dict(admission.sources)},
                setup_digest=admission.setup_digest,
                mesh_run_id=kwargs["mesh_run_id"],
                candidate_digest=kwargs["current_candidate_digest"],
                mesh_setup_digest=kwargs["current_mesh_setup_digest"],
                observables={"pressure_drop_pa": 9.5},
                residual_converged=True,
            ),
        )
        res_start = call_tool("jarvis.generic_cfd_act", act_grant.grant_id, {"op": "start_run"}, "a3")
        assert res_start.status == "succeeded"
        run_id = res_start.result["run_id"]

        deadline = time.time() + 10
        while time.time() < deadline:
            res_get = call_tool(
                "jarvis.generic_cfd_read",
                read_grant.grant_id,
                {"op": "get_run", "run_id": run_id},
                "r3",
            )
            if res_get.result["run"]["state"] == "finished":
                break
            time.sleep(0.02)
        assert res_get.result["run"]["observables"]["pressure_drop_pa"] == 9.5

        res_list = call_tool("jarvis.generic_cfd_read", read_grant.grant_id, {"op": "list_runs"}, "r4")
        assert [r["run_id"] for r in res_list.result["runs"]] == [run_id]

        # stop_run on finished run returns noop cleanly
        res_stop = call_tool(
            "jarvis.generic_cfd_act",
            act_grant.grant_id,
            {"op": "stop_run", "run_id": run_id},
            "a4",
        )
        assert res_stop.status == "succeeded"
        assert res_stop.result["stop"] == "noop"

        # 5. Undo the chat set_setup restores endTime=300 simpleFoam user setup
        undo_resp = client.post(f"{base}/{component_id}/generic-cfd-setup/undo/{res_set.result['undo_token']}")
        assert undo_resp.status_code == 200
        restored = undo_resp.json()["setup"]
        assert restored["settings"]["values"]["solver_mode"] == "simpleFoam"
        assert restored["settings"]["values"]["endTime"] == 300
        assert restored["settings"]["sources"]["endTime"] == "user"


def test_hermes_tools_refuse_inactive_version_data_workspace_id(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "gcfd-inactive-ws")
        _add_candidate(project_id, "cand-v1", SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="cand-v1")
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        rev = client.get(base).json()[0]["revision"]
        assert client.put(
            f"{base}/{component_id}/cfd-mesh/setup",
            json={
                "mapping": _mapping(faces),
                "expected_revision": rev,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200
        monkeypatch.setattr(
            case_runs,
            "run_snappy_mesh",
            lambda *_a, **_kw: SnappyMeshExecution(status="meshed", settings={"values": {}}, limits={"values": {}}, cells=100),
        )
        mesh_run_id = client.post(f"{base}/{component_id}/cfd-mesh-runs").json()["run_id"]
        deadline = time.time() + 10
        while time.time() < deadline:
            if client.get(f"{base}/{component_id}/cfd-mesh-runs/{mesh_run_id}").json()["state"] == "finished":
                break
            time.sleep(0.02)

        # Save setup on active v1 so active version has real state
        rev_now = client.get(base).json()[0]["revision"]
        assert client.put(
            f"{base}/{component_id}/generic-cfd-setup",
            json={
                "mesh_run_id": mesh_run_id,
                "settings": {"values": {"endTime": 333}, "sources": {"endTime": "user"}},
                "expected_revision": rev_now,
                "expected_active_version_id": project_id,
            },
        ).status_code == 200

        # Create an inactive v2 with its own data_workspace_id (while v1 stays active)
        v2_resp = client.post(
            f"/workspaces/{project_id}/design-versions",
            json={"label": "v2-inactive", "mode": "empty", "expected_active_version_id": project_id},
        )
        assert v2_resp.status_code == 201, v2_resp.text
        v2_info = next(v for v in v2_resp.json()["versions"] if v["id"] != project_id)
        assert v2_info["active"] is False
        inactive_ws_id = v2_info["data_workspace_id"]

        worker = HermesSupervisor("unused")
        brief = SurfaceBrief(
            surface="none",
            route_id="none",
            workspace_id=inactive_ws_id,
            summary="none",
            text="",
            digest="sha256:" + "0" * 64,
        )
        _install_surface_grants(
            worker,
            inactive_ws_id,
            "thread-491-inactive",
            SurfaceRef(route_id="none"),
            brief,
            question="Read and update CFD heat setup",
        )
        read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.generic_cfd_read")
        act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.generic_cfd_act")
        session = AgentSessionRef(
            jarvis_thread_id="thread-491-inactive",
            hermes_session_id="hermes-491-inactive",
            profile_id="isaac",
            workspace_id=inactive_ws_id,
            generation=1,
            upstream_revision="test",
        )
        now = datetime.now(UTC)

        def call_tool(cap: str, grant_id: str, arguments: dict, call_id: str):
            return dispatch_tool(
                StructuredToolCall(
                    call_id=call_id,
                    capability_id=cap,
                    grant_id=grant_id,
                    correlation_id=f"corr-{call_id}",
                    session_ref=session,
                    arguments=arguments,
                    requested_at=now,
                    deadline_at=now + timedelta(seconds=60),
                ),
                live_grants=worker.live_grants,
                ai_job_id="ai-job-491-inactive",
            )

        for idx, op_args in enumerate(({"op": "get_schema"}, {"op": "get_setup"}, {"op": "list_runs"})):
            res_read = call_tool("jarvis.generic_cfd_read", read_grant.grant_id, op_args, f"ir-{idx}")
            assert res_read.status == "refused"
            assert res_read.error_code == "design_version_not_found"

        for idx, op_args in enumerate((
            {"op": "set_setup", "settings": {"endTime": 999}},
            {"op": "start_run"},
        )):
            res_act = call_tool("jarvis.generic_cfd_act", act_grant.grant_id, op_args, f"ia-{idx}")
            assert res_act.status == "refused"
            assert res_act.error_code == "design_version_not_found"

        # Active v1 setup was never touched
        active_setup = client.get(f"{base}/{component_id}/generic-cfd-setup").json()
        assert active_setup["settings"]["values"]["endTime"] == 333

        # Now activate v2 so initial v1 (whose data_workspace_id == project_id) becomes inactive!
        act_resp = client.post(
            f"/workspaces/{project_id}/design-versions/activate",
            json={"version_id": v2_info["id"], "expected_active_version_id": project_id},
        )
        assert act_resp.status_code == 200, act_resp.text

        worker_v1 = HermesSupervisor("unused")
        brief_v1 = SurfaceBrief(
            surface="none",
            route_id="none",
            workspace_id=project_id,
            summary="none",
            text="",
            digest="sha256:" + "0" * 64,
        )
        _install_surface_grants(
            worker_v1,
            project_id,
            "thread-491-inactive-v1",
            SurfaceRef(route_id="none"),
            brief_v1,
            question="Read and update CFD heat setup",
        )
        read_grant_v1 = next(g for g in worker_v1.live_grants.values() if g.capability_id == "jarvis.generic_cfd_read")
        act_grant_v1 = next(g for g in worker_v1.live_grants.values() if g.capability_id == "jarvis.generic_cfd_act")
        session_v1 = AgentSessionRef(
            jarvis_thread_id="thread-491-inactive-v1",
            hermes_session_id="hermes-491-inactive-v1",
            profile_id="isaac",
            workspace_id=project_id,
            generation=1,
            upstream_revision="test",
        )
        for idx, op_args in enumerate(({"op": "get_schema"}, {"op": "get_setup"}, {"op": "list_runs"})):
            res_read = dispatch_tool(
                StructuredToolCall(
                    call_id=f"v1r-{idx}",
                    capability_id="jarvis.generic_cfd_read",
                    grant_id=read_grant_v1.grant_id,
                    correlation_id=f"corr-v1r-{idx}",
                    session_ref=session_v1,
                    arguments=op_args,
                    requested_at=now,
                    deadline_at=now + timedelta(seconds=60),
                ),
                live_grants=worker_v1.live_grants,
                ai_job_id="ai-job-491-inactive-v1",
            )
            assert res_read.status == "refused"
            assert res_read.error_code == "design_version_not_found"

        res_act_v1 = dispatch_tool(
            StructuredToolCall(
                call_id="v1a-0",
                capability_id="jarvis.generic_cfd_act",
                grant_id=act_grant_v1.grant_id,
                correlation_id="corr-v1a-0",
                session_ref=session_v1,
                arguments={"op": "set_setup", "settings": {"endTime": 777}},
                requested_at=now,
                deadline_at=now + timedelta(seconds=60),
            ),
            live_grants=worker_v1.live_grants,
            ai_job_id="ai-job-491-inactive-v1",
        )
        assert res_act_v1.status == "refused"
        assert res_act_v1.error_code == "design_version_not_found"
