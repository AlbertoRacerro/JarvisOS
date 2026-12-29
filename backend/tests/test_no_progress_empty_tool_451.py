"""A tool that gives nothing or fails is told plainly in its own result; the chat never loses a tool because of it."""

from __future__ import annotations

import json
from io import BytesIO
from typing import Any

import pytest

from app.modules.agents.hermes import worker_shim
from app.modules.ai.agent_contracts import AgentSessionRef

SESSION = AgentSessionRef(
    jarvis_thread_id="thread-451", hermes_session_id="hermes-451", profile_id="isaac",
    workspace_id="ws-451", generation=1, upstream_revision="rev-451",
)
TOOLS = [{"type": "function", "function": {"name": name}} for name in
         ("jarvis_web_search", "jarvis_python", "jarvis_repo_read", "jarvis_formulas")]


@pytest.mark.parametrize("result,expected", [
    (None, True),
    ({"status": "failed"}, True),
    ({"status": "refused", "result": None, "error_code": "capability_denied"}, True),
    ({"status": "cancelled", "result": None, "error_code": "cancelled"}, True),
    ({"status": "deadline_exceeded", "result": None, "error_code": "timeout"}, True),
    ({"status": "succeeded", "error": "x"}, True),
    ({"status": "succeeded", "result": {"status": "unavailable"}}, True),
    ({"status": "succeeded", "result": {"error": "x"}}, True),
    ({"status": "succeeded", "result": {"results": []}}, True),
    ({"status": "succeeded", "result": {"items": [], "hits": [1]}}, False),
    ({"status": "succeeded", "result": {"items": [], "count": 1}}, False),
    ({"status": "succeeded", "result": {"results": [{"title": "x"}]}}, False),
    ({"status": "succeeded", "result": {"notice": "done"}}, False),
    ({"status": "succeeded", "result": {"text": "7"}}, False),
])
def test_result_classification(result: Any, expected: bool) -> None:
    assert worker_shim.is_empty_or_failed_tool_result(result) is expected


def _worker(monkeypatch: pytest.MonkeyPatch, answers: list[dict[str, Any]]) -> tuple[worker_shim.Worker, list[dict[str, Any]]]:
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
    worker = worker_shim.Worker()
    worker.session = SESSION.model_dump(mode="json")
    frames: list[dict[str, Any]] = []
    queued = iter(answers)

    def send(frame: dict[str, Any]) -> None:
        frames.append(frame)
        with worker.pending_lock:
            if frame["type"] == "tool_call":
                worker.pending[frame["id"]].put({"tool_result": next(queued)})
            elif frame["type"] == "relay_request":
                worker.pending[frame["id"]].put({"status": "success", "text": json.dumps({"answer": "done"}),
                                                 "finish_reason": "stop"})

    worker.send = send  # type: ignore[method-assign]
    return worker, frames


def _post(worker: worker_shim.Worker, path: str, body: dict[str, Any]) -> dict[str, Any]:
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
    assert not errors
    return json.loads(relay.wfile.getvalue())


def _stop(worker: worker_shim.Worker) -> None:
    worker.server.shutdown()
    worker.server.server_close()


def test_an_empty_or_failed_result_says_so_in_plain_words(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, _ = _worker(monkeypatch, [{"status": "succeeded", "result": {"results": []}},
                                      {"status": "failed", "result": None, "error_code": "timeout"},
                                      {"status": "succeeded", "result": {"results": [{"title": "x"}]}}])
    try:
        empty = _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "a"})
        assert empty["result"]["note"] == worker_shim.NO_RESULT_NOTE
        failed = _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "b"})
        assert failed["error_code"] == "timeout" and failed["message"] == worker_shim.FAILED_NOTE
        found = _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "c"})
        assert "note" not in found["result"]
    finally:
        _stop(worker)


def test_an_identical_call_gets_the_whole_first_result_and_reads_run_again(monkeypatch: pytest.MonkeyPatch) -> None:
    long = "line\n" * 2000  # far more than the 600 characters the repeat used to be cut to
    worker, frames = _worker(monkeypatch, [{"status": "succeeded", "result": {"text": long}},
                                           {"status": "succeeded", "result": {"text": "first read"}},
                                           {"status": "succeeded", "result": {"text": "second read"}}])
    try:
        first = _post(worker, "/jarvis/tool", {"tool_name": "jarvis_python", "code": "print(1)"})
        again = _post(worker, "/jarvis/tool", {"tool_name": "jarvis_python", "code": "print(1)"})
        assert again == first and again["result"]["text"] == long
        assert "Do not repeat" not in json.dumps(again)
        reads = [_post(worker, "/jarvis/tool", {"tool_name": "jarvis_repo_read", "path": "a"})["result"]["text"]
                 for _ in range(2)]
        assert reads == ["first read", "second read"]
        assert sum(frame["type"] == "tool_call" for frame in frames) == 3
    finally:
        _stop(worker)


def test_a_failed_call_is_run_again_not_answered_from_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, frames = _worker(monkeypatch, [{"status": "failed", "result": None, "error_code": "timeout"},
                                           {"status": "succeeded", "result": {"text": "7"}}])
    try:
        _post(worker, "/jarvis/tool", {"tool_name": "jarvis_python", "code": "print(7)"})
        assert _post(worker, "/jarvis/tool", {"tool_name": "jarvis_python", "code": "print(7)"})["result"]["text"] == "7"
        assert sum(frame["type"] == "tool_call" for frame in frames) == 2
    finally:
        _stop(worker)


def test_after_many_failures_and_repeats_the_next_request_still_carries_every_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    failures = [{"status": "failed", "result": None, "error_code": "timeout"}] * 8
    worker, frames = _worker(monkeypatch, failures + [{"status": "succeeded", "result": {"results": []}}] * 8)
    worker.active_turn_tools = [tool["function"]["name"] for tool in TOOLS]
    try:
        for step in range(1, 9):
            worker.turn_step_count = step
            _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "same"})
        for step in range(9, 17):
            worker.turn_step_count = step
            _post(worker, "/jarvis/tool", {"tool_name": "jarvis_web_search", "query": "same"})
        messages = [{"role": "user", "content": "continue"}]
        _post(worker, "/chat/completions", {"model": "m", "messages": messages, "tools": TOOLS})
        relay = next(frame for frame in reversed(frames) if frame["type"] == "relay_request")
        assert relay["tools"] == TOOLS and relay["allowed_tools"] == worker.active_turn_tools
        assert relay["messages"] == messages  # no notice, no order to answer
        assert "reasoning_phase" not in relay["metadata"]
    finally:
        _stop(worker)


def test_the_runaway_ceiling_is_the_only_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    worker, frames = _worker(monkeypatch, [])
    worker.turn_step_count = worker.turn_cap - 1
    try:
        _post(worker, "/chat/completions", {"model": "m", "messages": [{"role": "user", "content": "c"}], "tools": TOOLS})
        relay = next(frame for frame in reversed(frames) if frame["type"] == "relay_request")
        assert relay["tools"] == [] and relay["metadata"]["runaway_ceiling_hit"] is True
    finally:
        _stop(worker)


