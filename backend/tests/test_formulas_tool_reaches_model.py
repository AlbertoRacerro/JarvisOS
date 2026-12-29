"""The formulas tool reaches the model in an ordinary turn, in a conversation without a project and in a turn with private
documents (it reads nothing of the project and sends nothing out)."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

import app.modules.agents.hermes.supervisor as supervisor_module
from app.modules.agents.hermes.supervisor import HermesSupervisor
from app.modules.ai.agent_contracts import CapabilityGrantRef, CapabilityScope
from tests.test_hermes_local_message_budget_369 import SESSION, _db, _Keep, _transcript

NAMES = ["mcp__jarvis__jarvis_formulas", "mcp__jarvis__jarvis_turn_plan", "mcp__jarvis__jarvis_repo_read"]
TOOLS = [{"type": "function", "function": {
    "name": name, "description": "Do the thing.",
    "parameters": {"type": "object", "properties": {"q": {"type": "string"}, "scope": {"type": "string", "enum": ["project"]},
                                                    "pack_id": {"type": "string"},
                                                    "op": {"type": "string", "enum": ["list", "read", "search"]}}}}}
         for name in NAMES]


def _prompt_of_one_step(monkeypatch: pytest.MonkeyPatch, *, conversation: bool = False, private: bool = False,
                        pc_access: bool = False) -> str:
    connection = _db()
    monkeypatch.setattr(supervisor_module, "open_sqlite_connection", lambda: _Keep(connection))
    monkeypatch.setattr(supervisor_module, "bench_input_capacity", lambda *_a: (None, None, None))
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1" if pc_access else "0")
    prompts: list[str] = []

    def runner(**kwargs: Any) -> Any:
        prompts.append(kwargs["user_prompt"])
        return SimpleNamespace(status="success", response=SimpleNamespace(
            text=json.dumps({"answer": "done"}), finish_reason="stop"), flow_id=None)

    supervisor = HermesSupervisor("unused", runner=runner)
    supervisor.session = SESSION
    supervisor.turn_conversation = conversation
    if private:
        now = datetime.now(UTC)
        supervisor.live_grants = {"g1": CapabilityGrantRef(
            grant_id="g1", capability_id="jarvis.repo_read", issuer="jarvis_policy",
            scope=CapabilityScope(workspace_id="workspace-1"), constraints={"local_documents": True},
            issued_at=now, expires_at=now + timedelta(hours=1))}
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    supervisor._handle_relay({"type": "relay_request", "id": "r", "session_ref": SESSION.model_dump(mode="json"),
                              "messages": _transcript(2), "tools": TOOLS, "allowed_tools": NAMES})
    assert prompts, "the model was not asked"
    return prompts[0]


def test_formulas_reach_the_model_in_a_project_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "jarvis_formulas" in _prompt_of_one_step(monkeypatch)


def test_formulas_reach_the_model_in_a_conversation_without_a_project(monkeypatch: pytest.MonkeyPatch) -> None:
    assert "jarvis_formulas" in _prompt_of_one_step(monkeypatch, conversation=True)


@pytest.mark.parametrize("pc_access", [False, True])
def test_formulas_reach_the_model_in_a_turn_with_private_documents(monkeypatch: pytest.MonkeyPatch, pc_access: bool) -> None:
    prompt = _prompt_of_one_step(monkeypatch, private=True, pc_access=pc_access)
    assert "jarvis_formulas" in prompt


def test_the_conversation_is_told_once_that_the_library_exists() -> None:
    from app.modules.agents.hermes.ways import CONVERSATION_RULES

    assert CONVERSATION_RULES.count("jarvis_formulas") == 1
