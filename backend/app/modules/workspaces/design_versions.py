"""One backend-owned Design version context over existing workspace-scoped engines."""

import shutil
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.economics.service import load_workspace_economics, save_workspace_economics
from app.modules.engineering.fmea_regulations import regulation_impact
from app.modules.events.service import log_event, utc_now
from app.modules.process_stack import draft
from app.modules.process_stack.draft import DraftError
from app.modules.workspaces.evidence_distance import evidence_distance_for_version
from app.modules.workspaces.kpi_preferences import (
    DesignProjectNotFoundError,
    InvalidKpiPreferencesError,
    KpiPreferencesPutRequest,
    KpiPreferencesRestoreRequest,
    KpiPreferencesState,
)
from app.modules.workspaces.kpi_preferences import (
    current as current_kpi_preferences,
)
from app.modules.workspaces.kpi_preferences import (
    history as kpi_preferences_history,
)
from app.modules.workspaces.kpi_preferences import (
    resolve_design_project_id as resolve_kpi_project_id,
)
from app.modules.workspaces.kpi_preferences import (
    restore as restore_kpi_preferences,
)
from app.modules.workspaces.kpi_preferences import (
    save as save_kpi_preferences,
)
from app.modules.workspaces.version_diff import DesignVersionDiff, diff_design_versions
from app.modules.workspaces.version_pareto import ParetoRequest, pareto_for_project
from app.modules.workspaces.version_primary_kpi import PrimaryKpiRequest, primary_kpi_for_project
from app.modules.workspaces.version_robustness import RobustnessRequest, robustness_for_project
from app.modules.workspaces.version_similarity import SimilarityRequest, compare_versions

router = APIRouter(prefix="/workspaces/{project_id}/design-versions", tags=["design"])


