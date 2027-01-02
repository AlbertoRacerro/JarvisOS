from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes import supervisor as supervisor_module
from app.modules.agents.hermes.supervisor import HermesSupervisor
from app.modules.ai.agent_contracts import AgentSessionRef
from app.modules.ai.contracts import (
    AIRequest,
    AIResponse,
    AITaskType,
    AIUsage,
    AIUsageSource,
)
from app.modules.ai.execution import run_ai_task
from app.modules.ai.execution_types import ProviderBinding
from app.modules.ai.providers.local_llamacpp_adapter import LocalLlamaCppAdapter
from app.modules.ai.token_flow_runtime import local_response_evidence

SESSION = AgentSessionRef(
    jarvis_thread_id="thread-cache-1",
    hermes_session_id="hermes-cache-1",
    profile_id="coordinator",
    workspace_id="ws-cache-1",
    generation=1,
    upstream_revision=supervisor_module.UPSTREAM_REVISION,
)


class _Keep:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def __enter__(self) -> sqlite3.Connection:
        return self._conn

    def __exit__(self, *_exc: object) -> bool:
        return False


def test_ai_usage_cache_read_tokens_validation() -> None:
    default = AIUsage(provider_id="local", model_id="m", input_tokens=10, output_tokens=5)
    assert default.cache_read_tokens is None

    zero = AIUsage(provider_id="local", model_id="m", input_tokens=10, output_tokens=5, cache_read_tokens=0)
    assert zero.cache_read_tokens == 0

    hit = AIUsage(provider_id="local", model_id="m", input_tokens=10, output_tokens=5, cache_read_tokens=8)
    assert hit.cache_read_tokens == 8

    zero_input = AIUsage(provider_id="local", model_id="m", input_tokens=0, output_tokens=0, cache_read_tokens=0)
    assert zero_input.cache_read_tokens == 0

    with pytest.raises(ValidationError, match="cache_read_tokens cannot exceed input_tokens"):
        AIUsage(provider_id="local", model_id="m", input_tokens=0, output_tokens=0, cache_read_tokens=4)

    with pytest.raises(ValidationError, match="cache_read_tokens cannot exceed input_tokens"):
        AIUsage(provider_id="local", model_id="m", input_tokens=10, output_tokens=5, cache_read_tokens=11)

    with pytest.raises(ValidationError):
        AIUsage(provider_id="local", model_id="m", input_tokens=10, output_tokens=5, cache_read_tokens=-1)


