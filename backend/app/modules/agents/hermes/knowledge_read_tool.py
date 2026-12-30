"""Strictly read-only JarvisOS Second Brain, literature, calculation, and database view tool."""
from __future__ import annotations

import copy
import json
import math
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from app.core import packs
from app.core.database import open_sqlite_connection
from app.modules.agents.hermes.ip_boundary import (
    CLOUD_IP_MODE_NO_CLOUD,
    CLOUD_IP_MODE_SANITIZED,
    check_sensitivity_floor,
    is_local_route,
    log_cloud_boundary_event,
    resolve_cloud_ip_mode,
    sanitize_record,
    sanitize_text,
)
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.coding import simulation_reports
from app.modules.consult.heuristics import search_heuristics
from app.modules.economics.service import get_workspace_economics_response
from app.modules.engineering import bench_cards
from app.modules.engineering.elasticity_sweep import (
    ElasticitySweepRequest,
    list_sweepable_cards,
    run_elasticity_sweep,
)
from app.modules.engineering.fmea_regulations import component_fmea_and_regulations, regulation_impact
from app.modules.engineering.runtime_estimator import SUPPORTED_SOLVER_KINDS, estimate_runtime
from app.modules.environment import profiles as env_profiles
from app.modules.environment import site_compare as env_site_compare
from app.modules.flowsheet.freshness import (
    FreshnessError,
    find_upstream_levers_from_connection,
    preview_change_impact_from_connection,
)
from app.modules.flowsheet.service import FlowsheetError
from app.modules.process_stack import (
    balance_closure,
    draft,
    dynamic_jobs,
    limiting_factors,
    quick_bounds,
    segment_profiles,
)
from app.modules.project_knowledge import blocker_coverage as pk_blocker_coverage
from app.modules.project_knowledge import design_map as pk_design_map
from app.modules.project_knowledge.service import ProjectKnowledgeError
from app.modules.workspaces import kpi_preferences
from app.modules.workspaces.evidence_distance import evidence_distance_for_version
from app.modules.workspaces.version_diff import diff_design_versions
from app.modules.workspaces.version_pareto import ParetoRequest, pareto_for_project
from app.modules.workspaces.version_primary_kpi import PrimaryKpiRequest, primary_kpi_for_project
from app.modules.workspaces.version_robustness import RobustnessRequest, robustness_for_project
from app.modules.workspaces.version_similarity import SimilarityRequest, compare_versions

_ALLOWED_VIEWS_ORDER: tuple[str, ...] = (
    "workspaces",
    "memory_records",
    "literature_sources",
    "literature_entries",
    "project_revisions",
    "design_map",
    "blocker_coverage",
    "calc_runs",
    "simulation_reports",
    "ai_jobs_recent",
    "table_counts",
    "change_impact",
    "upstream_levers",
    "economics_summary",
    "design_versions",
    "kpi_preferences",
    "version_diff",
    "version_primary_comparison",
    "version_pareto",
    "version_robustness",
    "version_similarity",
    "evidence_distance",
    "fmea_checklist",
    "regulation_impact",
    "limiting_factors",
    "runtime_estimate",
    "parameter_elasticity",
    "flowsheet_profiles",
    "balance_closure",
    "limiting_scan",
    "engineering_heuristics",
    "site_delta",
    "bio_models",
)
_ALLOWED_VIEWS = frozenset(_ALLOWED_VIEWS_ORDER)

# Spec 416: prompt/grammar scoping groups; dispatch_knowledge_read_tool still accepts all _ALLOWED_VIEWS.
_VIEW_GROUPS: dict[str, tuple[str, ...]] = {
    "general": (
        "workspaces",
        "memory_records",
        "literature_sources",
        "literature_entries",
        "project_revisions",
        "design_map",
        "blocker_coverage",
        "ai_jobs_recent",
        "table_counts",
        "engineering_heuristics",
        "change_impact",
        "upstream_levers",
    ),
    "process": (
        "calc_runs",
        "simulation_reports",
        "flowsheet_profiles",
        "balance_closure",
        "limiting_scan",
        "site_delta",
        "limiting_factors",
        "economics_summary",
        "parameter_elasticity",
        "runtime_estimate",
        "bio_models",
    ),
    "versions": (
        "design_versions",
        "kpi_preferences",
        "version_diff",
        "version_primary_comparison",
        "version_pareto",
        "version_robustness",
        "version_similarity",
        "evidence_distance",
        "economics_summary",
    ),
    "design": (
        "fmea_checklist",
        "regulation_impact",
        "parameter_elasticity",
        "runtime_estimate",
        "evidence_distance",
        "calc_runs",
        "simulation_reports",
    ),
}

_SURFACE_VIEW_GROUPS: dict[str, str] = {
    "process": "process",
    "studio": "process",
    "versions": "versions",
    "bluecad": "design",
}

_QUESTION_VIEW_GROUPS: tuple[tuple[frozenset[str], str], ...] = (
    (frozenset({"version", "versions", "pareto", "variant", "variants", "diff", "robustness", "similarity", "kpi"}),
     "versions"),
    (frozenset({"balance", "flowsheet", "profile", "profiles", "limiting", "economics", "elasticity", "runtime", "calc", "bio", "biology", "organism", "tolerance", "card", "cards"}),
     "process"),
    (frozenset({"fmea", "regulation", "regulations", "failure", "failures", "checklist", "compliance"}),
     "design"),
)


def scope_knowledge_views(surface: str | None, question: str = "") -> list[str]:
    """Return a deterministic per-turn view list in _ALLOWED_VIEWS_ORDER."""
    surface_group = _SURFACE_VIEW_GROUPS.get((surface or "").strip().lower())
    words = set(re.findall(r"[a-z]+", question.lower()))
    matched_groups = [group for keywords, group in _QUESTION_VIEW_GROUPS if words & keywords]
    if surface_group is None and not matched_groups:
        return list(_ALLOWED_VIEWS_ORDER)
    selected: set[str] = set(_VIEW_GROUPS["general"])
    if surface_group is not None:
        selected.update(_VIEW_GROUPS[surface_group])
    for group in matched_groups:
        selected.update(_VIEW_GROUPS[group])
    return [view for view in _ALLOWED_VIEWS_ORDER if view in selected]
_VIEW_ALLOWED_KEYS = {
    "workspaces": {"view", "workspace_id", "limit"},
    "memory_records": {"view", "workspace_id", "limit", "status", "record_type", "query"},
    "literature_sources": {"view", "workspace_id", "limit", "query", "state"},
    "literature_entries": {"view", "workspace_id", "limit", "source_id", "status", "query"},
    "project_revisions": {"view", "workspace_id", "limit"},
    "design_map": {"view", "workspace_id", "node_ref"},
    "blocker_coverage": {"view", "workspace_id", "query"},
    "calc_runs": {"view", "workspace_id", "limit", "calculator_id"},
    "simulation_reports": {"view", "workspace_id", "limit"},
    "ai_jobs_recent": {"view", "workspace_id", "limit"},
    "table_counts": {"view", "workspace_id"},
    "change_impact": {"view", "workspace_id", "node_ref"},
    "upstream_levers": {"view", "workspace_id", "node_ref"},
    "economics_summary": {"view", "workspace_id"},
    "design_versions": {"view", "workspace_id", "limit"},
    "kpi_preferences": {"view", "workspace_id", "limit"},
    "version_diff": {"view", "workspace_id", "base_version_id", "target_version_id"},
    "version_primary_comparison": {"view", "workspace_id", "version_ids", "primary_kpi", "sense", "reference_unit"},
    "version_pareto": {"view", "workspace_id", "version_ids", "objectives"},
    "version_robustness": {"view", "workspace_id", "version_ids", "query"},
    "version_similarity": {"view", "workspace_id", "reference_version_id", "candidate_version_id", "tolerance"},
    "evidence_distance": {"view", "workspace_id", "version_id"},
    # Spec 405 reuses node_ref ("component:<id>" / "requirement:<id>") and query (rule text) to keep the
    # local first-step schema within the spec 368 size guard.
    "fmea_checklist": {"view", "workspace_id", "version_id", "node_ref"},
    "regulation_impact": {"view", "workspace_id", "version_id", "node_ref", "query"},
    "limiting_factors": {"view", "workspace_id", "draft_id", "job_id", "max_points"},
    "runtime_estimate": {"view", "workspace_id", "solver_kind", "physics_key", "target_size"},
    # Spec 406 reuses node_ref (card_id) and query ("<param>[;key=val...]") to keep the
    # local first-step schema within the spec 368 size guard.
    "parameter_elasticity": {"view", "workspace_id", "node_ref", "query", "limit"},
    "flowsheet_profiles": {"view", "workspace_id", "draft_id", "job_id"},
    "balance_closure": {"view", "workspace_id", "draft_id", "job_id"},
    "limiting_scan": {"view", "workspace_id", "draft_id"},
    "engineering_heuristics": {"view", "workspace_id", "query", "limit"},
    "site_delta": {"view", "workspace_id", "draft_id", "query"},
    "bio_models": {"view", "workspace_id", "limit"},
}

_VIEW_LIMIT_BOUNDS = {
    "workspaces": (1, 1000, 50),
    "memory_records": (1, 1000, 30),
    "literature_sources": (1, 1000, 30),
    "literature_entries": (1, 1000, 30),
    "project_revisions": (1, 1000, 20),
    "calc_runs": (1, 1000, 20),
    "simulation_reports": (1, 1000, 20),
    "ai_jobs_recent": (1, 1000, 20),
    "design_versions": (1, 1000, 50),
    "kpi_preferences": (1, 1000, 10),
    "parameter_elasticity": (3, 15, 5),
    "engineering_heuristics": (1, 1000, 5),
    "bio_models": (1, 1000, 50),
}

_KNOWLEDGE_RETRY = "retry with corrected arguments; a refused call does not mean the data is missing"
_VIEW_REQUIRED_ARGUMENTS: dict[str, tuple[str, ...]] = {
    "change_impact": ("node_ref",),
    "upstream_levers": ("node_ref",),
    "version_diff": ("base_version_id", "target_version_id"),
    "version_similarity": ("reference_version_id", "candidate_version_id"),
    "fmea_checklist": ("version_id", "node_ref"),
    "regulation_impact": ("version_id",),
    "limiting_factors": ("draft_id", "job_id"),
    "runtime_estimate": ("solver_kind",),
    "flowsheet_profiles": ("draft_id", "job_id"),
    "balance_closure": ("draft_id", "job_id"),
    "limiting_scan": ("draft_id",),
}
_VIEW_REQUIRED_KEYS: dict[str, tuple[str, ...]] = {
    view: _VIEW_REQUIRED_ARGUMENTS.get(view, ())
    for view in _ALLOWED_VIEWS_ORDER
}


def knowledge_read_view_branches(parameters: dict[str, Any]) -> list[dict[str, Any]]:
    """Expand jarvis_knowledge_read parameters into strict per-view JSON Schema draft-7 branches."""
    if not isinstance(parameters, dict):
        return []
    props = parameters.get("properties")
    if not isinstance(props, dict):
        return []
    view_prop = props.get("view")
    if not isinstance(view_prop, dict):
        return []
    view_enum = view_prop.get("enum")
    if not isinstance(view_enum, list) or not view_enum:
        return []

    branches: list[dict[str, Any]] = []
    for view_name in view_enum:
        if not isinstance(view_name, str) or view_name not in _VIEW_ALLOWED_KEYS:
            continue
        branch_props: dict[str, Any] = {}
        required: list[str] = []
        if "grant_id" in props:
            branch_props["grant_id"] = copy.deepcopy(props["grant_id"])
            required.append("grant_id")
        branch_props["view"] = {"const": view_name}
        required.append("view")
        for key in sorted(_VIEW_ALLOWED_KEYS[view_name]):
            if key != "view" and key in props:
                branch_props[key] = copy.deepcopy(props[key])
        for req_key in _VIEW_REQUIRED_KEYS.get(view_name, ()):
            if req_key in branch_props and req_key not in required:
                required.append(req_key)
        branches.append({
            "type": "object",
            "properties": branch_props,
            "required": required,
            "additionalProperties": False,
        })
    return branches