class VersionCreate(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    expected_active_version_id: str
    # "fork" derives the new version from the active one; "empty" starts a blank data context.
    mode: Literal["fork", "empty"] = "fork"
    profile_role: Literal["prototype", "target"] | None = None


class VersionUpdate(BaseModel):
    expected_active_version_id: str
    profile_role: Literal["prototype", "target"] | None = None
    label: str | None = Field(default=None, min_length=1, max_length=80)


class VersionActivate(BaseModel):
    version_id: str
    expected_active_version_id: str


class RegulationImpactRequest(BaseModel):
    requirement_id: str | None = None
    rule_text: str | None = Field(default=None, max_length=4000)
    component_types: list[str] | None = Field(default=None, max_length=9)
    materials: list[str] | None = Field(default=None, max_length=20)


class DesignVersion(BaseModel):
    id: str
    project_id: str
    data_workspace_id: str
    parent_version_id: str | None
    label: str
    active: bool
    starts_empty: bool
    source_mode: Literal["fork", "empty"] | None = None
    profile_role: Literal["prototype", "target"] | None = None
    created_at: str


class DesignVersionSet(BaseModel):
    project_id: str
    active_version_id: str
    versions: list[DesignVersion]


def _project(connection, project_id: str):
    project = connection.execute(
        "SELECT * FROM workspaces WHERE id = ? AND status != 'design_version'", (project_id,)
    ).fetchone()
    if project is None:
        raise HTTPException(404, detail="Project not found.")
    return project


def _fork_content(connection, parent_id: str, drafts: dict[str, dict[str, str]], version_id: str, now: str) -> tuple[dict[str, int], dict[str, str]]:
    """Copy the parent version's rows into the new version by reference to shared artifacts.

    Components get new ids (hierarchy remapped); geometry keeps the same bluecad candidate_id and model
    pins keep their exact model/source/contract identity, so no artifact or candidate is duplicated.
    Process drafts are forked on disk by the caller first; `revisions` maps their source head revision
    to the forked one so geometry staleness evidence stays truthful.
    """
    revisions = {fork["source_revision"]: fork["revision"] for fork in drafts.values()}
    components = connection.execute(
        "SELECT * FROM design_components WHERE version_id = ? ORDER BY created_at, id", (parent_id,)
    ).fetchall()
    ids = {row["id"]: str(uuid4()) for row in components}
    for row in components:
        connection.execute(
            "INSERT INTO design_components (id, project_id, version_id, parent_id, name, revision, created_at, "
            "updated_at) VALUES (?, ?, ?, NULL, ?, 1, ?, ?)",
            (ids[row["id"]], row["project_id"], version_id, row["name"], row["created_at"], now),
        )
    for row in components:
        if row["parent_id"] is not None:
            connection.execute("UPDATE design_components SET parent_id = ? WHERE id = ?",
                               (ids[row["parent_id"]], ids[row["id"]]))
    counts = {"components": len(components), "units": 0, "geometry": 0, "models": 0, "drafts": len(drafts)}
    for old, new in ids.items():
        unit = connection.execute("SELECT draft_id, unit_id FROM design_component_units WHERE component_id = ?",
                                  (old,)).fetchone()
        if unit is not None:
            connection.execute("INSERT INTO design_component_units (component_id, version_id, draft_id, unit_id) "
                               "VALUES (?, ?, ?, ?)", (new, version_id, unit["draft_id"], unit["unit_id"]))
            counts["units"] += 1
        geometry = connection.execute(
            "SELECT candidate_id, source_draft_revision FROM design_component_geometry WHERE component_id = ?",
            (old,)).fetchone()
        if geometry is not None:
            source = geometry["source_draft_revision"]
            connection.execute(
                "INSERT INTO design_component_geometry (component_id, candidate_id, source_draft_revision, "
                "updated_at) VALUES (?, ?, ?, ?)",
                (new, geometry["candidate_id"], revisions.get(source, source), now))
            counts["geometry"] += 1
        history = connection.execute(
            "SELECT sequence_json, sequence_digest, compiled_spec_id, candidate_id, revision, updated_by "
            "FROM design_component_feature_history WHERE component_id = ?", (old,),
        ).fetchone()
        if history is not None:
            connection.execute(
                "INSERT INTO design_component_feature_history "
                "(component_id, sequence_json, sequence_digest, compiled_spec_id, candidate_id, revision, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (new, history["sequence_json"], history["sequence_digest"], history["compiled_spec_id"],
                 history["candidate_id"], history["revision"], now, history["updated_by"]),
            )
        for pin in connection.execute(
                "SELECT model_version_id, node, category, source_sha256, contract_sha256, attached_at "
                "FROM design_component_models WHERE component_id = ? ORDER BY rowid", (old,)).fetchall():
            connection.execute(
                "INSERT INTO design_component_models (component_id, model_version_id, node, category, "
                "source_sha256, contract_sha256, attached_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (new, pin["model_version_id"], pin["node"], pin["category"], pin["source_sha256"],
                 pin["contract_sha256"], pin["attached_at"]))
            counts["models"] += 1
    return counts, ids


def _read(connection, project_id: str) -> DesignVersionSet:
    rows = connection.execute(
        "SELECT * FROM design_project_versions WHERE project_id = ? ORDER BY created_at, id", (project_id,)
    ).fetchall()
    versions = [DesignVersion(
        id=row["id"], project_id=row["project_id"], data_workspace_id=row["data_workspace_id"],
        parent_version_id=row["parent_version_id"], label=row["label"], active=bool(row["active"]),
        # Versions created before source_mode existed started empty; only the initial version has no parent.
        starts_empty=row["source_mode"] == "empty" or (row["source_mode"] is None and row["parent_version_id"] is not None),
        source_mode=row["source_mode"], profile_role=row["profile_role"], created_at=row["created_at"],
    ) for row in rows]
    active = next((version.id for version in versions if version.active), None)
    if active is None:
        raise HTTPException(409, detail="Project has no active Design version.")
    return DesignVersionSet(project_id=project_id, active_version_id=active, versions=versions)


