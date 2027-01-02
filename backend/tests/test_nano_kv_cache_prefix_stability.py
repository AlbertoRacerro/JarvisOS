"""Offline acceptance tests for Spec 524 — KV-cache prefix stability on local conversation turns.

On a local conversation turn the relayed system message and the ``jarvis_knowledge_read``
view enum must not move between steps or turns, or the local engine re-reads the whole
prefix. The saved plan therefore travels as a trailing user note, and the view enum is
scoped by surface alone. Non-conversation turns keep the legacy behaviour.
"""
from __future__ import annotations

import copy
import json
import sys
from types import SimpleNamespace
from typing import Any

from app.core.database import initialize_database
from app.modules.agents.hermes import supervisor as supervisor_module
from app.modules.agents.hermes.broker_mcp import _TOOLS
from app.modules.agents.hermes.knowledge_read_tool import _ALLOWED_VIEWS_ORDER, scope_knowledge_views
from app.modules.agents.hermes.supervisor import UPSTREAM_REVISION, HermesSupervisor
from app.modules.agents.hermes.worker_shim import format_turn_plan_summary, inject_saved_plan
from app.modules.ai.agent_contracts import AgentSessionRef
from app.modules.ai.thread_service import _turn_tools

PLAN: dict[str, Any] = {
    "steps": [{"id": "s1", "title": "Check heat duty", "status": "in_progress"}],
    "findings": [{"key": "duty_kw", "value": 150.5, "unit": "kW", "source_ref": "calc_step_1"}],
}
PLAN_UPDATED: dict[str, Any] = {
    "steps": [{"id": "s1", "title": "Check heat duty", "status": "done", "note": "verified"}],
    "findings": [{"key": "duty_kw", "value": 151.0, "unit": "kW", "source_ref": "calc_step_2"}],
}


def _messages() -> list[dict[str, Any]]:
    return [
        {"role": "system", "content": "You are Hermes. Steady rules."},
        {"role": "user", "content": "Calculate the cooling load."},
        {"role": "assistant", "content": "Working on it."},
        {"role": "tool", "tool_call_id": "call-1", "content": "intermediate result"},
    ]


def _broker_tools(names: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "mcp__jarvis__" + tool["name"],
                "description": tool["description"],
                "parameters": tool["inputSchema"],
            },
        }
        for tool in _TOOLS
        if "mcp__jarvis__" + tool["name"] in names
    ]


def _session_dict() -> dict[str, Any]:
    return {
        "jarvis_thread_id": "thread-524",
        "hermes_session_id": "session-524",
        "profile_id": "isaac",
        "workspace_id": "default",
        "generation": 1,
        "upstream_revision": UPSTREAM_REVISION,
    }


# ===========================================================================
# inject_saved_plan: trailing-note mode vs legacy mode
# ===========================================================================


def test_trailing_note_leaves_system_and_prior_messages_byte_identical() -> None:
    messages = _messages()
    before = copy.deepcopy(messages)

    result = inject_saved_plan(messages, PLAN, append_as_trailing_note=True)

    assert messages == before, "the caller's messages must not be mutated"
    assert result[0] == before[0]
    assert json.dumps(result[0], ensure_ascii=False) == json.dumps(before[0], ensure_ascii=False)
    assert result[:-1] == before
    assert len(result) == len(before) + 1
    assert result[-1] == {"role": "user", "content": format_turn_plan_summary(PLAN)}
    assert "[Active turn plan]" in result[-1]["content"]
    assert "Check heat duty" in result[-1]["content"]
    assert "duty_kw: 150.5 kW (calc_step_1)" in result[-1]["content"]


def test_trailing_note_updates_in_place_when_it_is_the_last_message() -> None:
    messages = _messages()
    first = inject_saved_plan(messages, PLAN, append_as_trailing_note=True)

    second = inject_saved_plan(first, PLAN_UPDATED, append_as_trailing_note=True)

    assert len(second) == len(first), "a refreshed trailing note must not pile up duplicates"
    assert second[:-1] == messages
    assert second[0] == messages[0]
    assert second[-1]["role"] == "user"
    assert second[-1]["content"] == format_turn_plan_summary(PLAN_UPDATED)
    assert "calc_step_2" in second[-1]["content"]


