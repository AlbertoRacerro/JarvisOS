"""Acceptance tests for Hermes' final tool-result prompt block."""
from __future__ import annotations

import sqlite3
import sys
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.modules.agents.hermes import supervisor as supervisor_module
from app.modules.agents.hermes.roles import get_role_instructions
from app.modules.agents.hermes.supervisor import LIGHT_ROLE_LINE, HermesSupervisor
from app.modules.agents.hermes.worker_shim import (
    CHAT_WRITE_AUTHORITY,
    COMPACT_METHODOLOGY,
    CONVERSATION_RULES,
    FINAL_TOOL_RESULT_RULES,
    PRESENTATION_INSTRUCTIONS,
    RULES_METHODOLOGY,
    Worker,
)
from app.modules.ai.agent_contracts import AgentSessionRef


def test_local_full_turn_ends_with_rules_but_light_turn_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE ai_jobs (input_tokens INTEGER, output_tokens INTEGER, latency_ms INTEGER, "
        "status TEXT, model_id TEXT, created_at TEXT, route_reason_json TEXT)"
    )
    monkeypatch.setattr(supervisor_module, "open_sqlite_connection", lambda: db)
    monkeypatch.setattr(
        "app.modules.local_ai.runtime.model_registry.get_active_model_entry",
        lambda: None,
    )
    supervisor = HermesSupervisor("unused", route_for_role=lambda _role: "local:fake")
    supervisor.session = AgentSessionRef(
        jarvis_thread_id="thread-427",
        hermes_session_id="session-427",
        profile_id="isaac",
        workspace_id="default",
        generation=1,
        upstream_revision=supervisor_module.UPSTREAM_REVISION,
    )
    monkeypatch.setattr(supervisor, "_alive", lambda: True)
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    monkeypatch.setattr(supervisor, "_await", lambda _request_id, **_kwargs: {"status": "failed"})
    try:
        supervisor.turn("Question")
        assert supervisor.compact_system_prompt.endswith(f"{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}")
        assert supervisor.compact_system_prompt.startswith(f"{get_role_instructions('isaac')}\n\n")

        supervisor.turn("Question", light=True)
        assert supervisor.compact_system_prompt == LIGHT_ROLE_LINE
        assert CHAT_WRITE_AUTHORITY not in supervisor.compact_system_prompt
        assert FINAL_TOOL_RESULT_RULES not in supervisor.compact_system_prompt
    finally:
        db.close()


@pytest.mark.parametrize("role_id", [None, "isaac"])
def test_cloud_agent_prompt_ends_with_rules_for_default_and_role(
    monkeypatch: pytest.MonkeyPatch, role_id: str | None
) -> None:
    captured: dict[str, Any] = {}

    class FakeAgent:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)
            self.tools = [{"function": {"name": "mcp__jarvis__jarvis_context_preview"}}]

    mock_run_agent = ModuleType("run_agent")
    mock_run_agent.AIAgent = FakeAgent  # type: ignore[attr-defined]
    mock_registry = ModuleType("hermes_state_registry")
    mock_registry.acquire = MagicMock(return_value="fake_db")  # type: ignore[attr-defined]
    mock_discovery = ModuleType("tools.mcp_tool_discovery")
    mock_discovery.register_mcp_servers = MagicMock(  # type: ignore[attr-defined]
        return_value=["mcp__jarvis__jarvis_context_preview", "mcp__jarvis__jarvis_retrieval_query"]
    )
    monkeypatch.setitem(sys.modules, "run_agent", mock_run_agent)
    monkeypatch.setitem(sys.modules, "hermes_state_registry", mock_registry)
    monkeypatch.setitem(sys.modules, "tools.mcp_tool_discovery", mock_discovery)

    worker = Worker.__new__(Worker)
    worker.token = "test-token"
    worker.base_url = "http://127.0.0.1:1/v1"
    worker.session = ({"profile_id": role_id, "hermes_session_id": "session-427"}
                      if role_id is not None else {"hermes_session_id": "session-427"})
    worker.session_db = object()
    worker.tool_names = []
    worker._build_agent()

    base = PRESENTATION_INSTRUCTIONS if role_id is None else get_role_instructions(role_id)
    assert captured["ephemeral_system_prompt"] == f"{base}\n\n{CHAT_WRITE_AUTHORITY}\n\n{FINAL_TOOL_RESULT_RULES}"


