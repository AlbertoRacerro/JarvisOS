from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from app.modules.agents.hermes.provenance import NumericEvidence
from app.modules.agents.hermes.supervisor import HermesSupervisor
from app.modules.agents.hermes.test_time_compute import (
    MAX_TEST_TIME_ATTEMPTS,
    AttemptCandidate,
    resolve_test_time_attempts,
    score_attempt,
    select_best_attempt,
)


def _evidence(value: float, call_id: str = "call-1") -> NumericEvidence:
    return NumericEvidence(
        value=value,
        source_ref="tool:jarvis_python",
        tool_name="jarvis_python",
        tool_call_id=call_id,
    )


def test_resolve_test_time_attempts_env_and_clamping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVIS_TEST_TIME_ATTEMPTS", raising=False)
    assert resolve_test_time_attempts() == 1

    for raw, expected in [
        ("invalid", 1),
        ("", 1),
        ("1.5", 1),
        ("0", 1),
        ("-2", 1),
        ("1", 1),
        ("3", 3),
        ("5", 5),
        ("9", MAX_TEST_TIME_ATTEMPTS),
        ("42", MAX_TEST_TIME_ATTEMPTS),
    ]:
        monkeypatch.setenv("JARVIS_TEST_TIME_ATTEMPTS", raw)
        assert resolve_test_time_attempts() == expected

    monkeypatch.setenv("JARVIS_TEST_TIME_ATTEMPTS", "2")
    assert resolve_test_time_attempts(override=4) == 4
    assert resolve_test_time_attempts(override=0) == 1
    assert resolve_test_time_attempts(override=99) == MAX_TEST_TIME_ATTEMPTS


def test_score_attempt_reads_final_response_and_provenance() -> None:
    resp_clean = {
        "status": "success",
        "completed": True,
        "final_response": "Total power is 65168.9 W.",
    }
    clean = score_attempt(0, resp_clean, [_evidence(65168.9)], [])
    assert clean.status == "completed"
    assert clean.finding_count == 0
    assert clean.numbers == (65168.9,)

    resp_unverified = {
        "status": "success",
        "completed": True,
        "final_response": "Total power is 99999.0 W.",
    }
    unverified = score_attempt(1, resp_unverified, [_evidence(65168.9)], [])
    assert unverified.status == "completed"
    assert unverified.finding_count == 1
    assert unverified.numbers == (99999.0,)

    resp_failed = {"status": "failed", "error": "turn_deadline", "completed": False}
    failed = score_attempt(2, resp_failed, [], [])
    assert failed.status == "failed"
    assert failed.numbers == ()


def test_select_best_attempt_prefers_clean_over_agreeing_unverified() -> None:
    c0 = AttemptCandidate(
        index=0,
        response={"status": "success", "completed": True, "final_response": "42000.0"},
        status="completed",
        finding_count=1,
        numbers=(42000.0,),
        evidence_ledger=[],
        tool_outcomes=[],
    )
    c1 = AttemptCandidate(
        index=1,
        response={"status": "success", "completed": True, "final_response": "42000.0"},
        status="completed",
        finding_count=1,
        numbers=(42000.0,),
        evidence_ledger=[],
        tool_outcomes=[],
    )
    c2 = AttemptCandidate(
        index=2,
        response={"status": "success", "completed": True, "final_response": "65168.9"},
        status="completed",
        finding_count=0,
        numbers=(65168.9,),
        evidence_ledger=[_evidence(65168.9)],
        tool_outcomes=[],
    )
    winner, summary = select_best_attempt([c0, c1, c2])
    assert winner.index == 2
    assert summary["attempts_requested"] == 3
    assert summary["attempts_completed"] == 3
    assert summary["selected_index"] == 2
    assert summary["candidates"][0]["agreement_score"] == 0.5
    assert summary["candidates"][2]["agreement_score"] == 0.0


