"""Spec 464 amendment 2: one format source on default-role turns; every other turn stays byte-identical."""
from __future__ import annotations

import json
import sqlite3
import time
from io import BytesIO
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.agents.hermes import supervisor as module
from app.modules.agents.hermes import worker_shim
from app.modules.agents.hermes.roles import get_role_instructions
from app.modules.agents.hermes.supervisor import (
    CONTINUATION_REQUEST,
    HermesSupervisor,
    infer_envelope,
    missing_final_answer,
    run_governed_inference,
    tool_response_schema,
)
from app.modules.agents.hermes.worker_shim import ANSWER_FORMAT_TEXT, CONVERSATION_RULES, RULES_METHODOLOGY
from app.modules.ai.agent_contracts import AgentSessionRef

# Strings of the #565 branch base, written out so a change to the constants cannot move them.
OLD_FORMAT = "a final answer without tool calls: `Answer:` first (1-3 sentences), then `Numbers:`, `Sources:` and `Caveats:`"
OLD_STEP_CAP = f"Stop using tools now and give your final answer: {OLD_FORMAT}."
OLD_STALL = f"Repeated identical tool calls produced no new information. Stop using tools now and give your final answer: {OLD_FORMAT}."
OLD_EMPTY_STALL = (
    "Repeated empty or failed results from the same tool produced no new information. "
    "Stop calling tools now. Answer with stated assumptions or explain the missing data and concrete options. "
    f"Use {OLD_FORMAT}."
)
OLD_CONTINUATION = f"Continue. If you need a tool, call it now in this message; otherwise give the final answer: {OLD_FORMAT}."
NEW_CONTINUATION = (
    "Continue. If you need a tool, call it now in this message; "
    "otherwise give the final answer in the format your instructions set."
)
NOTICE = "give your final answer in the format your instructions set"
SESSION = AgentSessionRef(jarvis_thread_id="t", hermes_session_id="h", profile_id="isaac", workspace_id="w",
                          generation=1, upstream_revision=module.UPSTREAM_REVISION)
TOOL = {"type": "function", "function": {"name": "mcp__jarvis__jarvis_python", "parameters": {"type": "object"}}}


def test_goldens_match_the_constants_for_unchanged_turns() -> None:
    assert ANSWER_FORMAT_TEXT == OLD_FORMAT
    assert worker_shim.STEP_CAP_MESSAGE == OLD_STEP_CAP
    assert worker_shim.STALL_NOTICE_MESSAGE == OLD_STALL
    assert worker_shim.EMPTY_TOOL_STALL_NOTICE_MESSAGE == OLD_EMPTY_STALL
    assert CONTINUATION_REQUEST == OLD_CONTINUATION
    assert worker_shim.COMPACT_METHODOLOGY == worker_shim.METHODOLOGY_BODY + f"Finish with {OLD_FORMAT}."


# ---- supervisor side -------------------------------------------------------------------------------------------

def _turn(monkeypatch: pytest.MonkeyPatch, profile_id: str | None, *, light: bool = False,
          sheldon_mode: bool = False) -> tuple[HermesSupervisor, dict[str, Any], list[bool]]:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE ai_jobs (input_tokens INTEGER, output_tokens INTEGER, latency_ms INTEGER, "
               "status TEXT, model_id TEXT, created_at TEXT, route_reason_json TEXT)")
    monkeypatch.setattr(module, "open_sqlite_connection", lambda: db)
    monkeypatch.setattr("app.modules.local_ai.runtime.model_registry.get_active_model_entry", lambda: None)
    supervisor = HermesSupervisor("unused", route_for_role=lambda _role: "local:fake")
    supervisor.session = AgentSessionRef(jarvis_thread_id="t", hermes_session_id="h", profile_id=profile_id,
                                         workspace_id="w", generation=1, upstream_revision=module.UPSTREAM_REVISION)
    frames: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_alive", lambda: True)
    attribute: list[bool] = []

    def send(frame: dict[str, Any]) -> None:
        frames.append(frame)
        attribute.append(supervisor.turn_format_by_rules)

    monkeypatch.setattr(supervisor, "_send", send)
    monkeypatch.setattr(supervisor, "_await", lambda _id, **_kw: {"status": "failed"})
    supervisor.turn("Question", light=light, sheldon_mode=sheldon_mode)
    return supervisor, next(frame for frame in frames if frame["type"] == "turn"), attribute


@pytest.mark.parametrize("profile_id", ["default", "isaac"])
def test_default_role_turn_names_the_format_once_in_the_methodology(
        monkeypatch: pytest.MonkeyPatch, profile_id: str) -> None:
    supervisor, frame, attribute = _turn(monkeypatch, profile_id)
    prompt = supervisor.compact_system_prompt
    assert prompt.count(ANSWER_FORMAT_TEXT) == 1
    assert RULES_METHODOLOGY in prompt and prompt.index(ANSWER_FORMAT_TEXT) < prompt.index(CONVERSATION_RULES)
    assert "Format override" not in prompt
    assert "in the format the conversation rules set for project questions; otherwise " + ANSWER_FORMAT_TEXT in prompt
    assert worker_shim.CHAT_WRITE_AUTHORITY.count("Answer:") == 0
    assert worker_shim.FINAL_TOOL_RESULT_RULES.count("Answer:") == 0
    assert frame["format_by_rules"] is True and attribute == [True]
    assert supervisor.turn_format_by_rules is False  # reset with turn_light after the turn


