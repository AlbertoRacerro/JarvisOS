"""Scale-similarity comparison of the tubular photobioreactor units of two Design versions (spec 399). Read-only."""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, Field

from app.modules.process_stack.pbr_unit import PbrFailure, _parameters, water_properties
from app.modules.process_stack.similarity import compare_groups, comparison_message, unit_groups
from app.modules.workspaces.version_diff import _collect_draft_units

UNIT_TYPE = "PhotobioreactorT1"


class SimilarityRequest(BaseModel):
    reference_version_id: str = Field(min_length=1, max_length=128)
    candidate_version_id: str = Field(min_length=1, max_length=128)
    tolerance: float = Field(default=0.1, gt=0.0, le=1.0)


def _version_workspace(connection: sqlite3.Connection, project_id: str, version_id: str) -> str:
    row = connection.execute("SELECT data_workspace_id FROM design_project_versions WHERE id = ? AND project_id = ?",
                             (version_id, project_id)).fetchone()
    if row is None:
        raise HTTPException(404, detail="Design version not found in this project.")
    return str(row["data_workspace_id"])


def _label(unit: dict[str, Any]) -> str:
    return f"{unit['draft_name']}:{unit['unit_tag']}" if unit["draft_name"] else str(unit["unit_tag"])


def _groups_from_units(units: dict[tuple[str, str], dict[str, Any]]) -> tuple[dict[tuple[str, str], dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate dimensionless groups per T1 unit dict, separating invalid units."""
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    invalid: list[dict[str, Any]] = []
    for key in sorted(units):
        unit = units[key]
        if unit["unit_type"] != UNIT_TYPE:
            continue
        try:
            params = _parameters(unit)
            groups[key] = {"unit": _label(unit), "draft_name": unit["draft_name"], "unit_tag": unit["unit_tag"],
                           "groups": unit_groups(params, water_properties(params))}
        except PbrFailure as failure:
            invalid.append({"unit": _label(unit), "reason": str(failure), "fields": failure.detail.get("fields", [])})
    return groups, invalid


def _groups(workspace_id: str) -> tuple[dict[tuple[str, str], dict[str, Any]], list[dict[str, Any]]]:
    """Groups per T1 unit key, and the units that could not be evaluated with their reason."""
    return _groups_from_units(_collect_draft_units(workspace_id))


def compare_versions(connection: sqlite3.Connection, project_id: str, request: SimilarityRequest) -> dict[str, Any]:
    if connection.execute("SELECT 1 FROM workspaces WHERE id = ? AND status != 'design_version'",
                          (project_id,)).fetchone() is None:
        raise HTTPException(404, detail="Project not found.")
    reference_ws = _version_workspace(connection, project_id, request.reference_version_id)
    candidate_ws = _version_workspace(connection, project_id, request.candidate_version_id)
    reference, reference_invalid = _groups(reference_ws)
    candidate, candidate_invalid = _groups(candidate_ws)

    paired_by = "name"
    keys = sorted(set(reference) & set(candidate))
    pairs = [(reference[key], candidate[key]) for key in keys]
    if not pairs and len(reference) == 1 and len(candidate) == 1:
        paired_by = "single_unit"
        pairs = [(next(iter(reference.values())), next(iter(candidate.values())))]
    if not pairs:
        raise HTTPException(422, detail="No pair of photobioreactor units can be formed: a comparison needs a "
                                        "PhotobioreactorT1 unit with valid parameters in both versions, with the "
                                        "same draft and tag or exactly one in each.")
    paired_ref = {id(pair[0]) for pair in pairs}
    paired_cand = {id(pair[1]) for pair in pairs}
    results = []
    for ref, cand in pairs:
        rows = compare_groups(ref["groups"], cand["groups"], request.tolerance)
        results.append({"reference_unit": ref["unit"], "candidate_unit": cand["unit"],
                        "reference_groups": ref["groups"], "candidate_groups": cand["groups"],
                        "comparison": rows, "message": comparison_message(rows)})
    message = (results[0]["message"] if len(results) == 1
               else " ".join(f"{item['reference_unit']}: {item['message']}" for item in results))
    return {
        "project_id": project_id, "reference_version_id": request.reference_version_id,
        "candidate_version_id": request.candidate_version_id, "tolerance": request.tolerance,
        "paired_by": paired_by, "message": message, "pairs": results,
        "only_in_reference": [item["unit"] for item in reference.values() if id(item) not in paired_ref],
        "only_in_candidate": [item["unit"] for item in candidate.values() if id(item) not in paired_cand],
        "invalid_parameters": ([{"version": "reference", **item} for item in reference_invalid]
                               + [{"version": "candidate", **item} for item in candidate_invalid]),
    }
