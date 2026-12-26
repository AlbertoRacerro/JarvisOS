"""Read-only, live Design datasheet. Attribution requires an owner-provided identity."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.database import open_sqlite_connection
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.freecad_fem import service as fem_service
from app.modules.bluecad.freecad_fem.execution import FemExecutionError
from app.modules.process_stack import draft
from app.modules.workspaces import design_components, design_governance, design_requirements
from app.modules.workspaces.design_generic_cfd import _list_generic_cfd_runs_internal

router = APIRouter(prefix="/workspaces/{project_id}/design-versions/{version_id}", tags=["design"])


class SourceValue(BaseModel):
    key: str
    label: str
    value: Any | None = None
    unit: str | None = None
    source_kind: str
    project_id: str
    version_id: str
    workspace_id: str | None = None
    component_id: str | None = None
    source_id: str | None = None
    source_draft_id: str | None = None
    timestamp: str | None = None
    stale: bool | None = None
    converged: bool | None = None
    reasons: list[str] = Field(default_factory=list)
    status: Literal["available", "missing", "unreadable"] = "available"


class ResultFamily(BaseModel):
    latest_run: dict[str, Any] | None = None
    latest_result: dict[str, Any] | None = None
    status: Literal["available", "missing", "unreadable"] = "missing"
    message: str | None = "manca il dato"
    results: list[dict[str, Any]] = Field(default_factory=list)


class ComponentSheet(BaseModel):
    component: design_components.ComponentRead
    parameters: list[SourceValue] = Field(default_factory=list)
    numbers: list[SourceValue] = Field(default_factory=list)
    requirements: list[design_requirements.RequirementCheck] = Field(default_factory=list)
    pipe_cfd: ResultFamily = Field(default_factory=ResultFamily)
    generic_cfd: ResultFamily = Field(default_factory=ResultFamily)
    reduced_models: list[design_components.ReducedModelStatus] = Field(default_factory=list)
    reduced_models_status: Literal["available", "missing", "unreadable"] = "missing"
    unreadable: list[str] = Field(default_factory=list)


class DesignDatasheet(BaseModel):
    project_id: str
    version_id: str
    component_id: str | None
    workspace_id: str
    read_at: str
    scope: Literal["version", "component"]
    components: list[ComponentSheet]
    version_numbers: list[SourceValue]
    version_requirements: list[design_requirements.RequirementCheck]
    process: ResultFamily
    structural_fem: ResultFamily
    governance: design_governance.DesignGovernanceRead
    unreadable: list[str]
    attribution_note: str = "Evidence without an authoritative component ID remains version-wide; a component association may be unavailable."


def _ordered(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Missing timestamps sort after dated runs; identity breaks ties."""
    return sorted(runs, key=lambda row: (str(row.get("queued_at") or row.get("started_at") or
                                            row.get("created_at") or row.get("finished_at") or ""),
                                         str(row.get("draft_id") or ""), str(row.get("run_id") or row.get("id") or "")),
                  reverse=True)


def _family(runs: list[dict[str, Any]], available) -> ResultFamily:
    ordered = _ordered(runs)
    result = next((row for row in ordered if available(row)), None)
    return ResultFamily(latest_run=ordered[0] if ordered else None, latest_result=result,
                        status="available" if result else "missing", message=None if result else "manca il dato")


def _value(number: design_requirements.DesignNumber, project_id: str, version_id: str,
           workspace_id: str) -> SourceValue:
    return SourceValue(key=number.key, label=number.label, value=number.value, unit=number.unit,
                       source_kind=number.source, project_id=project_id, version_id=version_id,
                       workspace_id=workspace_id, component_id=number.component_id,
                       source_id=number.source_id, source_draft_id=number.source_draft_id,
                       timestamp=number.calculated_at, stale=None if number.source == "costs" else number.stale,
                       converged=number.converged,
                       reasons=[number.caution] if number.caution and not (number.caution == "residui non a convergenza"
                                                                     and number.converged is None) else [])


