"""Read-only distance from each tubular photobioreactor unit in a Design version to validated cases (spec 400)."""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException

from app.modules.engineering.process_run_values import parse_process_reference
from app.modules.process_stack import draft
from app.modules.process_stack.similarity import nearest_validated
from app.modules.workspaces.version_similarity import _groups, _groups_from_units

_BAND_ORDER = {"near_validated": 0, "moderate_extrapolation": 1, "extrapolated": 2}
_READ_ERRORS = (draft.DraftError, OSError, ValueError, KeyError, TypeError, AttributeError)


def _resolve_version(
    connection: sqlite3.Connection, project_id: str, version_id: str | None
) -> tuple[str, str, str]:
    if version_id is None:
        row = connection.execute(
            "SELECT id, label, data_workspace_id FROM design_project_versions WHERE project_id = ? AND active = 1",
            (project_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(409, detail="Project has no active Design version.")
    else:
        row = connection.execute(
            "SELECT id, label, data_workspace_id FROM design_project_versions WHERE id = ? AND project_id = ?",
            (version_id, project_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, detail="Design version not found in this project.")
    return str(row["id"]), str(row["label"]), str(row["data_workspace_id"])


def _document_units(document: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    draft_name = str(document.get("name") or "draft").strip()
    units: dict[tuple[str, str], dict[str, Any]] = {}
    objects = document.get("objects")
    if not isinstance(objects, dict):
        return units
    for obj in objects.values():
        if not isinstance(obj, dict) or obj.get("kind") != "unit":
            continue
        unit_tag = str(obj.get("tag") or "").strip()
        unit_type = str(obj.get("type") or "").strip()
        params = obj.get("params", {})
        units[(draft_name.lower(), unit_tag.lower())] = {
            "draft_name": draft_name,
            "unit_tag": unit_tag,
            "unit_type": unit_type,
            "params": params if isinstance(params, dict) else {},
        }
    return units


def _reference_units_for_verdict(workspace_id: str, run_id: str) -> dict[tuple[str, str], dict[str, Any]]:
    parsed = parse_process_reference(run_id)
    if parsed is not None:
        draft_id, process_run_id = parsed
        try:
            run = draft.get_run(workspace_id, draft_id, process_run_id)
            record = draft.load_revision(draft.draft_dir(workspace_id, draft_id), run["draft_revision"])
            document = record.get("document")
            if isinstance(document, dict):
                groups_by_key, _ = _groups_from_units(_document_units(document))
                return groups_by_key
        except _READ_ERRORS:
            pass
    groups_by_key, _ = _groups(workspace_id)
    return groups_by_key


def _collect_validated_references(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = connection.execute(
        """
        SELECT cv.id, cv.workspace_id, cv.case_id, cv.run_id, cv.deviation, w.name AS workspace_name
        FROM case_verdicts cv
        JOIN workspaces w ON w.id = cv.workspace_id
        WHERE cv.status = 'accepted' AND cv.verdict = 'pass'
        ORDER BY cv.case_id, cv.id
        """
    ).fetchall()
    references: list[dict[str, Any]] = []
    for row in rows:
        groups_by_key = _reference_units_for_verdict(str(row["workspace_id"]), str(row["run_id"]))
        for key in sorted(groups_by_key):
            item = groups_by_key[key]
            references.append({
                "case_id": str(row["case_id"]),
                "verdict_id": str(row["id"]),
                "workspace_name": str(row["workspace_name"]),
                "unit": item["unit"],
                "run_id": str(row["run_id"]),
                "deviation": float(row["deviation"]),
                "groups": item["groups"],
            })
    return references


def evidence_distance_for_version(
    connection: sqlite3.Connection, project_id: str, version_id: str | None = None
) -> dict[str, Any]:
    """Compute dimensionless-group distance from each candidate T1 unit to the nearest accepted passing case."""
    if connection.execute(
        "SELECT 1 FROM workspaces WHERE id = ? AND status != 'design_version'", (project_id,)
    ).fetchone() is None:
        raise HTTPException(404, detail="Project not found.")

    resolved_version_id, version_label, version_ws = _resolve_version(connection, project_id, version_id)
    candidate_groups, candidate_invalid = _groups(version_ws)
    references = _collect_validated_references(connection)
    validated_case_count = len({ref["case_id"] for ref in references})

    if not candidate_groups:
        overall_reliability = "unvalidated"
        units_out: list[dict[str, Any]] = []
        message = (
            "No valid tubular photobioreactor (PhotobioreactorT1) units in this Design version; "
            "check invalid parameters."
            if candidate_invalid
            else "No tubular photobioreactor (PhotobioreactorT1) units found in this Design version; "
                 "reliability is unvalidated."
        )
    else:
        units_out = [
            {
                "unit": candidate_groups[key]["unit"],
                "draft_name": candidate_groups[key]["draft_name"],
                "unit_tag": candidate_groups[key]["unit_tag"],
                "groups": candidate_groups[key]["groups"],
                **nearest_validated(candidate_groups[key]["groups"], references),
            }
            for key in sorted(candidate_groups)
        ]
        if not references:
            overall_reliability = "unvalidated"
            message = "No validated cases with tubular photobioreactor units were found; reliability is unvalidated."
        else:
            overall_reliability = max((u["reliability"] for u in units_out), key=lambda band: _BAND_ORDER[band])
            message = (
                units_out[0]["message"]
                if len(units_out) == 1
                else "; ".join(f"{u['unit']}: {u['message']}" for u in units_out)
            )

    return {
        "project_id": project_id,
        "version_id": resolved_version_id,
        "version_label": version_label,
        "validated_case_count": validated_case_count,
        "overall_reliability": overall_reliability,
        "message": message,
        "units": units_out,
        "invalid_parameters": candidate_invalid,
    }