_VIEW_EXAMPLES: dict[str, str] = {
    "workspaces": '{"view":"workspaces"}',
    "memory_records": '{"view":"memory_records","query":"<text>"}',
    "literature_sources": '{"view":"literature_sources","state":"accepted"}',
    "literature_entries": '{"view":"literature_entries","source_id":"<id>"}',
    "project_revisions": '{"view":"project_revisions"}',
    "design_map": '{"view":"design_map"}',
    "blocker_coverage": '{"view":"blocker_coverage"}',
    "calc_runs": '{"view":"calc_runs","calculator_id":"<id>"}',
    "simulation_reports": '{"view":"simulation_reports"}',
    "ai_jobs_recent": '{"view":"ai_jobs_recent"}',
    "table_counts": '{"view":"table_counts"}',
    "change_impact": '{"view":"change_impact","node_ref":"<node>"}',
    "upstream_levers": '{"view":"upstream_levers","node_ref":"<node>"}',
    "economics_summary": '{"view":"economics_summary"}',
    "design_versions": '{"view":"design_versions"}',
    "kpi_preferences": '{"view":"kpi_preferences"}',
    "version_diff": '{"view":"version_diff","base_version_id":"<id>","target_version_id":"<id>"}',
    "version_primary_comparison": '{"view":"version_primary_comparison","primary_kpi":"<kpi_id>","sense":"maximize"}',
    "version_pareto": '{"view":"version_pareto","version_ids":["<id>"],"objectives":[{"kpi":"<kpi>","sense":"minimize"}]}',
    "version_robustness": '{"view":"version_robustness"}',
    "version_similarity": '{"view":"version_similarity","reference_version_id":"<id>","candidate_version_id":"<id>"}',
    "evidence_distance": '{"view":"evidence_distance","version_id":"<id>"}',
    "fmea_checklist": '{"view":"fmea_checklist","version_id":"<id>","node_ref":"component:<id>"}',
    "regulation_impact": '{"view":"regulation_impact","version_id":"<id>","query":"<rule text>"}',
    "limiting_factors": '{"view":"limiting_factors","draft_id":"<id>","job_id":"<id>"}',
    "runtime_estimate": '{"view":"runtime_estimate","solver_kind":"cfd"}',
    "parameter_elasticity": '{"view":"parameter_elasticity"}',
    "flowsheet_profiles": '{"view":"flowsheet_profiles","draft_id":"<id>","job_id":"<id>"}',
    "balance_closure": '{"view":"balance_closure","draft_id":"<id>","job_id":"<id>"}',
    "limiting_scan": '{"view":"limiting_scan","draft_id":"<id>"}',
    "engineering_heuristics": '{"view":"engineering_heuristics","query":"<text>"}',
    "site_delta": '{"view":"site_delta"}',
    "bio_models": '{"view":"bio_models"}',
}


def knowledge_argument_problem(
    arguments: dict[str, Any],
    turn_views: list[str] | tuple[str, ...] | None = None,
    *,
    error_code: str | None = None,
) -> str:
    """Explain a refused knowledge-read call without exposing any supplied values."""
    if error_code == "cross_workspace_denied":
        return (
            "cross-workspace read refused: omit `workspace_id`; the current workspace is used when "
            f"`workspace_id` is omitted; {_KNOWLEDGE_RETRY}"
        )
    view = arguments.get("view")
    if not isinstance(view, str) or view not in _ALLOWED_VIEWS:
        source_views = _ALLOWED_VIEWS_ORDER if turn_views is None else turn_views
        views = [item for item in source_views if item in _ALLOWED_VIEWS]
        view_list = ",".join(views)
        return f"unknown view; valid views this turn: {view_list}; {_KNOWLEDGE_RETRY}"

    accepted = _VIEW_ALLOWED_KEYS[view]
    example = _VIEW_EXAMPLES[view]
    problem = "invalid arguments"
    extra_keys = set(arguments) - accepted
    if extra_keys:
        key = sorted(extra_keys)[0]
        known_keys = set().union(*_VIEW_ALLOWED_KEYS.values())
        key_text = f"`{key}`" if key in known_keys else "an unknown key"
        problem = f"{key_text} is not accepted for {view}"
    else:
        required = _VIEW_REQUIRED_ARGUMENTS.get(view, ())
        if view == "regulation_impact" and not arguments.get("node_ref") and not arguments.get("query"):
            required = (*required, "node_ref or query")
        elif view == "parameter_elasticity" and arguments.get("node_ref") and not arguments.get("query"):
            required = ("query",)
        missing = next((key for key in required if not arguments.get(key)), None)
        if missing is not None:
            problem = f"`{missing}` is missing"
        elif arguments.get("workspace_id") is not None and (
            not isinstance(arguments["workspace_id"], str) or not arguments["workspace_id"].strip()
        ):
            problem = "`workspace_id` must be a non-empty string"
        elif "limit" in arguments:
            limit = arguments["limit"]
            bounds = _VIEW_LIMIT_BOUNDS.get(view)
            if isinstance(limit, bool) or not isinstance(limit, int):
                problem = "`limit` must be an integer"
            elif bounds is not None and not bounds[0] <= limit <= bounds[1]:
                problem = f"`limit` must be {bounds[0]}-{bounds[1]}"
        if problem == "invalid arguments":
            string_keys = (
                "status", "record_type", "query", "source_id", "calculator_id", "state", "version_id", "draft_id",
                "workspace_id", "node_ref", "base_version_id", "target_version_id", "reference_version_id",
                "candidate_version_id", "job_id", "solver_kind", "physics_key",
            )
            wrong_type = next((key for key in string_keys if key in arguments and arguments[key] is not None
                               and not isinstance(arguments[key], str)), None)
            if wrong_type is not None:
                problem = f"`{wrong_type}` must be a string"
            elif arguments.get("state") is not None and arguments["state"].lower() not in {
                "raw", "review", "accepted",
            }:
                problem = "`state` must be raw, review, or accepted"
            elif view == "runtime_estimate" and arguments.get("solver_kind") not in SUPPORTED_SOLVER_KINDS:
                problem = f"`solver_kind` must be one of {', '.join(SUPPORTED_SOLVER_KINDS)}"
            elif view in {"fmea_checklist", "regulation_impact"}:
                prefix = "component:" if view == "fmea_checklist" else "requirement:"
                node_ref = arguments.get("node_ref")
                if view == "fmea_checklist" and (
                    not isinstance(node_ref, str) or not node_ref.startswith(prefix) or not node_ref[len(prefix):].strip()
                ):
                    problem = "`node_ref` must use the component: prefix"
                elif view == "regulation_impact" and node_ref is not None and (
                    not isinstance(node_ref, str) or not node_ref.startswith(prefix) or not node_ref[len(prefix):].strip()
                ):
                    problem = "`node_ref` must use the requirement: prefix"
            elif view in {"change_impact", "upstream_levers"} and (
                not isinstance(arguments.get("node_ref"), str) or not arguments["node_ref"].strip()
            ):
                problem = "`node_ref` must be a non-empty string"
            elif view == "design_map" and arguments.get("node_ref") is not None and (
                not isinstance(arguments.get("node_ref"), str) or not arguments["node_ref"].strip()
            ):
                problem = "`node_ref` must be a non-empty string"
            elif view == "version_diff" and any(
                not isinstance(arguments.get(key), str) or not arguments[key].strip()
                for key in ("base_version_id", "target_version_id")
            ):
                key = next(key for key in ("base_version_id", "target_version_id")
                           if not isinstance(arguments.get(key), str) or not arguments[key].strip())
                problem = f"`{key}` must be a non-empty string"
            elif view == "limiting_scan" and (
                not isinstance(arguments.get("draft_id"), str) or not arguments["draft_id"].strip()
            ):
                problem = "`draft_id` must be a non-empty string"
            elif view in {"limiting_factors", "flowsheet_profiles", "balance_closure"} and any(
                not isinstance(arguments.get(key), str) or not arguments[key].strip()
                for key in ("draft_id", "job_id")
            ):
                key = next(key for key in ("draft_id", "job_id")
                           if not isinstance(arguments.get(key), str) or not arguments[key].strip())
                problem = f"`{key}` must be a non-empty string"
            elif view == "version_similarity":
                try:
                    SimilarityRequest.model_validate({
                        "reference_version_id": arguments.get("reference_version_id"),
                        "candidate_version_id": arguments.get("candidate_version_id"),
                        "tolerance": arguments.get("tolerance", 0.1),
                    })
                except ValidationError as exc:
                    problem = _validation_problem(exc, view, "tolerance")
            elif view == "runtime_estimate" and arguments.get("target_size") is not None:
                target = arguments["target_size"]
                try:
                    invalid_target = (
                        isinstance(target, bool) or not isinstance(target, (int, float))
                        or not math.isfinite(float(target)) or float(target) <= 0
                    )
                except OverflowError:
                    invalid_target = True
                if invalid_target:
                    problem = "`target_size` must be a positive finite number"
            elif view == "version_primary_comparison":
                try:
                    PrimaryKpiRequest.model_validate({
                        "version_ids": arguments.get("version_ids"),
                        "primary_kpi": arguments.get("primary_kpi"),
                        "sense": arguments.get("sense"),
                        "reference_unit": arguments.get("reference_unit"),
                    })
                except ValidationError as exc:
                    problem = _validation_problem(exc, view, "primary_kpi")
            elif view == "version_pareto":
                try:
                    ParetoRequest.model_validate({
                        "version_ids": arguments.get("version_ids"),
                        "objectives": arguments.get("objectives"),
                    })
                except ValidationError as exc:
                    problem = _validation_problem(exc, view, "objectives")
            elif view == "version_robustness":
                robustness_payload: dict[str, Any] = {}
                query = arguments.get("query")
                if isinstance(query, str) and query.strip():
                    try:
                        parsed_query = json.loads(query)
                    except json.JSONDecodeError:
                        problem = "`query` must be a JSON object"
                    else:
                        if isinstance(parsed_query, dict):
                            robustness_payload.update(parsed_query)
                        else:
                            problem = "`query` must be a JSON object"
                if "version_ids" in arguments and "version_ids" not in robustness_payload:
                    robustness_payload["version_ids"] = arguments["version_ids"]
                if problem == "invalid arguments":
                    try:
                        RobustnessRequest.model_validate(robustness_payload)
                    except ValidationError as exc:
                        fallback = "version_ids" if "version_ids" in arguments else "query"
                        problem = _validation_problem(exc, view, fallback)
            elif view == "limiting_factors" and arguments.get("max_points") is not None:
                max_points = arguments["max_points"]
                if isinstance(max_points, bool) or not isinstance(max_points, int):
                    problem = "`max_points` must be an integer"
            elif view == "parameter_elasticity" and arguments.get("node_ref") is not None:
                query = arguments.get("query")
                if isinstance(query, str) and not any(part.strip() for part in query.split(";")):
                    problem = "`query` must name a parameter"
            elif view == "site_delta" and arguments.get("query") is not None:
                query = arguments["query"]
                if not isinstance(query, str) or any(
                    not part.strip() or "=" not in part for part in query.split(";")
                ):
                    problem = "`query` must contain baseline and candidate key-value pairs"
                else:
                    parsed_site_query = {
                        part.split("=", 1)[0].strip(): part.split("=", 1)[1].strip()
                        for part in query.split(";")
                    }
                    if not all(parsed_site_query.get(key) for key in ("baseline", "candidate")):
                        problem = "`query` must contain baseline and candidate key-value pairs"
    details = f"{problem}; accepted keys: {', '.join(sorted(accepted))}; example: {example}"
    return f"{details}; {_KNOWLEDGE_RETRY}"


def _validation_problem(error: ValidationError, view: str, fallback_key: str) -> str:
    detail = error.errors()[0]
    location = detail.get("loc")
    key = location[0] if isinstance(location, tuple) and location and isinstance(location[0], str) else fallback_key
    if key == "tolerance" and detail.get("type") in {"greater_than", "less_than_equal"}:
        return "`tolerance` must be greater than 0 and at most 1"
    if key not in _VIEW_ALLOWED_KEYS[view]:
        key = fallback_key
    return f"`{key}` has an invalid type or value"


_FILE_URL_RE = re.compile(r"(?i)file://[^\s,;\"'<>(){}\[\]]+")
_ABSOLUTE_PATH_RE = re.compile(
    r"(?<![\w:/~])/(?:[^\s,;\"'<>(){}\[\]/]+/)+[^\s,;\"'<>(){}\[\]/]+/*"
)
_WINDOWS_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s,;\"'<>(){}\[\]]+")
_KNOWN_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|Bearer\s+[A-Za-z0-9_.-]+)"
)
_KV_SECRET_RE = re.compile(
    r'(?i)(["\']?)([a-z0-9_.-]{0,64}(?:password|passwd|secret|token|api_key|api-key|apikey)[a-z0-9_.-]*+)\1\s*([:=])\s*([^\s,;\"\'<>(){}\[\]]++|"[^"\r\n]+"|\'[^\'\r\n]+\')'
)
_TAIL_SECRET_RE = re.compile(
    r'(?i)(?:(?:password|passwd|secret|token|api_key|api-key|apikey)[\w.-]*["\']?\s*[:=]\s*(?:"[^"]*|\'[^\']*|\S*)|sk-[\w-]*|gh[pousr]_\w*|AIza[\w-]*|Bearer\s+\S*)$'
)