def _parameters(connection: sqlite3.Connection, component: design_components.ComponentRead,
                workspace_id: str) -> tuple[list[SourceValue], list[str]]:
    values: list[SourceValue] = []
    unreadable: list[str] = []
    if component.source_draft_id and component.source_unit_id:
        try:
            projection = draft.projection(workspace_id, component.source_draft_id, read_only=True)
            unit = next((item for item in projection["objects"] if item.get("id") == component.source_unit_id
                         and item.get("kind") == "unit"), None)
            if unit is None:
                unreadable.append("process_unit")
            else:
                for key, raw in sorted((unit.get("params") or {}).items()):
                    item = raw if isinstance(raw, dict) else {"value": raw}
                    value = item.get("value")
                    if value is None:
                        value = item.get("si")
                    values.append(SourceValue(key=key, label=key, value=value, unit=item.get("unit"),
                                              source_kind="process_parameter", project_id=component.project_id,
                                              version_id=component.version_id, component_id=component.id,
                                              workspace_id=workspace_id, source_id=component.source_unit_id,
                                              source_draft_id=component.source_draft_id,
                                              timestamp=None, status="available" if value is not None else "missing"))
        except (draft.DraftError, OSError, ValueError, KeyError, TypeError):
            unreadable.append("process_unit")
    if component.geometry_candidate_id:
        raw, why = design_components._attached_geometry_spec(
            connection, component.geometry_workspace_id or workspace_id, component.id)
        if raw is None:
            unreadable.append("geometry")
        else:
            values.append(SourceValue(key="geometry_spec", label="Attached GeometrySpec", value=raw,
                                      source_kind="geometry", project_id=component.project_id,
                                      version_id=component.version_id, component_id=component.id,
                                      workspace_id=component.geometry_workspace_id or workspace_id,
                                      source_id=component.geometry_candidate_id,
                                      reasons=[why] if why else []))
    for model in component.models:
        contract = connection.execute("SELECT sp.contract_json, mv.workspace_id FROM studio_published_versions sp "
                                      "JOIN model_versions mv ON mv.id = sp.version_id WHERE sp.version_id = ?",
                                      (model.model_version_id,)).fetchone()
        corrupt = False
        try:
            settings = json.loads(contract["contract_json"]) if contract else None
        except (ValueError, TypeError):
            settings = None
            corrupt = True
            unreadable.append(f"model/{model.model_version_id}")
        values.append(SourceValue(key=f"model/{model.model_version_id}", label="Attached model",
                                  value=settings, source_kind="studio_model", project_id=component.project_id,
                                  version_id=component.version_id, component_id=component.id,
                                  workspace_id=contract["workspace_id"] if contract else None,
                                  source_id=model.model_version_id,
                                  timestamp=model.attached_at,
                                  status="unreadable" if corrupt else "available" if settings is not None else "missing",
                                  reasons=[f"contract_sha256:{model.contract_sha256}"]))
    return values, unreadable


