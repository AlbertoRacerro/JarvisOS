"""Offline broker and guarded general-search checks for spec 430."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

import pytest

from app.core import packs
from app.modules.agents.hermes import broker_mcp, supervisor, web_search_tool, worker_shim
from app.modules.ai import thread_service
from app.modules.ai.agent_contracts import AgentSessionRef, CapabilityGrantRef, CapabilityScope, StructuredToolCall
from app.modules.consult import mcp_server, zone_c_guard


class _Opener:
    def __init__(self, results, unresponsive_engines=None):
        self.results = results
        self.unresponsive_engines = unresponsive_engines
        self.requests = []

    def open(self, request, timeout):
        self.requests.append(request.full_url)
        body = {"results": self.results}
        if self.unresponsive_engines is not None:
            body["unresponsive_engines"] = self.unresponsive_engines
        return BytesIO(json.dumps(body).encode())


def _call():
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(
        grant_id="public-grant", capability_id="jarvis.web_search", issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id="public-workspace", jarvis_thread_id="public-thread"),
        issued_at=now, expires_at=now + timedelta(minutes=5),
    )
    session = AgentSessionRef(
        jarvis_thread_id="public-thread", hermes_session_id="public-session", profile_id="isaac",
        workspace_id="public-workspace", generation=1, upstream_revision=supervisor.UPSTREAM_REVISION,
    )
    call = StructuredToolCall(
        call_id="search-call", capability_id="jarvis.web_search", grant_id=grant.grant_id,
        correlation_id="search-call", session_ref=session, arguments={"query": "SI metre definition"},
        requested_at=now, deadline_at=now + timedelta(seconds=30),
    )
    return call, grant


@pytest.mark.parametrize("surface", ["none", "general", "process", "bluecad", "studio", "versions"])
@pytest.mark.parametrize("question", ["What is water density? Cite a source", "Read patent claims", "Find research papers", "Inspect repository code"])
def test_search_and_page_reader_selected_together(surface, question):
    tools = thread_service._turn_tools(surface, question)
    assert len(tools) <= 7
    assert "mcp__jarvis__jarvis_web_search" in tools
    assert "mcp__jarvis__jarvis_browser_page_read" in tools
    if surface in {"process", "bluecad", "studio", "versions"}:
        assert {f"mcp__jarvis__jarvis_{surface}_read", f"mcp__jarvis__jarvis_{surface}_act"} <= set(tools)
    assert "mcp__jarvis__jarvis_python" in tools
    if "patent" in question:
        assert "mcp__jarvis__jarvis_patent_read" in tools
    if "papers" in question:
        assert "mcp__jarvis__jarvis_paper_search" in tools
    if "repository" in question:
        assert {"mcp__jarvis__jarvis_repo_read", "mcp__jarvis__jarvis_dev_read"} <= set(tools)


@pytest.mark.parametrize("surface", ["general", "process", "bluecad", "studio", "versions"])
@pytest.mark.parametrize("question", [
    "Search Second Brain for the project decisions and memory records",
    "Retrieve workspace documents about the design",
])
def test_project_retrieval_keeps_structured_and_surface_tools(surface, question):
    tools = set(thread_service._turn_tools(surface, question))
    prefix = "mcp__jarvis__jarvis_"
    assert len(tools) <= 7
    assert {prefix + name for name in (
        "python", "retrieval_query", "knowledge_read", "web_search", "browser_page_read",
    )} <= tools
    if surface != "general":
        assert {prefix + surface + "_read", prefix + surface + "_act"} <= tools
    assert prefix + "turn_plan" not in tools
    if surface == "bluecad":
        assert prefix + "bench_run" not in tools
        assert prefix + "bench_read" not in tools


@pytest.mark.parametrize("surface", ["process", "studio", "versions", "bluecad"])
def test_local_literature_lookup_keeps_local_and_native_tools(surface):
    tools = set(thread_service._turn_tools(surface, "Show our literature entries"))
    prefix = "mcp__jarvis__jarvis_"
    assert len(tools) <= 7
    assert {prefix + name for name in (
        "python", surface + "_read", surface + "_act", "web_search", "browser_page_read",
        "retrieval_query", "knowledge_read",
    )} <= tools
    assert prefix + "paper_search" not in tools
    assert prefix + "paper_pdf_read" not in tools


def test_public_paper_search_offers_search_and_pdf_tools():
    tools = set(thread_service._turn_tools("general", "Find research papers"))
    prefix = "mcp__jarvis__jarvis_"
    assert len(tools) <= 7
    assert {prefix + name for name in (
        "web_search", "browser_page_read", "paper_search", "paper_pdf_read",
    )} <= tools


@pytest.mark.parametrize("query, reason_text", [
    ("public%2Dthread density", "private IDs"),
    ("public%252Dthread density", "private IDs"),
    ("ze%2570hyr density", "protected project terms"),
    ("api%255Fkey%253Dabc123 density", "potential secret"),
])
def test_encoded_private_query_never_reaches_fake_upstream(monkeypatch, tmp_path, query, reason_text):
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv(packs.PACK_PATH_ENV, str(Path(__file__).parent / "fixtures/packs/zephyr"))
    monkeypatch.setenv(zone_c_guard.FAKE_TRANSPORT_ENV, "1")
    packs._load.cache_clear()
    try:
        opener = _Opener([])
        call, grant = _call()
        call = call.model_copy(update={"arguments": {"query": query}})
        result = supervisor.dispatch_tool(call, live_grants={grant.grant_id: grant}, web_search_opener=opener)
        assert result.status == "succeeded"
        assert result.result["status"] == "blocked"
        assert result.result["results"] == []
        assert reason_text in result.result["reason"]
        assert query not in result.result["reason"]
        assert not opener.requests
    finally:
        packs._load.cache_clear()


def test_broker_schema_and_grant():
    schema = next(tool for tool in broker_mcp._TOOLS if tool["name"] == "jarvis_web_search")["inputSchema"]
    assert schema["required"] == ["grant_id", "query"]
    assert set(schema["properties"]) == {"grant_id", "query"}
    assert "mcp__jarvis__jarvis_web_search" in supervisor.HERMES_TOOL_ALLOWLIST
    assert "mcp__jarvis__jarvis_web_search" in worker_shim.ADMITTED_TOOLS
    assert next(item for item in supervisor.PRODUCTION_CAPABILITY_REGISTRY.for_route("ai-threads")
                if item.capability_id == "jarvis.web_search").action_class == "READ"


def test_fake_proxy_returns_bounded_citeable_results(monkeypatch):
    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda *_a, **_kw: (True, "ok"))
    monkeypatch.setattr(web_search_tool, "evaluate_zone_c_request", lambda *_a, **_kw: SimpleNamespace(allowed=True))
    monkeypatch.setattr(web_search_tool, "RESULT_COUNT", 2)
    opener = _Opener([
        {"title": "<b>Metre</b>", "url": "https://www.bipm.org/en/measurement-units", "content": "Defined using light."},
        {"title": "Private", "url": "https://127.0.0.1/secret", "content": "Never cite"},
        {"title": "Extra", "url": "https://example.org/extra", "content": "Omitted"},
    ])
    call, grant = _call()
    result = supervisor.dispatch_tool(call, live_grants={grant.grant_id: grant}, web_search_opener=opener)
    assert result.status == "succeeded"
    assert result.result == {"status": "ok", "results": [{
        "title": "Metre", "url": "https://www.bipm.org/en/measurement-units",
        "snippet": "Defined using light.", "retrieval_status": "search_result",
    }], "count": 1}
    assert len(opener.requests) == 1 and "SI+metre+definition" in opener.requests[0]


@pytest.mark.parametrize("reason", ["pack_term", "sanitized_diff", "exact_combination"])
def test_blocked_query_never_reaches_fake_proxy(monkeypatch, reason):
    opener = _Opener([])
    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda *_a, **_kw: (False, reason))
    call, grant = _call()
    result = supervisor.dispatch_tool(call, live_grants={grant.grant_id: grant}, web_search_opener=opener)
    assert result.status == "succeeded"
    assert result.result["status"] == "blocked"
    assert result.result["results"] == []
    assert "SI metre definition" not in result.result["reason"]
    assert not opener.requests


def test_null_proxy_results_do_not_break_dispatch(monkeypatch):
    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda *_a, **_kw: (True, "ok"))
    opener = _Opener(None)
    call, grant = _call()
    result = supervisor.dispatch_tool(call, live_grants={grant.grant_id: grant}, web_search_opener=opener)
    assert result.status == "succeeded"
    assert result.result["status"] == "unavailable"
    assert result.result["results"] == []
    assert "SI metre definition" not in str(result.result)


def test_invalid_utf8_search_proxy_response_is_unavailable_without_query(monkeypatch):
    class _InvalidUtf8Opener:
        def open(self, request, timeout):
            return BytesIO(b"\xff")

    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda *_a, **_kw: (True, "ok"))
    call, grant = _call()
    result = supervisor.dispatch_tool(
        call,
        live_grants={grant.grant_id: grant},
        web_search_opener=_InvalidUtf8Opener(),
    )
    assert result.status == "succeeded"
    assert result.result["status"] == "unavailable"
    assert "SI metre definition" not in str(result.result)


def test_unsafe_returned_urls_are_dropped(monkeypatch):
    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda *_a, **_kw: (True, "ok"))
    monkeypatch.setattr(web_search_tool, "evaluate_zone_c_request", lambda *_a, **_kw: SimpleNamespace(allowed=True))
    opener = _Opener([
        {"title": "Bad", "url": "http://example.org/a", "content": "x"},
        {"title": "Bad", "url": "https://10.0.0.1/a", "content": "x"},
    ])
    call, grant = _call()
    result = supervisor.dispatch_tool(call, live_grants={grant.grant_id: grant}, web_search_opener=opener)
    assert result.result["status"] == "empty"


def test_web_reads_survive_earlier_research_budget():
    shim = worker_shim.Worker.__new__(worker_shim.Worker)
    shim.tool_results_lock = Lock()
    shim.tool_results = {}
    shim.turn_research_count = shim.research_budget = 8
    assert shim.claim_tool_call("search", "mcp__jarvis__jarvis_web_search", False)[0] == "run"
    assert shim.claim_tool_call("page", "mcp__jarvis__jarvis_browser_page_read", False)[0] == "run"
    assert shim.claim_tool_call("search", "mcp__jarvis__jarvis_web_search", False)[0] == "repeat"
    assert shim.claim_tool_call("paper", "mcp__jarvis__jarvis_paper_search", False)[0] == "budget"


def test_public_snippets_keep_ordinary_words_but_drop_secrets(monkeypatch):
    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda *_a, **_kw: (True, "ok"))
    monkeypatch.setattr(web_search_tool, "evaluate_zone_c_request", lambda *_a, **_kw: SimpleNamespace(allowed=True))
    opener = _Opener([
        {"title": "Guide", "url": "https://example.org/a", "content": "Confidential intervals for pipe friction."},
        {"title": "Leak", "url": "https://example.org/b", "content": "Use api_key=abc123 in config"},
    ])
    call, grant = _call()
    result = supervisor.dispatch_tool(call, live_grants={grant.grant_id: grant}, web_search_opener=opener)
    assert [item["url"] for item in result.result["results"]] == ["https://example.org/a"]


def test_pinned_config_includes_jarvis_web_search_and_completion_promotes_it():
    config = worker_shim.pinned_config("http://127.0.0.1:1", "token")
    include = config["mcp_servers"]["jarvis"]["tools"]["include"]
    assert "jarvis_web_search" in include

    tools = [{"type": "function", "function": {"name": "mcp__jarvis__jarvis_web_search"}}]
    for call_name in ("jarvis_web_search", "mcp__jarvis__jarvis_web_search", "web_search"):
        proposal = json.dumps({"tool_calls": [{"name": call_name, "arguments": {"grant_id": "g1", "query": "water viscosity"}}]})
        promoted = worker_shim.completion_message(proposal, tools)
        assert promoted["content"] is None
        assert promoted["tool_calls"][0]["function"]["name"] == "mcp__jarvis__jarvis_web_search"
        assert json.loads(promoted["tool_calls"][0]["function"]["arguments"]) == {"grant_id": "g1", "query": "water viscosity"}

    rejected_proposal = json.dumps({"tool_calls": [{"name": "jarvis_web_search", "arguments": {"grant_id": "g1", "query": "water viscosity"}}]})
    assert worker_shim.completion_message(rejected_proposal, [{"type": "function", "function": {"name": "mcp__jarvis__jarvis_python"}}]) == {
        "role": "assistant",
        "content": rejected_proposal,
    }


def _search(monkeypatch, opener):
    monkeypatch.setattr(mcp_server, "evaluate_search_guard", lambda *_a, **_kw: (True, "ok"))
    monkeypatch.setattr(web_search_tool, "evaluate_zone_c_request", lambda *_a, **_kw: SimpleNamespace(allowed=True))
    call, grant = _call()
    return supervisor.dispatch_tool(call, live_grants={grant.grant_id: grant}, web_search_opener=opener).result


def test_suspended_engines_with_no_results_are_unavailable(monkeypatch):
    result = _search(monkeypatch, _Opener([], [["brave", "too many requests"], ["duckduckgo", "CAPTCHA"]]))
    assert result["status"] == "unavailable"
    assert result["engines_unavailable"] == ["brave", "duckduckgo"]
    assert result["results"] == []
    assert "Repeating the same search now will not help" in result["reason"]
    # Upstream reason texts are never forwarded.
    assert "too many requests" not in str(result) and "CAPTCHA" not in str(result)


def test_unresponsive_engines_do_not_discard_results(monkeypatch):
    result = _search(monkeypatch, _Opener(
        [{"title": "Metre", "url": "https://www.bipm.org/en/measurement-units", "content": "Defined using light."}],
        [["brave", "too many requests"]],
    ))
    assert result["status"] == "ok" and result["count"] == 1
    assert "engines_unavailable" not in result


@pytest.mark.parametrize("engines", [None, [], "brave", {"brave": "x"}, [["", "x"], [7, "x"], "brave", [], ["a\nb", "x"], ["x" * 41, "x"]]])
def test_missing_or_malformed_unresponsive_engines_stay_empty(monkeypatch, engines):
    result = _search(monkeypatch, _Opener([], engines))
    assert result == {"status": "empty", "results": [], "count": 0}


def test_unresponsive_engine_names_are_bounded():
    raw = [[f"engine{i}", "suspended"] for i in range(15)]
    out = mcp_server._engine_names(raw)
    assert out == [f"engine{i}" for i in range(10)]


@pytest.mark.parametrize("silent, offline", [(["google cse", "qwant", "wikipedia"], True), (["google cse", "qwant"], False)])
def test_a_computer_without_internet_is_told_as_such(monkeypatch, silent, offline):
    opener = _Opener([])
    monkeypatch.setattr(web_search_tool, "execute_web_search", lambda *_a, **_k: {"results": [], "unresponsive_engines": silent})
    result = _search(monkeypatch, opener)
    assert result["status"] == "unavailable"
    assert ("offline" in result["reason"]) is offline
