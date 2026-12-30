"""A tool call written badly is asked again with its reason, and no tool goes away (2026-12-29: one bad call ended the work)."""
from __future__ import annotations

import json
from typing import Any

import pytest

from app.modules.agents.hermes.supervisor import UNREAD_CALLS_IN_A_ROW, run_governed_inference, tool_response_schema
from app.modules.agents.hermes.worker_shim import completion_message
from tests.test_pre_answer_number_check_428 import TOOL, _envelope, _outcome

GOOD = json.dumps({"tool_calls": [{"name": "jarvis_knowledge_read", "arguments": {}}]})


def _run(replies: list[str], **options: Any) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    calls: list[dict[str, Any]] = []
    guards: list[str] = []
    waiting = iter(replies)

    def runner(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return _outcome(next(waiting))

    result = run_governed_inference(_envelope(), runner=runner, structured_output_schema=tool_response_schema([TOOL]),
                                    on_guard=lambda kind, _usable: guards.append(kind), **options)
    return result, calls, guards


@pytest.mark.parametrize(("bad", "reason"), [
    ('{"tool_calls":[{"name":"jarvis_patent_read","arguments":{}}]}', "not among the tools at hand: jarvis_knowledge_read"),
    ('{"tool_calls":[{"name":"jarvis_knowledge_read","arguments":"{q: 1"}]}', "not readable JSON"),
    ('{"tool_calls":[{"name":"jarvis_knowledge_read","arguments":[1]}]}', "must be an object"),
    ('{"tool_calls":[]}', "at least one call"),
])
def test_a_bad_call_is_written_again_with_the_same_tools(bad: str, reason: str) -> None:
    result, calls, guards = _run([bad, bad, GOOD])
    assert json.loads(result["text"])["tool_calls"]
    assert guards == ["call_again", "call_again"]
    assert reason in calls[1]["user_prompt"] and bad in calls[1]["user_prompt"]
    assert calls[0]["structured_output_schema"] == calls[2]["structured_output_schema"] is not None


def test_a_model_that_never_writes_a_call_still_answers() -> None:
    bad = '{"tool_calls":[]}'
    result, _calls, guards = _run([bad] * (UNREAD_CALLS_IN_A_ROW + 1) + ["Answer: in words."])
    assert result["text"] == "Answer: in words."
    assert guards[-1] == "forced_final"


@pytest.mark.parametrize("text", [
    '{"tool_calls":[{"name":"knowledge_read","arguments":{}}]}',
    '{"answer":null,"tool_calls":[{"name":"mcp__jarvis__knowledge_read","arguments":{}}]}',
])
def test_a_call_understood_is_a_call_run(text: str) -> None:
    called = completion_message(text, [TOOL])["tool_calls"][0]["function"]["name"]
    assert called == TOOL["function"]["name"]


def test_an_answer_that_calls_nothing_is_an_answer() -> None:
    said = '{"answer":"The pump gives 12 L/s.","tool_calls":[]}'
    result, calls, _guards = _run([said])
    assert len(calls) == 1 and completion_message(result["text"], [TOOL])["content"] == "The pump gives 12 L/s."


def test_words_beside_a_call_are_kept() -> None:
    message = completion_message('{"answer":"First I read the notes.",' + GOOD[1:], [TOOL])
    assert message["content"] == "First I read the notes." and message["tool_calls"]


def test_a_user_who_asks_for_the_answer_gets_it_at_the_next_reply() -> None:
    result, calls, _guards = _run(['{"tool_calls":[]}', "Answer: in words."], answer_asked=lambda: True)
    assert result["text"] == "Answer: in words." and len(calls) == 2
