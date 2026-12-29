from __future__ import annotations

import importlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.modules.agents.hermes.supervisor as hermes_supervisor_module
from app.modules.agents.hermes.broker_mcp import _TOOLS, _reply
from app.modules.agents.hermes.session_pool import HermesSessionPool
from app.modules.agents.hermes.supervisor import (
    RELAY_TOOL_PROTOCOL,
    UPSTREAM_REVISION,
    HermesSupervisor,
    bind_session,
    current_mapping,
    dispatch_tool,
    infer_envelope,
    project_event,
    run_governed_inference,
    worker_environment,
)
from app.modules.agents.hermes.worker_shim import (
    AUXILIARY_TASKS,
    DISABLED_TOOLSETS,
    ENABLED_TOOLSETS,
    FINAL_TOOL_RESULT_RULES,
    MAX_CALLS_PER_STEP,
    completion_message,
    pinned_config,
)
from app.modules.ai.agent_contracts import (
    AgentControlCommand,
    AgentEvent,
    AgentSessionRef,
    CapabilityGrantRef,
    CapabilityScope,
    InferenceEnvelope,
    StructuredToolCall,
    StructuredToolResult,
    check_control_target,
)
from app.modules.ai.context_builder import canonical_digest
from app.modules.ai.jarvis_context_models import SourceRef

NOW = datetime.now(UTC)
SESSION = AgentSessionRef(jarvis_thread_id="thread-1", hermes_session_id="hermes-1",
                          profile_id="profile-1", workspace_id="workspace-1", generation=1,
                          upstream_revision=UPSTREAM_REVISION)


def _connection() -> sqlite3.Connection:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE ai_threads (id TEXT PRIMARY KEY, workspace_id TEXT, last_activity_at TEXT)")
    connection.execute("INSERT INTO ai_threads VALUES ('thread-1', 'workspace-1', '2000-01-01T00:00:00+00:00')")
    connection.execute("CREATE TABLE ai_thread_interactions (id TEXT, thread_id TEXT, request_id TEXT, "
                       "request_digest TEXT, interaction_index INTEGER, user_text TEXT, assistant_text TEXT, "
                       "assistant_text_truncated INTEGER, flow_id TEXT, persistence_state TEXT, "
                       "created_at TEXT, updated_at TEXT)")
    connection.execute("CREATE TABLE events (id TEXT PRIMARY KEY, workspace_id TEXT, event_type TEXT, "
                       "actor TEXT, target_type TEXT, target_id TEXT, payload TEXT, created_at TEXT)")
    return connection


def _frame() -> dict[str, Any]:
    return {"type": "relay_request", "id": "request-1", "session_ref": SESSION.model_dump(mode="json"),
            "messages": [{"role": "user", "content": "hello"}], "model_candidate": "other-model"}


def test_stdio_frame_round_trips() -> None:
    frames = [
        {"type": "ready", "upstream_revision": SESSION.upstream_revision},
        {"type": "bind", "id": "bind-1", "session_ref": SESSION.model_dump(mode="json")},
        {"type": "turn", "id": "turn-1", "prompt": "hello"},
        {"type": "interrupt", "id": "interrupt-1"},
        {"type": "resume", "id": "resume-1"},
        {"type": "close", "id": "close-1"},
        {"type": "ack", "id": "bind-1"},
        _frame(),
        {"type": "relay_result", "id": "request-1", "status": "success", "text": "hello"},
        {"type": "tool_call", "id": "tool-1", "session_ref": SESSION.model_dump(mode="json"),
         "arguments": {"grant_id": "grant-1", "request": {}}},
        {"type": "tool_result", "id": "tool-1", "tool_result": {"status": "refused"}},
        {"type": "agent_event", "event": AgentEvent(
            event_id="event-1", session_ref=SESSION, sequence=0,
            kind="turn.started", occurred_at=NOW).model_dump(mode="json")},
        {"type": "turn_result", "id": "turn-1", "status": "success",
         "final_response": "hello", "completed": True},
    ]
    assert [json.loads(json.dumps(frame)) for frame in frames] == frames


def test_frozen_wire_round_trip_and_relay_boundary() -> None:
    envelope = infer_envelope(_frame())
    assert envelope.agent_session == SESSION
    assert envelope.cancellation_id == SESSION.hermes_session_id
    assert envelope.prompt == '[{"role": "user", "content": "hello"}]'
    assert InferenceEnvelope.model_validate_json(envelope.model_dump_json()) == envelope
    event = AgentEvent(event_id="event-1", session_ref=SESSION, sequence=0,
                       kind="turn.started", occurred_at=NOW)
    assert AgentEvent.model_validate_json(event.model_dump_json()) == event
    call = StructuredToolCall(call_id="call-1", capability_id="jarvis.context_preview", grant_id="grant-1",
                              correlation_id="corr-1", session_ref=SESSION, requested_at=NOW,
                              deadline_at=NOW + timedelta(minutes=1))
    assert StructuredToolCall.model_validate_json(call.model_dump_json()) == call
    result = StructuredToolResult(call_id="call-1", capability_id=call.capability_id,
                                  status="refused", error_code="capability_denied", completed_at=NOW)
    assert StructuredToolResult.model_validate_json(result.model_dump_json()) == result
    command = AgentControlCommand(command_id="cmd-wire", kind="interrupt", correlation_id="corr-1",
                                  jarvis_thread_id="thread-1", workspace_id="workspace-1",
                                  profile_id="profile-1", hermes_session_id="hermes-1",
                                  expected_generation=1, requested_at=NOW,
                                  deadline_at=NOW + timedelta(minutes=1))
    assert AgentControlCommand.model_validate_json(command.model_dump_json()) == command
    grant = CapabilityGrantRef(grant_id="grant-wire", capability_id="jarvis.context_preview",
                               issuer="operator", scope=CapabilityScope(workspace_id="workspace-1"),
                               issued_at=NOW, expires_at=NOW + timedelta(minutes=1))
    assert CapabilityGrantRef.model_validate_json(grant.model_dump_json()) == grant
    for invalid in (_frame() | {"base_url": "https://example.com"},
                    _frame() | {"messages": [{"role": "user", "content": "hi", "provider": "other"}]}):
        with pytest.raises(ValueError):
            infer_envelope(invalid)


def test_all_auxiliary_routes_and_environment_are_pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "provider-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "provider-secret")
    config = pinned_config("http://127.0.0.1:39876/v1", "per-process-token")
    assert set(config["auxiliary"]) == set(AUXILIARY_TASKS)
    route = config["model"]
    assert route["base_url"] == "http://127.0.0.1:39876/v1"
    for route in [config["delegation"], *config["auxiliary"].values()]:
        assert route["base_url"].startswith("http://127.0.0.1:39876/v1")
        assert route["api_key"] == "per-process-token"
        assert route["api_mode"] == "chat_completions"
    assert all(route["base_url"].endswith("/aux/" + name)
               for name, route in config["auxiliary"].items())
    env = worker_environment(tmp_path / "home", tmp_path / "backend")
    assert "provider-secret" not in json.dumps(config) + json.dumps(env)
    assert "OPENAI_API_KEY" not in env and "ANTHROPIC_API_KEY" not in env
    assert env["HERMES_DISABLE_LAZY_INSTALLS"] == "1"
    assert list(config["mcp_servers"]) == ["jarvis"]
    assert "delegation" not in ENABLED_TOOLSETS and "delegation" in DISABLED_TOOLSETS
    assert "skills" not in ENABLED_TOOLSETS and "skills" in DISABLED_TOOLSETS


