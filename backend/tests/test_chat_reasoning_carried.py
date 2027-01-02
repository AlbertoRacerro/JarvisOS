"""The model goes on from what it already thought, and chooses how much to think."""

from __future__ import annotations

import json
import sqlite3
import time
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.agents.hermes import supervisor as hermes
from app.modules.agents.hermes.effort_choice import choose_effort
from app.modules.agents.hermes.message_budget import carry_reasoning, dense_tokens, fit_local_messages, newest_part
from app.modules.agents.hermes.supervisor import infer_envelope, run_governed_inference
from app.modules.agents.hermes.worker_shim import tool_payload_for_context, with_notes_kept
from app.modules.ai import live_usage
from tests.test_tool_path_repair_426 import _envelope


def _steps(count: int, thought: str) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [{"role": "system", "content": "s"}, {"role": "user", "content": "size the pump"}]
    for number in range(count):
        call = {"id": f"c{number}", "type": "function", "function": {"name": "jarvis_python", "arguments": "{}"}}
        messages += [{"role": "assistant", "content": None, "tool_calls": [call], "reasoning_content": f"{number} {thought}"},
                     {"role": "tool", "tool_call_id": f"c{number}", "content": f"result {number}"}]
    return messages


def test_reasoning_goes_back_once_and_never_to_a_cloud_model() -> None:
    step = {"role": "assistant", "content": "x", "reasoning": "why", "reasoning_content": "why", "reasoning_details": []}
    other = {"role": "user", "content": "q"}
    assert carry_reasoning([other, step], local=True) == [other, {"role": "assistant", "content": "x", "reasoning_content": "why"}]
    assert carry_reasoning([step], local=False) == [{"role": "assistant", "content": "x"}]
    assert carry_reasoning([{**step, "reasoning_content": " "}], local=True) == [{"role": "assistant", "content": "x"}]


def test_reasoning_stays_whole_while_it_fits_and_the_oldest_leaves_first() -> None:
    messages = _steps(4, "because the head is small " * 200)
    sent, size = fit_local_messages(messages, [], "", 0, 40_000)
    assert sent == messages and size["reasoning"] > 0
    sent, size = fit_local_messages(messages, [], "", 0, 6_100)
    kept = [message.get("reasoning_content") for message in sent if message["role"] == "assistant"]
    assert not size["over_budget"] and kept[0] is None and kept[-1] == messages[-2]["reasoning_content"]
    assert [message["content"] for message in sent if message["role"] == "tool"] == [f"result {n}" for n in range(4)]


def test_one_enormous_thought_keeps_its_end_and_every_result() -> None:
    messages = _steps(1, "a long way round " * 4000 + "so the answer is 42")
    sent, size = fit_local_messages(messages, [], "", 0, 9_000)
    assert not size["over_budget"] and sent[2]["reasoning_content"].endswith("so the answer is 42")
    assert sent[3]["content"] == "result 0"


def test_newest_part_fits_even_when_it_is_all_numbers() -> None:
    assert newest_part("a=1", 1) == ""
    text = "words and words " * 500 + "1234567890" * 300
    assert dense_tokens(newest_part(text, 1000)) <= 1000 and text.endswith(newest_part(text, 1000))
    assert newest_part(text, 0) == "" and newest_part("short", 50) == "short"


def _model(monkeypatch: pytest.MonkeyPatch, replies: list[tuple[str, str, str]]) -> tuple[Any, list[str]]:
    """A model that thinks (reasoning, text, finish) and shows its reasoning the way the live answer does."""
    prompts: list[str] = []

    def run(**kwargs: Any) -> Any:
        prompts.append(kwargs["user_prompt"])
        thought, text, finish = replies[len(prompts) - 1]
        with live_usage.RunningRequest("s") as request:
            request.thinking.append(thought)
        return SimpleNamespace(status="success", response=SimpleNamespace(text=text, finish_reason=finish, usage=None))

    live_usage.begin_turn("s", monkeypatch.__class__.__name__ + str(id(replies)))
    return run, prompts


