"""«Fammi vedere»: the chat builds a first flowsheet box by box, and the page it works on follows."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.core.database import open_sqlite_connection
from app.modules.agents.hermes.ways import NEEDS, WAYS, WAYS_EVENT, interaction_follow, interaction_ways
from app.modules.ai.thread_service import _install_surface_grants, _turn_tools, interaction_activity
from app.modules.events.service import log_event
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import AddStream, Connect
from app.modules.workspace_actions.models import ActionOrigin, ActionOutcome, ActionRequest, SurfaceRef
from app.modules.workspace_actions.service import apply, submit, surface_brief, undo
from tests.plumbing_170_support import new_workspace

PLANT: list[dict[str, Any]] = [
    {"op": "set_fluid", "compounds": ["Water"], "property_package": "Steam Tables (IAPWS-IF97)"},
    {"op": "add_unit", "type": "Pump", "tag": "P-1", "values": {
        "outlet_pressure": {"value": 3, "unit": "bar"}, "efficiency": {"value": 0.75, "unit": "-"}}},
    {"op": "add_unit", "type": "Valve", "tag": "V-1", "values": {"pressure_drop": {"value": 0.2, "unit": "bar"}}},
    {"op": "connect", "from": "P-1", "to": "V-1"},
    {"op": "add_feed", "to": "P-1", "tag": "FEED", "composition": {"Water": 1.0}, "values": {
        "temperature": {"value": 20, "unit": "degC"}, "pressure": {"value": 1, "unit": "bar"},
        "mass_flow": {"value": 2, "unit": "kg/s"}}},
    {"op": "add_product", "from": "V-1", "tag": "OUT"},
]


def _submit(workspace_id: str, actions: list[dict[str, Any]], revision: str = "new", draft_id: str | None = None) -> ActionOutcome:
    request = ActionRequest.model_validate({"surface": "process", "base_revision": revision, "draft_id": draft_id,
                                            "rationale": "test", "actions": actions})
    return submit(workspace_id, request, ActionOrigin(kind="local", thread_id="t-show", interaction_id=f"i-{uuid4().hex[:8]}"))


def _by_tag(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["tag"]: item for item in state["objects"]}


def test_a_whole_plant_is_built_from_nothing_in_one_call() -> None:
    workspace_id = new_workspace()
    outcome = _submit(workspace_id, PLANT)
    assert outcome.state == "applied" and outcome.draft_id, outcome.reason
    state = draft.projection(workspace_id, outcome.draft_id)
    items = _by_tag(state)
    assert state["compounds"] == ["Water"] and state["property_package"] == "Steam Tables (IAPWS-IF97)"
    # The way of working follows from the value given, and an efficiency of 0.75 is 75 percent.
    assert items["P-1"]["mode"] == "outlet_pressure" and items["V-1"]["mode"] == "pressure_drop"
    assert items["P-1"]["params"]["efficiency"]["value"] == 75 and items["P-1"]["params"]["efficiency"]["unit"] == "percent"
    assert items["FEED"]["target"]["unit"] == items["P-1"]["id"] and items["FEED"]["spec"]["composition"] == {"Water": 1.0}
    assert items["OUT"]["source"]["unit"] == items["V-1"]["id"] and not items["OUT"].get("target")
    assert not [item for item in state["findings"] if item["severity"] == "blocker"], state["findings"]


@pytest.mark.parametrize("wrong", [
    {"op": "add_unit", "type": "Pump", "tag": "P-9", "values": {"colour": {"value": 1, "unit": "-"}}},
    {"op": "add_unit", "type": "Pump", "tag": "P-9", "mode": "guess"},
    {"op": "add_unit", "type": "Pump", "tag": "P-9", "values": {"efficiency": {"value": 75, "unit": "-"}}},
    {"op": "add_product", "from": "nowhere"},
])
def test_a_refused_first_flowsheet_leaves_nothing_behind(wrong: dict[str, Any]) -> None:
    workspace_id = new_workspace()
    outcome = _submit(workspace_id, [*PLANT, wrong])
    assert outcome.state == "refused" and outcome.reason
    assert draft.list_drafts(workspace_id) == []


def test_a_later_edit_uses_the_new_flowsheet_and_can_be_undone() -> None:
    workspace_id = new_workspace()
    first = _submit(workspace_id, PLANT)
    edit = _submit(workspace_id, [{"op": "set_value", "target": "P-1", "property": "outlet_pressure",
                                   "value": {"value": 4, "unit": "bar"}}], str(first.result_revision), first.draft_id)
    assert edit.state == "applied", edit.reason
    assert _by_tag(draft.projection(workspace_id, str(first.draft_id)))["P-1"]["params"]["outlet_pressure"]["value"] == 4
    assert undo(workspace_id, edit.action_id).state == "undone"
    assert _by_tag(draft.projection(workspace_id, str(first.draft_id)))["P-1"]["params"]["outlet_pressure"]["value"] == 3


def test_a_unit_is_inserted_with_its_values() -> None:
    workspace_id = new_workspace()
    first = _submit(workspace_id, PLANT)
    more = _submit(workspace_id, [{"op": "insert_unit_after", "type": "Heater", "after": "V-1", "tag": "H-1", "values": {
        "outlet_temperature": {"value": 30, "unit": "degC"}}}], str(first.result_revision), first.draft_id)
    assert more.state in {"applied", "proposed"}, more.reason
    if more.state == "proposed":
        assert apply(workspace_id, more.action_id).state == "applied"
    items = _by_tag(draft.projection(workspace_id, str(first.draft_id)))
    assert items["H-1"]["mode"] == "outlet_temperature" and items["H-1"]["params"]["outlet_temperature"]["value"] == 30
    assert items["OUT"]["source"]["unit"] == items["H-1"]["id"]
    # What was after V-1 made room, and the box says who filled it in.
    assert items["V-1"]["x"] < items["H-1"]["x"] < items["OUT"]["x"]
    assert items["H-1"]["params"]["outlet_temperature"]["source"]["kind"] == "jarvis"
    assert items["FEED"]["spec"]["pressure"]["source"]["kind"] == "jarvis"


def test_a_project_without_a_flowsheet_says_how_to_start_one() -> None:
    brief = surface_brief(new_workspace(), SurfaceRef(route_id="design-process"))
    assert brief.surface == "process" and brief.base_revision == "new"
    assert "add_feed" in brief.text and "set_fluid" in brief.text


def test_the_flowsheet_tools_come_with_the_request_whatever_page_is_open() -> None:
    workspace_id = new_workspace()
    ref = SurfaceRef(route_id="memory-project-basis")
    for ways, there in ((["show", "flowsheet"], True), ([], False)):
        worker = SimpleNamespace(live_grants={}, session=None)
        text = _install_surface_grants(worker, workspace_id, "t-show", ref, surface_brief(workspace_id, ref), needs=ways)  # type: ignore[arg-type]
        held = {grant.capability_id: grant.constraints for grant in worker.live_grants.values()}
        assert ("jarvis.process_act" in held) is there and ("jarvis_process_act" in text) is there
        assert ("mcp__jarvis__jarvis_process_act" in _turn_tools("none", "", ways)) is there
    assert "show" in WAYS and "flowsheet" in NEEDS


def test_the_page_follows_only_when_asked_and_the_wait_says_what_happens() -> None:
    new_workspace()
    with open_sqlite_connection() as connection:
        assert interaction_follow(connection, "none") is None

    def note(kind: str, name: str, payload: dict[str, object]) -> None:
        with open_sqlite_connection() as connection:
            log_event(connection, event_type=kind, actor="chat", target_type="ai_interaction", target_id=name, payload=payload)
            connection.commit()

    note(WAYS_EVENT, "watch", {"ways": ["show", "flowsheet"]})
    note(WAYS_EVENT, "plain", {"ways": ["flowsheet"]})
    note("hermes.tool_started", "watch", {"interaction_id": "watch", "tool_name": "none"})
    with open_sqlite_connection() as connection:
        assert interaction_follow(connection, "watch") == ["flowsheet"] and interaction_follow(connection, "plain") is None
        assert interaction_ways(connection, "watch") == [WAYS["show"].label]
        assert interaction_activity(connection, "watch") == "Sta lavorando…"
    note("hermes.tool_result", "watch", {"interaction_id": "watch", "tool_name": "none", "status": "succeeded"})
    with open_sqlite_connection() as connection:
        assert interaction_activity(connection, "watch") == "Sta pensando…"


def test_a_refused_tool_says_which_field_is_wrong() -> None:
    from pydantic import ValidationError

    from app.modules.agents.hermes.refusals import note_refusal, take_refusal, unknown_fields
    from app.modules.economics.models import CapexItem

    assert "no field cost" in str(unknown_fields({"id": 1, "cost": 3}, CapexItem.model_fields, "a capex item"))
    assert unknown_fields({"id": 1}, CapexItem.model_fields, "a capex item") is None
    with pytest.raises(ValidationError) as refused:
        CapexItem.model_validate({"name": "Pump", "category": "pumps"})
    note_refusal("call-1", refused.value)
    reason = take_refusal("call-1")
    assert reason and "id: Field required" in reason and "equipment" in reason and "pumps" not in reason
    assert take_refusal("call-1") is None


def test_calls_refused_together_are_one_mistake(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_no_progress_empty_tool_451 import _worker_without_socket

    worker = _worker_without_socket(monkeypatch)
    refused = {"status": "refused", "error_code": "invalid_arguments"}
    for step, expected in ((1, 1), (2, 2)):
        worker.turn_step_count = step
        for _ in range(3):
            worker.record_tool_outcome("jarvis_economics_act", refused)
        assert worker.consecutive_empty_tool_calls == expected


def test_a_miscopied_permission_is_found_again_but_never_invented() -> None:
    from datetime import UTC, datetime, timedelta

    from app.modules.agents.hermes.supervisor import own_grant_id
    from app.modules.ai.agent_contracts import CapabilityGrantRef, CapabilityScope

    now = datetime.now(UTC)

    def grant(name: str, capability: str, thread: str = "t", minutes: int = 5) -> CapabilityGrantRef:
        return CapabilityGrantRef(grant_id=name, capability_id=capability, issuer="jarvis_policy", issued_at=now - timedelta(hours=1),
                                  scope=CapabilityScope(workspace_id="w", jarvis_thread_id=thread), expires_at=now + timedelta(minutes=minutes))

    live = {item.grant_id: item for item in (
        grant("read", "jarvis.materials_read"), grant("act", "jarvis.materials_act"),
        grant("other", "jarvis.records_act", thread="another"), grant("late", "jarvis.process_act", minutes=-1))}
    ref: Any = SimpleNamespace(workspace_id="w", jarvis_thread_id="t")
    assert own_grant_id(live, "jarvis.materials_act", "act", ref, now=now) == "act"
    assert own_grant_id(live, "jarvis.materials_act", "read", ref, now=now) == "act"
    assert own_grant_id(live, "jarvis.materials_act", None, ref, now=now) == "act"
    for capability in ("jarvis.records_act", "jarvis.process_act", "jarvis.economics_act"):
        assert own_grant_id(live, capability, "wrong", ref, now=now) == "wrong"


def test_every_tool_offered_to_the_chat_is_registered() -> None:
    from app.modules.agents.hermes import supervisor

    tools = next(value for value in vars(supervisor).values()
                 if isinstance(value, dict) and value.get("jarvis_materials_read") == "jarvis.materials_read")
    registered = {item.capability_id for item in supervisor.PRODUCTION_CAPABILITY_REGISTRY.for_route("ai-threads")}
    # These are answered before the registry is asked: they belong to the message itself, not to a page.
    of_the_message = {"jarvis.turn_plan", "jarvis.consult", "jarvis.consult_read", "jarvis.frontier_ask", "jarvis.take_back",
                      "jarvis.tool_discover", "jarvis.bench_run", "jarvis.calc_run"}
    assert set(tools.values()) - registered - of_the_message == set()


def test_a_list_written_as_text_is_read_as_a_list() -> None:
    from app.modules.agents.hermes.supervisor import _tool_forms
    from app.modules.agents.hermes.tool_arguments import as_declared

    form = _tool_forms()["jarvis_materials_act"]
    prop = {"key": "density", "label": "Density", "value": 1420, "source": "handbook"}
    for given in ([str(prop)], [prop], str([prop]), '[{"key": "density", "label": "Density", "value": 1420, "source": "handbook"}]'):
        assert as_declared({"op": "upsert_properties", "properties": given}, form)["properties"] == [prop]
    costs = as_declared({"capex_item": {"id": "7", "name": "Pump", "unit_cost": "350", "quantity": "two"}},
                        _tool_forms()["jarvis_economics_act"])["capex_item"]
    assert costs == {"id": "7", "name": "Pump", "unit_cost": 350, "quantity": "two"}  # what cannot be read is left to the tool
    assert as_declared({"anything": "[1]"}, None) == {"anything": "[1]"}


def test_a_first_flowsheet_never_doubles_the_one_the_user_just_opened() -> None:
    workspace_id = new_workspace()
    mine = draft.create_draft(workspace_id, "Mine")
    assert _submit(workspace_id, PLANT).state == "stale"
    assert [row["draft_id"] for row in draft.list_drafts(workspace_id)] == [mine["draft_id"]]


def test_a_first_flowsheet_of_a_cloud_model_exists_only_after_the_yes() -> None:
    workspace_id = new_workspace()
    request = ActionRequest.model_validate({"surface": "process", "base_revision": "new", "rationale": "test", "actions": PLANT})
    origin = ActionOrigin(kind="relay", thread_id="t-relay", relay_run_id="r-1")
    proposed = submit(workspace_id, request, origin)
    assert proposed.state == "proposed", proposed.reason
    assert draft.list_drafts(workspace_id) == []
    done = apply(workspace_id, proposed.action_id)
    assert done.state == "applied" and done.draft_id, done.reason
    assert "P-1" in _by_tag(draft.projection(workspace_id, done.draft_id))
    assert undo(workspace_id, proposed.action_id).state == "undone"
    assert not draft.projection(workspace_id, done.draft_id)["objects"]


def test_energy_takes_no_material_side_and_a_second_feed_finds_the_free_one() -> None:
    workspace_id = new_workspace()
    outcome = _submit(workspace_id, [{"op": "add_unit", "type": "Heater", "tag": "HX-1"}, {"op": "add_unit", "type": "Mixer", "tag": "M-1"}])
    assert outcome.state == "applied" and outcome.draft_id
    heater = _by_tag(draft.projection(workspace_id, outcome.draft_id))["HX-1"]
    patched = draft.patch(workspace_id, outcome.draft_id, str(outcome.result_revision), [
        AddStream(op="add_stream", id="e1", tag="E-1", stream_type="energy", x=0, y=200),
        Connect(op="connect", stream="e1", end="target", unit=heater["id"], port=0)])
    fed = _submit(workspace_id, [{"op": "add_feed", "to": "HX-1"}, {"op": "add_feed", "to": "M-1", "tag": "A"},
                                 {"op": "add_feed", "to": "M-1", "tag": "B"}], patched["revision"], outcome.draft_id)
    assert fed.state == "applied", fed.reason
    items = _by_tag(draft.projection(workspace_id, outcome.draft_id))
    assert items["A"]["target"]["port"] != items["B"]["target"]["port"]


def test_a_long_plant_goes_on_in_the_row_below() -> None:
    workspace_id = new_workspace()
    outcome = _submit(workspace_id, [{"op": "add_unit", "type": "Valve", "tag": f"V-{n}"} for n in range(40)])
    assert outcome.state == "applied" and outcome.draft_id, outcome.reason
    places = {(item["x"], item["y"]) for item in draft.projection(workspace_id, outcome.draft_id)["objects"]}
    assert len(places) == 40 and len({y for _x, y in places}) > 1


def test_a_new_price_leaves_the_rest_of_the_item_as_it_was() -> None:
    from app.modules.agents.hermes.economics_tool import CapexItem, _over

    pump = CapexItem.model_validate({"id": "c1", "name": "Pump", "unit_cost": 100, "quantity": 3, "notes": "quoted in May"})
    changed = CapexItem.model_validate(_over([pump], {"id": "c1", "unit_cost": 120}))
    assert (changed.unit_cost, changed.quantity, changed.notes, changed.name) == (120, 3, "quoted in May", "Pump")
    assert _over([pump], {"id": "c2", "name": "Valve"}) == {"id": "c2", "name": "Valve"}


def test_every_declared_field_is_one_the_tool_takes() -> None:
    from app.modules.agents.hermes.economics_tool import CapexItem, EconomicsAssumptions, OpexItem
    from app.modules.agents.hermes.supervisor import _tool_forms
    from app.modules.materials.models import MaterialPropertyWrite

    costs, cards = _tool_forms()["jarvis_economics_act"]["properties"], _tool_forms()["jarvis_materials_act"]["properties"]
    for form, model in ((costs["capex_item"], CapexItem), (costs["opex_item"], OpexItem),
                        (costs["assumptions"], EconomicsAssumptions), (cards["properties"]["items"], MaterialPropertyWrite)):
        assert not set(form["properties"]) - set(model.model_fields), model.__name__


def test_the_form_of_a_call_is_no_reason_to_lose_it() -> None:
    from app.modules.agents.hermes.supervisor import _tool_forms
    from app.modules.agents.hermes.tool_arguments import NotUnderstood, as_declared, fitted, what_does_not_fit

    forms = _tool_forms()
    for tool, given, fit in (
        ("jarvis_dev_read", {"op": "Recent_Work", "limit": "900", "nota": 1}, {"op": "recent_work", "limit": 500}),
        ("jarvis_repo_read", {"OP": "read", "path": "a.py", "max-lines": 99_999, "query": None}, {"op": "read", "path": "a.py", "max_lines": 5000}),
        ("jarvis_shell", {"command": "ls", "timeout_s": 60.0, "network": "false"}, {"command": "ls", "timeout_s": 60, "network": False}),
    ):
        read, told = fitted(as_declared(given, forms[tool]), forms[tool])
        assert read == fit
        assert len(told) == len([word for word in ("nota", "900", 99_999) if word in given or word in given.values()])
    # What does something takes a field by its near name, or waits for the right one: without it, it would do something else.
    shell = forms["jarvis_shell"]
    assert fitted({"cmd": "ls", "workdir": "/x", "note": "look"}, shell, acts=True)[0] == {"command": "ls", "cwd": "/x"}
    with pytest.raises(NotUnderstood, match="no field branch"):
        fitted({"command": "rm -r build", "branch": "old"}, shell, acts=True)
    # A physical value out of its range is a mistake to tell, never to move.
    form = {"properties": {"latitude": {"type": "number", "minimum": -90, "maximum": 90}}}
    assert fitted({"latitude": 95}, form) == ({"latitude": 95}, []) and "from -90 to 90" in what_does_not_fit({"latitude": 95}, form)


def test_a_file_that_is_not_there_is_answered_with_the_nearest(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from types import SimpleNamespace

    from app.modules.agents.hermes import repo_read_tool

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "509-generic-cfd-fields.md").write_text("".join(f"line {n} of the page\n" for n in range(2000)))
    monkeypatch.setattr(repo_read_tool, "_repo_root", lambda: tmp_path)

    def ask(**arguments: Any) -> dict[str, Any]:
        call = SimpleNamespace(capability_id="jarvis.repo_read", arguments=arguments, session_ref=None)
        answer, _ = repo_read_tool.dispatch_repo_read_tool(call, "ws", "ok", route_class="local:llamacpp")  # type: ignore[arg-type]
        assert answer is not None
        return answer

    missing = ask(op="read", path="JarvisOS/docs/509-cfd-3d-field-display.md")
    assert missing["found"] is False and missing["nearest"] == ["docs/509-generic-cfd-fields.md"]
    assert ask(op="find", query="509 cfd")["files"] == ["docs/509-generic-cfd-fields.md"]
    assert ask(op="read", path="docs")["files"] == ["docs/509-generic-cfd-fields.md"]
    first = ask(op="read", path=str(tmp_path / "docs/509-generic-cfd-fields.md"), max_lines=5000)
    after = ask(op="read", path="docs/509-generic-cfd-fields.md", start_line=first["next_start_line"], max_lines=5000)
    assert first["content"].endswith("of the page") and after["content"].startswith(f"line {first['end_line']} ")  # no line lost
    assert ask(op="search", query="^line 7 of")["matches"][0]["line"] == 8
    assert ask(op="search", query="page 1999")["matched_by"] == "every word"
