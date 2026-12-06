"""Offline acceptance tests for Spec 416 — KNOWLEDGE-VIEW-SCOPE-1."""
from __future__ import annotations

import copy
import json
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes.broker_mcp import _KNOWLEDGE_READ_TOOL, _TOOLS
from app.modules.agents.hermes.knowledge_read_tool import (
    _ALLOWED_VIEWS,
    _ALLOWED_VIEWS_ORDER,
    _VIEW_GROUPS,
    dispatch_knowledge_read_tool,
    scope_knowledge_views,
)
from app.modules.agents.hermes.supervisor import (
    RELAY_TOOL_PROTOCOL,
    HermesSupervisor,
    _local_tool_prompt,
    compact_tool_schemas,
    infer_envelope,
    scope_frame_knowledge_views,
    tool_response_schema,
)
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.ai.thread_service import _turn_tools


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
        "jarvis_thread_id": "thread-416",
        "hermes_session_id": "session-416",
        "profile_id": "isaac",
        "workspace_id": "default",
        "generation": 1,
        "upstream_revision": "test",
    }


def test_view_groups_cover_all_allowed_views_without_unknowns() -> None:
    """AC 1: every view in _ALLOWED_VIEWS belongs to >= 1 group and every group view resolves."""
    assert _ALLOWED_VIEWS == frozenset(_ALLOWED_VIEWS_ORDER)
    assert len(_ALLOWED_VIEWS_ORDER) == len(_ALLOWED_VIEWS)

    grouped: set[str] = set()
    for group_name, views in _VIEW_GROUPS.items():
        unknown = set(views) - _ALLOWED_VIEWS
        assert not unknown, f"Group {group_name} has unknown views: {unknown}"
        grouped.update(views)

    missing = _ALLOWED_VIEWS - grouped
    assert not missing, f"Views missing from _VIEW_GROUPS: {missing}"


def test_process_and_versions_surfaces_scope_local_prompt() -> None:
    """AC 2: process local prompt has flowsheet_profiles/balance_closure, not version_pareto; versions is reversed."""
    question = "What is the result?"

    process_names = _turn_tools("process", question)
    process_tools = scope_frame_knowledge_views(
        {"tools": _broker_tools(process_names), "allowed_tools": process_names},
        question=question,
    )["tools"]
    process_frame = {
        "id": "relay-process",
        "session_ref": _session_dict(),
        "messages": [{"role": "user", "content": question}],
        "tools": compact_tool_schemas(process_tools),
        "allowed_tools": process_names,
    }
    process_prompt = infer_envelope(process_frame, route_class="local:llamacpp").prompt
    assert "flowsheet_profiles" in process_prompt
    assert "balance_closure" in process_prompt
    assert "version_pareto" not in process_prompt

    versions_names = _turn_tools("versions", question)
    versions_tools = scope_frame_knowledge_views(
        {"tools": _broker_tools(versions_names), "allowed_tools": versions_names},
        question=question,
    )["tools"]
    versions_frame = {
        "id": "relay-versions",
        "session_ref": _session_dict(),
        "messages": [{"role": "user", "content": question}],
        "tools": compact_tool_schemas(versions_tools),
        "allowed_tools": versions_names,
    }
    versions_prompt = infer_envelope(versions_frame, route_class="local:llamacpp").prompt
    assert "version_pareto" in versions_prompt
    assert "flowsheet_profiles" not in versions_prompt
    assert "balance_closure" not in versions_prompt


def test_no_surface_no_match_fallback_returns_full_ordered_enum() -> None:
    """AC 3: no surface and no matching question word returns every view in _ALLOWED_VIEWS order."""
    assert scope_knowledge_views("none", "What is the result?") == list(_ALLOWED_VIEWS_ORDER)
    assert scope_knowledge_views(None, "Hello there") == list(_ALLOWED_VIEWS_ORDER)
    assert scope_knowledge_views("", "") == list(_ALLOWED_VIEWS_ORDER)


def test_surface_and_question_word_rules() -> None:
    """Surface mapping (studio -> process, bluecad -> design) and fixed question-word matching."""
    studio_views = scope_knowledge_views("studio", "Summarize")
    assert "flowsheet_profiles" in studio_views
    assert "version_pareto" not in studio_views

    design_views = scope_knowledge_views("bluecad", "Summarize")
    assert "fmea_checklist" in design_views
    assert "regulation_impact" in design_views
    assert "flowsheet_profiles" not in design_views

    mixed_views = scope_knowledge_views("process", "Compare pareto versions")
    assert "flowsheet_profiles" in mixed_views
    assert "version_pareto" in mixed_views

    word_only_views = scope_knowledge_views("none", "Check fmea failure risks")
    assert "fmea_checklist" in word_only_views
    assert "workspaces" in word_only_views
    assert "version_pareto" not in word_only_views


def test_tool_response_schema_has_exact_scoped_view_enum() -> None:
    """AC 4: tool_response_schema grammar carries the exact scoped enum for view."""
    question = "What is the result?"
    names = _turn_tools("process", question)
    scoped = scope_frame_knowledge_views(
        {"tools": _broker_tools(names), "allowed_tools": names},
        question=question,
    )["tools"]
    compact = compact_tool_schemas(scoped)
    grammar = tool_response_schema(compact)
    branches = grammar["oneOf"][1]["properties"]["tool_calls"]["items"]["anyOf"]
    kr_branches = [b for b in branches if b["properties"]["name"] == {"const": "mcp__jarvis__jarvis_knowledge_read"}]
    assert [b["properties"]["arguments"]["properties"]["view"]["const"] for b in kr_branches] == scope_knowledge_views(
        "process", question
    )


