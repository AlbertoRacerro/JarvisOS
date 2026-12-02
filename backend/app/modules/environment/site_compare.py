"""Deterministic, read-only site/environment profile swap and delta comparison (spec 413)."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.paths import build_paths
from app.modules.economics.service import evaluate_economics, load_workspace_economics
from app.modules.environment import profiles
from app.modules.process_stack import dynamic_jobs

_SITE_FIELDS = ("name", "latitude", "longitude", "elevation_m", "timezone", "water_body")


class SiteProfileCompareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_profile_id: str = Field(..., min_length=1, max_length=128)
    candidate_profile_id: str = Field(..., min_length=1, max_length=128)
    draft_id: str | None = Field(default=None, min_length=1, max_length=128)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) else None


def _rel_pct(delta: float, baseline: float) -> float | None:
    if abs(baseline) <= 1e-12:
        return None
    return (delta / baseline) * 100.0


def _site_snapshot(profile: dict[str, Any]) -> dict[str, Any] | None:
    prov = profile.get("provenance")
    if not isinstance(prov, dict):
        return None
    snap = prov.get("site_snapshot")
    if not isinstance(snap, dict):
        return None
    return {field: snap.get(field) for field in _SITE_FIELDS}


def _channel_stats(values: Any) -> dict[str, float] | None:
    if not isinstance(values, list):
        return None
    nums = [v for raw in values if (v := _finite(raw)) is not None]
    if not nums:
        return None
    return {
        "mean": sum(nums) / len(nums),
        "min": min(nums),
        "max": max(nums),
    }


def _compare_forcing(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    base_ch = baseline.get("channels")
    cand_ch = candidate.get("channels")
    base_units = baseline.get("units")
    cand_units = candidate.get("units")
    if not isinstance(base_ch, dict):
        base_ch = {}
    if not isinstance(cand_ch, dict):
        cand_ch = {}
    if not isinstance(base_units, dict):
        base_units = {}
    if not isinstance(cand_units, dict):
        cand_units = {}

    ordered_keys = [k for k in profiles.CHANNELS if k in base_ch or k in cand_ch]
    extra_keys = sorted((set(base_ch) | set(cand_ch)) - set(ordered_keys))

    channels_out: dict[str, Any] = {}
    deltas: list[dict[str, Any]] = []

    for channel in [*ordered_keys, *extra_keys]:
        base_stats = _channel_stats(base_ch.get(channel))
        cand_stats = _channel_stats(cand_ch.get(channel))
        unit = str(
            cand_units.get(channel)
            or base_units.get(channel)
            or profiles.CHANNELS.get(channel, ("",))[0]
        )
        mean_delta: float | None = None
        mean_rel_pct: float | None = None
        peak_delta: float | None = None
        if base_stats is not None and cand_stats is not None:
            mean_delta = cand_stats["mean"] - base_stats["mean"]
            mean_rel_pct = _rel_pct(mean_delta, base_stats["mean"])
            peak_delta = cand_stats["max"] - base_stats["max"]
            deltas.append(
                {
                    "domain": "forcing",
                    "metric": channel,
                    "unit": unit,
                    "baseline": base_stats["mean"],
                    "candidate": cand_stats["mean"],
                    "delta": mean_delta,
                    "relative_delta_pct": mean_rel_pct,
                }
            )
        channels_out[channel] = {
            "unit": unit,
            "baseline": base_stats,
            "candidate": cand_stats,
            "mean_delta": mean_delta,
            "mean_relative_delta_pct": mean_rel_pct,
            "peak_delta": peak_delta,
        }
    return channels_out, deltas


def _run_profile_ids(record: dict[str, Any], manifest: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    fp = manifest.get("forcing_profile_id")
    if isinstance(fp, str) and fp:
        ids.add(fp)
    for source in (manifest.get("profile_refs"), (record.get("identity") or {}).get("profile_refs")):
        if not isinstance(source, list):
            continue
        for ref in source:
            if not isinstance(ref, dict):
                continue
            for key in ("profile_id", "digest"):
                val = ref.get(key)
                if isinstance(val, str) and val:
                    ids.add(val)
    return ids


def _extract_process_kpis(manifest: dict[str, Any]) -> dict[str, tuple[float, str]]:
    out: dict[str, tuple[float, str]] = {}
    prod = manifest.get("productivity")
    if isinstance(prod, dict):
        for name, field, unit in (
            ("volumetric_productivity", "volumetric_kg_m3_day", "kg/m3/day"),
            ("harvest_kg", "harvest_kg", "kg"),
            ("areal_productivity", "areal_kg_m2_day", "kg/m2/day"),
        ):
            val = _finite(prod.get(field))
            if val is not None:
                out[name] = (val, unit)
    campaign = manifest.get("campaign")
    if isinstance(campaign, dict) and isinstance(campaign.get("loops"), dict):
        vals = [
            v
            for loop in campaign["loops"].values()
            if isinstance(loop, dict)
            and isinstance(loop.get("summary"), dict)
            and (v := _finite(loop["summary"].get("mean_last_k_net_volumetric_productivity_kg_m3_day"))) is not None
        ]
        if vals:
            out["campaign_net_productivity"] = (sum(vals) / len(vals), "kg/m3/day")
    return out


def _scan_dynamic_runs(
    workspace_id: str,
    baseline_profile_id: str,
    candidate_profile_id: str,
    draft_id: str | None,
) -> tuple[dict[str, Any], list[dict[str, Any]], float | None, float | None]:
    if not dynamic_jobs._ID_RE.fullmatch(workspace_id) or workspace_id in {".", ".."}:
        return (
            {
                "status": "rerun_required",
                "draft_id": draft_id,
                "baseline_job_id": None,
                "candidate_job_id": None,
                "missing_profile_ids": [baseline_profile_id, candidate_profile_id],
                "metrics": {},
            },
            [],
            None,
            None,
        )

    if draft_id is not None and (not dynamic_jobs._ID_RE.fullmatch(draft_id) or draft_id in {".", ".."}):
        raise HTTPException(status_code=422, detail={"error": "Invalid draft_id."})

    root = build_paths().data_root / "process_dynamic" / workspace_id
    runs: list[tuple[str, str, str, dict[str, Any], dict[str, Any]]] = []
    if root.is_dir():
        for job_path in root.glob("*/job.json"):
            try:
                record = json.loads(job_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(record, dict):
                continue
            if record.get("status") != "succeeded" or record.get("workspace_id") != workspace_id:
                continue
            rec_draft = record.get("draft_id")
            if not isinstance(rec_draft, str) or not rec_draft:
                continue
            if draft_id is not None and rec_draft != draft_id:
                continue
            job_dir: Path = job_path.parent
            try:
                manifest_path = dynamic_jobs._verify(job_dir, record, "manifest")
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (dynamic_jobs.DynamicJobError, OSError, json.JSONDecodeError):
                continue
            if not isinstance(manifest, dict):
                continue
            ts = str(record.get("finished_at") or record.get("created_at") or "")
            job_id = str(record.get("job_id") or job_dir.name)
            runs.append((ts, job_id, rec_draft, record, manifest))

    runs.sort(key=lambda item: (item[0], item[1]), reverse=True)

    by_draft: dict[str, dict[str, tuple[str, str, dict[str, Any]]]] = {}
    any_base = False
    any_cand = False
    for ts, job_id, rec_draft, record, manifest in runs:
        pids = _run_profile_ids(record, manifest)
        slot = by_draft.setdefault(rec_draft, {})
        if baseline_profile_id in pids:
            any_base = True
            slot.setdefault("baseline", (ts, job_id, manifest))
        if candidate_profile_id in pids:
            any_cand = True
            slot.setdefault("candidate", (ts, job_id, manifest))

    paired_draft: str | None = draft_id
    if draft_id is None:
        common = [
            (max(pair["baseline"][0], pair["candidate"][0]), did)
            for did, pair in by_draft.items()
            if "baseline" in pair and "candidate" in pair
        ]
        if common:
            common.sort(reverse=True)
            paired_draft = common[0][1]

    pair = by_draft.get(paired_draft, {}) if paired_draft is not None else {}
    base_entry = pair.get("baseline")
    cand_entry = pair.get("candidate")

    if base_entry is None or cand_entry is None:
        missing: list[str] = []
        if base_entry is None and (draft_id is not None or not any_base or paired_draft is None):
            missing.append(baseline_profile_id)
        if cand_entry is None and (draft_id is not None or not any_cand or paired_draft is None):
            missing.append(candidate_profile_id)
        if not missing:
            missing = [baseline_profile_id, candidate_profile_id]
        return (
            {
                "status": "rerun_required",
                "draft_id": paired_draft,
                "baseline_job_id": base_entry[1] if base_entry else None,
                "candidate_job_id": cand_entry[1] if cand_entry else None,
                "missing_profile_ids": missing,
                "metrics": {},
            },
            [],
            None,
            None,
        )

    base_kpis = _extract_process_kpis(base_entry[2])
    cand_kpis = _extract_process_kpis(cand_entry[2])
    metrics_out: dict[str, Any] = {}
    deltas: list[dict[str, Any]] = []
    for metric_name, (base_val, unit) in base_kpis.items():
        if metric_name not in cand_kpis:
            continue
        cand_val, _ = cand_kpis[metric_name]
        delta = cand_val - base_val
        rel = _rel_pct(delta, base_val)
        entry = {
            "unit": unit,
            "baseline": base_val,
            "candidate": cand_val,
            "delta": delta,
            "relative_delta_pct": rel,
        }
        metrics_out[metric_name] = entry
        deltas.append({"domain": "process", "metric": metric_name, **entry})

    base_harvest = base_kpis["harvest_kg"][0] if "harvest_kg" in base_kpis else None
    cand_harvest = cand_kpis["harvest_kg"][0] if "harvest_kg" in cand_kpis else None
    return (
        {
            "status": "compared",
            "draft_id": paired_draft,
            "baseline_job_id": base_entry[1],
            "candidate_job_id": cand_entry[1],
            "missing_profile_ids": [],
            "metrics": metrics_out,
        },
        deltas,
        base_harvest,
        cand_harvest,
    )


def _compare_economics(
    workspace_id: str,
    process_status: str,
    base_harvest_kg: float | None,
    cand_harvest_kg: float | None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    model, updated_at = load_workspace_economics(workspace_id)
    if updated_at is None and not model.capex_items and not model.opex_items:
        return {"status": "not_configured", "annualized_total_eur": None, "currency": None, "unit_cost_eur_per_kg": None}, []

    evaluation = evaluate_economics(model)
    annualized = _finite(evaluation.total_annualized_cost)
    currency = evaluation.currency or "EUR"
    if annualized is None:
        return {"status": "not_configured", "annualized_total_eur": None, "currency": currency, "unit_cost_eur_per_kg": None}, []

    if (
        process_status != "compared"
        or base_harvest_kg is None
        or cand_harvest_kg is None
        or base_harvest_kg <= 0.0
        or cand_harvest_kg <= 0.0
    ):
        return {
            "status": "rerun_required",
            "annualized_total_eur": annualized,
            "currency": currency,
            "unit_cost_eur_per_kg": None,
        }, []

    base_unit = annualized / base_harvest_kg
    cand_unit = annualized / cand_harvest_kg
    delta = cand_unit - base_unit
    rel = _rel_pct(delta, base_unit)
    unit_label = f"{currency}/kg"
    metric_entry = {
        "unit": unit_label,
        "baseline": base_unit,
        "candidate": cand_unit,
        "delta": delta,
        "relative_delta_pct": rel,
    }
    return (
        {
            "status": "compared",
            "annualized_total_eur": annualized,
            "currency": currency,
            "unit_cost_eur_per_kg": metric_entry,
        },
        [{"domain": "economics", "metric": "unit_cost_eur_per_kg", **metric_entry}],
    )


def _build_summary(
    ranked_deltas: list[dict[str, Any]],
    chain_status: dict[str, dict[str, str]],
) -> str:
    if ranked_deltas:
        top = ranked_deltas[0]
        rel = top.get("relative_delta_pct")
        if rel is not None:
            shift = f"{top['domain']}.{top['metric']} ({rel:+.2f}%)"
        else:
            shift = f"{top['domain']}.{top['metric']} ({top['delta']:+.4g} {top['unit']})"
        headline = f"Largest shift: {shift}."
    else:
        headline = "No shared finite channel or downstream deltas found."

    rerun_stages = [
        stage for stage in ("process", "economics")
        if chain_status[stage]["status"] == "rerun_required"
    ]
    if rerun_stages:
        return f"{headline} Rerun required for: {', '.join(rerun_stages)}."
    return headline


def compare_site_profiles(
    workspace_id: str,
    baseline_profile_id: str,
    candidate_profile_id: str,
    *,
    draft_id: str | None = None,
) -> dict[str, Any]:
    """Compare two immutable workspace site profiles and their downstream process/economics chain."""
    profiles.require_workspace(workspace_id)
    if baseline_profile_id == candidate_profile_id:
        raise HTTPException(
            status_code=422,
            detail={"error": "Baseline and candidate profile IDs must differ."},
        )

    baseline = profiles._read(workspace_id, baseline_profile_id)
    candidate = profiles._read(workspace_id, candidate_profile_id)

    baseline_site = _site_snapshot(baseline)
    candidate_site = _site_snapshot(candidate)
    site_changes: list[dict[str, Any]] = []
    if baseline_site is not None or candidate_site is not None:
        base_map = baseline_site or {}
        cand_map = candidate_site or {}
        for field in _SITE_FIELDS:
            if base_map.get(field) != cand_map.get(field):
                site_changes.append(
                    {
                        "field": field,
                        "baseline": base_map.get(field),
                        "candidate": cand_map.get(field),
                    }
                )

    forcing_channels, forcing_deltas = _compare_forcing(baseline, candidate)
    process_info, process_deltas, base_harvest, cand_harvest = _scan_dynamic_runs(
        workspace_id,
        baseline_profile_id,
        candidate_profile_id,
        draft_id,
    )
    economics_info, economics_deltas = _compare_economics(
        workspace_id,
        process_info["status"],
        base_harvest,
        cand_harvest,
    )

    ranked_deltas = [*forcing_deltas, *process_deltas, *economics_deltas]
    ranked_deltas.sort(
        key=lambda item: (
            0 if item["relative_delta_pct"] is not None else 1,
            -abs(item["relative_delta_pct"]) if item["relative_delta_pct"] is not None else 0.0,
            -abs(item["delta"]),
            item["domain"],
            item["metric"],
        )
    )

    shared_count = len(forcing_deltas)
    chain_status = {
        "forcing": {
            "status": "compared",
            "detail": f"{shared_count} shared forcing channel{'s' if shared_count != 1 else ''} compared.",
        },
        "process": {
            "status": process_info["status"],
            "detail": (
                f"Paired succeeded dynamic runs on draft {process_info['draft_id']}."
                if process_info["status"] == "compared"
                else "Succeeded dynamic runs required for both profiles on the same draft."
            ),
        },
        "economics": {
            "status": economics_info["status"],
            "detail": (
                "Unit cost sensitivity computed from annualized cost and process harvest."
                if economics_info["status"] == "compared"
                else (
                    "Workspace economics model is not configured."
                    if economics_info["status"] == "not_configured"
                    else "Process harvest runs required before computing unit cost impact."
                )
            ),
        },
        "cfd": {
            "status": "not_coupled",
            "detail": "CFD runs do not yet bind site environment profiles.",
        },
        "fem": {
            "status": "not_coupled",
            "detail": "FEM static runs do not yet bind site wind/wave profiles.",
        },
    }

    return {
        "status": "ok",
        "workspace_id": workspace_id,
        "baseline_profile_id": baseline_profile_id,
        "candidate_profile_id": candidate_profile_id,
        "baseline_name": baseline.get("name"),
        "candidate_name": candidate.get("name"),
        "baseline_site": baseline_site,
        "candidate_site": candidate_site,
        "site_changes": site_changes,
        "forcing_channels": forcing_channels,
        "process": process_info,
        "economics": economics_info,
        "chain_status": chain_status,
        "ranked_deltas": ranked_deltas,
        "summary": _build_summary(ranked_deltas, chain_status),
    }