@router.get("", response_model=DesignVersionSet)
def list_design_versions(project_id: str) -> DesignVersionSet:
    with open_sqlite_connection() as connection:
        _project(connection, project_id)
        return _read(connection, project_id)


@router.post("", response_model=DesignVersionSet, status_code=201)
def create_design_version(project_id: str, payload: VersionCreate) -> DesignVersionSet:
    label = payload.label.strip()
    if not label:
        raise HTTPException(422, detail="Version label cannot be empty.")
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        project = _project(connection, project_id)
        current = _read(connection, project_id)
        if current.active_version_id != payload.expected_active_version_id:
            raise HTTPException(409, detail="Active Design version changed; reload before creating a version.")
        version_id, workspace_id, now = str(uuid4()), str(uuid4()), utc_now()
        parent = connection.execute(
            "SELECT id, data_workspace_id FROM design_project_versions WHERE id = ?", (current.active_version_id,)
        ).fetchone()
        connection.execute(
            "INSERT INTO workspaces (id, name, slug, description, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'design_version', ?, ?)",
            (workspace_id, f"{project['name']} · {label}", f"design-{workspace_id}",
             "Independent Design version data context", now, now),
        )
        connection.execute(
            "INSERT INTO design_project_versions "
            "(id, project_id, data_workspace_id, parent_version_id, label, active, created_at, source_mode, profile_role) "
            "VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)",
            (version_id, project_id, workspace_id, current.active_version_id, label, now, payload.mode, payload.profile_role),
        )
        counts = {"components": 0, "units": 0, "geometry": 0, "models": 0, "drafts": 0}
        workspace_dir = build_paths().workspaces_dir / workspace_id
        try:
            if payload.mode == "fork":
                # Draft files go to a directory nothing references until commit; removed again on any failure.
                drafts = draft.fork_drafts(parent["data_workspace_id"], workspace_id)
                counts, component_ids = _fork_content(connection, parent["id"], drafts, version_id, now)
                parent_model_path = build_paths().economics_model_file(parent["data_workspace_id"])
                if parent_model_path.is_file():
                    model, _ = load_workspace_economics(parent["data_workspace_id"])
                    remapped = [
                        item.model_copy(
                            update={
                                "component_id": (
                                    component_ids.get(item.component_id, item.component_id)
                                    if item.component_id is not None
                                    else None
                                )
                            }
                        )
                        for item in model.capex_items
                    ]
                    copied = model.model_copy(update={"capex_items": remapped})
                    save_workspace_economics(workspace_id, copied, written_by="user")
            log_event(connection, event_type="DesignVersionCreated", actor="local-user",
                      target_type="DesignVersion", target_id=version_id, workspace_id=project_id,
                      payload={"parent_version_id": current.active_version_id, "mode": payload.mode,
                               "starts_empty": payload.mode == "empty", "forked": counts})
            result = _read(connection, project_id)
            connection.commit()
        except DraftError as error:
            shutil.rmtree(workspace_dir, ignore_errors=True)
            raise HTTPException(error.status, detail=str(error)) from error
        except BaseException:
            shutil.rmtree(workspace_dir, ignore_errors=True)
            raise
        return result


