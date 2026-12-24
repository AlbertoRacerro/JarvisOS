"""Kept answers become decisions with their source, and go only where and when the chat says."""

from __future__ import annotations

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.ai import thread_service
from app.modules.ai.kept_answers import (
    KeepAnswer,
    KeptAnswerError,
    drop_kept,
    keep_answer,
    kept_block,
    kept_for_turn,
    list_kept,
)
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.modeling.service import list_decisions

NOW = "2026-12-24T01:00:00Z"


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    initialize_database()
    with open_sqlite_connection() as connection:
        for name in ("loop", "other"):
            connection.execute("INSERT INTO workspaces (id, name, slug, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                               (name, name, name, NOW, NOW))
        connection.commit()
    ensure_ai_settings()


def _ask(question: str, thread: str, **extra: object):
    return thread_service.submit_interaction(workspace_id="loop", thread_id=thread, payload=AIThreadSubmit(
        request_id=question.replace(" ", "-"), prompt=question, route_class=None, **extra)).interaction


def _thread(title: str) -> str:
    return thread_service.create_thread(AIThreadCreate(workspace_id="loop", title=title)).id


def test_a_kept_answer_is_a_decision_with_its_conversation_and_can_be_dropped() -> None:
    thread = _thread("Pump choice")
    answer = _ask("which pump", thread)
    kept = keep_answer("loop", thread, answer.id, KeepAnswer(title="Pump", text=" Use pump P2. "))
    assert (kept.text, kept.interaction_id) == ("Use pump P2.", answer.id)
    assert "Pump choice" in kept.source and "which pump" in kept.source
    assert [(row.title, row.status, row.rationale) for row in list_decisions("loop")] == [("Pump", "accepted", kept.source)]
    with pytest.raises(KeptAnswerError, match="already kept"):
        keep_answer("loop", thread, answer.id, KeepAnswer(title="Pump", text="again"))
    for workspace, conversation in (("other", thread), ("loop", _thread("Another"))):
        with pytest.raises(KeptAnswerError, match="not found"):
            keep_answer(workspace, conversation, answer.id, KeepAnswer(title="Pump", text="x"))
    with pytest.raises(KeptAnswerError):
        drop_kept("other", kept.id)
    drop_kept("loop", kept.id)
    assert list_kept("loop") == [] and list_decisions("loop") == []
    assert [row.title for row in list_decisions("loop", include_retired=True)] == ["Pump"]


def test_only_the_chosen_kept_answers_travel_and_the_message_remembers_them(monkeypatch: pytest.MonkeyPatch) -> None:
    thread = _thread("Pump choice")
    first, second = (_ask(question, thread) for question in ("which pump", "which tube"))
    pump = keep_answer("loop", thread, first.id, KeepAnswer(title="Pump", text="Use pump P2."))
    keep_answer("loop", thread, second.id, KeepAnswer(title="Tube", text="Use 80 mm."))
    seen: list[list[dict]] = []
    real = thread_service.run_ai_task
    monkeypatch.setattr(thread_service, "run_ai_task", lambda **call: (seen.append(call["context_blocks"]), real(**call))[1])

    new = _thread("New one")
    with_pump = _ask("size the loop", new, kept=[pump.id, "not-there"])
    without = _ask("size it again", new)
    assert ["Use pump P2." in str(blocks) for blocks in seen] == [True, False]
    assert "80 mm" not in str(seen)
    assert with_pump.inputs is not None and without.inputs is not None
    assert (with_pump.inputs.kept, without.inputs.kept) == (["Pump"], [])

    # A route outside this computer never gets them.
    monkeypatch.setattr(thread_service, "_is_local_route_class", lambda *_args, **_kwargs: False)
    assert _ask("size it outside", new, kept=[pump.id]).inputs.kept == []
    assert "Use pump P2." not in str(seen[-1])


def test_kept_answers_of_another_project_are_ignored() -> None:
    thread = _thread("Pump choice")
    pump = keep_answer("loop", thread, _ask("which pump", thread).id, KeepAnswer(title="Pump", text="Use pump P2."))
    assert kept_for_turn("other", [pump.id]) == []
    assert "Use pump P2." in kept_block(kept_for_turn("loop", [pump.id]))["content"]
    with pytest.raises(ValueError):
        KeepAnswer(title=" ", text="x")
