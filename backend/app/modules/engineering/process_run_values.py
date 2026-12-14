"""Read-only process-run value resolution for case readiness and verdicts."""

from __future__ import annotations

import math
import re
from typing import Any

from app.modules.process_stack import draft, dynamic_jobs, results_view

DRAFT_ID_PATTERN = re.compile(r"[a-f0-9-]{36}\Z")
RUN_ID_PATTERN = re.compile(r"[a-f0-9]{32}\Z")


def parse_process_reference(reference: str) -> tuple[str, str] | None:
    if not isinstance(reference, str):
        return None
    match = re.fullmatch(r"process:([^:]+):([^:]+)", reference)
    if match is None:
        return None
    draft_id, run_id = match.groups()
    if DRAFT_ID_PATTERN.fullmatch(draft_id) is None or RUN_ID_PATTERN.fullmatch(run_id) is None:
        return None
    return draft_id, run_id


def _usable_run(run: dict[str, Any]) -> bool:
    outcome = run.get("outcome")
    return (
        run.get("action") == "run"
        and run.get("status") == "completed"
        and isinstance(outcome, dict)
        and outcome.get("state") == "converged"
    )


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _quantity_from_results(results: dict[str, Any], quantity: str) -> tuple[float, str] | None:
    for kpi in results.get("kpis", []) if isinstance(results.get("kpis"), list) else []:
        if not isinstance(kpi, dict):
            continue
        if kpi.get("id") == quantity and kpi.get("status") == "available":
            value = _finite_number(kpi.get("value"))
            unit = kpi.get("unit")
            if value is not None and isinstance(unit, str) and unit.strip():
                return value, unit.strip()

    if "." in quantity:
        tag, key = quantity.split(".", 1)
        units = results.get("units")
        if isinstance(units, dict):
            unit_result = units.get(tag)
            if isinstance(unit_result, dict):
                quantities = unit_result.get("quantities")
                if isinstance(quantities, dict):
                    item = quantities.get(key)
                    if isinstance(item, dict):
                        value = _finite_number(item.get("value"))
                        unit = item.get("unit")
                        if value is not None and isinstance(unit, str) and unit.strip():
                            return value, unit.strip()

        streams = results.get("streams")
        if isinstance(streams, dict):
            stream_result = streams.get(tag)
            if isinstance(stream_result, dict):
                item = stream_result.get(key)
                if isinstance(item, dict):
                    value = _finite_number(item.get("value"))
                    unit = item.get("unit")
                    if value is not None and isinstance(unit, str) and unit.strip():
                        return value, unit.strip()
    return None


_READ_ERRORS = (
    draft.DraftError,
    dynamic_jobs.DynamicJobError,
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
)


def _process_results(workspace_id: str, draft_id: str, run: dict[str, Any]) -> dict[str, Any] | None:
    """Results view of one run at its own revision, as ``draft.run_results`` builds it; None when unreadable."""
    try:
        document = draft.load_revision(draft.draft_dir(workspace_id, draft_id), run["draft_revision"])["document"]
        results = results_view.build(run, document)
    except _READ_ERRORS:
        return None
    return results if isinstance(results, dict) else None


def _usable_runs(workspace_id: str) -> list[tuple[str, str, str, dict[str, Any]]]:
    """(started_at, draft_id, label, run) of every usable run in the 20 newest drafts, newest first."""
    try:
        drafts = draft.list_drafts(workspace_id)[:20]
    except _READ_ERRORS:
        return []
    rows: list[tuple[str, str, str, dict[str, Any]]] = []
    for draft_row in drafts:
        draft_id = draft_row.get("draft_id") if isinstance(draft_row, dict) else None
        if not isinstance(draft_id, str) or DRAFT_ID_PATTERN.fullmatch(draft_id) is None:
            continue
        try:
            runs = draft.list_runs(draft.draft_dir(workspace_id, draft_id))
        except _READ_ERRORS:
            continue
        name = draft_row.get("name")
        label = f'Diagramma "{name}"' if isinstance(name, str) and name else "Diagramma"
        for run in runs:
            if not isinstance(run, dict) or not _usable_run(run):
                continue
            run_id = run.get("run_id")
            if isinstance(run_id, str) and RUN_ID_PATTERN.fullmatch(run_id) is not None:
                rows.append((str(run.get("started_at") or ""), draft_id, label, run))
    rows.sort(key=lambda row: row[0], reverse=True)
    return rows


def newest_process_run_value(workspace_id: str, quantity: str) -> tuple[str, str, float, str] | None:
    """(reference, label, value, unit) of the newest usable process run carrying quantity, or None."""
    for _started_at, draft_id, label, run in _usable_runs(workspace_id):
        results = _process_results(workspace_id, draft_id, run)
        resolved = None if results is None else _quantity_from_results(results, quantity)
        if resolved is not None:
            return f"process:{draft_id}:{run['run_id']}", label, *resolved
    return None