@router.patch("/{version_id}", response_model=DesignVersionSet)
def update_design_version(project_id: str, version_id: str, payload: VersionUpdate) -> DesignVersionSet:
    clean_label: str | None = None
    if "label" in payload.model_fields_set:
        if payload.label is None or not payload.label.strip():
            raise HTTPException(422, detail="Version label cannot be empty.")
        clean_label = payload.label.strip()
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _project(connection, project_id)
        current = _read(connection, project_id)
        if current.active_version_id != payload.expected_active_version_id:
            raise HTTPException(409, detail="Active Design version changed; reload before updating.")
        if not any(version.id == version_id for version in current.versions):
            raise HTTPException(404, detail="Design version not found in this project.")
        fields: list[str] = []
        values: list[Any] = []
        if "profile_role" in payload.model_fields_set:
            fields.append("profile_role = ?")
            values.append(payload.profile_role)
        if "label" in payload.model_fields_set:
            fields.append("label = ?")
            values.append(clean_label)
        if fields:
            connection.execute(f"UPDATE design_project_versions SET {', '.join(fields)} WHERE id = ?", (*values, version_id))
            log_event(connection, event_type="DesignVersionUpdated", actor="local-user",
                      target_type="DesignVersion", target_id=version_id, workspace_id=project_id,
                      payload={key: getattr(payload, key) for key in payload.model_fields_set if key != "expected_active_version_id"})
        result = _read(connection, project_id)
        connection.commit()
        return result


@router.post("/activate", response_model=DesignVersionSet)
def activate_design_version(project_id: str, payload: VersionActivate) -> DesignVersionSet:
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _project(connection, project_id)
        current = _read(connection, project_id)
        if current.active_version_id != payload.expected_active_version_id:
            raise HTTPException(409, detail="Active Design version changed; reload before switching.")
        if not any(version.id == payload.version_id for version in current.versions):
            raise HTTPException(404, detail="Design version not found in this project.")
        if payload.version_id != current.active_version_id:
            connection.execute("UPDATE design_project_versions SET active = 0 WHERE project_id = ? AND active = 1", (project_id,))
            connection.execute("UPDATE design_project_versions SET active = 1 WHERE id = ? AND project_id = ?",
                               (payload.version_id, project_id))
            log_event(connection, event_type="DesignVersionActivated", actor="local-user",
                      target_type="DesignVersion", target_id=payload.version_id, workspace_id=project_id,
                      payload={"previous_version_id": current.active_version_id})
        result = _read(connection, project_id)
        connection.commit()
        return result


@router.get("/diff", response_model=DesignVersionDiff)
def get_design_version_diff(
    project_id: str,
    base_version_id: str,
    target_version_id: str,
) -> DesignVersionDiff:
    """Return a strictly read-only, deterministic semantic diff between two Design versions."""
    with open_sqlite_connection(read_only=True) as connection:
        return diff_design_versions(connection, project_id, base_version_id, target_version_id)


@router.get("/pareto")
def get_design_version_pareto_kpis(project_id: str) -> dict[str, Any]:
    """Return the KPIs the project's versions hold, for choosing Pareto objectives; writes nothing."""
    with open_sqlite_connection(read_only=True) as connection:
        result = pareto_for_project(connection, project_id, None, [])
    return {key: result[key] for key in ("available_kpis", "cost_complete", "version_count")}


@router.post("/pareto")
def post_design_version_pareto(project_id: str, payload: ParetoRequest) -> dict[str, Any]:
    """Return the deterministic Pareto front and weighted ranking of Design versions; writes nothing."""
    objectives = [objective.model_dump() for objective in payload.objectives] if payload.objectives is not None else None
    with open_sqlite_connection(read_only=True) as connection:
        result = pareto_for_project(connection, project_id, payload.version_ids, objectives)
    if result["status"] == "refused":
        raise HTTPException(422, detail=result)
    return result


@router.post("/primary-kpi")
def post_design_version_primary_kpi(
    project_id: str,
    payload: PrimaryKpiRequest | None = None,
) -> dict[str, Any]:
    """Return deterministic primary-KPI version comparison with Spec 484 cost alongside; writes nothing."""
    with open_sqlite_connection(read_only=True) as connection:
        result = primary_kpi_for_project(connection, project_id, payload or PrimaryKpiRequest())
    if result["status"] == "refused":
        raise HTTPException(422, detail=result)
    return result


