"""Deterministic blocker coverage map, live evidence resolution, KPI estimates, and undo (Spec 479)."""
from __future__ import annotations

import json
import math
import re
import sqlite3
from collections.abc import Sequence
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.core.paths import build_paths
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.events.service import utc_now
from app.modules.process_stack import discriminating_experiment, draft, dynamic_jobs, quick_bounds
from app.modules.workspaces import kpi_preferences

BlockerPriority = Literal["fundamental", "high", "normal"]
BlockerStatus = Literal["open", "settled_by_test"]
KpiCategory = Literal["productivity", "resistance_durability", "cost", "other"]
ResidualDoubtKind = Literal[
    "none",
    "missing_data",
    "outside_validity",
    "unvalidated",
    "unmodeled_physics",
    "other",
]
WrittenBy = Literal["user", "assistant"]
LifecycleState = Literal["live", "retired"]
EvidenceKind = Literal["cfd_pipe_run", "dynamic_run", "steady_run", "quick_bounds", "literature_note"]
EvidenceReliability = Literal["usable", "partial", "missing_data", "not_usable", "literature_only"]
CoverageLevel = Literal["uncovered", "missing_data", "partial", "covered", "settled_by_test"]
RecommendedNextAction = Literal[
    "run_simulation",
    "supply_missing_data",
    "attach_validation_case",
    "plan_physical_measurement",
    "settled",
]
KpiEstimateState = Literal["present", "missing"]
UndoEntityKind = Literal["blocker", "coverage_link", "measurement"]
UndoActionKind = Literal["create", "update", "retire"]

KPI_CATEGORY_ORDER: tuple[KpiCategory, ...] = (
    "productivity",
    "resistance_durability",
    "cost",
    "other",
)
_PRIORITY_RANK: dict[str, int] = {"fundamental": 0, "high": 1, "normal": 2}
_COVERAGE_RANK: dict[str, int] = {
    "uncovered": 0,
    "missing_data": 1,
    "partial": 2,
    "covered": 3,
    "settled_by_test": 4,
}
_KPI_ORDER_RANK: dict[str, int] = {cat: idx for idx, cat in enumerate(KPI_CATEGORY_ORDER)}
DEFAULT_TEST_ARTICLES: tuple[str, ...] = ("prototype", "pilot", "plant", "component")
_SAFE_COMPONENT_ID_RE = re.compile(r"\A[A-Za-z0-9_.-]{1,128}\Z")


def _is_safe_component_id(component_id: str) -> bool:
    if component_id in {".", ".."}:
        return False
    if "\x00" in component_id or "/" in component_id or "\\" in component_id:
        return False
    return bool(_SAFE_COMPONENT_ID_RE.fullmatch(component_id))


