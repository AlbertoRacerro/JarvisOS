"""Spec 433 — No fixed tool-call caps in Hermes answer loop."""

from __future__ import annotations

import json
import sqlite3
import threading
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.modules.agents.hermes import supervisor as sup_mod
from app.modules.agents.hermes import worker_shim as shim_mod
from app.modules.agents.hermes.session_pool import HermesSessionPool
from app.modules.agents.hermes.supervisor import (
    DEFAULT_RESEARCH_BUDGET,
    DEFAULT_TURN_CAP,
    RUNAWAY_TURN_CEILING,
    HermesSupervisor,
    infer_envelope,
    turn_deadline,
)
from app.modules.agents.hermes.worker_shim import (
    NO_PROGRESS_STALL_THRESHOLD,
    STALL_NOTICE_MESSAGE,
    Worker,
)
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope
from app.modules.ai.execution import AiTaskOutcome
from app.modules.ai.thread_attachments import ThreadAttachment

SESSION = AgentSessionRef(
    jarvis_thread_id="thread-433",
    hermes_session_id="hermes-433",
    profile_id="isaac",
    workspace_id="ws-433",
    generation=1,
    upstream_revision="rev-433",
)


def _memory_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE events (id TEXT PRIMARY KEY, workspace_id TEXT, event_type TEXT, "
        "actor TEXT, target_type TEXT, target_id TEXT, payload TEXT, created_at TEXT)"
    )
    return conn


@contextmanager
def _existing_conn(conn: sqlite3.Connection):
    yield conn


def _make_grant(capability_id: str, grant_id: str) -> CapabilityGrantRef:
    now = datetime.now(UTC)
    return CapabilityGrantRef(
        grant_id=grant_id,
        capability_id=capability_id,
        issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=SESSION.workspace_id, jarvis_thread_id=SESSION.jarvis_thread_id),
        issued_at=now,
        expires_at=now + timedelta(minutes=30),
    )


def test_defaults_and_turn_deadline_bounds() -> None:
    assert DEFAULT_RESEARCH_BUDGET is None
    assert shim_mod.DEFAULT_RESEARCH_BUDGET is None
    assert RUNAWAY_TURN_CEILING == 1000
    assert shim_mod.RUNAWAY_TURN_CEILING == 1000
    assert DEFAULT_TURN_CAP == RUNAWAY_TURN_CEILING
    assert shim_mod.DEFAULT_TURN_CAP == RUNAWAY_TURN_CEILING
    assert NO_PROGRESS_STALL_THRESHOLD == 3
    assert turn_deadline(240, DEFAULT_TURN_CAP) == 86_400
    assert turn_deadline(1, 1) == 600


def test_nine_plus_distinct_research_reads_succeed_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))
    monkeypatch.setattr(
        sup_mod,
        "dispatch_tool",
        lambda call, **_kw: sup_mod.StructuredToolResult(
            call_id=call.call_id,
            capability_id=call.capability_id,
            status="succeeded",
            result={"ok": True, "query": call.arguments.get("query")},
            completed_at=datetime.now(UTC),
        ),
    )

    supervisor_inst = HermesSupervisor("unused", runner=MagicMock())
    supervisor_inst.session = SESSION
    supervisor_inst.live_grants = {"grant-r": _make_grant("jarvis.decide", "grant-r")}
    assert supervisor_inst.research_budget is None

    sent_frames: list[dict[str, Any]] = []
    supervisor_inst._send = lambda frame: sent_frames.append(frame)

    for i in range(11):
        supervisor_inst._handle_tool(
            {
                "id": f"call-{i}",
                "session_ref": SESSION.model_dump(mode="json"),
                "arguments": {
                    "tool_name": "jarvis_retrieval_query",
                    "grant_id": "grant-r",
                    "query": f"distinct query {i}",
                },
            }
        )

    assert supervisor_inst.turn_research_count == 11
    assert len(sent_frames) == 11
    for frame in sent_frames:
        result = frame["tool_result"]["result"]
        assert "notice" not in result

    # Worker shim also allows 9+ distinct research reads by default and tracks count
    shim = Worker.__new__(Worker)
    shim.tool_results, shim.tool_results_lock = {}, threading.Lock()
    shim.turn_research_count, shim.research_budget = 0, DEFAULT_RESEARCH_BUDGET
    shim.consecutive_repeat_calls = 0
    for i in range(11):
        action, claim = shim.claim_tool_call(f"q:{i}", "jarvis_retrieval_query", False)
        assert action == "run" and claim is not None
    assert shim.turn_research_count == 11


