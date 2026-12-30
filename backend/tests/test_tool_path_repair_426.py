from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.modules.agents.hermes.knowledge_read_tool import (
    _ALLOWED_VIEWS_ORDER,
    _VIEW_ALLOWED_KEYS,
    _VIEW_EXAMPLES,
    _VIEW_LIMIT_BOUNDS,
    _VIEW_REQUIRED_ARGUMENTS,
    dispatch_knowledge_read_tool,
    knowledge_argument_problem,
)
from app.modules.agents.hermes.supervisor import (
    UPSTREAM_REVISION,
    refusal_message,
    run_governed_inference,
    tool_response_schema,
)
from app.modules.agents.hermes.worker_shim import extract_capped_text
from app.modules.ai.agent_contracts import AgentSessionRef, InferenceEnvelope, StructuredToolCall

_RETRY = "retry with corrected arguments; a refused call does not mean the data is missing"
_SESSION = AgentSessionRef(
    jarvis_thread_id="thread-426",
    hermes_session_id="hermes-426",
    profile_id="default",
    workspace_id="workspace-426",
    generation=1,
    upstream_revision=UPSTREAM_REVISION,
)
_TOOL = {
    "type": "function",
    "function": {
        "name": "mcp__jarvis__jarvis_python",
        "parameters": {"type": "object"},
    },
}


def _call(arguments: dict[str, Any]) -> StructuredToolCall:
    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id="call-426",
        capability_id="jarvis.knowledge_read",
        grant_id="grant-426",
        correlation_id="correlation-426",
        session_ref=_SESSION,
        arguments=arguments,
        requested_at=now,
        deadline_at=now + timedelta(seconds=30),
    )


@pytest.mark.parametrize("view", _ALLOWED_VIEWS_ORDER)
def test_invalid_key_refusal_lists_view_keys_and_example_without_values(view: str) -> None:
    problem = knowledge_argument_problem({"view": view, "secret-key-426": "private-value-426"})
    assert "private-value-426" not in problem
    assert "secret-key-426" not in problem
    assert "accepted keys:" in problem
    assert ", ".join(sorted(_VIEW_ALLOWED_KEYS[view])) in problem
    assert _VIEW_EXAMPLES[view] in problem
    assert problem.endswith(_RETRY)
    assert len(problem) < 400
    assert isinstance(json.loads(_VIEW_EXAMPLES[view]), dict)


@pytest.mark.parametrize(
    ("view", "missing"),
    [
        (view, key)
        for view, keys in _VIEW_REQUIRED_ARGUMENTS.items()
        for key in keys
    ],
)
def test_missing_required_key_names_problem_and_keeps_example(view: str, missing: str) -> None:
    arguments = json.loads(_VIEW_EXAMPLES[view])
    arguments.pop(missing, None)
    problem = knowledge_argument_problem(arguments)
    assert f"`{missing}`" in problem
    assert _VIEW_EXAMPLES[view] in problem
    assert problem.endswith(_RETRY)


def test_unknown_view_uses_this_turn_views_and_all_refusals_end_with_retry() -> None:
    problem = knowledge_argument_problem({"view": "not-a-view"}, ["table_counts", "calc_runs"])
    assert "table_counts,calc_runs" in problem
    assert "not-a-view" not in problem
    assert problem.endswith(_RETRY)
    assert knowledge_argument_problem(
        {"view": "workspaces", "limit": "many"}
    ).endswith(_RETRY)


def test_known_but_unaccepted_key_is_named_and_sweep_needs_its_query() -> None:
    wrong_key = knowledge_argument_problem({"view": "workspaces", "status": "private-status-426"})
    assert "`status` is not accepted for workspaces" in wrong_key
    assert "private-status-426" not in wrong_key
    sweep = knowledge_argument_problem({"view": "parameter_elasticity", "node_ref": "card"})
    assert "`query` is missing" in sweep
    assert sweep.endswith(_RETRY)


