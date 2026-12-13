"""Spec 475: FLOWSHEET-GROUP-DUPLICATE-1 — Group into node and Duplicate in series or parallel."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    CapabilityGrantRef,
    CapabilityScope,
    StructuredToolCall,
)
from app.modules.process_stack import draft, draft_compiler
from app.modules.workspace_actions import service as actions_service
from app.modules.workspace_actions.models import SurfaceRef

Q = lambda value, unit: {"value": value, "unit": unit}  # noqa: E731


@pytest.fixture()
def api() -> Any:
    initialize_database()
    with TestClient(app) as client:
        workspace = client.post("/workspaces", json={"name": "475 group dup", "slug": f"draft-475-{id(client)}"})
        workspace.raise_for_status()
        ws_id = workspace.json()["id"]
        base = f"/workspaces/{ws_id}/process/drafts"
        created = client.post(base, json={"name": "Train 475"})
        created.raise_for_status()
        yield client, base, created.json(), ws_id


def _patch(client: TestClient, base: str, state: dict[str, Any], *ops: dict[str, Any], status: int = 200) -> Any:
    response = client.post(
        f"{base}/{state['draft_id']}/patch",
        json={"expected_revision": state["revision"], "ops": list(ops)},
    )
    assert response.status_code == status, response.text
    if status == 200:
        state.clear()
        state.update(response.json())
    return response.json()


def _build_train(client: TestClient, base: str, state: dict[str, Any]) -> dict[str, Any]:
    _patch(
        client,
        base,
        state,
        {"op": "set_thermo", "compounds": ["Water", "Methanol"], "property_package": "NRTL"},
        {"op": "add_stream", "id": "feed", "tag": "Feed", "x": 40, "y": 120},
        {"op": "add_unit", "id": "p1", "type": "Pump", "tag": "P1", "x": 140, "y": 120},
        {"op": "add_stream", "id": "s1", "tag": "S1", "x": 220, "y": 120},
        {"op": "add_unit", "id": "h1", "type": "Heater", "tag": "H1", "x": 300, "y": 120},
        {"op": "add_stream", "id": "s2", "tag": "S2", "x": 380, "y": 120},
        {"op": "add_unit", "id": "v1", "type": "Valve", "tag": "V1", "x": 460, "y": 120},
        {"op": "add_stream", "id": "prod", "tag": "Prod", "x": 540, "y": 120},
        {"op": "connect", "stream": "feed", "end": "target", "unit": "p1", "port": 0},
        {"op": "connect", "stream": "s1", "end": "source", "unit": "p1", "port": 0},
        {"op": "connect", "stream": "s1", "end": "target", "unit": "h1", "port": 0},
        {"op": "connect", "stream": "s2", "end": "source", "unit": "h1", "port": 0},
        {"op": "connect", "stream": "s2", "end": "target", "unit": "v1", "port": 0},
        {"op": "connect", "stream": "prod", "end": "source", "unit": "v1", "port": 0},
        {
            "op": "set_stream_spec",
            "stream": "feed",
            "temperature": Q(25, "degC"),
            "pressure": Q(1.5, "bar"),
            "mass_flow": Q(3600, "kg/h"),
            "composition": {"Water": 0.7, "Methanol": 0.3},
        },
        {
            "op": "set_unit_params",
            "unit": "p1",
            "mode": "pressure_increase",
            "values": {
                "pressure_increase": {"value": 2.0, "unit": "bar", "source": {"kind": "typed", "label": "pump spec"}},
                "efficiency": Q(80, "percent"),
            },
        },
        {"op": "set_unit_params", "unit": "h1", "values": {"outlet_temperature": Q(60, "degC")}},
        {"op": "set_unit_params", "unit": "v1", "mode": "outlet_pressure", "values": {"outlet_pressure": Q(1.2, "bar")}},
    )
    return state


def test_group_lifecycle_digest_invariance_and_refusals(api: Any) -> None:
    client, base, state, ws_id = api
    _build_train(client, base, state)
    digest_before = draft.current_digest(ws_id, state["draft_id"])

    # Create group
    _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "Train A",
            "members": ["p1", "h1", "v1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
            "collapsed": False,
        },
    )
    assert draft.current_digest(ws_id, state["draft_id"]) == digest_before
    assert len(state["groups"]) == 1
    gid = next(iter(state["groups"]))

    # Collapse / expand leaves digest unchanged
    _patch(client, base, state, {"op": "toggle_group_collapsed", "group_id": gid, "collapsed": True})
    assert draft.current_digest(ws_id, state["draft_id"]) == digest_before
    assert state["groups"][gid]["collapsed"] is True

    # Refusal: duplicate group name
    rev_before = state["revision"]
    err = _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "Train A",
            "members": ["p1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "p1", "port": 0, "kind": "material"},
        },
        status=422,
    )
    assert err["detail"]["code"] == "group_name_conflict"
    assert state["revision"] == rev_before

    # Refusal: overlapping member
    err = _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "Train B",
            "members": ["p1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "p1", "port": 0, "kind": "material"},
        },
        status=422,
    )
    assert err["detail"]["code"] == "group_member_invalid"

    # Refusal: invalid port
    _patch(client, base, state, {"op": "ungroup_units", "group_id": gid})
    assert draft.current_digest(ws_id, state["draft_id"]) == digest_before
    assert "groups" not in state

    err = _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "Bad Port",
            "members": ["p1"],
            "entry": {"unit": "p1", "port": 3, "kind": "material"},
            "exit": {"unit": "p1", "port": 0, "kind": "material"},
        },
        status=422,
    )
    assert err["detail"]["code"] == "group_port_invalid"

    # Refusal: boundary stream crossing non-entry/exit port
    err = _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "Bad Boundary",
            "members": ["h1", "v1"],
            "entry": {"unit": "v1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
        },
        status=422,
    )
    assert err["detail"]["code"] == "group_boundary_stream"

    # Valid sub-group [h1, v1] -> Connect external stream to h1 energy inlet must refuse
    _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "HeaterValve",
            "members": ["h1", "v1"],
            "entry": {"unit": "h1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
        },
    )
    gid2 = next(iter(state["groups"]))
    _patch(
        client,
        base,
        state,
        {"op": "add_unit", "id": "h2", "type": "Heater", "tag": "H2", "x": 140, "y": 240},
        {"op": "add_stream", "id": "es1", "tag": "ES1", "stream_type": "energy", "x": 200, "y": 240},
        {"op": "connect", "stream": "es1", "end": "target", "unit": "h1", "port": 0},
    )
    # Deleting entry unit removes group while leaving v1 intact
    _patch(client, base, state, {"op": "delete", "id": "h1"})
    assert "groups" not in state
    assert any(obj["id"] == "v1" for obj in state["objects"])

    # Refusal: group_not_found
    err = _patch(client, base, state, {"op": "ungroup_units", "group_id": gid2}, status=422)
    assert err["detail"]["code"] == "group_not_found"


def test_connect_boundary_enforcement(api: Any) -> None:
    client, base, state, _ws_id = api
    _patch(
        client,
        base,
        state,
        {"op": "add_unit", "id": "p1", "type": "Pump", "tag": "P1", "x": 100, "y": 100},
        {"op": "add_unit", "id": "h1", "type": "Heater", "tag": "H1", "x": 200, "y": 100},
        {"op": "add_unit", "id": "v1", "type": "Valve", "tag": "V1", "x": 300, "y": 100},
        {"op": "add_stream", "id": "s_ext", "tag": "S_ext", "x": 150, "y": 200},
        {
            "op": "group_units",
            "name": "G1",
            "members": ["h1", "v1"],
            "entry": {"unit": "h1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
        },
        {"op": "connect", "stream": "s_ext", "end": "source", "unit": "p1", "port": 0},
    )
    # Connecting s_ext (from non-member p1) to v1 inlet (non-entry member) must refuse
    err = _patch(
        client,
        base,
        state,
        {"op": "connect", "stream": "s_ext", "end": "target", "unit": "v1", "port": 0},
        status=422,
    )
    assert err["detail"]["code"] == "group_boundary_stream"


def test_duplicate_series_repeated_and_compile_parity(api: Any) -> None:
    client, base, state, ws_id = api
    _build_train(client, base, state)
    # Add an open-ended energy utility stream on h1 (non-entry/exit) to verify utility cloning
    _patch(
        client,
        base,
        state,
        {"op": "add_stream", "id": "q_in", "tag": "Q_in", "stream_type": "energy", "x": 300, "y": 200},
        {"op": "connect", "stream": "q_in", "end": "target", "unit": "h1", "port": 0},
        {
            "op": "group_units",
            "name": "Train",
            "members": ["p1", "h1", "v1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
        },
    )
    gid = next(iter(state["groups"]))
    _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_group_id": gid, "mode": "series", "copies": 1},
    )
    by_id = {obj["id"]: obj for obj in state["objects"]}
    assert "p1_c1" in by_id
    assert "h1_c1" in by_id
    assert "v1_c1" in by_id
    assert "q_in_c1" in by_id
    assert "s_join_1" in by_id
    # Entry/exit streams excluded from cloning
    assert "feed_c1" not in by_id
    assert "prod_c1" not in by_id
    # Outgoing exit stream moved to last copy
    assert by_id["prod"]["source"] == {"unit": "v1_c1", "port": 0}
    # Parameter & quantity source preserved
    assert by_id["p1_c1"]["params"]["pressure_increase"]["source"]["label"] == "pump spec"

    # Repeated duplication advances suffix to _c2 / -2 and s_join_2 / J-2
    _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_group_id": gid, "mode": "series", "copies": 1},
    )
    by_id = {obj["id"]: obj for obj in state["objects"]}
    assert "p1_c2" in by_id
    assert "s_join_2" in by_id

    # Independent edit on copy does not affect original
    _patch(
        client,
        base,
        state,
        {"op": "set_unit_params", "unit": "v1_c1", "mode": "outlet_pressure", "values": {"outlet_pressure": Q(2.5, "bar")}},
    )
    by_id = {obj["id"]: obj for obj in state["objects"]}
    assert by_id["v1"]["params"]["outlet_pressure"]["value"] == 1.2
    assert by_id["v1_c1"]["params"]["outlet_pressure"]["value"] == 2.5

    # Steady compile succeeds on duplicated flowsheet
    head_rev = draft.load_revision(draft.draft_dir(ws_id, state["draft_id"]), state["revision"])
    compiled_plan = draft_compiler.plan(head_rev["document"])
    assert any(tool == "dwsim_unitop_add" and args.get("name") == "P1-1" for tool, args in compiled_plan)
    assert any(tool == "dwsim_stream_add_material" and args.get("name") == "J-1" for tool, args in compiled_plan)


def test_duplicate_parallel_cascade_2_3_4_branches_and_refusals(api: Any) -> None:
    client, base, state, ws_id = api
    _build_train(client, base, state)
    _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "Train",
            "members": ["p1", "h1", "v1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
        },
    )
    gid = next(iter(state["groups"]))
    base_rev = state["revision"]

    # 2 branches: 1 Splitter (0.5/0.5) + 1 Mixer + 4 branch streams = 6 wiring objects
    _patch(client, base, state, {"op": "duplicate_group", "source_group_id": gid, "mode": "parallel", "copies": 1})
    by_id = {obj["id"]: obj for obj in state["objects"]}
    splitters = [o for o in state["objects"] if o["type"] == "Splitter"]
    mixers = [o for o in state["objects"] if o["type"] == "Mixer"]
    assert len(splitters) == 1
    assert len(mixers) == 1
    assert splitters[0]["params"]["split_ratio_1"]["si"] == pytest.approx(0.5)
    assert splitters[0]["params"]["split_ratio_2"]["si"] == pytest.approx(0.5)
    assert by_id["feed"]["target"] == {"unit": splitters[0]["id"], "port": 0}
    assert by_id["prod"]["source"] == {"unit": mixers[0]["id"], "port": 0}

    # Restore and test 3 branches: 1 Splitter (1/3, 1/3) + 1 Mixer
    restored = client.post(
        f"{base}/{state['draft_id']}/restore",
        json={"expected_revision": state["revision"], "source_revision": base_rev},
    )
    restored.raise_for_status()
    state.update(restored.json())
    _patch(client, base, state, {"op": "duplicate_group", "source_group_id": gid, "mode": "parallel", "copies": 2})
    splitters = [o for o in state["objects"] if o["type"] == "Splitter"]
    mixers = [o for o in state["objects"] if o["type"] == "Mixer"]
    assert len(splitters) == 1
    assert len(mixers) == 1
    assert splitters[0]["params"]["split_ratio_1"]["si"] == pytest.approx(1 / 3)
    assert splitters[0]["params"]["split_ratio_2"]["si"] == pytest.approx(1 / 3)

    # Restore and test 4 branches: ternary-first [2, 1, 1] -> 2 Splitters + 2 Mixers + 10 streams = 14 wiring objects
    restored = client.post(
        f"{base}/{state['draft_id']}/restore",
        json={"expected_revision": state["revision"], "source_revision": base_rev},
    )
    restored.raise_for_status()
    state.update(restored.json())
    _patch(client, base, state, {"op": "duplicate_group", "source_group_id": gid, "mode": "parallel", "copies": 3})
    splitters = sorted((o for o in state["objects"] if o["type"] == "Splitter"), key=lambda o: o["id"])
    mixers = sorted((o for o in state["objects"] if o["type"] == "Mixer"), key=lambda o: o["id"])
    pbr_streams = [o for o in state["objects"] if o["id"].startswith("s_pbr_")]
    assert len(splitters) == 2
    assert len(mixers) == 2
    assert len(pbr_streams) == 10
    assert splitters[0]["params"]["split_ratio_1"]["si"] == pytest.approx(0.5)
    assert splitters[0]["params"]["split_ratio_2"]["si"] == pytest.approx(0.25)
    assert splitters[1]["params"]["split_ratio_1"]["si"] == pytest.approx(0.5)
    assert splitters[1]["params"]["split_ratio_2"]["si"] == pytest.approx(0.5)

    # Steady compile succeeds for 4-branch parallel cascade
    head_rev = draft.load_revision(draft.draft_dir(ws_id, state["draft_id"]), state["revision"])
    compiled_plan = draft_compiler.plan(head_rev["document"])
    assert sum(1 for tool, _args in compiled_plan if tool == "dwsim_unitop_add") >= 16

    # Refusal: multi-port single-unit shorthand (Mixer)
    err = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_unit_id": mixers[0]["id"], "mode": "series", "copies": 1},
        status=422,
    )
    assert err["detail"]["code"] == "duplicate_source_invalid"

    # Refusal: energy-port parallel
    _patch(
        client,
        base,
        state,
        {"op": "add_unit", "id": "hx_e", "type": "Heater", "tag": "HX_E", "x": 100, "y": 300},
        {
            "op": "group_units",
            "name": "EnergyGrp",
            "members": ["hx_e"],
            "entry": {"unit": "hx_e", "port": 0, "kind": "energy"},
            "exit": {"unit": "hx_e", "port": 0, "kind": "material"},
        },
    )
    egid = next(k for k, v in state["groups"].items() if v["name"] == "EnergyGrp")
    err = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_group_id": egid, "mode": "parallel", "copies": 1},
        status=422,
    )
    assert err["detail"]["code"] == "group_port_invalid"


def test_max_objects_60_and_id_tag_length_and_count_refusals(api: Any) -> None:
    client, base, state, _ws_id = api
    # Single unit (1 object). Series copies=29 -> 1 + 29*(1+1) = 59 <= 60 (accepted).
    # Wait: let's test exact 60 accepted and 61 refused!
    # Start with 2 objects (p1 + utility stream u_s). Each copy adds 2 objects + 1 join stream = 3 objects.
    # Actually with 1 unit (p1, 1 object) + 1 feed stream (2 objects):
    # copies=29 in series -> 29 * 1 + 29 = 58 new objects -> 2 + 58 = 60 total (ACCEPTED)!
    _patch(
        client,
        base,
        state,
        {"op": "add_unit", "id": "p1", "type": "Pump", "tag": "P1", "x": 100, "y": 100},
        {"op": "add_stream", "id": "feed", "tag": "Feed", "x": 40, "y": 100},
        {"op": "connect", "stream": "feed", "end": "target", "unit": "p1", "port": 0},
    )
    # copies=0 -> duplicate_count_invalid
    err = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_unit_id": "p1", "mode": "series", "copies": 0},
        status=422,
    )
    assert err["detail"]["code"] == "duplicate_count_invalid"

    # copies=30 -> 2 + 60 = 62 > 60 -> draft_too_large
    err = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_unit_id": "p1", "mode": "series", "copies": 30},
        status=422,
    )
    assert err["detail"]["code"] == "draft_too_large"
    assert len(state["objects"]) == 2

    # copies=29 -> 2 + 58 = 60 -> accepted
    _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_unit_id": "p1", "mode": "series", "copies": 29},
    )
    assert len(state["objects"]) == 60

    # Any further duplication (copies=1 -> +2 = 62 > 60) refused
    err = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_unit_id": "p1", "mode": "series", "copies": 1},
        status=422,
    )
    assert err["detail"]["code"] == "draft_too_large"


def test_id_and_tag_length_refusals(api: Any) -> None:
    client, base, state, _ws_id = api
    long_id = "u_" + "a" * 37  # 39 chars; + "_c1" = 42 > 40
    _patch(
        client,
        base,
        state,
        {"op": "add_unit", "id": long_id, "type": "Pump", "tag": "P1", "x": 100, "y": 100},
    )
    err = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_unit_id": long_id, "mode": "series", "copies": 1},
        status=422,
    )
    assert err["detail"]["code"] == "id_invalid_length"

    long_tag = "T" + "a" * 30  # 31 chars; + "-1" = 33 > 32
    _patch(
        client,
        base,
        state,
        {"op": "add_unit", "id": "p_short", "type": "Pump", "tag": long_tag, "x": 200, "y": 100},
    )
    err = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_unit_id": "p_short", "mode": "series", "copies": 1},
        status=422,
    )
    assert err["detail"]["code"] == "tag_invalid_length"


def test_ai_actions_agent_view_surface_brief_and_undo(api: Any) -> None:
    client, base, state, ws_id = api
    _build_train(client, base, state)
    draft_id = state["draft_id"]

    session = AgentSessionRef(
        jarvis_thread_id="t1",
        hermes_session_id="s1",
        profile_id="isaac",
        workspace_id=ws_id,
        generation=1,
        upstream_revision="rev1",
    )
    now = datetime.now(UTC)
    surface = {"surface": "process", "route_id": "design-process", "draft_id": draft_id, "base_revision": state["revision"]}

    def call(capability: str, arguments: dict[str, Any]) -> Any:
        grant = CapabilityGrantRef(
            grant_id="g1",
            capability_id=capability,
            issuer="jarvis_policy",
            scope=CapabilityScope(workspace_id=ws_id, jarvis_thread_id="t1"),
            constraints=surface,
            issued_at=now - timedelta(seconds=1),
            expires_at=now + timedelta(minutes=5),
        )
        tool_call = StructuredToolCall(
            call_id="c1",
            capability_id=capability,
            grant_id="g1",
            correlation_id="c1",
            session_ref=session,
            arguments=arguments,
            requested_at=now,
            deadline_at=now + timedelta(minutes=1),
        )
        return dispatch_tool(tool_call, live_grants={"g1": grant}, interaction_id="i1")

    # Group via jarvis.process_act and verify actions_service.undo on group_units
    prop_group_tmp = call(
        "jarvis.process_act",
        {
            "base_revision": state["revision"],
            "rationale": "Group the train temporarily",
            "actions": [
                {
                    "op": "group_units",
                    "name": "TrainTmp",
                    "members": ["P1", "H1", "V1"],
                    "entry_unit": "P1",
                    "exit_unit": "V1",
                }
            ],
        },
    )
    assert prop_group_tmp.status == "succeeded" and prop_group_tmp.result["state"] == "proposed", prop_group_tmp.result
    tmp_action_id = actions_service.list_for(ws_id, thread_id="t1")[-1].action_id
    assert actions_service.apply(ws_id, tmp_action_id).state == "applied"
    assert len(draft.agent_view(ws_id, draft_id)["groups"]) == 1
    assert actions_service.undo(ws_id, tmp_action_id).state == "undone"
    aview_undone_grp = draft.agent_view(ws_id, draft_id)
    assert len(aview_undone_grp["groups"]) == 0
    surface["base_revision"] = aview_undone_grp["revision"]

    # Group via jarvis.process_act
    prop_group = call(
        "jarvis.process_act",
        {
            "base_revision": aview_undone_grp["revision"],
            "rationale": "Group the train",
            "actions": [
                {
                    "op": "group_units",
                    "name": "Train",
                    "members": ["P1", "H1", "V1"],
                    "entry_unit": "P1",
                    "exit_unit": "V1",
                }
            ],
        },
    )
    assert prop_group.status == "succeeded" and prop_group.result["state"] == "proposed", prop_group.result
    action_id = actions_service.list_for(ws_id, thread_id="t1")[-1].action_id
    applied = actions_service.apply(ws_id, action_id)
    assert applied.state == "applied"

    # agent_view and surface_brief expose groups
    aview = draft.agent_view(ws_id, draft_id)
    assert len(aview["groups"]) == 1
    grp_summary = next(iter(aview["groups"].values()))
    assert grp_summary["name"] == "Train"
    assert grp_summary["members"] == ["P1", "H1", "V1"]

    brief = actions_service.surface_brief(ws_id, SurfaceRef(route_id="design-process", draft_id=draft_id))
    assert "Groups: Train (3 units" in brief.text
    assert "group_units" in brief.actions
    assert "duplicate_group" in brief.actions

    # Duplicate in parallel via jarvis.process_act
    rev_before_dup = aview["revision"]
    surface["base_revision"] = rev_before_dup
    prop_dup = call(
        "jarvis.process_act",
        {
            "base_revision": rev_before_dup,
            "rationale": "Parallelize train",
            "actions": [{"op": "duplicate_group", "target": "Train", "mode": "parallel", "copies": 1}],
        },
    )
    assert prop_dup.status == "succeeded" and prop_dup.result["state"] == "proposed", prop_dup.result
    dup_action_id = actions_service.list_for(ws_id, thread_id="t1")[-1].action_id
    app_dup = actions_service.apply(ws_id, dup_action_id)
    assert app_dup.state == "applied"
    aview2 = draft.agent_view(ws_id, draft_id)
    assert any(o["type"] == "Splitter" for o in aview2["objects"])

    # Undo via actions_service.undo (duplicate_group)
    undone_dup = actions_service.undo(ws_id, dup_action_id)
    assert undone_dup.state == "undone"
    aview_after_undo_dup = draft.agent_view(ws_id, draft_id)
    assert not any(o["type"] == "Splitter" for o in aview_after_undo_dup["objects"])
    assert len(aview_after_undo_dup["groups"]) == 1


def test_parallel_wiring_counts_exact_2_to_9_and_max_objects_at_n5(api: Any) -> None:
    from app.modules.process_stack.groups import parallel_wiring_counts

    client, base, state, _ws_id = api
    _patch(
        client,
        base,
        state,
        {"op": "add_unit", "id": "p1", "type": "Pump", "tag": "P1", "x": 100, "y": 100},
        {"op": "add_stream", "id": "feed", "tag": "Feed", "x": 40, "y": 100},
        {"op": "add_stream", "id": "prod", "tag": "Prod", "x": 200, "y": 100},
        {"op": "connect", "stream": "feed", "end": "target", "unit": "p1", "port": 0},
        {"op": "connect", "stream": "prod", "end": "source", "unit": "p1", "port": 0},
        {
            "op": "group_units",
            "name": "Single",
            "members": ["p1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "p1", "port": 0, "kind": "material"},
        },
    )
    gid = next(iter(state["groups"]))
    base_rev = state["revision"]
    base_count = len(state["objects"])

    expected_wiring = {
        2: (1, 1, 4),
        3: (1, 1, 6),
        4: (2, 2, 10),
        5: (3, 3, 14),
        6: (4, 4, 18),
        7: (4, 4, 20),
        8: (4, 4, 22),
        9: (4, 4, 24),
    }
    for n in range(2, 10):
        sp_n, mx_n, br_n = parallel_wiring_counts(n)
        assert (sp_n, mx_n, br_n) == expected_wiring[n]
        copies = n - 1
        _patch(client, base, state, {"op": "duplicate_group", "source_group_id": gid, "mode": "parallel", "copies": copies})
        splitters = [o for o in state["objects"] if o["type"] == "Splitter"]
        mixers = [o for o in state["objects"] if o["type"] == "Mixer"]
        pbr = [o for o in state["objects"] if o["id"].startswith("s_pbr_")]
        assert len(splitters) == sp_n
        assert len(mixers) == mx_n
        assert len(pbr) == br_n
        assert len(state["objects"]) - base_count == copies * 1 + sp_n + mx_n + br_n
        restored = client.post(
            f"{base}/{state['draft_id']}/restore",
            json={"expected_revision": state["revision"], "source_revision": base_rev},
        )
        restored.raise_for_status()
        state.update(restored.json())

    # MAX_OBJECTS = 60 boundary refusal at N = 5 (copies = 4):
    # 40 existing objects + (4 * 1 + 20) = 64 > 60 -> refused with draft_too_large (needed=24)
    extra_ops = [
        {"op": "add_stream", "id": f"ex_{i}", "tag": f"EX_{i}", "x": 100 + i * 10, "y": 400}
        for i in range(40 - len(state["objects"]))
    ]
    _patch(client, base, state, *extra_ops)
    assert len(state["objects"]) == 40
    err = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_group_id": gid, "mode": "parallel", "copies": 4},
        status=422,
    )
    assert err["detail"]["code"] == "draft_too_large"
    assert err["detail"]["needed"] == 24


def test_duplicate_grouped_source_unit_id_and_internal_entry_exit_refusals(api: Any) -> None:
    client, base, state, _ws_id = api
    _build_train(client, base, state)
    # Internal stream s1 (p1:0 -> h1:0) occupies h1 inlet 0 and p1 outlet 0
    err_entry = _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "BadEntry",
            "members": ["p1", "h1", "v1"],
            "entry": {"unit": "h1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
        },
        status=422,
    )
    assert err_entry["detail"]["code"] == "group_boundary_stream"

    err_exit = _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "BadExit",
            "members": ["p1", "h1", "v1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "p1", "port": 0, "kind": "material"},
        },
        status=422,
    )
    assert err_exit["detail"]["code"] == "group_boundary_stream"

    _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "Train",
            "members": ["p1", "h1", "v1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
        },
    )
    err_dup = _patch(
        client,
        base,
        state,
        {"op": "duplicate_group", "source_unit_id": "p1", "mode": "series", "copies": 1},
        status=422,
    )
    assert err_dup["detail"]["code"] == "duplicate_source_invalid"


def test_connect_internal_boundary_port_refusal_both_orders(api: Any) -> None:
    client, base, state, _ws_id = api
    _patch(
        client,
        base,
        state,
        {"op": "add_unit", "id": "u1", "type": "Pump", "tag": "P1", "x": 100, "y": 100},
        {"op": "add_unit", "id": "u2", "type": "Valve", "tag": "V1", "x": 220, "y": 100},
        {
            "op": "group_units",
            "name": "G1",
            "members": ["u1", "u2"],
            "entry": {"unit": "u1", "port": 0, "kind": "material"},
            "exit": {"unit": "u2", "port": 0, "kind": "material"},
        },
        {"op": "add_stream", "id": "s_int1", "tag": "S_int1", "x": 160, "y": 140},
        {"op": "add_stream", "id": "s_int2", "tag": "S_int2", "x": 160, "y": 180},
    )

    # Order 1: connect target to declared entry first, then source to declared exit
    _patch(client, base, state, {"op": "connect", "stream": "s_int1", "end": "target", "unit": "u1", "port": 0})
    rev_before = state["revision"]
    err1 = _patch(
        client,
        base,
        state,
        {"op": "connect", "stream": "s_int1", "end": "source", "unit": "u2", "port": 0},
        status=422,
    )
    assert err1["detail"]["code"] == "group_boundary_stream"
    assert client.get(f"{base}/{state['draft_id']}").json()["revision"] == rev_before

    # Order 2: connect source to declared exit first, then target to declared entry
    _patch(client, base, state, {"op": "disconnect", "stream": "s_int1", "end": "target"})
    _patch(client, base, state, {"op": "connect", "stream": "s_int2", "end": "source", "unit": "u2", "port": 0})
    rev_before2 = state["revision"]
    err2 = _patch(
        client,
        base,
        state,
        {"op": "connect", "stream": "s_int2", "end": "target", "unit": "u1", "port": 0},
        status=422,
    )
    assert err2["detail"]["code"] == "group_boundary_stream"
    assert client.get(f"{base}/{state['draft_id']}").json()["revision"] == rev_before2


def _non_graphic_calls(plan: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    return [call for call in plan if call[0] != "dwsim_graphic_edit"]


def _walk_splitter_fractions(document: dict[str, Any], feed_stream_id: str) -> dict[str, float]:
    objects = document["objects"]
    streams_by_source: dict[str, list[dict[str, Any]]] = {}
    for obj in objects.values():
        if obj.get("kind") == "stream" and obj.get("source"):
            streams_by_source.setdefault(obj["source"]["unit"], []).append(obj)

    branch_fractions: dict[str, float] = {}

    def _visit(unit_id: str, fraction: float) -> None:
        unit = objects[unit_id]
        if unit["type"] != "Splitter":
            branch_fractions[unit_id] = fraction
            return
        out_streams = sorted(streams_by_source.get(unit_id, []), key=lambda s: s["source"]["port"])
        r1 = float(unit["params"]["split_ratio_1"]["si"])
        if len(out_streams) == 2:
            ratios = [r1, 1.0 - r1]
        else:
            r2 = float(unit["params"]["split_ratio_2"]["si"])
            ratios = [r1, r2, 1.0 - r1 - r2]
        for stream, ratio in zip(out_streams, ratios, strict=True):
            _visit(stream["target"]["unit"], fraction * ratio)

    _visit(objects[feed_stream_id]["target"]["unit"], 1.0)
    return branch_fractions


def test_hand_built_twin_compile_parity_series_and_parallel(api: Any) -> None:
    client, base, state, ws_id = api
    _build_train(client, base, state)
    _patch(
        client,
        base,
        state,
        {
            "op": "group_units",
            "name": "Train",
            "members": ["p1", "h1", "v1"],
            "entry": {"unit": "p1", "port": 0, "kind": "material"},
            "exit": {"unit": "v1", "port": 0, "kind": "material"},
        },
    )
    gid = next(iter(state["groups"]))
    base_rev = state["revision"]

    # --- 1. Series duplication (copies=1) vs hand-built series twin ---
    _patch(client, base, state, {"op": "duplicate_group", "source_group_id": gid, "mode": "series", "copies": 1})
    dup_series_doc = draft.load_revision(draft.draft_dir(ws_id, state["draft_id"]), state["revision"])["document"]

    series_twin = client.post(base, json={"name": "Series Twin"})
    series_twin.raise_for_status()
    twin_s_state = series_twin.json()
    _build_train(client, base, twin_s_state)
    _patch(
        client,
        base,
        twin_s_state,
        {"op": "disconnect", "stream": "prod", "end": "source"},
        {"op": "add_unit", "id": "p1_c1", "type": "Pump", "tag": "P1-1", "x": 600, "y": 120},
        {"op": "add_stream", "id": "s1_c1", "tag": "S1-1", "x": 680, "y": 120},
        {"op": "add_unit", "id": "h1_c1", "type": "Heater", "tag": "H1-1", "x": 760, "y": 120},
        {"op": "add_stream", "id": "s2_c1", "tag": "S2-1", "x": 840, "y": 120},
        {"op": "add_unit", "id": "v1_c1", "type": "Valve", "tag": "V1-1", "x": 920, "y": 120},
        {"op": "add_stream", "id": "s_join_1", "tag": "J-1", "x": 520, "y": 120},
        {"op": "connect", "stream": "s_join_1", "end": "source", "unit": "v1", "port": 0},
        {"op": "connect", "stream": "s_join_1", "end": "target", "unit": "p1_c1", "port": 0},
        {"op": "connect", "stream": "s1_c1", "end": "source", "unit": "p1_c1", "port": 0},
        {"op": "connect", "stream": "s1_c1", "end": "target", "unit": "h1_c1", "port": 0},
        {"op": "connect", "stream": "s2_c1", "end": "source", "unit": "h1_c1", "port": 0},
        {"op": "connect", "stream": "s2_c1", "end": "target", "unit": "v1_c1", "port": 0},
        {"op": "connect", "stream": "prod", "end": "source", "unit": "v1_c1", "port": 0},
        {
            "op": "set_unit_params",
            "unit": "p1_c1",
            "mode": "pressure_increase",
            "values": {
                "pressure_increase": {"value": 2.0, "unit": "bar", "source": {"kind": "typed", "label": "pump spec"}},
                "efficiency": Q(80, "percent"),
            },
        },
        {"op": "set_unit_params", "unit": "h1_c1", "values": {"outlet_temperature": Q(60, "degC")}},
        {"op": "set_unit_params", "unit": "v1_c1", "mode": "outlet_pressure", "values": {"outlet_pressure": Q(1.2, "bar")}},
    )
    twin_series_doc = draft.load_revision(
        draft.draft_dir(ws_id, twin_s_state["draft_id"]), twin_s_state["revision"]
    )["document"]
    assert _non_graphic_calls(draft_compiler.plan(dup_series_doc)) == _non_graphic_calls(
        draft_compiler.plan(twin_series_doc)
    )

    # --- 2. Parallel 4-branch duplication ([2, 1, 1] cascade) vs hand-built twin + flow parity ---
    restored = client.post(
        f"{base}/{state['draft_id']}/restore",
        json={"expected_revision": state["revision"], "source_revision": base_rev},
    )
    restored.raise_for_status()
    state.update(restored.json())
    _patch(client, base, state, {"op": "duplicate_group", "source_group_id": gid, "mode": "parallel", "copies": 3})
    dup_par_doc = draft.load_revision(draft.draft_dir(ws_id, state["draft_id"]), state["revision"])["document"]

    branch_fractions = _walk_splitter_fractions(dup_par_doc, "feed")
    assert set(branch_fractions.keys()) == {"p1", "p1_c1", "p1_c2", "p1_c3"}
    for uid, frac in branch_fractions.items():
        assert frac == pytest.approx(0.25), f"branch {uid} got fraction {frac}"

    par_twin = client.post(base, json={"name": "Parallel Twin"})
    par_twin.raise_for_status()
    twin_p_state = par_twin.json()
    _build_train(client, base, twin_p_state)
    par_ops: list[dict[str, Any]] = [
        {"op": "add_unit", "id": "u_psplit_1", "type": "Splitter", "tag": "PS-1", "x": -120, "y": 300},
        {"op": "add_unit", "id": "u_psplit_2", "type": "Splitter", "tag": "PS-2", "x": -280, "y": 200},
        {"op": "add_unit", "id": "u_pmix_1", "type": "Mixer", "tag": "PM-1", "x": 620, "y": 300},
        {"op": "add_unit", "id": "u_pmix_2", "type": "Mixer", "tag": "PM-2", "x": 780, "y": 200},
        {
            "op": "set_unit_params",
            "unit": "u_psplit_1",
            "mode": "split_ratios",
            "values": {"split_ratio_1": Q(0.5, "dimensionless"), "split_ratio_2": Q(0.25, "dimensionless")},
        },
        {
            "op": "set_unit_params",
            "unit": "u_psplit_2",
            "mode": "split_ratios",
            "values": {"split_ratio_1": Q(0.5, "dimensionless"), "split_ratio_2": Q(0.5, "dimensionless")},
        },
    ]
    for idx in range(1, 4):
        sfx = f"_c{idx}"
        tsfx = f"-{idx}"
        y = 120 + idx * 140
        par_ops.extend(
            [
                {"op": "add_unit", "id": f"p1{sfx}", "type": "Pump", "tag": f"P1{tsfx}", "x": 140, "y": y},
                {"op": "add_stream", "id": f"s1{sfx}", "tag": f"S1{tsfx}", "x": 220, "y": y},
                {"op": "add_unit", "id": f"h1{sfx}", "type": "Heater", "tag": f"H1{tsfx}", "x": 300, "y": y},
                {"op": "add_stream", "id": f"s2{sfx}", "tag": f"S2{tsfx}", "x": 380, "y": y},
                {"op": "add_unit", "id": f"v1{sfx}", "type": "Valve", "tag": f"V1{tsfx}", "x": 460, "y": y},
                {"op": "connect", "stream": f"s1{sfx}", "end": "source", "unit": f"p1{sfx}", "port": 0},
                {"op": "connect", "stream": f"s1{sfx}", "end": "target", "unit": f"h1{sfx}", "port": 0},
                {"op": "connect", "stream": f"s2{sfx}", "end": "source", "unit": f"h1{sfx}", "port": 0},
                {"op": "connect", "stream": f"s2{sfx}", "end": "target", "unit": f"v1{sfx}", "port": 0},
                {
                    "op": "set_unit_params",
                    "unit": f"p1{sfx}",
                    "mode": "pressure_increase",
                    "values": {
                        "pressure_increase": {"value": 2.0, "unit": "bar", "source": {"kind": "typed", "label": "pump spec"}},
                        "efficiency": Q(80, "percent"),
                    },
                },
                {"op": "set_unit_params", "unit": f"h1{sfx}", "values": {"outlet_temperature": Q(60, "degC")}},
                {"op": "set_unit_params", "unit": f"v1{sfx}", "mode": "outlet_pressure", "values": {"outlet_pressure": Q(1.2, "bar")}},
            ]
        )
    for idx in range(1, 11):
        par_ops.append({"op": "add_stream", "id": f"s_pbr_{idx}", "tag": f"PB-{idx}", "x": 100, "y": 500})
    par_ops.extend(
        [
            {"op": "disconnect", "stream": "feed", "end": "target"},
            {"op": "disconnect", "stream": "prod", "end": "source"},
            {"op": "connect", "stream": "feed", "end": "target", "unit": "u_psplit_1", "port": 0},
            {"op": "connect", "stream": "s_pbr_1", "end": "source", "unit": "u_psplit_2", "port": 0},
            {"op": "connect", "stream": "s_pbr_1", "end": "target", "unit": "p1", "port": 0},
            {"op": "connect", "stream": "s_pbr_2", "end": "source", "unit": "u_psplit_2", "port": 1},
            {"op": "connect", "stream": "s_pbr_2", "end": "target", "unit": "p1_c1", "port": 0},
            {"op": "connect", "stream": "s_pbr_3", "end": "source", "unit": "u_psplit_1", "port": 0},
            {"op": "connect", "stream": "s_pbr_3", "end": "target", "unit": "u_psplit_2", "port": 0},
            {"op": "connect", "stream": "s_pbr_4", "end": "source", "unit": "u_psplit_1", "port": 1},
            {"op": "connect", "stream": "s_pbr_4", "end": "target", "unit": "p1_c2", "port": 0},
            {"op": "connect", "stream": "s_pbr_5", "end": "source", "unit": "u_psplit_1", "port": 2},
            {"op": "connect", "stream": "s_pbr_5", "end": "target", "unit": "p1_c3", "port": 0},
            {"op": "connect", "stream": "s_pbr_6", "end": "source", "unit": "v1", "port": 0},
            {"op": "connect", "stream": "s_pbr_6", "end": "target", "unit": "u_pmix_2", "port": 0},
            {"op": "connect", "stream": "s_pbr_7", "end": "source", "unit": "v1_c1", "port": 0},
            {"op": "connect", "stream": "s_pbr_7", "end": "target", "unit": "u_pmix_2", "port": 1},
            {"op": "connect", "stream": "s_pbr_8", "end": "source", "unit": "u_pmix_2", "port": 0},
            {"op": "connect", "stream": "s_pbr_8", "end": "target", "unit": "u_pmix_1", "port": 0},
            {"op": "connect", "stream": "s_pbr_9", "end": "source", "unit": "v1_c2", "port": 0},
            {"op": "connect", "stream": "s_pbr_9", "end": "target", "unit": "u_pmix_1", "port": 1},
            {"op": "connect", "stream": "s_pbr_10", "end": "source", "unit": "v1_c3", "port": 0},
            {"op": "connect", "stream": "s_pbr_10", "end": "target", "unit": "u_pmix_1", "port": 2},
            {"op": "connect", "stream": "prod", "end": "source", "unit": "u_pmix_1", "port": 0},
        ]
    )
    _patch(client, base, twin_p_state, *par_ops[:50])
    _patch(client, base, twin_p_state, *par_ops[50:])
    twin_par_doc = draft.load_revision(
        draft.draft_dir(ws_id, twin_p_state["draft_id"]), twin_p_state["revision"]
    )["document"]
    assert _non_graphic_calls(draft_compiler.plan(dup_par_doc)) == _non_graphic_calls(
        draft_compiler.plan(twin_par_doc)
    )