def test_eleven_plus_progressing_steps_succeed_without_turn_cap() -> None:
    supervisor_inst = HermesSupervisor("unused", runner=MagicMock())
    supervisor_inst.session = SESSION
    supervisor_inst.active_role_route = "local:llamacpp"

    def mock_runner(**_kwargs: Any) -> AiTaskOutcome:
        return AiTaskOutcome(
            flow_id="flow-progress",
            status="success",
            ledger_id="l-progress",
            selected_route_class="fake",
            decision=MagicMock(),
            response=MagicMock(
                text=json.dumps({"tool_calls": [{"name": "paper_search", "arguments": {"query": "q"}}]}),
                finish_reason="stop",
            ),
        )

    supervisor_inst.runner = mock_runner
    sent_frames: list[dict[str, Any]] = []
    supervisor_inst._send = lambda frame: sent_frames.append(frame)

    for step in range(12):
        frame = {
            "id": f"relay-{step}",
            "session_ref": SESSION.model_dump(mode="json"),
            "task_kind": "general",
            "messages": [{"role": "user", "content": f"Step {step}"}],
            "tools": [{"type": "function", "function": {"name": "paper_search", "parameters": {}}}],
        }
        supervisor_inst._handle_relay(frame)

    assert supervisor_inst.turn_step_count == 12
    assert supervisor_inst.turn_runaway_ceiling_hit is False
    assert all(frame.get("status") == "success" for frame in sent_frames)
    assert all(frame.get("admitted_tools") != [] for frame in sent_frames)


def test_three_consecutive_repeated_calls_trigger_stall_stop() -> None:
    worker = Worker()
    try:
        worker.session = SESSION.model_dump(mode="json")
        worker.turn_cap = RUNAWAY_TURN_CEILING
        worker.research_budget = DEFAULT_RESEARCH_BUDGET
        worker.tool_results = {}
        worker.consecutive_repeat_calls = 0

        forwarded: list[dict[str, Any]] = []

        def send(frame: dict[str, Any]) -> None:
            forwarded.append(frame)
            if frame.get("type") == "tool_call":
                with worker.pending_lock:
                    worker.pending[frame["id"]].put(
                        {"tool_result": {"status": "succeeded", "result": {"data": "same"}}}
                    )
            elif frame.get("type") == "relay_request":
                with worker.pending_lock:
                    worker.pending[frame["id"]].put(
                        {"status": "success", "text": json.dumps({"answer": "Concluding after stall."}), "finish_reason": "stop"}
                    )

        worker.send = send  # type: ignore[method-assign]

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def call_tool(query: str) -> dict[str, Any]:
            req = urllib.request.Request(
                f"{worker.base_url}/jarvis/tool",
                data=json.dumps({"tool_name": "jarvis_retrieval_query", "query": query}).encode(),
                headers={"Authorization": f"Bearer {worker.token}", "Content-Type": "application/json"},
            )
            with opener.open(req, timeout=5) as resp:
                return json.loads(resp.read().decode())

        # Initial call + 2 repeats -> repeat count = 2 (below threshold 3)
        call_tool("same")
        call_tool("same")
        call_tool("same")
        assert worker.consecutive_repeat_calls == 2

        # A distinct non-repeat call resets the consecutive repeat counter
        call_tool("different")
        assert worker.consecutive_repeat_calls == 0

        # 3 consecutive repeated calls reach NO_PROGRESS_STALL_THRESHOLD
        call_tool("same")
        call_tool("same")
        call_tool("same")
        assert worker.consecutive_repeat_calls == 3

        # Next inference step withholds tools and forces final phase with stall notice
        req = urllib.request.Request(
            f"{worker.base_url}/chat/completions",
            data=json.dumps(
                {
                    "model": "m",
                    "messages": [{"role": "user", "content": "continue"}],
                    "tools": [{"type": "function", "function": {"name": "jarvis_retrieval_query", "parameters": {}}}],
                }
            ).encode(),
            headers={"Authorization": f"Bearer {worker.token}", "Content-Type": "application/json"},
        )
        with opener.open(req, timeout=5) as resp:
            completion = json.loads(resp.read().decode())

        relay = [f for f in forwarded if f.get("type") == "relay_request"][-1]
        assert relay["tools"] == []
        assert relay["allowed_tools"] == []
        assert relay["metadata"]["reasoning_phase"] == "final"
        assert relay["metadata"]["stall_detected"] is True
        assert relay["messages"][-1]["content"] == STALL_NOTICE_MESSAGE
        assert completion["choices"][0]["message"]["content"] == "Concluding after stall."
        assert "tool_calls" not in completion["choices"][0]["message"]
    finally:
        worker.server.shutdown()
        worker.server.server_close()


