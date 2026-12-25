"""From the chat a number goes among the values and what is undecided among the questions, each with Undo."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.agents.hermes.take_back_tool import changes_to_take_back
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.project_sheet import project_sheet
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
    second = submit(project, {**VALUE, "name": "wall thickness ", "value": "5,5", "known_as": "measured"})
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
