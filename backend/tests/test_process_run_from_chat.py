"""The chat edits the flowsheet, runs it with the page's own solve and reads the results; Stop reaches the solve."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.database import initialize_database
from app.modules.agents.hermes import process_run
from app.modules.agents.hermes.supervisor import UPSTREAM_REVISION, dispatch_tool, refusal_message
from app.modules.agents.hermes.worker_shim import Worker
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import AddStream
from app.modules.workspace_actions import service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
from tests.test_process_solver_console_210 import env  # noqa: F401 - the fixture drives a real background solve

SESSION = AgentSessionRef(jarvis_thread_id="thread-run", hermes_session_id="hermes-run", profile_id="default",
                          workspace_id="workspace-run", generation=1, upstream_revision=UPSTREAM_REVISION)


def _ids(base: str) -> tuple[str, str]:
    parts = base.split("/")
    return parts[2], parts[-1]


def test_run_returns_the_results_of_the_same_solve_the_page_lists(env: Any) -> None:  # noqa: F811
    client, base, state, _loop = env
    workspace_id, draft_id = _ids(base)
    result = process_run.solve_and_read(workspace_id, draft_id, state["revision"], stopped=lambda: False)
    assert result["state"] == "converged", result
    assert [row["run_id"] for row in client.get(f"{base}/solves").json()] == [result["run_id"]]
    assert all(isinstance(value, str) for row in result["streams"].values()
               for key, value in row.items() if key in {"temperature", "pressure", "mass_flow"})


def test_stopping_the_answer_stops_the_solve(env: Any) -> None:  # noqa: F811
    client, base, state, loop = env
    workspace_id, draft_id = _ids(base)
    loop.hold(2)
    halt = threading.Event()
    done: list[dict[str, Any]] = []
    thread = threading.Thread(target=lambda: done.append(
        process_run.solve_and_read(workspace_id, draft_id, state["revision"], stopped=halt.is_set)))
    thread.start()
    assert loop.entered[2].wait(20)
    halt.set()
    thread.join(20)
    assert done and done[0]["state"] == "stopped"
    assert client.get(f"{base}/solves/{done[0]['run_id']}").json()["state"] in {"stopping", "finished"}
    loop.gates[2].set()


def test_a_run_that_cannot_start_says_why(env: Any) -> None:  # noqa: F811
    _client, base, _state, _loop = env
    workspace_id, draft_id = _ids(base)
    result = process_run.solve_and_read(workspace_id, draft_id, "not-a-revision", stopped=lambda: False)
    assert result["state"] == "not_run" and result["reason"]


def _with_stream(workspace_id: str, draft_id: str, revision: str) -> dict[str, Any]:
    return draft.patch(workspace_id, draft_id, revision, [AddStream(op="add_stream", id="extra", tag="EXTRA", x=0, y=0)])


def test_a_run_on_an_older_revision_is_refused_not_reported_as_current(env: Any) -> None:  # noqa: F811
    client, base, state, _loop = env
    workspace_id, draft_id = _ids(base)
    moved = _with_stream(workspace_id, draft_id, state["revision"])
    result = process_run.solve_and_read(workspace_id, draft_id, state["revision"], stopped=lambda: False)
    assert result["state"] == "not_run" and moved["revision"] in result["reason"]
    current = process_run.solve_and_read(workspace_id, draft_id, moved["revision"], stopped=lambda: False)
    assert current["state"] == "converged" and current["revision"] == moved["revision"]


def test_every_edit_of_an_answer_can_be_undone_last_first(env: Any) -> None:  # noqa: F811
    client, base, state, _loop = env
    workspace_id, draft_id = _ids(base)
    state = _with_stream(workspace_id, draft_id, state["revision"])

    def content() -> Any:
        return client.get(base).json()["objects"]

    before, revision, made = content(), state["revision"], []
    for step in (15, 25):
        outcome = service.submit(workspace_id, ActionRequest.model_validate({
            "surface": "process", "base_revision": revision, "draft_id": draft_id,
            "actions": [{"op": "move", "target": "EXTRA", "dx": step, "dy": 0}]}),
            ActionOrigin(kind="local", thread_id="t", interaction_id="i"))
        assert outcome.state == "applied", outcome.reason
        revision = str(outcome.result_revision)
        made.append(outcome.action_id)
    with pytest.raises(service.ActionError, match="Undo the later changes first"):
        service.undo(workspace_id, made[0])
    assert service.undo(workspace_id, made[1]).state == "undone"
    assert service.undo(workspace_id, made[0]).state == "undone"
    assert content() == before


def _grant() -> dict[str, CapabilityGrantRef]:
    now = datetime.now(UTC)
    return {"grant-1": CapabilityGrantRef(
        grant_id="grant-1", capability_id="jarvis.process_act", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="workspace-run", jarvis_thread_id="thread-run"),
        constraints={"surface": "process", "route_id": "design-process", "draft_id": "draft-1", "base_revision": "1:a"},
        issued_at=now, expires_at=now + timedelta(minutes=5))}


def _call(number: int, **arguments: Any) -> StructuredToolCall:
    now = datetime.now(UTC)
    return StructuredToolCall(call_id=f"call-{number}", session_ref=SESSION, capability_id="jarvis.process_act",
                              grant_id="grant-1", correlation_id=f"call-{number}", arguments=arguments,
                              requested_at=now, deadline_at=now + timedelta(seconds=60))


EDIT = [{"op": "set_value", "target": "S1", "property": "pressure", "value": {"value": 2, "unit": "bar"}}]


@pytest.fixture()
def applied(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    initialize_database()
    seen: dict[str, Any] = {"bases": [], "runs": []}

    def submit(_workspace_id: str, request: Any, _origin: Any) -> Any:
        seen["bases"].append(request.base_revision)
        return SimpleNamespace(state=seen.get("state", "applied"), summary="S1 pressure", reason=None, changes=[],
                               result_revision=f"{len(seen['bases']) + 1}:a" if seen.get("state") is None else None,
                               child_candidate_id=None, undo_available=True)

    monkeypatch.setattr(service, "submit", submit)
    monkeypatch.setattr(service, "find_local_duplicate", lambda *_args: None)
    monkeypatch.setattr(process_run, "solve_and_read", lambda _w, draft_id, revision, *, stopped: (
        seen["runs"].append((draft_id, revision)) or {"run_id": "run-1", "state": "converged"}))
    return seen


def test_try_this_configuration_edits_runs_and_can_go_on(applied: dict[str, Any]) -> None:
    grants = _grant()
    first = dispatch_tool(_call(1, base_revision="1:a", actions=EDIT, run=True), live_grants=grants, interaction_id="i")
    assert first.status == "succeeded", first
    assert first.result["run"]["state"] == "converged" and applied["runs"] == [("draft-1", "2:a")]
    # The next change of the same answer starts from the draft the first one produced.
    second = dispatch_tool(_call(2, base_revision="2:a", actions=EDIT), live_grants=grants, interaction_id="i")
    assert second.status == "succeeded" and "run" not in second.result
    assert applied["bases"] == ["1:a", "2:a"] and len(applied["runs"]) == 1
    stale = dispatch_tool(_call(3, base_revision="1:a", actions=EDIT), live_grants=grants, interaction_id="i")
    assert stale.status != "succeeded"


def test_run_alone_edits_nothing(applied: dict[str, Any]) -> None:
    result = dispatch_tool(_call(1, base_revision="1:a", actions=[], run=True), live_grants=_grant(), interaction_id="i")
    assert result.status == "succeeded" and result.result["run"]["run_id"] == "run-1"
    assert applied["bases"] == [] and applied["runs"] == [("draft-1", "1:a")]


def test_a_change_waiting_for_confirmation_is_not_run(applied: dict[str, Any]) -> None:
    applied["state"] = "proposed"
    result = dispatch_tool(_call(1, base_revision="1:a", actions=EDIT, run=True), live_grants=_grant(), interaction_id="i")
    assert applied["runs"] == [] and result.result["run"]["state"] == "not_run"


def test_after_an_edit_by_the_user_reading_again_lets_the_answer_go_on(
    applied: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    grants = _grant()
    grants["read"] = grants["grant-1"].model_copy(update={"grant_id": "read", "capability_id": "jarvis.process_read"})
    denied = dispatch_tool(_call(1, base_revision="7:z", actions=EDIT), live_grants=grants, interaction_id="i")
    assert denied.error_code == "surface_revision_denied"
    assert "read it again" in str(refusal_message(_call(1), "surface_revision_denied"))
    # The page hands the new head to every read; the grants of this turn follow it.
    monkeypatch.setattr(service, "surface_brief", lambda *_args: SimpleNamespace(
        surface="process", model_dump=lambda mode: {"surface": "process", "route_id": "design-process",
                                                    "draft_id": "draft-1", "base_revision": "7:z"}))
    read = _call(2).model_copy(update={"capability_id": "jarvis.process_read", "grant_id": "read"})
    assert dispatch_tool(read, live_grants=grants, interaction_id="i").status == "succeeded"
    again = dispatch_tool(_call(3, base_revision="7:z", actions=EDIT), live_grants=grants, interaction_id="i")
    assert again.status == "succeeded", again


def test_the_flowsheet_is_read_afresh_after_a_change_and_a_busy_run_can_be_asked_again() -> None:
    shim = object.__new__(Worker)
    shim.tool_results_lock = threading.Lock()
    shim.tool_results = {"mcp__jarvis__jarvis_process_read:{}": {}, "mcp__jarvis__jarvis_python:{}": {}, "act": {}}
    shim.flowsheet_touched("mcp__jarvis__jarvis_process_act", "act", {"result": {"run": {"state": "converged"}}})
    assert set(shim.tool_results) == {"mcp__jarvis__jarvis_python:{}", "act"}
    shim.flowsheet_touched("mcp__jarvis__jarvis_process_act", "act", {"result": {"run": {"state": "not_run"}}})
    assert set(shim.tool_results) == {"mcp__jarvis__jarvis_python:{}"}