def test_methodology_keeps_doi_url_rule_but_delegates_numbers() -> None:
    assert "never invent a DOI or URL" in COMPACT_METHODOLOGY
    assert "never invent a DOI, URL or number" not in COMPACT_METHODOLOGY
    assert "Copy every number exactly from tool results." in FINAL_TOOL_RESULT_RULES
    assert "Fix and retry refused or failed calls" in FINAL_TOOL_RESULT_RULES
    assert "neither means data is missing" in FINAL_TOOL_RESULT_RULES
    assert "reasonable engineering default" in FINAL_TOOL_RESULT_RULES
    assert "say why" in FINAL_TOOL_RESULT_RULES
    assert "reliability" in FINAL_TOOL_RESULT_RULES
    assert "datum needed for rigor" in FINAL_TOOL_RESULT_RULES
    assert "why no default fits" in FINAL_TOOL_RESULT_RULES
    assert "concrete options" in FINAL_TOOL_RESULT_RULES
    assert "ask how to proceed" in FINAL_TOOL_RESULT_RULES
    assert "web search" not in FINAL_TOOL_RESULT_RULES.lower()
    assert "give no number" not in FINAL_TOOL_RESULT_RULES
    assert len(FINAL_TOOL_RESULT_RULES.split()) <= 60


def _prompt_for(monkeypatch: pytest.MonkeyPatch, profile_id: str | None, *, light: bool, prose: bool) -> str:
    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE ai_jobs (input_tokens INTEGER, output_tokens INTEGER, latency_ms INTEGER, "
        "status TEXT, model_id TEXT, created_at TEXT, route_reason_json TEXT)"
    )
    monkeypatch.setattr(supervisor_module, "open_sqlite_connection", lambda: db)
    monkeypatch.setattr("app.modules.local_ai.runtime.model_registry.get_active_model_entry", lambda: None)
    supervisor = HermesSupervisor("unused", route_for_role=lambda _role: "local:fake")
    supervisor.bench_intermediate_prose = prose
    supervisor.session = AgentSessionRef(
        jarvis_thread_id="thread-464",
        hermes_session_id="session-464",
        profile_id=profile_id,
        workspace_id="default",
        generation=1,
        upstream_revision=supervisor_module.UPSTREAM_REVISION,
    )
    monkeypatch.setattr(supervisor, "_alive", lambda: True)
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    monkeypatch.setattr(supervisor, "_await", lambda _request_id, **_kwargs: {"status": "failed"})
    try:
        supervisor.turn("Question", light=light)
        return supervisor.compact_system_prompt
    finally:
        db.close()


@pytest.mark.parametrize("profile_id", ["isaac", "default"])
@pytest.mark.parametrize("prose", [False, True])
def test_conversation_rules_sit_after_methodology_on_default_role_turn(
    monkeypatch: pytest.MonkeyPatch, profile_id: str, prose: bool
) -> None:
    expected = f"{get_role_instructions('isaac')}\n\n{RULES_METHODOLOGY}\n\n{CONVERSATION_RULES}"
    if prose:
        expected += "\n\n" + supervisor_module.INTERMEDIATE_PROSE_INSTRUCTIONS
    expected += "\n\n" + CHAT_WRITE_AUTHORITY + "\n\n" + FINAL_TOOL_RESULT_RULES
    assert _prompt_for(monkeypatch, profile_id, light=False, prose=prose) == expected


@pytest.mark.parametrize("prose", [False, True])
@pytest.mark.parametrize("role_id", ["gregor", "q", "alfred"])
def test_conversation_rules_absent_on_other_roles(
    monkeypatch: pytest.MonkeyPatch, role_id: str, prose: bool
) -> None:
    expected = f"{get_role_instructions(role_id)}\n\n{COMPACT_METHODOLOGY}"
    if prose:
        expected += "\n\n" + supervisor_module.INTERMEDIATE_PROSE_INSTRUCTIONS
    expected += "\n\n" + CHAT_WRITE_AUTHORITY + "\n\n" + FINAL_TOOL_RESULT_RULES
    assert _prompt_for(monkeypatch, role_id, light=False, prose=prose) == expected
    assert CONVERSATION_RULES not in expected


@pytest.mark.parametrize("prose", [False, True])
@pytest.mark.parametrize("profile_id", ["isaac", "gregor"])
def test_conversation_rules_absent_on_light_turns(
    monkeypatch: pytest.MonkeyPatch, profile_id: str, prose: bool
) -> None:
    expected = LIGHT_ROLE_LINE
    if prose:
        expected += "\n\n" + supervisor_module.INTERMEDIATE_PROSE_INSTRUCTIONS
    assert _prompt_for(monkeypatch, profile_id, light=True, prose=prose) == expected


def test_conversation_rules_word_cap_and_markers() -> None:
    # Measured after amendment 2 (override sentence replaced by the short `Understood:` sentence): 209 words.
    assert len(CONVERSATION_RULES.split()) == 209 <= 220
    assert "Format override" not in CONVERSATION_RULES
    for marker in ("Understood:", "Assumptions:", "Questions:", "from the project:", "exists", "to connect", "missing"):
        assert marker in CONVERSATION_RULES
