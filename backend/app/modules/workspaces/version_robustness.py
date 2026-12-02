"""Deterministic scenario-envelope robustness evaluation across Design project versions (spec 411).

Read-only: reads stored dynamic run records and SHA-256 verified manifests under
``data_root / process_dynamic / <workspace_id>``; writes nothing.
"""
from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.paths import build_paths
from app.modules.process_stack import dynamic_jobs

MAX_VERSIONS = 20
MAX_SCENARIOS = 32
_SENSES = ("minimize", "maximize")


class RobustnessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_ids: list[str] | None = Field(default=None, max_length=200)
    scenario_ids: list[str] | None = Field(default=None, max_length=200)
    metric: str = Field(default="volumetric_productivity", min_length=1, max_length=100)
    sense: str = Field(default="maximize", min_length=1, max_length=32)
    require_common_scenarios: bool = True


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _extract_productivity_field(field: str) -> Callable[[dict[str, Any]], float | None]:
    def _extractor(manifest: dict[str, Any]) -> float | None:
        productivity = manifest.get("productivity")
        if not isinstance(productivity, dict):
            return None
        return _finite(productivity.get(field))

    return _extractor


def _extract_campaign_net_productivity(manifest: dict[str, Any]) -> float | None:
    campaign = manifest.get("campaign")
    if not isinstance(campaign, dict):
        return None
    loops = campaign.get("loops")
    if not isinstance(loops, dict):
        return None
    values: list[float] = []
    for loop_data in loops.values():
        if not isinstance(loop_data, dict):
            continue
        summary = loop_data.get("summary")
        if not isinstance(summary, dict):
            continue
        val = _finite(summary.get("mean_last_k_net_volumetric_productivity_kg_m3_day"))
        if val is not None:
            values.append(val)
    if not values:
        return None
    return sum(values) / len(values)


METRICS: dict[str, dict[str, Any]] = {
    "volumetric_productivity": {
        "unit": "kg/m3/day",
        "default_sense": "maximize",
        "extractor": _extract_productivity_field("volumetric_kg_m3_day"),
    },
    "harvest_kg": {
        "unit": "kg",
        "default_sense": "maximize",
        "extractor": _extract_productivity_field("harvest_kg"),
    },
    "areal_productivity": {
        "unit": "kg/m2/day",
        "default_sense": "maximize",
        "extractor": _extract_productivity_field("areal_kg_m2_day"),
    },
    "campaign_net_productivity": {
        "unit": "kg/m3/day",
        "default_sense": "maximize",
        "extractor": _extract_campaign_net_productivity,
    },
}


def available_metrics_metadata() -> list[dict[str, str]]:
    return [
        {"name": name, "unit": spec["unit"], "default_sense": spec["default_sense"]}
        for name, spec in METRICS.items()
    ]


def _refuse(code: str, reason: str) -> dict[str, Any]:
    return {"status": "refused", "code": code, "reason": reason}