def test_a_checked_answer_is_corrected_from_its_own_reasoning(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, prompts = _model(monkeypatch, [("Re is 20000", "Answer: 20000", "stop"), ("the source is my script", "Answer: 19900", "stop")])
    result = run_governed_inference(_envelope(), runner=runner, structured_output_schema={"type": "object"}, session="s",
                                    pre_answer_check=lambda text: "Give the source of 20000.", room_tokens=500)
    assert "Re is 20000" in prompts[1] and "Your draft answer:\nAnswer: 20000" in prompts[1]
    assert prompts[1].startswith(prompts[0]) and prompts[1].endswith("Give the source of 20000.")
    assert result["reasoning"] == "Re is 20000\n\nthe source is my script"


def test_without_room_the_request_keeps_only_the_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, prompts = _model(monkeypatch, [("a thought", "Answer: 1", "stop"), ("", "Answer: 2", "stop")])
    run_governed_inference(_envelope(), runner=runner, structured_output_schema={"type": "object"}, session="s",
                           pre_answer_check=lambda text: "Check it.")
    assert prompts[1] == f"{prompts[0]}\n\nYour draft answer:\nAnswer: 1\n\nCheck it."


def _choice(text: str, seen: list[dict[str, Any]]) -> Any:
    def run(**kwargs: Any) -> Any:
        seen.append(kwargs)
        return SimpleNamespace(status="success", response=SimpleNamespace(text=text))
    return run


@pytest.mark.parametrize(("said", "level"), [("high", "high"), ("medium", "medium"), ("low", "medium")])
def test_the_model_chooses_the_level_and_doubt_goes_up(said: str, level: str) -> None:
    seen: list[dict[str, Any]] = []
    earlier = [{"role": "user", "content": "airlift or pump?"}, {"role": "assistant", "content": "A pump."}]
    chosen = choose_effort("and why?", earlier, runner=_choice(json.dumps({"effort": said}), seen), route_class="local:x", workspace_id="w", session="s")
    assert chosen == level and seen[0]["metadata"] == {"reasoning_effort": "none", "session": "s", "cache_prompt": False}
    assert "airlift or pump?" in seen[0]["user_prompt"] and seen[0]["user_prompt"].endswith("and why?")


@pytest.mark.parametrize("text", ["", "high", "{}", "[]"])
def test_an_unreadable_choice_is_medium(text: str) -> None:
    assert choose_effort("q", [], runner=_choice(text, []), route_class=None, workspace_id=None, session="s") == "medium"


def test_the_chosen_level_belongs_to_its_question() -> None:
    live_usage.begin_turn("e", "one")
    live_usage.note_effort("e", "one", "high")
    assert live_usage.chosen_effort("e", "one") == "high" and live_usage.chosen_effort("e", "two") is None


def test_the_envelope_holds_a_full_window() -> None:
    frame = {"id": "r", "session_ref": _envelope().agent_session.model_dump(), "messages": [{"role": "user", "content": "x" * 250_000}]}
    assert len(infer_envelope(frame, route_class="local:x").prompt) > 250_000
    assert hermes.DEFAULT_LOCAL_OUTPUT_CAP == 8192


def test_a_note_overtakes_the_step_and_keeps_its_reasoning(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, prompts = _model(monkeypatch, [("seawater, so", "", "stop"), ("fresh water then", "Answer: fine", "stop")])
    waiting = [["It is fresh water."], []]
    result = run_governed_inference(_envelope(), runner=runner, structured_output_schema={"type": "object"}, session="s",
                                    room_tokens=500, new_notes=lambda: waiting.pop(0))
    assert "seawater, so" in prompts[1] and prompts[1].endswith("It is fresh water.")
    assert result["text"] == "Answer: fine" and "fresh water then" in result["reasoning"]


def test_a_note_stays_where_it_arrived() -> None:
    messages = _steps(2, "x")
    sent = hermes.with_user_notes(messages, [(4, "first"), (4, "second"), (99, "last")])
    texts = [str(message.get("content")).splitlines()[-1] for message in sent]
    assert texts[4:6] == ["first", "second"] and texts[-1] == "last" and len(sent) == len(messages) + 3
    assert hermes.with_user_notes(messages, []) is messages


def test_a_note_belongs_to_its_question_in_later_turns() -> None:
    history = [{"role": "user", "content": "old"}, {"role": "assistant", "content": "a"},
               {"role": "user", "content": "pump?"}, {"role": "assistant", "content": "yes"}]
    kept = with_notes_kept(history, ["20 m, not 2"])
    assert kept[2]["content"] == "pump?\n\n20 m, not 2" and kept[0] == history[0] and history[2]["content"] == "pump?"
    assert with_notes_kept(history, []) is history and with_notes_kept([], ["x"]) == []


def test_nobody_hears_a_note_when_nothing_runs() -> None:
    worker = hermes.HermesSupervisor("python")
    assert worker.add_note("late") is False and worker.waiting_notes == []


def _hearing(monkeypatch: pytest.MonkeyPatch) -> tuple[hermes.HermesSupervisor, list[dict[str, Any]]]:
    worker = hermes.HermesSupervisor("python")
    worker.session = SimpleNamespace(jarvis_thread_id="t")  # type: ignore[assignment]
    worker.active_interaction_id = "i"
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(worker, "_send", sent.append)
    return worker, sent


def test_a_note_ends_the_running_request_and_reaches_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, sent = _hearing(monkeypatch)
    ended: list[bool] = []

    def model(**_request: Any) -> Any:
        with live_usage.RunningRequest(live_usage.chat_session("t")) as request:
            assert worker.add_note("the tube is 50 mm") is True
            ended.append(request.aborted)

    worker._listening(model)()
    assert ended == [True]
    assert sent[0]["type"] == "note" and worker._take_notes(3) == ["the tube is 50 mm"]
    assert worker.turn_notes == [(3, "the tube is 50 mm")] and worker._take_notes(5) == []
    assert any("50" in str(item) for item in worker.turn_evidence_ledger)


def test_a_note_written_before_the_request_reaches_the_model_still_ends_it(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _sent = _hearing(monkeypatch)

    def model(**_request: Any) -> Any:
        assert worker.add_note("use sea water") is True
        with live_usage.RunningRequest(live_usage.chat_session("t")) as request:
            deadline = time.monotonic() + 5
            while not request.aborted and time.monotonic() < deadline:
                time.sleep(0.01)
            assert request.aborted

    worker._listening(model)()


def test_a_note_already_read_ends_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _sent = _hearing(monkeypatch)

    def model(**_request: Any) -> Any:
        with live_usage.RunningRequest(live_usage.chat_session("t")) as request:
            worker.waiting_notes = []  # the step that asks now has it
            assert worker._overtaken(live_usage.chat_session("t"), "use sea water") and not request.aborted

    worker._listening(model)()


def test_a_note_after_the_answer_is_refused_so_it_becomes_the_next_message(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, sent = _hearing(monkeypatch)
    worker._listening(lambda **_request: None)()
    assert worker._take_notes(3) == []  # the step ended with nothing waiting
    assert worker.add_note("and in steel?") is False and worker.waiting_notes == [] and sent == []
    worker.hears_notes = True
    worker.stopped_turns.add("i")
    assert worker.add_note("too late") is False


def test_a_retry_after_a_note_still_carries_it(monkeypatch: pytest.MonkeyPatch) -> None:
    runner, prompts = _model(monkeypatch, [("", "", "stop"), ("", "", "stop"), ("", "Answer: 2 bar", "stop"),
                                           ("", "Answer: 2.1 bar", "stop")])
    waiting = [["use sea water"], ["at 20 C"], [], []]
    run_governed_inference(_envelope(), runner=runner, structured_output_schema={"type": "object"}, session="s",
                           pre_answer_check=lambda text: "Check it.", new_notes=lambda: waiting.pop(0))
    assert all("use sea water" in prompt for prompt in prompts[1:])
    assert all("at 20 C" in prompt for prompt in prompts[2:]) and prompts[3].endswith("Check it.")


def test_a_step_that_breaks_still_answers_its_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, sent = _hearing(monkeypatch)

    def locked(_kind: str) -> str:
        raise sqlite3.OperationalError("database is locked")

    worker.route_for_role, worker.route_for_task = None, locked
    worker._handle_relay({"type": "relay_request", "id": "r", "messages": []})
    assert sent == [{"type": "relay_result", "id": "r", "status": "refused"}]


def test_nine_whole_pages_reach_the_model() -> None:
    pages = {"items": [{"page": number, "text": "x" * 5_000} for number in range(9)], "next_pages": "10-18"}
    assert tool_payload_for_context(pages) == pages


def test_one_long_message_does_not_erase_the_conversation() -> None:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE ai_thread_interactions (thread_id, interaction_index, user_text, assistant_text, persistence_state)")
    connection.executemany("INSERT INTO ai_thread_interactions VALUES ('t', ?, ?, 'ok', 'captured')",
                           [(1, "x" * 300_000), (2, "y" * 190_000), (3, "z" * 500_000)])
    assert [item["content"][:1] for item in hermes.durable_history(connection, "t")] == ["z", "o"]


def test_no_clock_and_no_count_ends_a_local_answer() -> None:
    assert hermes.turn_deadline(hermes.LOCAL_STEP_SECONDS, hermes.DEFAULT_TURN_CAP) == 86_400
    assert hermes.DEFAULT_TURN_CAP == 1000
    message = "x" * 150_000
    assert hermes._assemble_turn_prompt(message, [{"source": "a", "content": "c" * 20_000}], include_rules=False).startswith(message)