def test_dispatch_still_accepts_out_of_scope_valid_view(tmp_path: Any, monkeypatch: Any) -> None:
    """AC 5: dispatch_knowledge_read_tool still accepts any valid view in _ALLOWED_VIEWS."""
    db_path = tmp_path / "jarvis.db"
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    initialize_database()
    assert db_path.parent.exists()
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO workspaces (id, name, created_at, updated_at) VALUES (?, ?, ?, ?)",
            ("default", "Default", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
        )
        conn.commit()

    # On a versions turn, calc_runs is outside scope_knowledge_views("versions", "What is the result?").
    assert "calc_runs" not in scope_knowledge_views("versions", "What is the result?")

    now = datetime.now(UTC)
    session = AgentSessionRef(**_session_dict())
    grant = CapabilityGrantRef(
        grant_id="grant-kr-416",
        capability_id="jarvis.knowledge_read",
        scope=CapabilityScope(workspace_id="default"),
        issued_at=now,
        expires_at=now + timedelta(minutes=5),
        issuer="jarvis_policy",
    )
    call = StructuredToolCall(
        call_id=str(uuid4()),
        capability_id="jarvis.knowledge_read",
        grant_id=grant.grant_id,
        arguments={"view": "calc_runs"},
        requested_at=now,
        deadline_at=now + timedelta(minutes=1),
        correlation_id="corr-416",
        session_ref=session,
    )
    result, err = dispatch_knowledge_read_tool(call, "default", "failed", grant=grant)
    assert err == "failed"
    assert result is not None
    assert result["view"] == "calc_runs"


def test_local_tool_prompt_renders_enums_as_pipe_and_non_enums_as_type() -> None:
    """AC 7: _local_tool_prompt joins enum values with '|' and keeps type for non-enum parameters."""
    tool = {
        "type": "function",
        "function": {
            "name": "mcp__jarvis__jarvis_knowledge_read",
            "description": _KNOWLEDGE_READ_TOOL["description"],
            "parameters": copy.deepcopy(_KNOWLEDGE_READ_TOOL["inputSchema"]),
        },
    }
    prompted = _local_tool_prompt(tool)
    assert prompted["parameters"]["solver_kind"] == "cfd|dynamic|fem|runner"
    assert prompted["parameters"]["workspace_id"] == "string"


def test_module_level_schema_not_mutated_and_empty_allowed_tools_unaffected() -> None:
    """Broker schema stays intact; empty allowed_tools frames are untouched."""
    original_enum = list(_KNOWLEDGE_READ_TOOL["inputSchema"]["properties"]["view"]["enum"])
    assert original_enum == list(_ALLOWED_VIEWS_ORDER)

    names = _turn_tools("process", "What is the result?")
    frame = {"tools": _broker_tools(names), "allowed_tools": names}
    scope_frame_knowledge_views(frame, question="What is the result?")
    assert _KNOWLEDGE_READ_TOOL["inputSchema"]["properties"]["view"]["enum"] == original_enum

    empty_frame = {"tools": _broker_tools(names), "allowed_tools": []}
    before = copy.deepcopy(empty_frame["tools"])
    scope_frame_knowledge_views(empty_frame, question="What is the result?")
    assert empty_frame["tools"] == before


def test_handle_relay_narrows_prompt_and_grammar_on_local_route(tmp_path: Any, monkeypatch: Any) -> None:
    """End-to-end _handle_relay narrows view enum in local prompt and structured_output_schema."""
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    initialize_database()
    captured: list[dict[str, Any]] = []
    written: list[dict[str, Any]] = []

    def fake_runner(**kwargs: Any) -> Any:
        captured.append(kwargs)
        return SimpleNamespace(
            status="success",
            flow_id="flow-416",
            response=SimpleNamespace(
                text='{"tool_calls":[{"name":"mcp__jarvis__jarvis_knowledge_read","arguments":{"view":"flowsheet_profiles"}}]}',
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
    supervisor.active_turn_prompt = "What is the result?"
    monkeypatch.setattr(supervisor, "_send", lambda payload: written.append(payload))

    names = _turn_tools("process", supervisor.active_turn_prompt)
    frame = {
        "id": "relay-416",
        "session_ref": _session_dict(),
        "task_kind": "general",
        "messages": [{"role": "user", "content": supervisor.active_turn_prompt}],
        "tools": _broker_tools(names),
        "allowed_tools": names,
    }
    supervisor._handle_relay(frame)

    assert len(captured) == 1
    payload = json.loads(captured[0]["user_prompt"].removesuffix(RELAY_TOOL_PROTOCOL))
    kr_prompt = next(t for t in payload["tools"] if t["name"] == "mcp__jarvis__jarvis_knowledge_read")
    view_choices = kr_prompt["parameters"]["view"].split("|")
    assert view_choices == scope_knowledge_views("process", "What is the result?")
    assert "flowsheet_profiles" in view_choices
    assert "version_pareto" not in view_choices

    branches = captured[0]["structured_output_schema"]["oneOf"][1]["properties"]["tool_calls"]["items"]["anyOf"]
    kr_branches = [b for b in branches if b["properties"]["name"] == {"const": "mcp__jarvis__jarvis_knowledge_read"}]
    assert [b["properties"]["arguments"]["properties"]["view"]["const"] for b in kr_branches] == view_choices
    assert _KNOWLEDGE_READ_TOOL["inputSchema"]["properties"]["view"]["enum"] == list(_ALLOWED_VIEWS_ORDER)
    assert written and written[0]["status"] == "success"