@pytest.mark.parametrize(
    ("body_extra", "expected_input", "expected_cache", "expected_source"),
    [
        # OpenAI prompt_tokens_details.cached_tokens > 0
        (
            {
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 800},
                },
                "timings": {"prompt_n": 200, "cache_n": 750, "predicted_n": 50},
            },
            1000,
            800,
            AIUsageSource.actual,
        ),
        # OpenAI prompt_tokens_details.cached_tokens == 0 is valid and takes precedence over timings.cache_n
        (
            {
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 0},
                },
                "timings": {"prompt_n": 200, "cache_n": 800, "predicted_n": 50},
            },
            1000,
            0,
            AIUsageSource.actual,
        ),
        # Fallback to timings.cache_n when prompt_tokens_details is absent
        (
            {
                "usage": {"prompt_tokens": 1000, "completion_tokens": 50},
                "timings": {"prompt_n": 200, "cache_n": 800, "predicted_n": 50},
            },
            1000,
            800,
            AIUsageSource.actual,
        ),
        # Fallback to timings.cache_n == 0 stays 0 (distinct from None)
        (
            {
                "usage": {"prompt_tokens": 200, "completion_tokens": 50},
                "timings": {"prompt_n": 200, "cache_n": 0, "predicted_n": 50},
            },
            200,
            0,
            AIUsageSource.actual,
        ),
        # Valid full hit (cache_read_tokens == prompt_tokens)
        (
            {
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 100},
                },
            },
            100,
            100,
            AIUsageSource.actual,
        ),
        # Valid full hit from raw timings (prompt_n == 0, cache_n == 800)
        (
            {
                "usage": {"completion_tokens": 50},
                "timings": {"prompt_n": 0, "cache_n": 800, "predicted_n": 50},
            },
            800,
            800,
            AIUsageSource.actual,
        ),
        # Valid zero prompt with zero cache
        (
            {
                "usage": {"prompt_tokens": 0, "completion_tokens": 50},
                "timings": {"prompt_n": 0, "cache_n": 0, "predicted_n": 50},
            },
            0,
            0,
            AIUsageSource.actual,
        ),
        # Raw timings without usage.prompt_tokens: total prompt = prompt_n + cache_n
        (
            {
                "usage": {"completion_tokens": 50},
                "timings": {"prompt_n": 200, "cache_n": 800, "predicted_n": 50},
            },
            1000,
            800,
            AIUsageSource.actual,
        ),
        # Inconsistent timings.cache_n > usage.prompt_tokens -> unknown (None), never clamped to full hit
        (
            {
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                "timings": {"prompt_n": 100, "cache_n": 500, "predicted_n": 50},
            },
            100,
            None,
            AIUsageSource.actual,
        ),
        # Inconsistent prompt_tokens_details.cached_tokens > usage.prompt_tokens -> unknown (None)
        (
            {
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 500},
                },
                "timings": {"prompt_n": 20, "cache_n": 80, "predicted_n": 50},
            },
            100,
            None,
            AIUsageSource.actual,
        ),
        # Evaluated prompt tokens exclude cached tokens reported only in usage details
        (
            {
                "usage": {
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 500},
                },
                "timings": {"prompt_n": 200, "predicted_n": 50},
            },
            700,
            500,
            AIUsageSource.actual,
        ),
        # Incomplete: timings.cache_n alone cannot establish prompt_tokens or actual usage
        (
            {
                "usage": {"completion_tokens": 50},
                "timings": {"cache_n": 500, "predicted_n": 50},
            },
            0,
            None,
            AIUsageSource.mixed,
        ),
        # Incomplete: timings.cache_n alone without completion count stays estimated
        (
            {
                "timings": {"cache_n": 500},
            },
            0,
            None,
            AIUsageSource.estimated,
        ),
        # Incomplete: prompt_tokens_details.cached_tokens alone cannot establish prompt_tokens or actual usage
        (
            {
                "usage": {
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 80},
                },
            },
            0,
            None,
            AIUsageSource.mixed,
        ),
        # Incomplete: zero cached_tokens without prompt count stays unknown
        (
            {
                "usage": {
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 0},
                },
            },
            0,
            None,
            AIUsageSource.mixed,
        ),
        # Neither present -> None
        (
            {
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
            100,
            None,
            AIUsageSource.actual,
        ),
    ],
)
def test_llamacpp_adapter_extracts_cache_read_tokens(
    body_extra: dict[str, Any],
    expected_input: int,
    expected_cache: int | None,
    expected_source: AIUsageSource,
) -> None:
    payload = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], **body_extra}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    adapter = LocalLlamaCppAdapter(client_factory=lambda: httpx.Client(transport=transport))
    result = adapter.complete(AIRequest(task_type=AITaskType.synthesis, prompt="hello"))

    assert result.usage.input_tokens == expected_input
    assert result.usage.cache_read_tokens == expected_cache
    assert result.usage.usage_source == expected_source
    if expected_cache is not None:
        assert result.usage.cache_read_tokens <= result.usage.input_tokens


