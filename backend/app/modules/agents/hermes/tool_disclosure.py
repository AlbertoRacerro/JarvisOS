"""Progressive tool disclosure (tree and search variants) for Hermes turns (Spec 436)."""

from __future__ import annotations

import os
from typing import Any

ENV_TOOL_DISCLOSURE_MODE = "JARVIS_TOOL_DISCLOSURE_MODE"
VALID_DISCLOSURE_MODES = frozenset({"off", "tree", "search"})

CORE_ALWAYS_LOADED_TOOLS: frozenset[str] = frozenset({
    "jarvis_python",
    "jarvis_retrieval_query",
    "jarvis_knowledge_read",
    "jarvis_web_search",
    "jarvis_tool_discover",
    "jarvis_formulas",
})

_ALIAS_TO_CANONICAL: dict[str, str] = {
    "paper_search": "jarvis_paper_search",
    "patent_read": "jarvis_patent_read",
    "browser_page_read": "jarvis_browser_page_read",
    "paper_pdf_read": "jarvis_paper_pdf_read",
    "turn_plan": "jarvis_turn_plan",
}

TOOL_AREAS: dict[str, dict[str, Any]] = {
    "physics_calc": {
        "description": "Engineering bench evaluators, physics calculation runs, and deterministic TRIZ contradiction/cross-domain prompts.",
        "tools": ("jarvis_bench_read", "jarvis_bench_run", "jarvis_triz"),
    },
    "cad_fem": {
        "description": "BLUECAD geometry inspection, FreeCAD named-parameter spreadsheets, CAD/FEM candidate actions, generic CFD flow/heat setup and runs, and static FEM through FreeCAD.",
        "tools": (
            "jarvis_bluecad_read",
            "jarvis_bluecad_act",
            "jarvis_freecad_params_read",
            "jarvis_freecad_params_act",
            "jarvis_cad_draft_read",
            "jarvis_cad_draft",
            "jarvis_generic_cfd_read",
            "jarvis_design_datasheet_read",
            "jarvis_generic_cfd_act",
            "jarvis_structural_screening_read",
            "jarvis_freecad_fem_read",
            "jarvis_freecad_fem_act",
        ),
    },
    "process": {
        "description": "Process flowsheet drafts, unit operations, and Studio drafts.",
        "tools": (
            "jarvis_process_read",
            "jarvis_process_act",
            "jarvis_studio_read",
            "jarvis_studio_act",
            "jarvis_environment_fetch",
        ),
    },
    "costs_versions": {
        "description": "Design KPI preferences, versions, economics, and bounded decision advice.",
        "tools": (
            "jarvis_versions_read",
            "jarvis_versions_act",
            "jarvis_economics_read",
            "jarvis_economics_act",
            "jarvis_materials_read",
            "jarvis_materials_act",
            "jarvis_decide",
        ),
    },
    "literature_web": {
        "description": "Scientific papers, PDFs, patents, and public web page reading.",
        "tools": ("jarvis_paper_search", "jarvis_paper_pdf_read", "jarvis_patent_read", "jarvis_browser_page_read"),
    },
    "project_memory": {
        "description": "Context preview, turn plans, living Git memory, past-chat search, roadmap/reminders/decisions, blocker coverage, and expert consults.",
        "tools": (
            "jarvis_context_preview",
            "jarvis_turn_plan",
            "jarvis_memory_read",
            "jarvis_memory_act",
            "jarvis_records_read",
            "jarvis_records_act",
            "jarvis_blocker_coverage_act",
            "jarvis_consult",
            "jarvis_consult_read",
            "jarvis_frontier_ask",
            "jarvis_take_back",
        ),
    },
    "code_dev": {
        "description": "Repository & local PC file reading/editing, local bash shell (git, systemd, journalctl, pytest, scripts), JarvisOS runtime/dev inspection, and editable supervisor queue.",
        "tools": ("jarvis_dev_read", "jarvis_repo_read", "jarvis_file_edit", "jarvis_shell", "jarvis_queue_read", "jarvis_queue_act"),
    },
}

_TOOL_TO_AREA: dict[str, str] = {
    tool_name: area_id
    for area_id, spec in TOOL_AREAS.items()
    for tool_name in spec["tools"]
}


def base_tool_name(name: str) -> str:
    """Normalize a tool name by stripping the MCP prefix and known short aliases."""
    stripped = name.removeprefix("mcp__jarvis__")
    return _ALIAS_TO_CANONICAL.get(stripped, stripped)


def _tool_name(tool: dict[str, Any]) -> str:
    fn = tool.get("function")
    if isinstance(fn, dict) and isinstance(fn.get("name"), str):
        return fn["name"]
    if isinstance(tool.get("name"), str):
        return tool["name"]
    return ""


def _tool_description(tool: dict[str, Any]) -> str:
    fn = tool.get("function")
    if isinstance(fn, dict) and isinstance(fn.get("description"), str):
        return fn["description"]
    if isinstance(tool.get("description"), str):
        return tool["description"]
    return ""


def _tool_parameters(tool: dict[str, Any]) -> dict[str, Any]:
    fn = tool.get("function")
    if isinstance(fn, dict):
        params = fn.get("parameters") or fn.get("inputSchema")
        if isinstance(params, dict):
            return params
    params = tool.get("parameters") or tool.get("inputSchema")
    return params if isinstance(params, dict) else {}