@pytest.mark.parametrize("view", _ALLOWED_VIEWS_ORDER)
def test_wrong_workspace_type_and_limit_refusals_are_value_free(view: str) -> None:
    valid_arguments = json.loads(_VIEW_EXAMPLES[view])
    bad_workspace = knowledge_argument_problem(
        {**valid_arguments, "workspace_id": {"private-marker-426": "secret-426"}}
    )
    assert "`workspace_id`" in bad_workspace
    assert "private-marker-426" not in bad_workspace and "secret-426" not in bad_workspace
    assert ", ".join(sorted(_VIEW_ALLOWED_KEYS[view])) in bad_workspace
    assert _VIEW_EXAMPLES[view] in bad_workspace
    assert bad_workspace.endswith(_RETRY)

    bad_limit = knowledge_argument_problem({**valid_arguments, "limit": 100000})
    assert _VIEW_EXAMPLES[view] in bad_limit
    assert bad_limit.endswith(_RETRY)
    if view in _VIEW_LIMIT_BOUNDS:
        assert "`limit`" in bad_limit and "100000" not in bad_limit
    else:
        assert "not accepted" in bad_limit


def test_closed_values_and_reference_prefixes_are_explained_without_echoing() -> None:
    cases = [
        ({"view": "literature_sources", "state": "private-state-426"}, "raw, review, or accepted"),
        ({"view": "runtime_estimate", "solver_kind": "private-solver-426"}, "cfd, dynamic, fem, runner"),
        ({"view": "fmea_checklist", "version_id": "private-version-426", "node_ref": "private-ref-426"},
         "component: prefix"),
        ({"view": "regulation_impact", "version_id": "private-version-426", "node_ref": "private-ref-426"},
         "requirement: prefix"),
    ]
    for arguments, expected in cases:
        problem = knowledge_argument_problem(arguments)
        assert expected in problem
        assert all(value not in problem for key, value in arguments.items()
                   if key != "view" and isinstance(value, str))
        assert problem.endswith(_RETRY)


@pytest.mark.parametrize(
    ("arguments", "error_code"),
    [
        ({"view": "unknown"}, "unknown_view"),
        ({"view": "workspaces", "limit": "many"}, "invalid_arguments"),
        ({"view": "table_counts", "workspace_id": "another-workspace"}, "cross_workspace_denied"),
    ],
)
def test_dispatch_refusal_codes_stay_unchanged(arguments: dict[str, Any], error_code: str) -> None:
    call = _call(arguments)
    assert dispatch_knowledge_read_tool(call, "workspace-426", "error") == (None, error_code)
    message = refusal_message(call, error_code, turn_views=["table_counts", "workspaces"])
    assert message and message.endswith(_RETRY)
    assert "another-workspace" not in message
    if error_code == "cross_workspace_denied":
        assert "current workspace is used when `workspace_id` is omitted" in message
    elif error_code == "unknown_view":
        assert "table_counts,workspaces" in message


def test_fake_model_corrects_a_refused_knowledge_call(monkeypatch: pytest.MonkeyPatch) -> None:
    class EmptyConnection:
        def execute(self, _statement: str) -> None:
            return None

        def __enter__(self) -> EmptyConnection:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    import app.modules.agents.hermes.knowledge_read_tool as knowledge_module

    monkeypatch.setattr(knowledge_module, "open_sqlite_connection", lambda **_kwargs: EmptyConnection())
    monkeypatch.setattr(knowledge_module, "_handle_workspaces", lambda _connection, _arguments: {"view": "workspaces"})
    prompts: list[str] = []

    def fake_model(prompt: str) -> dict[str, Any]:
        prompts.append(prompt)
        if len(prompts) == 1:
            return {"view": "workspaces", "limit": "many"}
        assert _RETRY in prompt
        return {"view": "workspaces", "limit": 1}

    first_arguments = fake_model("Question")
    first_call = _call(first_arguments)
    refused = dispatch_knowledge_read_tool(first_call, "workspace-426", "error")
    assert refused == (None, "invalid_arguments")
    message = refusal_message(first_call, refused[1])
    assert message and "`limit`" in message and "private" not in message

    retry_arguments = fake_model(f"Question\nTool refusal: {message}")
    retried = dispatch_knowledge_read_tool(_call(retry_arguments), "workspace-426", "error")
    assert retried[0] and retried[0]["view"] == "workspaces"
    assert retried[1] == "error"


def _envelope() -> Any:
    now = datetime.now(UTC)
    return InferenceEnvelope(
        envelope_id="envelope-426",
        correlation_id="correlation-426",
        task_kind="general",
        prompt='{"messages":[{"role":"user","content":"Question"}]}',
        route_class="local:fake",
        agent_session=_SESSION,
        requested_at=now,
        deadline_at=now + timedelta(minutes=5),
    )


def _reply(text: str, finish_reason: str = "stop") -> Any:
    return SimpleNamespace(status="success", response=SimpleNamespace(text=text, finish_reason=finish_reason))