def test_trailing_note_is_appended_when_an_earlier_note_is_no_longer_last() -> None:
    messages = _messages()
    with_earlier_note = inject_saved_plan(messages, PLAN, append_as_trailing_note=True)
    with_earlier_note.append({"role": "assistant", "content": "Step done."})
    before = copy.deepcopy(with_earlier_note)

    result = inject_saved_plan(with_earlier_note, PLAN_UPDATED, append_as_trailing_note=True)

    assert result[:-1] == before, "an earlier note and everything read since stay as they were"
    assert result[-3]["content"] == format_turn_plan_summary(PLAN)
    assert result[-2] == {"role": "assistant", "content": "Step done."}
    assert result[-1] == {"role": "user", "content": format_turn_plan_summary(PLAN_UPDATED)}


def test_trailing_note_never_touches_first_message_even_with_a_legacy_header() -> None:
    messages = [
        {"role": "system", "content": "Steady rules.\n\n[Active turn plan]\nold plan"},
        {"role": "user", "content": "Next question."},
    ]
    before = copy.deepcopy(messages)

    result = inject_saved_plan(messages, PLAN, append_as_trailing_note=True)

    assert result[0] == before[0]
    assert result[1] == before[1]
    assert result[-1] == {"role": "user", "content": format_turn_plan_summary(PLAN)}


def test_default_inject_saved_plan_preserves_legacy_system_injection() -> None:
    messages = _messages()

    result = inject_saved_plan(messages, PLAN)

    assert len(result) == len(messages)
    assert "[Active turn plan]" in result[0]["content"]
    assert "Check heat duty" in result[0]["content"]
    assert result[0]["content"].startswith("You are Hermes. Steady rules.")
    assert result[1:] == messages[1:]

    refreshed = inject_saved_plan(result, PLAN_UPDATED)
    assert len(refreshed) == len(messages)
    assert "calc_step_2" in refreshed[0]["content"]
    assert "calc_step_1" not in refreshed[0]["content"]


def test_trailing_note_with_no_plan_returns_messages_unchanged() -> None:
    messages = _messages()
    assert inject_saved_plan(messages, None, append_as_trailing_note=True) == messages
    assert inject_saved_plan(messages, {"steps": [], "findings": []}, append_as_trailing_note=True) == messages


# ===========================================================================
# Relay integration: _handle_relay on a local route
# ===========================================================================


def _relay(
    monkeypatch: Any,
    *,
    prompt: str,
    turn_conversation: bool,
    plan: dict[str, Any] | None = None,
    messages: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], Any]:
    """Run one relay step on a fake local runner; return (parsed prompt payload, grammar schema)."""
    monkeypatch.setattr(supervisor_module, "bench_input_capacity", lambda *_a, **_k: (None, None, None))
    captured: list[dict[str, Any]] = []

    def fake_runner(**kwargs: Any) -> Any:
        captured.append(kwargs)
        return SimpleNamespace(
            status="success",
            flow_id="flow-524",
            response=SimpleNamespace(
                text='{"tool_calls":[{"name":"mcp__jarvis__jarvis_knowledge_read",'
                     '"arguments":{"view":"workspaces"}}]}',
                finish_reason="stop",
                usage=None,
            ),
        )

    supervisor = HermesSupervisor(
        sys.executable,
        network_isolation=False,
        route_for_task=lambda _: "local:llamacpp",
        runner=fake_runner,
    )
    supervisor.session = AgentSessionRef(**_session_dict())
    supervisor.active_turn_prompt = prompt
    supervisor.turn_conversation = turn_conversation
    supervisor.active_turn_plan = copy.deepcopy(plan) if plan else {"steps": [], "findings": []}
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_send", lambda payload: sent.append(payload))

    names = _turn_tools("none", "What is the result?")
    frame = {
        "id": "relay-524",
        "session_ref": _session_dict(),
        "task_kind": "general",
        "messages": copy.deepcopy(messages) if messages is not None else [
            {"role": "system", "content": "You are Hermes."},
            {"role": "user", "content": prompt},
        ],
        "tools": _broker_tools(names),
        "allowed_tools": names,
    }
    supervisor._handle_relay(frame)

    assert captured, "the fake local runner was never called"
    assert sent and sent[-1].get("status") == "success", sent
    payload, _ = json.JSONDecoder().raw_decode(captured[0]["user_prompt"])
    return payload, captured[0].get("structured_output_schema")


