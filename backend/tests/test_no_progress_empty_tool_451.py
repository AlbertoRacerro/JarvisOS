"""Spec 451: repeated empty tool outcomes stop the loop."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import UTC, datetime
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.modules.agents.hermes import supervisor, worker_shim
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolResult
from app.modules.ai.execution import AiTaskOutcome

SESSION = AgentSessionRef(
    jarvis_thread_id="thread-451", hermes_session_id="hermes-451", profile_id="isaac",
    workspace_id="ws-451", generation=1, upstream_revision="rev-451",
)


@pytest.mark.parametrize("result,expected", [
    (None, True),
    ({"status": "failed"}, True),
    ({"status": "refused", "result": None, "error_code": "capability_denied"}, True),
    ({"status": "cancelled", "result": None, "error_code": "cancelled"}, True),
    ({"status": "deadline_exceeded", "result": None, "error_code": "timeout"}, True),
    ({"status": "succeeded", "error": "x"}, True),
    ({"status": "succeeded", "result": {"status": "unavailable"}}, True),
    ({"status": "succeeded", "result": {"status": "refused", "error_code": "capability_denied"}}, True),
    ({"status": "succeeded", "result": {"status": "cancelled", "error_code": "cancelled"}}, True),
    ({"status": "succeeded", "result": {"status": "deadline_exceeded", "error_code": "timeout"}}, True),
    ({"status": "succeeded", "result": {"error": "x"}}, True),
    ({"status": "succeeded", "result": {"results": []}}, True),
    ({"status": "succeeded", "result": {"items": [], "hits": [1]}}, False),
    ({"status": "succeeded", "result": {"items": [], "count": 1}}, False),
    ({"status": "succeeded", "result": {"results": [{"title": "x"}]}}, False),
    ({"status": "succeeded", "result": {"notice": "done"}}, False),
    ({"status": "succeeded", "result": {"status": "succeeded", "items": [1]}}, False),
])
def test_result_classification(result: Any, expected: bool) -> None:
    assert worker_shim.is_empty_or_failed_tool_result(result) is expected


def test_outcome_counter_normalizes_names_and_exempts_read_plan() -> None:
    worker = worker_shim.Worker.__new__(worker_shim.Worker)
    worker.tool_results_lock = threading.Lock()
    worker.last_no_progress_tool = None
    worker.consecutive_empty_tool_calls = 0
    empty = {"status": "succeeded", "result": {"results": []}}
    worker.record_tool_outcome("mcp__jarvis__jarvis_web_search", empty)
    worker.record_tool_outcome("jarvis_turn_plan", {"status": "failed"}, is_read_plan=True)
    worker.record_tool_outcome("jarvis_web_search", empty)
    assert (worker.last_no_progress_tool, worker.consecutive_empty_tool_calls) == ("jarvis_web_search", 2)
    worker.record_tool_outcome("jarvis_web_search", {"status": "succeeded", "result": {"results": [1]}})
    assert (worker.last_no_progress_tool, worker.consecutive_empty_tool_calls) == (None, 0)
    worker.record_tool_outcome("jarvis_web_search", empty)
    worker.record_tool_outcome("jarvis_paper_search", empty)
    assert (worker.last_no_progress_tool, worker.consecutive_empty_tool_calls) == ("jarvis_paper_search", 1)


def test_calls_written_together_count_as_one_attempt() -> None:
    worker = worker_shim.Worker.__new__(worker_shim.Worker)
    worker.tool_results_lock = threading.Lock()
    worker.last_no_progress_tool, worker.consecutive_empty_tool_calls = None, 0
    empty = {"status": "succeeded", "result": {"results": []}}
    for step in (1, 2):
        worker.turn_step_count = step
        for _ in range(4):
            worker.record_tool_outcome("jarvis_web_search", empty)
        assert worker.consecutive_empty_tool_calls == step


def _worker_without_socket(monkeypatch: pytest.MonkeyPatch) -> worker_shim.Worker:
    class FakeServer:
        server_port = 12345

        def __init__(self, _address: Any, _handler: Any) -> None:
            pass

        def serve_forever(self) -> None:
            pass

        def shutdown(self) -> None:
            pass

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(worker_shim, "ThreadingHTTPServer", FakeServer)
    return worker_shim.Worker()


def _post(worker: worker_shim.Worker, path: str, body: dict[str, Any], *, expected_error: int | None = None) -> dict[str, Any]:
    relay = worker._handler().__new__(worker._handler())
    payload = json.dumps(body).encode()
    relay.headers = {"Authorization": f"Bearer {worker.token}", "Content-Length": str(len(payload))}
    relay.path = f"/v1{path}"
    relay.rfile = BytesIO(payload)
    relay.wfile = BytesIO()
    relay.send_response = lambda _status: None
    relay.send_header = lambda _name, _value: None
    relay.end_headers = lambda: None
    errors: list[int] = []
    relay.send_error = lambda status, *_args: errors.append(status)
    relay.do_POST()
    if expected_error is not None:
        assert errors == [expected_error]
        return {}
    assert not errors
    return json.loads(relay.wfile.getvalue())


def test_run_turn_resets_outcome_counter(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _worker_without_socket(monkeypatch)
    try:
        worker.session = SESSION.model_dump(mode="json")
        worker.agent = SimpleNamespace(run_conversation=lambda **_kw: {
            "final_response": "done", "turn_exit_reason": "text_response", "completed": True,
        })
        worker.last_no_progress_tool = "jarvis_web_search"
        worker.consecutive_empty_tool_calls = 3
        worker.send = lambda _frame: None  # type: ignore[method-assign]
        worker.run_turn("turn-451", "hello")
        assert worker.last_no_progress_tool is None
        assert worker.consecutive_empty_tool_calls == 0
    finally:
        worker.server.shutdown()
        worker.server.server_close()


@pytest.mark.parametrize("outcome", [
    {"status": "succeeded", "result": {"status": "empty", "results": []}},
    {"status": "succeeded", "result": {"status": "unavailable", "results": []}},
    {"status": "succeeded", "result": {"status": "blocked", "results": []}},
    {"status": "failed"},
])
def test_distinct_empty_calls_force_final_relay(monkeypatch: pytest.MonkeyPatch, outcome: dict[str, Any]) -> None:
    worker = _worker_without_socket(monkeypatch)
    try:
        worker.session = SESSION.model_dump(mode="json")
        frames: list[dict[str, Any]] = []

        def send(frame: dict[str, Any]) -> None:
            frames.append(frame)
            with worker.pending_lock:
                if frame["type"] == "tool_call":
                    worker.pending[frame["id"]].put({"tool_result": outcome})
                elif frame["type"] == "relay_request":
                    worker.pending[frame["id"]].put({
                        "status": "success", "text": json.dumps({"answer": "done"}), "finish_reason": "stop",
                    })

        worker.send = send  # type: ignore[method-assign]
        for index in range(3):
            worker.turn_step_count += 1  # one call a step
            _post(worker, "/jarvis/tool", {
                "tool_name": "mcp__jarvis__jarvis_web_search" if index == 0 else "jarvis_web_search",
                "query": f"public query {index}",
            })
            if index == 1:
                _post(worker, "/jarvis/tool", {"tool_name": "jarvis_turn_plan", "op": "read_plan"})
        assert worker.consecutive_empty_tool_calls == 3
        _post(worker, "/chat/completions", {"model": "m", "messages": [{"role": "user", "content": "continue"}],
                                   "tools": [{"type": "function", "function": {"name": "jarvis_web_search"}}]})
        relay = next(frame for frame in reversed(frames) if frame["type"] == "relay_request")
        assert relay["tools"] == relay["allowed_tools"] == []
        assert relay["metadata"]["reasoning_phase"] == "final"
        assert relay["metadata"]["stall_detected"] is True
        assert relay["metadata"]["stall_reason"] == "repeated_empty_or_failed_tool"
        assert relay["metadata"]["stalled_tool"] == "jarvis_web_search"
        assert relay["metadata"]["consecutive_empty_tool_calls"] == 3
        assert relay["messages"][-1]["content"] == worker_shim.EMPTY_TOOL_STALL_NOTICE_MESSAGE
    finally:
        worker.server.shutdown()
        worker.server.server_close()


@pytest.mark.parametrize("outcomes", [
    [("refused", "capability_denied")] * 3,
    [("cancelled", "cancelled")] * 3,
    [("deadline_exceeded", "timeout")] * 3,
    [("refused", "capability_denied"), ("cancelled", "cancelled"), ("deadline_exceeded", "timeout")],
])
def test_distinct_broker_failures_force_tool_free_answer(
    monkeypatch: pytest.MonkeyPatch, outcomes: list[tuple[str, str]],
) -> None:
    worker = _worker_without_socket(monkeypatch)
    try:
        worker.session = SESSION.model_dump(mode="json")
        frames: list[dict[str, Any]] = []
        next_outcome = iter(outcomes)

        def send(frame: dict[str, Any]) -> None:
            frames.append(frame)
            with worker.pending_lock:
                if frame["type"] == "tool_call":
                    status, error_code = next(next_outcome)
                    result = StructuredToolResult(
                        call_id=frame["id"], capability_id="jarvis.web_search", status=status,
                        error_code=error_code, completed_at=datetime.now(UTC),
                    )
                    worker.pending[frame["id"]].put({"tool_result": result.model_dump(mode="json")})
                elif frame["type"] == "relay_request":
                    assert frame["tools"] == frame["allowed_tools"] == []
                    worker.pending[frame["id"]].put({
                        "status": "success", "text": json.dumps({"answer": "No result is available."}),
                        "finish_reason": "stop",
                    })

        worker.send = send  # type: ignore[method-assign]
        for index, (status, error_code) in enumerate(outcomes):
            worker.turn_step_count += 1  # one call a step
            response = _post(worker, "/jarvis/tool", {
                "tool_name": "jarvis_web_search", "query": f"public query {index}",
            })
            assert response["status"] == status
            assert response["error_code"] == error_code
        assert len([frame for frame in frames if frame["type"] == "tool_call"]) == 3
        assert worker.consecutive_repeat_calls == 0
        assert worker.consecutive_empty_tool_calls == 3

        answer = _post(worker, "/chat/completions", {
            "messages": [{"role": "user", "content": "continue"}],
            "tools": [{"type": "function", "function": {"name": "jarvis_web_search"}}],
        })
        relay = frames[-1]
        assert relay["metadata"]["stall_reason"] == "repeated_empty_or_failed_tool"
        assert relay["messages"][-1]["content"] == worker_shim.EMPTY_TOOL_STALL_NOTICE_MESSAGE
        assert answer["choices"][0]["message"]["content"] == "No result is available."
        assert "tool_calls" not in answer["choices"][0]["message"]
    finally:
        worker.server.shutdown()
        worker.server.server_close()


def test_tool_exception_records_failed_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _worker_without_socket(monkeypatch)
    worker.session = SESSION.model_dump(mode="json")
    worker.send = lambda _frame: (_ for _ in ()).throw(ValueError("tool failed"))  # type: ignore[method-assign]
    _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "public query"}, expected_error=400)
    assert worker.last_no_progress_tool == "jarvis_web_search"
    assert worker.consecutive_empty_tool_calls == 1


def test_progress_or_different_tool_keeps_relay_open(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = _worker_without_socket(monkeypatch)
    worker.session = SESSION.model_dump(mode="json")
    frames: list[dict[str, Any]] = []

    def send(frame: dict[str, Any]) -> None:
        frames.append(frame)
        with worker.pending_lock:
            if frame["type"] == "tool_call":
                query = frame["arguments"].get("query")
                result = {"status": "ok", "results": [{"title": "Guide"}]} if query == "progress" else {
                    "status": "empty", "results": [],
                }
                worker.pending[frame["id"]].put({"tool_result": {"status": "succeeded", "result": result}})
            elif frame["type"] == "relay_request":
                worker.pending[frame["id"]].put({"status": "success", "text": "done", "finish_reason": "stop"})

    worker.send = send  # type: ignore[method-assign]
    _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "empty 1"})
    _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "empty 2"})
    _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "progress"})
    assert worker.consecutive_empty_tool_calls == 0
    _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "empty 3"})
    _post(worker, "/jarvis/tool", {"tool_name": "jarvis_paper_search", "query": "empty 4"})
    assert worker.consecutive_empty_tool_calls == 1
    _post(worker, "/chat/completions", {"messages": [{"role": "user", "content": "continue"}], "tools": []})
    relay = next(frame for frame in reversed(frames) if frame["type"] == "relay_request")
    assert relay["metadata"].get("stall_detected") is None
    assert relay["metadata"].get("reasoning_phase") is None


@contextmanager
def _existing_conn(conn: sqlite3.Connection):
    yield conn


def test_supervisor_records_stall_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE events (id TEXT PRIMARY KEY, workspace_id TEXT, event_type TEXT, "
                 "actor TEXT, target_type TEXT, target_id TEXT, payload TEXT, created_at TEXT)")
    monkeypatch.setattr(supervisor, "open_sqlite_connection", lambda: _existing_conn(conn))
    instance = supervisor.HermesSupervisor("unused", runner=MagicMock())
    instance.session = SESSION
    instance.active_role_route = "local:llamacpp"
    instance.route_for_role = lambda _role: "local:llamacpp"
    instance.runner = lambda **_kwargs: AiTaskOutcome(
        flow_id="flow-451", status="success", ledger_id="ledger-451", selected_route_class="fake",
        decision=MagicMock(), response=MagicMock(text=json.dumps({"answer": "done"}), finish_reason="stop"),
    )
    instance._send = lambda _frame: None  # type: ignore[method-assign]
    instance._handle_relay({
        "id": "relay-451", "session_ref": SESSION.model_dump(mode="json"), "task_kind": "general",
        "messages": [{"role": "user", "content": "continue"}], "tools": [],
        "metadata": {"reasoning_phase": "final", "stall_detected": True,
                     "stall_reason": "repeated_empty_or_failed_tool", "stalled_tool": "jarvis_web_search"},
    })
    events = [json.loads(row["payload"]) for row in conn.execute(
        "SELECT payload FROM events WHERE event_type = 'hermes.turn_guard'")]
    assert any(event == {"kind": "stall", "step": 1, "stall_reason": "repeated_empty_or_failed_tool",
                         "stalled_tool": "jarvis_web_search"} for event in events)