@pytest.mark.parametrize(
    "tool_reply",
    [
        '{"tool_calls":[{"name":"mcp__jarvis__jarvis_python","arguments":{"code":"print(1)"}}]}',
        '<|tool_call>call:jarvis_python{"code":"print(1)"}<tool_call|>',
        'mcp__jarvis__jarvis_python({"code":"print(1)"})',
    ],
)
def test_final_tool_call_syntax_gets_one_bounded_finalisation_pass(tool_reply: str) -> None:
    if tool_reply.startswith("mcp__jarvis__"):
        assert extract_capped_text(tool_reply) == tool_reply
    calls: list[dict[str, Any]] = []
    guards: list[str] = []
    replies = iter([tool_reply, "Answer: completed from existing results."])

    def runner(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return _reply(next(replies))

    result = run_governed_inference(
        _envelope(),
        runner=runner,
        on_guard=lambda kind, _usable: guards.append(kind),
    )
    assert result["status"] == "success"
    assert result["text"] == "Answer: completed from existing results."
    assert len(calls) == 2
    assert "Give your final answer now" in calls[1]["user_prompt"]
    assert "Use only results already obtained" in calls[1]["user_prompt"]
    assert calls[1]["structured_output_schema"] is None
    assert guards == ["forced_final"]


def test_second_tool_call_syntax_is_an_explicit_failure_after_one_finalisation() -> None:
    tool_reply = '{"tool_calls":[{"name":"mcp__jarvis__jarvis_python","arguments":{"code":"print(1)"}}]}'
    calls: list[dict[str, Any]] = []
    guards: list[str] = []

    def runner(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return _reply(tool_reply)

    result = run_governed_inference(
        _envelope(),
        runner=runner,
        on_guard=lambda kind, _usable: guards.append(kind),
    )
    assert result == {
        "status": "failed",
        "error": "final_answer_finalization_failed",
        "_tool_call_finalization_used": True,
    }
    assert len(calls) == 2
    assert guards == ["forced_final", "finalization_failed"]


def test_length_truncated_tool_call_is_finalised_before_length_retry() -> None:
    calls: list[dict[str, Any]] = []
    tool_reply = 'mcp__jarvis__jarvis_python({"code":"print(1)"})'

    def runner(**kwargs: Any) -> Any:
        calls.append(kwargs)
        if len(calls) == 1:
            return _reply(tool_reply, finish_reason="length")
        return _reply("Answer: completed.")

    result = run_governed_inference(_envelope(), runner=runner)
    assert result["status"] == "success" and result["text"] == "Answer: completed."
    assert len(calls) == 2
    assert "Give your final answer now" in calls[1]["user_prompt"]


@pytest.mark.parametrize(
    "tool_reply",
    [
        '{"tool_calls":[{"name":"mcp__jarvis__jarvis_python","arguments":{"code":"print(1)"}}]}',
        # Stringified arguments are repaired and promoted by the worker shim, so they must not be finalised.
        '{"tool_calls":[{"name":"jarvis_python","arguments":"{\\"code\\":\\"print(1)\\"}"}]}',
    ],
)
def test_admitted_tool_call_is_left_for_execution_instead_of_finalised(tool_reply: str) -> None:
    calls: list[dict[str, Any]] = []

    def runner(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return _reply(tool_reply)

    result = run_governed_inference(
        _envelope(),
        runner=runner,
        structured_output_schema=tool_response_schema([_TOOL]),
    )
    assert result["status"] == "success"
    assert result["text"] == tool_reply
    assert len(calls) == 1


@pytest.mark.parametrize(("runtime", "session", "efforts"), [
    ("strata", "jarvis-t", ["high", "low"]), ("strata", None, ["high", "high"]), ("llama_cpp", "jarvis-t", ["high", "high"])])
def test_a_model_that_filled_its_memory_thinking_is_asked_to_think_less(
    monkeypatch: pytest.MonkeyPatch, runtime: str, session: str | None, efforts: list[str]
) -> None:
    from app.modules.local_ai.runtime import model_registry

    monkeypatch.setattr(model_registry, "get_active_model_entry",
                        lambda: SimpleNamespace(runtime=runtime, temperature=None))
    calls: list[dict[str, Any]] = []

    def runner(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return _reply("", finish_reason="length") if len(calls) == 1 else _reply("Answer: completed.")

    result = run_governed_inference(_envelope(), runner=runner, reasoning_effort="high", session=session)
    assert result["status"] == "success"
    assert [call["metadata"]["reasoning_effort"] for call in calls] == efforts