def _prompt_view_choices(payload: dict[str, Any]) -> list[str]:
    tool = next(t for t in payload["tools"] if t["name"] == "mcp__jarvis__jarvis_knowledge_read")
    raw = tool["parameters"]["view"]
    return [part.split(" (", 1)[0] for part in raw.split("|")]


def _grammar_view_choices(schema: Any) -> list[str]:
    branches = schema["oneOf"][1]["properties"]["tool_calls"]["items"]["anyOf"]
    kr = [b for b in branches if b["properties"]["name"] == {"const": "mcp__jarvis__jarvis_knowledge_read"}]
    return [b["properties"]["arguments"]["properties"]["view"]["const"] for b in kr]


def test_local_conversation_view_enum_stable_across_keyword_prompts(monkeypatch: Any) -> None:
    initialize_database()

    pareto_payload, pareto_schema = _relay(
        monkeypatch, prompt="Compare pareto versions", turn_conversation=True)
    fmea_payload, fmea_schema = _relay(
        monkeypatch, prompt="Check fmea failure risks", turn_conversation=True)

    pareto_choices = _prompt_view_choices(pareto_payload)
    fmea_choices = _prompt_view_choices(fmea_payload)
    assert pareto_choices == fmea_choices
    assert pareto_choices == list(_ALLOWED_VIEWS_ORDER)
    assert _grammar_view_choices(pareto_schema) == pareto_choices
    assert _grammar_view_choices(fmea_schema) == fmea_choices


def test_non_conversation_view_enum_still_scopes_by_prompt_keywords(monkeypatch: Any) -> None:
    initialize_database()

    pareto_payload, pareto_schema = _relay(
        monkeypatch, prompt="Compare pareto versions", turn_conversation=False)
    fmea_payload, fmea_schema = _relay(
        monkeypatch, prompt="Check fmea failure risks", turn_conversation=False)

    pareto_choices = _prompt_view_choices(pareto_payload)
    fmea_choices = _prompt_view_choices(fmea_payload)
    assert pareto_choices == scope_knowledge_views(None, "Compare pareto versions")
    assert fmea_choices == scope_knowledge_views(None, "Check fmea failure risks")
    assert pareto_choices != fmea_choices
    assert "version_pareto" in pareto_choices and "version_pareto" not in fmea_choices
    assert "fmea_checklist" in fmea_choices and "fmea_checklist" not in pareto_choices
    assert _grammar_view_choices(pareto_schema) == pareto_choices
    assert _grammar_view_choices(fmea_schema) == fmea_choices


def test_local_conversation_relayed_system_identical_with_and_without_plan(monkeypatch: Any) -> None:
    initialize_database()
    messages = [
        {"role": "system", "content": "You are Hermes."},
        {"role": "user", "content": "Compare pareto versions"},
    ]

    with_plan, _ = _relay(
        monkeypatch, prompt="Compare pareto versions", turn_conversation=True, plan=PLAN, messages=messages)
    without_plan, _ = _relay(
        monkeypatch, prompt="Compare pareto versions", turn_conversation=True, plan=None, messages=messages)

    assert with_plan["messages"][0] == without_plan["messages"][0]
    assert "[Active turn plan]" not in with_plan["messages"][0]["content"]
    assert with_plan["messages"][:-1] == without_plan["messages"]
    assert "[Active turn plan]" not in json.dumps(without_plan["messages"], ensure_ascii=False)

    note = with_plan["messages"][-1]
    assert note["role"] == "user"
    assert "[Active turn plan]" in note["content"]
    assert "Check heat duty" in note["content"]
    assert "duty_kw: 150.5 kW (calc_step_1)" in note["content"]