def read_datasheet(project_id: str, version_id: str, component_id: str | None = None) -> DesignDatasheet:
    with open_sqlite_connection(read_only=True) as connection:
        version = design_requirements._version(connection, project_id, version_id)
        workspace_id = version["data_workspace_id"]
        rows = connection.execute("SELECT * FROM design_components WHERE project_id = ? AND version_id = ? "
                                  "ORDER BY created_at, id", (project_id, version_id)).fetchall()
        if component_id is not None and not any(row["id"] == component_id for row in rows):
            raise HTTPException(404, detail={"code": "design_component_not_found"})
        requirements = design_requirements.read(connection, project_id, version_id, settle=False)
        governance = design_governance._build_response(connection, project_id, version_id, req_data=requirements)
        selected = [row for row in rows if component_id is None or row["id"] == component_id]
        sheets: list[ComponentSheet] = []
        unreadable = list(dict.fromkeys([*requirements.unreadable, *governance.unreadable]))
        for row in selected:
            component = design_components._read_component(connection, row)
            parameters, missing = _parameters(connection, component, workspace_id)
            sheet = ComponentSheet(component=component, parameters=parameters, unreadable=missing,
                                   numbers=[_value(n, project_id, version_id, workspace_id)
                                            for n in requirements.numbers if n.component_id == component.id],
                                   requirements=[])
            for name, read, success in (
                ("pipe_cfd", lambda component_id=component.id: case_runs.list_runs(workspace_id, component_id, limit=None, settle=False),
                 lambda r: (r.get("measurement") or {}).get("status") == "measured"),
                ("generic_cfd", lambda component_id=component.id: _list_generic_cfd_runs_internal(project_id, version_id, component_id, settle=False, limit=None),
                 lambda r: r.get("state") == "finished" and bool(r.get("observables"))),
            ):
                try:
                    setattr(sheet, name, _family(read(), success))
                except (case_runs.CaseRunError, HTTPException, OSError, ValueError, KeyError, TypeError):
                    setattr(sheet, name, ResultFamily(status="unreadable", message="fonte non leggibile"))
                    sheet.unreadable.append(name)
            try:
                sheet.reduced_models = design_components.component_reduced_models(project_id, version_id, component.id)
                sheet.reduced_models_status = "available" if sheet.reduced_models else "missing"
            except (HTTPException, OSError, ValueError, KeyError, TypeError):
                sheet.reduced_models_status = "unreadable"
                sheet.unreadable.append("reduced_models")
            sheets.append(sheet)
        try:
            process_id = draft.latest_draft_id(workspace_id, read_only=True)
            process_runs = draft.list_runs(draft.draft_dir(workspace_id, process_id, read_only=True), strict=True) if process_id else []
            for draft_id in sorted({part.source_draft_id for row in rows if (part := design_components._read_component(connection, row)).source_draft_id} - {process_id}):
                process_runs.extend({**run, "draft_id": draft_id} for run in
                                    draft.list_runs(draft.draft_dir(workspace_id, draft_id, read_only=True), strict=True))
            process_runs = [{**run, "draft_id": run.get("draft_id") or process_id} for run in process_runs]
            process = _family(process_runs, lambda r: r.get("status") == "completed" and
                              (r.get("outcome") or {}).get("state") == "converged")
            process.results = [run for run in _ordered(process_runs) if run.get("status") == "completed" and
                               (run.get("outcome") or {}).get("state") == "converged"]
        except (draft.DraftError, OSError, ValueError, KeyError, TypeError):
            process = ResultFamily(status="unreadable", message="fonte non leggibile")
            unreadable.append("process")
        try:
            fem_runs = fem_service.list_runs(workspace_id, limit=None, settle=False)
            structural = _family(fem_runs,
                                 lambda r: r.get("status") == "completed" and bool(r.get("verdict")))
            structural.results = [fem_service.get_run(workspace_id, run["run_id"], settle=False)
                                  for run in _ordered(fem_runs)
                                  if run.get("status") == "completed" and run.get("verdict")]
            if structural.results:
                structural.latest_result = structural.results[0]
        except (FemExecutionError, OSError, ValueError, KeyError, TypeError):
            structural = ResultFamily(status="unreadable", message="fonte non leggibile")
            unreadable.append("structural_fem")
        version_numbers = [_value(n, project_id, version_id, workspace_id)
                           for n in requirements.numbers if n.component_id is None]
        return DesignDatasheet(project_id=project_id, version_id=version_id, component_id=component_id,
                               workspace_id=workspace_id, read_at=datetime.now(UTC).isoformat(),
                               scope="component" if component_id else "version", components=sheets,
                               version_numbers=version_numbers,
                               version_requirements=[r.model_copy(update={"component_id": None}) for r in requirements.requirements],
                               process=process, structural_fem=structural, governance=governance,
                               unreadable=sorted(set(unreadable)))


@router.get("/datasheet", response_model=DesignDatasheet)
def get_datasheet(project_id: str, version_id: str, component_id: str | None = None) -> DesignDatasheet:
    return read_datasheet(project_id, version_id, component_id)