def _compact_param_summary(parameters: dict[str, Any]) -> dict[str, Any]:
    properties = parameters.get("properties")
    if not isinstance(properties, dict):
        return {}
    summary: dict[str, str] = {}
    for prop_name, schema in properties.items():
        if isinstance(schema, dict):
            enum_values = schema.get("enum")
            if isinstance(enum_values, list) and enum_values:
                summary[prop_name] = "|".join(str(v) for v in enum_values)
            else:
                summary[prop_name] = str(schema.get("type", "object"))
        else:
            summary[prop_name] = "object"
    required = parameters.get("required")
    out: dict[str, Any] = {"properties": summary}
    if isinstance(required, list) and required:
        out["required"] = list(required)
    return out


def disclosure_mode() -> str:
    """Read JARVIS_TOOL_DISCLOSURE_MODE ('off' default; valid: 'off', 'tree', 'search')."""
    raw = os.environ.get(ENV_TOOL_DISCLOSURE_MODE, "off").strip().lower()
    return raw if raw in VALID_DISCLOSURE_MODES else "off"


def filter_turn_tools(
    tools: list[dict[str, Any]],
    unlocked_names: set[str],
    mode: str,
) -> list[dict[str, Any]]:
    """Return tools visible on the current step; 'off' returns tools unchanged."""
    if mode not in {"tree", "search"}:
        return tools
    normalized_unlocked = {base_tool_name(name) for name in unlocked_names}
    visible: list[dict[str, Any]] = []
    for tool in tools:
        base = base_tool_name(_tool_name(tool))
        if base in CORE_ALWAYS_LOADED_TOOLS or base in normalized_unlocked:
            visible.append(tool)
    return visible


def _locked_deferred_tools(
    tools: list[dict[str, Any]],
    unlocked_names: set[str],
) -> list[tuple[dict[str, Any], str, str]]:
    """Return (tool, raw_name, base_name) for admitted tools that are still deferred and locked."""
    normalized_unlocked = {base_tool_name(name) for name in unlocked_names}
    locked: list[tuple[dict[str, Any], str, str]] = []
    for tool in tools:
        raw_name = _tool_name(tool)
        if not raw_name:
            continue
        base = base_tool_name(raw_name)
        if base in CORE_ALWAYS_LOADED_TOOLS or base in normalized_unlocked:
            continue
        locked.append((tool, raw_name, base))
    return locked


def disclosure_index_prompt(
    tools: list[dict[str, Any]],
    unlocked_names: set[str],
    mode: str,
) -> str:
    """Return a compact index block for locked admitted tools, or '' when none/off."""
    if mode not in {"tree", "search"}:
        return ""
    locked = _locked_deferred_tools(tools, unlocked_names)
    if not locked:
        return ""
    if mode == "tree":
        counts: dict[str, int] = {}
        other_count = 0
        for _tool, _raw, base in locked:
            area_id = _TOOL_TO_AREA.get(base)
            if area_id is not None:
                counts[area_id] = counts.get(area_id, 0) + 1
            else:
                other_count += 1
        lines = [
            "\nAdditional tool areas available via jarvis_tool_discover(area=\"...\"):",
        ]
        for area_id, spec in TOOL_AREAS.items():
            count = counts.get(area_id, 0)
            if count > 0:
                unit = "tool" if count == 1 else "tools"
                lines.append(f"- {area_id}: {spec['description']} ({count} {unit})")
        if other_count > 0:
            lines.append(f"- other: Additional admitted tools ({other_count}).")
        return "\n".join(lines)

    # mode == "search"
    names = [base for _tool, _raw, base in locked]
    return (
        "\nAdditional deferred tools available via jarvis_tool_discover(query=\"...\") "
        "or jarvis_tool_discover(select=[...]): "
        + ", ".join(names)
    )


def discover_tools(
    admitted_tools: list[dict[str, Any]],
    *,
    area: str | None = None,
    query: str | None = None,
    select: list[str] | None = None,
) -> tuple[dict[str, Any], set[str]]:
    """Match tools strictly within admitted_tools and return (payload, newly_unlocked_base_names)."""
    area_clean = area.strip() if isinstance(area, str) and area.strip() else None
    query_clean = query.strip().lower() if isinstance(query, str) and query.strip() else None
    select_bases = (
        {base_tool_name(item.strip()) for item in select if isinstance(item, str) and item.strip()}
        if isinstance(select, list) and select
        else set()
    )

    admitted_areas: set[str] = set()
    matched: list[dict[str, Any]] = []
    unlocked: set[str] = set()

    for tool in admitted_tools:
        raw_name = _tool_name(tool)
        if not raw_name:
            continue
        base = base_tool_name(raw_name)
        if base in CORE_ALWAYS_LOADED_TOOLS:
            continue
        tool_area = _TOOL_TO_AREA.get(base, "other")
        if tool_area in TOOL_AREAS:
            admitted_areas.add(tool_area)

        is_match = False
        if area_clean is not None and tool_area == area_clean:
            is_match = True
        if select_bases and base in select_bases:
            is_match = True
        if query_clean is not None:
            desc = _tool_description(tool).lower()
            if (
                query_clean in base.lower()
                or query_clean in raw_name.lower()
                or query_clean in tool_area.lower()
                or query_clean in desc
            ):
                is_match = True

        if is_match:
            desc_line = _tool_description(tool).split(".", 1)[0].strip()
            matched.append({
                "name": base,
                "area": tool_area,
                "description": desc_line,
                "parameters": _compact_param_summary(_tool_parameters(tool)),
            })
            unlocked.add(base)

    payload: dict[str, Any] = {
        "tools": matched,
        "unlocked": sorted(unlocked),
    }
    if not matched:
        payload["available_areas"] = [
            area_id for area_id in TOOL_AREAS if area_id in admitted_areas
        ]
    return payload, unlocked