def test_hitting_turn_cap_records_runaway_ceiling_hit(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))

    supervisor_inst = HermesSupervisor("unused", runner=MagicMock())
    supervisor_inst.session = SESSION
    supervisor_inst.active_role_route = "local:llamacpp"
    supervisor_inst.route_for_role = lambda _role: "local:llamacpp"
    supervisor_inst._alive = lambda: True  # type: ignore[method-assign]
    supervisor_inst.turn_cap = 2

    def mock_runner(**_kwargs: Any) -> AiTaskOutcome:
        return AiTaskOutcome(
            flow_id="flow-runaway",
            status="success",
            ledger_id="l-runaway",
            selected_route_class="fake",
            decision=MagicMock(),
            response=MagicMock(text=json.dumps({"answer": "Done at ceiling."}), finish_reason="stop"),
        )

    supervisor_inst.runner = mock_runner
    sent_frames: list[dict[str, Any]] = []

    def fake_send(frame: dict[str, Any]) -> None:
        sent_frames.append(frame)
        if frame.get("type") == "turn":
            # Simulate 2 relay steps hitting turn_cap=2, then turn_result
            for step in range(2):
                supervisor_inst._handle_relay(
                    {
                        "id": f"relay-{step}",
                        "session_ref": SESSION.model_dump(mode="json"),
                        "task_kind": "general",
                        "messages": [{"role": "user", "content": f"step {step}"}],
                        "tools": [{"type": "function", "function": {"name": "paper_search", "parameters": {}}}],
                    }
                )
            with supervisor_inst.response_ready:
                supervisor_inst.responses[frame["id"]] = {
                    "type": "turn_result",
                    "id": frame["id"],
                    "status": "success",
                    "final_response": "Done at ceiling.",
                    "completed": True,
                    "runaway_ceiling_hit": True,
                }
                supervisor_inst.response_ready.notify_all()

    supervisor_inst._send = fake_send
    result = supervisor_inst.turn("Solve problem", interaction_id="interaction-433")
    assert result["runaway_ceiling_hit"] is True

    guard_rows = conn.execute("SELECT payload FROM events WHERE event_type = 'hermes.turn_guard'").fetchall()
    assert any(json.loads(r["payload"]).get("runaway_ceiling_hit") is True for r in guard_rows)

    completed_rows = conn.execute("SELECT payload FROM events WHERE event_type = 'hermes.turn_completed'").fetchall()
    assert len(completed_rows) == 1
    assert json.loads(completed_rows[0]["payload"])["runaway_ceiling_hit"] is True


def test_non_local_infer_envelope_preserves_tool_results() -> None:
    long_content = "x" * 1500
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "t", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": long_content},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "t", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c2", "content": long_content},
    ]
    envelope = infer_envelope(
        {"id": "req-1", "session_ref": SESSION.model_dump(mode="json"), "messages": messages},
        route_class="external:cheap",
    )
    decoded = json.loads(envelope.prompt)
    assert decoded == messages
    assert decoded[3]["content"] == long_content
    assert decoded[5]["content"] == long_content


def test_answer_now_makes_the_next_step_the_answer_of_that_turn_only(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))
    worker = HermesSupervisor("unused", runner=MagicMock())
    worker.session = SESSION
    worker.active_role_route = "local:llamacpp"
    worker.route_for_role = lambda _role: "local:llamacpp"
    steps: list[tuple[str | None, bool, bool]] = []

    def inference(envelope: Any, **kwargs: Any) -> dict[str, Any]:
        steps.append((kwargs["reasoning_phase"], kwargs["structured_output_schema"] is not None,
                      sup_mod.STEP_CAP_MESSAGE in envelope.prompt))
        return {"status": "success", "text": "Answer: done"}

    monkeypatch.setattr(sup_mod, "run_governed_inference", inference)
    sent: list[dict[str, Any]] = []
    worker._send = sent.append  # type: ignore[method-assign, assignment]
    tool = {"type": "function", "function": {"name": "mcp__jarvis__jarvis_python", "parameters": {"type": "object"}}}

    def step() -> None:
        worker._handle_relay({"type": "relay_request", "id": "r", "session_ref": SESSION.model_dump(mode="json"),
                              "task_kind": "general", "messages": [{"role": "user", "content": "q"}], "tools": [tool]})

    pool = HermesSessionPool(lambda: worker)
    pool.for_thread("t")
    worker.active_interaction_id = "first"
    step()
    pool.answer_now("t")
    step()
    worker.active_interaction_id = "second"
    step()
    assert steps == [(None, True, False), ("final", False, True), (None, True, False)]
    assert sent[1]["admitted_tools"] == []


