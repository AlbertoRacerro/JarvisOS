"""Offline acceptance tests for Spec 434 — Per-view constrained tool-call schema for local Hermes."""
from __future__ import annotations

from typing import Any

from app.modules.agents.hermes.broker_mcp import _KNOWLEDGE_READ_TOOL, _TOOLS
from app.modules.agents.hermes.knowledge_read_tool import (
    _ALLOWED_VIEWS_ORDER,
    _VIEW_ALLOWED_KEYS,
    _VIEW_REQUIRED_KEYS,
    knowledge_read_view_branches,
)
from app.modules.agents.hermes.supervisor import (
    compact_tool_schemas,
    infer_envelope,
    scope_frame_knowledge_views,
    tool_response_schema,
)
from app.modules.ai.thread_service import _turn_tools


def _matches_schema(instance: Any, schema: dict[str, Any]) -> bool:
    """Validate an instance against the subset of JSON Schema draft-7 used by tool_response_schema."""
    if "const" in schema and instance != schema["const"]:
        return False
    if "enum" in schema and instance not in schema["enum"]:
        return False

    expected_type = schema.get("type")
    if expected_type == "object":
        if not isinstance(instance, dict):
            return False
        for req in schema.get("required", ()):
            if req not in instance:
                return False
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            if set(instance.keys()) - set(props.keys()):
                return False
        for key, val in instance.items():
            if key in props and not _matches_schema(val, props[key]):
                return False
    elif expected_type == "array":
        if not isinstance(instance, list):
            return False
        if "minItems" in schema and len(instance) < schema["minItems"]:
            return False
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            return False
        item_schema = schema.get("items")
        if isinstance(item_schema, dict) and not all(_matches_schema(item, item_schema) for item in instance):
            return False
    elif expected_type == "string":
        if not isinstance(instance, str):
            return False
        if "minLength" in schema and len(instance) < schema["minLength"]:
            return False
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            return False
    elif expected_type == "integer":
        if isinstance(instance, bool) or not isinstance(instance, int):
            return False
        if "minimum" in schema and instance < schema["minimum"]:
            return False
        if "maximum" in schema and instance > schema["maximum"]:
            return False
    elif expected_type == "number":
        if isinstance(instance, bool) or not isinstance(instance, (int, float)):
            return False
        if "minimum" in schema and instance < schema["minimum"]:
            return False
        if "exclusiveMinimum" in schema and instance <= schema["exclusiveMinimum"]:
            return False
        if "maximum" in schema and instance > schema["maximum"]:
            return False

    if "oneOf" in schema:
        if sum(1 for sub in schema["oneOf"] if _matches_schema(instance, sub)) != 1:
            return False
    if "anyOf" in schema:
        if not any(_matches_schema(instance, sub) for sub in schema["anyOf"]):
            return False
    return True


def _knowledge_tool(name: str = "jarvis_knowledge_read") -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": _KNOWLEDGE_READ_TOOL["description"],
            "parameters": _KNOWLEDGE_READ_TOOL["inputSchema"],
        },
    }


def _sample_value(key: str) -> Any:
    samples: dict[str, Any] = {
        "grant_id": "grant-1",
        "workspace_id": "default",
        "solver_kind": "cfd",
        "physics_key": "steady_rans",
        "target_size": 1000.0,
        "version_id": "ver-1",
        "draft_id": "draft-1",
        "job_id": "job-1",
        "max_points": 24,
        "node_ref": "component:hx-1",
        "base_version_id": "ver-1",
        "target_version_id": "ver-2",
        "version_ids": ["ver-1", "ver-2"],
        "primary_kpi": "simulation_results::productivity::rate",
        "sense": "maximize",
        "reference_unit": "g/L/d",
        "objectives": [{"kpi": "cost", "sense": "minimize", "weight": 1.0}],
        "reference_version_id": "ver-1",
        "candidate_version_id": "ver-2",
        "tolerance": 0.1,
        "limit": 5,
        "status": "accepted",
        "state": "accepted",
        "record_type": "note",
        "source_id": "src-1",
        "calculator_id": "calc-1",
        "query": "baseline=p1;candidate=p2",
    }
    return samples[key]


def test_knowledge_read_view_branches_structure_matches_allowed_and_required_keys() -> None:
    branches = knowledge_read_view_branches(_KNOWLEDGE_READ_TOOL["inputSchema"])
    assert [branch["properties"]["view"]["const"] for branch in branches] == list(_ALLOWED_VIEWS_ORDER)

    for branch in branches:
        view_name = branch["properties"]["view"]["const"]
        assert branch["type"] == "object"
        assert branch["additionalProperties"] is False
        assert set(branch["properties"].keys()) == {"grant_id"} | _VIEW_ALLOWED_KEYS[view_name]
        expected_required = ["grant_id", "view", *_VIEW_REQUIRED_KEYS[view_name]]
        assert branch["required"] == expected_required