def has_usable_process_run(workspace_id: str) -> bool:
    """Return whether the workspace has any converged process run in its newest drafts."""
    return bool(_usable_runs(workspace_id))


def resolve_process_run_reference(
    workspace_id: str, reference: str, quantity: str
) -> tuple[str, tuple[float, str] | None]:
    """Return an existing verdict code and, on success, the resolved (value, unit)."""
    parsed = parse_process_reference(reference)
    if parsed is None:
        return "run_not_found", None
    draft_id, run_id = parsed
    try:
        run = draft.get_run(workspace_id, draft_id, run_id)
    except _READ_ERRORS:
        return "run_not_found", None
    if not _usable_run(run):
        return "run_not_usable", None
    results = _process_results(workspace_id, draft_id, run)
    if results is None:
        return "run_not_usable", None
    resolved = _quantity_from_results(results, quantity)
    if resolved is None:
        return "run_lacks_quantity", None
    return "ok", resolved


_DYNAMIC_PRODUCTIVITY_FIELDS: dict[str, str] = {
    "volumetric_kg_m3_day": "kg/(m^3*d)",
    "areal_kg_m2_day": "kg/(m^2*d)",
    "harvest_kg": "kg",
}

_DYNAMIC_LOOP_FIELDS: dict[str, str] = {
    "volumetric_kg_m3_day": "kg/(m^3*d)",
    "harvest_kg": "kg",
}

_DYNAMIC_ALIASES: dict[str, tuple[str, str]] = {
    "volumetric_productivity": ("volumetric_kg_m3_day", "kg/(m^3*d)"),
    "areal_productivity": ("areal_kg_m2_day", "kg/(m^2*d)"),
    "harvest_kg": ("harvest_kg", "kg"),
}


def parse_dynamic_reference(reference: str) -> tuple[str, str] | None:
    """Parse ``dynamic:<draft_id>:<job_id>`` when both IDs match ``DRAFT_ID_PATTERN``."""
    if not isinstance(reference, str):
        return None
    match = re.fullmatch(r"dynamic:([^:]+):([^:]+)", reference)
    if match is None:
        return None
    draft_id, job_id = match.groups()
    if DRAFT_ID_PATTERN.fullmatch(draft_id) is None or DRAFT_ID_PATTERN.fullmatch(job_id) is None:
        return None
    return draft_id, job_id


def _dynamic_run_label(draft_name: Any, scenario_id: Any) -> str:
    name = draft_name.strip() if isinstance(draft_name, str) and draft_name.strip() else ""
    scenario = scenario_id.strip() if isinstance(scenario_id, str) and scenario_id.strip() else ""
    if name and scenario:
        return f'Dinamica "{name}" ({scenario})'
    if name:
        return f'Dinamica "{name}"'
    if scenario:
        return f"Dinamica ({scenario})"
    return "Dinamica"


def _quantity_from_dynamic_manifest(manifest: dict[str, Any], quantity: str) -> tuple[float, str] | None:
    """Resolve a supported dynamic manifest quantity to ``(finite_float, unit)`` or ``None``."""
    if not isinstance(manifest, dict) or not isinstance(quantity, str):
        return None
    if quantity in _DYNAMIC_ALIASES:
        field, unit = _DYNAMIC_ALIASES[quantity]
        productivity = manifest.get("productivity")
        if isinstance(productivity, dict):
            value = _finite_number(productivity.get(field))
            if value is not None:
                return value, unit
        return None
    if quantity == "campaign_net_productivity":
        campaign = manifest.get("campaign")
        if isinstance(campaign, dict) and len(campaign) == 1:
            loop_entry = next(iter(campaign.values()))
            if isinstance(loop_entry, dict):
                summary = loop_entry.get("summary")
                if isinstance(summary, dict):
                    value = _finite_number(
                        summary.get("mean_last_k_net_volumetric_productivity_kg_m3_day")
                    )
                    if value is not None:
                        return value, "kg/(m^3*d)"
        return None
    parts = quantity.split(".")
    if len(parts) == 2 and parts[0] == "productivity":
        field = parts[1]
        prod_unit = _DYNAMIC_PRODUCTIVITY_FIELDS.get(field)
        if prod_unit is not None:
            productivity = manifest.get("productivity")
            if isinstance(productivity, dict):
                value = _finite_number(productivity.get(field))
                if value is not None:
                    return value, prod_unit
        return None
    if len(parts) == 3 and parts[0] == "productivity_loop":
        _, loop_id, field = parts
        loop_unit = _DYNAMIC_LOOP_FIELDS.get(field)
        if loop_id and loop_unit is not None:
            prod_loop = manifest.get("productivity_loop")
            if isinstance(prod_loop, dict):
                loop_entry = prod_loop.get(loop_id)
                if isinstance(loop_entry, dict):
                    value = _finite_number(loop_entry.get(field))
                    if value is not None:
                        return value, loop_unit
        return None
    return None


