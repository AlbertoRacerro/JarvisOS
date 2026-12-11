"""Tests for Spec 407 — FLOWSHEET-SEGMENT-PROFILES-1."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes import broker_mcp
from app.modules.agents.hermes.knowledge_read_tool import dispatch_knowledge_read_tool
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    CapabilityGrantRef,
    CapabilityScope,
    StructuredToolCall,
)
from app.modules.process_stack import draft, segment_profiles
from app.modules.process_stack.draft_models import (
    AddStream,
    AddUnit,
    Connect,
    SetThermo,
)
from tests.plumbing_170_support import new_workspace

REV = "3:" + "b" * 16


def _stream(
    sid: str,
    tag: str,
    source: str | None = None,
    target: str | None = None,
    source_port: int = 0,
    target_port: int = 0,
) -> dict[str, Any]:
    return {
        "id": sid,
        "kind": "stream",
        "type": "MaterialStream",
        "tag": tag,
        "source": {"unit": source, "port": source_port} if source else None,
        "target": {"unit": target, "port": target_port} if target else None,
        "spec": {},
    }


def _unit(uid: str, unit_type: str, tag: str) -> dict[str, Any]:
    return {"id": uid, "kind": "unit", "type": unit_type, "tag": tag, "params": {}}


def _stream_result(
    temp_k: float,
    pres_pa: float,
    vapor: float = 0.0,
) -> dict[str, Any]:
    return {
        "mass_flow_kg_s": 0.02,
        "temperature_K": temp_k,
        "pressure_Pa": pres_pa,
        "vapor_fraction": vapor,
        "mass_fractions": {"Water": 1.0},
        "molar_flow_mol_s": 1.1,
    }


def _culture(
    *,
    o2: float | None = None,
    ph: float | None = None,
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    if o2 is not None:
        values["dissolved_o2"] = {"si": o2, "display": {"value": o2, "unit": "mg/L"}}
    if ph is not None:
        values["ph"] = {"si": ph, "display": {"value": ph, "unit": "1"}}
    return {"status": "completed", "density_kg_m3": 1000.0, "values": values}


def _serial_document() -> dict[str, Any]:
    objects = [
        _stream("s1", "S1", source=None, target="u1"),
        _unit("u1", "PhotobioreactorT1", "PBR-1"),
        _stream("s2", "S2", source="u1", target="u2"),
        _unit("u2", "PhotobioreactorT1", "PBR-2"),
        _stream("s3", "S3", source="u2", target="u3"),
        _unit("u3", "SpecifiedSeparator", "SEP-1"),
        _stream("s4", "S4", source="u3", target=None),
    ]
    return {
        "name": "serial",
        "compounds": ["Water"],
        "property_package": "NRTL",
        "objects": {obj["id"]: obj for obj in objects},
    }


def test_serial_flowsheet_ordering_and_worst_points() -> None:
    """AC1: Serial flowsheet ordered 1..N with exact worst_points and 'segment N of the flowsheet'."""
    doc = _serial_document()
    run = {
        "run_id": "a" * 32,
        "action": "run",
        "status": "completed",
        "draft_revision": REV,
        "streams": {
            "S1": _stream_result(temp_k=293.15, pres_pa=200000.0),  # 20 °C, 2.0 bar
            "S2": _stream_result(temp_k=298.15, pres_pa=180000.0),  # 25 °C, 1.8 bar
            "S3": _stream_result(temp_k=308.15, pres_pa=150000.0),  # 35 °C, 1.5 bar
            "S4": _stream_result(temp_k=301.15, pres_pa=120000.0),  # 28 °C, 1.2 bar
        },
        "units": {
            "PBR-1": {"owner": "jarvis_bio", "calculated": True, "reported": {}},
            "PBR-2": {"owner": "jarvis_bio", "calculated": True, "reported": {}},
            "SEP-1": {"owner": "jarvis_bio", "calculated": True, "reported": {}},
        },
        "culture": {
            "S1": _culture(o2=8.0, ph=7.0),
            "S2": _culture(o2=18.5, ph=8.8),  # worst pH deviation: |8.8 - 7.0| = 1.8
            "S3": _culture(o2=24.5, ph=7.4),  # worst gas_buildup: 24.5 mg/L, worst T: 35 °C
            "S4": _culture(o2=10.0, ph=6.5),  # worst pressure: 1.2 bar
        },
    }

    profile = segment_profiles.build_segment_profiles(run, doc)
    assert profile["results_label"] == "current"
    assert profile["segment_count"] == 4
    assert profile["has_recycle"] is False
    assert [s["stream_tag"] for s in profile["segments"]] == ["S1", "S2", "S3", "S4"]
    assert [s["segment_index"] for s in profile["segments"]] == [1, 2, 3, 4]
    assert [s["segment_label"] for s in profile["segments"]] == [
        "segment 1 of the flowsheet",
        "segment 2 of the flowsheet",
        "segment 3 of the flowsheet",
        "segment 4 of the flowsheet",
    ]

    wp = profile["worst_points"]
    assert wp["gas_buildup"]["status"] == "available"
    assert list(wp["gas_buildup"]["by_basis"]) == ["dissolved_o2"]
    gas = wp["gas_buildup"]["by_basis"]["dissolved_o2"]
    assert gas["segment_index"] == 3
    assert gas["segment_label"] == "segment 3 of the flowsheet"
    assert gas["stream_tag"] == "S3"
    assert "segment 3 of the flowsheet" in wp["gas_buildup"]["summary"]

    assert wp["ph"]["status"] == "available"
    assert wp["ph"]["segment_index"] == 2
    assert wp["ph"]["segment_label"] == "segment 2 of the flowsheet"
    assert wp["ph"]["stream_tag"] == "S2"
    assert wp["ph"]["min_ph"] == pytest.approx(6.5)
    assert wp["ph"]["max_ph"] == pytest.approx(8.8)
    assert "segment 2 of the flowsheet" in wp["ph"]["summary"]

    assert wp["temperature"]["status"] == "available"
    assert wp["temperature"]["segment_index"] == 3
    assert wp["temperature"]["segment_label"] == "segment 3 of the flowsheet"
    assert wp["temperature"]["stream_tag"] == "S3"
    assert "segment 3 of the flowsheet" in wp["temperature"]["summary"]

    assert wp["pressure"]["status"] == "available"
    assert wp["pressure"]["segment_index"] == 4
    assert wp["pressure"]["segment_label"] == "segment 4 of the flowsheet"
    assert wp["pressure"]["stream_tag"] == "S4"
    assert wp["pressure"]["delta_from_inlet"] == pytest.approx(-0.8, abs=1e-6)
    assert "segment 4 of the flowsheet" in wp["pressure"]["summary"]


def test_recycle_unit_and_closed_loop_terminate_deterministically() -> None:
    """AC2: Recycle units and feedless closed loops terminate with has_recycle=True and unique indices."""
    # Case 1: Flowsheet with a Recycle unit
    recycle_objects = [
        _stream("f", "FEED", source=None, target="mix"),
        _unit("mix", "Mixer", "MIX-1"),
        _stream("m_out", "MIX_OUT", source="mix", target="pbr"),
        _unit("pbr", "PhotobioreactorT1", "PBR-1"),
        _stream("p_out", "PBR_OUT", source="pbr", target="sep"),
        _unit("sep", "SpecifiedSeparator", "SEP-1"),
        _stream("prod", "PROD", source="sep", target=None, source_port=0),
        _stream("rec_in", "REC_IN", source="sep", target="rec", source_port=1),
        _unit("rec", "Recycle", "REC-1"),
        _stream("rec_out", "REC_OUT", source="rec", target="mix", target_port=1),
    ]
    recycle_doc = {
        "name": "recycle",
        "compounds": ["Water"],
        "property_package": "NRTL",
        "objects": {obj["id"]: obj for obj in recycle_objects},
    }
    recycle_run = {
        "run_id": "b" * 32,
        "action": "run",
        "status": "completed",
        "draft_revision": REV,
        "streams": {
            s["tag"]: _stream_result(temp_k=298.15, pres_pa=101325.0, vapor=0.05)
            for s in recycle_objects
            if s["kind"] == "stream"
        },
        "units": {},
        "culture": {},
    }
    prof = segment_profiles.build_segment_profiles(recycle_run, recycle_doc)
    assert prof["has_recycle"] is True
    assert prof["segment_count"] == 6
    tags = [s["stream_tag"] for s in prof["segments"]]
    assert tags[0] == "FEED"
    assert len(set(tags)) == 6
    assert [s["segment_index"] for s in prof["segments"]] == [1, 2, 3, 4, 5, 6]
    # Fallback to vapor_fraction when dissolved_o2 is absent
    assert list(prof["worst_points"]["gas_buildup"]["by_basis"]) == ["vapor_fraction"]

    # Case 2: Closed loop with NO external feed and NO Recycle unit
    loop_objects = [
        _unit("u1", "Heater", "H-1"),
        _unit("u2", "Cooler", "C-1"),
        _stream("l1", "LOOP_B", source="u1", target="u2"),
        _stream("l2", "LOOP_A", source="u2", target="u1"),
    ]
    loop_doc = {
        "name": "closed_loop",
        "compounds": ["Water"],
        "property_package": "NRTL",
        "objects": {obj["id"]: obj for obj in loop_objects},
    }
    loop_run = {
        "run_id": "c" * 32,
        "action": "run",
        "status": "completed",
        "draft_revision": REV,
        "streams": {
            "LOOP_A": _stream_result(temp_k=300.0, pres_pa=101325.0),
            "LOOP_B": _stream_result(temp_k=310.0, pres_pa=100000.0),
        },
        "units": {},
        "culture": {},
    }
    loop_prof = segment_profiles.build_segment_profiles(loop_run, loop_doc)
    assert loop_prof["has_recycle"] is True
    assert loop_prof["segment_count"] == 2
    assert [s["stream_tag"] for s in loop_prof["segments"]] == ["LOOP_A", "LOOP_B"]


def test_missing_ph_o2_and_not_solved_report_unavailable() -> None:
    """AC3: Missing pH/O2 or not_solved runs report status='unavailable' instead of fabricating 0."""
    doc = _serial_document()

    # Converged run without culture pH/O2 and with non-finite/missing vapor_fraction
    partial_run = {
        "run_id": "d" * 32,
        "action": "run",
        "status": "completed",
        "draft_revision": REV,
        "streams": {
            "S1": {"mass_flow_kg_s": 0.1, "temperature_K": 298.15, "pressure_Pa": 101325.0},
            "S2": {"mass_flow_kg_s": 0.1, "temperature_K": 299.15, "pressure_Pa": 100325.0},
            "S3": {"mass_flow_kg_s": 0.1, "temperature_K": 300.15, "pressure_Pa": 99325.0},
            "S4": {"mass_flow_kg_s": 0.1, "temperature_K": 297.15, "pressure_Pa": 98325.0},
        },
        "units": {},
        "culture": {},
    }
    prof_partial = segment_profiles.build_segment_profiles(partial_run, doc)
    assert prof_partial["worst_points"]["gas_buildup"]["status"] == "unavailable"
    assert prof_partial["worst_points"]["ph"]["status"] == "unavailable"
    assert prof_partial["worst_points"]["temperature"]["status"] == "available"
    assert prof_partial["worst_points"]["pressure"]["status"] == "available"

    # Validated (not_solved) run
    not_solved_run = {
        "run_id": "e" * 32,
        "action": "validate",
        "status": "validated",
        "draft_revision": REV,
        "streams": {},
        "units": {},
    }
    prof_unsolved = segment_profiles.build_segment_profiles(not_solved_run, doc)
    assert prof_unsolved["results_label"] == "not_solved"
    for key in ("gas_buildup", "ph", "temperature", "pressure"):
        assert prof_unsolved["worst_points"][key]["status"] == "unavailable"
        assert prof_unsolved["worst_points"][key]["reason"]


def test_results_profiles_and_hermes_flowsheet_profiles_view(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AC4: results response and Hermes jarvis_knowledge_read(view='flowsheet_profiles') match without schema expansion."""
    data_root = tmp_path / "jarvis_data"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    initialize_database()

    # Check MCP schema has zero new properties and includes flowsheet_profiles in enum
    knowledge_tool = next(t for t in broker_mcp._TOOLS if t["name"] == "jarvis_knowledge_read")
    schema_props = knowledge_tool["inputSchema"]["properties"]
    assert "flowsheet_profiles" in schema_props["view"]["enum"]
    assert "draft_id" in schema_props and "job_id" in schema_props

    workspace_id = new_workspace()
    state = draft.create_draft(workspace_id, "profiles route")
    state = draft.patch(
        workspace_id,
        state["draft_id"],
        state["revision"],
        [
            SetThermo(op="set_thermo", compounds=["Water"], property_package="NRTL"),
            AddUnit(op="add_unit", id="u1", type="Heater", tag="H-1", x=100, y=0),
            AddStream(op="add_stream", id="s1", tag="S1", x=0, y=0),
            AddStream(op="add_stream", id="s2", tag="S2", x=200, y=0),
            Connect(op="connect", stream="s1", end="target", unit="u1", port=0),
            Connect(op="connect", stream="s2", end="source", unit="u1", port=0),
        ],
    )
    directory = draft.draft_dir(workspace_id, state["draft_id"])
    run_id = "f" * 32
    run = {
        "run_id": run_id,
        "action": "run",
        "status": "completed",
        "draft_revision": state["revision"],
        "started_at": "2026-01-01T00:00:00+00:00",
        "streams": {
            "S1": _stream_result(temp_k=293.15, pres_pa=150000.0, vapor=0.0),
            "S2": _stream_result(temp_k=323.15, pres_pa=130000.0, vapor=0.12),
        },
        "units": {"H-1": {"calculated": True, "reported": {}}},
        "culture": {},
    }
    draft.record_run(directory, run)

    client = TestClient(app)
    resp = client.get(
        f"/workspaces/{workspace_id}/process/drafts/{state['draft_id']}/runs/{run_id}/results"
    )
    assert resp.status_code == 200, resp.text
    http_body = resp.json()["profiles"]
    assert http_body["segment_count"] == 2
    assert http_body["worst_points"]["temperature"]["segment_label"] == "segment 2 of the flowsheet"
    assert http_body["worst_points"]["pressure"]["segment_label"] == "segment 2 of the flowsheet"
    gas_vf = http_body["worst_points"]["gas_buildup"]["by_basis"]["vapor_fraction"]
    assert gas_vf["segment_label"] == "segment 2 of the flowsheet"
    assert http_body["worst_points"]["ph"]["status"] == "unavailable"

    # The separate profiles route is gone
    assert (
        client.get(
            f"/workspaces/{workspace_id}/process/drafts/{state['draft_id']}/runs/{run_id}/profiles"
        ).status_code
        == 404
    )

    # Hermes jarvis_knowledge_read(view="flowsheet_profiles")
    now = datetime.now(UTC)
    session = AgentSessionRef(
        jarvis_thread_id="thread-407",
        hermes_session_id="hermes-407",
        profile_id="isaac",
        workspace_id=workspace_id,
        generation=1,
        upstream_revision="2bd378ed1b8d6bf2192cb26e0a55ff3091e6bd19",
    )
    grant = CapabilityGrantRef(
        grant_id="grant-407",
        capability_id="jarvis.knowledge_read",
        issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=workspace_id, jarvis_thread_id="thread-407"),
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(minutes=10),
    )
    call = StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.knowledge_read",
        grant_id="grant-407",
        correlation_id="corr-407",
        session_ref=session,
        arguments={
            "grant_id": "grant-407",
            "view": "flowsheet_profiles",
            "draft_id": state["draft_id"],
            "job_id": run_id,
        },
        requested_at=now,
        deadline_at=now + timedelta(seconds=30),
    )
    res, err = dispatch_knowledge_read_tool(call, workspace_id, "read_error", grant=grant)
    assert res is not None, err
    assert res["view"] == "flowsheet_profiles"
    assert res["segment_count"] == http_body["segment_count"]
    assert res["worst_points"] == http_body["worst_points"]
    assert res["segments"] == http_body["segments"]