@pytest.mark.parametrize("sheldon", [False, True])
@pytest.mark.parametrize("role,light", [("gregor", False), ("q", False), ("alfred", False),
                                        ("gregor", True), ("q", True), ("alfred", True), ("isaac", True)])
def test_other_roles_and_light_turns_keep_the_old_prompt_and_no_flag(
        monkeypatch: pytest.MonkeyPatch, role: str, light: bool, sheldon: bool) -> None:
    supervisor, frame, attribute = _turn(monkeypatch, role, light=light, sheldon_mode=sheldon)
    assert "format_by_rules" not in frame and attribute == [False]
    if light:
        assert supervisor.compact_system_prompt == module.LIGHT_ROLE_LINE
    else:
        expected = (f"{get_role_instructions(role, sheldon_mode=sheldon)}\n\n{worker_shim.METHODOLOGY_BODY}"
                    f"Finish with {OLD_FORMAT}.\n\n{worker_shim.CHAT_WRITE_AUTHORITY}\n\n"
                    f"{worker_shim.FINAL_TOOL_RESULT_RULES}")
        assert supervisor.compact_system_prompt == expected


@pytest.mark.parametrize("sheldon", [False, True])
def test_isaac_sheldon_modes_both_use_the_rules_variant(monkeypatch: pytest.MonkeyPatch, sheldon: bool) -> None:
    supervisor, frame, _attribute = _turn(monkeypatch, "isaac", sheldon_mode=sheldon)
    assert frame["format_by_rules"] is True
    assert supervisor.compact_system_prompt.startswith(
        f"{get_role_instructions('isaac', sheldon_mode=sheldon)}\n\n{RULES_METHODOLOGY}")