def test_tool_response_schema_accepts_minimal_and_full_valid_calls_for_every_view() -> None:
    for tool_name in ("jarvis_knowledge_read", "mcp__jarvis__jarvis_knowledge_read"):
        schema = tool_response_schema([_knowledge_tool(tool_name)])
        for view_name, allowed_keys in _VIEW_ALLOWED_KEYS.items():
            minimal_args: dict[str, Any] = {"grant_id": "grant-1", "view": view_name}
            for req_key in _VIEW_REQUIRED_KEYS[view_name]:
                minimal_args[req_key] = _sample_value(req_key)
            minimal_payload = {"tool_calls": [{"name": tool_name, "arguments": minimal_args}]}
            assert _matches_schema(minimal_payload, schema), f"Minimal call rejected for {tool_name}:{view_name}"

            full_args = dict(minimal_args)
            for key in allowed_keys:
                if key != "view":
                    full_args[key] = _sample_value(key)
            full_payload = {"tool_calls": [{"name": tool_name, "arguments": full_args}]}
            assert _matches_schema(full_payload, schema), f"Full call rejected for {tool_name}:{view_name}"


def test_tool_response_schema_rejects_invalid_view_and_argument_combinations() -> None:
    schema = tool_response_schema([_knowledge_tool("mcp__jarvis__jarvis_knowledge_read")])
    invalid_arguments: list[dict[str, Any]] = [
        {"grant_id": "g1", "view": "limiting_factors", "draft_id": "d1", "job_id": "j1", "solver_kind": "cfd"},
        {"grant_id": "g1", "view": "economics_summary", "draft_id": "d1"},
        {"grant_id": "g1", "view": "version_diff", "target_version_id": "v2"},
        {"grant_id": "g1", "view": "version_diff", "base_version_id": "v1"},
        {"grant_id": "g1", "view": "version_similarity", "reference_version_id": "v1"},
        {"grant_id": "g1", "view": "version_similarity", "candidate_version_id": "v2"},
        {"grant_id": "g1", "view": "change_impact"},
        {"grant_id": "g1", "view": "upstream_levers"},
        {"grant_id": "g1", "view": "fmea_checklist", "version_id": "v1"},
        {"grant_id": "g1", "view": "fmea_checklist", "node_ref": "component:c1"},
        {"grant_id": "g1", "view": "regulation_impact"},
        {"grant_id": "g1", "view": "limiting_factors", "draft_id": "d1"},
        {"grant_id": "g1", "view": "limiting_factors", "job_id": "j1"},
        {"grant_id": "g1", "view": "flowsheet_profiles", "draft_id": "d1"},
        {"grant_id": "g1", "view": "balance_closure", "job_id": "j1"},
        {"grant_id": "g1", "view": "runtime_estimate"},
        {"grant_id": "g1", "view": "nonexistent_view"},
        {"view": "table_counts"},
        {"grant_id": "g1", "view": "table_counts", "unknown_extra_key": "x"},
    ]
    for bad_args in invalid_arguments:
        payload = {"tool_calls": [{"name": "mcp__jarvis__jarvis_knowledge_read", "arguments": bad_args}]}
        assert not _matches_schema(payload, schema), f"Expected schema rejection for {bad_args}"


def test_scoped_views_and_other_tools_preserve_prompt_and_enforce_scope() -> None:
    question = "What is the result?"
    process_names = _turn_tools("process", question)
    broker_tools = [
        {
            "type": "function",
            "function": {
                "name": "mcp__jarvis__" + tool["name"],
                "description": tool["description"],
                "parameters": tool["inputSchema"],
            },
        }
        for tool in _TOOLS
        if "mcp__jarvis__" + tool["name"] in process_names
    ]
    scoped = scope_frame_knowledge_views(
        {"tools": broker_tools, "allowed_tools": process_names},
        question=question,
    )
    compacted = compact_tool_schemas(scoped["tools"])
    schema = tool_response_schema(compacted)

    admitted = schema["oneOf"][1]["properties"]["tool_calls"]["items"]["anyOf"]
    kr_views = [
        entry["properties"]["arguments"]["properties"]["view"]["const"]
        for entry in admitted
        if entry["properties"]["name"]["const"] == "mcp__jarvis__jarvis_knowledge_read"
    ]
    assert "flowsheet_profiles" in kr_views
    assert "version_pareto" not in kr_views
    assert _matches_schema(
        {"tool_calls": [{"name": "mcp__jarvis__jarvis_knowledge_read",
                         "arguments": {"grant_id": "g1", "view": "flowsheet_profiles", "draft_id": "d1", "job_id": "j1"}}]},
        schema,
    )
    assert not _matches_schema(
        {"tool_calls": [{"name": "mcp__jarvis__jarvis_knowledge_read",
                         "arguments": {"grant_id": "g1", "view": "version_pareto"}}]},
        schema,
    )

    frame = {
        "id": "relay-434",
        "session_ref": {
            "jarvis_thread_id": "thread-434",
            "hermes_session_id": "session-434",
            "profile_id": "isaac",
            "workspace_id": "default",
            "generation": 1,
            "upstream_revision": "test",
        },
        "messages": [{"role": "user", "content": question}],
        "tools": compacted,
        "allowed_tools": process_names,
    }
    envelope = infer_envelope(frame, route_class="local:llamacpp")
    assert '"const"' not in envelope.prompt