def test_worst_points_group_by_basis_and_unit() -> None:
    """454: O2 and vapor fraction never share a worst point; T/P with mixed units are unavailable with a reason."""
    doc = _serial_document()
    base = {"run_id": "1" * 32, "action": "run", "status": "completed", "draft_revision": REV, "units": {}}

    # S1/S2 carry dissolved O2; S3/S4 only vapor fraction. The vapor fraction 0.9 is numerically below O2 values.
    mixed = {
        **base,
        "streams": {
            "S1": _stream_result(293.15, 200000.0, vapor=0.1),
            "S2": _stream_result(298.15, 180000.0, vapor=0.2),
            "S3": _stream_result(308.15, 150000.0, vapor=0.9),
            "S4": _stream_result(301.15, 120000.0, vapor=0.3),
        },
        "culture": {"S1": _culture(o2=8.0), "S2": _culture(o2=18.0)},
    }
    by_basis = segment_profiles.build_segment_profiles(mixed, doc)["worst_points"]["gas_buildup"]["by_basis"]
    assert set(by_basis) == {"dissolved_o2", "vapor_fraction"}
    assert by_basis["dissolved_o2"]["stream_tag"] == "S2" and by_basis["dissolved_o2"]["value"] == pytest.approx(18.0)
    assert by_basis["dissolved_o2"]["unit"] == "mg/L"
    assert by_basis["vapor_fraction"]["stream_tag"] == "S3" and by_basis["vapor_fraction"]["value"] == pytest.approx(0.9)

    # Mixed units for T and P: the stream results carry their own unit, so build the profile from segments directly.
    def seg(idx: int, t_unit: str, p_unit: str) -> dict[str, Any]:
        q = lambda v, u: {"value": v, "unit": u, "status": "available", "reason": None}  # noqa: E731
        return {
            "segment_index": idx, "segment_label": f"segment {idx} of the flowsheet", "stream_tag": f"S{idx}",
            "from_unit": None, "to_unit": None,
            "gas_buildup": {"value": None, "unit": None, "basis": "unavailable", "status": "unavailable", "reason": "x"},
            "ph": {"value": None, "unit": None, "status": "unavailable", "reason": "x"},
            "temperature": q(300.0 + idx, t_unit), "pressure": q(100000.0 + idx, p_unit),
        }

    worst = segment_profiles._build_worst_points([seg(1, "K", "Pa"), seg(2, "degC", "bar")], "current")
    for key in ("temperature", "pressure"):
        assert worst[key]["status"] == "unavailable"
        assert "different units" in worst[key]["reason"]
    same = segment_profiles._build_worst_points([seg(1, "K", "Pa"), seg(2, "K", "Pa")], "current")
    assert same["temperature"]["status"] == "available" and same["pressure"]["status"] == "available"