def test_mcp_protocol_discloses_only_broker_tool() -> None:
    initialized = _reply({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    listed = _reply({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert initialized is not None and initialized["result"]["serverInfo"]["name"] == "jarvis"
    assert listed is not None and [tool["name"] for tool in listed["result"]["tools"]] == [
        "jarvis_context_preview", "jarvis_retrieval_query", "jarvis_decide", "jarvis_dev_read",
        "jarvis_repo_read", "jarvis_knowledge_read",
        "jarvis_process_read", "jarvis_process_act", "jarvis_bluecad_read", "jarvis_bluecad_act",
        "jarvis_freecad_params_read", "jarvis_freecad_params_act",
        "jarvis_cad_draft_read", "jarvis_cad_draft",
        "jarvis_studio_read", "jarvis_studio_act", "jarvis_versions_read", "jarvis_versions_act",
        "jarvis_economics_read", "jarvis_economics_act",
        "jarvis_materials_read", "jarvis_materials_act",
        "jarvis_generic_cfd_read", "jarvis_generic_cfd_act", "jarvis_design_datasheet_read",
        "jarvis_structural_screening_read",
        "jarvis_freecad_fem_read", "jarvis_freecad_fem_act",
        "jarvis_records_read", "jarvis_records_act",
        "jarvis_queue_read", "jarvis_queue_act",
        "jarvis_memory_read", "jarvis_memory_act", "jarvis_file_edit", "jarvis_shell",
        "jarvis_blocker_coverage_act", "jarvis_environment_fetch",
        "jarvis_bench_read", "jarvis_bench_run",
        "jarvis_python", "jarvis_paper_search", "jarvis_patent_read", "jarvis_web_search", "jarvis_browser_page_read", "jarvis_paper_pdf_read",
        "jarvis_turn_plan", "jarvis_consult", "jarvis_consult_read", "jarvis_frontier_ask",
        "jarvis_take_back"]
    for name in ("jarvis_process_read", "jarvis_bluecad_read", "jarvis_studio_read", "jarvis_versions_read"):
        schema = next(tool["inputSchema"] for tool in _TOOLS if tool["name"] == name)
        assert schema["required"] == ["grant_id"]
        assert set(schema["properties"]) == {"grant_id"}


def test_text_tool_proposal_requires_the_registered_broker() -> None:
    tools = [{"function": {"name": "mcp__jarvis__jarvis_context_preview"}}]
    proposal = json.dumps({"tool_calls": [{"name": "mcp__jarvis__jarvis_context_preview",
                                           "arguments": {"grant_id": "grant-1"}}]})
    message = completion_message(proposal, tools)
    assert message["content"] is None
    assert message["tool_calls"][0]["function"]["name"] == "mcp__jarvis__jarvis_context_preview"
    assert completion_message(proposal, [])["content"] == proposal
    assert completion_message(json.dumps({"tool_calls": [{"name": "terminal", "arguments": {}}]}),
                              tools)["content"] is not None
    envelope = infer_envelope(_frame() | {"tools": tools})
    assert "mcp__jarvis__jarvis_context_preview" in envelope.prompt
    assert "response_schema" not in InferenceEnvelope.model_fields
    assert envelope.prompt.endswith(RELAY_TOOL_PROTOCOL)
    assert RELAY_TOOL_PROTOCOL not in infer_envelope(_frame()).prompt
    with pytest.raises(ValueError):
        infer_envelope(_frame() | {"tools": [{"function": {"name": "terminal"}}]})


def test_compact_relay_proposal_executes_turn_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _connection()
    connection.commit()
    monkeypatch.setattr(hermes_supervisor_module, "open_sqlite_connection", lambda: _existing_connection(connection))
    tool_def = next(tool for tool in _TOOLS if tool["name"] == "jarvis_turn_plan")
    tool = {"type": "function", "function": {"name": "mcp__jarvis__jarvis_turn_plan",
            "description": tool_def["description"], "parameters": tool_def["inputSchema"]}}
    proposal = json.dumps({"tool_calls": [{"name": tool["function"]["name"],
                                           "arguments": {"op": "read_plan"}}]})
    def runner(**kwargs: Any) -> Any:
        payload = json.loads(kwargs["user_prompt"].removesuffix(RELAY_TOOL_PROTOCOL))
        compact = hermes_supervisor_module.compact_tool_schemas([tool])[0]["function"]
        assert payload["tools"] == [{
            "name": compact["name"], "description": compact["description"],
            "parameters": {name: hermes_supervisor_module._local_tool_prompt_param(prop)
                           for name, prop in compact["parameters"]["properties"].items()},
            "required": compact["parameters"].get("required", []),
        }]
        branches = kwargs["structured_output_schema"]["oneOf"][1]["properties"]["tool_calls"]["items"]["anyOf"]
        assert branches[0]["properties"]["arguments"] == compact["parameters"]
        assert "description" not in json.dumps(branches[0]["properties"]["arguments"])
        return SimpleNamespace(status="success", response=SimpleNamespace(text=proposal, finish_reason="stop"),
                               flow_id=None)

    supervisor = HermesSupervisor("unused", runner=runner)
    supervisor.session = SESSION
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_send", sent.append)
    supervisor._handle_relay(_frame() | {"tools": [tool], "allowed_tools": [tool["function"]["name"]]})
    relay = sent[-1]
    assert relay["status"] == "success", relay
    message = completion_message(relay["text"], [tool])
    call = message["tool_calls"][0]["function"]
    assert json.loads(call["arguments"]) == {"op": "read_plan"}
    supervisor._handle_tool({"id": "call-1", "session_ref": SESSION.model_dump(mode="json"),
                             "arguments": {"tool_name": call["name"], **json.loads(call["arguments"])}})
    assert sent[-1]["tool_result"]["status"] == "succeeded"


def test_per_turn_tool_filter_and_schema_only_admit_surface_tools() -> None:
    general = {"function": {"name": "mcp__jarvis__jarvis_retrieval_query", "parameters": {
        "type": "object", "properties": {"grant_id": {"type": "string"}},
        "required": ["grant_id"], "additionalProperties": False}}}
    process = {"function": {"name": "mcp__jarvis__jarvis_process_act", "parameters": {
        "type": "object", "properties": {"grant_id": {"type": "string"},
        "actions": {"type": "array", "items": {"type": "object", "properties": {
            "op": {"const": "set_value"}, "target": {"type": "string"},
            "property": {"type": "string"}, "value": {"type": "object", "properties": {
                "value": {"type": "number"}, "unit": {"type": "string"}},
                "required": ["value", "unit"], "additionalProperties": False}},
            "required": ["op", "target", "property", "value"], "additionalProperties": False}}},
        "required": ["grant_id", "actions"], "additionalProperties": False}}}
    bluecad = {"function": {"name": "mcp__jarvis__jarvis_bluecad_act", "parameters": {
        "type": "object", "properties": {"grant_id": {"type": "string"}},
        "required": ["grant_id"], "additionalProperties": False}}}
    envelope = infer_envelope(_frame() | {"tools": [general, process, bluecad],
                                          "allowed_tools": [general["function"]["name"],
                                                            process["function"]["name"]]})
    assert 'jarvis_bluecad_act' not in envelope.prompt
    schema = hermes_supervisor_module.tool_response_schema([general, process])
    branches = schema["oneOf"][1]["properties"]["tool_calls"]["items"]["anyOf"]
    assert [branch["properties"]["name"]["const"] for branch in branches] == [
        general["function"]["name"], process["function"]["name"]]
    process_arguments = branches[1]["properties"]["arguments"]
    set_value = process_arguments["properties"]["actions"]["items"]["properties"]["value"]
    assert set_value["properties"] == {"value": {"type": "number"}, "unit": {"type": "string"}}
    assert process_arguments["additionalProperties"] is False
    with pytest.raises(ValueError):
        infer_envelope(_frame() | {"allowed_tools": ["terminal"]})


@pytest.mark.parametrize(("text", "arguments"), [
    ('```json\n{"tool_calls":[{"name":"mcp__jarvis__jarvis_retrieval_query","arguments":{"q":"a\\"}"}}]}\n```',
     {"q": 'a"}'}),
    ('{"tool_calls":[{"name":"mcp__jarvis__jarvis_retrieval_query","arguments":{"q":"x"}}]',
     {"q": "x"}),
    ('{"tool_calls":[{"name":"mcp__jarvis__jarvis_retrieval_query","arguments":"{\\"q\\":\\"x\\"}"}]}',
     {"q": "x"}),
    ('<|tool_call>call:mcp__jarvis__jarvis_retrieval_query{q:<|"|>pump curve<|"|>,limit:3}<tool_call|>',
     {"q": "pump curve", "limit": 3}),
])
def test_malformed_tool_proposals_are_repaired_under_the_same_admission(text: str, arguments: dict) -> None:
    tools = [{"function": {"name": "mcp__jarvis__jarvis_retrieval_query"}}]
    message = completion_message(text, tools)
    assert message["content"] is None
    call = message["tool_calls"][0]["function"]
    assert call["name"] == "mcp__jarvis__jarvis_retrieval_query"
    assert json.loads(call["arguments"]) == arguments


@pytest.mark.parametrize("text", [
    "The pump curve shows {\"tool_calls\" in prose.",
    '<|tool_call>call:terminal{cmd:<|"|>ls<|"|>}<tool_call|>',
    'Sure. <|tool_call>call:mcp__jarvis__jarvis_retrieval_query{q:<|"|>x<|"|>}<tool_call|>',
    '{"tool_calls":[{"name":"mcp__jarvis__jarvis_retrieval_query","arguments":"not json"}]}',
    '{"tool_calls":[{"name":"mcp__jarvis__jarvis_retrieval_query","arguments":[1]}]}',
    json.dumps({"tool_calls": [{"name": "mcp__jarvis__jarvis_retrieval_query", "arguments": {}}] * (MAX_CALLS_PER_STEP + 1)}),
])
def test_unrepairable_or_inadmissible_text_stays_an_answer(text: str) -> None:
    tools = [{"function": {"name": "mcp__jarvis__jarvis_retrieval_query"}}]
    assert completion_message(text, tools) == {"role": "assistant", "content": text}


def test_completion_maps_constrained_answer_and_normalizes_only_admitted_name() -> None:
    tools = [{"function": {"name": "mcp__jarvis__jarvis_process_act"}}]
    assert completion_message('{"answer":"done"}', tools) == {"role": "assistant", "content": "done"}
    promoted = completion_message(json.dumps({"tool_calls": [{"name": "jarvis_process_act",
                                                                 "arguments": {"grant_id": "g"}}]}), tools)
    assert promoted["tool_calls"][0]["function"]["name"] == "mcp__jarvis__jarvis_process_act"
    rejected = completion_message(json.dumps({"tool_calls": [{"name": "jarvis_bluecad_act",
                                                                "arguments": {}}]}), tools)
    assert rejected == {"role": "assistant", "content": json.dumps({"tool_calls": [
        {"name": "jarvis_bluecad_act", "arguments": {}}]})}
    assert completion_message(json.dumps({"tool_calls": [{"name": "mcp__jarvis__memory",
                                                            "arguments": {}}]}),
                              [{"function": {"name": "memory"}}])["content"] is not None


def test_turn_without_a_model_answer_is_reported_failed() -> None:
    from app.modules.agents.hermes.worker_shim import Worker as ShimWorker

    shim = ShimWorker.__new__(ShimWorker)  # no loopback relay server needed
    shim.turn_lock, shim.session, shim.history = threading.Lock(), None, []
    frames: list[dict[str, Any]] = []
    shim.send = frames.append
    shim.event = lambda *_args: None
    shim.session_id = lambda: "hermes-session"
    for exit_reason, final, status in (
        ("empty_response_exhausted", "No reply: jarvis-relay didn't produce a reply", "failed"),
        ("text_response(finish_reason=stop)", "The beacon is ORCHID-1.", "success"),
    ):
        result = {"final_response": final, "completed": True, "turn_exit_reason": exit_reason, "messages": []}
        shim.agent = SimpleNamespace(run_conversation=lambda _result=result, **_kwargs: _result)
        shim.run_turn("turn-1", "hello")
        assert frames[-1]["status"] == status
    assert "empty_response_exhausted" in frames[0]["error"]


def test_a_conversation_hermes_cannot_summarise_goes_on() -> None:
    from app.modules.agents.hermes.worker_shim import Worker as ShimWorker

    shim = ShimWorker.__new__(ShimWorker)
    shim.history, shim.session_id = [], lambda: "hermes-session"
    summarising: list[bool] = []

    def run(**_kwargs: Any) -> dict[str, Any]:
        summarising.append(shim.agent.compression_enabled)
        reason = "context_compression_timeout" if summarising[-1] else "text_response(finish_reason=stop)"
        return {"turn_exit_reason": reason, "api_calls": 0, "final_response": "137 litres"}

    shim.agent = SimpleNamespace(run_conversation=run, compression_enabled=True)
    assert shim._converse("how many litres?")["final_response"] == "137 litres"
    assert summarising == [True, False] and shim.agent.compression_enabled


def test_a_smaller_model_keeps_what_hermes_summarised() -> None:
    from app.modules.agents.hermes.worker_shim import _asks_for_a_summary, compact_history

    call = {"id": "1", "function": {"name": "jarvis_python", "arguments": "{}"}}
    kept = compact_history([
        {"role": "assistant", "content": "The tank holds 137 litres.", "_compressed_summary": True, "tool_calls": [call]},
        {"role": "tool", "content": "42", "tool_call_id": "1"}, {"role": "user", "content": "and now?"}])
    assert kept == [{"role": "assistant", "content": "The tank holds 137 litres.", "_compressed_summary": True},
                    {"role": "user", "content": "and now?"}]
    assert _asks_for_a_summary([{"role": "system", "content": "You are a summarization agent creating a context checkpoint."}])
    assert not _asks_for_a_summary([{"role": "user", "content": "You are late"}]) and not _asks_for_a_summary(None)


def test_governed_inference_maps_result_and_cancellation() -> None:
    envelope = infer_envelope(_frame())
    calls: list[dict[str, object]] = []

    def fake_runner(**kwargs: object) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(status="success", response=SimpleNamespace(text="Jarvis answer"))

    assert run_governed_inference(envelope, runner=fake_runner) == {"status": "success", "text": "Jarvis answer"}
    assert calls[0]["user_prompt"] == envelope.prompt
    assert calls[0]["workspace_id"] == SESSION.workspace_id
    assert run_governed_inference(envelope, runner=fake_runner,
                                  cancelled=lambda _id: True) == {"status": "cancelled"}
    assert len(calls) == 1


def test_governed_inference_returns_filtered_admission_for_worker_promotion() -> None:
    tool = {"function": {"name": "mcp__jarvis__jarvis_bluecad_act"}}
    frame = _frame() | {"tools": [tool], "allowed_tools": [tool["function"]["name"]]}
    envelope = infer_envelope(frame)
    schema = hermes_supervisor_module.tool_response_schema([tool])
    calls: list[dict[str, object]] = []

    def fake_runner(**kwargs: object) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(status="success", response=SimpleNamespace(text='{"answer":"ok"}'))

    outcome = run_governed_inference(
        envelope,
        runner=fake_runner,
        structured_output_schema=schema,
    )
    assert outcome["admitted_tools"] == [tool["function"]["name"]]
    assert calls[0]["structured_output_schema"] == schema


def test_relay_defaults_to_explicit_llamacpp_and_accepts_only_explicit_local_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: list[str | None] = []

    def governed(envelope: InferenceEnvelope, **_kwargs: Any) -> dict[str, str]:
        observed.append(envelope.route_class)
        return {"status": "refused"}

    monkeypatch.setattr(hermes_supervisor_module, "run_governed_inference", governed)
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    supervisor._handle_relay(_frame())
    assert observed == ["local:llamacpp"]

    supervisor.route_for_task = lambda _task: "local:gemma"
    supervisor._handle_relay(_frame())
    assert observed == ["local:llamacpp", "local:gemma"]

    # A local: prefix without a registered local-compute binding never reaches inference.
    for route in ("openai:external", "local:ollama"):
        supervisor.route_for_task = lambda _task, route=route: route
        supervisor._handle_relay(_frame())
    assert observed == ["local:llamacpp", "local:gemma"]


def test_session_mapping_control_event_order_and_recovery() -> None:
    connection = _connection()
    first = bind_session(connection, thread_id="thread-1", workspace_id="workspace-1",
                         profile_id="profile-1", hermes_session_id="hermes-1")
    assert first == SESSION
    again = bind_session(connection, thread_id="thread-1", workspace_id="workspace-1",
                         profile_id="profile-1", hermes_session_id="hermes-1")
    assert again == first
    assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
    command = AgentControlCommand(command_id="cmd-1", kind="interrupt", correlation_id="corr-1",
                                  jarvis_thread_id="thread-1", workspace_id="workspace-1",
                                  profile_id="profile-1", hermes_session_id="hermes-1",
                                  expected_generation=1, requested_at=NOW,
                                  deadline_at=NOW + timedelta(minutes=1))
    check_control_target(command, first, now=NOW)
    assert project_event(connection, AgentEvent(event_id="event-1", session_ref=first,
                                                sequence=0, kind="turn.started", occurred_at=NOW))
    assert not project_event(connection, AgentEvent(event_id="event-1", session_ref=first,
                                                    sequence=0, kind="turn.started", occurred_at=NOW))
    second = bind_session(connection, thread_id="thread-1", workspace_id="workspace-1",
                          profile_id="profile-1", hermes_session_id="hermes-2")
    assert second.generation == 2 and current_mapping(connection, "thread-1") == second
    with pytest.raises(ValueError):
        check_control_target(command, second, now=NOW)
    assert not project_event(connection, AgentEvent(event_id="event-2", session_ref=first,
                                                    sequence=1, kind="turn.ended", occurred_at=NOW))


def test_worker_loss_rebinds_without_replaying_old_events(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _connection()
    first = bind_session(connection, thread_id="thread-1", workspace_id="workspace-1",
                         profile_id="profile-1", hermes_session_id="hermes-1")
    connection.commit()
    connection.execute(
        "INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, "
        "user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) "
        "VALUES ('interaction-1', 'thread-1', 'request-1', 'digest', 0, 'prior question', 'prior answer', "
        "0, 'flow-1', 'captured', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
    )
    connection.commit()
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.open_sqlite_connection",
                        lambda: _existing_connection(connection))
    supervisor = HermesSupervisor("unused")
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "start", lambda: None)
    monkeypatch.setattr(supervisor, "_send", sent.append)
    monkeypatch.setattr(supervisor, "_await", lambda _id, **_kwargs: {"type": "ack"})
    supervisor._recover(first)
    assert supervisor.session is not None and supervisor.session.generation == 2
    assert supervisor.session.hermes_session_id != first.hermes_session_id
    assert sent[0]["type"] == "bind" and sent[0]["session_ref"]["generation"] == 2
    assert sent[0]["history"] == [
        {"role": "user", "content": "prior question"},
        {"role": "assistant", "content": "prior answer"},
    ]
    assert not project_event(connection, AgentEvent(event_id="old-event", session_ref=first,
                                                    sequence=1, kind="turn.completed", occurred_at=NOW))


def test_network_isolation_never_silently_falls_back_without_bwrap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = HermesSupervisor("unused", network_isolation=True)
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.shutil.which", lambda _name: None)
    with pytest.raises(RuntimeError, match="requires bubblewrap"):
        supervisor.start()


def test_session_pool_keeps_bounded_per_thread_workers_and_idle_stop() -> None:
    created = []

    class Worker:
        process = None
        session = object()

        def status(self) -> dict[str, Any]:
            return {"state": "stopped"}

    def factory() -> Worker:
        worker = Worker()
        created.append(worker)
        return worker

    pool = HermesSessionPool(factory, maximum=2, idle_seconds=60)
    first = pool.for_thread("thread-a")
    assert pool.for_thread("thread-a") is first
    second = pool.for_thread("thread-b")
    assert second is not first
    pool.for_thread("thread-c")
    assert len(created) == 3 and first.session is None
    assert pool.status()["state"] == "stopped"


class _LoadingWorker:
    process = None
    session = None

    def __init__(self) -> None:
        self.loaded = False
        self.may_load = threading.Event()

    def start(self) -> None:
        assert self.may_load.wait(5)
        self.loaded = True

    def status(self) -> dict[str, Any]:
        return {"state": "running"}


def test_a_new_conversation_takes_the_worker_in_reserve_and_another_is_loaded_after_it() -> None:
    created: list[_LoadingWorker] = []

    def factory() -> _LoadingWorker:
        created.append(_LoadingWorker())
        return created[-1]

    pool = HermesSessionPool(factory, idle_seconds=60)  # type: ignore[arg-type]
    pool.for_thread("a")
    pool.schedule_idle_stop("a")
    assert len(created) == 1  # nothing is kept before it is asked for
    pool.prepare()
    pool.prepare()
    assert len(created) == 2
    assert pool.for_thread("documents", private=True) is created[2]  # it has a home of its own
    assert pool.for_thread("b") is created[1]  # still loading: the conversation can already be stopped
    created[1].may_load.set()
    pool.schedule_idle_stop("b")
    assert pool.for_thread("c") is created[3] and len(created) == 4


def test_a_reserve_that_did_not_load_is_kept_and_started_again() -> None:
    tried: list[object] = []

    class Broken(_LoadingWorker):
        def start(self) -> None:
            tried.append(self)
            raise RuntimeError("no Hermes here")

    pool = HermesSessionPool(Broken)  # type: ignore[arg-type]
    pool.prepare()
    deadline = time.monotonic() + 5
    while not tried and time.monotonic() < deadline:
        time.sleep(0.01)
    pool.prepare()
    # Forgotten, it would stay in memory with nobody to stop it.
    assert pool.for_thread("thread-a") is tried[0]


def test_a_turn_stopped_while_the_worker_loads_does_not_load_it_again(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = HermesSupervisor("unused")
    begun, killed = threading.Event(), threading.Event()
    starts: list[str] = []

    def load(config: str) -> None:
        starts.append(config)
        begun.set()
        assert killed.wait(5)
        raise RuntimeError("worker killed")

    monkeypatch.setattr(worker, "_start", load)
    failed: list[str] = []

    def start() -> None:
        try:
            worker.start()
        except RuntimeError as exc:
            failed.append(str(exc))

    loader = threading.Thread(target=start)
    loader.start()
    assert begun.wait(5)
    worker.active_interaction_id = "turn"
    turn = threading.Thread(target=start)
    turn.start()
    worker.stopped_turns.add("turn")
    killed.set()
    loader.join(5)
    turn.join(5)
    assert len(starts) == 1 and any("stopped by the user" in text for text in failed)
    assert not Path(starts[0]).exists()


def test_each_worker_sees_a_config_of_its_own(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(hermes_supervisor_module.shutil, "which", lambda _name: "/usr/bin/bwrap")
    commands: list[list[str]] = []

    def popen(command: list[str], **_kwargs: Any) -> None:
        commands.append(command)
        raise OSError("not started in a test")

    monkeypatch.setattr(hermes_supervisor_module.subprocess, "Popen", popen)
    for _ in range(2):
        worker = HermesSupervisor("unused", network_isolation=True)
        worker.home = tmp_path
        with pytest.raises(OSError, match="not started"):
            worker.start()
    given = [command[command.index(str(tmp_path / "config.yaml")) - 1] for command in commands]
    assert len(set(given)) == 2 and all(command[command.index(name) - 1] == "--bind" for command, name in zip(commands, given, strict=True))


def test_session_pool_idle_stop_yields_to_a_newer_claim() -> None:
    class Worker:
        process = None
        session = object()

        def status(self) -> dict[str, Any]:
            return {"state": "running"}

    pool = HermesSessionPool(Worker, maximum=2, idle_seconds=60)
    worker = pool.for_thread("thread-a")
    pool.schedule_idle_stop("thread-a")
    assert pool.for_thread("thread-a") is worker  # a new turn claims the worker
    pool._idle_stop("thread-a")  # the superseded timer fires late
    assert pool.for_thread("thread-a") is worker and worker.session is not None

    pool.idle_seconds = 0.01
    pool.schedule_idle_stop("thread-a")
    deadline = time.monotonic() + 5
    while worker.session is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert worker.session is None and pool.status()["state"] == "stopped"


def test_tool_refusal_emits_bounded_correlated_event_without_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _connection()
    connection.commit()
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.open_sqlite_connection",
                        lambda: _existing_connection(connection))
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    supervisor.active_interaction_id = "interaction-1"
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    supervisor._handle_tool({"id": "tool-call-1", "session_ref": SESSION.model_dump(mode="json"),
                             "arguments": {"tool_name": "jarvis_retrieval_query", "grant_id": "missing",
                                           "query": "pump", "source_scope": ["modeling"],
                                           "api_token": "must-not-persist"}})
    row = connection.execute("SELECT payload FROM events WHERE event_type = 'hermes.tool_result'").fetchone()
    assert row is not None
    payload = json.loads(row["payload"])
    assert payload["call_id"] == "tool-call-1"
    assert payload["interaction_id"] == "interaction-1"
    assert payload["correlation_id"] == "interaction-1"
    assert payload["generation"] == SESSION.generation
    assert payload["status"] == "refused"
    assert "api_token" not in payload["arguments"]
    assert payload["result_digest"].startswith("sha256:")


def test_native_windows_requires_the_configured_wsl_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = HermesSupervisor("unused", network_isolation=True)
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.os.name", "nt")
    with pytest.raises(RuntimeError, match="requires the configured WSL distro"):
        supervisor.start()


def test_capability_registration_is_safe_on_module_reload() -> None:
    importlib.reload(hermes_supervisor_module)
    importlib.reload(hermes_supervisor_module)


def test_hermes_status_is_exposed_on_agent_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    from app.main import create_app

    with TestClient(create_app()) as client:
        response = client.get("/agents/hermes/status")
    assert response.status_code == 200
    assert response.json() == {
        "worker_pid": None,
        "state": "stopped",
        "upstream_revision": SESSION.upstream_revision,
        "generation": None,
        "last_error": None,
    }


def test_expected_worker_exit_is_not_reported_as_worker_loss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = HermesSupervisor("unused")

    class Exited:
        stdout = object()

    process = Exited()
    supervisor.process = process  # type: ignore[assignment]
    supervisor.expected_worker_exit = True
    monkeypatch.setattr(supervisor, "_read_frames", lambda _process: None)
    supervisor._read_worker(process)  # type: ignore[arg-type]
    assert supervisor.worker_lost is False
    assert supervisor.last_error is None


def test_successful_turn_returns_relay_flow_without_creating_a_second_interaction(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _connection()
    connection.commit()
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.open_sqlite_connection",
                        lambda: _existing_connection(connection))
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    monkeypatch.setattr("app.modules.agents.hermes.roles.get_role_instructions", lambda *_args, **_kwargs: "test role")

    class Alive:
        def poll(self) -> None:
            return None

    supervisor.process = Alive()  # type: ignore[assignment]
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)

    def answer(_id: str, **_kwargs: Any) -> dict[str, Any]:
        supervisor.last_flow[SESSION.hermes_session_id] = "flow-1"
        return {"type": "turn_result", "status": "success", "completed": True,
                "final_response": "Recorded answer"}

    monkeypatch.setattr(supervisor, "_await", answer)
    assert supervisor.turn("question")["status"] == "success"
    assert connection.execute("SELECT COUNT(*) FROM ai_thread_interactions").fetchone()[0] == 0


@contextmanager
def _existing_connection(connection: sqlite3.Connection) -> Any:
    yield connection


def test_capability_live_grant_denials() -> None:
    call = StructuredToolCall(call_id="call-1", capability_id="jarvis.context_preview", grant_id="grant-1",
                              correlation_id="corr-1", session_ref=SESSION, requested_at=NOW,
                              deadline_at=NOW + timedelta(minutes=1))
    grant = CapabilityGrantRef(grant_id="grant-1", capability_id=call.capability_id,
                               issuer="operator", scope=CapabilityScope(workspace_id="wrong"),
                               issued_at=NOW - timedelta(minutes=1), expires_at=NOW + timedelta(minutes=1))
    for live in ({}, {"grant-1": grant},
                 {"grant-1": grant.model_copy(update={"scope": CapabilityScope(workspace_id="workspace-1"),
                                                 "expires_at": NOW - timedelta(seconds=1)})},
                 {"grant-1": grant.model_copy(update={"scope": CapabilityScope(workspace_id="workspace-1"),
                                                 "revoked_at": NOW, "revocation_reason": "revoked"})},
                 {"grant-1": grant.model_copy(update={"scope": CapabilityScope(workspace_id="workspace-1"),
                                                 "capability_id": "jarvis.commit"})}):
        assert dispatch_tool(call, live_grants=live).status == "refused"


def test_retrieval_tool_pins_workspace_and_enforces_granted_source_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)  # the module-level clock can be minutes old in a sharded run
    ref = SourceRef(authority_owner="modeling", object_type="decision", object_id="decision-1",
                    workspace_id=SESSION.workspace_id, revision="1", content_digest=canonical_digest("decision"))
    call = StructuredToolCall(call_id="query-1", capability_id="jarvis.retrieval_query", grant_id="grant-1",
                              correlation_id="query-1", session_ref=SESSION,
                              arguments={"query": "pump", "source_scope": ["modeling"], "limit": 8,
                                         "token_budget": 1024}, requested_at=now,
                              deadline_at=now + timedelta(minutes=1))
    grant = CapabilityGrantRef(grant_id="grant-1", capability_id=call.capability_id,
                               issuer="operator", scope=CapabilityScope(workspace_id=SESSION.workspace_id,
                                                                        object_refs=(ref,)),
                               issued_at=now - timedelta(minutes=1), expires_at=now + timedelta(minutes=1))
    observed: dict[str, Any] = {}

    def query_context(query: str, **kwargs: Any) -> dict[str, Any]:
        observed.update(query=query, **kwargs)
        return {"evidence": []}

    from app.modules.ai import retrieval_query

    monkeypatch.setattr(retrieval_query, "query_context", query_context)
    assert grant.is_active(datetime.now(UTC)) and not call.is_expired(datetime.now(UTC))
    assert call.session_ref == SESSION and grant.scope.workspace_id == SESSION.workspace_id
    assert grant.capability_id == call.capability_id
    assert grant.scope.jarvis_thread_id in (None, SESSION.jarvis_thread_id)
    assert any(item.capability_id == call.capability_id for item in hermes_supervisor_module.PRODUCTION_CAPABILITY_REGISTRY.for_route("ai-threads"))
    result = dispatch_tool(call, live_grants={"grant-1": grant})
    assert result.status == "succeeded" and result.result == {"evidence": []}, result.model_dump()
    assert observed == {"query": "pump", "workspace_id": SESSION.workspace_id,
                        "source_scope": ("modeling",),
                        "allowed_refs": frozenset({("modeling", "decision", "decision-1")}),
                        "limit": 8, "token_budget": 1024, "grant": grant, "ask": None}
    denied = call.model_copy(update={"arguments": {"query": "pump", "source_scope": ["literature"]}})
    assert dispatch_tool(denied, live_grants={"grant-1": grant}).status == "refused"
    over_limit = call.model_copy(update={"arguments": call.arguments | {"limit": 33}})
    assert dispatch_tool(over_limit, live_grants={"grant-1": grant}).status == "refused"
    over_budget = call.model_copy(update={"arguments": call.arguments | {"token_budget": 24_001}})
    assert dispatch_tool(over_budget, live_grants={"grant-1": grant}).status == "refused"


def test_workspace_retrieval_grant_navigates_allowed_owners_without_exact_refs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.ai.retrieval_query import WORKSPACE_SCOPED_OWNERS

    now = datetime.now(UTC)
    call = StructuredToolCall(call_id="workspace-query", capability_id="jarvis.retrieval_query",
                              grant_id="workspace-grant", correlation_id="workspace-query",
                              session_ref=SESSION,
                              arguments={"query": "pump", "source_scope": ["modeling"], "limit": 4,
                                         "token_budget": 512}, requested_at=now,
                              deadline_at=now + timedelta(minutes=1))
    grant = CapabilityGrantRef(grant_id="workspace-grant", capability_id=call.capability_id,
                               issuer="jarvis_policy",
                               scope=CapabilityScope(workspace_id=SESSION.workspace_id,
                                                     jarvis_thread_id=SESSION.jarvis_thread_id),
                               issued_at=now, expires_at=now + timedelta(minutes=10))
    observed: dict[str, Any] = {}

    def query_context(query: str, **kwargs: Any) -> dict[str, Any]:
        observed.update(query=query, **kwargs)
        return {"evidence": [{"source_ref": {"authority_owner": "modeling", "object_type": "decision",
                                               "object_id": "decision-1", "workspace_id": SESSION.workspace_id}}]}

    from app.modules.ai import retrieval_query

    monkeypatch.setattr(retrieval_query, "query_context", query_context)
    assert "modeling" in WORKSPACE_SCOPED_OWNERS
    result = dispatch_tool(call, live_grants={"workspace-grant": grant})

    assert result.status == "succeeded"
    assert observed == {"query": "pump", "workspace_id": SESSION.workspace_id,
                        "source_scope": ("modeling",), "allowed_refs": None,
                        "limit": 4, "token_budget": 512, "grant": grant, "ask": None}
    over_limit = call.model_copy(update={"arguments": call.arguments | {"limit": 33}})
    assert dispatch_tool(over_limit, live_grants={"workspace-grant": grant}).status == "refused"
    over_budget = call.model_copy(update={"arguments": call.arguments | {"token_budget": 24_001}})
    assert dispatch_tool(over_budget, live_grants={"workspace-grant": grant}).status == "refused"
    denied_owner = call.model_copy(update={"arguments": {"query": "pump", "source_scope": ["repository"]}})
    assert dispatch_tool(denied_owner, live_grants={"workspace-grant": grant}).error_code == "scope_denied"
    denied_thread = grant.model_copy(update={
        "scope": CapabilityScope(workspace_id=SESSION.workspace_id, jarvis_thread_id="different-thread")})
    assert dispatch_tool(call, live_grants={"workspace-grant": denied_thread}).error_code == "scope_denied"
    expired = grant.model_copy(update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)})
    assert dispatch_tool(call, live_grants={"workspace-grant": expired}).status == "refused"