def _redact_kv_secret(match: re.Match[str]) -> str:
    quote = match.group(1)
    key = match.group(2)
    delim = match.group(3)
    if delim == "=":
        return f"{quote}{key}{quote}=[REDACTED_SECRET]"
    return f"{quote}{key}{quote}: [REDACTED_SECRET]"


def _scrub_string(val: str, home_str: str) -> str:
    val = _FILE_URL_RE.sub("[REDACTED_PATH]", val)
    if home_str and home_str in val:
        val = val.replace(home_str, "~")
    val = re.sub(r"/home/[a-zA-Z0-9._-]+", "~", val)
    val = _ABSOLUTE_PATH_RE.sub("[REDACTED_PATH]", val)
    val = _WINDOWS_PATH_RE.sub("[REDACTED_PATH]", val)
    val = _KNOWN_SECRET_RE.sub("[REDACTED_SECRET]", val)
    val = _KV_SECRET_RE.sub(_redact_kv_secret, val)
    return val


def _scrub_value(val: Any, home_str: str) -> Any:
    if isinstance(val, str):
        capped = _cap_str(val)
        text = _scrub_string(capped, home_str)
        if len(val) > 300 or len(capped) >= 300:
            text = _TAIL_SECRET_RE.sub("[REDACTED_SECRET]", text)
        return text
    if isinstance(val, list):
        return [_scrub_value(item, home_str) for item in val]
    if isinstance(val, dict):
        scrubbed: dict[str, Any] = {}
        for k, v in val.items():
            k_lower = str(k).lower()
            if any(secret_key in k_lower for secret_key in ("token", "api_key", "secret", "password", "credential")):
                continue
            scrubbed[str(k)] = _scrub_value(v, home_str)
        return scrubbed
    return val


def _cap_str(val: Any, max_len: int = 300) -> Any:
    if isinstance(val, str):
        return val[:max_len]
    return val


def _cap_strings_recursive(obj: Any, max_len: int = 300) -> Any:
    if isinstance(obj, str):
        return obj[:max_len]
    if isinstance(obj, list):
        return [_cap_strings_recursive(item, max_len) for item in obj]
    if isinstance(obj, dict):
        return {k: _cap_strings_recursive(v, max_len) for k, v in obj.items()}
    return obj


def _enforce_payload_bounds(payload: dict[str, Any], items_key: str | None = None) -> dict[str, Any]:
    def _is_bounded(p: dict[str, Any]) -> bool:
        return len(json.dumps(p, ensure_ascii=False)) <= 16_000 and len(json.dumps(p)) <= 16_000

    payload["truncated"] = bool(payload.get("truncated", False))
    if _is_bounded(payload):
        return payload

    payload["truncated"] = True
    if payload.get("view") == "design_map":
        trim_keys = (
            "dangling_couplings",
            "couplings",
            "decisions",
            "requirements",
            "variables",
            "linked_decisions",
            "reached",
        )
        for trim_key in trim_keys:
            if isinstance(payload.get(trim_key), list):
                items = list(payload[trim_key])
                while items and not _is_bounded(payload):
                    items.pop()
                    payload[trim_key] = items
                if _is_bounded(payload):
                    return payload
    if payload.get("view") == "blocker_coverage":
        for trim_key in ("available_evidence", "variables", "requirements", "kpis", "blockers"):
            if isinstance(payload.get(trim_key), list):
                items = list(payload[trim_key])
                while items and not _is_bounded(payload):
                    items.pop()
                    payload[trim_key] = items
                if _is_bounded(payload):
                    return payload
    if items_key and isinstance(payload.get(items_key), list):
        items = list(payload[items_key])
        while items and not _is_bounded(payload):
            items.pop()
            payload[items_key] = items
            payload["count"] = len(items)
            if items_key == "affected_nodes":
                payload["affected_count"] = len(items)
            elif items_key == "levers":
                payload["lever_count"] = len(items)

    if _is_bounded(payload):
        return payload

    payload = _cap_strings_recursive(payload, 300)
    payload["truncated"] = True
    if items_key and isinstance(payload.get(items_key), list):
        payload["count"] = len(payload[items_key])
        if items_key == "affected_nodes":
            payload["affected_count"] = len(payload[items_key])
        elif items_key == "levers":
            payload["lever_count"] = len(payload[items_key])

    if _is_bounded(payload):
        return payload

    minimal: dict[str, Any] = {
        "view": payload.get("view", ""),
        "count": 0,
        "truncated": True,
    }
    if "workspace_id" in payload:
        minimal["workspace_id"] = payload["workspace_id"]
    if items_key:
        minimal[items_key] = []
    return minimal


def _handle_workspaces(connection: Any, raw_args: dict[str, Any]) -> dict[str, Any]:
    min_limit, max_limit, default_limit = _VIEW_LIMIT_BOUNDS["workspaces"]
    limit = raw_args.get("limit", default_limit)
    requested_ws = raw_args.get("workspace_id")

    params: list[Any] = []
    where_clauses: list[str] = []
    if requested_ws is not None:
        where_clauses.append("id = ?")
        params.append(requested_ws)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
    try:
        count_row = connection.execute(
            f"SELECT COUNT(*) FROM workspaces {where_sql}", params
        ).fetchone()
        total = int(count_row[0]) if count_row else 0
    except Exception:
        total = 0

    query_params = list(params)
    query_params.append(limit)
    try:
        rows = connection.execute(
            f"SELECT id, name, description, created_at, updated_at FROM workspaces {where_sql} "
            f"ORDER BY updated_at DESC, id ASC LIMIT ?",
            query_params,
        ).fetchall()
    except Exception:
        rows = []

    items = [
        {
            "id": _cap_str(row["id"]),
            "name": _cap_str(row["name"]),
            "description": _cap_str(row["description"]),
            "created_at": _cap_str(row["created_at"]),
            "updated_at": _cap_str(row["updated_at"]),
        }
        for row in rows
    ]
    payload = {
        "view": "workspaces",
        "count": len(items),
        "total": total,
        "truncated": False,
        "workspaces": items,
    }
    return _enforce_payload_bounds(payload, "workspaces")


def _handle_memory_records(
    connection: Any, workspace_id: str, raw_args: dict[str, Any]
) -> dict[str, Any]:
    min_limit, max_limit, default_limit = _VIEW_LIMIT_BOUNDS["memory_records"]
    limit = raw_args.get("limit", default_limit)
    status_filter = raw_args.get("status")
    record_type_filter = raw_args.get("record_type")
    query_filter = raw_args.get("query")

    assumption_sql = """
        SELECT id, 'assumption' AS record_type, statement AS title,
               COALESCE(notes, statement) AS summary, status, confidence,
               scope AS raw_tag, updated_at
        FROM assumptions
        WHERE workspace_id = ?
    """
    parameter_sql = """
        SELECT id, 'parameter' AS record_type, name AS title,
               CASE
                   WHEN value IS NOT NULL OR unit IS NOT NULL
                   THEN trim(COALESCE(symbol, '') || ' = ' || COALESCE(value, '') || ' ' || COALESCE(unit, ''))
                   ELSE COALESCE(notes, '')
               END AS summary,
               status, confidence, symbol AS raw_tag, updated_at
        FROM parameters
        WHERE workspace_id = ?
    """
    decision_sql = """
        SELECT id, 'decision' AS record_type, title,
               COALESCE(decision_text, rationale, '') AS summary,
               status, NULL AS confidence, NULL AS raw_tag, updated_at
        FROM decisions
        WHERE workspace_id = ?
    """

    queries: list[str] = []
    params: list[Any] = []

    if record_type_filter is None or record_type_filter.lower() == "assumption":
        queries.append(assumption_sql)
        params.append(workspace_id)
    if record_type_filter is None or record_type_filter.lower() == "parameter":
        queries.append(parameter_sql)
        params.append(workspace_id)
    if record_type_filter is None or record_type_filter.lower() == "decision":
        queries.append(decision_sql)
        params.append(workspace_id)

    if not queries:
        return _enforce_payload_bounds({
            "view": "memory_records",
            "workspace_id": workspace_id,
            "count": 0,
            "total": 0,
            "truncated": False,
            "memory_records": [],
        }, "memory_records")

    union_sql = " UNION ALL ".join(queries)
    outer_where: list[str] = []
    outer_params: list[Any] = []

    if status_filter is not None:
        outer_where.append("LOWER(status) = LOWER(?)")
        outer_params.append(status_filter)
    if query_filter is not None:
        outer_where.append("(LOWER(title) LIKE ? OR LOWER(summary) LIKE ?)")
        like_pattern = f"%{query_filter.lower()}%"
        outer_params.extend([like_pattern, like_pattern])

    where_clause = f"WHERE {' AND '.join(outer_where)}" if outer_where else ""

    all_params = list(params) + list(outer_params)
    try:
        count_row = connection.execute(
            f"SELECT COUNT(*) FROM ({union_sql}) {where_clause}", all_params
        ).fetchone()
        total = int(count_row[0]) if count_row else 0
    except Exception:
        total = 0

    all_params.append(limit)
    try:
        rows = connection.execute(
            f"SELECT id, record_type, title, summary, status, confidence, raw_tag, updated_at "
            f"FROM ({union_sql}) {where_clause} ORDER BY updated_at DESC, id ASC LIMIT ?",
            all_params,
        ).fetchall()
    except Exception:
        rows = []

    items = []
    for r in rows:
        tag_val = r["raw_tag"]
        tags = [_cap_str(str(tag_val))] if tag_val is not None and str(tag_val).strip() else []
        items.append({
            "id": _cap_str(r["id"]),
            "record_type": _cap_str(r["record_type"]),
            "title": _cap_str(r["title"]),
            "summary": _cap_str(r["summary"]),
            "status": _cap_str(r["status"]),
            "confidence": r["confidence"],
            "tags": tags,
            "updated_at": _cap_str(r["updated_at"]),
        })

    payload = {
        "view": "memory_records",
        "workspace_id": workspace_id,
        "count": len(items),
        "total": total,
        "truncated": False,
        "memory_records": items,
    }
    return _enforce_payload_bounds(payload, "memory_records")


