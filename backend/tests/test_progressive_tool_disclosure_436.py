"""Offline tests for Spec 436 — Progressive tool disclosure (tree and search variants)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from typing import Any

import pytest

from app.modules.agents.hermes import broker_mcp, worker_shim
from app.modules.agents.hermes import supervisor as sup_mod
from app.modules.agents.hermes.supervisor import HermesSupervisor, worker_environment
from app.modules.agents.hermes.tool_disclosure import (
    CORE_ALWAYS_LOADED_TOOLS,
    TOOL_AREAS,
    disclosure_index_prompt,
    disclosure_mode,
    discover_tools,
    filter_turn_tools,
)
from app.modules.ai.agent_contracts import AgentSessionRef
from app.modules.ai.contracts import AIResponse, AIUsage, AIUsageSource
from app.modules.ai.execution import AiTaskOutcome

SESSION = AgentSessionRef(
    jarvis_thread_id="thread-436",
    hermes_session_id="hermes-436",
    profile_id="isaac",
    workspace_id="ws-436",
    generation=1,
    upstream_revision="rev-436",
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


def _openai_tools(names: list[str]) -> list[dict[str, Any]]:
    wanted = set(names)
    return [
        {
            "type": "function",
            "function": {
                "name": "mcp__jarvis__" + tool["name"],
                "description": tool["description"],
                "parameters": tool["inputSchema"],
            },
        }
        for tool in broker_mcp._TOOLS
        if tool["name"] in wanted or ("mcp__jarvis__" + tool["name"]) in wanted
    ]


def _make_relay_frame(frame_id: str, tools: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": frame_id,
        "session_ref": SESSION.model_dump(mode="json"),
        "messages": [
            {"role": "system", "content": "You are a helpful engineering assistant."},
            {"role": "user", "content": "Inspect the process flowsheet and calculate efficiency."},
        ],
        "tools": tools,
        "allowed_tools": [t["function"]["name"] for t in tools],
    }


def _fake_runner(captured: list[dict[str, Any]]) -> Any:
    def runner(**kwargs: Any) -> AiTaskOutcome:
        captured.append({
            "prompt": kwargs["user_prompt"],
            "structured_output_schema": kwargs.get("structured_output_schema"),
        })
        return AiTaskOutcome(
            flow_id="flow-436",
            response=AIResponse(
                content="Done.",
                model_name="fake-local",
                provider_name="fake",
                route_class="local:llamacpp",
                usage=AIUsage(input_tokens=100, output_tokens=10, usage_source=AIUsageSource.estimated),
            ),
        )
    return runner


def test_disclosure_mode_env_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVIS_TOOL_DISCLOSURE_MODE", raising=False)
    assert disclosure_mode() == "off"

    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "tree")
    assert disclosure_mode() == "tree"

    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "SEARCH")
    assert disclosure_mode() == "search"

    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "invalid_mode")
    assert disclosure_mode() == "off"


def test_catalog_covers_all_broker_tools() -> None:
    assert CORE_ALWAYS_LOADED_TOOLS == frozenset({
        "jarvis_python",
        "jarvis_formulas",
        "jarvis_retrieval_query",
        "jarvis_knowledge_read",
        "jarvis_web_search",
        "jarvis_tool_discover",
    })
    assert set(TOOL_AREAS) == {
        "physics_calc",
        "cad_fem",
        "process",
        "costs_versions",
        "literature_web",
        "project_memory",
        "code_dev",
    }
    area_tools = {name for spec in TOOL_AREAS.values() for name in spec["tools"]}
    broker_names = {t["name"] for t in broker_mcp._TOOLS}
    assert broker_names <= (CORE_ALWAYS_LOADED_TOOLS | area_tools)


def test_mode_off_leaves_tools_and_prompts_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "off")
    admitted = _openai_tools([
        "jarvis_python",
        "jarvis_retrieval_query",
        "jarvis_knowledge_read",
        "jarvis_web_search",
        "jarvis_process_read",
        "jarvis_process_act",
        "jarvis_decide",
    ])
    assert filter_turn_tools(admitted, set(), "off") is admitted
    assert disclosure_index_prompt(admitted, set(), "off") == ""

    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))
    captured: list[dict[str, Any]] = []
    supervisor = HermesSupervisor("unused", runner=_fake_runner(captured))
    supervisor.session = SESSION
    supervisor._send = lambda _frame: None

    supervisor._handle_relay(_make_relay_frame("relay-off", admitted))
    assert len(captured) == 1
    prompt_json = json.loads(captured[0]["prompt"].split(sup_mod.RELAY_TOOL_PROTOCOL, 1)[0])
    prompted_names = [t["name"] for t in prompt_json["tools"]]
    assert prompted_names == [t["function"]["name"] for t in admitted]
    assert "jarvis_tool_discover" not in captured[0]["prompt"]


def test_tree_mode_hides_deferred_on_step1_and_unlocks_area_on_step2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))

    admitted = _openai_tools([
        "jarvis_python",
        "jarvis_retrieval_query",
        "jarvis_knowledge_read",
        "jarvis_web_search",
        "jarvis_process_read",
        "jarvis_process_act",
        "jarvis_studio_read",
        "jarvis_decide",
        "jarvis_bench_read",
    ])

    # Baseline off-mode prompt length
    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "off")
    off_captured: list[dict[str, Any]] = []
    sup_off = HermesSupervisor("unused", runner=_fake_runner(off_captured))
    sup_off.session = SESSION
    sup_off._send = lambda _frame: None
    sup_off._handle_relay(_make_relay_frame("relay-off", admitted))
    off_prompt_len = len(off_captured[0]["prompt"])

    # Tree mode step 1
    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "tree")
    tree_captured: list[dict[str, Any]] = []
    sup_tree = HermesSupervisor("unused", runner=_fake_runner(tree_captured))
    sup_tree.session = SESSION
    sent_frames: list[dict[str, Any]] = []
    sup_tree._send = lambda frame: sent_frames.append(frame)

    sup_tree._handle_relay(_make_relay_frame("relay-tree-1", admitted))
    step1_prompt = tree_captured[0]["prompt"]
    assert len(step1_prompt) < off_prompt_len

    step1_json = json.loads(step1_prompt.split(sup_mod.RELAY_TOOL_PROTOCOL, 1)[0])
    step1_tool_names = [t["name"] for t in step1_json["tools"]]
    assert "mcp__jarvis__jarvis_python" in step1_tool_names
    assert "mcp__jarvis__jarvis_tool_discover" in step1_tool_names
    assert "mcp__jarvis__jarvis_process_read" not in step1_tool_names
    assert "mcp__jarvis__jarvis_decide" not in step1_tool_names
    assert "process:" in step1_prompt
    assert "(3 tools)" in step1_prompt
    assert "costs_versions:" in step1_prompt
    assert "physics_calc:" in step1_prompt

    # Step 1 structured output grammar only allows core + jarvis_tool_discover
    branches_step1 = tree_captured[0]["structured_output_schema"]["oneOf"][1]["properties"]["tool_calls"]["items"]["anyOf"]
    grammar_names_step1 = {b["properties"]["name"]["const"] for b in branches_step1}
    assert "mcp__jarvis__jarvis_tool_discover" in grammar_names_step1
    assert "mcp__jarvis__jarvis_process_read" not in grammar_names_step1

    # Model calls jarvis_tool_discover(area="process")
    sup_tree._handle_tool({
        "id": "call-discover-1",
        "session_ref": SESSION.model_dump(mode="json"),
        "arguments": {
            "tool_name": "jarvis_tool_discover",
            "area": "process",
        },
    })
    tool_result_frame = sent_frames[-1]
    assert tool_result_frame["type"] == "tool_result"
    discover_res = tool_result_frame["tool_result"]["result"]
    # Only the 3 admitted process tools are unlocked (jarvis_studio_act was NOT admitted!)
    assert set(discover_res["unlocked"]) == {"jarvis_process_read", "jarvis_process_act", "jarvis_studio_read"}
    assert "jarvis_studio_act" not in discover_res["unlocked"]

    # Step 2: unlocked tools now appear in prompt and grammar
    sup_tree._handle_relay(_make_relay_frame("relay-tree-2", admitted))
    step2_prompt = tree_captured[1]["prompt"]
    step2_json = json.loads(step2_prompt.split(sup_mod.RELAY_TOOL_PROTOCOL, 1)[0])
    step2_tool_names = [t["name"] for t in step2_json["tools"]]
    assert "mcp__jarvis__jarvis_process_read" in step2_tool_names
    assert "mcp__jarvis__jarvis_process_act" in step2_tool_names
    assert "mcp__jarvis__jarvis_studio_read" in step2_tool_names
    assert "mcp__jarvis__jarvis_studio_act" not in step2_tool_names
    assert "mcp__jarvis__jarvis_decide" not in step2_tool_names


def test_search_mode_lists_names_only_and_unlocks_via_query_and_select(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _memory_db()
    monkeypatch.setattr(sup_mod, "open_sqlite_connection", lambda: _existing_conn(conn))
    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "search")

    admitted = _openai_tools([
        "jarvis_python",
        "jarvis_retrieval_query",
        "jarvis_knowledge_read",
        "jarvis_web_search",
        "jarvis_bench_read",
        "jarvis_decide",
        "jarvis_repo_read",
    ])

    captured: list[dict[str, Any]] = []
    sup = HermesSupervisor("unused", runner=_fake_runner(captured))
    sup.session = SESSION
    sent_frames: list[dict[str, Any]] = []
    sup._send = lambda frame: sent_frames.append(frame)

    # Step 1: deferred tools listed by name only in protocol suffix, not in tools list
    sup._handle_relay(_make_relay_frame("relay-search-1", admitted))
    step1_prompt = captured[0]["prompt"]
    step1_json = json.loads(step1_prompt.split(sup_mod.RELAY_TOOL_PROTOCOL, 1)[0])
    step1_tool_names = [t["name"] for t in step1_json["tools"]]
    assert "mcp__jarvis__jarvis_bench_read" not in step1_tool_names
    assert "jarvis_decide, jarvis_repo_read, jarvis_bench_read" in step1_prompt

    # Unlock via query
    sup._handle_tool({
        "id": "call-discover-q",
        "session_ref": SESSION.model_dump(mode="json"),
        "arguments": {"tool_name": "jarvis_tool_discover", "query": "bench"},
    })
    assert sent_frames[-1]["tool_result"]["result"]["unlocked"] == ["jarvis_bench_read"]

    # Unlock via select
    sup._handle_tool({
        "id": "call-discover-s",
        "session_ref": SESSION.model_dump(mode="json"),
        "arguments": {"tool_name": "jarvis_tool_discover", "select": ["jarvis_repo_read"]},
    })
    assert sent_frames[-1]["tool_result"]["result"]["unlocked"] == ["jarvis_repo_read"]

    # Step 2: both unlocked tools appear in tools; jarvis_decide remains locked
    sup._handle_relay(_make_relay_frame("relay-search-2", admitted))
    step2_json = json.loads(captured[1]["prompt"].split(sup_mod.RELAY_TOOL_PROTOCOL, 1)[0])
    step2_tool_names = [t["name"] for t in step2_json["tools"]]
    assert "mcp__jarvis__jarvis_bench_read" in step2_tool_names
    assert "mcp__jarvis__jarvis_repo_read" in step2_tool_names
    assert "mcp__jarvis__jarvis_decide" not in step2_tool_names


def test_discover_never_unlocks_unadmitted_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    admitted = _openai_tools(["jarvis_python", "jarvis_bench_read"])
    payload, unlocked = discover_tools(
        admitted,
        area="physics_calc",
        query="bench_run",
        select=["jarvis_bench_run", "jarvis_process_act", "jarvis_dev_read"],
    )
    assert unlocked == {"jarvis_bench_read"}
    assert payload["unlocked"] == ["jarvis_bench_read"]

    # Requesting an unadmitted tool alone yields empty match + available_areas
    payload2, unlocked2 = discover_tools(admitted, select=["jarvis_bench_run"])
    assert unlocked2 == set()
    assert payload2["tools"] == []
    assert payload2["available_areas"] == ["physics_calc"]


def test_broker_mcp_respects_disclosure_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("JARVIS_TOOL_DISCLOSURE_MODE", raising=False)
    off_list = broker_mcp._reply({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert off_list is not None
    assert "jarvis_tool_discover" not in {t["name"] for t in off_list["result"]["tools"]}

    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "tree")
    tree_list = broker_mcp._reply({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert tree_list is not None
    assert "jarvis_tool_discover" in {t["name"] for t in tree_list["result"]["tools"]}


def test_worker_environment_forwards_disclosure_mode_only_when_active(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    home = tmp_path / "hermes-home"
    backend_root = tmp_path / "backend"

    monkeypatch.delenv("JARVIS_TOOL_DISCLOSURE_MODE", raising=False)
    assert "JARVIS_TOOL_DISCLOSURE_MODE" not in worker_environment(home, backend_root)

    for disabled in ("off", "OFF", "invalid_mode"):
        monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", disabled)
        assert "JARVIS_TOOL_DISCLOSURE_MODE" not in worker_environment(home, backend_root)

    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "tree")
    assert worker_environment(home, backend_root)["JARVIS_TOOL_DISCLOSURE_MODE"] == "tree"

    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "SEARCH")
    assert worker_environment(home, backend_root)["JARVIS_TOOL_DISCLOSURE_MODE"] == "search"


def test_pinned_config_forwards_disclosure_mode_only_when_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JARVIS_TOOL_DISCLOSURE_MODE", raising=False)
    assert "JARVIS_TOOL_DISCLOSURE_MODE" not in worker_shim.pinned_config("http://127.0.0.1:1", "tok")["mcp_servers"]["jarvis"]["env"]

    for disabled in ("off", "invalid_mode"):
        monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", disabled)
        mcp_env = worker_shim.pinned_config("http://127.0.0.1:1", "tok")["mcp_servers"]["jarvis"]["env"]
        assert "JARVIS_TOOL_DISCLOSURE_MODE" not in mcp_env

    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "tree")
    mcp_env_tree = worker_shim.pinned_config("http://127.0.0.1:1", "tok")["mcp_servers"]["jarvis"]["env"]
    assert mcp_env_tree["JARVIS_TOOL_DISCLOSURE_MODE"] == "tree"

    monkeypatch.setenv("JARVIS_TOOL_DISCLOSURE_MODE", "SEARCH")
    mcp_env_search = worker_shim.pinned_config("http://127.0.0.1:1", "tok")["mcp_servers"]["jarvis"]["env"]
    assert mcp_env_search["JARVIS_TOOL_DISCLOSURE_MODE"] == "search"


def test_completion_message_promotes_jarvis_tool_discover() -> None:
    tools = _openai_tools(["jarvis_python"]) + [
        {"type": "function", "function": {
            "name": "mcp__jarvis__jarvis_tool_discover",
            "description": broker_mcp._TOOL_DISCOVER_TOOL["description"],
            "parameters": broker_mcp._TOOL_DISCOVER_TOOL["inputSchema"],
        }},
    ]
    for call_name in ("jarvis_tool_discover", "mcp__jarvis__jarvis_tool_discover"):
        proposal = json.dumps({"tool_calls": [{"name": call_name, "arguments": {"area": "process"}}]})
        promoted = worker_shim.completion_message(proposal, tools)
        assert promoted["content"] is None
        assert promoted["tool_calls"][0]["function"]["name"] == "mcp__jarvis__jarvis_tool_discover"
        assert json.loads(promoted["tool_calls"][0]["function"]["arguments"]) == {"area": "process"}

    # Without jarvis_tool_discover in tools, promotion refuses it and leaves raw content.
    rejected_proposal = json.dumps({"tool_calls": [{"name": "jarvis_tool_discover", "arguments": {"area": "process"}}]})
    rejected = worker_shim.completion_message(rejected_proposal, _openai_tools(["jarvis_python"]))
    assert rejected == {"role": "assistant", "content": rejected_proposal}