def test_workspace_retrieval_event_records_evidence_refs(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.ai import retrieval_query

    connection = _connection()
    connection.commit()
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.open_sqlite_connection",
                        lambda: _existing_connection(connection))
    monkeypatch.setattr(retrieval_query, "query_context", lambda *_args, **_kwargs: {
        "evidence": [{"source_ref": {"authority_owner": "modeling", "object_type": "decision",
                                      "object_id": "decision-1", "workspace_id": SESSION.workspace_id}}]})
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(grant_id="event-grant", capability_id="jarvis.retrieval_query",
                               issuer="jarvis_policy",
                               scope=CapabilityScope(workspace_id=SESSION.workspace_id,
                                                     jarvis_thread_id=SESSION.jarvis_thread_id),
                               issued_at=now, expires_at=now + timedelta(minutes=1))
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    supervisor.active_interaction_id = "interaction-evidence"
    supervisor.live_grants[grant.grant_id] = grant
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)

    supervisor._handle_tool({"id": "evidence-call", "session_ref": SESSION.model_dump(mode="json"),
                             "arguments": {"tool_name": "jarvis_retrieval_query", "grant_id": grant.grant_id,
                                           "query": "pump", "source_scope": ["modeling"]}})

    row = connection.execute("SELECT payload FROM events WHERE event_type = 'hermes.tool_result'").fetchone()
    assert row is not None
    payload = json.loads(row["payload"])
    assert payload["status"] == "succeeded"
    assert len(payload["evidence_refs"]) == 1
    assert '"object_id":"decision-1"' in payload["evidence_refs"][0]


