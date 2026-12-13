"""Deterministic primary-KPI version comparison with Spec 484 cost alongside (spec 472).

Read-only: collects physical results from validated simulation results
(``simulation_result_values`` JOIN ``simulation_result_batches``) and SHA-256
verified dynamic Process manifests (``process_dynamic/<workspace_id>``),
alongside ``cost_per_kg_dry_weight`` from Economics. Writes nothing.
"""
from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.core.paths import build_paths
from app.modules.economics.service import get_workspace_economics_response
from app.modules.process_stack import dynamic_jobs
from app.modules.workspaces.version_diff import _parse_float
from app.modules.workspaces.version_robustness import METRICS as DYNAMIC_METRICS

MAX_VERSIONS = 20
EXCLUDED_COST_KPIS = frozenset({"annualized_cost", "cost_per_kg_dry_weight"})
_SENSES = ("maximize", "minimize")
MISSING_PROVENANCE_LABEL = "provenienza non disponibile"


class PrimaryKpiRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_ids: list[str] | None = Field(default=None, max_length=200)
    primary_kpi: str | None = Field(default=None, max_length=300)
    sense: str | None = Field(default=None, max_length=32)
    reference_unit: str | None = Field(default=None, max_length=100)


def _refuse(code: str, reason: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"status": "refused", "code": code, "reason": reason}
    payload.update(extra)
    return payload


def _unit_key(unit: str | None) -> str:
    text = (unit or "").strip()
    return "" if text.lower() in ("", "unspecified") else text


def _unit_label(key: str | None) -> str:
    cleaned = _unit_key(key)
    return cleaned or "unspecified"