def test_local_conversation_strips_worker_shim_pre_injected_plan_from_system(monkeypatch: Any) -> None:
    """Real Hermes runs inject the plan into messages[0] in worker_shim before relay_request."""
    initialize_database()
    messages = [
        {"role": "system", "content": "Upstream Hermes.\n\n[Active turn plan]\nSteps:\n- [in_progress] s0: old"},
        {"role": "user", "content": "Continue the calculation."},
    ]

    with_plan, _ = _relay(
        monkeypatch, prompt="Continue the calculation.", turn_conversation=True, plan=PLAN, messages=messages)
    without_plan, _ = _relay(
        monkeypatch, prompt="Continue the calculation.", turn_conversation=True, plan=None, messages=[
            {"role": "system", "content": "Upstream Hermes."},
            {"role": "user", "content": "Continue the calculation."},
        ])

    assert with_plan["messages"][0] == without_plan["messages"][0]
    assert "[Active turn plan]" not in with_plan["messages"][0]["content"]
    plan_mentions = [m for m in with_plan["messages"] if "[Active turn plan]" in str(m.get("content", ""))]
    assert len(plan_mentions) == 1
    assert plan_mentions[0] == with_plan["messages"][-1]


def test_local_conversation_surface_turn_keeps_full_stable_view_enum(monkeypatch: Any) -> None:
    """A surface-scoped local conversation keeps all views so cross-surface queries still work."""
    initialize_database()
    monkeypatch.setattr(supervisor_module, "bench_input_capacity", lambda *_a, **_k: (None, None, None))
    captured: list[dict[str, Any]] = []

    def fake_runner(**kwargs: Any) -> Any:
        captured.append(kwargs)
        return SimpleNamespace(
            status="success",
            flow_id="flow-524-surf",
            response=SimpleNamespace(
                text='{"tool_calls":[{"name":"mcp__jarvis__jarvis_knowledge_read",'
                     '"arguments":{"view":"version_pareto"}}]}',
                finish_reason="stop",
                usage=None,
            ),
        )

    supervisor = HermesSupervisor(
        sys.executable,
        network_isolation=False,
        route_for_task=lambda _: "local:llamacpp",
        runner=fake_runner,
    )
    supervisor.session = AgentSessionRef(**_session_dict())
    supervisor.active_turn_prompt = "Compare pareto versions"
    supervisor.turn_conversation = True
    monkeypatch.setattr(supervisor, "_send", lambda _payload: None)

    names = _turn_tools("process", "Compare pareto versions")
    frame = {
        "id": "relay-524-surf",
        "session_ref": _session_dict(),
        "task_kind": "general",
        "messages": [
            {"role": "system", "content": "You are Hermes."},
            {"role": "user", "content": "Compare pareto versions"},
        ],
        "tools": _broker_tools(names),
        "allowed_tools": names,
    }
    supervisor._handle_relay(frame)
    payload, _ = json.JSONDecoder().raw_decode(captured[0]["user_prompt"])
    choices = _prompt_view_choices(payload)
    assert choices == list(_ALLOWED_VIEWS_ORDER)
    assert "version_pareto" in choices and "fmea_checklist" in choices
    assert supervisor.active_knowledge_views == list(_ALLOWED_VIEWS_ORDER)


def test_trailing_note_edge_cases_empty_single_and_assistant_quoting_header() -> None:
    empty_res = inject_saved_plan([], PLAN, append_as_trailing_note=True)
    assert empty_res == [{"role": "user", "content": format_turn_plan_summary(PLAN)}]

    single = [{"role": "user", "content": "[Active turn plan]\nold"}]
    single_res = inject_saved_plan(single, PLAN, append_as_trailing_note=True)
    assert single_res[0] == single[0]
    assert len(single_res) == 2

    asst_quoting = [
        {"role": "system", "content": "Steady."},
        {"role": "assistant", "content": "I saw [Active turn plan] earlier."},
    ]
    asst_res = inject_saved_plan(asst_quoting, PLAN, append_as_trailing_note=True)
    assert asst_res[:2] == asst_quoting
    assert asst_res[-1] == {"role": "user", "content": format_turn_plan_summary(PLAN)}