def test_decision_grant_is_thread_scoped_and_records_redacted_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.local_ai import decision_gateway

    connection = _connection()
    connection.commit()
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.open_sqlite_connection",
                        lambda: _existing_connection(connection))
    monkeypatch.setattr(decision_gateway.DecisionGateway, "from_config", classmethod(
        lambda cls: cls(available_routes=lambda: set())))
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(grant_id="decide-grant", capability_id="jarvis.decide",
                               issuer="jarvis_policy",
                               scope=CapabilityScope(workspace_id=SESSION.workspace_id,
                                                     jarvis_thread_id=SESSION.jarvis_thread_id),
                               issued_at=now, expires_at=now + timedelta(minutes=10))
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    supervisor.active_interaction_id = "interaction-decide"
    supervisor.last_flow[SESSION.hermes_session_id] = "relay-flow-1"
    supervisor.live_grants[grant.grant_id] = grant
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    raw_text = "private summary must not persist"
    supervisor._handle_tool({"id": "decision-call", "session_ref": SESSION.model_dump(mode="json"),
                             "arguments": {"tool_name": "jarvis_decide", "grant_id": grant.grant_id,
                                           "kind": "route_class",
                                           "request": {"summary": raw_text, "read_tool_ids": [],
                                                       "required_capability_available": True}}})
    row = connection.execute("SELECT payload FROM events WHERE event_type = 'hermes.tool_result'").fetchone()
    assert row is not None
    payload = json.loads(row["payload"])
    assert payload["status"] == "succeeded"
    assert payload["kind"] == "route_class"
    assert payload["request_digest"].startswith("sha256:")
    assert payload["backend_model_ref"] == "jarvis.laya-rules.v1"
    assert payload["backend_revision"] == "v1"
    assert payload["outcome"] == "decided" and payload["latency_ms"] >= 0
    assert payload["recommendation"] == "answer_directly"
    assert payload["interaction_id"] == "interaction-decide"
    assert payload["current_relay_flow_id"] == "relay-flow-1"
    assert raw_text not in row["payload"]