class BlockerCoverageError(ValueError):
    """Typed domain error raised by blocker coverage operations."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class LiveEvidenceResolution(BaseModel):
    reliability: EvidenceReliability
    owner_state: str
    quality_label: str | None = None
    coverage_status: str | None = None
    unmodeled: list[str] = Field(default_factory=list)
    case_manifest_digest: str | None = None
    binding_constraint: str | None = None
    utilisation: float | None = None
    missing_inputs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    detail: str


class BlockerCoverageLinkRead(BaseModel):
    id: str
    workspace_id: str
    blocker_id: str
    evidence_kind: EvidenceKind
    component_id: str | None = None
    draft_id: str | None = None
    run_id: str | None = None
    validation_case_ref: str | None = None
    summary_note: str | None = None
    written_by: WrittenBy
    lifecycle_state: LifecycleState
    active_undo_token: str | None = None
    created_at: str
    updated_at: str
    resolved: LiveEvidenceResolution


class BlockerMeasurementRead(BaseModel):
    id: str
    workspace_id: str
    blocker_id: str
    sensor_or_channel: str
    measurement_point: str | None = None
    duration_note: str | None = None
    rationale: str | None = None
    discriminating_score: float | None = None
    discriminating_job_ids: list[str] = Field(default_factory=list)
    written_by: WrittenBy
    lifecycle_state: LifecycleState
    active_undo_token: str | None = None
    created_at: str
    updated_at: str


class DesignBlockerRead(BaseModel):
    id: str
    workspace_id: str
    title: str
    description: str | None = None
    test_article: str
    priority: BlockerPriority
    status: BlockerStatus
    linked_variable_id: str | None = None
    linked_variable_name: str | None = None
    linked_requirement_id: str | None = None
    linked_requirement_statement: str | None = None
    kpi_category: KpiCategory
    kpi_name: str | None = None
    kpi_estimate_value: float | None = None
    kpi_estimate_min: float | None = None
    kpi_estimate_max: float | None = None
    kpi_estimate_unit: str | None = None
    kpi_estimate_source: str | None = None
    residual_doubt_kind: ResidualDoubtKind
    residual_doubt_note: str | None = None
    written_by: WrittenBy
    lifecycle_state: LifecycleState
    active_undo_token: str | None = None
    created_at: str
    updated_at: str
    coverage_level: CoverageLevel
    recommended_next_action: RecommendedNextAction
    coverage_links: list[BlockerCoverageLinkRead] = Field(default_factory=list)
    measurements: list[BlockerMeasurementRead] = Field(default_factory=list)


class BlockerKpiEstimateRow(BaseModel):
    category: KpiCategory
    kpi_name: str
    state: KpiEstimateState
    estimate_value: float | None = None
    estimate_min: float | None = None
    estimate_max: float | None = None
    unit: str | None = None
    source: str | None = None
    blocker_id: str | None = None
    blocker_title: str | None = None
    test_article: str | None = None
    linked_variable_id: str | None = None
    linked_requirement_id: str | None = None
    coverage_level: CoverageLevel | None = None
    from_workspace_preferences: bool = False


class AvailableEvidenceRun(BaseModel):
    evidence_kind: EvidenceKind
    label: str
    component_id: str | None = None
    draft_id: str | None = None
    run_id: str | None = None
    status: str


class DesignMapRefItem(BaseModel):
    id: str
    label: str


class BlockerCoverageMapRead(BaseModel):
    workspace_id: str
    test_article_filter: str | None = None
    test_articles: list[str] = Field(default_factory=list)
    blockers: list[DesignBlockerRead] = Field(default_factory=list)
    kpis: list[BlockerKpiEstimateRow] = Field(default_factory=list)
    available_evidence: list[AvailableEvidenceRun] = Field(default_factory=list)
    variables: list[DesignMapRefItem] = Field(default_factory=list)
    requirements: list[DesignMapRefItem] = Field(default_factory=list)


class BlockerCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    description: str | None = None
    test_article: str = "prototype"
    priority: BlockerPriority = "normal"
    status: BlockerStatus = "open"
    linked_variable_id: str | None = None
    linked_requirement_id: str | None = None
    kpi_category: KpiCategory = "other"
    kpi_name: str | None = None
    kpi_estimate_value: float | None = None
    kpi_estimate_min: float | None = None
    kpi_estimate_max: float | None = None
    kpi_estimate_unit: str | None = None
    kpi_estimate_source: str | None = None
    residual_doubt_kind: ResidualDoubtKind = "none"
    residual_doubt_note: str | None = None


class BlockerUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str | None = None
    description: str | None = None
    test_article: str | None = None
    priority: BlockerPriority | None = None
    status: BlockerStatus | None = None
    linked_variable_id: str | None = None
    linked_requirement_id: str | None = None
    kpi_category: KpiCategory | None = None
    kpi_name: str | None = None
    kpi_estimate_value: float | None = None
    kpi_estimate_min: float | None = None
    kpi_estimate_max: float | None = None
    kpi_estimate_unit: str | None = None
    kpi_estimate_source: str | None = None
    residual_doubt_kind: ResidualDoubtKind | None = None
    residual_doubt_note: str | None = None
    lifecycle_state: LifecycleState | None = None


class CoverageLinkCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    evidence_kind: EvidenceKind
    component_id: str | None = None
    draft_id: str | None = None
    run_id: str | None = None
    validation_case_ref: str | None = None
    summary_note: str | None = None


class MeasurementCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sensor_or_channel: str
    measurement_point: str | None = None
    duration_note: str | None = None
    rationale: str | None = None
    discriminating_score: float | None = None
    discriminating_job_ids: list[str] = Field(default_factory=list)


class MeasurementUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sensor_or_channel: str | None = None
    measurement_point: str | None = None
    duration_note: str | None = None
    rationale: str | None = None
    discriminating_score: float | None = None
    discriminating_job_ids: list[str] | None = None
    lifecycle_state: LifecycleState | None = None


class SuggestFromDynamicRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    draft_id: str
    job_ids: list[str] = Field(default_factory=list)
    noise: dict[str, dict[str, float]] = Field(default_factory=dict)
    default_rel: float = 0.05
    utc_offset_hours: float = 0.0
    persist: bool = False


class SuggestedMeasurementProposal(BaseModel):
    sensor_or_channel: str
    measurement_point: str
    elapsed_h: float
    clock_h: float
    discriminating_score: float
    rationale: str
    discriminating_job_ids: list[str] = Field(default_factory=list)


class SuggestFromDynamicResponse(BaseModel):
    status: Literal["ok", "refused"]
    code: str | None = None
    reason: str | None = None
    verdict: str | None = None
    message: str | None = None
    proposals: list[SuggestedMeasurementProposal] = Field(default_factory=list)
    created_measurements: list[BlockerMeasurementRead] = Field(default_factory=list)
    ranking: dict[str, Any] | None = None


class BlockerMutationResponse(BaseModel):
    blocker: DesignBlockerRead | None = None
    coverage_link: BlockerCoverageLinkRead | None = None
    measurement: BlockerMeasurementRead | None = None
    undo_token: str | None = None


class BlockerUndoResponse(BaseModel):
    undo_token: str
    entity_kind: UndoEntityKind
    entity_id: str
    action_kind: UndoActionKind
    undone_at: str
    retired_child_ids: list[str] = Field(default_factory=list)


def _clean_opt(value: str | None, *, max_len: int = 2000) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) > max_len:
        raise BlockerCoverageError(
            "invalid_blocker_payload",
            f"Text field exceeds {max_len} characters.",
            status_code=422,
        )
    return stripped


def _clean_required(value: str | None, *, field: str, max_len: int = 200) -> str:
    cleaned = _clean_opt(value, max_len=max_len)
    if cleaned is None:
        raise BlockerCoverageError(
            "invalid_blocker_payload",
            f"{field} must be a non-empty string.",
            status_code=422,
        )
    return cleaned


def _validate_finite(value: float | None, *, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise BlockerCoverageError(
            "invalid_kpi_range",
            f"{field} must be a finite number.",
            status_code=422,
        )
    return float(value)


def _validate_kpi_range(
    val: float | None, vmin: float | None, vmax: float | None
) -> tuple[float | None, float | None, float | None]:
    c_val = _validate_finite(val, field="kpi_estimate_value")
    c_min = _validate_finite(vmin, field="kpi_estimate_min")
    c_max = _validate_finite(vmax, field="kpi_estimate_max")
    if c_min is not None and c_max is not None and c_min > c_max:
        raise BlockerCoverageError(
            "invalid_kpi_range",
            "kpi_estimate_min cannot exceed kpi_estimate_max.",
            status_code=422,
        )
    return c_val, c_min, c_max


def _ensure_workspace(connection: sqlite3.Connection, workspace_id: str) -> None:
    row = connection.execute("SELECT id FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
    if row is None:
        raise BlockerCoverageError("workspace_not_found", "Workspace was not found.", status_code=404)


def _validate_links_to_map(
    connection: sqlite3.Connection,
    workspace_id: str,
    *,
    linked_variable_id: str | None,
    linked_requirement_id: str | None,
) -> None:
    if linked_variable_id is not None:
        row = connection.execute(
            "SELECT id FROM design_variables WHERE id = ? AND workspace_id = ? AND lifecycle_state = 'live'",
            (linked_variable_id, workspace_id),
        ).fetchone()
        if row is None:
            raise BlockerCoverageError(
                "invalid_linked_variable",
                "linked_variable_id does not name a live design variable in this workspace.",
                status_code=422,
            )
    if linked_requirement_id is not None:
        row = connection.execute(
            "SELECT id FROM requirements WHERE id = ? AND workspace_id = ? AND status != 'retired'",
            (linked_requirement_id, workspace_id),
        ).fetchone()
        if row is None:
            raise BlockerCoverageError(
                "invalid_linked_requirement",
                "linked_requirement_id does not name an active requirement in this workspace.",
                status_code=422,
            )


def _validate_evidence_refs(payload: CoverageLinkCreateRequest) -> None:
    comp = _clean_opt(payload.component_id, max_len=128)
    did = _clean_opt(payload.draft_id, max_len=128)
    rid = _clean_opt(payload.run_id, max_len=128)
    vref = _clean_opt(payload.validation_case_ref, max_len=300)
    note = _clean_opt(payload.summary_note, max_len=1000)
    kind = payload.evidence_kind
    if comp is not None and not _is_safe_component_id(comp):
        raise BlockerCoverageError(
            "invalid_evidence_refs",
            "component_id contains disallowed characters or path segments.",
            status_code=422,
        )
    if kind == "cfd_pipe_run" and (not comp or not rid):
        raise BlockerCoverageError(
            "invalid_evidence_refs",
            "cfd_pipe_run requires non-empty component_id and run_id.",
            status_code=422,
        )
    if kind in {"dynamic_run", "steady_run"} and (not did or not rid):
        raise BlockerCoverageError(
            "invalid_evidence_refs",
            f"{kind} requires non-empty draft_id and run_id.",
            status_code=422,
        )
    if kind == "quick_bounds" and not did:
        raise BlockerCoverageError(
            "invalid_evidence_refs",
            "quick_bounds requires non-empty draft_id.",
            status_code=422,
        )
    if kind == "literature_note" and not (note or vref):
        raise BlockerCoverageError(
            "invalid_evidence_refs",
            "literature_note requires non-empty summary_note or validation_case_ref.",
            status_code=422,
        )


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _resolve_cfd_pipe_link(workspace_id: str, component_id: str | None, run_id: str | None) -> LiveEvidenceResolution:
    if not component_id or not run_id:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            coverage_status="unknown",
            detail="CFD pipe run reference is missing component_id or run_id.",
        )
    if not _is_safe_component_id(component_id):
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            coverage_status="unknown",
            detail="CFD pipe run reference has an invalid component_id.",
        )
    cfd_root = (build_paths().workspaces_dir / workspace_id / "design_cfd_runs").resolve()
    try:
        comp_path = (cfd_root / component_id).resolve()
    except (OSError, RuntimeError, ValueError):
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            coverage_status="unknown",
            detail="CFD pipe run reference path could not be resolved.",
        )
    if comp_path.parent != cfd_root:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            coverage_status="unknown",
            detail="CFD pipe run reference escapes workspace CFD root.",
        )
    try:
        record = case_runs.read_run(workspace_id, component_id, run_id)
    except (case_runs.CaseRunError, OSError, ValueError, KeyError) as exc:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            coverage_status="unknown",
            detail=f"CFD pipe run could not be read: {exc}",
        )
    state = str(record.get("state") or "unknown")
    quality = _as_dict(record.get("quality"))
    quality_label = str(quality.get("label") or "unchecked")
    coverage = _as_dict(quality.get("coverage"))
    coverage_status = str(coverage.get("state") or "unknown")
    entries = _as_list(coverage.get("entries"))
    unmodeled = [
        str(entry.get("label") or entry.get("id"))
        for entry in entries
        if isinstance(entry, dict) and entry.get("category") == "unmodelled_physics"
    ]
    measurement = _as_dict(record.get("measurement"))
    digest = measurement.get("case_manifest_digest") or record.get("contract_digest")
    reasons = [str(r) for r in _as_list(quality.get("reasons")) if r]
    if quality_label == "usable":
        reliability: EvidenceReliability = "usable"
    elif quality_label == "usable_with_warnings":
        reliability = "partial"
    elif quality_label == "not_usable":
        reliability = "not_usable"
    else:
        reliability = "missing_data"
    detail = f"CFD run {state} · quality={quality_label} · coverage={coverage_status}"
    if reasons:
        detail = f"{detail} ({reasons[0]})"
    return LiveEvidenceResolution(
        reliability=reliability,
        owner_state=state,
        quality_label=quality_label,
        coverage_status=coverage_status,
        unmodeled=unmodeled,
        case_manifest_digest=str(digest) if digest else None,
        warnings=reasons,
        detail=detail,
    )


def _resolve_quick_bounds_link(workspace_id: str, draft_id: str | None) -> LiveEvidenceResolution:
    if not draft_id:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            detail="Quick-bounds reference is missing draft_id.",
        )
    try:
        scan = quick_bounds.limiting_scan(workspace_id, draft_id)
    except (draft.DraftError, OSError, ValueError, KeyError) as exc:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            detail=f"Quick-bounds scan unavailable: {exc}",
        )
    checks = _as_list(scan.get("checks"))
    missing_checks = [c for c in checks if isinstance(c, dict) and c.get("verdict") == "missing"]
    computed_checks = [c for c in checks if isinstance(c, dict) and c.get("verdict") != "missing"]
    exceeded_checks = [c for c in computed_checks if c.get("verdict") == "exceeded"]
    missing_inputs: list[str] = []
    for chk in missing_checks:
        reason = _as_dict(chk.get("reason"))
        raw_missing = _as_list(reason.get("missing"))
        for item in raw_missing:
            if str(item) not in missing_inputs:
                missing_inputs.append(str(item))
        if not raw_missing:
            missing_inputs.append(str(chk.get("check") or chk.get("quantity") or "check"))
    binding = _as_dict(scan.get("binding")) or None
    binding_label: str | None = None
    utilisation: float | None = None
    if computed_checks:
        first = computed_checks[0]
        binding_label = f"{first.get('unit_tag')}:{first.get('check')}"
        raw_u = first.get("utilisation")
        if isinstance(raw_u, (int, float)) and math.isfinite(float(raw_u)):
            utilisation = float(raw_u)
    elif binding:
        binding_label = f"{binding.get('unit_id')}:{binding.get('check')}"

    warnings = [
        f"{c.get('unit_tag')}:{c.get('check')} exceeded (u={c.get('utilisation'):.3g})"
        for c in exceeded_checks
        if isinstance(c.get("utilisation"), (int, float))
    ]
    if missing_checks or not computed_checks:
        detail = (
            f"Quick-bounds missing inputs: {', '.join(missing_inputs)}"
            if missing_inputs
            else "Quick-bounds scan has no computed checks."
        )
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            binding_constraint=binding_label,
            utilisation=utilisation,
            missing_inputs=missing_inputs,
            warnings=warnings,
            detail=detail,
        )
    detail = f"Quick-bounds screening bound: {binding_label} (utilisation={utilisation:.3g})" if utilisation is not None else "Quick-bounds screening bound computed"
    return LiveEvidenceResolution(
        reliability="partial",
        owner_state="computed",
        binding_constraint=binding_label,
        utilisation=utilisation,
        warnings=warnings,
        detail=detail,
    )


def _resolve_dynamic_run_link(
    workspace_id: str, draft_id: str | None, run_id: str | None
) -> LiveEvidenceResolution:
    if not draft_id or not run_id:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            detail="Dynamic run reference is missing draft_id or run_id.",
        )
    try:
        status_rec = dynamic_jobs.status(workspace_id, draft_id, run_id)
    except (dynamic_jobs.DynamicJobError, draft.DraftError, OSError, ValueError, KeyError) as exc:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            detail=f"Dynamic run could not be read: {exc}",
        )
    run_status = str(status_rec.get("status") or "unknown")
    if run_status != "succeeded":
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state=run_status,
            detail=f"Dynamic run is {run_status}, not succeeded.",
        )
    try:
        manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, run_id)
        limits = dynamic_jobs.evaluate_dynamic_limit_checks(workspace_id, draft_id, run_id)
    except (dynamic_jobs.DynamicJobError, draft.DraftError, OSError, ValueError, KeyError) as exc:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="unpinned",
            detail=f"Dynamic run manifest or limits unavailable: {exc}",
        )
    if "card_limits_pin" not in manifest or str(manifest.get("artifact_label") or "").startswith("diagnostic_"):
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="unpinned",
            detail="Dynamic run manifest is unpinned or diagnostic-only.",
        )
    summary = _as_dict(limits.get("summary"))
    exceeded = int(summary.get("exceeded", 0) or 0)
    missing = int(summary.get("missing", 0) or 0)
    not_eval = int(summary.get("not_evaluated", 0) or 0)
    checks = _as_list(limits.get("checks"))
    missing_inputs = [
        str(c.get("quantity") or c.get("object_tag") or "limit")
        for c in checks
        if isinstance(c, dict) and c.get("verdict") in {"missing", "not_evaluated"}
    ]
    warnings = [
        str(c.get("message") or f"{c.get('object_tag')}:{c.get('quantity')} {c.get('verdict')}")
        for c in checks
        if isinstance(c, dict) and c.get("verdict") in {"exceeded", "missing", "not_evaluated"}
    ]
    digest = (status_rec.get("artifacts") or {}).get("manifest_sha256")
    if exceeded > 0 or missing > 0 or not_eval > 0:
        return LiveEvidenceResolution(
            reliability="partial",
            owner_state=run_status,
            case_manifest_digest=str(digest) if digest else None,
            missing_inputs=missing_inputs,
            warnings=warnings,
            detail=f"Dynamic run succeeded with {exceeded} exceeded and {missing + not_eval} missing/unevaluated limits.",
        )
    return LiveEvidenceResolution(
        reliability="usable",
        owner_state=run_status,
        case_manifest_digest=str(digest) if digest else None,
        detail="Dynamic run succeeded with verified manifest and all limits within bounds.",
    )


def _resolve_steady_run_link(
    workspace_id: str, draft_id: str | None, run_id: str | None
) -> LiveEvidenceResolution:
    if not draft_id or not run_id:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            detail="Steady run reference is missing draft_id or run_id.",
        )
    try:
        results = draft.run_results(workspace_id, draft_id, run_id)
    except (draft.DraftError, OSError, ValueError, KeyError) as exc:
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state="missing",
            detail=f"Steady run could not be read: {exc}",
        )
    outcome = _as_dict(results.get("outcome"))
    state = str(outcome.get("state") or "unknown")
    if state != "converged":
        return LiveEvidenceResolution(
            reliability="missing_data",
            owner_state=state,
            detail=f"Steady run outcome is {state}, not converged.",
        )
    findings = _as_list(results.get("findings"))
    balance_closure = _as_dict(results.get("balance_closure"))
    limit_checks = _as_list(results.get("limit_checks"))
    warnings: list[str] = [
        str(f.get("message") or f.get("code") or "finding")
        for f in findings
        if isinstance(f, dict)
    ]
    missing_inputs: list[str] = []
    for chk in limit_checks:
        if isinstance(chk, dict) and chk.get("verdict") in {"exceeded", "missing"}:
            msg = str(chk.get("message") or f"{chk.get('object_tag')}:{chk.get('quantity')}")
            if chk.get("verdict") == "exceeded":
                warnings.append(msg)
            else:
                missing_inputs.append(msg)
    if balance_closure.get("flagged") or warnings or missing_inputs:
        return LiveEvidenceResolution(
            reliability="partial",
            owner_state=state,
            missing_inputs=missing_inputs,
            warnings=warnings,
            detail="Steady run converged with warnings, flagged balance closure, or incomplete limits.",
        )
    return LiveEvidenceResolution(
        reliability="usable",
        owner_state=state,
        detail="Steady run converged cleanly.",
    )


def resolve_link_evidence(workspace_id: str, row: sqlite3.Row) -> LiveEvidenceResolution:
    kind = str(row["evidence_kind"])
    if kind == "cfd_pipe_run":
        return _resolve_cfd_pipe_link(workspace_id, row["component_id"], row["run_id"])
    if kind == "quick_bounds":
        return _resolve_quick_bounds_link(workspace_id, row["draft_id"])
    if kind == "dynamic_run":
        return _resolve_dynamic_run_link(workspace_id, row["draft_id"], row["run_id"])
    if kind == "steady_run":
        return _resolve_steady_run_link(workspace_id, row["draft_id"], row["run_id"])
    return LiveEvidenceResolution(
        reliability="literature_only",
        owner_state="literature",
        detail=str(row["summary_note"] or row["validation_case_ref"] or "Literature note only."),
    )


def compute_blocker_verdict(
    *,
    status: BlockerStatus,
    residual_doubt_kind: ResidualDoubtKind,
    links: Sequence[BlockerCoverageLinkRead],
) -> tuple[CoverageLevel, RecommendedNextAction]:
    if status == "settled_by_test":
        return "settled_by_test", "settled"
    if residual_doubt_kind == "missing_data" or any(
        link.resolved.reliability in {"missing_data", "not_usable"} for link in links
    ):
        return "missing_data", "supply_missing_data"
    sim_links = [link for link in links if link.evidence_kind != "literature_note"]
    if not sim_links:
        return "uncovered", "run_simulation"
    has_validation = any(bool((link.validation_case_ref or "").strip()) for link in links)
    has_partial = any(link.resolved.reliability == "partial" for link in sim_links)
    has_usable = any(link.resolved.reliability == "usable" for link in sim_links)
    if residual_doubt_kind == "none" and not has_partial and has_usable and has_validation:
        return "covered", "plan_physical_measurement"
    if residual_doubt_kind == "none" and has_usable and not has_partial and not has_validation:
        return "partial", "attach_validation_case"
    if residual_doubt_kind != "none":
        return "partial", "plan_physical_measurement"
    return "partial", "run_simulation"


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def _active_undo_tokens(
    connection: sqlite3.Connection, workspace_id: str
) -> dict[tuple[str, str], str]:
    rows = connection.execute(
        """
        SELECT undo_token, entity_kind, entity_id, created_at
        FROM blocker_coverage_undo
        WHERE workspace_id = ? AND written_by = 'assistant' AND undone_at IS NULL
        ORDER BY created_at DESC, rowid DESC
        """,
        (workspace_id,),
    ).fetchall()
    tokens: dict[tuple[str, str], str] = {}
    for row in rows:
        key = (str(row["entity_kind"]), str(row["entity_id"]))
        if key not in tokens:
            tokens[key] = str(row["undo_token"])
    return tokens


def _link_from_row(
    workspace_id: str,
    row: sqlite3.Row,
    undo_tokens: dict[tuple[str, str], str],
) -> BlockerCoverageLinkRead:
    link_id = str(row["id"])
    written_by: WrittenBy = row["written_by"]
    return BlockerCoverageLinkRead(
        id=link_id,
        workspace_id=str(row["workspace_id"]),
        blocker_id=str(row["blocker_id"]),
        evidence_kind=row["evidence_kind"],
        component_id=row["component_id"],
        draft_id=row["draft_id"],
        run_id=row["run_id"],
        validation_case_ref=row["validation_case_ref"],
        summary_note=row["summary_note"],
        written_by=written_by,
        lifecycle_state=row["lifecycle_state"],
        active_undo_token=undo_tokens.get(("coverage_link", link_id)) if written_by == "assistant" else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        resolved=resolve_link_evidence(workspace_id, row),
    )


def _measurement_from_row(
    row: sqlite3.Row,
    undo_tokens: dict[tuple[str, str], str],
) -> BlockerMeasurementRead:
    meas_id = str(row["id"])
    written_by: WrittenBy = row["written_by"]
    raw_jobs = row["discriminating_job_ids_json"]
    job_ids: list[str] = []
    if isinstance(raw_jobs, str) and raw_jobs.strip():
        try:
            parsed = json.loads(raw_jobs)
            if isinstance(parsed, list):
                job_ids = [str(item) for item in parsed]
        except json.JSONDecodeError:
            job_ids = []
    return BlockerMeasurementRead(
        id=meas_id,
        workspace_id=str(row["workspace_id"]),
        blocker_id=str(row["blocker_id"]),
        sensor_or_channel=str(row["sensor_or_channel"]),
        measurement_point=row["measurement_point"],
        duration_note=row["duration_note"],
        rationale=row["rationale"],
        discriminating_score=row["discriminating_score"],
        discriminating_job_ids=job_ids,
        written_by=written_by,
        lifecycle_state=row["lifecycle_state"],
        active_undo_token=undo_tokens.get(("measurement", meas_id)) if written_by == "assistant" else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _list_available_evidence(connection: sqlite3.Connection, workspace_id: str) -> list[AvailableEvidenceRun]:
    items: list[AvailableEvidenceRun] = []
    cfd_root = build_paths().workspaces_dir / workspace_id / "design_cfd_runs"
    comp_names: dict[str, str] = {}
    for row in connection.execute(
        "SELECT id, name FROM design_components WHERE project_id = ? OR version_id = ?",
        (workspace_id, workspace_id),
    ).fetchall():
        comp_names[str(row["id"])] = str(row["name"])
    if cfd_root.is_dir():
        for comp_dir in sorted(cfd_root.iterdir()):
            if not comp_dir.is_dir():
                continue
            comp_id = comp_dir.name
            comp_label = comp_names.get(comp_id, comp_id)
            for run in case_runs.list_runs(workspace_id, comp_id, limit=20):
                run_id = str(run.get("run_id") or "")
                quality_label = ((run.get("quality") or {}).get("label")) or run.get("state")
                items.append(
                    AvailableEvidenceRun(
                        evidence_kind="cfd_pipe_run",
                        label=f"CFD {comp_label} · {run.get('regime', 'pipe')} · {run_id[:8]} ({quality_label})",
                        component_id=comp_id,
                        run_id=run_id,
                        status=str(quality_label),
                    )
                )
    try:
        drafts = draft.list_drafts(workspace_id)
    except draft.DraftError:
        drafts = []
    for d in drafts:
        did = str(d.get("draft_id") or "")
        dname = str(d.get("name") or did[:8])
        items.append(
            AvailableEvidenceRun(
                evidence_kind="quick_bounds",
                label=f"Quick bounds · {dname} ({did[:8]})",
                draft_id=did,
                status="draft",
            )
        )
        try:
            for srun in draft.list_runs(draft.draft_dir(workspace_id, did)):
                srun_id = str(srun.get("run_id") or "")
                ostate = str(((srun.get("outcome") or {}).get("state")) or srun.get("status") or "unknown")
                items.append(
                    AvailableEvidenceRun(
                        evidence_kind="steady_run",
                        label=f"Steady {dname} · {srun_id[:8]} ({ostate})",
                        draft_id=did,
                        run_id=srun_id,
                        status=ostate,
                    )
                )
        except draft.DraftError:
            pass
        try:
            for job in dynamic_jobs.list_jobs(workspace_id, did, limit=20):
                jid = str(job.get("job_id") or "")
                jstatus = str(job.get("status") or "unknown")
                scen = str(job.get("scenario_id") or "dynamic")
                items.append(
                    AvailableEvidenceRun(
                        evidence_kind="dynamic_run",
                        label=f"Dynamic {dname} ({scen}) · {jid[:8]} ({jstatus})",
                        draft_id=did,
                        run_id=jid,
                        status=jstatus,
                    )
                )
        except (dynamic_jobs.DynamicJobError, draft.DraftError):
            pass
    return items


def _workspace_kpi_names(connection: sqlite3.Connection, workspace_id: str) -> list[str]:
    try:
        project_id = kpi_preferences.resolve_design_project_id(connection, workspace_id)
        current = kpi_preferences.current(project_id, connection=connection)
    except kpi_preferences.DesignProjectNotFoundError:
        return []
    if current is None:
        return []
    seen: set[str] = set()
    names: list[str] = []
    for obj in current.objectives:
        cleaned = obj.kpi.strip()
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            names.append(cleaned)
    return names


def get_blocker_coverage_map(
    connection: sqlite3.Connection,
    workspace_id: str,
    *,
    test_article: str | None = None,
) -> BlockerCoverageMapRead:
    _ensure_workspace(connection, workspace_id)
    article_filter = _clean_opt(test_article, max_len=100)

    blocker_rows = connection.execute(
        "SELECT * FROM design_blockers WHERE workspace_id = ? AND lifecycle_state = 'live'",
        (workspace_id,),
    ).fetchall()
    link_rows = connection.execute(
        "SELECT * FROM blocker_coverage_links WHERE workspace_id = ? AND lifecycle_state = 'live' ORDER BY created_at, id",
        (workspace_id,),
    ).fetchall()
    meas_rows = connection.execute(
        "SELECT * FROM blocker_measurements WHERE workspace_id = ? AND lifecycle_state = 'live' ORDER BY created_at, id",
        (workspace_id,),
    ).fetchall()

    var_rows = connection.execute(
        "SELECT id, name FROM design_variables WHERE workspace_id = ? AND lifecycle_state = 'live' ORDER BY name, id",
        (workspace_id,),
    ).fetchall()
    req_rows = connection.execute(
        "SELECT id, statement FROM requirements WHERE workspace_id = ? AND status != 'retired' ORDER BY updated_at DESC, id",
        (workspace_id,),
    ).fetchall()
    var_by_id = {str(r["id"]): str(r["name"]) for r in var_rows}
    req_by_id = {str(r["id"]): str(r["statement"]) for r in req_rows}
    undo_tokens = _active_undo_tokens(connection, workspace_id)

    links_by_blocker: dict[str, list[BlockerCoverageLinkRead]] = {}
    for row in link_rows:
        link = _link_from_row(workspace_id, row, undo_tokens)
        links_by_blocker.setdefault(link.blocker_id, []).append(link)

    meas_by_blocker: dict[str, list[BlockerMeasurementRead]] = {}
    for row in meas_rows:
        meas = _measurement_from_row(row, undo_tokens)
        meas_by_blocker.setdefault(meas.blocker_id, []).append(meas)

    all_blockers: list[DesignBlockerRead] = []
    articles_present: set[str] = set()
    for row in blocker_rows:
        bid = str(row["id"])
        article = str(row["test_article"])
        articles_present.add(article)
        links = links_by_blocker.get(bid, [])
        measurements = meas_by_blocker.get(bid, [])
        status: BlockerStatus = row["status"]
        doubt_kind: ResidualDoubtKind = row["residual_doubt_kind"]
        coverage_level, next_action = compute_blocker_verdict(
            status=status,
            residual_doubt_kind=doubt_kind,
            links=links,
        )
        written_by: WrittenBy = row["written_by"]
        lvar = row["linked_variable_id"]
        lreq = row["linked_requirement_id"]
        all_blockers.append(
            DesignBlockerRead(
                id=bid,
                workspace_id=str(row["workspace_id"]),
                title=str(row["title"]),
                description=row["description"],
                test_article=article,
                priority=row["priority"],
                status=status,
                linked_variable_id=lvar,
                linked_variable_name=var_by_id.get(str(lvar)) if lvar else None,
                linked_requirement_id=lreq,
                linked_requirement_statement=req_by_id.get(str(lreq)) if lreq else None,
                kpi_category=row["kpi_category"],
                kpi_name=row["kpi_name"],
                kpi_estimate_value=row["kpi_estimate_value"],
                kpi_estimate_min=row["kpi_estimate_min"],
                kpi_estimate_max=row["kpi_estimate_max"],
                kpi_estimate_unit=row["kpi_estimate_unit"],
                kpi_estimate_source=row["kpi_estimate_source"],
                residual_doubt_kind=doubt_kind,
                residual_doubt_note=row["residual_doubt_note"],
                written_by=written_by,
                lifecycle_state=row["lifecycle_state"],
                active_undo_token=undo_tokens.get(("blocker", bid)) if written_by == "assistant" else None,
                created_at=str(row["created_at"]),
                updated_at=str(row["updated_at"]),
                coverage_level=coverage_level,
                recommended_next_action=next_action,
                coverage_links=links,
                measurements=measurements,
            )
        )

    all_blockers.sort(
        key=lambda b: (
            _PRIORITY_RANK[b.priority],
            _COVERAGE_RANK[b.coverage_level],
            b.created_at,
            b.id,
        )
    )
    filtered_blockers = (
        [b for b in all_blockers if b.test_article.casefold() == article_filter.casefold()]
        if article_filter is not None
        else all_blockers
    )

    kpi_rows: list[BlockerKpiEstimateRow] = []
    for blocker in filtered_blockers:
        has_val = blocker.kpi_estimate_value is not None and math.isfinite(blocker.kpi_estimate_value)
        has_range = (
            blocker.kpi_estimate_min is not None
            and blocker.kpi_estimate_max is not None
            and math.isfinite(blocker.kpi_estimate_min)
            and math.isfinite(blocker.kpi_estimate_max)
        )
        kpi_state: KpiEstimateState = "present" if (has_val or has_range) else "missing"
        kpi_rows.append(
            BlockerKpiEstimateRow(
                category=blocker.kpi_category,
                kpi_name=blocker.kpi_name or blocker.title,
                state=kpi_state,
                estimate_value=blocker.kpi_estimate_value,
                estimate_min=blocker.kpi_estimate_min,
                estimate_max=blocker.kpi_estimate_max,
                unit=blocker.kpi_estimate_unit,
                source=blocker.kpi_estimate_source,
                blocker_id=blocker.id,
                blocker_title=blocker.title,
                test_article=blocker.test_article,
                linked_variable_id=blocker.linked_variable_id,
                linked_requirement_id=blocker.linked_requirement_id,
                coverage_level=blocker.coverage_level,
                from_workspace_preferences=False,
            )
        )

    matched_kpis = {
        b.kpi_name.strip().casefold()
        for b in all_blockers
        if isinstance(b.kpi_name, str) and b.kpi_name.strip()
    }
    for pref_kpi in _workspace_kpi_names(connection, workspace_id):
        if pref_kpi.casefold() not in matched_kpis:
            kpi_rows.append(
                BlockerKpiEstimateRow(
                    category="other",
                    kpi_name=pref_kpi,
                    state="missing",
                    source="workspace_kpi_preferences",
                    from_workspace_preferences=True,
                )
            )

    kpi_rows.sort(
        key=lambda row: (
            _KPI_ORDER_RANK[row.category],
            1 if row.from_workspace_preferences else 0,
            row.kpi_name.casefold() if row.from_workspace_preferences else "",
        )
    )

    ordered_articles = list(DEFAULT_TEST_ARTICLES)
    for art in sorted(articles_present, key=str.casefold):
        if art not in ordered_articles:
            ordered_articles.append(art)

    return BlockerCoverageMapRead(
        workspace_id=workspace_id,
        test_article_filter=article_filter,
        test_articles=ordered_articles,
        blockers=filtered_blockers,
        kpis=kpi_rows,
        available_evidence=_list_available_evidence(connection, workspace_id),
        variables=[DesignMapRefItem(id=k, label=v) for k, v in var_by_id.items()],
        requirements=[DesignMapRefItem(id=k, label=v) for k, v in req_by_id.items()],
    )


def _record_undo(
    connection: sqlite3.Connection,
    *,
    workspace_id: str,
    entity_kind: UndoEntityKind,
    entity_id: str,
    action_kind: UndoActionKind,
    before_row: dict[str, Any] | None,
    after_row: dict[str, Any] | None,
    written_by: WrittenBy,
    now: str,
) -> str | None:
    if written_by != "assistant":
        return None
    undo_token = str(uuid4())
    connection.execute(
        """
        INSERT INTO blocker_coverage_undo (
            undo_token, workspace_id, entity_kind, entity_id, action_kind,
            before_json, after_json, written_by, undone_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)
        """,
        (
            undo_token,
            workspace_id,
            entity_kind,
            entity_id,
            action_kind,
            json.dumps(before_row, sort_keys=True) if before_row is not None else None,
            json.dumps(after_row, sort_keys=True) if after_row is not None else None,
            written_by,
            now,
        ),
    )
    return undo_token


def _read_blocker_single(
    connection: sqlite3.Connection,
    workspace_id: str,
    blocker_id: str,
) -> DesignBlockerRead:
    row = connection.execute(
        "SELECT * FROM design_blockers WHERE id = ? AND workspace_id = ?",
        (blocker_id, workspace_id),
    ).fetchone()
    if row is None:
        raise BlockerCoverageError("blocker_not_found", "Blocker was not found.", status_code=404)
    undo_tokens = _active_undo_tokens(connection, workspace_id)
    link_rows = connection.execute(
        "SELECT * FROM blocker_coverage_links WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live' ORDER BY created_at, id",
        (workspace_id, blocker_id),
    ).fetchall()
    meas_rows = connection.execute(
        "SELECT * FROM blocker_measurements WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live' ORDER BY created_at, id",
        (workspace_id, blocker_id),
    ).fetchall()
    links = [_link_from_row(workspace_id, r, undo_tokens) for r in link_rows]
    measurements = [_measurement_from_row(r, undo_tokens) for r in meas_rows]
    coverage_level, next_action = compute_blocker_verdict(
        status=row["status"],
        residual_doubt_kind=row["residual_doubt_kind"],
        links=links,
    )
    var_name = None
    if row["linked_variable_id"]:
        vr = connection.execute(
            "SELECT name FROM design_variables WHERE id = ? AND workspace_id = ?",
            (row["linked_variable_id"], workspace_id),
        ).fetchone()
        if vr:
            var_name = str(vr["name"])
    req_stmt = None
    if row["linked_requirement_id"]:
        rr = connection.execute(
            "SELECT statement FROM requirements WHERE id = ? AND workspace_id = ?",
            (row["linked_requirement_id"], workspace_id),
        ).fetchone()
        if rr:
            req_stmt = str(rr["statement"])
    written_by: WrittenBy = row["written_by"]
    return DesignBlockerRead(
        id=str(row["id"]),
        workspace_id=str(row["workspace_id"]),
        title=str(row["title"]),
        description=row["description"],
        test_article=str(row["test_article"]),
        priority=row["priority"],
        status=row["status"],
        linked_variable_id=row["linked_variable_id"],
        linked_variable_name=var_name,
        linked_requirement_id=row["linked_requirement_id"],
        linked_requirement_statement=req_stmt,
        kpi_category=row["kpi_category"],
        kpi_name=row["kpi_name"],
        kpi_estimate_value=row["kpi_estimate_value"],
        kpi_estimate_min=row["kpi_estimate_min"],
        kpi_estimate_max=row["kpi_estimate_max"],
        kpi_estimate_unit=row["kpi_estimate_unit"],
        kpi_estimate_source=row["kpi_estimate_source"],
        residual_doubt_kind=row["residual_doubt_kind"],
        residual_doubt_note=row["residual_doubt_note"],
        written_by=written_by,
        lifecycle_state=row["lifecycle_state"],
        active_undo_token=undo_tokens.get(("blocker", blocker_id)) if written_by == "assistant" else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        coverage_level=coverage_level,
        recommended_next_action=next_action,
        coverage_links=links,
        measurements=measurements,
    )


def create_blocker(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: BlockerCreateRequest,
    *,
    written_by: WrittenBy = "user",
) -> BlockerMutationResponse:
    _ensure_workspace(connection, workspace_id)
    title = _clean_required(payload.title, field="title", max_len=200)
    description = _clean_opt(payload.description, max_len=2000)
    test_article = _clean_required(payload.test_article, field="test_article", max_len=100)
    lvar = _clean_opt(payload.linked_variable_id, max_len=128)
    lreq = _clean_opt(payload.linked_requirement_id, max_len=128)
    _validate_links_to_map(connection, workspace_id, linked_variable_id=lvar, linked_requirement_id=lreq)
    kval, kmin, kmax = _validate_kpi_range(
        payload.kpi_estimate_value, payload.kpi_estimate_min, payload.kpi_estimate_max
    )
    kname = _clean_opt(payload.kpi_name, max_len=200)
    kunit = _clean_opt(payload.kpi_estimate_unit, max_len=64)
    ksource = _clean_opt(payload.kpi_estimate_source, max_len=300)
    dnote = _clean_opt(payload.residual_doubt_note, max_len=1000)

    blocker_id = str(uuid4())
    now = utc_now()
    connection.execute(
        """
        INSERT INTO design_blockers (
            id, workspace_id, title, description, test_article, priority, status,
            linked_variable_id, linked_requirement_id, kpi_category, kpi_name,
            kpi_estimate_value, kpi_estimate_min, kpi_estimate_max, kpi_estimate_unit, kpi_estimate_source,
            residual_doubt_kind, residual_doubt_note, written_by, lifecycle_state, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?, ?)
        """,
        (
            blocker_id, workspace_id, title, description, test_article, payload.priority, payload.status,
            lvar, lreq, payload.kpi_category, kname,
            kval, kmin, kmax, kunit, ksource,
            payload.residual_doubt_kind, dnote, written_by, now, now,
        ),
    )
    after_row = _row_dict(
        connection.execute("SELECT * FROM design_blockers WHERE id = ?", (blocker_id,)).fetchone()
    )
    undo_token = _record_undo(
        connection,
        workspace_id=workspace_id,
        entity_kind="blocker",
        entity_id=blocker_id,
        action_kind="create",
        before_row=None,
        after_row=after_row,
        written_by=written_by,
        now=now,
    )
    blocker = _read_blocker_single(connection, workspace_id, blocker_id)
    return BlockerMutationResponse(blocker=blocker, undo_token=undo_token)


def update_blocker(
    connection: sqlite3.Connection,
    workspace_id: str,
    blocker_id: str,
    payload: BlockerUpdateRequest,
    *,
    written_by: WrittenBy = "user",
) -> BlockerMutationResponse:
    _ensure_workspace(connection, workspace_id)
    existing = connection.execute(
        "SELECT * FROM design_blockers WHERE id = ? AND workspace_id = ?",
        (blocker_id, workspace_id),
    ).fetchone()
    if existing is None:
        raise BlockerCoverageError("blocker_not_found", "Blocker was not found.", status_code=404)
    before_row = _row_dict(existing)
    fset = payload.model_fields_set
    if existing["lifecycle_state"] != "live" and not (
        "lifecycle_state" in fset and payload.lifecycle_state == "live"
    ):
        raise BlockerCoverageError(
            "blocker_retired",
            "Cannot update a retired blocker unless restoring lifecycle_state='live'.",
            status_code=409,
        )

    title = _clean_required(payload.title, field="title", max_len=200) if "title" in fset else str(existing["title"])
    description = (
        _clean_opt(payload.description, max_len=2000) if "description" in fset else existing["description"]
    )
    test_article = (
        _clean_required(payload.test_article, field="test_article", max_len=100)
        if "test_article" in fset
        else str(existing["test_article"])
    )
    priority = payload.priority if ("priority" in fset and payload.priority is not None) else existing["priority"]
    status = payload.status if ("status" in fset and payload.status is not None) else existing["status"]
    lvar = _clean_opt(payload.linked_variable_id, max_len=128) if "linked_variable_id" in fset else existing["linked_variable_id"]
    lreq = _clean_opt(payload.linked_requirement_id, max_len=128) if "linked_requirement_id" in fset else existing["linked_requirement_id"]
    _validate_links_to_map(connection, workspace_id, linked_variable_id=lvar, linked_requirement_id=lreq)

    kpi_category = (
        payload.kpi_category if ("kpi_category" in fset and payload.kpi_category is not None) else existing["kpi_category"]
    )
    kpi_name = _clean_opt(payload.kpi_name, max_len=200) if "kpi_name" in fset else existing["kpi_name"]
    raw_val = payload.kpi_estimate_value if "kpi_estimate_value" in fset else existing["kpi_estimate_value"]
    raw_min = payload.kpi_estimate_min if "kpi_estimate_min" in fset else existing["kpi_estimate_min"]
    raw_max = payload.kpi_estimate_max if "kpi_estimate_max" in fset else existing["kpi_estimate_max"]
    kval, kmin, kmax = _validate_kpi_range(raw_val, raw_min, raw_max)
    kunit = _clean_opt(payload.kpi_estimate_unit, max_len=64) if "kpi_estimate_unit" in fset else existing["kpi_estimate_unit"]
    ksource = (
        _clean_opt(payload.kpi_estimate_source, max_len=300)
        if "kpi_estimate_source" in fset
        else existing["kpi_estimate_source"]
    )
    doubt_kind = (
        payload.residual_doubt_kind
        if ("residual_doubt_kind" in fset and payload.residual_doubt_kind is not None)
        else existing["residual_doubt_kind"]
    )
    doubt_note = (
        _clean_opt(payload.residual_doubt_note, max_len=1000)
        if "residual_doubt_note" in fset
        else existing["residual_doubt_note"]
    )
    lifecycle = (
        payload.lifecycle_state
        if ("lifecycle_state" in fset and payload.lifecycle_state is not None)
        else existing["lifecycle_state"]
    )
    action_kind: UndoActionKind = (
        "retire"
        if lifecycle == "retired" and existing["lifecycle_state"] != "retired"
        else "update"
    )
    now = utc_now()
    connection.execute(
        """
        UPDATE design_blockers
        SET title = ?, description = ?, test_article = ?, priority = ?, status = ?,
            linked_variable_id = ?, linked_requirement_id = ?,
            kpi_category = ?, kpi_name = ?, kpi_estimate_value = ?, kpi_estimate_min = ?, kpi_estimate_max = ?,
            kpi_estimate_unit = ?, kpi_estimate_source = ?,
            residual_doubt_kind = ?, residual_doubt_note = ?,
            written_by = ?, lifecycle_state = ?, updated_at = ?
        WHERE id = ? AND workspace_id = ?
        """,
        (
            title, description, test_article, priority, status,
            lvar, lreq,
            kpi_category, kpi_name, kval, kmin, kmax, kunit, ksource,
            doubt_kind, doubt_note,
            written_by, lifecycle, now,
            blocker_id, workspace_id,
        ),
    )
    after_row = _row_dict(
        connection.execute("SELECT * FROM design_blockers WHERE id = ?", (blocker_id,)).fetchone()
    )
    undo_token = _record_undo(
        connection,
        workspace_id=workspace_id,
        entity_kind="blocker",
        entity_id=blocker_id,
        action_kind=action_kind,
        before_row=before_row,
        after_row=after_row,
        written_by=written_by,
        now=now,
    )
    blocker = _read_blocker_single(connection, workspace_id, blocker_id)
    return BlockerMutationResponse(blocker=blocker, undo_token=undo_token)


def _require_live_blocker(connection: sqlite3.Connection, workspace_id: str, blocker_id: str) -> sqlite3.Row:
    row = connection.execute(
        "SELECT * FROM design_blockers WHERE id = ? AND workspace_id = ? AND lifecycle_state = 'live'",
        (blocker_id, workspace_id),
    ).fetchone()
    if row is None:
        raise BlockerCoverageError("blocker_not_found", "Live blocker was not found.", status_code=404)
    return row


def create_coverage_link(
    connection: sqlite3.Connection,
    workspace_id: str,
    blocker_id: str,
    payload: CoverageLinkCreateRequest,
    *,
    written_by: WrittenBy = "user",
) -> BlockerMutationResponse:
    _ensure_workspace(connection, workspace_id)
    _require_live_blocker(connection, workspace_id, blocker_id)
    _validate_evidence_refs(payload)
    link_id = str(uuid4())
    now = utc_now()
    connection.execute(
        """
        INSERT INTO blocker_coverage_links (
            id, workspace_id, blocker_id, evidence_kind, component_id, draft_id, run_id,
            validation_case_ref, summary_note, written_by, lifecycle_state, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?, ?)
        """,
        (
            link_id,
            workspace_id,
            blocker_id,
            payload.evidence_kind,
            _clean_opt(payload.component_id, max_len=128),
            _clean_opt(payload.draft_id, max_len=128),
            _clean_opt(payload.run_id, max_len=128),
            _clean_opt(payload.validation_case_ref, max_len=300),
            _clean_opt(payload.summary_note, max_len=1000),
            written_by,
            now,
            now,
        ),
    )
    link_row = connection.execute("SELECT * FROM blocker_coverage_links WHERE id = ?", (link_id,)).fetchone()
    undo_token = _record_undo(
        connection,
        workspace_id=workspace_id,
        entity_kind="coverage_link",
        entity_id=link_id,
        action_kind="create",
        before_row=None,
        after_row=_row_dict(link_row),
        written_by=written_by,
        now=now,
    )
    undo_tokens = _active_undo_tokens(connection, workspace_id)
    link = _link_from_row(workspace_id, link_row, undo_tokens)
    blocker = _read_blocker_single(connection, workspace_id, blocker_id)
    return BlockerMutationResponse(blocker=blocker, coverage_link=link, undo_token=undo_token)


def retire_coverage_link(
    connection: sqlite3.Connection,
    workspace_id: str,
    blocker_id: str,
    link_id: str,
    *,
    written_by: WrittenBy = "user",
) -> BlockerMutationResponse:
    _ensure_workspace(connection, workspace_id)
    existing = connection.execute(
        "SELECT * FROM blocker_coverage_links WHERE id = ? AND blocker_id = ? AND workspace_id = ? AND lifecycle_state = 'live'",
        (link_id, blocker_id, workspace_id),
    ).fetchone()
    if existing is None:
        raise BlockerCoverageError("coverage_link_not_found", "Coverage link was not found.", status_code=404)
    before_row = _row_dict(existing)
    now = utc_now()
    connection.execute(
        "UPDATE blocker_coverage_links SET lifecycle_state = 'retired', written_by = ?, updated_at = ? WHERE id = ?",
        (written_by, now, link_id),
    )
    after_row = _row_dict(
        connection.execute("SELECT * FROM blocker_coverage_links WHERE id = ?", (link_id,)).fetchone()
    )
    undo_token = _record_undo(
        connection,
        workspace_id=workspace_id,
        entity_kind="coverage_link",
        entity_id=link_id,
        action_kind="retire",
        before_row=before_row,
        after_row=after_row,
        written_by=written_by,
        now=now,
    )
    blocker = _read_blocker_single(connection, workspace_id, blocker_id)
    return BlockerMutationResponse(blocker=blocker, undo_token=undo_token)


def create_measurement(
    connection: sqlite3.Connection,
    workspace_id: str,
    blocker_id: str,
    payload: MeasurementCreateRequest,
    *,
    written_by: WrittenBy = "user",
) -> BlockerMutationResponse:
    _ensure_workspace(connection, workspace_id)
    _require_live_blocker(connection, workspace_id, blocker_id)
    sensor = _clean_required(payload.sensor_or_channel, field="sensor_or_channel", max_len=200)
    score = _validate_finite(payload.discriminating_score, field="discriminating_score")
    job_ids_json = json.dumps(list(payload.discriminating_job_ids)) if payload.discriminating_job_ids else None
    meas_id = str(uuid4())
    now = utc_now()
    connection.execute(
        """
        INSERT INTO blocker_measurements (
            id, workspace_id, blocker_id, sensor_or_channel, measurement_point, duration_note,
            rationale, discriminating_score, discriminating_job_ids_json,
            written_by, lifecycle_state, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?, ?)
        """,
        (
            meas_id,
            workspace_id,
            blocker_id,
            sensor,
            _clean_opt(payload.measurement_point, max_len=200),
            _clean_opt(payload.duration_note, max_len=300),
            _clean_opt(payload.rationale, max_len=1000),
            score,
            job_ids_json,
            written_by,
            now,
            now,
        ),
    )
    meas_row = connection.execute("SELECT * FROM blocker_measurements WHERE id = ?", (meas_id,)).fetchone()
    undo_token = _record_undo(
        connection,
        workspace_id=workspace_id,
        entity_kind="measurement",
        entity_id=meas_id,
        action_kind="create",
        before_row=None,
        after_row=_row_dict(meas_row),
        written_by=written_by,
        now=now,
    )
    undo_tokens = _active_undo_tokens(connection, workspace_id)
    meas = _measurement_from_row(meas_row, undo_tokens)
    blocker = _read_blocker_single(connection, workspace_id, blocker_id)
    return BlockerMutationResponse(blocker=blocker, measurement=meas, undo_token=undo_token)


def update_measurement(
    connection: sqlite3.Connection,
    workspace_id: str,
    blocker_id: str,
    measurement_id: str,
    payload: MeasurementUpdateRequest,
    *,
    written_by: WrittenBy = "user",
) -> BlockerMutationResponse:
    _ensure_workspace(connection, workspace_id)
    existing = connection.execute(
        "SELECT * FROM blocker_measurements WHERE id = ? AND blocker_id = ? AND workspace_id = ?",
        (measurement_id, blocker_id, workspace_id),
    ).fetchone()
    if existing is None:
        raise BlockerCoverageError("measurement_not_found", "Measurement was not found.", status_code=404)
    before_row = _row_dict(existing)
    fset = payload.model_fields_set
    if existing["lifecycle_state"] != "live" and not (
        "lifecycle_state" in fset and payload.lifecycle_state == "live"
    ):
        raise BlockerCoverageError(
            "measurement_retired",
            "Cannot update a retired measurement unless restoring lifecycle_state='live'.",
            status_code=409,
        )
    sensor = (
        _clean_required(payload.sensor_or_channel, field="sensor_or_channel", max_len=200)
        if "sensor_or_channel" in fset
        else str(existing["sensor_or_channel"])
    )
    mpoint = (
        _clean_opt(payload.measurement_point, max_len=200)
        if "measurement_point" in fset
        else existing["measurement_point"]
    )
    dnote = (
        _clean_opt(payload.duration_note, max_len=300) if "duration_note" in fset else existing["duration_note"]
    )
    rationale = _clean_opt(payload.rationale, max_len=1000) if "rationale" in fset else existing["rationale"]
    score = (
        _validate_finite(payload.discriminating_score, field="discriminating_score")
        if "discriminating_score" in fset
        else existing["discriminating_score"]
    )
    if "discriminating_job_ids" in fset:
        job_ids_json = (
            json.dumps(list(payload.discriminating_job_ids))
            if payload.discriminating_job_ids
            else None
        )
    else:
        job_ids_json = existing["discriminating_job_ids_json"]
    lifecycle = (
        payload.lifecycle_state
        if ("lifecycle_state" in fset and payload.lifecycle_state is not None)
        else existing["lifecycle_state"]
    )
    action_kind: UndoActionKind = (
        "retire"
        if lifecycle == "retired" and existing["lifecycle_state"] != "retired"
        else "update"
    )
    now = utc_now()
    connection.execute(
        """
        UPDATE blocker_measurements
        SET sensor_or_channel = ?, measurement_point = ?, duration_note = ?,
            rationale = ?, discriminating_score = ?, discriminating_job_ids_json = ?,
            written_by = ?, lifecycle_state = ?, updated_at = ?
        WHERE id = ? AND blocker_id = ? AND workspace_id = ?
        """,
        (
            sensor, mpoint, dnote, rationale, score, job_ids_json,
            written_by, lifecycle, now,
            measurement_id, blocker_id, workspace_id,
        ),
    )
    meas_row = connection.execute("SELECT * FROM blocker_measurements WHERE id = ?", (measurement_id,)).fetchone()
    undo_token = _record_undo(
        connection,
        workspace_id=workspace_id,
        entity_kind="measurement",
        entity_id=measurement_id,
        action_kind=action_kind,
        before_row=before_row,
        after_row=_row_dict(meas_row),
        written_by=written_by,
        now=now,
    )
    undo_tokens = _active_undo_tokens(connection, workspace_id)
    meas = _measurement_from_row(meas_row, undo_tokens)
    blocker = _read_blocker_single(connection, workspace_id, blocker_id)
    return BlockerMutationResponse(blocker=blocker, measurement=meas, undo_token=undo_token)


def retire_measurement(
    connection: sqlite3.Connection,
    workspace_id: str,
    blocker_id: str,
    measurement_id: str,
    *,
    written_by: WrittenBy = "user",
) -> BlockerMutationResponse:
    _ensure_workspace(connection, workspace_id)
    existing = connection.execute(
        "SELECT * FROM blocker_measurements WHERE id = ? AND blocker_id = ? AND workspace_id = ? AND lifecycle_state = 'live'",
        (measurement_id, blocker_id, workspace_id),
    ).fetchone()
    if existing is None:
        raise BlockerCoverageError("measurement_not_found", "Measurement was not found.", status_code=404)
    before_row = _row_dict(existing)
    now = utc_now()
    connection.execute(
        "UPDATE blocker_measurements SET lifecycle_state = 'retired', written_by = ?, updated_at = ? WHERE id = ?",
        (written_by, now, measurement_id),
    )
    after_row = _row_dict(
        connection.execute("SELECT * FROM blocker_measurements WHERE id = ?", (measurement_id,)).fetchone()
    )
    undo_token = _record_undo(
        connection,
        workspace_id=workspace_id,
        entity_kind="measurement",
        entity_id=measurement_id,
        action_kind="retire",
        before_row=before_row,
        after_row=after_row,
        written_by=written_by,
        now=now,
    )
    blocker = _read_blocker_single(connection, workspace_id, blocker_id)
    return BlockerMutationResponse(blocker=blocker, undo_token=undo_token)


def suggest_measurements_from_dynamic(
    connection: sqlite3.Connection,
    workspace_id: str,
    blocker_id: str,
    *,
    draft_id: str,
    job_ids: Sequence[str],
    noise: dict[str, dict[str, float]] | None = None,
    default_rel: float = 0.05,
    utc_offset_hours: float = 0.0,
    persist: bool = False,
    written_by: WrittenBy = "user",
) -> SuggestFromDynamicResponse:
    _ensure_workspace(connection, workspace_id)
    _require_live_blocker(connection, workspace_id, blocker_id)
    clean_draft_id = _clean_opt(draft_id, max_len=128)
    if not clean_draft_id:
        return SuggestFromDynamicResponse(
            status="refused",
            code="INVALID_DRAFT",
            reason="draft_id must be a non-empty string.",
        )
    clean_jobs = [str(jid).strip() for jid in job_ids if str(jid).strip()]
    if len(clean_jobs) < 2:
        refusal = discriminating_experiment.rank([], noise or {}, default_rel)
        return SuggestFromDynamicResponse(
            status="refused",
            code=str(refusal.get("code") or "TOO_FEW_RUNS"),
            reason=str(refusal.get("reason") or "At least two succeeded runs are needed"),
            ranking=refusal,
        )
    if len(clean_jobs) > 6:
        refusal = discriminating_experiment.rank([{} for _ in clean_jobs], noise or {}, default_rel)
        return SuggestFromDynamicResponse(
            status="refused",
            code=str(refusal.get("code") or "TOO_MANY_RUNS"),
            reason=str(refusal.get("reason") or "At most six succeeded runs can be compared"),
            ranking=refusal,
        )

    run_inputs: list[dict[str, Any]] = []
    for jid in clean_jobs:
        try:
            record = dynamic_jobs.status(workspace_id, clean_draft_id, jid)
            if record.get("status") != "succeeded":
                return SuggestFromDynamicResponse(
                    status="refused",
                    code="RUN_NOT_SUCCEEDED",
                    reason=f"Dynamic run {jid} is {record.get('status')}, not succeeded.",
                )
            manifest = dynamic_jobs.read_manifest(workspace_id, clean_draft_id, jid)
            channel_units = manifest.get("channels") or {}
            channels = [name for name in channel_units if name != "t_s"]
            arrays = dynamic_jobs.read_full_channels(workspace_id, clean_draft_id, jid, channels)
            try:
                start_epoch = dynamic_jobs.read_start_epoch(workspace_id, clean_draft_id, jid)
            except dynamic_jobs.DynamicJobError as exc:
                if exc.code == "RUN_START_UNKNOWN":
                    start_epoch = 0.0
                else:
                    raise
        except (dynamic_jobs.DynamicJobError, draft.DraftError, OSError, ValueError) as exc:
            return SuggestFromDynamicResponse(
                status="refused",
                code=getattr(exc, "code", "DYNAMIC_RUN_UNAVAILABLE"),
                reason=str(exc),
            )
        scenario_id = str(record.get("scenario_id") or (record.get("identity") or {}).get("scenario_id") or "run")
        run_inputs.append({
            "label": f"{scenario_id} · {jid[:8]}",
            "job_id": jid,
            "t_s": arrays["t_s"],
            **{name: arrays[name] for name in channels},
            "start_epoch": start_epoch,
            "utc_offset_hours": utc_offset_hours,
        })

    ranking = discriminating_experiment.rank(run_inputs, noise or {}, default_rel)
    if ranking.get("status") != "ok":
        return SuggestFromDynamicResponse(
            status="refused",
            code=str(ranking.get("code") or "RANKING_REFUSED"),
            reason=str(ranking.get("reason") or "Dynamic runs could not be ranked."),
            ranking=ranking,
        )

    proposals: list[SuggestedMeasurementProposal] = []
    for cand in ranking.get("candidates") or []:
        minutes = int(round(float(cand["clock_h"]) * 60.0)) % 1440
        clock = f"{minutes // 60:02d}:{minutes % 60:02d}"
        point = f"t={float(cand['elapsed_h']):.3g} h (clock {clock})"
        rationale = (
            f"Separates runs by {float(cand['score']):.3g}σ "
            f"({ranking.get('verdict')}; σ={float(cand['sigma']):.3g})"
        )
        proposals.append(
            SuggestedMeasurementProposal(
                sensor_or_channel=str(cand["channel"]),
                measurement_point=point,
                elapsed_h=float(cand["elapsed_h"]),
                clock_h=float(cand["clock_h"]),
                discriminating_score=float(cand["score"]),
                rationale=rationale,
                discriminating_job_ids=list(clean_jobs),
            )
        )

    created: list[BlockerMeasurementRead] = []
    if persist and proposals:
        existing_rows = connection.execute(
            "SELECT sensor_or_channel, measurement_point FROM blocker_measurements "
            "WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live'",
            (workspace_id, blocker_id),
        ).fetchall()
        existing_keys = {
            (str(r["sensor_or_channel"]).strip().casefold(), str(r["measurement_point"] or "").strip().casefold())
            for r in existing_rows
        }
        for prop in proposals[:3]:
            key = (prop.sensor_or_channel.strip().casefold(), prop.measurement_point.strip().casefold())
            if key in existing_keys:
                continue
            existing_keys.add(key)
            res = create_measurement(
                connection,
                workspace_id,
                blocker_id,
                MeasurementCreateRequest(
                    sensor_or_channel=prop.sensor_or_channel,
                    measurement_point=prop.measurement_point,
                    rationale=prop.rationale,
                    discriminating_score=prop.discriminating_score,
                    discriminating_job_ids=prop.discriminating_job_ids,
                ),
                written_by=written_by,
            )
            if res.measurement is not None:
                created.append(res.measurement)

    return SuggestFromDynamicResponse(
        status="ok",
        verdict=str(ranking.get("verdict") or ""),
        message=str(ranking.get("message") or ""),
        proposals=proposals,
        created_measurements=created,
        ranking=ranking,
    )


def _restore_row(
    connection: sqlite3.Connection,
    table: str,
    entity_id: str,
    before: dict[str, Any],
    now: str,
) -> None:
    if table == "design_blockers":
        connection.execute(
            """
            UPDATE design_blockers
            SET title = ?, description = ?, test_article = ?, priority = ?, status = ?,
                linked_variable_id = ?, linked_requirement_id = ?,
                kpi_category = ?, kpi_name = ?, kpi_estimate_value = ?, kpi_estimate_min = ?, kpi_estimate_max = ?,
                kpi_estimate_unit = ?, kpi_estimate_source = ?,
                residual_doubt_kind = ?, residual_doubt_note = ?,
                written_by = ?, lifecycle_state = ?, updated_at = ?
            WHERE id = ? AND workspace_id = ?
            """,
            (
                before["title"], before["description"], before["test_article"], before["priority"], before["status"],
                before["linked_variable_id"], before["linked_requirement_id"],
                before["kpi_category"], before["kpi_name"], before["kpi_estimate_value"],
                before["kpi_estimate_min"], before["kpi_estimate_max"],
                before["kpi_estimate_unit"], before["kpi_estimate_source"],
                before["residual_doubt_kind"], before["residual_doubt_note"],
                before["written_by"], before["lifecycle_state"], now,
                entity_id, before["workspace_id"],
            ),
        )
    elif table == "blocker_coverage_links":
        connection.execute(
            """
            UPDATE blocker_coverage_links
            SET evidence_kind = ?, component_id = ?, draft_id = ?, run_id = ?,
                validation_case_ref = ?, summary_note = ?,
                written_by = ?, lifecycle_state = ?, updated_at = ?
            WHERE id = ? AND workspace_id = ?
            """,
            (
                before["evidence_kind"], before["component_id"], before["draft_id"], before["run_id"],
                before["validation_case_ref"], before["summary_note"],
                before["written_by"], before["lifecycle_state"], now,
                entity_id, before["workspace_id"],
            ),
        )
    elif table == "blocker_measurements":
        connection.execute(
            """
            UPDATE blocker_measurements
            SET sensor_or_channel = ?, measurement_point = ?, duration_note = ?,
                rationale = ?, discriminating_score = ?, discriminating_job_ids_json = ?,
                written_by = ?, lifecycle_state = ?, updated_at = ?
            WHERE id = ? AND workspace_id = ?
            """,
            (
                before["sensor_or_channel"], before["measurement_point"], before["duration_note"],
                before["rationale"], before["discriminating_score"], before["discriminating_job_ids_json"],
                before["written_by"], before["lifecycle_state"], now,
                entity_id, before["workspace_id"],
            ),
        )


def undo_assistant_write(
    connection: sqlite3.Connection,
    workspace_id: str,
    undo_token: str,
) -> BlockerUndoResponse:
    _ensure_workspace(connection, workspace_id)
    row = connection.execute(
        "SELECT * FROM blocker_coverage_undo WHERE undo_token = ? AND workspace_id = ?",
        (undo_token, workspace_id),
    ).fetchone()
    if row is None:
        raise BlockerCoverageError("undo_token_not_found", "Undo token was not found.", status_code=404)
    if row["undone_at"] is not None:
        raise BlockerCoverageError("undo_already_applied", "Undo token has already been applied.", status_code=409)

    entity_kind: UndoEntityKind = row["entity_kind"]
    entity_id = str(row["entity_id"])
    action_kind: UndoActionKind = row["action_kind"]
    table = {
        "blocker": "design_blockers",
        "coverage_link": "blocker_coverage_links",
        "measurement": "blocker_measurements",
    }[entity_kind]
    now = utc_now()
    retired_children: list[str] = []

    if action_kind == "create":
        if entity_kind in {"blocker", "measurement"}:
            target = connection.execute(
                f"SELECT written_by FROM {table} WHERE id = ? AND workspace_id = ?",
                (entity_id, workspace_id),
            ).fetchone()
            if target is not None and target["written_by"] == "user":
                raise BlockerCoverageError(
                    "undo_conflict_user_edited",
                    f"Cannot undo assistant creation of {entity_kind} {entity_id} because it was edited by a user.",
                    status_code=409,
                )
        if entity_kind == "blocker":
            user_links = connection.execute(
                "SELECT id FROM blocker_coverage_links WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live' AND written_by = 'user'",
                (workspace_id, entity_id),
            ).fetchall()
            user_meas = connection.execute(
                "SELECT id FROM blocker_measurements WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live' AND written_by = 'user'",
                (workspace_id, entity_id),
            ).fetchall()
            user_children = [f"coverage_link:{r['id']}" for r in user_links] + [
                f"measurement:{r['id']}" for r in user_meas
            ]
            if user_children:
                raise BlockerCoverageError(
                    "undo_conflict_user_children",
                    f"Cannot undo assistant blocker creation while user-authored live children exist: {', '.join(user_children)}",
                    status_code=409,
                )
            assistant_links = connection.execute(
                "SELECT id FROM blocker_coverage_links WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live' AND written_by = 'assistant'",
                (workspace_id, entity_id),
            ).fetchall()
            assistant_meas = connection.execute(
                "SELECT id FROM blocker_measurements WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live' AND written_by = 'assistant'",
                (workspace_id, entity_id),
            ).fetchall()
            retired_children = [f"coverage_link:{r['id']}" for r in assistant_links] + [
                f"measurement:{r['id']}" for r in assistant_meas
            ]
            connection.execute(
                "UPDATE blocker_coverage_links SET lifecycle_state = 'retired', updated_at = ? "
                "WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live' AND written_by = 'assistant'",
                (now, workspace_id, entity_id),
            )
            connection.execute(
                "UPDATE blocker_measurements SET lifecycle_state = 'retired', updated_at = ? "
                "WHERE workspace_id = ? AND blocker_id = ? AND lifecycle_state = 'live' AND written_by = 'assistant'",
                (now, workspace_id, entity_id),
            )
            connection.execute(
                "UPDATE blocker_coverage_undo SET undone_at = ? "
                "WHERE workspace_id = ? AND undone_at IS NULL AND ("
                "(entity_kind = 'blocker' AND entity_id = ?) "
                "OR (entity_kind = 'coverage_link' AND entity_id IN (SELECT id FROM blocker_coverage_links WHERE blocker_id = ?)) "
                "OR (entity_kind = 'measurement' AND entity_id IN (SELECT id FROM blocker_measurements WHERE blocker_id = ?)))",
                (now, workspace_id, entity_id, entity_id, entity_id),
            )
        connection.execute(
            f"UPDATE {table} SET lifecycle_state = 'retired', updated_at = ? WHERE id = ? AND workspace_id = ?",
            (now, entity_id, workspace_id),
        )
        connection.execute(
            "UPDATE blocker_coverage_undo SET undone_at = ? "
            "WHERE workspace_id = ? AND entity_kind = ? AND entity_id = ? AND undone_at IS NULL",
            (now, workspace_id, entity_kind, entity_id),
        )
    else:
        before_raw = row["before_json"]
        if not before_raw:
            raise BlockerCoverageError("undo_snapshot_missing", "Undo snapshot is missing before state.", status_code=409)
        before = json.loads(before_raw)
        _restore_row(connection, table, entity_id, before, now)

    connection.execute(
        "UPDATE blocker_coverage_undo SET undone_at = ? WHERE undo_token = ? AND workspace_id = ?",
        (now, undo_token, workspace_id),
    )
    return BlockerUndoResponse(
        undo_token=undo_token,
        entity_kind=entity_kind,
        entity_id=entity_id,
        action_kind=action_kind,
        undone_at=now,
        retired_child_ids=retired_children,
    )
