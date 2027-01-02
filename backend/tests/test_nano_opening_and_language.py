"""Conversation rules keep answers in the user's language and open naturally without boilerplate."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes import supervisor as hermes
from app.modules.agents.hermes.ways import CONVERSATION_RULES
from app.modules.ai.settings import ensure_ai_settings

NOW = "2026-12-24T01:00:00Z"


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    initialize_database()
    with open_sqlite_connection() as connection:
        connection.execute("INSERT INTO workspaces (id, name, slug, description, created_at, updated_at) "
                           "VALUES ('loop', 'Water loop', 'loop', 'A closed loop on a bench.', ?, ?)", (NOW, NOW))
        connection.commit()
    ensure_ai_settings()


def test_conversation_rules_state_language_and_natural_opening_within_size() -> None:
    assert len(CONVERSATION_RULES) < 700
    assert CONVERSATION_RULES.count("jarvis_formulas") == 1
    rules = CONVERSATION_RULES.lower()
    assert "user's language" in rules
    assert "natural technical terms" in rules
    assert "plain prose" in rules
    assert "boilerplate" in rules
    for example in ("acqua ferma", "flecha", "un sì basta"):
        assert example not in rules


def test_a_local_conversation_turn_keeps_the_rules_identical_in_the_system_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    worker = hermes.HermesSupervisor("python", route_for_role=lambda _role: "local:fake")
    worker.session = SimpleNamespace(jarvis_thread_id="t", hermes_session_id="h", profile_id="isaac",  # type: ignore[assignment]
                                     workspace_id="loop")
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr("app.modules.local_ai.runtime.model_registry.get_active_model_entry", lambda: None)
    monkeypatch.setattr(worker, "_alive", lambda: True)
    monkeypatch.setattr(worker, "_send", sent.append)
    monkeypatch.setattr(worker, "_await", lambda *_args, **_kwargs: {"status": "failed"})

    prompts: list[str] = []
    for page in ("Page one", "Page two"):
        worker.turn("How long is it?", effort="low", ways=[], context_blocks=[
            {"source": "jarvis:visible-page", "content": page}])
        assert CONVERSATION_RULES in worker.compact_system_prompt
        prompts.append(worker.compact_system_prompt)
    assert prompts[0] == prompts[1]