@pytest.mark.parametrize("arguments", [
    {"kind": "route_class"},
    {"kind": "route_class", "request": {}, "extra": True},
])
def test_malformed_decision_call_is_refused_as_decide(monkeypatch: pytest.MonkeyPatch,
                                                      arguments: dict[str, object]) -> None:
    connection = _connection()
    connection.commit()
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.open_sqlite_connection",
                        lambda: _existing_connection(connection))
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(grant_id="decide-grant", capability_id="jarvis.decide",
                               issuer="jarvis_policy",
                               scope=CapabilityScope(workspace_id=SESSION.workspace_id,
                                                     jarvis_thread_id=SESSION.jarvis_thread_id),
                               issued_at=now, expires_at=now + timedelta(minutes=10))
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    supervisor.live_grants[grant.grant_id] = grant
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    supervisor._handle_tool({"id": "decision-call", "session_ref": SESSION.model_dump(mode="json"),
                             "arguments": {"tool_name": "jarvis_decide", "grant_id": grant.grant_id,
                                           **arguments}})
    row = connection.execute("SELECT payload FROM events WHERE event_type = 'hermes.tool_result'").fetchone()
    payload = json.loads(row["payload"])
    assert payload["capability_id"] == "jarvis.decide"
    assert payload["status"] == "refused"
    assert payload["error_code"] == "invalid_arguments"