def _parse_dated_timestamp(val: Any) -> datetime | None:
    if not isinstance(val, str) or not val.strip():
        return None
    val_clean = val.strip()
    try:
        dt = datetime.fromisoformat(val_clean.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt
    except Exception:
        pass
    if len(val_clean) >= 10:
        try:
            d = date.fromisoformat(val_clean[:10])
            return datetime(d.year, d.month, d.day, tzinfo=UTC)
        except Exception:
            pass
    return None


def _build_dated_research_summary(
    dates: list[str | None],
    years: list[int | None],
    validated_count: int,
) -> dict[str, Any]:
    count = max(0, int(validated_count))
    valid_dts = [dt for d in dates if (dt := _parse_dated_timestamp(d)) is not None]
    latest_validated_date: str | None = None
    if valid_dts:
        latest_validated_date = max(valid_dts).date().isoformat()

    valid_years = [
        y for y in years
        if isinstance(y, int) and not isinstance(y, bool)
    ]
    latest_published_year: int | None = max(valid_years) if valid_years else None

    if count > 0:
        if latest_validated_date is not None:
            date_ref = latest_validated_date
        elif latest_published_year is not None:
            date_ref = str(latest_published_year)
        else:
            date_ref = None

        if date_ref is not None:
            guidance = (
                f"Reuse validated stored literature/documents first (latest validated: {date_ref}), "
                f"cite this date, offer at the end to search for anything newer than {date_ref}, "
                "and search afresh only when stored coverage is incomplete or the user asks."
            )
        else:
            guidance = (
                "Reuse validated stored literature/documents first, cite their date, "
                "offer at the end to search for anything newer than that date, "
                "and search afresh only when stored coverage is incomplete or the user asks."
            )
    else:
        guidance = (
            "No validated stored literature sources matched; "
            "fresh search or a labelled engineering estimate is permitted."
        )

    return {
        "validated_count": count,
        "latest_validated_date": latest_validated_date,
        "latest_published_year": latest_published_year,
        "reuse_guidance": guidance,
    }


def _handle_literature_sources(
    connection: Any, workspace_id: str, raw_args: dict[str, Any]
) -> dict[str, Any]:
    min_limit, max_limit, default_limit = _VIEW_LIMIT_BOUNDS["literature_sources"]
    limit = raw_args.get("limit", default_limit)
    query_filter = raw_args.get("query")
    state_filter = raw_args.get("state")

    params: list[Any] = [workspace_id]
    where_clauses = ["s.workspace_id = ?"]
    if state_filter is not None:
        where_clauses.append("LOWER(s.state) = ?")
        params.append(state_filter.lower())
    if query_filter is not None:
        where_clauses.append(
            "(LOWER(s.title) LIKE ? OR LOWER(COALESCE(s.citation, '')) LIKE ? OR LOWER(COALESCE(s.publisher, '')) LIKE ?)"
        )
        like_p = f"%{query_filter.lower()}%"
        params.extend([like_p, like_p, like_p])

    where_sql = f"WHERE {' AND '.join(where_clauses)}"
    try:
        count_row = connection.execute(
            f"SELECT COUNT(*) FROM literature_sources s {where_sql}", params
        ).fetchone()
        total = int(count_row[0]) if count_row else 0
    except Exception:
        total = 0

    query_params = list(params)
    query_params.append(limit)
    sql = f"""
        SELECT s.id, s.title, s.citation, s.publisher, s.published_year, s.source_kind,
               s.artifact_id, s.state, s.created_at, s.updated_at,
               (SELECT COUNT(*) FROM literature_entries e WHERE e.source_id = s.id AND e.workspace_id = s.workspace_id) AS entry_count
        FROM literature_sources s
        {where_sql}
        ORDER BY s.updated_at DESC, s.id ASC
        LIMIT ?
    """
    try:
        rows = connection.execute(sql, query_params).fetchall()
    except Exception:
        rows = []

    items = []
    for r in rows:
        authors = r["citation"] if r["citation"] else r["publisher"]
        items.append({
            "id": _cap_str(r["id"]),
            "title": _cap_str(r["title"]),
            "authors": _cap_str(authors) if authors else None,
            "year": r["published_year"],
            "source_type": _cap_str(r["source_kind"]),
            "locator": _cap_str(r["artifact_id"]) if r["artifact_id"] else None,
            "backing_state": _cap_str(r["state"]),
            "entry_count": int(r["entry_count"]) if r["entry_count"] is not None else 0,
            "created_at": _cap_str(r["created_at"]) if r["created_at"] is not None else None,
            "updated_at": _cap_str(r["updated_at"]) if r["updated_at"] is not None else None,
            "validated": bool(r["state"] == "accepted"),
        })

    validated_sources = [s for s in items if s.get("validated")]
    dates: list[str | None] = [s.get("updated_at") or s.get("created_at") for s in validated_sources]
    years: list[int | None] = [s.get("year") for s in validated_sources]
    dated_summary = _build_dated_research_summary(dates, years, len(validated_sources))

    payload = {
        "view": "literature_sources",
        "workspace_id": workspace_id,
        "count": len(items),
        "total": total,
        "truncated": False,
        "dated_research_summary": dated_summary,
        "literature_sources": items,
    }
    return _enforce_payload_bounds(payload, "literature_sources")


def _handle_literature_entries(
    connection: Any, workspace_id: str, raw_args: dict[str, Any]
) -> dict[str, Any]:
    min_limit, max_limit, default_limit = _VIEW_LIMIT_BOUNDS["literature_entries"]
    limit = raw_args.get("limit", default_limit)
    source_id_filter = raw_args.get("source_id")
    status_filter = raw_args.get("status")
    query_filter = raw_args.get("query")

    params: list[Any] = [workspace_id]
    where_clauses = ["e.workspace_id = ?"]
    if source_id_filter is not None:
        where_clauses.append("e.source_id = ?")
        params.append(source_id_filter)
    if status_filter is not None:
        where_clauses.append("LOWER(e.status) = LOWER(?)")
        params.append(status_filter)
    if query_filter is not None:
        where_clauses.append(
            "(LOWER(COALESCE(e.statement, '')) LIKE ? OR LOWER(COALESCE(e.value_text, '')) LIKE ? OR LOWER(COALESCE(e.context_text, '')) LIKE ?)"
        )
        like_p = f"%{query_filter.lower()}%"
        params.extend([like_p, like_p, like_p])

    where_sql = f"WHERE {' AND '.join(where_clauses)}"
    try:
        count_row = connection.execute(
            f"SELECT COUNT(*) FROM literature_entries e {where_sql}", params
        ).fetchone()
        total = int(count_row[0]) if count_row else 0
    except Exception:
        total = 0

    query_params = list(params)
    query_params.append(limit)
    sql = f"""
        SELECT e.id, e.source_id, e.entry_kind, e.statement, e.value_text, e.value_number, e.unit,
               e.status, e.locator_kind, e.locator_start, e.locator_end, e.context_text, e.updated_at,
               s.title AS source_title, s.state AS source_state, s.updated_at AS source_updated_at,
               s.published_year AS source_published_year
        FROM literature_entries e
        LEFT JOIN literature_sources s ON s.id = e.source_id AND s.workspace_id = e.workspace_id
        {where_sql}
        ORDER BY e.updated_at DESC, e.id ASC
        LIMIT ?
    """
    try:
        rows = connection.execute(sql, query_params).fetchall()
    except Exception:
        rows = []

    items = []
    for r in rows:
        entry_type = r["entry_kind"]
        claim_text = r["statement"] if r["statement"] else r["context_text"]
        val = r["value_number"] if r["value_number"] is not None else r["value_text"]

        loc_kind = r["locator_kind"]
        loc_start = r["locator_start"]
        loc_end = r["locator_end"]
        if loc_kind and loc_start is not None and loc_end is not None:
            locator_str = f"{loc_kind}:{loc_start}-{loc_end}"
        elif loc_kind and loc_start is not None:
            locator_str = f"{loc_kind}:{loc_start}"
        elif loc_kind:
            locator_str = str(loc_kind)
        else:
            locator_str = None

        items.append({
            "id": _cap_str(r["id"]),
            "source_id": _cap_str(r["source_id"]),
            "entry_type": _cap_str(entry_type),
            "claim_text": _cap_str(claim_text) if claim_text else None,
            "value": _cap_str(str(val)) if isinstance(val, str) else val,
            "unit": _cap_str(r["unit"]) if r["unit"] else None,
            "status": _cap_str(r["status"]),
            "locator": _cap_str(locator_str) if locator_str else None,
            "updated_at": _cap_str(r["updated_at"]),
            "source_title": _cap_str(r["source_title"]) if r["source_title"] else None,
            "source_state": _cap_str(r["source_state"]) if r["source_state"] else None,
            "source_updated_at": _cap_str(r["source_updated_at"]) if r["source_updated_at"] else None,
            "source_published_year": r["source_published_year"],
        })

    validated_entries = [
        e for e in items
        if e.get("status") == "accepted" or e.get("source_state") == "accepted"
    ]
    dates = []
    years = []
    for e in validated_entries:
        years.append(e.get("source_published_year"))
        entry_dates: list[str | None] = []
        if e.get("status") == "accepted" and e.get("updated_at"):
            entry_dates.append(e.get("updated_at"))
        if e.get("source_state") == "accepted" and e.get("source_updated_at"):
            entry_dates.append(e.get("source_updated_at"))
        if not entry_dates:
            entry_dates.append(e.get("source_updated_at") or e.get("updated_at"))
        dates.extend(entry_dates)

    dated_summary = _build_dated_research_summary(dates, years, len(validated_entries))

    payload = {
        "view": "literature_entries",
        "workspace_id": workspace_id,
        "count": len(items),
        "total": total,
        "truncated": False,
        "dated_research_summary": dated_summary,
        "literature_entries": items,
    }
    return _enforce_payload_bounds(payload, "literature_entries")


def _handle_project_revisions(
    connection: Any, workspace_id: str, raw_args: dict[str, Any]
) -> dict[str, Any]:
    min_limit, max_limit, default_limit = _VIEW_LIMIT_BOUNDS["project_revisions"]
    limit = raw_args.get("limit", default_limit)

    params: list[Any] = [workspace_id]
    try:
        count_row = connection.execute(
            "SELECT COUNT(*) FROM project_knowledge_revisions WHERE workspace_id = ?", params
        ).fetchone()
        total = int(count_row[0]) if count_row else 0
    except Exception:
        total = 0

    query_params = [workspace_id, limit]
    sql = """
        SELECT id, state, change_set_json, origin, created_at, accepted_at
        FROM project_knowledge_revisions
        WHERE workspace_id = ?
        ORDER BY created_at DESC, id ASC
        LIMIT ?
    """
    try:
        rows = connection.execute(sql, query_params).fetchall()
    except Exception:
        rows = []

    items = []
    for r in rows:
        rev_id = str(r["id"])
        raw_ops = r["change_set_json"]
        summary = ""
        if raw_ops:
            try:
                ops = json.loads(raw_ops)
                if isinstance(ops, list):
                    op_kinds = [str(item.get("op", item.get("kind", ""))) for item in ops if isinstance(item, dict)]
                    distinct_ops = sorted(set(filter(None, op_kinds)))
                    summary = f"{len(ops)} operations ({', '.join(distinct_ops[:3])})" if distinct_ops else f"{len(ops)} operations"
            except Exception:
                summary = "Revision change set"
        if not summary:
            summary = str(r["origin"] or "Project revision")

        # Revalidation status summary
        reval_summary: dict[str, Any] = {
            "status": "none",
            "pass": 0,
            "fail": 0,
            "total": 0,
        }
        try:
            val_rows = connection.execute(
                "SELECT outcome, COUNT(*) as cnt FROM project_knowledge_validation "
                "WHERE workspace_id = ? AND working_revision_id = ? GROUP BY outcome",
                (workspace_id, rev_id),
            ).fetchall()
            if val_rows:
                outcomes: dict[str, int] = {str(vr["outcome"]): int(vr["cnt"]) for vr in val_rows}
                pass_cnt = outcomes.get("pass", 0)
                fail_cnt = outcomes.get("fail", 0)
                tot = sum(outcomes.values())
                if fail_cnt > 0:
                    status_str = "fail"
                elif pass_cnt == tot and tot > 0:
                    status_str = "pass"
                elif tot > 0:
                    status_str = "mixed"
                else:
                    status_str = "none"
                reval_summary = {
                    "status": status_str,
                    "pass": pass_cnt,
                    "fail": fail_cnt,
                    "total": tot,
                    "outcomes": outcomes,
                }
        except Exception:
            pass

        items.append({
            "id": _cap_str(rev_id),
            "status": _cap_str(r["state"]),
            "summary": _cap_str(summary),
            "created_at": _cap_str(r["created_at"]),
            "revalidation_summary": reval_summary,
        })

    payload = {
        "view": "project_revisions",
        "workspace_id": workspace_id,
        "count": len(items),
        "total": total,
        "truncated": False,
        "project_revisions": items,
    }
    return _enforce_payload_bounds(payload, "project_revisions")


def _handle_calc_runs(
    connection: Any, workspace_id: str, raw_args: dict[str, Any]
) -> dict[str, Any]:
    min_limit, max_limit, default_limit = _VIEW_LIMIT_BOUNDS["calc_runs"]
    limit = raw_args.get("limit", default_limit)
    calculator_id_filter = raw_args.get("calculator_id")

    params: list[Any] = [workspace_id]
    where_clauses = ["r.workspace_id = ?"]
    if calculator_id_filter is not None:
        where_clauses.append("(r.model_version_id = ? OR r.run_label = ?)")
        params.extend([calculator_id_filter, calculator_id_filter])

    where_sql = f"WHERE {' AND '.join(where_clauses)}"
    try:
        count_row = connection.execute(
            f"SELECT COUNT(*) FROM simulation_runs r {where_sql}", params
        ).fetchone()
        total = int(count_row[0]) if count_row else 0
    except Exception:
        total = 0

    query_params = list(params)
    query_params.append(limit)
    sql = f"""
        SELECT r.id, r.model_version_id, r.run_label, r.status, r.created_at,
               r.input_payload, r.output_payload
        FROM simulation_runs r
        {where_sql}
        ORDER BY r.created_at DESC, r.id ASC
        LIMIT ?
    """
    try:
        rows = connection.execute(sql, query_params).fetchall()
    except Exception:
        rows = []

    items = []
    for r in rows:
        cid = r["model_version_id"] or r["run_label"] or ""
        in_raw = r["input_payload"]
        out_raw = r["output_payload"]

        in_sum = ""
        if in_raw:
            try:
                in_obj = json.loads(in_raw)
                if isinstance(in_obj, dict):
                    in_sum = f"inputs: {', '.join(sorted(in_obj.keys())[:8])}"
                else:
                    in_sum = str(in_raw)[:300]
            except Exception:
                in_sum = str(in_raw)[:300]

        out_sum = ""
        if out_raw:
            try:
                out_obj = json.loads(out_raw)
                if isinstance(out_obj, dict):
                    out_keys = sorted(out_obj.keys())
                    out_sum = f"outputs: {', '.join(out_keys[:8])}"
                else:
                    out_sum = str(out_raw)[:300]
            except Exception:
                out_sum = str(out_raw)[:300]

        items.append({
            "id": _cap_str(r["id"]),
            "calculator_id": _cap_str(cid),
            "status": _cap_str(r["status"]),
            "created_at": _cap_str(r["created_at"]),
            "inputs_summary": _cap_str(in_sum),
            "outputs_summary": _cap_str(out_sum),
        })

    payload = {
        "view": "calc_runs",
        "workspace_id": workspace_id,
        "count": len(items),
        "total": total,
        "truncated": False,
        "calc_runs": items,
    }
    return _enforce_payload_bounds(payload, "calc_runs")


def _handle_simulation_reports(workspace_id: str, raw_args: dict[str, Any]) -> dict[str, Any]:
    _, _, default_limit = _VIEW_LIMIT_BOUNDS["simulation_reports"]
    listing = simulation_reports.list_reports(workspace_id, limit=raw_args.get("limit", default_limit))
    items = [
        {
            "key": _cap_str(item.key),
            "kind": item.kind,
            "owner_label": _cap_str(item.owner_label),
            "state": item.state,
            "cause_class": item.cause_class,
            "cause_reason": _cap_str(item.cause_reason),
        }
        for item in listing.items
    ]
    payload = {
        "view": "simulation_reports",
        "workspace_id": workspace_id,
        "count": len(items),
        "total": listing.total,
        "truncated": False,
        "simulation_reports": items,
    }
    return _enforce_payload_bounds(payload, "simulation_reports")


def _handle_ai_jobs_recent(
    connection: Any, workspace_id: str, raw_args: dict[str, Any]
) -> dict[str, Any]:
    min_limit, max_limit, default_limit = _VIEW_LIMIT_BOUNDS["ai_jobs_recent"]
    limit = raw_args.get("limit", default_limit)

    # Check if workspace_id column exists directly on ai_jobs table
    try:
        ai_jobs_cols = {c[1] for c in connection.execute("PRAGMA table_info(ai_jobs)").fetchall()}
    except Exception:
        ai_jobs_cols = set()

    has_ws_col = "workspace_id" in ai_jobs_cols

    if has_ws_col:
        where_sql = "WHERE (j.workspace_id = ? OR f.workspace_id = ?)"
        count_params: list[Any] = [workspace_id, workspace_id]
        query_params: list[Any] = [workspace_id, workspace_id, limit]
    else:
        where_sql = "WHERE f.workspace_id = ?"
        count_params = [workspace_id]
        query_params = [workspace_id, limit]

    try:
        count_row = connection.execute(
            f"SELECT COUNT(*) FROM ai_jobs j LEFT JOIN ai_flows f ON f.id = j.flow_id {where_sql}",
            count_params,
        ).fetchone()
        total = int(count_row[0]) if count_row else 0
    except Exception:
        total = 0

    sql = f"""
        SELECT j.id, j.task_kind,
               COALESCE(j.selected_route_class, j.requested_route_class, '') AS route_class,
               COALESCE(j.provider_id, '') AS provider_id,
               COALESCE(j.model_id, '') AS model,
               j.status, j.created_at, f.completed_at,
               j.error_type AS error_code
        FROM ai_jobs j
        LEFT JOIN ai_flows f ON f.id = j.flow_id
        {where_sql}
        ORDER BY j.created_at DESC, j.id ASC
        LIMIT ?
    """
    try:
        rows = connection.execute(sql, query_params).fetchall()
    except Exception:
        rows = []

    items = [
        {
            "id": _cap_str(r["id"]),
            "task_type": _cap_str(r["task_kind"]),
            "route_class": _cap_str(r["route_class"]),
            "provider_id": _cap_str(r["provider_id"]),
            "model": _cap_str(r["model"]),
            "status": _cap_str(r["status"]),
            "created_at": _cap_str(r["created_at"]),
            "completed_at": _cap_str(r["completed_at"]) if r["completed_at"] else None,
            "error_code": _cap_str(r["error_code"]) if r["error_code"] else None,
        }
        for r in rows
    ]
    payload = {
        "view": "ai_jobs_recent",
        "workspace_id": workspace_id,
        "count": len(items),
        "total": total,
        "truncated": False,
        "ai_jobs": items,
    }
    return _enforce_payload_bounds(payload, "ai_jobs")


def _handle_table_counts(connection: Any, workspace_id: str) -> dict[str, Any]:
    counts: dict[str, int] = {
        "workspaces": 0,
        "memory_records": 0,
        "literature_sources": 0,
        "literature_entries": 0,
        "ai_threads": 0,
        "ai_jobs": 0,
        "calc_runs": 0,
        "artifacts": 0,
        "project_revisions": 0,
        "project_validations": 0,
    }

    # 1. workspaces
    try:
        row = connection.execute("SELECT COUNT(*) FROM workspaces").fetchone()
        counts["workspaces"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 2. memory_records
    try:
        row = connection.execute(
            """
            SELECT (
                (SELECT COUNT(*) FROM assumptions WHERE workspace_id = ?) +
                (SELECT COUNT(*) FROM parameters WHERE workspace_id = ?) +
                (SELECT COUNT(*) FROM decisions WHERE workspace_id = ?)
            )
            """,
            (workspace_id, workspace_id, workspace_id),
        ).fetchone()
        counts["memory_records"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 3. literature_sources
    try:
        row = connection.execute(
            "SELECT COUNT(*) FROM literature_sources WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        counts["literature_sources"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 4. literature_entries
    try:
        row = connection.execute(
            "SELECT COUNT(*) FROM literature_entries WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        counts["literature_entries"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 5. ai_threads
    try:
        row = connection.execute(
            "SELECT COUNT(*) FROM ai_threads WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        counts["ai_threads"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 6. ai_jobs
    try:
        ai_jobs_cols = {c[1] for c in connection.execute("PRAGMA table_info(ai_jobs)").fetchall()}
        if "workspace_id" in ai_jobs_cols:
            row = connection.execute(
                "SELECT COUNT(*) FROM ai_jobs j LEFT JOIN ai_flows f ON f.id = j.flow_id "
                "WHERE j.workspace_id = ? OR f.workspace_id = ?",
                (workspace_id, workspace_id),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT COUNT(*) FROM ai_jobs j JOIN ai_flows f ON f.id = j.flow_id "
                "WHERE f.workspace_id = ?",
                (workspace_id,),
            ).fetchone()
        counts["ai_jobs"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 7. calc_runs
    try:
        row = connection.execute(
            "SELECT COUNT(*) FROM simulation_runs WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        counts["calc_runs"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 8. artifacts
    try:
        row = connection.execute(
            "SELECT COUNT(*) FROM artifacts WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        counts["artifacts"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 9. project_revisions
    try:
        row = connection.execute(
            "SELECT COUNT(*) FROM project_knowledge_revisions WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        counts["project_revisions"] = int(row[0]) if row else 0
    except Exception:
        pass

    # 10. project_validations
    try:
        row = connection.execute(
            "SELECT COUNT(*) FROM project_knowledge_validation WHERE workspace_id = ?", (workspace_id,)
        ).fetchone()
        counts["project_validations"] = int(row[0]) if row else 0
    except Exception:
        pass

    payload = {
        "view": "table_counts",
        "workspace_id": workspace_id,
        "counts": counts,
        "truncated": False,
    }
    return _enforce_payload_bounds(payload)


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _resolve_project_id(connection: Any, workspace_id: str) -> str | None:
    row = connection.execute(
        "SELECT id FROM workspaces WHERE id = ? AND status != 'design_version'",
        (workspace_id,),
    ).fetchone()
    if row is not None:
        return str(row["id"])
    row = connection.execute(
        "SELECT project_id FROM design_project_versions WHERE data_workspace_id = ?",
        (workspace_id,),
    ).fetchone()
    if row is not None:
        return str(row["project_id"])
    row = connection.execute(
        "SELECT project_id FROM design_project_versions WHERE project_id = ?",
        (workspace_id,),
    ).fetchone()
    if row is not None:
        return str(row["project_id"])
    return None


def _handle_design_versions(
    connection: Any, project_id: str, raw_args: dict[str, Any]
) -> dict[str, Any]:
    min_limit, max_limit, default_limit = _VIEW_LIMIT_BOUNDS["design_versions"]
    limit = raw_args.get("limit", default_limit)

    count_row = connection.execute(
        "SELECT COUNT(*) FROM design_project_versions WHERE project_id = ?",
        (project_id,),
    ).fetchone()
    total = int(count_row[0]) if count_row else 0

    rows = connection.execute(
        """
        SELECT id, label, active, parent_version_id, source_mode, data_workspace_id, created_at
        FROM design_project_versions
        WHERE project_id = ?
        ORDER BY created_at ASC, id ASC
        LIMIT ?
        """,
        (project_id, limit),
    ).fetchall()

    items = []
    for r in rows:
        items.append({
            "id": _cap_str(r["id"]),
            "label": _cap_str(r["label"]),
            "active": bool(r["active"]),
            "parent_version_id": _cap_str(r["parent_version_id"]) if r["parent_version_id"] else None,
            "source_mode": _cap_str(r["source_mode"]) if r["source_mode"] else None,
            "data_workspace_id": _cap_str(r["data_workspace_id"]),
            "created_at": _cap_str(r["created_at"]),
        })

    payload = {
        "view": "design_versions",
        "workspace_id": project_id,
        "count": len(items),
        "total": total,
        "truncated": False,
        "design_versions": items,
    }
    return _enforce_payload_bounds(payload, "design_versions")


def _names_this_workspace(given: str, workspace_id: str) -> bool:
    """The current workspace written by its name: the same one, so no reason to refuse."""
    from app.modules.workspaces.service import get_workspace

    try:
        current = get_workspace(workspace_id)
    except Exception:  # noqa: BLE001 - what cannot be looked up is not the same workspace: the refusal stands
        return False
    return current is not None and given.strip().casefold() == str(current.name).strip().casefold()


def dispatch_knowledge_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    default_error: str,
    *,
    grant: CapabilityGrantRef | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Execute a strictly read-only knowledge SQL read operation for Hermes."""
    if call.capability_id != "jarvis.knowledge_read":
        return None, "capability_denied"

    raw_args = dict(call.arguments)
    raw_args.pop("tool_name", None)
    raw_args.pop("grant_id", None)

    view = raw_args.get("view")
    if not isinstance(view, str) or view not in _ALLOWED_VIEWS:
        return None, "unknown_view"

    allowed_keys = _VIEW_ALLOWED_KEYS[view]
    not_used = [str(key)[:40] for key in raw_args if key not in allowed_keys]
    if not_used and not is_local_route(grant=grant):  # a cloud model does not get to try fields
        return None, "invalid_arguments"
    raw_args = {key: value for key, value in raw_args.items() if key in allowed_keys}

    # Workspace scoping checks
    target_workspace = workspace_id
    requested_workspace = raw_args.get("workspace_id")
    if requested_workspace is not None:
        if not isinstance(requested_workspace, str) or not requested_workspace.strip():
            return None, "invalid_arguments"
        if view != "workspaces" and requested_workspace != workspace_id and not _names_this_workspace(requested_workspace, workspace_id):
            return None, "cross_workspace_denied"
        target_workspace = requested_workspace if view == "workspaces" else workspace_id

    # Bounds validation for limit
    if "limit" in raw_args:
        limit = raw_args["limit"]
        if isinstance(limit, bool) or not isinstance(limit, int):
            return None, "invalid_arguments"
        min_limit, max_limit, _ = _VIEW_LIMIT_BOUNDS[view]
        raw_args["limit"] = min(max(limit, min_limit), max_limit)

    # Type validation for optional string filters
    for str_key in (
        "status", "record_type", "query", "source_id", "calculator_id", "state", "version_id", "draft_id",
    ):
        if str_key in raw_args:
            val = raw_args[str_key]
            if val is not None and not isinstance(val, str):
                return None, "invalid_arguments"

    if "state" in raw_args:
        state_val = raw_args["state"]
        if state_val is not None:
            if not isinstance(state_val, str) or state_val.lower() not in {"raw", "review", "accepted"}:
                return None, "invalid_arguments"

    fmea_ref: str | None = None
    if view in {"fmea_checklist", "regulation_impact"}:
        value = raw_args.get("version_id")
        if not isinstance(value, str) or not value.strip():
            return None, "invalid_arguments"
        prefix = "component:" if view == "fmea_checklist" else "requirement:"
        ref_arg = raw_args.get("node_ref")
        if ref_arg is not None:
            if not isinstance(ref_arg, str) or not ref_arg.startswith(prefix) or not ref_arg[len(prefix):].strip():
                return None, "invalid_arguments"
            fmea_ref = ref_arg[len(prefix):].strip()
        if view == "fmea_checklist" and fmea_ref is None:
            return None, "invalid_arguments"
        if view == "regulation_impact" and fmea_ref is None and not _optional_str(raw_args.get("query")):
            return None, "invalid_arguments"

    node_ref: str | None = None
    if view in {"change_impact", "upstream_levers"}:
        node_ref_arg = raw_args.get("node_ref")
        if not isinstance(node_ref_arg, str) or not node_ref_arg.strip():
            return None, "invalid_arguments"
        node_ref = node_ref_arg.strip()

    design_map_var_id: str | None = None
    if view == "design_map" and "node_ref" in raw_args and raw_args["node_ref"] is not None:
        node_ref_arg = raw_args["node_ref"]
        if not isinstance(node_ref_arg, str) or not node_ref_arg.strip():
            return None, "invalid_arguments"
        cleaned_ref = node_ref_arg.strip()
        if cleaned_ref.startswith("design_variable:"):
            cleaned_ref = cleaned_ref[len("design_variable:"):].strip()
            if not cleaned_ref:
                return None, "invalid_arguments"
        design_map_var_id = cleaned_ref

    if view == "version_diff":
        base_v_arg = raw_args.get("base_version_id")
        target_v_arg = raw_args.get("target_version_id")
        if not isinstance(base_v_arg, str) or not base_v_arg.strip():
            return None, "invalid_arguments"
        if not isinstance(target_v_arg, str) or not target_v_arg.strip():
            return None, "invalid_arguments"

    primary_kpi_request: PrimaryKpiRequest | None = None
    if view == "version_primary_comparison":
        try:
            primary_kpi_request = PrimaryKpiRequest.model_validate({
                "version_ids": raw_args.get("version_ids"),
                "primary_kpi": raw_args.get("primary_kpi"),
                "sense": raw_args.get("sense"),
                "reference_unit": raw_args.get("reference_unit"),
            })
        except ValidationError:
            return None, "invalid_arguments"

    pareto_request: ParetoRequest | None = None
    if view == "version_pareto":
        try:
            pareto_request = ParetoRequest.model_validate(
                {"version_ids": raw_args.get("version_ids"), "objectives": raw_args.get("objectives")})
        except ValidationError:
            return None, "invalid_arguments"

    robustness_request: RobustnessRequest | None = None
    if view == "version_robustness":
        robustness_payload: dict[str, Any] = {}
        query_raw = raw_args.get("query")
        if query_raw is not None:
            if not isinstance(query_raw, str):
                return None, "invalid_arguments"
            if query_raw.strip():
                try:
                    parsed_query = json.loads(query_raw)
                except json.JSONDecodeError:
                    return None, "invalid_arguments"
                if not isinstance(parsed_query, dict):
                    return None, "invalid_arguments"
                robustness_payload.update(parsed_query)
        if "version_ids" in raw_args and "version_ids" not in robustness_payload:
            robustness_payload["version_ids"] = raw_args.get("version_ids")
        try:
            robustness_request = RobustnessRequest.model_validate(robustness_payload)
        except ValidationError:
            return None, "invalid_arguments"

    similarity_request: SimilarityRequest | None = None
    if view == "version_similarity":
        try:
            similarity_request = SimilarityRequest.model_validate({
                "reference_version_id": raw_args.get("reference_version_id"),
                "candidate_version_id": raw_args.get("candidate_version_id"),
                "tolerance": raw_args.get("tolerance", 0.1)})
        except ValidationError:
            return None, "invalid_arguments"

    evidence_version_id: str | None = None
    if view == "evidence_distance" and "version_id" in raw_args:
        v_arg = raw_args["version_id"]
        if v_arg is not None:
            if not isinstance(v_arg, str) or not v_arg.strip():
                return None, "invalid_arguments"
            evidence_version_id = v_arg.strip()

    lf_draft_id: str | None = None
    lf_job_id: str | None = None
    lf_max_points: int = 24
    if view == "limiting_factors":
        d_arg = raw_args.get("draft_id")
        j_arg = raw_args.get("job_id")
        if not isinstance(d_arg, str) or not d_arg.strip():
            return None, "invalid_arguments"
        if not isinstance(j_arg, str) or not j_arg.strip():
            return None, "invalid_arguments"
        lf_draft_id = d_arg.strip()
        lf_job_id = j_arg.strip()
        if "max_points" in raw_args and raw_args["max_points"] is not None:
            mp_arg = raw_args["max_points"]
            if isinstance(mp_arg, bool) or not isinstance(mp_arg, int):
                return None, "invalid_arguments"
            lf_max_points = max(2, min(100, mp_arg))

    fp_draft_id: str | None = None
    fp_run_id: str | None = None
    if view in {"flowsheet_profiles", "balance_closure"}:
        d_arg = raw_args.get("draft_id")
        j_arg = raw_args.get("job_id")
        if not isinstance(d_arg, str) or not d_arg.strip():
            return None, "invalid_arguments"
        if not isinstance(j_arg, str) or not j_arg.strip():
            return None, "invalid_arguments"
        fp_draft_id = d_arg.strip()
        fp_run_id = j_arg.strip()

    scan_draft_id: str | None = None
    if view == "limiting_scan":
        d_arg = raw_args.get("draft_id")
        if not isinstance(d_arg, str) or not d_arg.strip():
            return None, "invalid_arguments"
        scan_draft_id = d_arg.strip()

    runtime_solver_kind: str | None = None
    runtime_physics_key: str | None = None
    runtime_target_size: float | None = None
    if view == "runtime_estimate":
        solver_arg = raw_args.get("solver_kind")
        if not isinstance(solver_arg, str) or solver_arg not in SUPPORTED_SOLVER_KINDS:
            return None, "invalid_arguments"
        runtime_solver_kind = solver_arg
        if "physics_key" in raw_args and raw_args["physics_key"] is not None:
            pk_arg = raw_args["physics_key"]
            if not isinstance(pk_arg, str):
                return None, "invalid_arguments"
            runtime_physics_key = pk_arg.strip() or None
        if "target_size" in raw_args and raw_args["target_size"] is not None:
            ts_arg = raw_args["target_size"]
            if (
                isinstance(ts_arg, bool)
                or not isinstance(ts_arg, (int, float))
                or not math.isfinite(float(ts_arg))
                or float(ts_arg) <= 0.0
            ):
                return None, "invalid_arguments"
            runtime_target_size = float(ts_arg)

    elasticity_mode: str | None = None
    elasticity_req: ElasticitySweepRequest | None = None
    if view == "parameter_elasticity":
        ref_arg = raw_args.get("node_ref")
        if ref_arg is None or (isinstance(ref_arg, str) and not ref_arg.strip()):
            elasticity_mode = "catalog"
        else:
            if not isinstance(ref_arg, str):
                return None, "invalid_arguments"
            card_id = ref_arg.strip()
            query_arg = raw_args.get("query")
            if not isinstance(query_arg, str) or not query_arg.strip():
                return None, "invalid_arguments"
            tokens = [part.strip() for part in query_arg.split(";") if part.strip()]
            if not tokens:
                return None, "invalid_arguments"
            sweep_param = tokens[0]
            limit_arg = raw_args.get("limit")
            num_points = 5
            if limit_arg is not None:
                if isinstance(limit_arg, bool) or not isinstance(limit_arg, int):
                    return None, "invalid_arguments"
                num_points = max(3, min(15, limit_arg))
            resolved_id = bench_cards.CARD_ALIASES.get(card_id, card_id)
            card_obj = bench_cards.CARD_BY_ID.get(resolved_id)
            option_names = {o.name for o in card_obj.options} if card_obj is not None else set()
            min_factor = 0.5
            max_factor = 2.0
            base_inputs: dict[str, float] = {}
            options: dict[str, str] = {}
            try:
                for token in tokens[1:]:
                    if "=" not in token:
                        return None, "invalid_arguments"
                    key, val = (p.strip() for p in token.split("=", 1))
                    if not key or not val:
                        return None, "invalid_arguments"
                    if key == "min_factor":
                        min_factor = float(val)
                    elif key == "max_factor":
                        max_factor = float(val)
                    elif key in option_names:
                        options[key] = val
                    else:
                        base_inputs[key] = float(val)
                elasticity_req = ElasticitySweepRequest(
                    card_id=card_id,
                    sweep_parameter=sweep_param,
                    base_inputs=base_inputs,
                    options=options,
                    min_factor=min_factor,
                    max_factor=max_factor,
                    num_points=num_points,
                )
            except (ValueError, ValidationError):
                return None, "invalid_arguments"
            elasticity_mode = "sweep"

    home_str = str(Path.home())

    with open_sqlite_connection(read_only=True) as connection:
        connection.execute("PRAGMA query_only = ON")

        if view == "workspaces":
            result = _handle_workspaces(connection, raw_args)
        elif view == "memory_records":
            result = _handle_memory_records(connection, target_workspace, raw_args)
        elif view == "literature_sources":
            result = _handle_literature_sources(connection, target_workspace, raw_args)
        elif view == "literature_entries":
            result = _handle_literature_entries(connection, target_workspace, raw_args)
        elif view == "project_revisions":
            result = _handle_project_revisions(connection, target_workspace, raw_args)
        elif view == "design_map":
            if design_map_var_id is None:
                try:
                    map_obj = pk_design_map.get_design_map(connection, target_workspace)
                except ProjectKnowledgeError as exc:
                    if exc.code == "workspace_not_found":
                        return None, "not_found"
                    return None, default_error
                dumped = map_obj.model_dump(mode="json")
                vars_all = dumped.get("variables", [])
                reqs_all = dumped.get("requirements", [])
                decs_all = dumped.get("decisions", [])
                cpls_all = dumped.get("couplings", [])
                dang_all = dumped.get("dangling_couplings", [])
                truncated = (
                    len(vars_all) > 100
                    or len(cpls_all) > 200
                    or len(dang_all) > 200
                    or len(reqs_all) > 200
                    or len(decs_all) > 200
                )
                dumped["variables"] = vars_all[:100]
                dumped["couplings"] = cpls_all[:200]
                dumped["dangling_couplings"] = dang_all[:200]
                dumped["requirements"] = reqs_all[:200]
                dumped["decisions"] = decs_all[:200]
                dumped["view"] = "design_map"
                dumped["truncated"] = truncated
                result = dumped
            else:
                try:
                    prop_obj = pk_design_map.get_variable_propagation(
                        connection, target_workspace, design_map_var_id
                    )
                except ProjectKnowledgeError as exc:
                    if exc.code in {"workspace_not_found", "design_variable_not_found"}:
                        return None, "not_found"
                    return None, default_error
                dumped = prop_obj.model_dump(mode="json")
                reached_all = dumped.get("reached", [])
                decs_all = dumped.get("linked_decisions", [])
                dang_all = dumped.get("dangling_couplings", [])
                truncated = len(reached_all) > 200 or len(decs_all) > 200 or len(dang_all) > 200
                dumped["reached"] = reached_all[:200]
                dumped["linked_decisions"] = decs_all[:200]
                dumped["dangling_couplings"] = dang_all[:200]
                dumped["view"] = "design_map"
                dumped["truncated"] = truncated
                result = dumped
        elif view == "blocker_coverage":
            raw_article = raw_args.get("query")
            article_filter = (
                raw_article.strip()
                if isinstance(raw_article, str) and raw_article.strip()
                else None
            )
            try:
                bc_obj = pk_blocker_coverage.get_blocker_coverage_map(
                    connection, target_workspace, test_article=article_filter
                )
            except pk_blocker_coverage.BlockerCoverageError as exc:
                if exc.code == "workspace_not_found":
                    return None, "not_found"
                return None, default_error
            dumped = bc_obj.model_dump(mode="json")
            dumped["view"] = "blocker_coverage"
            blockers_all = dumped.get("blockers", [])
            kpis_all = dumped.get("kpis", [])
            truncated = len(blockers_all) > 100 or len(kpis_all) > 100
            dumped["blockers"] = blockers_all[:100]
            dumped["kpis"] = kpis_all[:100]
            dumped["available_evidence"] = (dumped.get("available_evidence") or [])[:50]
            dumped["truncated"] = truncated
            result = dumped
        elif view == "calc_runs":
            result = _handle_calc_runs(connection, target_workspace, raw_args)
        elif view == "simulation_reports":
            try:
                result = _handle_simulation_reports(target_workspace, raw_args)
            except simulation_reports.SimulationReportError:
                return None, "not_found"
        elif view == "ai_jobs_recent":
            result = _handle_ai_jobs_recent(connection, target_workspace, raw_args)
        elif view == "table_counts":
            result = _handle_table_counts(connection, target_workspace)
        elif view == "design_versions":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            result = _handle_design_versions(connection, resolved_proj, raw_args)
        elif view == "kpi_preferences":
            try:
                resolved_proj = kpi_preferences.resolve_design_project_id(connection, target_workspace)
            except kpi_preferences.DesignProjectNotFoundError:
                return None, "not_found"
            raw_limit = raw_args.get("limit")
            limit = raw_limit if isinstance(raw_limit, int) else _VIEW_LIMIT_BOUNDS["kpi_preferences"][2]
            curr = kpi_preferences.current(resolved_proj, connection=connection)
            hist = kpi_preferences.history(resolved_proj, limit=limit, connection=connection)
            result = {
                "view": "kpi_preferences",
                "workspace_id": target_workspace,
                "project_id": resolved_proj,
                "current": curr.model_dump(mode="json") if curr is not None else None,
                "history": [item.model_dump(mode="json") for item in hist],
                "count": len(hist),
                "truncated": False,
            }
        elif view == "version_diff":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            assert isinstance(base_v_arg, str) and isinstance(target_v_arg, str)
            base_v = base_v_arg.strip()
            target_v = target_v_arg.strip()
            b_check = connection.execute(
                "SELECT id FROM design_project_versions WHERE id = ? AND project_id = ?",
                (base_v, resolved_proj),
            ).fetchone()
            t_check = connection.execute(
                "SELECT id FROM design_project_versions WHERE id = ? AND project_id = ?",
                (target_v, resolved_proj),
            ).fetchone()
            if b_check is None or t_check is None:
                return None, "not_found"
            try:
                diff_obj = diff_design_versions(connection, resolved_proj, base_v, target_v)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None, "not_found"
                return None, default_error
            result = diff_obj.model_dump(mode="json")
            result["view"] = "version_diff"
            result["workspace_id"] = target_workspace
            result["truncated"] = False
        elif view == "version_primary_comparison":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            assert primary_kpi_request is not None
            try:
                result = primary_kpi_for_project(connection, resolved_proj, primary_kpi_request)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None, "not_found"
                return None, "invalid_arguments" if exc.status_code == 422 else default_error
            result["view"] = "version_primary_comparison"
            result["workspace_id"] = target_workspace
            result["truncated"] = False
        elif view == "version_pareto":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            assert pareto_request is not None
            try:
                objectives_payload = (
                    [o.model_dump() for o in pareto_request.objectives]
                    if pareto_request.objectives is not None
                    else None
                )
                result = pareto_for_project(connection, resolved_proj, pareto_request.version_ids, objectives_payload)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None, "not_found"
                return None, default_error
            result["view"] = "version_pareto"
            result["workspace_id"] = target_workspace
            result["truncated"] = False
        elif view == "version_robustness":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            assert robustness_request is not None
            try:
                result = robustness_for_project(connection, resolved_proj, robustness_request)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None, "not_found"
                return None, "invalid_arguments" if exc.status_code == 422 else default_error
            result["view"] = "version_robustness"
            result["workspace_id"] = target_workspace
            result["truncated"] = False
        elif view == "version_similarity":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            assert similarity_request is not None
            try:
                result = compare_versions(connection, resolved_proj, similarity_request)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None, "not_found"
                return None, "invalid_arguments" if exc.status_code == 422 else default_error
            result["view"] = "version_similarity"
            result["workspace_id"] = target_workspace
            result["truncated"] = False
        elif view == "evidence_distance":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            try:
                result = evidence_distance_for_version(connection, resolved_proj, evidence_version_id)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None, "not_found"
                return None, default_error
            result["view"] = "evidence_distance"
            result["workspace_id"] = target_workspace
            result["truncated"] = False
        elif view == "fmea_checklist":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            try:
                result = component_fmea_and_regulations(
                    connection,
                    resolved_proj,
                    str(raw_args["version_id"]),
                    str(fmea_ref),
                )
            except LookupError:
                return None, "not_found"
            except ValueError:
                return None, "invalid_arguments"
            result["view"] = "fmea_checklist"
            result["workspace_id"] = target_workspace
            result["truncated"] = False
        elif view == "regulation_impact":
            resolved_proj = _resolve_project_id(connection, target_workspace)
            if resolved_proj is None:
                return None, "not_found"
            try:
                result = regulation_impact(
                    connection,
                    resolved_proj,
                    str(raw_args["version_id"]),
                    requirement_id=fmea_ref,
                    rule_text=_optional_str(raw_args.get("query")),
                )
            except LookupError:
                return None, "not_found"
            except ValueError:
                return None, "invalid_arguments"
            result["view"] = "regulation_impact"
            result["workspace_id"] = target_workspace
            result["truncated"] = False
        elif view == "limiting_factors":
            assert lf_draft_id is not None and lf_job_id is not None
            try:
                input_payload = dynamic_jobs.read_input(target_workspace, lf_draft_id, lf_job_id)
                manifest = dynamic_jobs.read_manifest(target_workspace, lf_draft_id, lf_job_id)
                channels = [name for name in manifest.get("channels", {}) if name != "t_s"]
                arrays = dynamic_jobs.read_full_channels(target_workspace, lf_draft_id, lf_job_id, channels)
            except dynamic_jobs.DynamicJobError as exc:
                if exc.status == 404:
                    return None, "not_found"
                if exc.status == 409 and exc.code == "RUN_NOT_SUCCEEDED":
                    return None, "run_not_succeeded"
                return None, default_error
            result = limiting_factors.analyse_run(input_payload, arrays, max_points=lf_max_points)
            result["view"] = "limiting_factors"
            result["workspace_id"] = target_workspace
            result["draft_id"] = lf_draft_id
            result["job_id"] = lf_job_id
            result["scenario_id"] = str(input_payload.get("scenario_id", ""))
            result["truncated"] = False
        elif view == "flowsheet_profiles":
            assert fp_draft_id is not None and fp_run_id is not None
            try:
                result = segment_profiles.run_profiles(target_workspace, fp_draft_id, fp_run_id)
            except draft.DraftError as exc:
                if exc.status == 404:
                    return None, "not_found"
                return None, default_error
            result["view"] = "flowsheet_profiles"
            result["workspace_id"] = target_workspace
            result["draft_id"] = fp_draft_id
            result["job_id"] = fp_run_id
            result["truncated"] = False
        elif view == "balance_closure":
            assert fp_draft_id is not None and fp_run_id is not None
            try:
                result = balance_closure.draft_run_balance_closure(target_workspace, fp_draft_id, fp_run_id)
            except draft.DraftError as exc:
                if exc.status != 404:
                    return None, default_error
                try:
                    result = balance_closure.dynamic_run_balance_closure(target_workspace, fp_draft_id, fp_run_id)
                except dynamic_jobs.DynamicJobError as dyn_exc:
                    if dyn_exc.status == 404:
                        return None, "not_found"
                    if dyn_exc.status == 409 and dyn_exc.code == "RUN_NOT_SUCCEEDED":
                        return None, "run_not_succeeded"
                    return None, default_error
            result["view"] = "balance_closure"
            result["workspace_id"] = target_workspace
            result["draft_id"] = fp_draft_id
            result["job_id"] = fp_run_id
            result["truncated"] = False
        elif view == "limiting_scan":
            assert scan_draft_id is not None
            try:
                result = quick_bounds.limiting_scan(target_workspace, scan_draft_id)
            except draft.DraftError as exc:
                if exc.status == 404:
                    return None, "not_found"
                return None, default_error
            result["view"] = "limiting_scan"
            result["truncated"] = False
        elif view == "site_delta":
            site_draft_id = _optional_str(raw_args.get("draft_id"))
            raw_query = _optional_str(raw_args.get("query"))
            baseline_id: str | None = None
            candidate_id: str | None = None
            if raw_query is not None:
                parsed: dict[str, str] = {}
                for part in raw_query.split(";"):
                    chunk = part.strip()
                    if not chunk or "=" not in chunk:
                        return None, "invalid_arguments"
                    k, v = chunk.split("=", 1)
                    parsed[k.strip()] = v.strip()
                baseline_id = parsed.get("baseline") or None
                candidate_id = parsed.get("candidate") or None
                if not baseline_id or not candidate_id:
                    return None, "invalid_arguments"
            else:
                try:
                    listed = env_profiles.list_profiles(target_workspace)
                except env_profiles.EnvironmentNotFound:
                    return None, "not_found"
                if len(listed) < 2:
                    result = {
                        "view": "site_delta",
                        "workspace_id": target_workspace,
                        "status": "refused",
                        "code": "too_few_profiles",
                        "reason": "At least two environment profiles are required to compare.",
                        "truncated": False,
                    }
                else:
                    candidate_id = str(listed[0]["profile_id"])
                    baseline_id = str(listed[1]["profile_id"])
            if baseline_id is not None and candidate_id is not None:
                try:
                    result = env_site_compare.compare_site_profiles(
                        target_workspace,
                        baseline_id,
                        candidate_id,
                        draft_id=site_draft_id,
                    )
                except HTTPException as exc:
                    if exc.status_code == 422:
                        detail = exc.detail.get("error") if isinstance(exc.detail, dict) else str(exc.detail)
                        result = {
                            "view": "site_delta",
                            "workspace_id": target_workspace,
                            "status": "refused",
                            "code": "invalid_comparison",
                            "reason": str(detail),
                            "truncated": False,
                        }
                    elif exc.status_code == 404:
                        return None, "not_found"
                    else:
                        return None, default_error
                except env_profiles.EnvironmentNotFound:
                    return None, "not_found"
                except env_profiles.EnvironmentProfileError:
                    return None, "invalid_arguments"
                else:
                    result["view"] = "site_delta"
                    result["truncated"] = False
        elif view == "change_impact":
            assert node_ref is not None
            try:
                impact = preview_change_impact_from_connection(connection, target_workspace, node_ref)
                result = impact.model_dump(mode="json")
            except FlowsheetError as exc:
                if exc.code in {"flowsheet_node_not_found", "flowsheet_workspace_not_found"}:
                    return None, "node_not_found"
                if exc.code == "flowsheet_ref_invalid":
                    return None, "invalid_arguments"
                return None, default_error
            except FreshnessError:
                return None, default_error
        elif view == "upstream_levers":
            assert node_ref is not None
            try:
                levers = find_upstream_levers_from_connection(connection, target_workspace, node_ref)
                result = levers.model_dump(mode="json")
            except FlowsheetError as exc:
                if exc.code in {"flowsheet_node_not_found", "flowsheet_workspace_not_found"}:
                    return None, "node_not_found"
                if exc.code == "flowsheet_ref_invalid":
                    return None, "invalid_arguments"
                return None, default_error
            except FreshnessError:
                return None, default_error
        elif view == "economics_summary":
            try:
                econ_resp = get_workspace_economics_response(connection, target_workspace)
            except HTTPException as exc:
                if exc.status_code == 404:
                    return None, "not_found"
                return None, default_error
            except (OSError, ValueError):
                # An unreadable or invalid model.json is a tool error, not a crash.
                return None, default_error
            result = econ_resp.evaluation.model_dump(mode="json")
            result["view"] = "economics_summary"
            result["workspace_id"] = target_workspace
            result["updated_at"] = econ_resp.updated_at
            result["truncated"] = False
        elif view == "runtime_estimate":
            assert runtime_solver_kind is not None
            result = estimate_runtime(
                connection,
                target_workspace,
                runtime_solver_kind,
                physics_key=runtime_physics_key,
                target_size=runtime_target_size,
            )
            result["view"] = "runtime_estimate"
            result["truncated"] = False
        elif view == "parameter_elasticity":
            if elasticity_mode == "catalog":
                result = {
                    "view": "parameter_elasticity",
                    "mode": "catalog",
                    "workspace_id": target_workspace,
                    "cards": list_sweepable_cards(),
                    "truncated": False,
                }
            else:
                assert elasticity_req is not None
                try:
                    sweep_resp = run_elasticity_sweep(target_workspace, elasticity_req)
                except ValueError:
                    return None, "invalid_arguments"
                result = sweep_resp.model_dump(
                    mode="json",
                    exclude={"points": {"__all__": {"outputs", "output_units"}}},
                )
                result["view"] = "parameter_elasticity"
                result["mode"] = "sweep"
                result["workspace_id"] = target_workspace
                result["truncated"] = False
        elif view == "engineering_heuristics":
            raw_limit = raw_args.get("limit", 5)
            heuristics_limit = raw_limit if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) else 5
            heuristics_query = _optional_str(raw_args.get("query")) or ""
            result = search_heuristics(
                connection,
                query=heuristics_query,
                workspace_id=target_workspace,
                limit=heuristics_limit,
            )
            result["view"] = "engineering_heuristics"
            result["truncated"] = False
        elif view == "bio_models":
            from app.modules.bio_models import service as bio_service

            if not target_workspace:
                return None, "missing_workspace"
            raw_limit = raw_args.get("limit", 50)
            bio_limit = raw_limit if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit > 0 else 50
            try:
                sets = bio_service.list_sets(target_workspace)[:bio_limit]
                cards = bio_service.list_cards(target_workspace)[:bio_limit]
            except bio_service.BioModelError as exc:
                if exc.status == 404:
                    return None, "not_found"
                return None, "invalid_arguments" if exc.status == 422 else default_error
            result = {
                "view": "bio_models",
                "workspace_id": target_workspace,
                "parameter_sets": [
                    {
                        "id": item.get("id"),
                        "name": item.get("name"),
                        "species": item.get("species"),
                        "strain": item.get("strain"),
                        "revision": item.get("revision"),
                        "digest": item.get("digest"),
                        "quantity_limits": item.get("quantity_limits") or {},
                        "values": item.get("values") or {},
                    }
                    for item in sets
                ],
                "cards": [
                    {
                        "id": card.get("id"),
                        "name": card.get("name"),
                        "revision": card.get("revision"),
                        "digest": card.get("digest"),
                        "parameter_set_id": card.get("parameter_set_id"),
                        "parameter_set_revision": card.get("parameter_set_revision"),
                        "parameter_set_digest": card.get("parameter_set_digest"),
                        "n_source": card.get("n_source"),
                        "factors": card.get("factors") or {},
                    }
                    for card in cards
                ],
                "truncated": False,
            }
        else:
            return None, "unknown_view"

    if view in {"table_counts", "economics_summary", "kpi_preferences", "version_diff", "version_primary_comparison",
                "version_pareto", "version_robustness",
                "version_similarity", "evidence_distance", "fmea_checklist", "regulation_impact",
                "limiting_factors", "runtime_estimate", "parameter_elasticity", "flowsheet_profiles",
                "balance_closure", "limiting_scan", "site_delta", "bio_models", "design_map",
                "blocker_coverage"}:
        items_key = None
    elif view == "ai_jobs_recent":
        items_key = "ai_jobs"
    elif view == "change_impact":
        items_key = "affected_nodes"
    elif view == "upstream_levers":
        items_key = "levers"
    elif view == "engineering_heuristics":
        items_key = "items"
    else:
        items_key = view
    raw_items = result.get(items_key, []) if items_key and isinstance(result, dict) else []
    scrubbed = _scrub_value(result, home_str)

    is_local = is_local_route(grant=grant)
    if not is_local and isinstance(scrubbed, dict):
        mode = resolve_cloud_ip_mode()
        if items_key and isinstance(scrubbed.get(items_key), list):
            kept_items = []
            withheld_count = 0
            for raw_item, item in zip(raw_items, scrubbed[items_key], strict=True):
                if mode == CLOUD_IP_MODE_NO_CLOUD:
                    raw_allowed, _, _ = sanitize_record(raw_item, mode)
                    if not raw_allowed:
                        withheld_count += 1
                        continue
                allowed, out_item, _ = sanitize_record(item, mode)
                if allowed:
                    kept_items.append(out_item)
                else:
                    withheld_count += 1
            scrubbed[items_key] = kept_items
            scrubbed["count"] = len(kept_items)
            if items_key == "affected_nodes":
                scrubbed["affected_count"] = len(kept_items)
            elif items_key == "levers":
                scrubbed["lever_count"] = len(kept_items)
            scrubbed["withheld_count"] = withheld_count
            scrubbed["egress_mode"] = mode
            if mode == CLOUD_IP_MODE_SANITIZED:
                scrubbed["sanitized"] = True
            if withheld_count > 0:
                reason_code = ("egress_pack_blocked" if mode == CLOUD_IP_MODE_NO_CLOUD
                               else "egress_sanitization_required")
                log_cloud_boundary_event(
                    tool_name="jarvis_knowledge_read",
                    op=view,
                    egress_mode=mode,
                    withheld_count=withheld_count,
                    reason_code=reason_code,
                    workspace_id=target_workspace,
                )
        elif view in {"economics_summary", "evidence_distance", "limiting_factors", "runtime_estimate"}:
            if view == "evidence_distance":
                list_keys: tuple[str, ...] = ("units", "invalid_parameters")
                text_keys: tuple[str, ...] = ("message", "version_label")
            elif view == "limiting_factors":
                list_keys = ("units", "skipped_units")
                text_keys = ("headline", "scenario_id")
            elif view == "runtime_estimate":
                list_keys = ()
                text_keys = ("message", "physics_key")
            else:
                list_keys = (
                    "capex_breakdown",
                    "opex_breakdown",
                    "capex_hotspots",
                    "opex_hotspots",
                    "opex_subcategory_hotspots",
                    "annualized_hotspots",
                    "missing_items",
                )
                text_keys = ("headline", "hotspot_summary")
            withheld_count = 0
            for list_key in list_keys:
                if not isinstance(scrubbed.get(list_key), list):
                    continue
                raw_list = result.get(list_key, []) if isinstance(result, dict) else []
                kept_list = []
                for raw_item, item in zip(raw_list, scrubbed[list_key], strict=True):
                    if not isinstance(item, dict):
                        kept_list.append(item)
                        continue
                    if mode == CLOUD_IP_MODE_NO_CLOUD and isinstance(raw_item, dict):
                        raw_allowed, _, _ = sanitize_record(raw_item, mode)
                        if not raw_allowed:
                            withheld_count += 1
                            continue
                    allowed, out_item, _ = sanitize_record(item, mode)
                    if allowed:
                        kept_list.append(out_item)
                    else:
                        withheld_count += 1
                scrubbed[list_key] = kept_list
            for text_key in text_keys:
                raw_text = result.get(text_key) if isinstance(result, dict) else None
                cur_text = scrubbed.get(text_key)
                if isinstance(cur_text, str):
                    if mode == CLOUD_IP_MODE_NO_CLOUD and isinstance(raw_text, str):
                        raw_ok, _, _ = sanitize_record({"text": raw_text}, mode)
                        if not raw_ok:
                            scrubbed[text_key] = "[REDACTED]"
                            withheld_count += 1
                            continue
                    ok, out_rec, _ = sanitize_record({"text": cur_text}, mode)
                    if ok:
                        scrubbed[text_key] = out_rec.get("text", cur_text)
                    else:
                        scrubbed[text_key] = "[REDACTED]"
                        withheld_count += 1
            scrubbed["withheld_count"] = withheld_count
            scrubbed["egress_mode"] = mode
            if mode == CLOUD_IP_MODE_SANITIZED:
                scrubbed["sanitized"] = True
            if withheld_count > 0:
                reason_code = (
                    "egress_pack_blocked"
                    if mode == CLOUD_IP_MODE_NO_CLOUD
                    else "egress_sanitization_required"
                )
                log_cloud_boundary_event(
                    tool_name="jarvis_knowledge_read",
                    op=view,
                    egress_mode=mode,
                    withheld_count=withheld_count,
                    reason_code=reason_code,
                    workspace_id=target_workspace,
                )
        elif view == "version_diff":
            diff_list_keys = (
                "parameters_added",
                "parameters_removed",
                "parameters_changed",
                "components_added",
                "components_removed",
                "components_changed",
                "units_added",
                "units_removed",
                "unit_params_changed",
                "results_added",
                "results_removed",
                "results_changed",
                "validations_added",
                "validations_removed",
                "validations_changed",
            )
            withheld_count = 0
            counts_obj = scrubbed.get("counts")
            for list_key in diff_list_keys:
                if not isinstance(scrubbed.get(list_key), list):
                    continue
                raw_list = result.get(list_key, []) if isinstance(result, dict) else []
                kept_list = []
                for raw_item, item in zip(raw_list, scrubbed[list_key], strict=True):
                    is_str_item = isinstance(item, str)
                    raw_rec = {"text": raw_item} if isinstance(raw_item, str) else raw_item
                    rec = {"text": item} if is_str_item else item
                    if not isinstance(rec, dict):
                        kept_list.append(item)
                        continue
                    if mode == CLOUD_IP_MODE_NO_CLOUD and isinstance(raw_rec, dict):
                        raw_allowed, _, _ = sanitize_record(raw_rec, mode)
                        if not raw_allowed:
                            withheld_count += 1
                            continue
                    allowed, out_item, _ = sanitize_record(rec, mode)
                    if allowed:
                        kept_list.append(out_item.get("text", item) if is_str_item else out_item)
                    else:
                        withheld_count += 1
                scrubbed[list_key] = kept_list
                if isinstance(counts_obj, dict) and list_key in counts_obj:
                    counts_obj[list_key] = len(kept_list)
            scrubbed["withheld_count"] = withheld_count
            scrubbed["egress_mode"] = mode
            if mode == CLOUD_IP_MODE_SANITIZED:
                scrubbed["sanitized"] = True
            if withheld_count > 0:
                reason_code = (
                    "egress_pack_blocked"
                    if mode == CLOUD_IP_MODE_NO_CLOUD
                    else "egress_sanitization_required"
                )
                log_cloud_boundary_event(
                    tool_name="jarvis_knowledge_read",
                    op=view,
                    egress_mode=mode,
                    withheld_count=withheld_count,
                    reason_code=reason_code,
                    workspace_id=target_workspace,
                )
        elif view in {"kpi_preferences", "fmea_checklist", "regulation_impact", "parameter_elasticity", "bio_models",
                      "flowsheet_profiles", "balance_closure", "limiting_scan", "site_delta", "design_map",
                      "blocker_coverage"}:
            # A card pins a parameter set. Refuse the whole view if any part is
            # blocked, so the remaining cards cannot appear complete or valid.
            if view == "bio_models" and mode == CLOUD_IP_MODE_NO_CLOUD:
                raw_text = json.dumps(result, ensure_ascii=False)
                allowed, _, record_reason = sanitize_record({"payload": raw_text}, mode)
                pack_term_present = any(
                    re.search(rf"\b{re.escape(term)}\b", raw_text, re.I)
                    for term in packs.sensitivity_terms()
                )
                if allowed and (sanitize_text(raw_text) != raw_text or pack_term_present):
                    allowed, record_reason = False, "egress_pack_blocked"
                safe_result = scrubbed
            else:
                allowed, safe_result, record_reason = sanitize_record(scrubbed, mode)
                if view == "bio_models" and allowed:
                    safe_text = json.dumps(safe_result, ensure_ascii=False)
                    pack_term_present = any(
                        re.search(rf"\b{re.escape(term)}\b", safe_text, re.I)
                        for term in packs.sensitivity_terms()
                    )
                    if (sanitize_text(safe_text) != safe_text
                            or check_sensitivity_floor(safe_text) in {"S2", "S3", "S4"}
                            or pack_term_present):
                        allowed, record_reason = False, "egress_sanitization_required"
            if not allowed:
                log_cloud_boundary_event(
                    tool_name="jarvis_knowledge_read",
                    op=view,
                    egress_mode=mode,
                    withheld_count=1,
                    reason_code=record_reason or "egress_pack_blocked",
                    workspace_id=target_workspace,
                )
                return None, record_reason or default_error
            scrubbed = safe_result
            scrubbed["withheld_count"] = 0
            scrubbed["egress_mode"] = mode
            if mode == CLOUD_IP_MODE_SANITIZED:
                scrubbed["sanitized"] = True
        else:
            scrubbed["withheld_count"] = 0
            scrubbed["egress_mode"] = mode
            if mode == CLOUD_IP_MODE_SANITIZED:
                scrubbed["sanitized"] = True

    if isinstance(scrubbed, dict):
        scrubbed = _enforce_payload_bounds(scrubbed, items_key)
        if view == "bio_models" and not is_local and "egress_mode" not in scrubbed:
            # The size-limit fallback replaces the payload; keep its cloud
            # disclosure metadata alongside truncated=True.
            scrubbed["withheld_count"] = 0
            scrubbed["egress_mode"] = mode
            if mode == CLOUD_IP_MODE_SANITIZED:
                scrubbed["sanitized"] = True
    if not_used:  # a filter that did not filter is said, or the answer reads as if it had
        scrubbed["not_used"] = f"{view} does not take {', '.join(not_used[:5])}: the answer is not filtered by it"
    return scrubbed, default_error
