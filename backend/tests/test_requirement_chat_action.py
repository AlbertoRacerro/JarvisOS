"""From the chat a requirement is set on a calculated result, or changed, at once and with Undo."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.bootstrap import initialize_storage
from app.core.config import get_settings
from app.main import app
from app.modules.agents.hermes.records_tool import dispatch_records_act_tool
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.workspace_actions import service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
from app.modules.workspaces import design_requirements as subject


@pytest.fixture
def design(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    get_settings.cache_clear()
    initialize_storage(seed_default=True)
    client = TestClient(app)
    workspace = client.get("/workspaces").json()[0]["id"]
    versions = client.get(f"/workspaces/{workspace}/design-versions").json()
    version = versions["active_version_id"] if isinstance(versions, dict) else versions[0]["id"]
    numbers = [subject.DesignNumber(key="process/unit/P-101/pressure drop", source="process", where="P-101", label="Perdita di carico", value=12.0, unit="kPa"),
               subject.DesignNumber(key="process/unit/P-101/power", source="process", where="P-101", label="Potenza", value=0.8, unit="kW"),
               subject.DesignNumber(key="process/unit/P-102/power", source="process", where="P-102", label="Potenza", value=0.5, unit="kW")]
    monkeypatch.setattr(subject, "collect_numbers", lambda *_: (numbers, []))
    return client, workspace, f"/workspaces/{workspace}/design-versions/{version}/requirements"


WISH = {"op": "set_requirement", "number": "P-101 pressure drop", "operator": "<=", "limit": 20, "unit": "kPa", "margin_percent": 10}


def submit(workspace, *actions, message="i"):
    return service.submit(workspace, ActionRequest(surface="decisions", base_revision="current", actions=list(actions)),
                          ActionOrigin(kind="local", thread_id="t", interaction_id=message, model="m", ai_job_id="j"))


def checks(client, url):
    return client.get(url).json()["requirements"]


def test_a_requirement_said_in_the_chat_is_set_at_once_and_shown_where_the_page_reads_it(design):
    client, workspace, url = design
    done = submit(workspace, WISH)
    assert done.state == "applied" and done.undo_available
    assert done.changes[0].label == "Requirement: P-101 · Perdita di carico"
    assert (done.changes[0].before, done.changes[0].after) == (None, "at most 20 kPa, margin 10%")
    (row,) = checks(client, url)
    assert (row["key"], row["verdict"], row["limit"], row["unit"], row["margin_percent"]) == ("process/unit/P-101/pressure drop", "met", 20, "kPa", 10)


def test_the_same_number_again_changes_its_requirement_and_undo_goes_back_step_by_step(design):
    client, workspace, url = design
    first = submit(workspace, WISH)
    second = submit(workspace, {**WISH, "limit": "11,5", "operator": "al massimo", "margin_percent": "0"}, message="i2")
    (row,) = checks(client, url)
    assert (row["limit"], row["verdict"]) == (11.5, "violated") and second.changes[0].before == "at most 20 kPa, margin 10%"
    service.undo(workspace, second.action_id)
    (row,) = checks(client, url)
    assert (row["limit"], row["margin_percent"], row["verdict"]) == (20, 10, "met")
    service.undo(workspace, first.action_id)
    assert checks(client, url) == []


def test_undo_of_a_new_requirement_takes_it_away_and_a_later_edit_on_the_page_is_not_lost(design):
    client, workspace, url = design
    done = submit(workspace, WISH)
    row = checks(client, url)[0]
    client.put(f"{url}/{row['id']}", json={"key": row["key"], "operator": "<=", "limit": 15, "unit": "kPa", "margin_percent": 5, "reason": ""})
    with pytest.raises(service.ActionError) as stale:
        service.undo(workspace, done.action_id)
    assert "changed" in str(stale.value) and checks(client, url)[0]["limit"] == 15


@pytest.mark.parametrize(("change", "words"), [
    ({"operator": "approx"}, "operator must be"),
    ({"limit": "twenty"}, "limit must be one plain number"),
    ({"limit": "1,000"}, "limit must be one plain number"),
    ({"margin_percent": 200}, "margin_percent is a percentage"),
    ({"unit": "m"}, "non misura la stessa cosa"),
    ({"number": "P-101 power"}, None),
    ({"number": "tank volume"}, "No calculated result matches"),
    ({"number": "power"}, "Several results match"),
])
def test_a_badly_written_call_is_told_how_to_write_it_and_writes_nothing(design, change, words):
    client, workspace, url = design
    done = submit(workspace, {**WISH, **change})
    if words is None:  # "P-101 power" is a good name: only the unit does not fit
        assert done.state == "refused" and "non misura la stessa cosa" in done.reason
    else:
        assert done.state == "refused" and words in done.reason and not done.undo_available
    assert checks(client, url) == []
    if change.get("number") == "tank volume":  # nothing matches: what was calculated is listed, with the exact keys
        assert "P-101 · Perdita di carico [process/unit/P-101/pressure drop]" in done.reason
    if change.get("number") == "power":
        assert "P-102 · Potenza [process/unit/P-102/power]" in done.reason


def tool(workspace, arguments):
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(grant_id="g", capability_id="jarvis.records_act", issuer="jarvis_policy",
                               constraints={"route_class": "local:llamacpp", "is_local": True},
                               scope=CapabilityScope(workspace_id=workspace, jarvis_thread_id="t"), issued_at=now, expires_at=now + timedelta(hours=1))
    call = StructuredToolCall(call_id="c", capability_id="jarvis.records_act", grant_id="g", correlation_id="c", arguments=arguments,
                              requested_at=now, deadline_at=now + timedelta(seconds=60),
                              session_ref=AgentSessionRef(jarvis_thread_id="t", hermes_session_id="s", profile_id="isaac",
                                                          workspace_id=workspace, generation=1, upstream_revision="test"))
    return dispatch_records_act_tool(call, workspace, "denied", grant=grant, interaction_id="i1", ai_job_id="j1")[0]


def test_the_chat_tool_sets_it_and_a_bad_call_comes_back_with_the_pattern(design):
    client, workspace, url = design
    refused = tool(workspace, {"actions": [{**WISH, "operator": "<=>"}]})
    assert refused["applied"] is False and '"op": "set_requirement"' in refused["reason"] and checks(client, url) == []
    done = tool(workspace, {"actions": [WISH]})
    assert done["applied"] and done["undo_available"] and done["changes"][0]["after"] == "at most 20 kPa, margin 10%"
    assert checks(client, url)[0]["verdict"] == "met"