def _step_cap_prompt(monkeypatch: pytest.MonkeyPatch, by_rules: bool) -> str:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE events (event_type TEXT, payload TEXT)")

    class Keep:
        def __enter__(self) -> sqlite3.Connection:
            return db

        def __exit__(self, *_args: object) -> None:
            pass

    monkeypatch.setattr(module, "open_sqlite_connection", lambda: Keep())
    monkeypatch.setattr(module, "log_event", lambda connection, **kw: None)
    calls: list[dict[str, Any]] = []

    def runner(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return SimpleNamespace(status="success", flow_id="f", response=SimpleNamespace(
            text='{"answer":"Answer: done"}', finish_reason="stop", usage=None, raw_provider_metadata=None))

    session = SESSION
    supervisor = HermesSupervisor("unused", runner=runner)
    supervisor.session = session
    supervisor.turn_format_by_rules = by_rules
    supervisor.turn_cap = 1
    monkeypatch.setattr(module, "bench_input_capacity", lambda _route, _output: (14000, 16000, 2000))
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    supervisor._handle_relay({"id": "r1", "session_ref": session.model_dump(mode="json"),
                              "messages": [{"role": "user", "content": "hello"}], "tools": [TOOL],
                              "allowed_tools": [TOOL["function"]["name"]]})
    return calls[0]["user_prompt"]


def test_step_cap_message_is_chosen_by_the_flag_through_the_call(monkeypatch: pytest.MonkeyPatch) -> None:
    old = _step_cap_prompt(monkeypatch, False)
    new = _step_cap_prompt(monkeypatch, True)
    assert OLD_STEP_CAP in old and NOTICE not in old
    assert f"Stop using tools now and {NOTICE}." in new and "`Answer:`" not in new.split("Stop using tools now")[1]


def _run(replies: list[str], **kwargs: Any) -> list[Any]:
    frame = {"type": "relay_request", "id": "r", "session_ref": SESSION.model_dump(mode="json"),
             "messages": [{"role": "user", "content": "hello"}], "tools": [TOOL],
             "allowed_tools": [TOOL["function"]["name"]]}
    envelope = infer_envelope(frame, route_class="local:llamacpp")
    calls: list[Any] = []

    def runner(**kw: Any) -> Any:
        calls.append(kw)
        return SimpleNamespace(status="success", response=SimpleNamespace(
            text=replies[min(len(calls) - 1, len(replies) - 1)], finish_reason="stop"))

    run_governed_inference(envelope, runner=runner, structured_output_schema=tool_response_schema([TOOL]),
                           max_continuations=1, **kwargs)
    return calls


def test_continuation_prompt_is_exact_with_the_flag_off_and_on() -> None:
    reply = '{"answer":"Let me look"}'
    off = _run([reply, "Answer: done"])
    assert off[1]["user_prompt"].endswith(
        f"\n\nYour previous reply had no tool call and no `Answer:`:\nLet me look\n\n{OLD_CONTINUATION}")
    on = _run([reply, "Answer: done"], format_by_rules=True)
    assert on[1]["user_prompt"].endswith(
        f"\n\nYour previous reply had no tool call and no final answer:\nLet me look\n\n{NEW_CONTINUATION}")
    assert len(_run([reply, reply], format_by_rules=True)) == 2


# ---- finished-reply check --------------------------------------------------------------------------------------

FINAL = "Understood: a pump loop.\nAssumptions: none.\nQuestions:\n1. Which decision depends on this?\nProceed?"


@pytest.mark.parametrize("reply", [
    FINAL,
    "**Understood:** a loop\n**Questions:**\n1) Which goal?",
    "> Understood: a loop\n## Questions:\n2. Which goal?",
    json.dumps({"answer": FINAL}),
    "Understood: a loop\nQuestions: \n\n1. Which goal?",
])
def test_rules_format_reply_is_final_only_with_the_flag(reply: str) -> None:
    assert missing_final_answer(reply, format_by_rules=True) is None
    assert missing_final_answer(reply) is not None


@pytest.mark.parametrize("reply", [
    "Understood: a loop. Let me look at the project now.",
    "Understood: a loop\nQuestions:\nno numbers here",
    "Questions:\n1. Which goal?",
    "Let me think.\nUnderstood: a loop\nQuestions:\n1. Which goal?",
    "Understood: a loop\nAssumptions: none",
])
def test_incomplete_rules_reply_is_unfinished_even_with_the_flag(reply: str) -> None:
    assert missing_final_answer(reply, format_by_rules=True) is not None


def test_answer_reply_is_final_with_the_flag_off_and_on() -> None:
    assert missing_final_answer("Answer: 4 kg.") is None
    assert missing_final_answer("Answer: 4 kg.", format_by_rules=True) is None


# ---- worker side -----------------------------------------------------------------------------------------------

def _worker(monkeypatch: pytest.MonkeyPatch) -> worker_shim.Worker:
    class FakeServer:
        server_port = 12345

        def __init__(self, _address: Any, _handler: Any) -> None:
            pass

        def serve_forever(self) -> None:
            pass

    monkeypatch.setattr(worker_shim, "ThreadingHTTPServer", FakeServer)
    return worker_shim.Worker()


def _stalled_notice(worker: worker_shim.Worker, empty: bool) -> str:
    frames: list[dict[str, Any]] = []
    worker.send = frames.append  # type: ignore[method-assign]
    worker.session = SESSION.model_dump(mode="json")
    worker.consecutive_repeat_calls = 0 if empty else 3
    worker.consecutive_empty_tool_calls = 3 if empty else 0
    worker.last_no_progress_tool = "jarvis_web_search"
    payload = json.dumps({"model": "m", "messages": [{"role": "user", "content": "continue"}],
                          "tools": [{"type": "function", "function": {"name": "jarvis_web_search"}}]}).encode()
    relay = worker._handler().__new__(worker._handler())
    relay.headers = {"Authorization": f"Bearer {worker.token}", "Content-Length": str(len(payload))}
    relay.path = "/v1/chat/completions"
    relay.rfile, relay.wfile = BytesIO(payload), BytesIO()
    relay.send_response = lambda _status: None
    relay.send_header = lambda _name, _value: None
    relay.end_headers = lambda: None
    relay.send_error = lambda *_args: None
    import threading

    def answer() -> None:
        while not frames:
            time.sleep(0.001)
        with worker.pending_lock:
            worker.pending[frames[-1]["id"]].put({"status": "success", "text": '{"answer":"x"}',
                                                  "finish_reason": "stop"})

    thread = threading.Thread(target=answer)
    thread.start()
    relay.do_POST()
    thread.join()
    return next(f for f in frames if f["type"] == "relay_request")["messages"][-1]["content"]


def _turn_frame(**extra: Any) -> dict[str, Any]:
    return {"type": "turn", "id": "t", "prompt": "p", **extra}


@pytest.mark.parametrize("empty,old,new", [
    (False, OLD_STALL, worker_shim.STALL_NOTICE_MESSAGE_BY_RULES),
    (True, OLD_EMPTY_STALL, worker_shim.EMPTY_TOOL_STALL_NOTICE_MESSAGE_BY_RULES),
])
def test_worker_notice_follows_the_frame_flag_and_resets_each_turn(
        monkeypatch: pytest.MonkeyPatch, empty: bool, old: str, new: str) -> None:
    worker = _worker(monkeypatch)
    assert worker.format_by_rules is False
    monkeypatch.setattr(worker, "run_turn", lambda *_a, **_k: None)

    def handle(frame: dict[str, Any]) -> None:
        with monkeypatch.context() as scoped:
            scoped.setattr(worker_shim.threading, "Thread",
                           lambda target, args=(), daemon=None: SimpleNamespace(start=lambda: target(*args)))
            worker.handle_frame(frame)

    handle(_turn_frame(format_by_rules=True))
    assert worker.format_by_rules is True
    assert ANSWER_FORMAT_TEXT not in new and NOTICE in new
    assert _stalled_notice(worker, empty) == new
    handle(_turn_frame())
    assert worker.format_by_rules is False
    assert _stalled_notice(worker, empty) == old