@pytest.mark.parametrize(
    ("counts", "expected_input", "source"),
    [
        ({"usage": {"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 3}}}, 9, AIUsageSource.actual),
        ({"timings": {"prompt_n": 7, "cache_n": 3}}, 9, AIUsageSource.actual),
        ({"timings": {"cache_n": 3}}, 0, AIUsageSource.mixed),
    ],
)
def test_conclude_from_notes_usage(counts: dict[str, Any], expected_input: int, source: AIUsageSource) -> None:
    usage = {"completion_tokens": 2, **counts.get("usage", {})}
    chunks = iter([
        'data: {"choices":[{"delta":{"reasoning_content":"note"}}]}\n\n',
        'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
        f'data: {json.dumps({**counts, "usage": usage})}\n\ndata: [DONE]\n\n',
    ])
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text=next(chunks)))
    adapter = LocalLlamaCppAdapter(client_factory=lambda: httpx.Client(transport=transport))
    result = adapter.complete(AIRequest(
        task_type=AITaskType.synthesis, prompt="hello", max_output_tokens=2,
        metadata={"session": "notes", "keeps_limit": "true"},
    ))

    assert result.text == "ok"
    assert result.usage.input_tokens == expected_input
    assert result.usage.output_tokens == 3
    assert result.usage.cache_read_tokens is None
    assert result.usage.usage_source == source


def test_local_response_evidence_carries_cache_read_tokens() -> None:
    binding = ProviderBinding(
        route_class="local:general",
        provider_id="local_llamacpp",
        model_id="local-model",
        requires_network=False,
        max_output_tokens=128,
        execution_class="local_compute",
        context_window_tokens=4096,
    )
    req = AIRequest(task_type=AITaskType.synthesis, prompt="hello")
    resp = AIResponse(
        provider_id="local_llamacpp",
        model_id="local-model",
        request_id=req.request_id,
        text="done",
        finish_reason="stop",
        usage=AIUsage(
            provider_id="local_llamacpp",
            model_id="local-model",
            input_tokens=100,
            output_tokens=20,
            cache_read_tokens=64,
            usage_source=AIUsageSource.actual,
        ),
    )
    evidence = local_response_evidence(
        binding=binding,
        response=resp,
        selected_route_class="local:general",
        outcome_reason="success",
        requested_output_ceiling=128,
        effective_output_ceiling=128,
        fallback_index=0,
    )
    assert evidence.cache_read_tokens == 64


class _StubLocalAdapter:
    provider_id = "local_llamacpp"

    def __init__(self, cache_read_tokens: int | None) -> None:
        self._cache_read_tokens = cache_read_tokens

    def complete(self, request: AIRequest) -> AIResponse:
        return AIResponse(
            provider_id=self.provider_id,
            model_id="local-model",
            request_id=request.request_id,
            text="ok",
            finish_reason="stop",
            usage=AIUsage(
                provider_id=self.provider_id,
                model_id="local-model",
                input_tokens=120,
                output_tokens=30,
                cache_read_tokens=self._cache_read_tokens,
                usage_source=AIUsageSource.actual,
            ),
        )


@pytest.mark.parametrize("cache_read_tokens", [96, 0, None])
def test_run_ai_task_persists_cache_read_tokens_to_ai_jobs(
    cache_read_tokens: int | None,
) -> None:
    initialize_database()
    binding = ProviderBinding(
        route_class="local:general",
        provider_id="local_llamacpp",
        model_id="local-model",
        requires_network=False,
        max_output_tokens=128,
        execution_class="local_compute",
        context_window_tokens=4096,
    )
    outcome = run_ai_task(
        user_prompt="ping",
        task_kind="general",
        route_class="local:general",
        adapters={"local_llamacpp": _StubLocalAdapter(cache_read_tokens)},
        bindings={"local:general": binding},
    )
    assert outcome.status == "success"
    with open_sqlite_connection(read_only=True) as conn:
        row = conn.execute(
            "SELECT input_tokens, output_tokens, cache_read_tokens FROM ai_jobs WHERE id = ?",
            (outcome.ledger_id,),
        ).fetchone()
    assert row["input_tokens"] == 120
    assert row["output_tokens"] == 30
    assert row["cache_read_tokens"] == cache_read_tokens


@pytest.mark.parametrize(
    ("cache_read_tokens", "expect_details"),
    [
        (80, {"cached_tokens": 80}),
        (0, {"cached_tokens": 0}),
        (None, None),
    ],
)
def test_hermes_supervisor_forwards_cache_read_tokens(
    monkeypatch: pytest.MonkeyPatch,
    cache_read_tokens: int | None,
    expect_details: dict[str, int] | None,
) -> None:
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE events (event_type TEXT, payload TEXT)")
    monkeypatch.setattr(supervisor_module, "open_sqlite_connection", lambda: _Keep(db))
    monkeypatch.setattr(
        supervisor_module,
        "log_event",
        lambda connection, **kw: connection.execute(
            "INSERT INTO events VALUES (?, ?)", (kw["event_type"], json.dumps(kw["payload"]))
        ),
    )

    def fake_runner(**_kwargs: Any) -> Any:
        usage = AIUsage(
            provider_id="local_llamacpp",
            model_id="local-model",
            input_tokens=100,
            output_tokens=20,
            cache_read_tokens=cache_read_tokens,
            usage_source=AIUsageSource.actual,
        )
        response = SimpleNamespace(
            text='{"answer":"Done."}',
            finish_reason="stop",
            usage=usage,
            raw_provider_metadata={"reasoning_tokens": 5, "timings": {"prompt_ms": 10.0}},
        )
        return SimpleNamespace(status="success", response=response, flow_id="flow-cache-1")

    supervisor = HermesSupervisor("unused", runner=fake_runner)
    monkeypatch.setattr(supervisor_module, "bench_input_capacity", lambda _route, _output: (14000, 16000, 2000))
    supervisor.session = SESSION
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(supervisor, "_send", sent.append)

    supervisor._handle_relay(
        {
            "id": "r-cache-1",
            "session_ref": SESSION.model_dump(mode="json"),
            "messages": [{"role": "user", "content": "Hello"}],
            "tools": [],
            "allowed_tools": [],
        }
    )

    relay_usage = sent[-1]["usage"]
    assert relay_usage["prompt_tokens"] == 100
    assert relay_usage["completion_tokens"] == 20
    assert relay_usage["total_tokens"] == 120
    if expect_details is None:
        assert "prompt_tokens_details" not in relay_usage
    else:
        assert relay_usage["prompt_tokens_details"] == expect_details

    measured = json.loads(
        db.execute("SELECT payload FROM events WHERE event_type='hermes.step_measurement'").fetchone()[0]
    )
    assert measured["cache_read_tokens"] == cache_read_tokens


@pytest.mark.parametrize(
    ("counts", "notes", "expected_input", "expected_output"),
    [
        ({"completion_tokens": 7}, False, None, 7),
        ({"prompt_tokens": 12}, False, 12, 1),
        ({"prompt_tokens": 0}, False, 0, 1),
        ({"completion_tokens": 0}, False, None, 0),
        ({"completion_tokens": 2}, True, None, 3),
    ],
)
def test_run_ai_task_partial_local_usage(
    counts: dict[str, int], notes: bool, expected_input: int | None, expected_output: int,
) -> None:
    initialize_database()
    binding = ProviderBinding(
        route_class="local:general", provider_id="local_llamacpp", model_id="local-model",
        requires_network=False, max_output_tokens=128, execution_class="local_compute",
        context_window_tokens=4096,
    )
    if notes:
        chunks = iter([
            'data: {"choices":[{"delta":{"reasoning_content":"note"}}]}\n\n',
            'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
            f'data: {json.dumps({"usage": counts, "timings": {"cache_n": 3}})}\n\ndata: [DONE]\n\n',
        ])
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=next(chunks)))
    else:
        payload = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": counts}
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
    adapter = LocalLlamaCppAdapter(client_factory=lambda: httpx.Client(transport=transport))
    outcome = run_ai_task(
        user_prompt="ping", task_kind="general", route_class="local:general",
        adapters={"local_llamacpp": adapter}, bindings={"local:general": binding},
        max_output_tokens=2, metadata={"session": "notes", "keeps_limit": "true"} if notes else {},
    )
    assert outcome.status == "success"
    assert outcome.response is not None
    usage = outcome.response.usage
    assert usage.usage_source == AIUsageSource.mixed
    assert usage.input_tokens == (expected_input or 0)
    assert usage.output_tokens == (expected_output if "completion_tokens" in counts else 0)
    with open_sqlite_connection(read_only=True) as conn:
        row = conn.execute(
            "SELECT input_tokens, output_tokens, cache_read_tokens, normalized_usage_source FROM ai_jobs WHERE id = ?",
            (outcome.ledger_id,),
        ).fetchone()
    assert row["normalized_usage_source"] == "estimated"
    assert row["cache_read_tokens"] is None
    assert row["output_tokens"] == expected_output
    if expected_input is None:
        assert row["input_tokens"] > 0
    else:
        assert row["input_tokens"] == expected_input
