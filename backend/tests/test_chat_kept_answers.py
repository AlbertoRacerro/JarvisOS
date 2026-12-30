"""Kept answers become decisions with their source, and go only where and when the chat says."""

from __future__ import annotations

import pytest

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.ai import thread_service
from app.modules.ai.kept_answers import (
    KeepAnswer,
    KeptAnswerError,
    TurnInputsRead,
    drop_kept,
    keep_answer,
    kept_block,
    kept_for_turn,
    list_kept,
    turn_inputs,
)
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_models import AIThreadCreate, AIThreadSubmit
from app.modules.ai.thread_ui_context import VISIBLE_PAGE_SOURCE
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


@pytest.mark.parametrize("state", ["discarded", "parked", "superseded"])
def test_a_kept_answer_the_project_set_aside_stops_travelling(state: str) -> None:
    thread = _thread("Pump choice")
    pump = keep_answer("loop", thread, _ask("which pump", thread).id, KeepAnswer(title="Pump", text="Use pump P2."))
    with open_sqlite_connection() as connection:
        connection.execute("UPDATE decisions SET ledger_state = ? WHERE id = ?", (state, pump.id))
        connection.commit()
    assert list_kept("loop") == [] and kept_for_turn("loop", [pump.id]) == []


def test_the_message_remembers_only_what_reached_the_model() -> None:
    planned = TurnInputsRead(page="Process draft", kept=["Pump"], records=True)
    brief, kept, records = ({"source": source, "content": source * 4}
                            for source in ("jarvis:surface-brief", "jarvis:kept-answers", "workspace_context"))
    page = {"source": VISIBLE_PAGE_SOURCE, "content": "button: Run"}

    def sent(blocks: list[dict], prompt: str | None) -> tuple[str | None, list[str], bool]:
        thread_service._record_sent("loop", "turn", planned, {"workspace_context"}, blocks, prompt)
        with open_sqlite_connection() as connection:
            found = turn_inputs(connection, "turn")
        assert found is not None
        return found.page, found.kept, found.records

    assert sent([kept, records, brief], None) == ("Process draft", ["Pump"], True)
    assert sent([kept, records, brief], "size the loop") == ("Process draft", ["Pump"], True)
    assert sent([kept, records, brief], "x" * 50_000) == ("Process draft", ["Pump"], True)  # a long message costs them nothing
    full = {"source": "jarvis:agent-grant", "content": "g" * 24_000}
    assert sent([full, kept, records, brief], "size the loop") == ("Process draft", ["Pump"], True)  # nothing is dropped for length
    assert sent([page], "open the runtime page") == ("buttons of the open page", [], False)  # a light turn


def test_a_repeated_request_with_kept_answers_is_the_same_message() -> None:
    thread = _thread("Pump choice")
    pump = keep_answer("loop", thread, _ask("which pump", thread).id, KeepAnswer(title="Pump", text="Use pump P2."))
    assert _ask("size the loop", thread, kept=[pump.id]).id == _ask("size the loop", thread, kept=[pump.id]).id


def test_a_page_left_out_is_neither_sent_nor_remembered(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[dict]] = []
    real = thread_service.run_ai_task
    monkeypatch.setattr(thread_service, "run_ai_task", lambda **call: (seen.append(call["context_blocks"]), real(**call))[1])
    derive = thread_service._derive_surface_brief
    monkeypatch.setattr(thread_service, "_derive_surface_brief", lambda workspace, ref: derive(workspace, None).model_copy(
        update={"surface": "process", "summary": "Process draft", "text": "Process draft: pump P2"} if ref else {}))
    thread = _thread("Pump choice")
    shared = _ask("with the page", thread, surface_context={"route_id": "design-process"})
    left_out = _ask("without the page", thread)
    brief = [next(block["content"] for block in blocks if block["source"] == "jarvis:surface-brief") for blocks in seen]
    assert shared.inputs.page == "Process draft" and "pump P2" in brief[0] and "pump P2" not in brief[1]
    assert left_out.inputs.page is None