def test_select_best_attempt_prefers_majority_agreement_on_finding_tie() -> None:
    c0 = AttemptCandidate(
        index=0,
        response={"final_response": "65168.9"},
        status="completed",
        finding_count=0,
        numbers=(65168.9,),
        evidence_ledger=[_evidence(65168.9)],
        tool_outcomes=[],
    )
    c1 = AttemptCandidate(
        index=1,
        response={"final_response": "42000.0"},
        status="completed",
        finding_count=0,
        numbers=(42000.0,),
        evidence_ledger=[_evidence(42000.0)],
        tool_outcomes=[],
    )
    c2 = AttemptCandidate(
        index=2,
        response={"final_response": "65200.0"},
        status="completed",
        finding_count=0,
        numbers=(65200.0,),
        evidence_ledger=[_evidence(65200.0)],
        tool_outcomes=[],
    )
    winner, summary = select_best_attempt([c0, c1, c2])
    assert winner.index == 0
    assert summary["selected_index"] == 0
    assert summary["candidates"][0]["agreement_score"] == 0.5
    assert summary["candidates"][1]["agreement_score"] == 0.0
    assert summary["candidates"][2]["agreement_score"] == 0.5


def test_select_best_attempt_handles_failures_and_tie_breaks() -> None:
    failed = AttemptCandidate(
        index=0,
        response={"status": "failed", "completed": False},
        status="failed",
        finding_count=0,
        numbers=(),
        evidence_ledger=[],
        tool_outcomes=[],
    )
    ok_early = AttemptCandidate(
        index=1,
        response={"status": "success", "completed": True, "final_response": "10.0"},
        status="completed",
        finding_count=0,
        numbers=(10.0,),
        evidence_ledger=[_evidence(10.0)],
        tool_outcomes=[],
    )
    ok_late = AttemptCandidate(
        index=2,
        response={"status": "success", "completed": True, "final_response": "20.0"},
        status="completed",
        finding_count=0,
        numbers=(20.0,),
        evidence_ledger=[_evidence(20.0)],
        tool_outcomes=[],
    )
    winner, summary = select_best_attempt([failed, ok_early, ok_late])
    assert winner.index == 1
    assert summary["attempts_completed"] == 2
    assert summary["selected_index"] == 1

    with pytest.raises(ValueError, match="candidates must not be empty"):
        select_best_attempt([])


def _make_stub_supervisor() -> HermesSupervisor:
    supervisor = HermesSupervisor(sys.executable)
    supervisor.session = SimpleNamespace(  # type: ignore[assignment]
        jarvis_thread_id="thread-1",
        hermes_session_id="hermes-sess-1",
        workspace_id="ws-1",
        profile_id="default",
    )
    return supervisor


def test_supervisor_turn_default_and_light_run_single_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    supervisor = _make_stub_supervisor()
    calls: list[dict[str, Any]] = []

    def fake_single_turn(prompt: str, **kwargs: Any) -> dict[str, Any]:
        calls.append({"prompt": prompt, **kwargs})
        return {"status": "success", "completed": True, "final_response": "ok"}

    monkeypatch.delenv("JARVIS_TEST_TIME_ATTEMPTS", raising=False)
    with patch.object(supervisor, "_run_single_turn", side_effect=fake_single_turn), \
         patch.object(supervisor, "_record_turn_event") as record_mock:
        res = supervisor.turn("compute x")
    assert len(calls) == 1
    assert "test_time_compute" not in res
    record_mock.assert_not_called()

    calls.clear()
    monkeypatch.setenv("JARVIS_TEST_TIME_ATTEMPTS", "3")
    with patch.object(supervisor, "_run_single_turn", side_effect=fake_single_turn), \
         patch.object(supervisor, "_record_turn_event") as record_mock:
        res_light = supervisor.turn("hello", light=True, test_time_attempts=3)
    assert len(calls) == 1
    assert "test_time_compute" not in res_light
    record_mock.assert_not_called()