def test_a_search_for_a_component_hears_that_it_searched_enough_and_keeps_its_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.agents.hermes.ways import ENOUGH_SEARCHING_STEPS

    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))
    tool = {"type": "function", "function": {"name": "mcp__jarvis__jarvis_web_search", "parameters": {"type": "object"}}}
    heard: dict[str, list[bool]] = {}
    for way in ("source", "state_of_art"):
        worker = HermesSupervisor("unused", runner=MagicMock())
        worker.session, worker.active_role_route = SESSION, "local:llamacpp"
        worker.route_for_role = lambda _role: "local:llamacpp"
        worker.turn_conversation, worker.turn_ways, worker.active_interaction_id = True, [way], "first"
        steps: list[bool] = []

        def inference(envelope: Any, steps: list[bool] = steps, **kwargs: Any) -> dict[str, Any]:
            assert kwargs["reasoning_phase"] is None and kwargs["structured_output_schema"] is not None
            steps.append("you have searched for a while" in envelope.prompt)
            return {"status": "success", "text": "Answer: done"}

        monkeypatch.setattr(sup_mod, "run_governed_inference", inference)
        monkeypatch.setattr(worker, "_send", lambda _frame: None)
        for _ in range(ENOUGH_SEARCHING_STEPS + 2):
            worker._handle_relay({"type": "relay_request", "id": "r", "session_ref": SESSION.model_dump(mode="json"),
                                  "task_kind": "general", "messages": [{"role": "user", "content": "q"}], "tools": [tool]})
        heard[way] = steps
    assert heard["source"] == [False] * ENOUGH_SEARCHING_STEPS + [True, True]
    assert heard["state_of_art"] == [False] * (ENOUGH_SEARCHING_STEPS + 2)


def test_a_conversation_that_reads_for_long_hears_it_once_per_step(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.agents.hermes.ways import ENOUGH_READING_STEPS

    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))
    tool = {"type": "function", "function": {"name": "mcp__jarvis__jarvis_dev_read", "parameters": {"type": "object"}}}
    worker = HermesSupervisor("unused", runner=MagicMock())
    worker.session, worker.active_role_route = SESSION, "local:llamacpp"
    worker.route_for_role = lambda _role: "local:llamacpp"
    worker.turn_conversation, worker.active_interaction_id = True, "first"
    heard: list[int] = []

    def inference(envelope: Any, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["structured_output_schema"] is not None  # its tools stay
        heard.append(envelope.prompt.count("you have read for a while"))
        return {"status": "success", "text": "Answer: done"}

    monkeypatch.setattr(sup_mod, "run_governed_inference", inference)
    monkeypatch.setattr(worker, "_send", lambda _frame: None)
    for _ in range(ENOUGH_READING_STEPS + 2):
        worker._handle_relay({"type": "relay_request", "id": "r", "session_ref": SESSION.model_dump(mode="json"),
                              "task_kind": "general", "messages": [{"role": "user", "content": "q"}], "tools": [tool]})
    assert heard == [0] * ENOUGH_READING_STEPS + [1, 1]


def test_a_conversation_whose_calls_give_nothing_new_ends_in_plain_words(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))
    asked: list[str] = []

    def inference(envelope: Any, **_kwargs: Any) -> dict[str, Any]:
        asked.append(envelope.prompt)
        return {"status": "success", "text": "Answer: done"}

    monkeypatch.setattr(sup_mod, "run_governed_inference", inference)
    for conversation in (True, False):
        worker = HermesSupervisor("unused", runner=MagicMock())
        worker.session, worker.active_role_route = SESSION, "local:llamacpp"
        worker.route_for_role = lambda _role: "local:llamacpp"
        worker.turn_conversation, worker.active_interaction_id = conversation, "first"
        monkeypatch.setattr(worker, "_send", lambda _frame: None)
        worker.active_turn_files = [ThreadAttachment(name="data.csv", text="flow 7")]
        worker.hears_notes = True
        assert worker.add_note("a word of mine")
        worker._handle_relay({"type": "relay_request", "id": "r", "session_ref": SESSION.model_dump(mode="json"),
                              "task_kind": "general", "tools": [], "metadata": {"reasoning_phase": "final", "stall_detected": True},
                              "messages": [{"role": "user", "content": "q"}, {"role": "user", "content": STALL_NOTICE_MESSAGE}]})
    talk, analysis = asked
    assert "`Caveats:`" not in talk and "say in one line what you could not get" in talk and "q" in talk
    assert STALL_NOTICE_MESSAGE in analysis
    for prompt in asked:  # what the user gave is still there
        assert "flow 7" in prompt and "a word of mine" in prompt
