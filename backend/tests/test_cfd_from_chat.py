"""The chat sets up a tube study and a mesh through the same owners as the Design page."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes import cfd_steps, generic_cfd_tool
from app.modules.agents.hermes.refusals import take_refusal
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.workspaces import design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_mesh_setup import SPEC, _mapping

HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-12-25T00:00:00+00:00", "test meminfo", "test disk")
TUBE = {"spec_version": "bluecad_geometry_spec_v0_1", "parts": [
    {"part_id": "tube", "kind": "tube_run", "params": {"outer_d": 50.0, "wall_t": 2.0, "length": 2600.0}}]}


@pytest.fixture(autouse=True)
def _host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def _call(op: str, **arguments) -> StructuredToolCall:
    name = "jarvis.generic_cfd_read" if op in cfd_steps.READ_OPS else "jarvis.generic_cfd_act"
    now = datetime.now(UTC)
    return StructuredToolCall(call_id=f"call-{op}", capability_id=name, grant_id="grant", arguments={"op": op, **arguments},
                              correlation_id="turn", requested_at=now, deadline_at=now + timedelta(minutes=5))


def _ask(workspace_id: str, op: str, **arguments):
    call = _call(op, **arguments)
    run = generic_cfd_tool.dispatch_generic_cfd_read_tool if op in cfd_steps.READ_OPS else generic_cfd_tool.dispatch_generic_cfd_act_tool
    result, error = run(call, workspace_id, "")
    return result, error, take_refusal(call.call_id)


def _part(client: TestClient, slug: str, spec: dict) -> tuple[str, str, str]:
    project_id, base, component_id = _project(client, slug)
    _add_candidate(project_id, "native-a", spec)
    _attach(client, base, project_id, component_id, "geometry", candidate_id="native-a")
    return project_id, base, component_id


def test_tube_study_is_set_changed_and_run_from_the_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _part(client, "cfd-chat-tube", TUBE)
        parts, _, _ = _ask(project_id, "list_parts")
        assert parts["parts"][0]["component_id"] == component_id and parts["parts"][0]["inner_diameter_m"] == pytest.approx(0.046)

        saved, error, why = _ask(project_id, "set_tube_study", study={"mean_velocity_m_s": "0.45", "mesh_level": -2})
        assert error == "" and why is None and saved["previous"] is None
        contract = saved["study"]["contract"]
        assert contract["turbulence_model"] == "kOmegaSST" and contract["wall_treatment"] == "low_re_resolved"
        # Only the velocity is named: the rest of the study stays, and the old one is told.
        saved, _, _ = _ask(project_id, "set_tube_study", run_id="none", settings={"flow_rate_m3_s": 5e-4})
        assert saved["study"]["contract"]["mesh_level"] == -2
        assert saved["study"]["contract"]["inlet"]["mean_velocity_m_s"] is None
        assert saved["previous"]["inlet"]["mean_velocity_m_s"] == 0.45
        # The page shows the same study.
        assert client.get(f"{base}/{component_id}/cfd-study-templates").json()[0]["contract"]["mesh_level"] == -2

        started = []
        monkeypatch.setattr(case_runs, "start_run", lambda *args, **kwargs: started.append((args, kwargs)) or {
            "run_id": "run-1", "state": "queued", "contract": {"long": 1}})
        run, _, _ = _ask(project_id, "start_tube_run")
        assert run["run"] == {"run_id": "run-1", "state": "queued"} and started[0][0][6] == 4


def test_a_refused_study_says_why() -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, _, component_id = _part(client, "cfd-chat-refused", TUBE)
        result, error, why = _ask(project_id, "set_tube_study", study={"regime": "laminar", "mean_velocity_m_s": 1.0})
        assert result is None and error == "invalid_arguments" and "laminar regime requested at Re" in why
        _, _, why = _ask(project_id, "set_tube_study", study={"inlet_velocity": 1.0})
        assert why.startswith("study has no inlet_velocity") and "mean_velocity_m_s" in why
        _, _, why = _ask(project_id, "set_tube_study", study={"mean_velocity_m_s": 0.06})
        assert "between laminar and turbulent" in why
        _, _, why = _ask(project_id, "set_tube_study", study={"mesh_level": 0})
        assert why.startswith("say how fast")
        _, error, why = _ask(project_id, "set_tube_study", component_id="missing", study={"mean_velocity_m_s": 1.0})
        assert error == "component_not_found" and component_id in why
        result, error, why = _ask(project_id, "start_tube_run", regime="laminar")
        assert result is None and error == "conflict" and "No saved laminar study" in why
        _, _, why = _ask(project_id, "start_tube_run", regime="laminar", speed=3)
        assert why == "start_tube_run does not take speed: it takes component_id, processors, regime"


def test_mesh_of_a_filled_body_is_set_from_the_chat() -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, _, component_id = _part(client, "cfd-chat-mesh", SPEC)
        parts, _, _ = _ask(project_id, "list_parts")
        assert parts["parts"][0]["kind"].startswith("not one smooth tube")
        read, error, _ = _ask(project_id, "get_mesh", component_id=component_id)
        assert error == "" and read["setup"] is None
        mapping = _mapping(read["faces"])
        mapping.pop("candidate_digest")
        saved, error, why = _ask(project_id, "set_mesh", mesh={"mapping": mapping, "settings": {"surfaceLevel": [3, 3]}})
        assert error == "" and why is None
        assert saved["mesh"]["settings"]["sources"]["surfaceLevel"] == "chat"
        # A later word on one setting keeps the faces and the other setting.
        saved, error, _ = _ask(project_id, "set_mesh", mesh={"settings": {"nCellsBetweenLevels": 2}})
        assert error == "" and saved["mesh"]["settings"]["values"] == {"surfaceLevel": [3, 3], "nCellsBetweenLevels": 2}
        assert saved["mesh"]["mapping"]["inlet"]["faces"] == mapping["inlet"]["faces"]


def test_waiting_for_a_run_stops_when_it_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    states = iter(["running", "running", "finished"])
    monkeypatch.setattr(cfd_steps.time, "sleep", lambda _seconds: None)
    done = cfd_steps._wait(lambda: {"run_id": "r", "state": next(states)}, 60)
    assert done == {"run_id": "r", "state": "finished"}
    with pytest.raises(cfd_steps.StepRefused):
        cfd_steps._wait(lambda: {}, 600)


def test_the_tool_names_every_field_a_study_takes() -> None:
    from app.modules.agents.hermes import broker_mcp

    assert set(broker_mcp._TUBE_STUDY_FIELDS) == set(cfd_steps.STUDY_FIELDS)


def test_the_solver_the_chat_hears_about_is_the_one_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.bluecad.registry import ToolRegistryError
    from app.modules.engineering import operator_service

    asked = []
    monkeypatch.setattr(operator_service, "resolve_tool", lambda tool_id: asked.append(tool_id))
    assert operator_service._flow_solver().state == "available"
    assert asked == ["openfoam_blockmesh", "openfoam_checkmesh", "openfoam_simplefoam"]

    def missing(tool_id: str) -> None:
        raise ToolRegistryError("TOOL_DISABLED", "off", {})

    monkeypatch.setattr(operator_service, "resolve_tool", missing)
    assert operator_service._flow_solver().reason_code == "TOOL_DISABLED"