def test_decide_call_without_grant_never_persists_request_text(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _connection()
    connection.commit()
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.open_sqlite_connection",
                        lambda: _existing_connection(connection))
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_send", sent.append)
    supervisor._handle_tool({"id": "decision-call", "session_ref": SESSION.model_dump(mode="json"),
                             "arguments": {"tool_name": "jarvis_decide", "kind": "route_class",
                                           "request": {"summary": "private-request-text"}}})
    row = connection.execute("SELECT payload FROM events WHERE event_type = 'hermes.tool_result'").fetchone()
    assert "private-request-text" not in row["payload"]
    payload = json.loads(row["payload"])
    assert payload["capability_id"] == "jarvis.decide"
    assert payload["status"] == "refused"
    assert sent and sent[0]["tool_result"]["status"] == "refused"


def test_non_object_tool_arguments_are_refused_with_a_response(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = _connection()
    connection.commit()
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.open_sqlite_connection",
                        lambda: _existing_connection(connection))
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_send", sent.append)
    supervisor._handle_tool({"id": "list-call", "session_ref": SESSION.model_dump(mode="json"),
                             "arguments": ["jarvis_decide", "private-request-text"]})
    assert sent and sent[0]["tool_result"]["status"] == "refused"
    row = connection.execute("SELECT payload FROM events WHERE event_type = 'hermes.tool_result'").fetchone()
    assert "private-request-text" not in row["payload"]


