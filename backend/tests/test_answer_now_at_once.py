"""The button "answer now" always takes effect: the next model call is the answer, written without more reasoning."""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.modules.agents.hermes import supervisor as sup_mod
from app.modules.agents.hermes.session_pool import HermesSessionPool
from app.modules.agents.hermes.supervisor import UPSTREAM_REVISION, HermesSupervisor
from app.modules.agents.hermes.ways import ANSWER_NOW_STARTED_NOTICE, ANSWER_NOW_TOOL_NOTICE, CONVERSATION_ANSWER_NOW
from app.modules.ai import thread_routes
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall, StructuredToolResult

SESSION = AgentSessionRef(jarvis_thread_id="thread-an", hermes_session_id="hermes-an", profile_id="isaac",
                          workspace_id="ws-an", generation=1, upstream_revision=UPSTREAM_REVISION)
TOOL = {"type": "function", "function": {"name": "mcp__jarvis__jarvis_python", "parameters": {"type": "object"}}}


@contextmanager
def _keep(conn: sqlite3.Connection):
    yield conn


def _worker(monkeypatch: pytest.MonkeyPatch) -> tuple[HermesSupervisor, list[dict[str, Any]]]:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.execute("CREATE TABLE events (id TEXT PRIMARY KEY, workspace_id TEXT, event_type TEXT, "
                 "actor TEXT, target_type TEXT, target_id TEXT, payload TEXT, created_at TEXT)")
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _keep(conn))
    worker = HermesSupervisor("unused", runner=MagicMock())
    worker.session, worker.active_role_route = SESSION, "local:llamacpp"
    worker.route_for_role = lambda _role: "local:llamacpp"
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(worker, "_send", sent.append)
    return worker, sent


def _step(worker: HermesSupervisor, task_kind: str = "general") -> None:
    worker._handle_relay({"type": "relay_request", "id": "r", "session_ref": SESSION.model_dump(mode="json"),
                          "task_kind": task_kind, "messages": [{"role": "user", "content": "q"}], "tools": [TOOL]})


def test_the_pool_says_whether_a_turn_was_there_to_hear_the_button() -> None:
    worker = SimpleNamespace(active_interaction_id=None, active_turn_effort=None, answer_now_turn=None)
    pool = HermesSessionPool(lambda: worker)  # type: ignore[arg-type, return-value]
    assert pool.answer_now("t") is False
    pool.for_thread("t")
    assert pool.answer_now("t") is False and worker.answer_now_turn is None
    worker.active_interaction_id = "turn-1"  # between two steps nothing is being written, the turn still runs
    assert pool.answer_now("t") is True and worker.answer_now_turn == "turn-1"


def test_the_button_is_accepted_between_steps_when_no_model_call_is_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(thread_routes, "answer_now", lambda _thread: False)  # nothing is being written now
    state = {"hermes_supervisor": SimpleNamespace(answer_now=lambda _thread: True)}
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(_state=state)))
    assert thread_routes.answer_thread_now("t", request) == {"accepted": True}  # type: ignore[arg-type]
    state["hermes_supervisor"] = SimpleNamespace(answer_now=lambda _thread: False)
    assert thread_routes.answer_thread_now("t", request) == {"accepted": False}  # type: ignore[arg-type]
    monkeypatch.setattr(thread_routes, "answer_now", lambda _thread: True)  # a step is being written and ends
    assert thread_routes.answer_thread_now("t", request) == {"accepted": True}  # type: ignore[arg-type]


@pytest.mark.parametrize("conversation", [True, False])
def test_the_answer_after_the_button_is_asked_without_reasoning(monkeypatch: pytest.MonkeyPatch, conversation: bool) -> None:
    worker, _sent = _worker(monkeypatch)
    worker.turn_conversation = conversation
    worker.active_turn_effort = "high"
    asked: list[tuple[str | None, str | None, str]] = []

    def inference(envelope: Any, **kwargs: Any) -> dict[str, Any]:
        asked.append((kwargs["reasoning_effort"], kwargs["reasoning_phase"], envelope.prompt))
        return {"status": "success", "text": "Answer: done"}

    monkeypatch.setattr(sup_mod, "run_governed_inference", inference)
    pool = HermesSessionPool(lambda: worker)
    pool.for_thread("t")
    worker.active_interaction_id = "turn-1"
    _step(worker)  # an ordinary step
    assert pool.answer_now("t")
    _step(worker, "compression")  # compacting when the button came: it is a summary, not the answer
    _step(worker)
    ordinary, summary, answer = asked
    assert ordinary[:2] == ("high", None) and summary[:2] == ("none", None)
    assert answer[:2] == ("none", "final")  # not "low": low still reasons for thousands of tokens
    assert (CONVERSATION_ANSWER_NOW in answer[2]) is conversation and CONVERSATION_ANSWER_NOW not in ordinary[2]
    assert "usual form" in CONVERSATION_ANSWER_NOW and "language" in CONVERSATION_ANSWER_NOW


def test_a_tool_that_would_delay_the_answer_is_left_behind() -> None:
    worker = HermesSupervisor("unused", runner=MagicMock())
    worker.answer_now_turn = "turn-1"
    release = threading.Event()
    call = StructuredToolCall.model_construct(call_id="c1", capability_id="jarvis.python")

    def slow() -> StructuredToolResult:
        release.wait(10)
        return StructuredToolResult(call_id="c1", capability_id="jarvis.python", status="succeeded",
                                    completed_at=datetime.now(UTC))

    started = time.monotonic()
    result = worker._until_answer_asked("turn-1", call, slow)
    assert time.monotonic() - started < 3 and result.result == {"notice": ANSWER_NOW_STARTED_NOTICE}  # it was running: not "not run"
    release.set()
    other = worker._until_answer_asked("turn-2", call, slow)  # another turn: the tool is waited for
    assert other.result is None and other.status == "succeeded"


def test_a_tool_asked_after_the_button_is_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, sent = _worker(monkeypatch)
    worker.active_interaction_id = worker.answer_now_turn = "turn-1"
    ran: list[bool] = []
    monkeypatch.setattr(sup_mod, "dispatch_tool", lambda *_a, **_k: ran.append(True))
    worker._handle_tool({"id": "c1", "session_ref": SESSION.model_dump(mode="json"),
                         "arguments": {"tool_name": "mcp__jarvis__jarvis_python", "code": "print(1)"}})
    assert not ran and sent[-1]["tool_result"]["result"] == {"notice": ANSWER_NOW_TOOL_NOTICE}