def test_supervisor_turn_multi_attempt_selects_winner_restores_ledger_and_emits_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    supervisor = _make_stub_supervisor()
    monkeypatch.setenv("JARVIS_TEST_TIME_ATTEMPTS", "3")

    ev_winner = _evidence(65168.9, call_id="win-call")
    ev_other = _evidence(42000.0, call_id="other-call")
    attempt_specs: list[tuple[dict[str, Any], list[NumericEvidence], list[dict[str, Any]]]] = [
        (
            {"status": "success", "completed": True, "final_response": "Result is 42000.0"},
            [ev_other],
            [{"tool_name": "jarvis_python", "status": "succeeded", "attempt": 0}],
        ),
        (
            {"status": "success", "completed": True, "final_response": "Result is 65168.9"},
            [ev_winner],
            [{"tool_name": "jarvis_python", "status": "succeeded", "attempt": 1}],
        ),
        (
            {"status": "success", "completed": True, "final_response": "Result is 65168.9"},
            [ev_winner],
            [{"tool_name": "jarvis_python", "status": "succeeded", "attempt": 2}],
        ),
    ]
    call_idx = {"n": 0}

    def fake_single_turn(prompt: str, **kwargs: Any) -> dict[str, Any]:
        idx = call_idx["n"]
        call_idx["n"] += 1
        resp, ledger, outcomes = attempt_specs[idx]
        supervisor.turn_evidence_ledger = list(ledger)
        supervisor.turn_tool_outcomes = list(outcomes)
        return dict(resp)

    with patch.object(supervisor, "_run_single_turn", side_effect=fake_single_turn), \
         patch.object(supervisor, "_record_turn_event") as record_mock:
        result = supervisor.turn("calculate power", interaction_id="int-438")

    assert call_idx["n"] == 3
    assert result["final_response"] == "Result is 65168.9"
    assert result["test_time_compute"]["attempts_requested"] == 3
    assert result["test_time_compute"]["attempts_completed"] == 3
    assert result["test_time_compute"]["selected_index"] == 1
    assert supervisor.turn_evidence_ledger == [ev_winner]
    assert supervisor.turn_tool_outcomes == [{"tool_name": "jarvis_python", "status": "succeeded", "attempt": 1}]

    record_mock.assert_called_once()
    event_args = record_mock.call_args.args
    assert event_args[0] == "int-438"
    assert event_args[1] == "hermes.test_time_compute"
    payload = event_args[2]
    assert payload["selected_index"] == 1
    assert "final_response" not in str(payload)
    assert "calculate power" not in str(payload)


def test_worker_ephemeral_attempt_isolates_history_and_commits_winner() -> None:
    import threading

    from app.modules.agents.hermes.worker_shim import Worker

    worker = Worker.__new__(Worker)
    worker.turn_lock = threading.Lock()
    worker.tool_results_lock = threading.Lock()
    worker.tool_results = {}
    worker.history = [{"role": "user", "content": "prior"}, {"role": "assistant", "content": "prior answer"}]
    worker.candidate_histories = {}
    worker.session = {"hermes_session_id": "sess-1", "profile_id": "isaac"}
    sent_frames: list[dict[str, Any]] = []
    worker.send = sent_frames.append  # type: ignore[method-assign]
    worker.event = lambda *_args, **_kwargs: None  # type: ignore[method-assign]

    seen_histories: list[list[dict[str, Any]]] = []

    class FakeAgent:
        def __init__(self) -> None:
            self.ephemeral_system_prompt = ""
            self._n = 0

        def clear_interrupt(self) -> None:
            pass

        def run_conversation(self, *, user_message: str, conversation_history: list[dict[str, Any]], task_id: str) -> dict[str, Any]:
            seen_histories.append(list(conversation_history))
            self._n += 1
            ans = f"attempt-{self._n}"
            return {
                "final_response": ans,
                "completed": True,
                "turn_exit_reason": "text_response",
                "messages": [*conversation_history, {"role": "user", "content": user_message}, {"role": "assistant", "content": ans}],
            }

    worker.agent = FakeAgent()

    worker.run_turn("req-1", "compute X", ephemeral_attempt=True)
    worker.run_turn("req-2", "compute X", ephemeral_attempt=True)

    # Both attempts must see the exact same pre-turn history, without attempt-1 leaking into attempt-2.
    assert len(seen_histories) == 2
    assert seen_histories[0] == [{"role": "user", "content": "prior"}, {"role": "assistant", "content": "prior answer"}]
    assert seen_histories[1] == [{"role": "user", "content": "prior"}, {"role": "assistant", "content": "prior answer"}]
    assert len(worker.history) == 2
    assert set(worker.candidate_histories.keys()) == {"req-1", "req-2"}

    # Committing req-2 promotes only req-2's history and clears candidate storage.
    worker.handle_frame({"type": "commit_attempt", "id": "commit-1", "attempt_request_id": "req-2"})
    assert worker.candidate_histories == {}
    assert worker.history[-1]["content"] == "attempt-2"
    assert sent_frames[-1]["type"] == "ack"
    assert sent_frames[-1]["id"] == "commit-1"