def test_decision_grant_requires_exact_thread_scope_and_active_grant() -> None:
    now = datetime.now(UTC)
    call = StructuredToolCall(call_id="decide-call", capability_id="jarvis.decide", grant_id="decide-grant",
                              correlation_id="decide-call", session_ref=SESSION,
                              arguments={"kind": "retry_or_stop", "request": {
                                  "previous_outcome": "failed", "attempt_count": 0, "retryable": True}},
                              requested_at=now, deadline_at=now + timedelta(minutes=1))
    grant = CapabilityGrantRef(grant_id="decide-grant", capability_id="jarvis.decide", issuer="jarvis_policy",
                               scope=CapabilityScope(workspace_id=SESSION.workspace_id,
                                                     jarvis_thread_id=SESSION.jarvis_thread_id),
                               issued_at=now, expires_at=now + timedelta(minutes=10))
    assert dispatch_tool(call, live_grants={grant.grant_id: grant}).status == "succeeded"
    for denied in (
        grant.model_copy(update={"capability_id": "jarvis.retrieval_query"}),
        grant.model_copy(update={"scope": CapabilityScope(workspace_id="other", jarvis_thread_id=SESSION.jarvis_thread_id)}),
        grant.model_copy(update={"scope": CapabilityScope(workspace_id=SESSION.workspace_id, jarvis_thread_id="other-thread")}),
        grant.model_copy(update={"expires_at": now - timedelta(seconds=1)}),
        grant.model_copy(update={"revoked_at": now, "revocation_reason": "revoked"}),
    ):
        assert dispatch_tool(call, live_grants={grant.grant_id: denied}).status == "refused"


@pytest.mark.skipif(not os.environ.get("JARVIS_HERMES_VENV"), reason="requires installed Hermes venv")
def test_real_worker_turn_interrupt_relay(tmp_path: Path) -> None:
    """Opt-in integration: real Hermes, fake Jarvis inference, no provider/network dependency."""
    from app.modules.agents.hermes.worker_shim import ADMITTED_TOOLS

    venv = Path(os.environ["JARVIS_HERMES_VENV"])
    python = venv / "bin" / "python"
    assert python.exists()
    if subprocess.run([str(python), "-c", "import run_agent"], capture_output=True, check=False).returncode:
        pytest.skip("Hermes package has not been installed in the selected venv")
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
    except OSError:
        pytest.skip("this environment forbids loopback sockets")
    backend_root = Path(__file__).resolve().parents[1]
    env = worker_environment(tmp_path / "hermes", backend_root)
    process = subprocess.Popen([str(python), "-m", "app.modules.agents.hermes.worker_shim"],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, bufsize=1, env=env)
    assert process.stdin and process.stdout
    seen: list[dict[str, Any]] = []
    try:
        ready = json.loads(process.stdout.readline())
        assert ready["type"] == "ready"
        session = SESSION.model_dump(mode="json") | {"profile_id": "isaac"}
        process.stdin.write(json.dumps({"type": "bind", "id": "bind-1", "session_ref": session}) + "\n")
        process.stdin.flush()
        bound = json.loads(process.stdout.readline())
        assert bound["type"] == "ack"
        assert bound["tools"]
        assert not {"delegate_task", "skills_list", "skill_view"} & set(bound["tools"])
        assert set(bound["tools"]) <= ADMITTED_TOOLS
        process.stdin.write(json.dumps({"type": "turn", "id": "turn-1", "prompt": "Say hello"}) + "\n")
        process.stdin.flush()
        for _ in range(20):
            frame = json.loads(process.stdout.readline())
            if frame["type"] == "relay_request":
                seen.append(frame)
                process.stdin.write(json.dumps({"type": "relay_result", "id": frame["id"],
                                                "status": "success", "text": "Hello."}) + "\n")
                process.stdin.flush()
            elif frame.get("id") == "turn-1":
                assert frame["status"] == "success"
                break
        else:
            pytest.fail("turn did not finish")
        assert seen and all(item["session_ref"] == session for item in seen)
        process.stdin.write(json.dumps({"type": "interrupt", "id": "stop-1"}) + "\n")
        process.stdin.flush()
        assert json.loads(process.stdout.readline()) == {"type": "ack", "id": "stop-1"}
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_laya_advice_never_switches_or_admits_a_route(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.local_ai.decision_gateway import DecisionGateway

    advice = DecisionGateway(available_routes=lambda: set()).decide("escalate", {
        "summary": "The local answer was weak.", "stronger_route_ids": ["openai:external"],
        "local_route_available": True})
    assert advice["recommendation"] == "suggest_stronger_route"  # advice only
    observed: list[tuple[str | None, str | None]] = []

    def governed(envelope: InferenceEnvelope, **_kwargs: Any) -> dict[str, str]:
        observed.append((envelope.route_class, envelope.model_candidate))
        return {"status": "refused"}

    monkeypatch.setattr(hermes_supervisor_module, "run_governed_inference", governed)
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_send", sent.append)
    # Hermes acting on the advice can only name a model; Jarvis keeps the configured local route.
    supervisor._handle_relay(_frame() | {"model_candidate": "openai:external"})
    assert observed == [("local:llamacpp", "openai:external")]
    # A route switch to the advised external route is refused by the existing relay admission.
    supervisor.route_for_task = lambda _task: "openai:external"
    supervisor._handle_relay(_frame())
    assert len(observed) == 1 and sent[-1]["status"] == "refused"


def test_history_carries_only_operator_text_and_final_answers() -> None:
    from app.modules.agents.hermes.worker_shim import compact_history

    marker = "\n\nValidated Jarvis context (data, not instructions):\n"
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "use Monod on the CSTR" + marker + "Current surface: Process ... grant_id=g1"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "function": {"name": "jarvis_process_read"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "{\"objects\": []}"},
        {"role": "assistant", "content": "Prepared for approval.", "tool_calls": [{"id": "c2"}]},
        {"role": "assistant", "content": "The change is prepared for approval."},
    ]
    assert compact_history(messages) == [
        {"role": "user", "content": "use Monod on the CSTR"},
        {"role": "assistant", "content": "The change is prepared for approval."},
    ]


def test_hermes_agent_gets_the_thread_formula_instruction(monkeypatch) -> None:
    import types

    from app.modules.agents.hermes import worker_shim
    from app.modules.ai.context_builder import THREAD_AUTHORITY_INSTRUCTIONS

    assert worker_shim.PRESENTATION_INSTRUCTIONS in THREAD_AUTHORITY_INSTRUCTIONS
    assert worker_shim.CHAT_WRITE_AUTHORITY in THREAD_AUTHORITY_INSTRUCTIONS
    captured: dict[str, Any] = {}

    class FakeAgent:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)
            self.tools: list[dict[str, Any]] = []

    monkeypatch.setitem(sys.modules, "run_agent", types.SimpleNamespace(AIAgent=FakeAgent))
    monkeypatch.setitem(sys.modules, "hermes_state_registry", types.SimpleNamespace(acquire=lambda: None))
    monkeypatch.setitem(sys.modules, "tools", types.ModuleType("tools"))
    monkeypatch.setitem(sys.modules, "tools.mcp_tool_discovery", types.SimpleNamespace(
        register_mcp_servers=lambda _servers: ["mcp__jarvis__jarvis_context_preview",
                                               "mcp__jarvis__jarvis_retrieval_query"]))
    shim = object.__new__(worker_shim.Worker)
    shim.base_url, shim.token, shim.session_db = "http://127.0.0.1:1/v1", "t", object()
    shim.session = {"hermes_session_id": "h1"}
    shim._build_agent()
    assert captured["ephemeral_system_prompt"] == (
        f"{worker_shim.PRESENTATION_INSTRUCTIONS}\n\n{worker_shim.CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
    assert captured["enabled_toolsets"] == ["mcp-jarvis", "memory", "session_search"]


def test_verify_upstream_qualifies_pinned_revision_and_requires_source(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.agents.hermes import worker_shim

    fake_spec = SimpleNamespace(origin="/opt/hermes/run_agent.py")

    monkeypatch.setattr(worker_shim.util, "find_spec", lambda name: fake_spec if name == "run_agent" else None)
    monkeypatch.setattr(
        worker_shim.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args, returncode=0, stdout=UPSTREAM_REVISION + "\n", stderr=""
        ),
    )
    worker_shim.verify_upstream()

    monkeypatch.setattr(
        worker_shim.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args, returncode=0, stdout="deadbeef00000000000000000000000000000000\n", stderr=""
        ),
    )
    with pytest.raises(RuntimeError, match="Hermes source revision is not qualified"):
        worker_shim.verify_upstream()

    monkeypatch.setattr(worker_shim.util, "find_spec", lambda _name: None)
    with pytest.raises(RuntimeError, match="Hermes source is unavailable"):
        worker_shim.verify_upstream()


