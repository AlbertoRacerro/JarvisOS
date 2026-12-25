"""From the chat a number goes among the values and what is undecided among the questions, each with Undo."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes.records_tool import dispatch_records_act_tool, dispatch_records_read_tool
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.agents.hermes.take_back_tool import changes_to_take_back
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.ai.project_sheet import project_sheet
from app.modules.modeling.models import ParameterCreate
from app.modules.modeling.service import create_parameter
from app.modules.workspace_actions import service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


@pytest.fixture()
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    return create_workspace(WorkspaceCreate(name="Pontoon", slug="pontoon")).id


def submit(project, *actions, thread="t", message="i"):
    return service.submit(project, ActionRequest(surface="decisions", base_revision="current", actions=list(actions)),
                          ActionOrigin(kind="local", thread_id=thread, interaction_id=message, model="m", ai_job_id="j"))


def rows(sql):
    with open_sqlite_connection() as connection:
        return [tuple(row) for row in connection.execute(sql)]


VALUE = {"op": "record_value", "name": "Wall thickness", "value": "4", "unit": "mm", "source": "user, today"}


def test_a_value_has_one_place_and_its_change_can_be_undone(project):
    first = submit(project, VALUE)
    assert first.state == "applied" and "Wall thickness = 4 mm" in project_sheet(project)
    second = submit(project, {**VALUE, "name": "wall THICKNESS ", "value": "5,5", "known_as": "measured"})
    assert rows("SELECT value, value_status FROM parameters") == [("5.5", "measured")]
    assert second.changes[0].before == "4 mm (candidate)"
    service.undo(project, second.action_id)
    assert rows("SELECT value, value_status FROM parameters") == [("4", "candidate")]


def test_undo_of_a_new_value_takes_it_away(project):
    done = submit(project, VALUE)
    service.undo(project, done.action_id)
    assert project_sheet(project) is None


def test_a_question_is_closed_by_the_decision_that_answers_it(project):
    submit(project, {"op": "open_question", "title": "Which wall?", "what_changes": "The weight"})
    assert submit(project, {"op": "open_question", "title": "which wall?"}).reason_code == "question_already_open"
    (question,), = rows("SELECT id FROM design_questions")
    closed = submit(project, {"op": "record_decision", "title": "Wall", "decision_text": "4 mm"},
                    {"op": "close_question", "question_id": question, "decision": 0})
    assert closed.state == "applied"
    assert rows("SELECT q.status, d.title FROM design_questions q JOIN decisions d ON d.id = q.linked_decision_id") == [("closed", "Wall")]
    service.undo(project, closed.action_id)
    assert rows("SELECT status, linked_decision_id FROM design_questions") == [("open", None)]
    assert submit(project, {"op": "close_question", "question_id": "none"}).reason_code == "question_not_open"


def test_all_or_nothing(project):
    refused = submit(project, VALUE, {"op": "close_question", "question_id": "none"})
    assert refused.state == "refused" and rows("SELECT COUNT(*) FROM parameters") == [(0,)]


def take_back(project, thread="t", **arguments):
    now = datetime.now(UTC)
    call = StructuredToolCall(
        call_id="c", capability_id="jarvis.take_back", grant_id="session-turn", correlation_id="c", arguments=arguments,
        requested_at=now, deadline_at=now + timedelta(seconds=60),
        session_ref=AgentSessionRef(jarvis_thread_id=thread, hermes_session_id="s", profile_id="isaac", workspace_id=project,
                                    generation=1, upstream_revision="test"))
    return dispatch_tool(call, live_grants={})


def test_saying_undo_takes_back_the_last_message_that_changed_something_and_only_in_this_chat(project):
    submit(project, {"op": "record_decision", "title": "Pump", "decision_text": "Peristaltic", "ledger_state": "working"})
    submit(project, VALUE, message="i2")
    submit(project, {"op": "open_question", "title": "Which wall?"}, message="i2")
    submit(project, {"op": "open_question", "title": "Which boat?"}, thread="another")
    assert len(changes_to_take_back(project, "t")) == 3 and changes_to_take_back(project, "new") == []
    done = take_back(project).result
    assert len(done["taken_back"]) == 2 and done["could_not"] == [] and len(done["changes_before_these"]) == 1
    sheet = project_sheet(project)
    assert "Pump" in sheet and "Which boat?" in sheet and "Wall thickness" not in sheet and "Which wall?" not in sheet
    assert len(take_back(project, last=5).result["taken_back"]) == 1 and "Pump" not in project_sheet(project)
    assert "notice" in take_back(project).result
    assert take_back(project, last=0).error_code == "invalid_arguments"


def test_what_cannot_be_taken_back_is_said_with_its_reason(project):
    submit(project, {"op": "open_question", "title": "Which wall?"}, message="i1")
    (question,), = rows("SELECT id FROM design_questions")
    submit(project, {"op": "close_question", "question_id": question}, thread="another")
    done = take_back(project).result
    assert done["taken_back"] == [] and done["could_not"][0]["why"]


def test_a_chain_of_changes_to_the_same_record_goes_back_step_by_step(project):
    for value in ("4", "5", "6"):
        submit(project, {**VALUE, "value": value}, message=value)
    assert rows("SELECT value FROM parameters") == [("6",)]
    assert take_back(project).result["could_not"] == [] and rows("SELECT value FROM parameters") == [("5",)]
    assert len(take_back(project, last=2).result["taken_back"]) == 2 and project_sheet(project) is None
    submit(project, {"op": "open_question", "title": "Which wall?"})
    (question,), = rows("SELECT id FROM design_questions")
    submit(project, {"op": "close_question", "question_id": question})
    submit(project, VALUE, {**VALUE, "value": "7"})
    done = take_back(project, last=3).result
    assert len(done["taken_back"]) == 3 and done["could_not"] == [] and rows("SELECT status FROM design_questions") == [("closed",)]


@pytest.mark.parametrize(("value", "reason"), [
    ("10,000", "ambiguous_value"), ("1.250,5", "invalid_value"), ("3, 4", "invalid_value"), ("5-8", "invalid_value"),
    ("about 5", "invalid_value")])
def test_a_number_that_can_be_misread_is_not_written(project, value, reason):
    assert submit(project, {**VALUE, "value": value}).reason_code == reason and rows("SELECT 1 FROM parameters") == []


def test_plain_numbers_are_written_as_they_are(project):
    for value, written in (("0,125", "0.125"), ("-3.5e-4", "-3.5e-4"), ("10000", "10000")):
        submit(project, {**VALUE, "value": value})
        assert rows("SELECT value FROM parameters") == [(written,)]


def test_a_value_never_takes_the_place_of_another_quantity(project):
    for symbol, value in (("D_tube", "50"), ("D_pump", "12")):
        create_parameter(project, ParameterCreate(name="Diameter", symbol=symbol, value=value, unit="mm"))
    refused = submit(project, {**VALUE, "name": "diameter", "value": "55"})
    assert refused.reason_code == "ambiguous_name" and "D_tube = 50 mm" in refused.reason
    assert submit(project, {**VALUE, "name": "D_tube", "value": "55"}).state == "applied"
    assert rows("SELECT symbol, value FROM parameters ORDER BY symbol") == [("D_pump", "12"), ("D_tube", "55")]
    submit(project, {**VALUE, "name": "Densità À", "unit": "kg/m^3", "value": "1190"})
    assert submit(project, {**VALUE, "name": "densità à", "unit": "mm"}).reason_code == "another_quantity"
    assert submit(project, {**VALUE, "name": "densità à", "unit": "g/cm^3", "value": "1.19"}).state == "applied"
    assert len(rows("SELECT 1 FROM parameters")) == 3


def test_what_is_not_said_stays_only_with_the_same_figure(project):
    submit(project, {**VALUE, "known_as": "measured", "source": "caliper"})
    bare = {"op": "record_value", "name": "Wall thickness", "unit": "mm"}
    submit(project, {**bare, "value": "4"})
    assert rows("SELECT value_status, source_ref FROM parameters") == [("measured", "caliper")]
    submit(project, {**bare, "value": "6"})
    (status, source), = rows("SELECT value_status, source_ref FROM parameters")
    assert status == "candidate" and source.startswith("said in the chat")


def records_tool(project, capability, route, arguments, dispatch, **turn):
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(
        grant_id="g", capability_id=capability, issuer="jarvis_policy", constraints={"route_class": route, "is_local": route.startswith("local:")},
        scope=CapabilityScope(workspace_id=project, jarvis_thread_id="t"), issued_at=now, expires_at=now + timedelta(hours=1))
    call = StructuredToolCall(
        call_id="c", capability_id=capability, grant_id="g", correlation_id="c", arguments=arguments, requested_at=now,
        deadline_at=now + timedelta(seconds=60),
        session_ref=AgentSessionRef(jarvis_thread_id="t", hermes_session_id="s", profile_id="isaac", workspace_id=project,
                                    generation=1, upstream_revision="test"))
    return dispatch(call, project, "denied", grant=grant, **turn)[0]


def test_a_model_outside_this_computer_never_reads_what_the_project_holds(project):
    submit(project, {**VALUE, "value": "4.7"})
    submit(project, {"op": "open_question", "title": "Secret question?"})
    outside = records_tool(project, "jarvis.records_read", "external:cheap", {}, dispatch_records_read_tool)
    assert "4.7" not in str(outside) and "Secret" not in str(outside) and "like 1 values and 1 open questions" in outside["notice"]
    inside = records_tool(project, "jarvis.records_read", "local:llamacpp", {}, dispatch_records_read_tool)
    assert inside["values"]["items"][0]["value"] == "4.7" and inside["open_questions"]["total"] == 1
    write = {"actions": [{**VALUE, "value": "9"}]}
    outside = records_tool(project, "jarvis.records_act", "external:cheap", write, dispatch_records_act_tool,
                           interaction_id="i9", ai_job_id="j9")
    assert "4.7" not in str(outside) and outside == {**outside, "applied": True}, outside


def test_many_values_leave_room_for_the_decisions(project):
    submit(project, {"op": "record_decision", "title": "Pump", "decision_text": "Peristaltic", "ledger_state": "working"})
    for number in range(110):
        create_parameter(project, ParameterCreate(name=f"Value {number}", value="1", unit="mm", source_ref="x" * 900))
    read = records_tool(project, "jarvis.records_read", "local:llamacpp", {}, dispatch_records_read_tool)
    assert len(read["decisions"]["items"]) == 1 and read["values"]["total"] == 110 and read["values"]["truncated"]
    assert len(json.dumps(read, separators=(",", ":"), ensure_ascii=False)) <= 56_000


def test_changes_sent_by_an_outside_run_are_told_apart(project):
    for run in ("r1", "r2"):
        service.submit(project, ActionRequest(surface="decisions", base_revision="current", actions=[
            {"op": "open_question", "title": f"Question {run}?"}]), ActionOrigin(kind="relay", thread_id="t", relay_run_id=run, model="m"))
    assert take_back(project).result["taken_back"] == ["Open question: Question r2?"]