def _finite(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    return _parse_float(value)


def make_kpi_id(source: str, output_name: str, quantity: str | None) -> str:
    return f"{source}::{output_name.strip()}::{(quantity or '').strip()}"


def _parse_conditions(raw: str | None) -> dict[str, Any]:
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clean_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _collect_sim_results_with_provenance(
    connection: sqlite3.Connection,
    workspace_id: str,
) -> dict[str, dict[str, Any]]:
    """Collect latest row per (output_name, quantity) from simulation_result_values.

    ``exception`` rows are recorded as unusable and never fall back to older rows.
    """
    rows = connection.execute(
        """
        SELECT
            v.id AS value_id,
            v.batch_id,
            b.run_id,
            b.source_payload_digest AS batch_digest,
            v.source_payload_digest AS value_digest,
            v.output_name,
            v.quantity,
            v.value_text,
            v.unit,
            v.conditions_json,
            v.status,
            v.created_at
        FROM simulation_result_values v
        JOIN simulation_result_batches b ON v.batch_id = b.id
        WHERE b.workspace_id = ?
        ORDER BY v.created_at DESC, v.id DESC
        """,
        (workspace_id,),
    ).fetchall()

    results: dict[str, dict[str, Any]] = {}
    for row in rows:
        output_name = (row["output_name"] or "").strip()
        if not output_name or output_name.lower() in EXCLUDED_COST_KPIS:
            continue
        quantity = (row["quantity"] or "").strip()
        kpi_id = make_kpi_id("simulation_results", output_name, quantity)
        if kpi_id in results:
            continue

        status = str(row["status"] or "")
        value_text = str(row["value_text"]) if row["value_text"] is not None else ""
        unit_raw = str(row["unit"] or "")
        digest = _clean_str(row["value_digest"]) or _clean_str(row["batch_digest"])
        run_id = _clean_str(row["run_id"])
        batch_id = _clean_str(row["batch_id"])
        value_id = _clean_str(row["value_id"])
        created_at = _clean_str(row["created_at"])

        if status == "exception":
            value = None
            eligibility = "exception"
        else:
            parsed = _finite(value_text)
            if parsed is None:
                value = None
                eligibility = "invalid_number"
            else:
                value = parsed
                eligibility = "comparable"

        has_provenance_refs = bool(digest and run_id and batch_id)
        results[kpi_id] = {
            "kpi_id": kpi_id,
            "source": "simulation_results",
            "output_name": output_name,
            "quantity": quantity,
            "value": value,
            "value_text": value_text,
            "unit": _unit_label(unit_raw),
            "unit_key": _unit_key(unit_raw),
            "status": status,
            "eligibility": eligibility,
            "conditions": _parse_conditions(row["conditions_json"]),
            "provenance": {
                "source": "simulation_results",
                "run_id": run_id,
                "batch_id": batch_id,
                "value_id": value_id,
                "source_payload_digest": digest,
                "status": status,
                "created_at": created_at,
                "source_reference_label": None if has_provenance_refs else MISSING_PROVENANCE_LABEL,
            },
        }
    return results


def _collect_dynamic_process_results(workspace_id: str) -> dict[str, dict[str, Any]]:
    """Collect latest SHA-256 verified succeeded dynamic Process run metrics for a version."""
    if not dynamic_jobs._ID_RE.fullmatch(workspace_id) or workspace_id in {".", ".."}:
        return {}
    root = build_paths().data_root / "process_dynamic" / workspace_id
    if not root.is_dir():
        return {}

    candidates: list[tuple[str, str, Any, dict[str, Any]]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir():
            continue
        job_path = entry / "job.json"
        if not job_path.is_file():
            continue
        try:
            record = dynamic_jobs._read_json(job_path)
        except dynamic_jobs.DynamicJobError:
            continue
        if record.get("status") != "succeeded":
            continue
        created_at = str(record.get("created_at") or "")
        job_id = str(record.get("job_id") or entry.name)
        candidates.append((created_at, job_id, entry, record))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for created_at, job_id, job_dir, record in candidates:
        try:
            dynamic_jobs._verify(job_dir, record, "manifest")
            manifest = dynamic_jobs._read_json(job_dir / "manifest.json")
        except dynamic_jobs.DynamicJobError:
            continue

        scenario_id = _clean_str(record.get("scenario_id"))
        artifacts = record.get("artifacts")
        manifest_digest = _clean_str(artifacts.get("manifest_sha256")) if isinstance(artifacts, dict) else None
        clean_job_id = _clean_str(job_id)
        clean_created_at = _clean_str(created_at)
        has_provenance_refs = bool(clean_job_id and manifest_digest)

        results: dict[str, dict[str, Any]] = {}
        for metric_name, spec in DYNAMIC_METRICS.items():
            raw_val = spec["extractor"](manifest)
            if raw_val is None or not math.isfinite(raw_val):
                continue
            kpi_id = make_kpi_id("process_dynamic", metric_name, metric_name)
            unit_raw = str(spec["unit"])
            results[kpi_id] = {
                "kpi_id": kpi_id,
                "source": "process_dynamic",
                "output_name": metric_name,
                "quantity": metric_name,
                "value": float(raw_val),
                "value_text": str(raw_val),
                "unit": _unit_label(unit_raw),
                "unit_key": _unit_key(unit_raw),
                "status": "succeeded",
                "eligibility": "comparable",
                "conditions": {"scenario_id": scenario_id} if scenario_id else {},
                "provenance": {
                    "source": "process_dynamic",
                    "job_id": clean_job_id,
                    "scenario_id": scenario_id,
                    "manifest_digest": manifest_digest,
                    "status": "succeeded",
                    "created_at": clean_created_at,
                    "source_reference_label": None if has_provenance_refs else MISSING_PROVENANCE_LABEL,
                },
            }
        return results

    return {}


def _collect_version_cost(connection: sqlite3.Connection, workspace_id: str) -> dict[str, Any]:
    """Read Spec 484 cost_per_kg_dry_weight and completeness/driver evidence."""
    try:
        economics = get_workspace_economics_response(connection, workspace_id)
    except (HTTPException, OSError, ValueError):
        return {
            "available": False,
            "cost_per_kg_dry_weight": None,
            "currency": None,
            "unit": None,
            "annualized_cost": None,
            "annualized_unit": None,
            "effective_annual_cost": None,
            "annual_dry_kg": None,
            "is_complete": False,
            "missing_drivers": ["Modello economico non disponibile"],
            "missing_items": [],
            "headline": "Modello economico non disponibile.",
        }

    ev = economics.evaluation
    has_items = bool(
        economics.model.capex_items
        or economics.model.opex_items
        or ev.total_annualized_cost > 0
        or ev.effective_annual_cost is not None
        or ev.cost_per_kg_dry_weight is not None
    )
    missing_items = [
        {"kind": item.kind, "name": item.name, "message": item.message}
        for item in ev.missing_items
    ]
    missing_drivers = [item.message for item in ev.missing_items]
    if ev.cost_per_kg_dry_weight is None and not missing_drivers:
        missing_drivers = ["Driver di produzione (kg/anno) mancante"]

    return {
        "available": has_items,
        "cost_per_kg_dry_weight": ev.cost_per_kg_dry_weight,
        "currency": ev.currency,
        "unit": f"{ev.currency}/kg" if ev.currency else None,
        "annualized_cost": ev.total_annualized_cost,
        "annualized_unit": f"{ev.currency}/yr" if ev.currency else None,
        "effective_annual_cost": ev.effective_annual_cost,
        "annual_dry_kg": ev.annual_dry_kg,
        "is_complete": ev.is_complete,
        "missing_drivers": missing_drivers,
        "missing_items": missing_items,
        "headline": ev.headline,
    }


def _build_available_kpis(versions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for version in versions:
        for kpi_id, entry in version["results"].items():
            meta = by_id.setdefault(
                kpi_id,
                {
                    "kpi_id": kpi_id,
                    "source": entry["source"],
                    "output_name": entry["output_name"],
                    "quantity": entry["quantity"],
                    "units_set": set(),
                    "finite_units_set": set(),
                    "versions_with_finite": 0,
                    "versions_total": 0,
                },
            )
            meta["versions_total"] += 1
            meta["units_set"].add(entry["unit"])
            if entry["eligibility"] == "comparable" and entry["value"] is not None:
                meta["versions_with_finite"] += 1
                meta["finite_units_set"].add(entry["unit"])

    available: list[dict[str, Any]] = []
    for kpi_id in sorted(by_id):
        meta = by_id[kpi_id]
        finite_units = sorted(meta["finite_units_set"])
        all_units = sorted(meta["units_set"])
        available.append(
            {
                "kpi_id": meta["kpi_id"],
                "source": meta["source"],
                "output_name": meta["output_name"],
                "quantity": meta["quantity"],
                "units": finite_units if finite_units else all_units,
                "has_multiple_units": len(finite_units) > 1,
                "versions_with_finite": meta["versions_with_finite"],
                "versions_total": meta["versions_total"],
            }
        )
    return available


def _resolve_selected_kpi(
    available_kpis: list[dict[str, Any]],
    requested_kpi: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    trimmed = requested_kpi.strip()
    if trimmed.lower() in EXCLUDED_COST_KPIS or "::annualized_cost::" in trimmed or "::cost_per_kg_dry_weight::" in trimmed:
        return None, _refuse(
            "cost_kpi_not_eligible",
            "I costi (cost_per_kg_dry_weight, annualized_cost) sono mostrati nella colonna costi e non possono essere usati come KPI principale.",
        )

    for kpi in available_kpis:
        if kpi["kpi_id"] == trimmed:
            return kpi, None

    if "::" not in trimmed:
        exact_name = [k for k in available_kpis if k["output_name"] == trimmed]
        matches = exact_name or [k for k in available_kpis if k["output_name"].lower() == trimmed.lower()]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, _refuse(
                "ambiguous_kpi",
                f"KPI '{trimmed}' exists in multiple sources or quantities; select an explicit KPI identity.",
                matching_kpis=[m["kpi_id"] for m in matches],
            )

    return None, _refuse("unknown_kpi", f"KPI '{trimmed}' was not found in any version.")


def primary_kpi_for_project(
    connection: sqlite3.Connection,
    project_id: str,
    request: PrimaryKpiRequest | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compare Design project versions by an engineer-selected primary KPI with Spec 484 cost alongside."""
    req = (
        request
        if isinstance(request, PrimaryKpiRequest)
        else PrimaryKpiRequest.model_validate(request or {})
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

    if len(rows) > MAX_VERSIONS:
        return {
            **_refuse("too_many_versions", f"At most {MAX_VERSIONS} versions can be compared at once."),
            "available_kpis": [],
            "other_kpis": [],
            "version_count": len(rows),
            "multiple_currencies": False,
            "currencies": [],
            "comparable": [],
            "non_comparable": [],
            "versions": [],
        }

    versions: list[dict[str, Any]] = []
    currencies_set: set[str] = set()
    for row in rows:
        ws_id = row["data_workspace_id"]
        sim_results = _collect_sim_results_with_provenance(connection, ws_id)
        dyn_results = _collect_dynamic_process_results(ws_id)
        merged_results = {**sim_results, **dyn_results}
        cost = _collect_version_cost(connection, ws_id)
        if cost["available"] and cost["currency"]:
            currencies_set.add(cost["currency"])
        versions.append(
            {
                "id": row["id"],
                "label": row["label"],
                "results": merged_results,
                "cost": cost,
            }
        )

    available_kpis = _build_available_kpis(versions)
    currencies = sorted(currencies_set)
    multiple_currencies = len(currencies) > 1
    base_meta = {
        "available_kpis": available_kpis,
        "version_count": len(rows),
        "multiple_currencies": multiple_currencies,
        "currencies": currencies,
    }

    if not req.primary_kpi or not req.primary_kpi.strip():
        return {
            **base_meta,
            "status": "selection_required",
            "message": "Seleziona un KPI fisico principale e il senso per confrontare le versioni.",
            "selected_kpi": None,
            "sense": None,
            "reference_unit": None,
            "available_units": [],
            "other_kpis": available_kpis,
            "comparable": [],
            "non_comparable": [],
            "versions": versions,
        }

    selected_kpi, refusal = _resolve_selected_kpi(available_kpis, req.primary_kpi)
    if refusal is not None:
        return {
            **base_meta,
            **refusal,
            "other_kpis": available_kpis,
            "comparable": [],
            "non_comparable": [],
            "versions": versions,
        }
    assert selected_kpi is not None

    if req.sense is None:
        return {
            **base_meta,
            **_refuse("sense_required", "Specify sense ('maximize' or 'minimize') for the selected primary KPI."),
            "selected_kpi": selected_kpi,
            "other_kpis": [k for k in available_kpis if k["kpi_id"] != selected_kpi["kpi_id"]],
            "comparable": [],
            "non_comparable": [],
            "versions": versions,
        }
    if req.sense not in _SENSES:
        return {
            **base_meta,
            **_refuse("unknown_sense", "Sense must be 'maximize' or 'minimize'."),
            "selected_kpi": selected_kpi,
            "other_kpis": [k for k in available_kpis if k["kpi_id"] != selected_kpi["kpi_id"]],
            "comparable": [],
            "non_comparable": [],
            "versions": versions,
        }

    finite_unit_keys = sorted(
        {
            version["results"][selected_kpi["kpi_id"]]["unit_key"]
            for version in versions
            if selected_kpi["kpi_id"] in version["results"]
            and version["results"][selected_kpi["kpi_id"]]["eligibility"] == "comparable"
        }
    )
    available_units = [_unit_label(u) for u in finite_unit_keys]

    if len(finite_unit_keys) > 1 and (req.reference_unit is None or not req.reference_unit.strip()):
        return {
            **base_meta,
            "status": "unit_selection_required",
            "message": (
                f"Più unità presenti per {selected_kpi['output_name']} ({', '.join(available_units)}). "
                "Seleziona esplicitamente l'unità di riferimento."
            ),
            "selected_kpi": selected_kpi,
            "sense": req.sense,
            "reference_unit": None,
            "available_units": available_units,
            "other_kpis": [k for k in available_kpis if k["kpi_id"] != selected_kpi["kpi_id"]],
            "comparable": [],
            "non_comparable": [],
            "versions": versions,
        }

    if req.reference_unit is not None and req.reference_unit.strip():
        ref_unit_key: str | None = _unit_key(req.reference_unit)
        ref_unit_label: str | None = _unit_label(ref_unit_key)
    elif len(finite_unit_keys) == 1:
        ref_unit_key = finite_unit_keys[0]
        ref_unit_label = _unit_label(ref_unit_key)
    else:
        ref_unit_key = None
        ref_unit_label = None

    comparable: list[dict[str, Any]] = []
    non_comparable: list[dict[str, Any]] = []
    kpi_id = selected_kpi["kpi_id"]

    for version in versions:
        entry = version["results"].get(kpi_id)
        base_row = {
            "id": version["id"],
            "label": version["label"],
            "results": version["results"],
            "cost": version["cost"],
        }
        if entry is None:
            non_comparable.append(
                {
                    **base_row,
                    "rank": None,
                    "comparable": False,
                    "non_comparable_reason": "missing",
                    "non_comparable_detail": f"Nessun risultato disponibile per {selected_kpi['output_name']}",
                    "primary": {
                        "kpi_id": kpi_id,
                        "source": selected_kpi["source"],
                        "output_name": selected_kpi["output_name"],
                        "quantity": selected_kpi["quantity"],
                        "value": None,
                        "value_text": None,
                        "unit": None,
                        "status": "missing",
                        "conditions": {},
                        "provenance": {"source_reference_label": MISSING_PROVENANCE_LABEL},
                    },
                }
            )
            continue

        if entry["eligibility"] == "exception":
            non_comparable.append(
                {
                    **base_row,
                    "rank": None,
                    "comparable": False,
                    "non_comparable_reason": "exception",
                    "non_comparable_detail": "Risultato in stato exception (non utilizzabile)",
                    "primary": entry,
                }
            )
            continue

        if entry["eligibility"] == "invalid_number" or entry["value"] is None:
            non_comparable.append(
                {
                    **base_row,
                    "rank": None,
                    "comparable": False,
                    "non_comparable_reason": "invalid_number",
                    "non_comparable_detail": f"Valore non numerico o non finito ('{entry['value_text']}')",
                    "primary": entry,
                }
            )
            continue

        if ref_unit_key is not None and entry["unit_key"] != ref_unit_key:
            non_comparable.append(
                {
                    **base_row,
                    "rank": None,
                    "comparable": False,
                    "non_comparable_reason": "unit_mismatch",
                    "non_comparable_detail": f"Unità diversa ({entry['unit']} invece di {ref_unit_label})",
                    "primary": entry,
                }
            )
            continue

        comparable.append(
            {
                **base_row,
                "comparable": True,
                "non_comparable_reason": None,
                "non_comparable_detail": None,
                "primary": entry,
            }
        )

    if req.sense == "maximize":
        comparable.sort(key=lambda r: (-r["primary"]["value"], r["label"], r["id"]))
    else:
        comparable.sort(key=lambda r: (r["primary"]["value"], r["label"], r["id"]))

    for idx, row in enumerate(comparable, start=1):
        row["rank"] = idx

    non_comparable.sort(key=lambda r: (r["label"], r["id"]))

    if len(comparable) == 0:
        message = f"Nessuna versione ha un valore confrontabile per {selected_kpi['output_name']}."
    elif len(comparable) == 1:
        message = (
            f"1 versione ({comparable[0]['label']}) ha un valore confrontabile per {selected_kpi['output_name']}; "
            "nessun confronto relativo possibile."
        )
    else:
        direction = "più alto al più basso" if req.sense == "maximize" else "più basso al più alto"
        message = (
            f"{len(comparable)} versioni confrontabili ordinate dal valore {direction} "
            f"per {selected_kpi['output_name']} ({ref_unit_label})."
        )
    if non_comparable:
        message += f" {len(non_comparable)} non confrontabil{'e' if len(non_comparable) == 1 else 'i'}."

    return {
        **base_meta,
        "status": "ok",
        "message": message,
        "selected_kpi": selected_kpi,
        "sense": req.sense,
        "reference_unit": ref_unit_label,
        "available_units": available_units,
        "single_comparable": len(comparable) == 1,
        "other_kpis": [k for k in available_kpis if k["kpi_id"] != selected_kpi["kpi_id"]],
        "comparable": comparable,
        "non_comparable": non_comparable,
        "versions": [],
    }