@router.get("/kpi-preferences", response_model=KpiPreferencesState)
def get_design_kpi_preferences(project_id: str) -> KpiPreferencesState:
    """Return the Design project's current KPI preferences and revision history; writes nothing."""
    with open_sqlite_connection(read_only=True) as connection:
        try:
            resolved = resolve_kpi_project_id(connection, project_id)
            return KpiPreferencesState(
                project_id=resolved,
                current=current_kpi_preferences(resolved, connection=connection),
                history=kpi_preferences_history(resolved, connection=connection),
            )
        except DesignProjectNotFoundError as error:
            raise HTTPException(404, detail=str(error)) from error


@router.put("/kpi-preferences", response_model=KpiPreferencesState)
def put_design_kpi_preferences(project_id: str, payload: KpiPreferencesPutRequest) -> KpiPreferencesState:
    """Validate and append a new KPI preferences revision (no-op if identical to current)."""
    try:
        saved = save_kpi_preferences(project_id, payload.objectives, origin="user", note=payload.note)
    except DesignProjectNotFoundError as error:
        raise HTTPException(404, detail=str(error)) from error
    except InvalidKpiPreferencesError as error:
        raise HTTPException(
            422,
            detail={"status": "refused", "code": error.code, "reason": error.reason, "message": error.reason},
        ) from error
    return KpiPreferencesState(
        project_id=saved.project_id,
        current=saved,
        history=kpi_preferences_history(saved.project_id),
    )


@router.post("/kpi-preferences/restore", response_model=KpiPreferencesState)
def post_restore_design_kpi_preferences(
    project_id: str,
    payload: KpiPreferencesRestoreRequest,
) -> KpiPreferencesState:
    """Append a new revision equal to an earlier KPI preferences revision."""
    try:
        restored = restore_kpi_preferences(project_id, payload.revision, origin="user")
    except DesignProjectNotFoundError as error:
        raise HTTPException(404, detail=str(error)) from error
    except InvalidKpiPreferencesError as error:
        raise HTTPException(
            422,
            detail={"status": "refused", "code": error.code, "reason": error.reason, "message": error.reason},
        ) from error
    return KpiPreferencesState(
        project_id=restored.project_id,
        current=restored,
        history=kpi_preferences_history(restored.project_id),
    )


@router.post("/robustness")
def post_design_version_robustness(project_id: str, payload: RobustnessRequest) -> dict[str, Any]:
    """Return deterministic scenario-envelope robustness across Design versions; writes nothing."""
    with open_sqlite_connection(read_only=True) as connection:
        result = robustness_for_project(connection, project_id, payload)
    if result["status"] == "refused":
        raise HTTPException(422, detail=result)
    return result



@router.post("/similarity")
def post_design_version_similarity(project_id: str, payload: SimilarityRequest) -> dict:
    """Read-only dimensionless-group comparison of the tubular units of two Design versions."""
    with open_sqlite_connection(read_only=True) as connection:
        return compare_versions(connection, project_id, payload)


@router.get("/evidence-distance")
def get_design_version_evidence_distance(project_id: str, version_id: str | None = None) -> dict[str, Any]:
    """Read-only dimensionless-group distance from each tubular unit to the nearest validated case."""
    with open_sqlite_connection(read_only=True) as connection:
        return evidence_distance_for_version(connection, project_id, version_id)


@router.post("/{version_id}/regulation-impact")
def post_design_version_regulation_impact(
    project_id: str,
    version_id: str,
    payload: RegulationImpactRequest,
) -> dict[str, Any]:
    with open_sqlite_connection(read_only=True) as connection:
        exists = connection.execute(
            "SELECT id FROM design_project_versions WHERE id = ? AND project_id = ?",
            (version_id, project_id),
        ).fetchone()
        if exists is None:
            raise HTTPException(404, detail="Design version not found in this project.")
        try:
            return regulation_impact(
                connection,
                project_id,
                version_id,
                requirement_id=payload.requirement_id,
                rule_text=payload.rule_text,
                component_types=payload.component_types,
                materials=payload.materials,
            )
        except LookupError as error:
            raise HTTPException(404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(422, detail=str(error)) from error
