"""Focused offline tests for Spec 428's pre-answer number check."""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.agents.hermes.provenance import (
    NumericEvidence,
    compute_number_provenance,
    extract_prompt_numeric_evidence,
    extract_tool_numeric_evidence,
    own_script_constants,
    pre_answer_findings,
    pre_answer_repair_items,
)
from app.modules.agents.hermes.supervisor import (
    UPSTREAM_REVISION,
    HermesSupervisor,
    infer_envelope,
    run_governed_inference,
    tool_response_schema,
)
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolResult
from app.modules.ai.thread_service import _attach_number_repair_annotation

SESSION = AgentSessionRef(
    jarvis_thread_id="thread-428",
    hermes_session_id="hermes-428",
    profile_id="isaac",
    workspace_id="workspace-428",
    generation=1,
    upstream_revision=UPSTREAM_REVISION,
)
TOOL = {
    "type": "function",
    "function": {
        "name": "mcp__jarvis__jarvis_knowledge_read",
        "description": "Read knowledge",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}


def _envelope(*, tools: bool = True):
    frame: dict[str, Any] = {
        "id": "relay-428",
        "session_ref": SESSION.model_dump(mode="json"),
        "task_kind": "general",
        "messages": [{"role": "user", "content": "Question"}],
        "tools": [TOOL] if tools else [],
        "allowed_tools": [TOOL["function"]["name"]] if tools else [],
        "max_output_tokens": 2048,
    }
    return infer_envelope(frame, route_class="local:fake")


def _outcome(text: str):
    return SimpleNamespace(
        status="success",
        response=SimpleNamespace(text=text, finish_reason="stop"),
        flow_id="flow-428",
    )


def test_given_prompt_and_tool_numbers_do_not_request_repair() -> None:
    prompt_evidence = extract_prompt_numeric_evidence("Use the supplied value 12.5 and date 2026.")
    tool_evidence = extract_tool_numeric_evidence(
        tool_name="jarvis_knowledge_read",
        call_id="read-1",
        result={"text": "The measured value is 8.25."},
    )
    findings = pre_answer_findings(
        "The given value is 12.5; the measured value is 8.25.",
        [*prompt_evidence, *tool_evidence],
        [],
    )
    assert findings == []
    assert all(item.source_ref == "prompt" and item.tool_name == "prompt" for item in prompt_evidence)


def test_untraced_and_own_constant_calculation_numbers_are_flagged() -> None:
    prompt_evidence = extract_prompt_numeric_evidence("The requested input is 99.")
    constants = own_script_constants(
        'print(15.3 + 60 + 24 + 3600 + 1000 + 1e-3 + 1e-6 + 2); print("888")  # 777',
        prompt_evidence,
    )
    assert constants == ("15.3",)
    calculation_evidence = NumericEvidence(
        value=114.3,
        source_ref="tool:calc-1",
        tool_name="jarvis_python",
        tool_call_id="calc-1",
        own_constants=constants,
    )
    findings = pre_answer_findings(
        "The output is 114.3; another unsupported value is 777.",
        [*prompt_evidence, calculation_evidence],
        [],
    )
    assert findings == [
        {"kind": "own_constant_calculation", "raw": "114.3", "own_constants": ["15.3"]},
        {"kind": "untraced_number", "raw": "777"},
    ]
    assert pre_answer_repair_items(findings) == [
        "114.3: calculated with values the answer does not mention (15.3)",
        "777: not in the prompt nor in a tool result",
    ]
    assert pre_answer_findings("The output is 114.3, assuming 15.3.", [*prompt_evidence, calculation_evidence], []) == []
    annotation = compute_number_provenance(
        "The output is 114.3.",
        [calculation_evidence],
        interaction_id="interaction-428",
        workspace_id="workspace-428",
    )
    assert annotation["entries"][0]["own_constants"] == ["15.3"]


def test_succeeded_python_tool_records_its_own_constants(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = sqlite3.connect(":memory:")

    class ConnectionContext:
        def __enter__(self):
            return connection

        def __exit__(self, *_args: Any) -> None:
            pass

    monkeypatch.setattr(
        "app.modules.agents.hermes.supervisor.open_sqlite_connection",
        lambda: ConnectionContext(),
    )
    monkeypatch.setattr("app.modules.agents.hermes.supervisor.log_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        "app.modules.agents.hermes.supervisor.dispatch_tool",
        lambda call, **_kwargs: StructuredToolResult(
            call_id=call.call_id,
            capability_id=call.capability_id,
            status="succeeded",
            result={"text": "57.3"},
            completed_at=datetime.now(UTC),
        ),
    )
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    supervisor.turn_evidence_ledger = extract_prompt_numeric_evidence("Use the given value 42.")
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_send", sent.append)

    supervisor._handle_tool({
        "id": "calc-428",
        "session_ref": SESSION.model_dump(mode="json"),
        "arguments": {"tool_name": "jarvis_python", "grant_id": "grant-1", "code": "print(15.3 + 42)"},
    })

    calculation_entry = next(item for item in supervisor.turn_evidence_ledger if item.tool_name == "jarvis_python")
    assert calculation_entry.value == 57.3
    assert calculation_entry.own_constants == ("15.3",)
    assert supervisor.turn_tool_outcomes == [
        {"tool_name": "jarvis_python", "status": "succeeded", "error_code": None}
    ]
    assert sent[-1]["tool_result"]["status"] == "succeeded"
    connection.close()


def test_missing_data_after_failed_reads_triggers_unless_that_tool_succeeded() -> None:
    failed = [
        {"tool_name": "jarvis_knowledge_read", "status": "refused", "error_code": "capability_denied"},
        {"tool_name": "jarvis_paper_search", "status": "failed", "error_code": "source_unavailable"},
    ]
    findings = pre_answer_findings("I dati non disponibili; data not found.", [], failed)
    assert pre_answer_repair_items(findings) == [
        "refused jarvis_knowledge_read (capability_denied)",
        "refused jarvis_paper_search (source_unavailable)",
    ]
    assert pre_answer_findings(
        "The requested data is not available.",
        [],
        [*failed, {"tool_name": "jarvis_knowledge_read", "status": "succeeded", "error_code": None}],
    ) == [{"kind": "refused_read", "tool_name": "jarvis_paper_search", "error_code": "source_unavailable"}]
    assert pre_answer_findings(
        "The value was not found.",
        [],
        [{"tool_name": "jarvis_python", "status": "refused", "error_code": "capability_denied"}],
    ) == []


def test_governed_inference_repairs_once_with_tools_still_offered() -> None:
    envelope = _envelope()
    schema = tool_response_schema([TOOL])
    evidence = extract_prompt_numeric_evidence("The known value is 42.")
    tool_outcomes: list[dict[str, Any]] = []
    calls: list[dict[str, Any]] = []
    guards: list[tuple[str, bool | None]] = []
    answers = iter(['{"answer":"The result is 999."}', "Answer: partial second reply"])

    def runner(**kwargs: Any):
        calls.append(kwargs)
        outcome = _outcome(next(answers))
        if len(calls) == 2:
            outcome.response.finish_reason = "length"
        return outcome

    def check(answer: str) -> str | None:
        findings = pre_answer_findings(answer, evidence, tool_outcomes)
        if not findings:
            return None
        return "Repair these values:\n" + "\n".join(pre_answer_repair_items(findings))

    result = run_governed_inference(
        envelope,
        runner=runner,
        structured_output_schema=schema,
        pre_answer_check=check,
        on_guard=lambda kind, parsed: guards.append((kind, parsed)),
    )
    assert result["text"] == "Answer: partial second reply"
    assert len(calls) == 2
    assert all(call["structured_output_schema"] == schema for call in calls)
    assert "999" in calls[1]["user_prompt"]
    assert guards == [("number_repair", None)]


def test_no_tools_skips_check_and_repair_annotation_is_optional_and_bounded() -> None:
    calls = 0

    def check(_answer: str) -> str | None:
        nonlocal calls
        calls += 1
        return "repair"

    result = run_governed_inference(
        _envelope(tools=False),
        runner=lambda **_: _outcome('{"answer":"The result is 999."}'),
        pre_answer_check=check,
    )
    assert result["status"] == "success"
    assert calls == 0

    payload: dict[str, Any] = {"verified_count": 1, "entries": []}
    original = payload.copy()
    _attach_number_repair_annotation(payload, {})
    assert payload == original
    _attach_number_repair_annotation(
        payload,
        {"number_repair": {"repair_pass": False, "repair_items": []}},
    )
    assert payload["repair_pass"] is False
    assert payload["repair_items"] == []
    _attach_number_repair_annotation(
        payload,
        {"number_repair": {"repair_pass": True, "repair_items": [f"item-{i}" for i in range(12)]}},
    )
    assert payload["repair_pass"] is True
    assert payload["repair_items"] == [f"item-{i}" for i in range(10)]


def test_turn_uses_assembled_prompt_evidence_and_returns_repair_annotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = sqlite3.connect(":memory:")

    class ConnectionContext:
        def __enter__(self):
            return connection

        def __exit__(self, *_args: Any) -> None:
            pass

    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    monkeypatch.setattr(supervisor, "_alive", lambda: True)
    monkeypatch.setattr(supervisor, "_send", lambda _frame: None)
    monkeypatch.setattr(
        "app.modules.agents.hermes.supervisor.open_sqlite_connection",
        lambda: ConnectionContext(),
    )
    monkeypatch.setattr(
        "app.modules.local_ai.runtime.model_registry.get_active_model_entry",
        lambda: None,
    )
    monkeypatch.setattr("app.modules.agents.hermes.roles.get_role_instructions", lambda *_args, **_kwargs: "role")
    monkeypatch.setattr("app.modules.consult.sage.flush_sage_queue", lambda _interaction_id: None)
    monkeypatch.setattr("app.modules.consult.sage.clear_sage_queue", lambda _interaction_id: None)

    def await_turn(_request_id: str, **_kwargs: Any) -> dict[str, Any]:
        supervisor.last_flow[SESSION.hermes_session_id] = "flow-428"
        supervisor.turn_number_repair_used = True
        supervisor.turn_number_repair = {"repair_pass": True, "repair_items": ["999"]}
        return {"status": "success", "completed": True, "final_response": "Corrected answer."}

    monkeypatch.setattr(supervisor, "_await", await_turn)
    response = supervisor.turn(
        "Use value 42.",
        context_blocks=[{"source": "test-context", "content": "The context value is 8."}],
        allowed_tools=[],
    )
    assert response["number_repair"] == {"repair_pass": True, "repair_items": ["999"]}
    assert {item.value for item in response["evidence_ledger"]} >= {42.0, 8.0}
    assert all(item.source_ref == "prompt" for item in response["evidence_ledger"])
    assert supervisor.turn_number_repair_used is False
    connection.close()


def test_a_correction_changes_the_draft_and_an_ok_keeps_it() -> None:
    draft = "Answer: The result is 999. The rest stays."
    for reply, expected in (("The result is 999 => The result is 42", "Answer: The result is 42. The rest stays."),
                            ("OK, all the numbers are supported.", draft), ("I checked and 999 is right.", draft), ("", draft)):
        answers = iter([draft, reply])
        result = run_governed_inference(
            _envelope(),
            runner=lambda **_: _outcome(next(answers)),  # noqa: B023
            structured_output_schema=tool_response_schema([TOOL]),
            pre_answer_check=lambda _: "Check 999",
        )
        assert result["text"] == expected


@pytest.mark.parametrize("words", [
    "Nel periodo 26–28 dicembre il lavoro", "dal 3 al 5 maggio 2026", "il 14 Dicembre", "on December 28, 2026", "the 28th of March"])
def test_a_date_in_words_is_not_a_measure(words: str) -> None:
    assert pre_answer_findings(words, [], []) == []


@pytest.mark.parametrize("words", ["it may 37 m be", "a dicembre 37,5 m", "37 m di marzo", "37 marzapani"])
def test_a_number_near_a_month_is_still_checked(words: str) -> None:
    assert [item["raw"][:2] for item in pre_answer_findings(words, [], [])] == ["37"]


@pytest.mark.parametrize(("last", "expected", "note"), [
    ("The result is 999 => The result is 42", "The result is 42. The rest stays.", ""),
    ("OK", "The result is 999. The rest stays.", ""),
    ("411420 => remove the link", "The result is 999. The rest stays.", ""),
    ("In steel it weighs more.", "In steel it weighs more.", "Do it in steel"),  # the draft is overtaken by the user
])
def test_a_check_that_calls_a_tool_still_delivers_the_answer(
    monkeypatch: pytest.MonkeyPatch, last: str, expected: str, note: str,
) -> None:
    """2026-12-29: the check called Python, and the user got only its list of corrections instead of the answer."""
    supervisor = HermesSupervisor("unused")
    supervisor.session = SESSION
    supervisor.active_turn_prompt = "Question"
    sent: list[dict[str, Any]] = []
    asked: list[str] = []
    monkeypatch.setattr(supervisor, "_send", sent.append)
    replies = iter(["Answer: The result is 999. The rest stays.",
                    '{"tool_calls":[{"name":"mcp__jarvis__jarvis_knowledge_read","arguments":{}}]}', f"Answer: {last}"])

    def runner(**kwargs: Any):
        asked.append(kwargs["user_prompt"])
        return _outcome(next(replies))

    supervisor.runner = runner
    frame = {"id": "relay-428", "session_ref": SESSION.model_dump(mode="json"), "task_kind": "general",
             "messages": [{"role": "user", "content": "Question"}], "tools": [TOOL],
             "allowed_tools": [TOOL["function"]["name"]], "max_output_tokens": 2048}
    supervisor._handle_relay(dict(frame))
    assert "tool_calls" in sent[-1]["text"]
    supervisor.waiting_notes = [note] if note else []
    supervisor._handle_relay(dict(frame))
    assert sent[-1]["text"].removeprefix("Answer: ") == expected
    assert (note or "The result is 999") in asked[-1]  # the model sees what it is checking