def test_results_response_profiles_belong_to_their_own_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """454: two runs on one draft never mix profiles; unsolved run carries the backend reason."""
    data_root = tmp_path / "jarvis_data"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    initialize_database()
    workspace_id = new_workspace()
    state = draft.create_draft(workspace_id, "two runs")
    state = draft.patch(
        workspace_id,
        state["draft_id"],
        state["revision"],
        [
            SetThermo(op="set_thermo", compounds=["Water"], property_package="NRTL"),
            AddUnit(op="add_unit", id="u1", type="Heater", tag="H-1", x=100, y=0),
            AddStream(op="add_stream", id="s1", tag="S1", x=0, y=0),
            AddStream(op="add_stream", id="s2", tag="S2", x=200, y=0),
            Connect(op="connect", stream="s1", end="target", unit="u1", port=0),
            Connect(op="connect", stream="s2", end="source", unit="u1", port=0),
        ],
    )
    directory = draft.draft_dir(workspace_id, state["draft_id"])

    def run(run_id: str, t1: float, t2: float) -> dict[str, Any]:
        return {
            "run_id": run_id, "action": "run", "status": "completed", "draft_revision": state["revision"],
            "started_at": "2026-01-01T00:00:00+00:00",
            "streams": {"S1": _stream_result(t1, 150000.0), "S2": _stream_result(t2, 130000.0)},
            "units": {"H-1": {"calculated": True, "reported": {}}}, "culture": {},
        }

    draft.record_run(directory, run("a" * 32, 293.15, 323.15))
    draft.record_run(directory, run("b" * 32, 350.15, 300.15))
    draft.record_run(directory, {
        "run_id": "c" * 32, "action": "validate", "status": "validated", "draft_revision": state["revision"],
        "started_at": "2026-01-01T00:00:00+00:00", "streams": {}, "units": {},
    })

    a = draft.run_results(workspace_id, state["draft_id"], "a" * 32)
    b = draft.run_results(workspace_id, state["draft_id"], "b" * 32)
    assert a["profiles"]["run_id"] == a["run_id"] == "a" * 32
    assert b["profiles"]["run_id"] == b["run_id"] == "b" * 32
    assert a["profiles"]["worst_points"]["temperature"]["stream_tag"] == "S2"
    assert b["profiles"]["worst_points"]["temperature"]["stream_tag"] == "S1"
    assert a["profiles"]["worst_points"]["temperature"]["value"] != b["profiles"]["worst_points"]["temperature"]["value"]

    unsolved = draft.run_results(workspace_id, state["draft_id"], "c" * 32)["profiles"]
    assert unsolved["results_label"] == "not_solved"
    for key in ("gas_buildup", "ph", "temperature", "pressure"):
        assert unsolved["worst_points"][key]["status"] == "unavailable"
        assert "not solved" in unsolved["worst_points"][key]["reason"]