def _linear_percentile(sorted_values: list[float], q: float) -> float:
    """Linear-interpolation percentile matching NumPy method='linear'."""
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = (q / 100.0) * (n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_values[lo]
    frac = pos - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


def _resolve_envelope(
    versions: list[dict[str, Any]],
    scenario_ids: list[str] | None,
) -> list[str]:
    if scenario_ids is not None:
        return [s for s in dict.fromkeys(scenario_ids) if isinstance(s, str) and s.strip()]
    union: set[str] = set()
    for version in versions:
        scenarios = version.get("scenarios") or {}
        for sid, raw in scenarios.items():
            if isinstance(sid, str) and sid.strip() and _finite(raw) is not None:
                union.add(sid)
    return sorted(union)


def _compute_version_stats(
    version: dict[str, Any],
    envelope: list[str],
    sense: str,
) -> dict[str, Any]:
    raw_scenarios = version.get("scenarios") or {}
    scenario_values: dict[str, float] = {}
    covered: list[str] = []
    missing: list[str] = []
    for sid in envelope:
        val = _finite(raw_scenarios.get(sid))
        if val is not None:
            scenario_values[sid] = val
            covered.append(sid)
        else:
            missing.append(sid)

    pairs = list(scenario_values.items())
    sorted_vals = sorted(v for _, v in pairs)
    mean_val = sum(sorted_vals) / len(sorted_vals)
    p10 = _linear_percentile(sorted_vals, 10.0)
    p50 = _linear_percentile(sorted_vals, 50.0)
    p90 = _linear_percentile(sorted_vals, 90.0)

    if sense == "maximize":
        worst_val, worst_sid = min((v, s) for s, v in pairs)
        neg_best, best_sid = min((-v, s) for s, v in pairs)
        best_val = -neg_best
        spread = best_val - worst_val
        fragility_ratio = (worst_val / best_val) if best_val > 0.0 else None
    else:
        best_val, best_sid = min((v, s) for s, v in pairs)
        neg_worst, worst_sid = min((-v, s) for s, v in pairs)
        worst_val = -neg_worst
        spread = worst_val - best_val
        fragility_ratio = (best_val / worst_val) if worst_val > 0.0 else None

    return {
        "id": version["id"],
        "label": version["label"],
        "worst_case": worst_val,
        "worst_scenario_id": worst_sid,
        "best_case": best_val,
        "best_scenario_id": best_sid,
        "mean": mean_val,
        "p10": p10,
        "p50": p50,
        "p90": p90,
        "spread": spread,
        "fragility_ratio": fragility_ratio,
        "covered_scenarios": covered,
        "missing_scenarios": missing,
        "scenario_values": scenario_values,
    }


def evaluate_robustness(
    versions: list[dict[str, Any]],
    *,
    metric: str = "volumetric_productivity",
    sense: str = "maximize",
    scenario_ids: list[str] | None = None,
    require_common_scenarios: bool = True,
) -> dict[str, Any]:
    """Evaluate scenario-envelope robustness across versions and detect fragile winners."""
    if metric not in METRICS:
        return _refuse("unknown_metric", f"Unknown robustness metric '{metric}'.")
    if sense not in _SENSES:
        return _refuse("unknown_sense", f"Sense '{sense}' must be minimize or maximize.")

    envelope = _resolve_envelope(versions, scenario_ids)
    if len(envelope) < 2:
        return _refuse(
            "too_few_scenarios",
            f"At least 2 scenarios are required for robustness evaluation (found {len(envelope)}).",
        )
    if len(envelope) > MAX_SCENARIOS:
        return _refuse(
            "too_many_scenarios",
            f"At most {MAX_SCENARIOS} scenarios can be evaluated at once (found {len(envelope)}).",
        )

    comparable: list[dict[str, Any]] = []
    incomplete: list[dict[str, Any]] = []
    for version in sorted(versions, key=lambda v: (v["label"], v["id"])):
        raw_scenarios = version.get("scenarios") or {}
        covered = [sid for sid in envelope if _finite(raw_scenarios.get(sid)) is not None]
        missing = [sid for sid in envelope if _finite(raw_scenarios.get(sid)) is None]
        is_comparable = (not missing) if require_common_scenarios else (len(covered) >= 2)
        if is_comparable:
            comparable.append(_compute_version_stats(version, envelope, sense))
        else:
            incomplete.append({
                "id": version["id"],
                "label": version["label"],
                "covered_scenarios": covered,
                "missing_scenarios": missing,
            })

    if len(comparable) < 2:
        return _refuse(
            "too_few_comparable_versions",
            f"Only {len(comparable)} version(s) have comparable scenario coverage; at least 2 are needed."
            + (f" {len(incomplete)} version(s) are incomplete." if incomplete else ""),
        )

    sign = -1.0 if sense == "maximize" else 1.0
    comparable.sort(
        key=lambda r: (
            sign * r["worst_case"],
            sign * r["p50"],
            sign * r["mean"],
            r["label"],
            r["id"],
        )
    )
    for idx, row in enumerate(comparable, start=1):
        row["rank"] = idx

    robust = comparable[0]
    best_day = min(
        comparable,
        key=lambda r: (
            sign * r["best_case"],
            sign * r["worst_case"],
            sign * r["p50"],
            sign * r["mean"],
            r["label"],
            r["id"],
        ),
    )

    is_fragile = (
        (best_day["worst_case"] < robust["worst_case"])
        if sense == "maximize"
        else (best_day["worst_case"] > robust["worst_case"])
    )

    if is_fragile:
        verb = "drops to" if sense == "maximize" else "worsens to"
        fragile_best: dict[str, Any] = {
            "detected": True,
            "best_day_version_id": best_day["id"],
            "best_day_label": best_day["label"],
            "best_day_value": best_day["best_case"],
            "best_day_scenario_id": best_day["best_scenario_id"],
            "best_day_worst_value": best_day["worst_case"],
            "best_day_worst_scenario_id": best_day["worst_scenario_id"],
            "robust_version_id": robust["id"],
            "robust_label": robust["label"],
            "robust_worst_value": robust["worst_case"],
            "robust_worst_scenario_id": robust["worst_scenario_id"],
            "summary": (
                f"{best_day['label']} wins on {best_day['best_scenario_id']} "
                f"({best_day['best_case']:.4g}) but {verb} {best_day['worst_case']:.4g} "
                f"on {best_day['worst_scenario_id']}, behind {robust['label']} "
                f"({robust['worst_case']:.4g} on {robust['worst_scenario_id']})."
            ),
        }
    else:
        fragile_best = {
            "detected": False,
            "robust_version_id": robust["id"],
            "robust_label": robust["label"],
            "summary": (
                f"No fragile best-day winner: {robust['label']} leads on worst-case "
                f"({robust['worst_case']:.4g} on {robust['worst_scenario_id']})."
            ),
        }

    message = (
        f"Evaluated {len(comparable)} version(s) across {len(envelope)} scenario(s) "
        f"for {metric} ({sense}). Most robust by worst-case: {robust['label']}."
    )
    if is_fragile:
        message += f" Fragile best-day winner exposed: {best_day['label']}."
    if incomplete:
        message += f" {len(incomplete)} version(s) lack full scenario coverage."

    return {
        "status": "ok",
        "message": message,
        "metric": metric,
        "sense": sense,
        "require_common_scenarios": require_common_scenarios,
        "envelope_scenarios": envelope,
        "ranking": comparable,
        "incomplete": incomplete,
        "fragile_best": fragile_best,
    }


def _collect_workspace_scenarios(
    workspace_id: str,
    extractor: Callable[[dict[str, Any]], float | None],
) -> tuple[dict[str, float], int]:
    """Scan process_dynamic/<workspace_id>/*/job.json (read-only), verify manifests, and extract metric."""
    if not dynamic_jobs._ID_RE.fullmatch(workspace_id) or workspace_id in {".", ".."}:
        return {}, 0
    root = build_paths().data_root / "process_dynamic" / workspace_id
    if not root.is_dir():
        return {}, 0

    candidates_by_scenario: dict[str, list[tuple[str, str, Any, dict[str, Any]]]] = {}
    skipped_corrupt = 0

    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        job_path = entry / "job.json"
        if not job_path.is_file():
            continue
        try:
            record = dynamic_jobs._read_json(job_path)
        except dynamic_jobs.DynamicJobError:
            skipped_corrupt += 1
            continue
        if record.get("status") != "succeeded":
            continue
        scenario_id = record.get("scenario_id")
        if not isinstance(scenario_id, str) or not scenario_id.strip():
            continue
        created_at = str(record.get("created_at") or "")
        job_id = str(record.get("job_id") or entry.name)
        candidates_by_scenario.setdefault(scenario_id, []).append((created_at, job_id, entry, record))

    scenarios: dict[str, float] = {}
    for scenario_id, candidates in candidates_by_scenario.items():
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        for _, _, job_dir, record in candidates:
            try:
                dynamic_jobs._verify(job_dir, record, "manifest")
                manifest = dynamic_jobs._read_json(job_dir / "manifest.json")
            except dynamic_jobs.DynamicJobError:
                skipped_corrupt += 1
                continue
            value = extractor(manifest)
            if value is not None:
                scenarios[scenario_id] = value
            break

    return scenarios, skipped_corrupt


def robustness_for_project(
    connection: sqlite3.Connection,
    project_id: str,
    request: RobustnessRequest | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Collect scenario metrics for a Design project's versions and evaluate robustness."""
    req = (
        request
        if isinstance(request, RobustnessRequest)
        else RobustnessRequest.model_validate(request or {})
    )

    project = connection.execute(
        "SELECT id FROM workspaces WHERE id = ? AND status != 'design_version'",
        (project_id,),
    ).fetchone()
    if project is None:
        raise HTTPException(404, detail="Project not found.")

    if req.version_ids is None:
        rows = connection.execute(
            "SELECT id, label, data_workspace_id FROM design_project_versions "
            "WHERE project_id = ? ORDER BY created_at, id",
            (project_id,),
        ).fetchall()
    else:
        rows = []
        for version_id in dict.fromkeys(req.version_ids):
            row = connection.execute(
                "SELECT id, label, data_workspace_id FROM design_project_versions "
                "WHERE id = ? AND project_id = ?",
                (version_id, project_id),
            ).fetchone()
            if row is None:
                raise HTTPException(404, detail="Design version not found in this project.")
            rows.append(row)

    metric_spec = METRICS.get(req.metric)
    unit = metric_spec["unit"] if metric_spec is not None else None
    extractor = metric_spec["extractor"] if metric_spec is not None else None

    versions: list[dict[str, Any]] = []
    available_scenarios_set: set[str] = set()
    skipped_corrupt_runs = 0

    if len(rows) <= MAX_VERSIONS and extractor is not None:
        for row in rows:
            scenarios, skipped = _collect_workspace_scenarios(row["data_workspace_id"], extractor)
            skipped_corrupt_runs += skipped
            available_scenarios_set.update(scenarios.keys())
            versions.append({
                "id": row["id"],
                "label": row["label"],
                "scenarios": scenarios,
            })

    if metric_spec is None:
        result = _refuse("unknown_metric", f"Unknown robustness metric '{req.metric}'.")
    elif len(rows) > MAX_VERSIONS:
        result = _refuse("too_many_versions", f"At most {MAX_VERSIONS} versions can be compared at once.")
    else:
        result = evaluate_robustness(
            versions,
            metric=req.metric,
            sense=req.sense,
            scenario_ids=req.scenario_ids,
            require_common_scenarios=req.require_common_scenarios,
        )

    result["available_scenarios"] = sorted(available_scenarios_set)
    result["available_metrics"] = available_metrics_metadata()
    result["version_count"] = len(rows)
    result["unit"] = unit
    result["skipped_corrupt_runs"] = skipped_corrupt_runs
    return result