def _succeeded_dynamic_jobs(workspace_id: str) -> list[tuple[str, str, str, str, dict[str, Any]]]:
    """(timestamp, job_id, draft_id, label, job) of succeeded dynamic jobs in the 20 newest drafts, newest first."""
    try:
        drafts = draft.list_drafts(workspace_id)[:20]
    except _READ_ERRORS:
        return []
    rows: list[tuple[str, str, str, str, dict[str, Any]]] = []
    for draft_row in drafts:
        draft_id = draft_row.get("draft_id") if isinstance(draft_row, dict) else None
        if not isinstance(draft_id, str) or DRAFT_ID_PATTERN.fullmatch(draft_id) is None:
            continue
        try:
            jobs = dynamic_jobs.list_jobs(workspace_id, draft_id)
        except _READ_ERRORS:
            continue
        draft_name = draft_row.get("name")
        for job in jobs:
            if not isinstance(job, dict) or job.get("status") != "succeeded":
                continue
            job_id = job.get("job_id")
            if not isinstance(job_id, str) or DRAFT_ID_PATTERN.fullmatch(job_id) is None:
                continue
            timestamp = str(job.get("finished_at") or job.get("started_at") or "")
            label = _dynamic_run_label(draft_name, job.get("scenario_id"))
            rows.append((timestamp, job_id, draft_id, label, job))
    rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return rows


def has_usable_dynamic_run(workspace_id: str) -> bool:
    """Return whether the workspace has any succeeded, manifest-verified dynamic run in its newest drafts."""
    for _timestamp, job_id, draft_id, _label, _job in _succeeded_dynamic_jobs(workspace_id):
        try:
            manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)
        except _READ_ERRORS:
            continue
        if isinstance(manifest, dict):
            return True
    return False


def dynamic_run_is_current(workspace_id: str, draft_id: str, job_id: str) -> bool:
    """Whether the dynamic job is current by its owner's rule (draft content unchanged since it ran); unknown is not."""
    try:
        return dynamic_jobs.status(workspace_id, draft_id, job_id).get("current") is True
    except _READ_ERRORS:
        return False


def newest_dynamic_run_value(workspace_id: str, quantity: str) -> tuple[str, str, float, str] | None:
    """(reference, label, value, unit) of the newest usable dynamic run carrying quantity, or None."""
    for _timestamp, job_id, draft_id, label, _job in _succeeded_dynamic_jobs(workspace_id):
        try:
            manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)
        except _READ_ERRORS:
            continue
        if not isinstance(manifest, dict):
            continue
        resolved = _quantity_from_dynamic_manifest(manifest, quantity)
        if resolved is not None:
            return f"dynamic:{draft_id}:{job_id}", label, *resolved
    return None


def current_dynamic_run_values(workspace_id: str, quantity: str) -> list[tuple[str, str, float, str]]:
    """(reference, label, value, unit) of the newest current dynamic run per (draft, scenario) carrying quantity.

    A run is current by its owner's rule (draft content unchanged since it ran); unknown is not current (spec 485).
    """
    seen: set[tuple[str, str]] = set()
    values: list[tuple[str, str, float, str]] = []
    for _timestamp, job_id, draft_id, label, job in _succeeded_dynamic_jobs(workspace_id):
        key = (draft_id, str(job.get("scenario_id")))
        if key in seen or not dynamic_run_is_current(workspace_id, draft_id, job_id):
            continue
        try:
            manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)
        except _READ_ERRORS:
            continue
        resolved = _quantity_from_dynamic_manifest(manifest, quantity) if isinstance(manifest, dict) else None
        if resolved is not None:
            seen.add(key)
            values.append((f"dynamic:{draft_id}:{job_id}", label, *resolved))
    return values


def resolve_dynamic_run_reference(
    workspace_id: str, reference: str, quantity: str
) -> tuple[str, tuple[float, str] | None]:
    """Return an existing verdict code and, on success, the resolved (value, unit)."""
    parsed = parse_dynamic_reference(reference)
    if parsed is None:
        return "run_not_found", None
    draft_id, job_id = parsed
    try:
        record = dynamic_jobs.status(workspace_id, draft_id, job_id)
    except dynamic_jobs.DynamicJobError as exc:
        if exc.code in {"job_not_found", "workspace_not_found", "draft_not_found"}:
            return "run_not_found", None
        return "run_not_usable", None
    except _READ_ERRORS:
        return "run_not_found", None
    if not isinstance(record, dict) or record.get("status") != "succeeded":
        return "run_not_usable", None
    try:
        manifest = dynamic_jobs.read_manifest(workspace_id, draft_id, job_id)
    except _READ_ERRORS:
        return "run_not_usable", None
    if not isinstance(manifest, dict):
        return "run_not_usable", None
    resolved = _quantity_from_dynamic_manifest(manifest, quantity)
    if resolved is None:
        return "run_lacks_quantity", None
    return "ok", resolved