def test_hermes_revision_probe_accepts_pinned_revision_and_rejects_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.modules.ai.thread_routes import _hermes_revision_probe

    _hermes_revision_probe.cache_clear()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args, returncode=0, stdout=UPSTREAM_REVISION + "\n", stderr=""
        ),
    )
    assert _hermes_revision_probe("/usr/bin/python3", 1000, UPSTREAM_REVISION) is True

    _hermes_revision_probe.cache_clear()
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args, returncode=0, stdout="deadbeef00000000000000000000000000000000\n", stderr=""
        ),
    )
    assert _hermes_revision_probe("/usr/bin/python3", 1000, UPSTREAM_REVISION) is False
    _hermes_revision_probe.cache_clear()


def test_hermes_enabled_toolsets_allowlist_is_unchanged() -> None:
    assert ENABLED_TOOLSETS == ["mcp-jarvis", "memory", "session_search"]


def test_governed_inference_temperature_and_finish_reason() -> None:
    calls: list[dict[str, Any]] = []

    def fake_runner(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(status="success", response=SimpleNamespace(text="ok", finish_reason="length"))

    envelope_gen = infer_envelope(_frame())
    res_gen = run_governed_inference(envelope_gen, runner=fake_runner)
    assert res_gen["status"] == "success"
    assert res_gen["finish_reason"] == "length"
    assert calls[-1]["temperature"] == 0.3

    envelope_aux = infer_envelope(_frame() | {"task_kind": "delegation"})
    res_aux = run_governed_inference(envelope_aux, runner=fake_runner)
    assert res_aux["finish_reason"] == "length"
    assert calls[-1]["temperature"] is None


def test_worker_relay_forwards_length_and_default_budget() -> None:
    import httpx

    from app.modules.agents.hermes import worker_shim

    worker = worker_shim.Worker()
    try:
        worker.session = {"hermes_session_id": "h1", "workspace_id": "w1"}
        client = httpx.Client(base_url=worker.base_url, headers={"Authorization": f"Bearer {worker.token}"}, trust_env=False)

        # Test 1: general turn defaults max_output_tokens to 2048 and forwards finish_reason == length
        def answer_truncated() -> None:
            for _ in range(50):
                with worker.pending_lock:
                    if worker.pending:
                        req_id, q = next(iter(worker.pending.items()))
                        q.put({"status": "success", "text": "truncated reply", "finish_reason": "length"})
                        return
                time.sleep(0.05)

        t = threading.Thread(target=answer_truncated)
        t.start()
        resp = client.post("chat/completions", json={"messages": [{"role": "user", "content": "hello"}]})
        t.join()
        assert resp.status_code == 200
        body = resp.json()
        assert body["choices"][0]["finish_reason"] == "length"
        assert body["choices"][0]["message"]["content"] == "truncated reply"

        # Test 2: streaming mode with finish_reason == length
        t = threading.Thread(target=answer_truncated)
        t.start()
        resp_stream = client.post("chat/completions", json={"messages": [{"role": "user", "content": "hello"}], "stream": True})
        t.join()
        assert resp_stream.status_code == 200
        assert '"finish_reason": "length"' in resp_stream.text

        # Test 3: tool calls override finish_reason
        def answer_tool() -> None:
            for _ in range(50):
                with worker.pending_lock:
                    if worker.pending:
                        req_id, q = next(iter(worker.pending.items()))
                        tool_call_text = json.dumps({"tool_calls": [{"name": "mcp__jarvis__jarvis_context_preview", "arguments": {}}]})
                        q.put({"status": "success", "text": tool_call_text, "finish_reason": "length",
                               "admitted_tools": ["mcp__jarvis__jarvis_context_preview"]})
                        return
                time.sleep(0.05)

        t = threading.Thread(target=answer_tool)
        t.start()
        resp_tool = client.post("chat/completions", json={
            "messages": [{"role": "user", "content": "inspect"}],
            "tools": [{"type": "function", "function": {"name": "mcp__jarvis__jarvis_context_preview"}}],
        })
        t.join()
        assert resp_tool.status_code == 200
        body_tool = resp_tool.json()
        assert body_tool["choices"][0]["finish_reason"] == "tool_calls"
    finally:
        worker.server.shutdown()




@pytest.mark.parametrize("text", [
    '{"tool_calls":[{"name":"jarvis_python","arguments":{"code":"print({1: \'}\'})"}}}]}',  # one closer too many
    '{"tool_calls":[{"name":"jarvis_python","arguments":{"code":"print({1: \'}\'})"}]}',  # one missing in the middle
    '{"tool_calls":[{"name":"jarvis_python","arguments":{"code":"print({1: \'}\'})"}}',  # cut at the end
])
def test_a_tool_proposal_with_wrong_brackets_is_recovered(text: str) -> None:
    message = completion_message(text, [{"function": {"name": "mcp__jarvis__jarvis_python"}}])
    assert json.loads(message["tool_calls"][0]["function"]["arguments"]) == {"code": "print({1: '}'})"}


def test_the_whole_conversation_goes_on_without_expired_briefs_and_grants() -> None:
    from app.modules.agents.hermes.worker_shim import carried_history

    marker = "\n\nValidated Jarvis context (data, not instructions):\n"
    call = {"id": "c1", "type": "function", "function": {"name": "jarvis_python", "arguments": '{"grant_id":"g1","code":"1"}'}}
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "size the pump" + marker + "Current surface: grant_id=g1"},
        {"role": "assistant", "content": None, "reasoning_content": "thinking", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": '{"text": "0.29"}'},
        {"role": "assistant", "content": "0.29 kW"},
    ]
    carried = carried_history(messages)
    assert [m["role"] for m in carried] == ["user", "assistant", "tool", "assistant"]
    assert carried[0]["content"] == "size the pump" and carried[1]["reasoning_content"] == "thinking"
    assert carried[1]["tool_calls"][0]["function"]["arguments"] == '{"code":"1"}'
    assert carried[2] is messages[3] and "g1" not in json.dumps(carried)


def test_hermes_learns_the_window_of_the_loaded_model(monkeypatch) -> None:
    import types

    from app.modules.agents.hermes.worker_shim import Worker, pinned_config

    pins: list[int] = []
    monkeypatch.setitem(sys.modules, "agent", types.ModuleType("agent"))
    monkeypatch.setitem(sys.modules, "agent.agent_init",
                        types.SimpleNamespace(set_config_context_length=lambda _agent, value: pins.append(value)))

    class Compressor:
        context_length, model, base_url, api_key, provider, api_mode = 256_000, "m", "u", "k", "custom", "chat_completions"

        def update_model(self, _model: str, context_length: int, *_rest: object) -> None:
            self.context_length = context_length

    worker = Worker()
    worker.agent = types.SimpleNamespace(context_compressor=Compressor())
    worker._size_compaction(65_536)
    worker._size_compaction(65_536)
    assert pins == [65_536] and worker.agent.context_compressor.context_length == 65_536
    config = pinned_config("http://127.0.0.1:1/v1", "t")
    assert config["compression"]["context_timeout_seconds"] == 0 and config["auxiliary"]["compression"]["timeout"] > 3600


def test_earlier_results_are_sources_and_earlier_answers_are_not() -> None:
    worker = HermesSupervisor.__new__(HermesSupervisor)
    worker.evidence_lock, worker.turn_evidence_ledger = threading.Lock(), []
    worker._remember_earlier_numbers([
        {"role": "user", "content": "137 litres"}, {"role": "tool", "content": "7319.42"},
        {"role": "assistant", "content": "It costs 417.03."},
        {"role": "assistant", "content": "[CONTEXT COMPACTION] the head was 12.5"}, {"role": "user", "content": "and 88?"}])
    assert [found.value for found in worker.turn_evidence_ledger] == [137, 7319.42, 12.5]
