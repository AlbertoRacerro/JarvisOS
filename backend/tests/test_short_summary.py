"""Long conversations on the local model: short summaries, /compact, and work kept when an answer is cut short."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.database import initialize_database
from app.modules.agents.hermes import supervisor as sup
from app.modules.agents.hermes.interrupted_turn import unfinished_turns
from app.modules.agents.hermes.short_summary import (
    CARRIED,
    SUMMARY_TOKENS,
    compact_focus,
    short_request,
    whole_lines,
)
from app.modules.ai.live_usage import note_step, step_detail
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


@pytest.fixture()
def workspace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    return create_workspace(WorkspaceCreate(name="Chat", slug="chat")).id


def test_compact_is_a_command_only_when_it_is_the_whole_message() -> None:
    assert compact_focus("/compact") == "" and compact_focus(" /Compress i numeri della pompa ") == "i numeri della pompa"
    assert compact_focus("cosa fa /compact?") is None and compact_focus("/compactness") is None


def test_the_summary_request_keeps_what_is_summarised_and_replaces_the_long_rules() -> None:
    asked = short_request([{"role": "system", "content": "many rules"}, {"role": "user", "content": "PAST"}])
    assert "600 words" in asked[0]["content"] and "many rules" not in str(asked)
    assert asked[1]["role"] == "user" and asked[1]["content"].startswith("PAST\n") and "600" in asked[1]["content"][4:]
    alone = [{"role": "user", "content": "PAST"}]
    assert short_request(alone) == alone and SUMMARY_TOKENS <= 2_000


def test_a_summary_cut_at_its_limit_loses_only_the_line_left_half_written() -> None:
    assert whole_lines("## Found\n- 12 m\n- the pu") == "## Found\n- 12 m"
    assert whole_lines("one line only") == "one line only"


def test_the_local_model_never_writes_a_summary_ahead() -> None:
    from app.modules.agents.hermes.worker_shim import pinned_config

    assert pinned_config("http://127.0.0.1:1", "x")["compression"]["prepare_ahead"] is False


def test_what_a_step_was_asked_is_told_and_never_stored() -> None:
    note_step("call-9", {"grant_id": "g", "command": "git log\n  --since=yesterday"})
    assert step_detail("call-9") == "git log --since=yesterday" and step_detail("other") is None


def _store(home: Path, rows: list[tuple[str, str, str | None, str | None]]) -> None:
    home.mkdir(parents=True)
    with sqlite3.connect(home / "state.db") as db:
        db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id, role, content, tool_call_id, tool_calls, active)")
        db.executemany("INSERT INTO messages (session_id, role, content, tool_call_id, tool_calls, active) "
                       "VALUES ('s', ?, ?, ?, ?, 1)", rows)


def _thread(*rows: tuple[str, str]) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE ai_thread_interactions (thread_id, interaction_index INTEGER PRIMARY KEY, user_text, persistence_state)")
    db.executemany("INSERT INTO ai_thread_interactions (thread_id, user_text, persistence_state) VALUES ('t', ?, ?)", rows)
    return db


_CALLS = '[{"id": "c1", "function": {"name": "mcp__jarvis__jarvis_shell", "arguments": "{\\"command\\": \\"git log\\"}"}}]'


def test_the_next_message_goes_on_from_what_a_cut_answer_had_read(tmp_path: Path) -> None:
    home = tmp_path / "h"
    _store(home, [
        ("user", "earlier question", None, None), ("tool", "earlier result", "c0", None),
        ("user", "jarvis blocks\n\nCosa è successo?", None, None), ("assistant", "", None, _CALLS),
        ("tool", '<untrusted_tool_result source="x">\nPR 749 merged</untrusted_tool_result>', "c1", None)])
    cut = _thread(("earlier question", "captured"), ("Cosa è successo?", "capture_failed"))
    seeded = unfinished_turns(cut, "t", home, ["s"])
    assert [item["role"] for item in seeded] == ["user", "assistant"]
    assert "[jarvis_shell git log]\nPR 749 merged" in seeded[1]["content"]
    assert "earlier result" not in seeded[1]["content"] and "untrusted_tool_result" not in seeded[1]["content"]
    assert unfinished_turns(_thread(("Cosa è successo?", "captured")), "t", home, ["s"]) == []
    assert unfinished_turns(cut, "t", home, ["another"]) == []
    assert unfinished_turns(cut, "t", tmp_path / "missing", ["s"]) == []


def test_a_summary_in_the_middle_of_the_answer_does_not_hide_what_was_read(tmp_path: Path) -> None:
    # Hermes writes the running question again after its own summary.
    _store(tmp_path / "h", [
        ("user", "Cosa è successo?", None, None), ("tool", "read before", "c0", None),
        ("user", "[summary] PR 740 to 748", None, None), ("user", "Cosa è successo?", None, None),
        ("tool", "read after", "c1", None)])
    told = unfinished_turns(_thread(("Cosa è successo?", "capture_failed")), "t", tmp_path / "h", ["s"])[1]["content"]
    assert told.index("read before") < told.index("PR 740 to 748") < told.index("read after")
    # The same words asked again after an answer are a new question.
    _store(tmp_path / "again", [
        ("user", "Cosa è successo?", None, None), ("tool", "old", "c0", None), ("assistant", "Ecco.", None, None),
        ("user", "Cosa è successo?", None, None), ("tool", "new", "c1", None)])
    told = unfinished_turns(_thread(("Cosa è successo?", "capture_failed")), "t", tmp_path / "again", ["s"])[1]["content"]
    assert "new" in told and "old" not in told


def test_two_cuts_in_a_row_keep_the_first_question_and_its_reading(tmp_path: Path) -> None:
    home = tmp_path / "h"
    _store(home, [("user", "Cosa è successo?", None, None), ("tool", "PR 749 merged", "c0", None)])
    with sqlite3.connect(home / "state.db") as db:
        db.executemany("INSERT INTO messages (session_id, role, content, active) VALUES ('s2', ?, ?, 1)", [
            ("user", "Cosa è successo?"), ("assistant", "carried over"), ("user", "continua"), ("tool", "PR 750 merged")])
    cut = _thread(("Cosa è successo?", "capture_failed"), ("continua", "capture_failed"))
    seeded = unfinished_turns(cut, "t", home, ["s2", "s"])
    assert [item["content"] for item in seeded[::2]] == ["Cosa è successo?", "continua"]
    assert "PR 749 merged" in seeded[1]["content"] and "PR 750 merged" in seeded[3]["content"]
    assert "PR 750" not in seeded[1]["content"]


def test_after_compact_the_history_starts_from_the_summary() -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE ai_thread_interactions (thread_id, interaction_index, persistence_state, user_text, assistant_text)")
    db.executemany("INSERT INTO ai_thread_interactions VALUES ('t', ?, 'captured', ?, ?)", [
        (1, "vecchia domanda", "vecchia risposta"), (2, "/compact", "## Found\n- 12 m"), (3, "e ora?", "14 m")])
    assert [item["content"] for item in sup.durable_history(db, "t")] == [CARRIED, "## Found\n- 12 m", "e ora?", "14 m"]


def test_compact_writes_one_short_summary_and_the_session_starts_again(monkeypatch: pytest.MonkeyPatch, workspace: str) -> None:
    monkeypatch.setattr(sup, "durable_history", lambda *_, **__: [{"role": "user", "content": "quanto?"},
                                                                  {"role": "assistant", "content": "12 m"}])
    asked: dict[str, object] = {}

    def runner(**request: object) -> object:
        asked.update(request)
        return SimpleNamespace(status="success", flow_id="f1", response=SimpleNamespace(text="## Found\n12 m\nhal",
                                                                                       finish_reason="length"))

    worker = sup.HermesSupervisor("python", route_for_task=lambda _: "local:strata", runner=runner)
    worker.session = SimpleNamespace(jarvis_thread_id="t", workspace_id=workspace, profile_id="isaac",  # type: ignore[assignment]
                                     hermes_session_id="s")
    done = worker.compact("i numeri")
    assert done["final_response"] == "## Found\n12 m" and done["flow_id"] == "f1" and worker.session is None
    assert asked["max_output_tokens"] == SUMMARY_TOKENS and "Keep above all: i numeri" in str(asked["user_prompt"])
    assert "## Cosa sappiamo" in str(asked["user_prompt"]) and "## Found" not in str(asked["user_prompt"])  # the user reads it
    assert asked["metadata"]["keeps_limit"] == "true"  # type: ignore[index]
