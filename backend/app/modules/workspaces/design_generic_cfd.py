"""Design component generic CFD flow & heat transfer setup and runs (spec 491)."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.database import open_sqlite_connection
from app.modules.bluecad.cfd_pipe import case_runs, light_settings
from app.modules.bluecad.cfd_pipe.bubble_regime import bubble_regime
from app.modules.bluecad.cfd_pipe.generic_flow_execution import resolve_patch_names
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    GenericFlowSettingError,
    GenericFlowSettingsAdmission,
    admit_generic_flow_postprocess_settings,
    admit_generic_flow_settings,
    generic_flow_postprocess_schema,
    generic_flow_schema,
    recorded_defaults,
    solid_wall_settings_without_body,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import (
    LIMIT_FIELDS,
    MeshLimitError,
    admit_mesh_limits,
    host_ceilings,
    read_host,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import (
    SOURCES as LIMIT_SOURCES,
)
from app.modules.bluecad.cfd_pipe.streamline_case import VelocityError, read_source_velocity
from app.modules.bluecad.spec import geometry_spec_id
from app.modules.events.service import log_event, utc_now
from app.modules.workspaces.design_components import (
    _active_version,
    _attached_geometry_spec,
    _component,
    _data_workspace_id,
    _template_source,
)

router = APIRouter(
    prefix="/workspaces/{project_id}/design-versions/{version_id}/components",
    tags=["design"],
)


class SourcedValues(BaseModel):
    model_config = {"extra": "forbid"}
    values: dict[str, Any] = Field(default_factory=dict)
    sources: dict[str, str] = Field(default_factory=dict)


class GenericCfdSetupSet(BaseModel):
    model_config = {"extra": "forbid"}
    mesh_run_id: str
    settings: SourcedValues = Field(default_factory=SourcedValues)
    expected_revision: int
    expected_active_version_id: str


class GenericCfdPostprocessSetupSet(BaseModel):
    model_config = {"extra": "forbid"}
    settings: SourcedValues = Field(default_factory=SourcedValues)
    expected_revision: int
    expected_active_version_id: str


class GenericCfdPostprocessRerunRequest(BaseModel):
    model_config = {"extra": "forbid"}
    settings: SourcedValues | None = None


def _setting_refusal(status: int, error: GenericFlowSettingError) -> HTTPException:
    return HTTPException(
        status,
        detail={"code": error.code, "field": error.field, "message": str(error), "detail": error.detail},
    )


def _current_candidate_digest(connection, workspace_id: str, component_id: str) -> tuple[str | None, str | None]:
    raw, why = _attached_geometry_spec(connection, workspace_id, component_id)
    if raw is None:
        return None, why or "geometry_missing"
    try:
        return geometry_spec_id(raw), None
    except ValueError as exc:
        return None, f"geometry_unreadable: {exc}"


def _json_values(values: dict[str, Any]) -> dict[str, Any]:
    return {key: list(val) if isinstance(val, tuple) else val for key, val in values.items()}


def _explicit_values_and_sources(settings_obj: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Strip ``default``-sourced entries so stored settings re-admit cleanly through ``admit_generic_flow_settings``."""
    raw_values_obj = settings_obj.get("values")
    raw_values: dict[str, Any] = raw_values_obj if isinstance(raw_values_obj, dict) else {}
    raw_sources_obj = settings_obj.get("sources")
    raw_sources: dict[str, Any] = raw_sources_obj if isinstance(raw_sources_obj, dict) else {}
    values: dict[str, Any] = {}
    sources: dict[str, str] = {}
    for key, val in raw_values.items():
        src = raw_sources.get(key)
        if src == "default":
            continue
        values[key] = val
        if isinstance(src, str):
            sources[key] = src
    for key, src in raw_sources.items():
        if key not in values and src != "default" and isinstance(src, str):
            sources[key] = src
    return values, sources


def _has_internal_body(mapping_json: str) -> bool:
    """Whether a stored mesh-setup mapping names an internal solid; ``solid_id`` is null without one (spec 506)."""
    return json.loads(mapping_json)["solid_id"] is not None


def _setup_staleness(
    connection,
    workspace_id: str,
    component_id: str,
    *,
    mesh_run_id: str,
    saved_candidate_digest: str,
    saved_mesh_setup_digest: str,
    settings_json: str,
) -> list[str]:
    reasons: list[str] = []
    current_candidate_digest, geom_err = _current_candidate_digest(connection, workspace_id, component_id)
    if current_candidate_digest is None:
        reasons.append("geometry_missing" if geom_err == "geometry_missing" else "geometry_unreadable")
    elif current_candidate_digest != saved_candidate_digest:
        reasons.append("geometry_changed")

    mesh_row = connection.execute(
        "SELECT setup_digest, candidate_digest, mapping_json FROM design_component_mesh_setups WHERE component_id = ?",
        (component_id,),
    ).fetchone()
    if mesh_row is None:
        reasons.append("mesh_setup_missing")
    elif mesh_row["setup_digest"] != saved_mesh_setup_digest:
        reasons.append("mesh_setup_changed")
    if mesh_row is not None and not _has_internal_body(mesh_row["mapping_json"]):
        saved_values = json.loads(settings_json).get("values")
        if isinstance(saved_values, dict) and solid_wall_settings_without_body(saved_values):
            # Never silently ignored: the stored solid-wall values cannot apply to an enclosure-only mesh.
            reasons.append("solid_wall_settings_without_body")

    try:
        mesh_run = case_runs.read_mesh_run(workspace_id, component_id, mesh_run_id)
    except case_runs.CaseRunError:
        reasons.append("mesh_run_missing")
    else:
        raw_mesh_info = mesh_run.get("mesh")
        mesh_info: dict[str, Any] = raw_mesh_info if isinstance(raw_mesh_info, dict) else {}
        if mesh_run.get("state") != "finished" or mesh_info.get("status") != "meshed":
            reasons.append("mesh_run_not_meshed")
        elif (
            (current_candidate_digest is not None and mesh_run.get("candidate_digest") != current_candidate_digest)
            or mesh_run.get("setup_digest") != saved_mesh_setup_digest
        ):
            reasons.append("mesh_run_stale")

    return reasons


def _setup_view(
    connection,
    workspace_id: str,
    component_id: str,
    row,
    *,
    component_revision: int | None = None,
) -> dict[str, Any]:
    reasons = _setup_staleness(
        connection,
        workspace_id,
        component_id,
        mesh_run_id=row["mesh_run_id"],
        saved_candidate_digest=row["candidate_digest"],
        saved_mesh_setup_digest=row["mesh_setup_digest"],
        settings_json=row["settings_json"],
    )
    active_undo = None
    if component_revision is not None:
        active_undo = connection.execute(
            "SELECT undo_token FROM design_component_generic_cfd_undo "
            "WHERE component_id = ? AND created_revision = ? AND created_setup_digest = ? AND consumed_at IS NULL "
            "ORDER BY rowid DESC LIMIT 1",
            (component_id, int(component_revision), row["setup_digest"]),
        ).fetchone()
    settings = json.loads(row["settings_json"])
    values = settings.get("values") or {}
    advice = ({"bubble_regime": bubble_regime(values)}
              if values.get("solver_mode") == "twoPhaseEulerFoam" else {})
    return {
        **advice,
        "component_id": row["component_id"],
        "mesh_run_id": row["mesh_run_id"],
        "settings": settings,
        "setup_digest": row["setup_digest"],
        "candidate_digest": row["candidate_digest"],
        "mesh_setup_digest": row["mesh_setup_digest"],
        "updated_at": row["updated_at"],
        "source": _template_source(row["updated_by"]),
        "active_undo_token": str(active_undo["undo_token"]) if active_undo is not None else None,
        "stale": bool(reasons),
        "stale_reasons": reasons,
    }


@router.get("/{component_id}/generic-cfd-schema")
def get_component_generic_cfd_schema(project_id: str, version_id: str, component_id: str) -> dict[str, Any]:
    """Return all editable generic flow/heat native settings, defaults, bounds, host ceilings, and deferred keys."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
    try:
        readings = read_host(get_settings().data_root)
    except (MeshLimitError, OSError) as error:
        schema = generic_flow_schema(None)
        schema["host_ceilings"] = {"unavailable": str(error)}
        return schema
    return generic_flow_schema(readings)


@router.get("/{component_id}/generic-cfd-setup")
def get_component_generic_cfd_setup(project_id: str, version_id: str, component_id: str) -> dict[str, Any] | None:
    """Return the saved generic CFD setup, marked stale when geometry, mesh setup, or mesh run diverges."""
    with open_sqlite_connection() as connection:
        comp = _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if row is None:
            return None
        return _setup_view(connection, workspace_id, component_id, row, component_revision=int(comp["revision"]))


def _verify_mesh_run_for_save(
    workspace_id: str,
    component_id: str,
    mesh_run_id: str,
    *,
    current_candidate_digest: str,
    current_mesh_setup_digest: str,
) -> dict[str, Any]:
    try:
        mesh_run = case_runs.read_mesh_run(workspace_id, component_id, mesh_run_id)
    except case_runs.CaseRunError as exc:
        raise HTTPException(
            409,
            detail={"code": "mesh_run_missing", "message": "Referenced Spec 478 mesh run was not found."},
        ) from exc
    raw_mesh_info = mesh_run.get("mesh")
    mesh_info: dict[str, Any] = raw_mesh_info if isinstance(raw_mesh_info, dict) else {}
    if mesh_run.get("state") != "finished" or mesh_info.get("status") != "meshed":
        raise HTTPException(
            409,
            detail={
                "code": "mesh_run_not_meshed",
                "message": "Referenced mesh run is not a finished meshed Spec 478 run.",
            },
        )
    if (
        mesh_run.get("candidate_digest") != current_candidate_digest
        or mesh_run.get("setup_digest") != current_mesh_setup_digest
    ):
        raise HTTPException(
            409,
            detail={
                "code": "mesh_run_stale",
                "message": "Referenced mesh run does not match the current geometry and saved mesh setup.",
            },
        )
    return mesh_run


def record_generic_cfd_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    payload: GenericCfdSetupSet,
    *,
    actor: str,
    create_undo: bool = False,
) -> dict[str, Any]:
    """Validate and persist a component generic CFD setup; ``create_undo=True`` creates a one-click Undo token."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        current_candidate_digest, geom_err = _current_candidate_digest(connection, workspace_id, component_id)
        if current_candidate_digest is None:
            raise HTTPException(409, detail={"code": "source_unverified", "message": geom_err})
        mesh_setup_row = connection.execute(
            "SELECT * FROM design_component_mesh_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if mesh_setup_row is None:
            raise HTTPException(
                409,
                detail={"code": "mesh_setup_missing", "message": "No saved Spec 478 mesh setup; save a mesh setup first."},
            )
        if mesh_setup_row["candidate_digest"] != current_candidate_digest:
            raise HTTPException(
                409,
                detail={
                    "code": "mesh_setup_stale",
                    "message": "Saved mesh setup is stale because the attached geometry changed.",
                },
            )
        mesh_setup_digest = str(mesh_setup_row["setup_digest"])
        internal_body = _has_internal_body(mesh_setup_row["mapping_json"])
        saved_row = connection.execute(
            "SELECT settings_json FROM design_component_generic_cfd_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
    recorded = (recorded_defaults(json.loads(saved_row["settings_json"]),
                                  payload.settings.values.get("solver_mode", "simpleFoam"))
                if saved_row is not None else {})

    _verify_mesh_run_for_save(
        workspace_id,
        component_id,
        payload.mesh_run_id,
        current_candidate_digest=current_candidate_digest,
        current_mesh_setup_digest=mesh_setup_digest,
    )

    try:
        readings = read_host(get_settings().data_root)
    except (MeshLimitError, OSError) as error:
        raise HTTPException(409, detail={"code": "HOST_READING_UNAVAILABLE", "message": str(error)}) from error

    try:
        admission: GenericFlowSettingsAdmission = admit_generic_flow_settings(
            payload.settings.values,
            payload.settings.sources,
            host_readings=readings,
            internal_body=internal_body,
            recorded=recorded,
        )
    except GenericFlowSettingError as error:
        raise _setting_refusal(422, error) from error

    settings_obj = {"values": _json_values(admission.values), "sources": admission.sources}
    settings_json = json.dumps(settings_obj, sort_keys=True, separators=(",", ":"), allow_nan=False)

    undo_token: str | None = None
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _active_version(connection, project_id, version_id, payload.expected_active_version_id)
        current = _component(connection, project_id, version_id, component_id)
        if current["revision"] != payload.expected_revision:
            raise HTTPException(
                409,
                detail={
                    "code": "revision_changed",
                    "message": "Component changed; reload before saving the generic CFD setup.",
                },
            )
        rechecked_candidate, _ = _current_candidate_digest(connection, workspace_id, component_id)
        if rechecked_candidate != current_candidate_digest:
            raise HTTPException(
                409,
                detail={"code": "source_mismatch", "message": "Attached geometry changed while saving; reload."},
            )
        rechecked_mesh = connection.execute(
            "SELECT setup_digest FROM design_component_mesh_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if rechecked_mesh is None or rechecked_mesh["setup_digest"] != mesh_setup_digest:
            raise HTTPException(
                409,
                detail={"code": "mesh_setup_stale", "message": "Mesh setup changed while saving; reload."},
            )

        now = utc_now()
        if create_undo:
            existing = connection.execute(
                "SELECT * FROM design_component_generic_cfd_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
            previous_row_json = (
                json.dumps(dict(existing), sort_keys=True, separators=(",", ":"), allow_nan=False)
                if existing is not None
                else None
            )
            undo_token = uuid4().hex
            connection.execute(
                "INSERT INTO design_component_generic_cfd_undo "
                "(undo_token, component_id, previous_row_json, created_revision, created_setup_digest, "
                "created_at, consumed_at) VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (
                    undo_token,
                    component_id,
                    previous_row_json,
                    payload.expected_revision + 1,
                    admission.setup_digest,
                    now,
                ),
            )

        connection.execute(
            "INSERT INTO design_component_generic_cfd_setups "
            "(component_id, mesh_run_id, settings_json, setup_digest, candidate_digest, mesh_setup_digest, "
            "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(component_id) DO UPDATE SET mesh_run_id = excluded.mesh_run_id, "
            "settings_json = excluded.settings_json, setup_digest = excluded.setup_digest, "
            "candidate_digest = excluded.candidate_digest, mesh_setup_digest = excluded.mesh_setup_digest, "
            "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
            (
                component_id,
                payload.mesh_run_id,
                settings_json,
                admission.setup_digest,
                current_candidate_digest,
                mesh_setup_digest,
                now,
                actor,
            ),
        )
        connection.execute(
            "UPDATE design_components SET revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, component_id),
        )
        event_payload: dict[str, Any] = {
            "version_id": version_id,
            "mesh_run_id": payload.mesh_run_id,
            "setup_digest": admission.setup_digest,
            "candidate_digest": current_candidate_digest,
            "mesh_setup_digest": mesh_setup_digest,
            "revision": payload.expected_revision + 1,
        }
        if undo_token is not None:
            event_payload["undo_token"] = undo_token
        log_event(
            connection,
            event_type="DesignComponentGenericCfdSetupSet",
            actor=actor,
            target_type="DesignComponent",
            target_id=component_id,
            workspace_id=project_id,
            payload=event_payload,
        )
        row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        view = _setup_view(
            connection, workspace_id, component_id, row, component_revision=payload.expected_revision + 1
        )
        connection.commit()

    view["revision"] = payload.expected_revision + 1
    view["effective"] = {
        "values": _json_values(admission.values),
        "sources": admission.sources,
        "host_ceilings": admission.ceilings,
    }
    if undo_token is not None:
        view["undo_token"] = undo_token
    return view


@router.put("/{component_id}/generic-cfd-setup")
def set_component_generic_cfd_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    payload: GenericCfdSetupSet,
) -> dict[str, Any]:
    """Save the native generic CFD settings against a verified Spec 478 mesh run."""
    return record_generic_cfd_setup(project_id, version_id, component_id, payload, actor="local-user", create_undo=False)


@router.post("/{component_id}/generic-cfd-setup/undo/{undo_token}")
def undo_component_generic_cfd_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    undo_token: str,
) -> dict[str, Any]:
    """Atomically restore the previous generic CFD setup (or remove it when none existed before)."""
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _active_version(connection, project_id, version_id, version_id)
        current = _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        undo_row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_undo WHERE undo_token = ? AND component_id = ?",
            (undo_token, component_id),
        ).fetchone()
        if undo_row is None:
            raise HTTPException(404, detail={"code": "undo_token_not_found", "message": "Undo token was not found."})
        if undo_row["consumed_at"] is not None:
            raise HTTPException(
                409,
                detail={"code": "undo_already_consumed", "message": "Undo token was already consumed."},
            )
        cur_setup = connection.execute(
            "SELECT setup_digest FROM design_component_generic_cfd_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if (
            int(current["revision"]) != int(undo_row["created_revision"])
            or cur_setup is None
            or str(cur_setup["setup_digest"]) != str(undo_row["created_setup_digest"])
        ):
            raise HTTPException(
                409,
                detail={
                    "code": "undo_superseded",
                    "message": "Component or generic CFD setup was modified after this change; reload before undoing.",
                },
            )
        now = utc_now()
        updated = connection.execute(
            "UPDATE design_component_generic_cfd_undo SET consumed_at = ? "
            "WHERE undo_token = ? AND component_id = ? AND consumed_at IS NULL",
            (now, undo_token, component_id),
        )
        if updated.rowcount != 1:
            raise HTTPException(
                409,
                detail={"code": "undo_already_consumed", "message": "Undo token was already consumed."},
            )

        previous_raw = undo_row["previous_row_json"]
        if previous_raw is None:
            connection.execute(
                "DELETE FROM design_component_generic_cfd_setups WHERE component_id = ?",
                (component_id,),
            )
        else:
            prev = json.loads(previous_raw)
            connection.execute(
                "INSERT INTO design_component_generic_cfd_setups "
                "(component_id, mesh_run_id, settings_json, setup_digest, candidate_digest, mesh_setup_digest, "
                "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(component_id) DO UPDATE SET mesh_run_id = excluded.mesh_run_id, "
                "settings_json = excluded.settings_json, setup_digest = excluded.setup_digest, "
                "candidate_digest = excluded.candidate_digest, mesh_setup_digest = excluded.mesh_setup_digest, "
                "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                (
                    component_id,
                    prev["mesh_run_id"],
                    prev["settings_json"],
                    prev["setup_digest"],
                    prev["candidate_digest"],
                    prev["mesh_setup_digest"],
                    prev["updated_at"],
                    prev["updated_by"],
                ),
            )

        next_revision = int(current["revision"]) + 1
        connection.execute(
            "UPDATE design_components SET revision = ?, updated_at = ? WHERE id = ?",
            (next_revision, now, component_id),
        )
        log_event(
            connection,
            event_type="DesignComponentGenericCfdSetupUndone",
            actor="local-user",
            target_type="DesignComponent",
            target_id=component_id,
            workspace_id=project_id,
            payload={"version_id": version_id, "undo_token": undo_token, "revision": next_revision},
        )
        restored_row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        restored = (
            _setup_view(connection, workspace_id, component_id, restored_row, component_revision=next_revision)
            if restored_row is not None
            else None
        )
        connection.commit()

    return {"undone": True, "undo_token": undo_token, "revision": next_revision, "setup": restored}


@router.post("/{component_id}/generic-cfd-runs", status_code=202)
def start_component_generic_cfd_run(project_id: str, version_id: str, component_id: str) -> dict[str, Any]:
    """Start a background generic flow/heat solver run from the saved setup; fail-closed if missing or stale."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(
                409,
                detail={"code": "generic_cfd_setup_missing", "message": "No saved generic CFD setup; save a setup first."},
            )
        reasons = _setup_staleness(
            connection,
            workspace_id,
            component_id,
            mesh_run_id=row["mesh_run_id"],
            saved_candidate_digest=row["candidate_digest"],
            saved_mesh_setup_digest=row["mesh_setup_digest"],
            settings_json=row["settings_json"],
        )
        if reasons:
            raise HTTPException(
                409,
                detail={
                    "code": "generic_cfd_setup_stale",
                    "stale_reasons": reasons,
                    "message": "Saved generic CFD setup is stale against the current geometry, mesh setup, or mesh run.",
                },
            )
        saved_mesh_run_id = str(row["mesh_run_id"])
        saved_candidate_digest = str(row["candidate_digest"])
        saved_mesh_setup_digest = str(row["mesh_setup_digest"])
        saved_setup_digest = str(row["setup_digest"])
        saved_settings_json = str(row["settings_json"])
        saved_updated_by = str(row["updated_by"])

    mesh_run = _verify_mesh_run_for_save(
        workspace_id,
        component_id,
        saved_mesh_run_id,
        current_candidate_digest=saved_candidate_digest,
        current_mesh_setup_digest=saved_mesh_setup_digest,
    )
    mesh_setup = mesh_run.get("setup")
    if not isinstance(mesh_setup, dict) or not isinstance(mesh_setup.get("mapping"), dict):
        raise HTTPException(
            409,
            detail={
                "code": "mesh_setup_file_missing",
                "message": "Referenced Spec 478 mesh run setup.json evidence is missing or unreadable.",
            },
        )

    try:
        readings = read_host(get_settings().data_root)
    except (MeshLimitError, OSError) as error:
        raise HTTPException(409, detail={"code": "HOST_READING_UNAVAILABLE", "message": str(error)}) from error

    saved_settings = json.loads(saved_settings_json)
    values, sources = _explicit_values_and_sources(saved_settings)
    try:
        run_mapping = mesh_setup["mapping"]
        no_body = "solid_id" in run_mapping and run_mapping["solid_id"] is None  # the mesh run maps no internal body
        admission = admit_generic_flow_settings(
            values, sources, host_readings=readings, internal_body=not no_body,
            recorded=recorded_defaults(saved_settings, values.get("solver_mode", "simpleFoam")))
        patches = resolve_patch_names(mesh_setup)
        with open_sqlite_connection() as post_conn:
            post_row = post_conn.execute(
                "SELECT settings_json FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
        if post_row is not None:
            post_saved = json.loads(post_row["settings_json"])
            post_values, post_sources = _explicit_values_and_sources(post_saved)
        else:
            post_values, post_sources = {}, {}
        postprocess_admission = admit_generic_flow_postprocess_settings(
            post_values, post_sources, reserved_patch_names=patches.values()
        )
    except GenericFlowSettingError as error:
        raise _setting_refusal(422, error) from error

    if admission.setup_digest != saved_setup_digest:
        raise HTTPException(
            409,
            detail={"code": "generic_cfd_setup_digest_mismatch", "message": "Saved setup digest no longer matches admitted settings."},
        )

    def _pre_execute_check() -> str | None:
        with open_sqlite_connection(read_only=True) as check_conn:
            ver_row = check_conn.execute(
                "SELECT active FROM design_project_versions WHERE project_id = ? AND id = ?",
                (project_id, version_id),
            ).fetchone()
            if ver_row is None or int(ver_row["active"]) != 1:
                return "version_inactive_before_start"
            cur_candidate, _ = _current_candidate_digest(check_conn, workspace_id, component_id)
            if cur_candidate != saved_candidate_digest:
                return "geometry_changed_before_start"
            cur_mesh = check_conn.execute(
                "SELECT setup_digest FROM design_component_mesh_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
            if cur_mesh is None or str(cur_mesh["setup_digest"]) != saved_mesh_setup_digest:
                return "mesh_setup_changed_before_start"
            cur_setup = check_conn.execute(
                "SELECT setup_digest, mesh_run_id FROM design_component_generic_cfd_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
            if (
                cur_setup is None
                or str(cur_setup["setup_digest"]) != saved_setup_digest
                or str(cur_setup["mesh_run_id"]) != saved_mesh_run_id
            ):
                return "setup_changed_before_start"
        return None

    try:
        return case_runs.start_generic_flow_run(
            workspace_id,
            component_id,
            admission,
            mesh_run_id=saved_mesh_run_id,
            mesh_run_record=mesh_run,
            mesh_setup=mesh_setup,
            candidate_digest=saved_candidate_digest,
            mesh_setup_digest=saved_mesh_setup_digest,
            source=_template_source(saved_updated_by),
            pre_execute_check=_pre_execute_check,
            postprocess=postprocess_admission,
        )
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


def _generic_run_context(project_id: str, version_id: str, component_id: str) -> tuple[str, dict[str, Any]]:
    with open_sqlite_connection(read_only=True) as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        candidate_digest, geom_err = _current_candidate_digest(connection, workspace_id, component_id)
        mesh_row = connection.execute(
            "SELECT setup_digest FROM design_component_mesh_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        setup_row = connection.execute(
            "SELECT setup_digest, mesh_run_id FROM design_component_generic_cfd_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        post_row = connection.execute(
            "SELECT postprocess_setup_digest FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
    return workspace_id, {
        "candidate_digest": candidate_digest,
        "geometry_error": geom_err,
        "mesh_setup_digest": mesh_row["setup_digest"] if mesh_row else None,
        "setup_digest": setup_row["setup_digest"] if setup_row else None,
        "mesh_run_id": setup_row["mesh_run_id"] if setup_row else None,
        "postprocess_setup_digest": (
            post_row["postprocess_setup_digest"]
            if post_row
            else admit_generic_flow_postprocess_settings(None, None).postprocess_setup_digest
        ),
    }


def _run_stale_reasons(record: dict[str, Any], current: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    if current["candidate_digest"] != record.get("candidate_digest"):
        reasons.append(
            "geometry_changed"
            if current["candidate_digest"]
            else ("geometry_missing" if current["geometry_error"] == "geometry_missing" else "geometry_unreadable")
        )
    if current["mesh_setup_digest"] != record.get("mesh_setup_digest"):
        reasons.append("mesh_setup_changed" if current["mesh_setup_digest"] else "mesh_setup_missing")
    if current["setup_digest"] != record.get("setup_digest"):
        reasons.append("setup_changed" if current["setup_digest"] else "setup_missing")
    if current["mesh_run_id"] is not None and current["mesh_run_id"] != record.get("mesh_run_id"):
        reasons.append("mesh_run_changed")
    return reasons


def _with_run_staleness(record: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    reasons = _run_stale_reasons(record, current)
    return {**record, "stale": bool(reasons), "stale_reasons": reasons}


def generic_run_currency(project_id: str, version_id: str, component_id: str, run_id: str) -> dict[str, Any]:
    """Read-only currency of one pinned generic flow run (spec 505)."""
    keys = ("candidate_digest", "mesh_setup_digest", "setup_digest")
    try:
        workspace_id, current = _generic_run_context(project_id, version_id, component_id)
    except (HTTPException, TypeError):  # the component, or the version row, no longer exists
        return {**dict.fromkeys(keys), "run": None, "stale_reasons": ["source_missing"]}
    digests = {key: current[key] for key in keys}
    try:
        record = case_runs.read_generic_flow_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError:
        return {**digests, "run": None, "stale_reasons": []}
    return {**digests, "run": record, "stale_reasons": _run_stale_reasons(record, current)}


def _list_generic_cfd_runs_internal(
    project_id: str,
    version_id: str,
    component_id: str,
    *,
    settle: bool = True,
    limit: int | None = 20,
) -> list[dict[str, Any]]:
    workspace_id, current = _generic_run_context(project_id, version_id, component_id)
    runs = (case_runs.list_generic_flow_runs(workspace_id, component_id) if settle else
            case_runs.list_generic_flow_runs(workspace_id, component_id, limit=limit, settle=False))
    return [
        _with_run_staleness(record, current)
        for record in runs
    ]


@router.get("/{component_id}/generic-cfd-runs")
def list_component_generic_cfd_runs(project_id: str, version_id: str, component_id: str) -> list[dict[str, Any]]:
    return _list_generic_cfd_runs_internal(project_id, version_id, component_id)


@router.get("/{component_id}/generic-cfd-runs/{run_id}")
def get_component_generic_cfd_run(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
) -> dict[str, Any]:
    workspace_id, current = _generic_run_context(project_id, version_id, component_id)
    try:
        record = case_runs.read_generic_flow_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error
    return _with_run_staleness(record, current)


def _owned_generic_run_scope(project_id: str, version_id: str, component_id: str, run_id: str) -> str:
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
    try:
        case_runs.read_generic_flow_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error
    return workspace_id


@router.get("/{component_id}/generic-cfd-runs/{run_id}/events")
def get_component_generic_cfd_run_events(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    cursor: int = 0,
) -> dict[str, Any]:
    workspace_id = _owned_generic_run_scope(project_id, version_id, component_id, run_id)
    try:
        return case_runs.read_events(workspace_id, component_id, run_id, cursor)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


class StopRunRequest(BaseModel):
    model_config = {"extra": "forbid"}
    keep_last_state: bool = False


@router.post("/{component_id}/generic-cfd-runs/{run_id}/stop")
def stop_component_generic_cfd_run(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    body: StopRunRequest | None = None,
) -> dict[str, Any]:
    workspace_id = _owned_generic_run_scope(project_id, version_id, component_id, run_id)
    try:
        return case_runs.request_stop(
            workspace_id,
            component_id,
            run_id,
            keep_last_state=bool(body and body.keep_last_state),
        )
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


@router.post("/{component_id}/generic-cfd-runs/{run_id}/checkpoint-pause")
def pause_component_generic_cfd_run(
    project_id: str, version_id: str, component_id: str, run_id: str,
) -> dict[str, Any]:
    workspace_id = _owned_generic_run_scope(project_id, version_id, component_id, run_id)
    try:
        return case_runs.request_checkpoint_pause(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


@router.post("/{component_id}/generic-cfd-runs/{run_id}/checkpoint-resume", status_code=202)
def resume_component_generic_cfd_run(
    project_id: str, version_id: str, component_id: str, run_id: str,
) -> dict[str, Any]:
    workspace_id, current = _generic_run_context(project_id, version_id, component_id)
    try:
        record = case_runs.read_generic_flow_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error
    stale = _run_stale_reasons(record, current)
    if stale:
        raise HTTPException(409, detail={"code": "generic_cfd_run_stale", "stale_reasons": stale})
    mesh_run_id = str(record.get("mesh_run_id") or "")
    mesh_run = _verify_mesh_run_for_save(
        workspace_id, component_id, mesh_run_id,
        current_candidate_digest=str(record.get("candidate_digest") or ""),
        current_mesh_setup_digest=str(record.get("mesh_setup_digest") or ""),
    )
    mesh_setup = mesh_run.get("setup")
    if not isinstance(mesh_setup, dict) or not isinstance(mesh_setup.get("mapping"), dict):
        raise HTTPException(409, detail={"code": "mesh_setup_file_missing", "message": "Mesh setup evidence is missing."})
    try:
        return case_runs.resume_checkpoint_run(
            workspace_id, component_id, run_id,
            mesh_run_record=mesh_run, mesh_setup=mesh_setup,
        )
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


# --- Spec 509: 3D post-process settings, bounded VTK fields-3d, and re-sampling ------------------------------------


def _reserved_patch_names_from_mesh(connection: Any, component_id: str) -> list[str]:
    mesh_row = connection.execute(
        "SELECT mapping_json FROM design_component_mesh_setups WHERE component_id = ?",
        (component_id,),
    ).fetchone()
    if mesh_row is None:
        return []
    try:
        mapping = json.loads(mesh_row["mapping_json"])
    except (ValueError, TypeError):
        return []
    names: list[str] = []
    if isinstance(mapping, dict):
        for role in ("enclosure_wall", "solid_wall", "inlet", "outlet"):
            entry = mapping.get(role)
            if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"]:
                names.append(entry["name"])
    return names


def _postprocess_setup_view(
    connection: Any,
    component_id: str,
    row: Any,
    *,
    component_revision: int | None = None,
) -> dict[str, Any]:
    if row is None:
        default_adm = admit_generic_flow_postprocess_settings(None, None)
        return {
            "component_id": component_id,
            "settings": {"values": default_adm.values, "sources": default_adm.sources},
            "postprocess_setup_digest": default_adm.postprocess_setup_digest,
            "updated_at": None,
            "source": "default",
            "saved": False,
            "active_undo_token": None,
        }
    active_undo = None
    if component_revision is not None:
        active_undo = connection.execute(
            "SELECT undo_token FROM design_component_generic_cfd_postprocess_undo "
            "WHERE component_id = ? AND created_revision = ? AND created_setup_digest = ? AND consumed_at IS NULL "
            "ORDER BY rowid DESC LIMIT 1",
            (component_id, int(component_revision), row["postprocess_setup_digest"]),
        ).fetchone()
    return {
        "component_id": row["component_id"],
        "settings": json.loads(row["settings_json"]),
        "postprocess_setup_digest": row["postprocess_setup_digest"],
        "updated_at": row["updated_at"],
        "source": _template_source(row["updated_by"]),
        "saved": True,
        "active_undo_token": str(active_undo["undo_token"]) if active_undo is not None else None,
    }


@router.get("/{component_id}/generic-cfd-postprocess-schema")
def get_component_generic_cfd_postprocess_schema(
    project_id: str,
    version_id: str,
    component_id: str,
) -> dict[str, Any]:
    """Return editable and fixed 3D post-process settings schema (spec 509)."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
    return generic_flow_postprocess_schema()


@router.get("/{component_id}/generic-cfd-postprocess-setup")
def get_component_generic_cfd_postprocess_setup(
    project_id: str,
    version_id: str,
    component_id: str,
) -> dict[str, Any]:
    """Return the saved 3D post-process settings for a component, or defaults if not yet saved."""
    with open_sqlite_connection() as connection:
        comp = _component(connection, project_id, version_id, component_id)
        row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        return _postprocess_setup_view(connection, component_id, row, component_revision=int(comp["revision"]))


def record_generic_cfd_postprocess_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    payload: GenericCfdPostprocessSetupSet,
    *,
    actor: str,
    create_undo: bool = False,
) -> dict[str, Any]:
    """Validate and persist 3D post-process settings independently of solver setup_digest."""
    undo_token: str | None = None
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _active_version(connection, project_id, version_id, payload.expected_active_version_id)
        current = _component(connection, project_id, version_id, component_id)
        if int(current["revision"]) != payload.expected_revision:
            raise HTTPException(
                409,
                detail={
                    "code": "stale_component_revision",
                    "message": "Component revision changed; reload before saving post-process settings.",
                },
            )
        reserved = _reserved_patch_names_from_mesh(connection, component_id)
        try:
            admission = admit_generic_flow_postprocess_settings(
                payload.settings.values,
                payload.settings.sources,
                reserved_patch_names=reserved,
            )
        except GenericFlowSettingError as error:
            raise _setting_refusal(422, error) from error

        settings_json = json.dumps(
            {"values": admission.values, "sources": admission.sources},
            sort_keys=True,
        )
        now = utc_now()
        if create_undo:
            existing = connection.execute(
                "SELECT * FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
            previous_row_json = (
                json.dumps(dict(existing), sort_keys=True, separators=(",", ":"), allow_nan=False)
                if existing is not None
                else None
            )
            undo_token = uuid4().hex
            connection.execute(
                "INSERT INTO design_component_generic_cfd_postprocess_undo "
                "(undo_token, component_id, previous_row_json, created_revision, created_setup_digest, "
                "created_at, consumed_at) VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (
                    undo_token,
                    component_id,
                    previous_row_json,
                    payload.expected_revision + 1,
                    admission.postprocess_setup_digest,
                    now,
                ),
            )
        connection.execute(
            "INSERT INTO design_component_generic_cfd_postprocess_setups "
            "(component_id, settings_json, postprocess_setup_digest, updated_at, updated_by) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(component_id) DO UPDATE SET "
            "settings_json = excluded.settings_json, "
            "postprocess_setup_digest = excluded.postprocess_setup_digest, "
            "updated_at = excluded.updated_at, "
            "updated_by = excluded.updated_by",
            (component_id, settings_json, admission.postprocess_setup_digest, now, actor),
        )
        connection.execute(
            "UPDATE design_components SET revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, component_id),
        )
        event_payload: dict[str, Any] = {
            "component_id": component_id,
            "version_id": version_id,
            "postprocess_setup_digest": admission.postprocess_setup_digest,
            "revision": payload.expected_revision + 1,
        }
        if undo_token is not None:
            event_payload["undo_token"] = undo_token
        log_event(
            connection,
            event_type="DesignComponentGenericCfdPostprocessSetupSet",
            actor=actor,
            target_type="DesignComponent",
            target_id=component_id,
            workspace_id=project_id,
            payload=event_payload,
        )
        row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        view = _postprocess_setup_view(
            connection, component_id, row, component_revision=payload.expected_revision + 1
        )
        connection.commit()
    view["revision"] = payload.expected_revision + 1
    if undo_token is not None:
        view["undo_token"] = undo_token
    return view


@router.put("/{component_id}/generic-cfd-postprocess-setup")
def set_component_generic_cfd_postprocess_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    payload: GenericCfdPostprocessSetupSet,
) -> dict[str, Any]:
    return record_generic_cfd_postprocess_setup(
        project_id, version_id, component_id, payload, actor="local-user", create_undo=False
    )


@router.post("/{component_id}/generic-cfd-postprocess-setup/undo/{undo_token}")
def undo_component_generic_cfd_postprocess_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    undo_token: str,
) -> dict[str, Any]:
    """Atomically restore the previous 3D post-process setup (or remove it when none existed before)."""
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _active_version(connection, project_id, version_id, version_id)
        current = _component(connection, project_id, version_id, component_id)
        undo_row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_postprocess_undo WHERE undo_token = ? AND component_id = ?",
            (undo_token, component_id),
        ).fetchone()
        if undo_row is None:
            raise HTTPException(404, detail={"code": "undo_token_not_found", "message": "Undo token was not found."})
        if undo_row["consumed_at"] is not None:
            raise HTTPException(
                409,
                detail={"code": "undo_already_consumed", "message": "Undo token was already consumed."},
            )
        cur_setup = connection.execute(
            "SELECT postprocess_setup_digest FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if (
            int(current["revision"]) != int(undo_row["created_revision"])
            or cur_setup is None
            or str(cur_setup["postprocess_setup_digest"]) != str(undo_row["created_setup_digest"])
        ):
            raise HTTPException(
                409,
                detail={
                    "code": "undo_superseded",
                    "message": "Component or post-process setup was modified after this change; reload before undoing.",
                },
            )
        now = utc_now()
        updated = connection.execute(
            "UPDATE design_component_generic_cfd_postprocess_undo SET consumed_at = ? "
            "WHERE undo_token = ? AND component_id = ? AND consumed_at IS NULL",
            (now, undo_token, component_id),
        )
        if updated.rowcount != 1:
            raise HTTPException(
                409,
                detail={"code": "undo_already_consumed", "message": "Undo token was already consumed."},
            )

        previous_raw = undo_row["previous_row_json"]
        if previous_raw is None:
            connection.execute(
                "DELETE FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
                (component_id,),
            )
        else:
            prev = json.loads(previous_raw)
            connection.execute(
                "INSERT INTO design_component_generic_cfd_postprocess_setups "
                "(component_id, settings_json, postprocess_setup_digest, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(component_id) DO UPDATE SET settings_json = excluded.settings_json, "
                "postprocess_setup_digest = excluded.postprocess_setup_digest, "
                "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                (
                    component_id,
                    prev["settings_json"],
                    prev["postprocess_setup_digest"],
                    prev["updated_at"],
                    prev["updated_by"],
                ),
            )

        next_revision = int(current["revision"]) + 1
        connection.execute(
            "UPDATE design_components SET revision = ?, updated_at = ? WHERE id = ?",
            (next_revision, now, component_id),
        )
        log_event(
            connection,
            event_type="DesignComponentGenericCfdPostprocessSetupUndone",
            actor="local-user",
            target_type="DesignComponent",
            target_id=component_id,
            workspace_id=project_id,
            payload={"version_id": version_id, "undo_token": undo_token, "revision": next_revision},
        )
        restored_row = connection.execute(
            "SELECT * FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        restored = _postprocess_setup_view(
            connection, component_id, restored_row, component_revision=next_revision
        )
        connection.commit()

    return {"undone": True, "undo_token": undo_token, "revision": next_revision, "postprocess_setup": restored}


def _generic_cfd_run_fields_3d_payload(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    *,
    include_geometry: bool,
) -> dict[str, Any]:
    workspace_id, _ = _generic_run_context(project_id, version_id, component_id)
    try:
        payload = case_runs.read_generic_flow_run_fields_3d(
            workspace_id, component_id, run_id, include_geometry=include_geometry
        )
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error

    _, current = _generic_run_context(project_id, version_id, component_id)
    stale_reasons = _run_stale_reasons(payload, current)
    current_pp = current.get("postprocess_setup_digest")
    if current_pp is not None and current_pp != payload.get("postprocess_setup_digest"):
        stale_reasons.append("postprocess_setup_changed")
    return {
        **payload,
        "stale": bool(stale_reasons),
        "stale_reasons": stale_reasons,
    }


def get_generic_cfd_run_fields_3d_availability(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
) -> dict[str, Any]:
    """Validate 3D field geometry and return availability and staleness without including geometry."""
    return _generic_cfd_run_fields_3d_payload(
        project_id, version_id, component_id, run_id, include_geometry=False
    )


@router.get("/{component_id}/generic-cfd-runs/{run_id}/fields-3d")
def get_component_generic_cfd_run_fields_3d(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
) -> dict[str, Any]:
    """Return bounded 3D surface fields and full provenance for a generic CFD run (spec 509)."""
    return _generic_cfd_run_fields_3d_payload(
        project_id, version_id, component_id, run_id, include_geometry=True
    )


def perform_repostprocess_component_generic_cfd_run(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    body: GenericCfdPostprocessRerunRequest | None = None,
    *,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Re-sample 3D surfaces on a finished steady generic CFD run without re-running the solver."""
    with open_sqlite_connection() as connection:
        _active_version(connection, project_id, version_id, version_id)
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        post_row = connection.execute(
            "SELECT settings_json FROM design_component_generic_cfd_postprocess_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()

    try:
        record = case_runs.read_generic_flow_run(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error

    patches = record.get("patches")
    if not isinstance(patches, dict):
        raise HTTPException(
            409,
            detail={
                "code": "cfd_postprocess_invalid_patches",
                "message": "Run record has malformed patches for 3D post-process re-sampling.",
            },
        )
    if body is not None and body.settings is not None:
        raw_values, raw_sources = body.settings.values, body.settings.sources
    elif post_row is not None:
        saved = json.loads(post_row["settings_json"])
        raw_values, raw_sources = _explicit_values_and_sources(saved)
    else:
        raw_values, raw_sources = {}, {}

    try:
        admission = admit_generic_flow_postprocess_settings(
            raw_values, raw_sources, reserved_patch_names=patches.values()
        )
    except GenericFlowSettingError as error:
        raise _setting_refusal(422, error) from error

    try:
        updated = case_runs.repostprocess_generic_flow_run(workspace_id, component_id, run_id, admission)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error

    with open_sqlite_connection() as connection:
        log_event(
            connection,
            event_type="DesignComponentGenericCfdRunRepostprocessed",
            actor=actor,
            target_type="DesignComponent",
            target_id=component_id,
            workspace_id=project_id,
            payload={
                "component_id": component_id,
                "version_id": version_id,
                "run_id": run_id,
                "postprocess_setup_digest": admission.postprocess_setup_digest,
            },
        )
        connection.commit()

    _, current = _generic_run_context(project_id, version_id, component_id)
    return _with_run_staleness(updated, current)


@router.post("/{component_id}/generic-cfd-runs/{run_id}/postprocess")
def repostprocess_component_generic_cfd_run(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    body: GenericCfdPostprocessRerunRequest | None = None,
) -> dict[str, Any]:
    """Re-sample 3D surfaces on a finished steady generic CFD run without re-running the solver."""
    return perform_repostprocess_component_generic_cfd_run(
        project_id, version_id, component_id, run_id, body, actor="local-user"
    )


# --- Spec 504: Light exposure along CFD particle paths -------------------------------------------------------------


class LightHistorySetupSet(BaseModel):
    model_config = {"extra": "forbid"}
    flow_run_id: str
    tracks: SourcedValues = Field(default_factory=SourcedValues)
    light: SourcedValues = Field(default_factory=SourcedValues)
    exposure: SourcedValues = Field(default_factory=SourcedValues)
    limits: SourcedValues = Field(default_factory=SourcedValues)
    expected_revision: int
    expected_active_version_id: str


class LightThresholdRerunRequest(BaseModel):
    model_config = {"extra": "forbid"}
    dark_threshold_w_m2: Any = None
    source: str = "user"


def _light_setting_refusal(status: int, error: light_settings.LightSettingError | MeshLimitError) -> HTTPException:
    return HTTPException(
        status,
        detail={"code": error.code, "field": error.field, "message": str(error), "detail": error.detail},
    )


def _light_setup_digest(
    flow_run_id: str,
    tracks_digest: str,
    light_digest: str | None,
    exposure_digest: str | None,
    limits_values: dict[str, Any],
) -> str:
    payload = json.dumps(
        {
            "algorithm": light_settings.ALGORITHM,
            "flow_run_id": flow_run_id,
            "tracks_digest": tracks_digest,
            "light_digest": light_digest,
            "exposure_digest": exposure_digest,
            "limits": limits_values,
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    import hashlib

    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def light_history_schema(readings: Any | None) -> dict[str, Any]:
    """Editable fields, read-only ray/tracker settings, Spec 470 omissions, and host ceilings for Spec 504."""
    fields = {
        name: {
            "group": spec.group,
            "unit": spec.unit,
            "domain": spec.domain,
            "default": spec.default,
            "required": spec.default is None,
        }
        for name, spec in light_settings.EDITABLE_FIELDS.items()
    }
    limits = {
        name: {
            "default": field.default,
            "minimum": field.minimum,
            "maximum": field.maximum,
            "unit": field.unit,
            "integer": field.integer,
        }
        for name, field in LIMIT_FIELDS.items()
    }
    ceilings = host_ceilings(readings) if readings is not None else None
    return {
        "algorithm": light_settings.ALGORITHM,
        "fields": fields,
        "read_only_settings": dict(light_settings.READ_ONLY_SETTINGS),
        "not_included": list(light_settings.NOT_INCLUDED),
        "turbulence_note": light_settings.TURBULENCE_NOTE,
        "sources": sorted(LIMIT_SOURCES),
        "max_field_rays": light_settings.MAX_FIELD_RAYS,
        "limits": limits,
        "host_ceilings": ceilings,
    }


@router.get("/{component_id}/light-history-schema")
def get_component_light_history_schema(project_id: str, version_id: str, component_id: str) -> dict[str, Any]:
    """Return Spec 504 light history editable settings, read-only settings, omissions, and host ceilings."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
    try:
        readings = read_host(get_settings().data_root)
    except (MeshLimitError, OSError) as error:
        schema = light_history_schema(None)
        schema["host_ceilings"] = {"unavailable": str(error)}
        return schema
    return light_history_schema(readings)


def _verify_flow_run_for_light(
    workspace_id: str,
    component_id: str,
    flow_run_id: str,
    *,
    current_candidate_digest: str,
    current_mesh_setup_digest: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, str], dict[str, Any]]:
    try:
        flow_run = case_runs.read_generic_flow_run(workspace_id, component_id, flow_run_id)
    except case_runs.CaseRunError as exc:
        raise HTTPException(
            409,
            detail={"code": "flow_run_missing", "message": "Referenced Spec 491 flow run was not found."},
        ) from exc

    mesh_run_id = str(flow_run.get("mesh_run_id") or "")
    try:
        mesh_run = case_runs.read_mesh_run(workspace_id, component_id, mesh_run_id)
    except case_runs.CaseRunError as exc:
        raise HTTPException(
            409,
            detail={"code": "mesh_run_missing", "message": "Mesh run referenced by the flow run was not found."},
        ) from exc

    if (
        flow_run.get("candidate_digest") != current_candidate_digest
        or flow_run.get("mesh_setup_digest") != current_mesh_setup_digest
    ):
        raise HTTPException(
            409,
            detail={
                "code": "flow_run_stale",
                "message": "Referenced flow run is stale against the current geometry or mesh setup.",
            },
        )
    raw_mesh_info = mesh_run.get("mesh")
    mesh_info: dict[str, Any] = raw_mesh_info if isinstance(raw_mesh_info, dict) else {}
    if (
        mesh_run.get("state") != "finished"
        or mesh_info.get("status") != "meshed"
        or mesh_run.get("candidate_digest") != current_candidate_digest
        or mesh_run.get("setup_digest") != current_mesh_setup_digest
    ):
        raise HTTPException(
            409,
            detail={
                "code": "mesh_run_stale",
                "message": "Mesh run referenced by the flow run is stale or not meshed.",
            },
        )

    mesh_setup = mesh_run.get("setup")
    if not isinstance(mesh_setup, dict) or not isinstance(mesh_setup.get("mapping"), dict):
        raise HTTPException(
            409,
            detail={"code": "mesh_setup_file_missing", "message": "Mesh run setup.json is missing or unreadable."},
        )
    try:
        patches = resolve_patch_names(mesh_setup)
    except ValueError as exc:
        raise HTTPException(409, detail={"code": "mesh_setup_invalid", "message": str(exc)}) from exc

    flow_case_dir = case_runs._run_dir(workspace_id, component_id, flow_run_id) / "case"
    try:
        _, velocity_rec = read_source_velocity(flow_run, flow_case_dir, mesh_run)
    except VelocityError as exc:
        raise HTTPException(409, detail={"code": exc.code, "message": str(exc)}) from exc

    return flow_run, mesh_run, mesh_setup, patches, velocity_rec


def _light_setup_staleness(
    connection,
    workspace_id: str,
    component_id: str,
    *,
    flow_run_id: str,
    mesh_run_id: str,
    saved_candidate_digest: str,
    saved_mesh_setup_digest: str,
    saved_flow_setup_digest: str,
    saved_velocity: dict[str, Any],
) -> list[str]:
    reasons: list[str] = []
    current_candidate_digest, geom_err = _current_candidate_digest(connection, workspace_id, component_id)
    if current_candidate_digest is None:
        reasons.append("geometry_missing" if geom_err == "geometry_missing" else "geometry_unreadable")
    elif current_candidate_digest != saved_candidate_digest:
        reasons.append("geometry_changed")

    mesh_row = connection.execute(
        "SELECT setup_digest FROM design_component_mesh_setups WHERE component_id = ?",
        (component_id,),
    ).fetchone()
    if mesh_row is None:
        reasons.append("mesh_setup_missing")
    elif mesh_row["setup_digest"] != saved_mesh_setup_digest:
        reasons.append("mesh_setup_changed")

    flow_setup_row = connection.execute(
        "SELECT setup_digest FROM design_component_generic_cfd_setups WHERE component_id = ?",
        (component_id,),
    ).fetchone()
    if flow_setup_row is None:
        reasons.append("flow_setup_missing")
    elif flow_setup_row["setup_digest"] != saved_flow_setup_digest:
        reasons.append("flow_setup_changed")

    try:
        loaded_mesh_run: dict[str, Any] | None = case_runs.read_mesh_run(workspace_id, component_id, mesh_run_id)
    except case_runs.CaseRunError:
        reasons.append("mesh_run_missing")
        loaded_mesh_run = None
    if loaded_mesh_run is not None:
        raw_m_info = loaded_mesh_run.get("mesh")
        m_info: dict[str, Any] = raw_m_info if isinstance(raw_m_info, dict) else {}
        if loaded_mesh_run.get("state") != "finished" or m_info.get("status") != "meshed":
            reasons.append("mesh_run_not_meshed")
        elif (
            (current_candidate_digest is not None and loaded_mesh_run.get("candidate_digest") != current_candidate_digest)
            or loaded_mesh_run.get("setup_digest") != saved_mesh_setup_digest
        ):
            reasons.append("mesh_run_stale")

    try:
        flow_run = case_runs.read_generic_flow_run(workspace_id, component_id, flow_run_id)
    except case_runs.CaseRunError:
        reasons.append("flow_run_missing")
    else:
        if flow_run.get("setup_digest") != saved_flow_setup_digest:
            reasons.append("flow_run_stale")
        if loaded_mesh_run is not None:
            flow_case_dir = case_runs._run_dir(workspace_id, component_id, flow_run_id) / "case"
            try:
                _, vel = read_source_velocity(flow_run, flow_case_dir, loaded_mesh_run)
                if vel.get("sha256") != saved_velocity.get("sha256"):
                    reasons.append("velocity_changed")
            except VelocityError as exc:
                reasons.append(f"velocity_invalid:{exc.code}")

    return reasons


def _light_setup_view(
    connection,
    workspace_id: str,
    component_id: str,
    row,
    *,
    component_revision: int | None = None,
) -> dict[str, Any]:
    velocity = json.loads(row["velocity_json"])
    reasons = _light_setup_staleness(
        connection,
        workspace_id,
        component_id,
        flow_run_id=row["flow_run_id"],
        mesh_run_id=row["mesh_run_id"],
        saved_candidate_digest=row["candidate_digest"],
        saved_mesh_setup_digest=row["mesh_setup_digest"],
        saved_flow_setup_digest=row["flow_setup_digest"],
        saved_velocity=velocity,
    )
    active_undo = None
    if component_revision is not None:
        active_undo = connection.execute(
            "SELECT undo_token FROM design_component_light_undo "
            "WHERE component_id = ? AND created_revision = ? AND created_setup_digest = ? AND consumed_at IS NULL "
            "ORDER BY rowid DESC LIMIT 1",
            (component_id, int(component_revision), row["setup_digest"]),
        ).fetchone()
    settings = json.loads(row["settings_json"])
    patches: dict[str, str] = {}
    try:
        mesh_run = case_runs.read_mesh_run(workspace_id, component_id, row["mesh_run_id"])
        if isinstance(mesh_run.get("setup"), dict):
            patches = resolve_patch_names(mesh_run["setup"])
    except (case_runs.CaseRunError, ValueError):
        pass
    return {
        "component_id": row["component_id"],
        "flow_run_id": row["flow_run_id"],
        "mesh_run_id": row["mesh_run_id"],
        "patches": patches,
        "settings": settings,
        "setup_digest": row["setup_digest"],
        "tracks_digest": row["tracks_digest"],
        "light_digest": row["light_digest"],
        "exposure_digest": row["exposure_digest"],
        "candidate_digest": row["candidate_digest"],
        "mesh_setup_digest": row["mesh_setup_digest"],
        "flow_setup_digest": row["flow_setup_digest"],
        "velocity": velocity,
        "updated_at": row["updated_at"],
        "source": _template_source(row["updated_by"]),
        "active_undo_token": str(active_undo["undo_token"]) if active_undo is not None else None,
        "stale": bool(reasons),
        "stale_reasons": reasons,
    }


@router.get("/{component_id}/light-history-setup")
def get_component_light_history_setup(project_id: str, version_id: str, component_id: str) -> dict[str, Any] | None:
    """Return the saved Spec 504 light history setup, marked stale when geometry, mesh, or flow changes."""
    with open_sqlite_connection() as connection:
        comp = _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        row = connection.execute(
            "SELECT * FROM design_component_light_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if row is None:
            return None
        return _light_setup_view(connection, workspace_id, component_id, row, component_revision=int(comp["revision"]))


def _admit_light_groups(
    payload: LightHistorySetupSet,
    patches: dict[str, str],
    readings: Any,
) -> tuple[
    light_settings.LightAdmission,
    light_settings.LightAdmission | None,
    light_settings.LightAdmission | None,
    Any,
]:
    t_vals, t_srcs = _explicit_values_and_sources(payload.tracks.model_dump())
    tracks_adm = light_settings.admit_track_settings(t_vals, t_srcs)

    l_vals, l_srcs = _explicit_values_and_sources(payload.light.model_dump())
    light_adm = light_settings.admit_light_settings(l_vals, l_srcs, patches) if (l_vals or l_srcs) else None

    e_vals, e_srcs = _explicit_values_and_sources(payload.exposure.model_dump())
    exposure_adm = light_settings.admit_exposure_settings(e_vals, e_srcs) if (e_vals or e_srcs) else None

    lim_vals, lim_srcs = _explicit_values_and_sources(payload.limits.model_dump())
    limits_adm = admit_mesh_limits(lim_vals, lim_srcs, readings)
    return tracks_adm, light_adm, exposure_adm, limits_adm


def record_light_history_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    payload: LightHistorySetupSet,
    *,
    actor: str,
    create_undo: bool = False,
) -> dict[str, Any]:
    """Validate and save a Spec 504 light history setup bound to a checked single-phase Spec 491 flow run."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        current_candidate_digest, geom_err = _current_candidate_digest(connection, workspace_id, component_id)
        if current_candidate_digest is None:
            raise HTTPException(409, detail={"code": "source_unverified", "message": geom_err})
        mesh_setup_row = connection.execute(
            "SELECT setup_digest, candidate_digest FROM design_component_mesh_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if mesh_setup_row is None:
            raise HTTPException(409, detail={"code": "mesh_setup_missing", "message": "No saved mesh setup."})
        if mesh_setup_row["candidate_digest"] != current_candidate_digest:
            raise HTTPException(409, detail={"code": "mesh_setup_stale", "message": "Saved mesh setup is stale."})
        mesh_setup_digest = str(mesh_setup_row["setup_digest"])

    flow_run, mesh_run, _mesh_setup, patches, velocity_rec = _verify_flow_run_for_light(
        workspace_id,
        component_id,
        payload.flow_run_id,
        current_candidate_digest=current_candidate_digest,
        current_mesh_setup_digest=mesh_setup_digest,
    )
    flow_setup_digest = str(flow_run["setup_digest"])
    mesh_run_id = str(mesh_run["run_id"])

    try:
        readings = read_host(get_settings().data_root)
    except (MeshLimitError, OSError) as error:
        raise HTTPException(409, detail={"code": "HOST_READING_UNAVAILABLE", "message": str(error)}) from error

    try:
        tracks_adm, light_adm, exposure_adm, limits_adm = _admit_light_groups(payload, patches, readings)
    except (light_settings.LightSettingError, MeshLimitError) as error:
        raise _light_setting_refusal(422, error) from error

    settings_obj = {
        "tracks": {"values": tracks_adm.values, "sources": tracks_adm.sources},
        "light": {"values": light_adm.values, "sources": light_adm.sources} if light_adm is not None else None,
        "exposure": (
            {"values": exposure_adm.values, "sources": exposure_adm.sources} if exposure_adm is not None else None
        ),
        "limits": {"values": dict(limits_adm.values), "sources": dict(limits_adm.sources)},
    }
    settings_json = json.dumps(settings_obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    velocity_json = json.dumps(velocity_rec, sort_keys=True, separators=(",", ":"), allow_nan=False)
    light_digest = light_adm.digest if light_adm is not None else None
    exposure_digest = exposure_adm.digest if exposure_adm is not None else None
    setup_digest = _light_setup_digest(
        payload.flow_run_id, tracks_adm.digest, light_digest, exposure_digest, dict(limits_adm.values)
    )

    undo_token: str | None = None
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _active_version(connection, project_id, version_id, payload.expected_active_version_id)
        current = _component(connection, project_id, version_id, component_id)
        if current["revision"] != payload.expected_revision:
            raise HTTPException(
                409,
                detail={"code": "revision_changed", "message": "Component changed; reload before saving."},
            )
        rechecked_candidate, _ = _current_candidate_digest(connection, workspace_id, component_id)
        if rechecked_candidate != current_candidate_digest:
            raise HTTPException(409, detail={"code": "source_mismatch", "message": "Attached geometry changed."})
        rechecked_mesh = connection.execute(
            "SELECT setup_digest FROM design_component_mesh_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if rechecked_mesh is None or rechecked_mesh["setup_digest"] != mesh_setup_digest:
            raise HTTPException(409, detail={"code": "mesh_setup_stale", "message": "Mesh setup changed."})

        now = utc_now()
        if create_undo:
            existing = connection.execute(
                "SELECT * FROM design_component_light_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
            previous_row_json = (
                json.dumps(dict(existing), sort_keys=True, separators=(",", ":"), allow_nan=False)
                if existing is not None
                else None
            )
            undo_token = uuid4().hex
            connection.execute(
                "INSERT INTO design_component_light_undo "
                "(undo_token, component_id, previous_row_json, created_revision, created_setup_digest, "
                "created_at, consumed_at) VALUES (?, ?, ?, ?, ?, ?, NULL)",
                (
                    undo_token,
                    component_id,
                    previous_row_json,
                    payload.expected_revision + 1,
                    setup_digest,
                    now,
                ),
            )

        connection.execute(
            "INSERT INTO design_component_light_setups "
            "(component_id, flow_run_id, mesh_run_id, settings_json, setup_digest, tracks_digest, light_digest, "
            "exposure_digest, candidate_digest, mesh_setup_digest, flow_setup_digest, velocity_json, "
            "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(component_id) DO UPDATE SET flow_run_id = excluded.flow_run_id, "
            "mesh_run_id = excluded.mesh_run_id, settings_json = excluded.settings_json, "
            "setup_digest = excluded.setup_digest, tracks_digest = excluded.tracks_digest, "
            "light_digest = excluded.light_digest, exposure_digest = excluded.exposure_digest, "
            "candidate_digest = excluded.candidate_digest, mesh_setup_digest = excluded.mesh_setup_digest, "
            "flow_setup_digest = excluded.flow_setup_digest, velocity_json = excluded.velocity_json, "
            "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
            (
                component_id,
                payload.flow_run_id,
                mesh_run_id,
                settings_json,
                setup_digest,
                tracks_adm.digest,
                light_digest,
                exposure_digest,
                current_candidate_digest,
                mesh_setup_digest,
                flow_setup_digest,
                velocity_json,
                now,
                actor,
            ),
        )
        connection.execute(
            "UPDATE design_components SET revision = revision + 1, updated_at = ? WHERE id = ?",
            (now, component_id),
        )
        event_payload: dict[str, Any] = {
            "version_id": version_id,
            "flow_run_id": payload.flow_run_id,
            "mesh_run_id": mesh_run_id,
            "setup_digest": setup_digest,
            "tracks_digest": tracks_adm.digest,
            "light_digest": light_digest,
            "exposure_digest": exposure_digest,
            "revision": payload.expected_revision + 1,
        }
        if undo_token is not None:
            event_payload["undo_token"] = undo_token
        log_event(
            connection,
            event_type="DesignComponentLightHistorySetupSet",
            actor=actor,
            target_type="DesignComponent",
            target_id=component_id,
            workspace_id=project_id,
            payload=event_payload,
        )
        row = connection.execute(
            "SELECT * FROM design_component_light_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        view = _light_setup_view(
            connection, workspace_id, component_id, row, component_revision=payload.expected_revision + 1
        )
        connection.commit()

    view["revision"] = payload.expected_revision + 1
    if undo_token is not None:
        view["undo_token"] = undo_token
    return view


@router.put("/{component_id}/light-history-setup")
def set_component_light_history_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    payload: LightHistorySetupSet,
) -> dict[str, Any]:
    """Save the Spec 504 particle-track, light, and exposure setup."""
    return record_light_history_setup(
        project_id, version_id, component_id, payload, actor="local-user", create_undo=False
    )


@router.post("/{component_id}/light-history-setup/undo/{undo_token}")
def undo_component_light_history_setup(
    project_id: str,
    version_id: str,
    component_id: str,
    undo_token: str,
) -> dict[str, Any]:
    """Atomically restore the previous Spec 504 light history setup (or remove it if none existed)."""
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _active_version(connection, project_id, version_id, version_id)
        current = _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        undo_row = connection.execute(
            "SELECT * FROM design_component_light_undo WHERE undo_token = ? AND component_id = ?",
            (undo_token, component_id),
        ).fetchone()
        if undo_row is None:
            raise HTTPException(404, detail={"code": "undo_token_not_found", "message": "Undo token was not found."})
        if undo_row["consumed_at"] is not None:
            raise HTTPException(
                409,
                detail={"code": "undo_already_consumed", "message": "Undo token was already consumed."},
            )
        cur_setup = connection.execute(
            "SELECT setup_digest FROM design_component_light_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if (
            int(current["revision"]) != int(undo_row["created_revision"])
            or cur_setup is None
            or str(cur_setup["setup_digest"]) != str(undo_row["created_setup_digest"])
        ):
            raise HTTPException(
                409,
                detail={
                    "code": "undo_superseded",
                    "message": "Component or light history setup was modified after this change; reload before undoing.",
                },
            )
        now = utc_now()
        updated = connection.execute(
            "UPDATE design_component_light_undo SET consumed_at = ? "
            "WHERE undo_token = ? AND component_id = ? AND consumed_at IS NULL",
            (now, undo_token, component_id),
        )
        if updated.rowcount != 1:
            raise HTTPException(
                409,
                detail={"code": "undo_already_consumed", "message": "Undo token was already consumed."},
            )

        previous_raw = undo_row["previous_row_json"]
        if previous_raw is None:
            connection.execute("DELETE FROM design_component_light_setups WHERE component_id = ?", (component_id,))
        else:
            prev = json.loads(previous_raw)
            connection.execute(
                "INSERT INTO design_component_light_setups "
                "(component_id, flow_run_id, mesh_run_id, settings_json, setup_digest, tracks_digest, light_digest, "
                "exposure_digest, candidate_digest, mesh_setup_digest, flow_setup_digest, velocity_json, "
                "updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(component_id) DO UPDATE SET flow_run_id = excluded.flow_run_id, "
                "mesh_run_id = excluded.mesh_run_id, settings_json = excluded.settings_json, "
                "setup_digest = excluded.setup_digest, tracks_digest = excluded.tracks_digest, "
                "light_digest = excluded.light_digest, exposure_digest = excluded.exposure_digest, "
                "candidate_digest = excluded.candidate_digest, mesh_setup_digest = excluded.mesh_setup_digest, "
                "flow_setup_digest = excluded.flow_setup_digest, velocity_json = excluded.velocity_json, "
                "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
                (
                    component_id,
                    prev["flow_run_id"],
                    prev["mesh_run_id"],
                    prev["settings_json"],
                    prev["setup_digest"],
                    prev["tracks_digest"],
                    prev["light_digest"],
                    prev["exposure_digest"],
                    prev["candidate_digest"],
                    prev["mesh_setup_digest"],
                    prev["flow_setup_digest"],
                    prev["velocity_json"],
                    prev["updated_at"],
                    prev["updated_by"],
                ),
            )

        next_revision = int(current["revision"]) + 1
        connection.execute(
            "UPDATE design_components SET revision = ?, updated_at = ? WHERE id = ?",
            (next_revision, now, component_id),
        )
        log_event(
            connection,
            event_type="DesignComponentLightHistorySetupUndone",
            actor="local-user",
            target_type="DesignComponent",
            target_id=component_id,
            workspace_id=project_id,
            payload={"version_id": version_id, "undo_token": undo_token, "revision": next_revision},
        )
        restored_row = connection.execute(
            "SELECT * FROM design_component_light_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        restored = (
            _light_setup_view(connection, workspace_id, component_id, restored_row, component_revision=next_revision)
            if restored_row is not None
            else None
        )
        connection.commit()

    return {"undone": True, "undo_token": undo_token, "revision": next_revision, "setup": restored}


@router.post("/{component_id}/light-history-runs", status_code=202)
def start_component_light_history_run(project_id: str, version_id: str, component_id: str) -> dict[str, Any]:
    """Start a background Spec 504 particle-track, collimated-light, and exposure run from the saved setup."""
    with open_sqlite_connection() as connection:
        _active_version(connection, project_id, version_id, version_id)
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        row = connection.execute(
            "SELECT * FROM design_component_light_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(
                409,
                detail={"code": "light_history_setup_missing", "message": "No saved light history setup."},
            )
        velocity = json.loads(row["velocity_json"])
        reasons = _light_setup_staleness(
            connection,
            workspace_id,
            component_id,
            flow_run_id=row["flow_run_id"],
            mesh_run_id=row["mesh_run_id"],
            saved_candidate_digest=row["candidate_digest"],
            saved_mesh_setup_digest=row["mesh_setup_digest"],
            saved_flow_setup_digest=row["flow_setup_digest"],
            saved_velocity=velocity,
        )
        if reasons:
            raise HTTPException(
                409,
                detail={
                    "code": "light_history_setup_stale",
                    "stale_reasons": reasons,
                    "message": "Saved light history setup is stale against the current geometry, mesh, or flow.",
                },
            )
        saved_flow_run_id = str(row["flow_run_id"])
        saved_mesh_run_id = str(row["mesh_run_id"])
        saved_candidate_digest = str(row["candidate_digest"])
        saved_mesh_setup_digest = str(row["mesh_setup_digest"])
        saved_flow_setup_digest = str(row["flow_setup_digest"])
        saved_setup_digest = str(row["setup_digest"])
        saved_settings = json.loads(row["settings_json"])
        saved_updated_by = str(row["updated_by"])

    flow_run, mesh_run, mesh_setup, patches, velocity_rec = _verify_flow_run_for_light(
        workspace_id,
        component_id,
        saved_flow_run_id,
        current_candidate_digest=saved_candidate_digest,
        current_mesh_setup_digest=saved_mesh_setup_digest,
    )
    try:
        readings = read_host(get_settings().data_root)
    except (MeshLimitError, OSError) as error:
        raise HTTPException(409, detail={"code": "HOST_READING_UNAVAILABLE", "message": str(error)}) from error

    payload = LightHistorySetupSet(
        flow_run_id=saved_flow_run_id,
        tracks=SourcedValues(**(saved_settings.get("tracks") or {})),
        light=SourcedValues(**(saved_settings.get("light") or {})),
        exposure=SourcedValues(**(saved_settings.get("exposure") or {})),
        limits=SourcedValues(**(saved_settings.get("limits") or {})),
        expected_revision=0,
        expected_active_version_id=version_id,
    )
    try:
        tracks_adm, light_adm, exposure_adm, limits_adm = _admit_light_groups(payload, patches, readings)
    except (light_settings.LightSettingError, MeshLimitError) as error:
        raise _light_setting_refusal(422, error) from error

    def _pre_execute_check() -> str | None:
        with open_sqlite_connection(read_only=True) as check_conn:
            ver_row = check_conn.execute(
                "SELECT active FROM design_project_versions WHERE project_id = ? AND id = ?",
                (project_id, version_id),
            ).fetchone()
            if ver_row is None or int(ver_row["active"]) != 1:
                return "version_inactive_before_start"
            cur_candidate, _ = _current_candidate_digest(check_conn, workspace_id, component_id)
            if cur_candidate != saved_candidate_digest:
                return "geometry_changed_before_start"
            cur_mesh = check_conn.execute(
                "SELECT setup_digest FROM design_component_mesh_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
            if cur_mesh is None or str(cur_mesh["setup_digest"]) != saved_mesh_setup_digest:
                return "mesh_setup_changed_before_start"
            cur_flow = check_conn.execute(
                "SELECT setup_digest FROM design_component_generic_cfd_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
            if cur_flow is None or str(cur_flow["setup_digest"]) != saved_flow_setup_digest:
                return "flow_setup_changed_before_start"
            cur_light = check_conn.execute(
                "SELECT setup_digest, flow_run_id FROM design_component_light_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
            if (
                cur_light is None
                or str(cur_light["setup_digest"]) != saved_setup_digest
                or str(cur_light["flow_run_id"]) != saved_flow_run_id
            ):
                return "light_setup_changed_before_start"
        return None

    try:
        return case_runs.start_light_history_run(
            workspace_id,
            component_id,
            flow_run_id=saved_flow_run_id,
            flow_run_record=flow_run,
            mesh_run_id=saved_mesh_run_id,
            mesh_run_record=mesh_run,
            mesh_setup=mesh_setup,
            candidate_digest=saved_candidate_digest,
            mesh_setup_digest=saved_mesh_setup_digest,
            flow_setup_digest=saved_flow_setup_digest,
            setup_digest=saved_setup_digest,
            tracks_admission=tracks_adm,
            light_admission=light_adm,
            exposure_admission=exposure_adm,
            limits=limits_adm,
            velocity=velocity_rec,
            source=_template_source(saved_updated_by),
            pre_execute_check=_pre_execute_check,
        )
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


def _light_run_context(project_id: str, version_id: str, component_id: str) -> tuple[str, dict[str, Any]]:
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        candidate_digest, geom_err = _current_candidate_digest(connection, workspace_id, component_id)
        mesh_row = connection.execute(
            "SELECT setup_digest FROM design_component_mesh_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        flow_row = connection.execute(
            "SELECT setup_digest FROM design_component_generic_cfd_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
        light_row = connection.execute(
            "SELECT flow_run_id, mesh_run_id, tracks_digest, light_digest, exposure_digest, setup_digest "
            "FROM design_component_light_setups WHERE component_id = ?",
            (component_id,),
        ).fetchone()
    return workspace_id, {
        "candidate_digest": candidate_digest,
        "geometry_error": geom_err,
        "mesh_setup_digest": mesh_row["setup_digest"] if mesh_row else None,
        "flow_setup_digest": flow_row["setup_digest"] if flow_row else None,
        "light_setup": dict(light_row) if light_row else None,
    }


def _with_light_run_staleness(record: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    upstream: list[str] = []
    if current["candidate_digest"] != record.get("candidate_digest"):
        upstream.append(
            "geometry_changed"
            if current["candidate_digest"]
            else ("geometry_missing" if current["geometry_error"] == "geometry_missing" else "geometry_unreadable")
        )
    if current["mesh_setup_digest"] != record.get("mesh_setup_digest"):
        upstream.append("mesh_setup_changed" if current["mesh_setup_digest"] else "mesh_setup_missing")
    if current["flow_setup_digest"] != record.get("flow_setup_digest"):
        upstream.append("flow_setup_changed" if current["flow_setup_digest"] else "flow_setup_missing")
    if record.get("algorithm") != light_settings.ALGORITHM:
        upstream.append("algorithm_changed")

    tracks_reasons = list(upstream)
    light_reasons = list(upstream)
    exposure_reasons = list(upstream)

    saved = current.get("light_setup")
    if saved is None:
        for lst in (tracks_reasons, light_reasons, exposure_reasons):
            lst.append("setup_missing")
    else:
        if saved.get("flow_run_id") != record.get("flow_run_id"):
            for lst in (tracks_reasons, light_reasons, exposure_reasons):
                lst.append("flow_run_changed")
        if saved.get("mesh_run_id") != record.get("mesh_run_id"):
            for lst in (tracks_reasons, light_reasons, exposure_reasons):
                lst.append("mesh_run_changed")
        if saved.get("tracks_digest") != record.get("tracks_digest"):
            for lst in (tracks_reasons, light_reasons, exposure_reasons):
                lst.append("tracks_setup_changed")
        if saved.get("light_digest") != record.get("light_digest"):
            for lst in (light_reasons, exposure_reasons):
                lst.append("light_setup_changed")
        if saved.get("exposure_digest") != record.get("exposure_digest"):
            exposure_reasons.append("exposure_setup_changed")

    all_reasons = list(dict.fromkeys([*tracks_reasons, *light_reasons, *exposure_reasons]))
    return {
        **record,
        "stage_stale": {
            "tracks": bool(tracks_reasons),
            "light": bool(light_reasons),
            "exposure": bool(exposure_reasons),
        },
        "stage_stale_reasons": {
            "tracks": tracks_reasons,
            "light": light_reasons,
            "exposure": exposure_reasons,
        },
        "stale": bool(all_reasons),
        "stale_reasons": all_reasons,
    }


@router.get("/{component_id}/light-history-runs")
def list_component_light_history_runs(project_id: str, version_id: str, component_id: str) -> list[dict[str, Any]]:
    workspace_id, current = _light_run_context(project_id, version_id, component_id)
    return [
        _with_light_run_staleness(record, current)
        for record in case_runs.list_light_history_runs(workspace_id, component_id)
    ]


@router.get("/{component_id}/light-history-runs/{run_id}")
def get_component_light_history_run(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    include_field: bool = False,
) -> dict[str, Any]:
    workspace_id, current = _light_run_context(project_id, version_id, component_id)
    try:
        record = case_runs.read_light_history_run(
            workspace_id, component_id, run_id, include_results=True, include_field=include_field
        )
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error
    return _with_light_run_staleness(record, current)


def perform_light_history_threshold_rerun(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    payload: LightThresholdRerunRequest | None = None,
    *,
    actor: str = "local-user",
    create_undo: bool = False,
) -> dict[str, Any]:
    """Recompute only exposure & dark spells for a new threshold, keeping tracks and G intact."""
    with open_sqlite_connection() as connection:
        _active_version(connection, project_id, version_id, version_id)
    workspace_id, current = _light_run_context(project_id, version_id, component_id)
    try:
        parent = case_runs.read_light_history_run(workspace_id, component_id, run_id, include_results=False)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error

    parent_stale = _with_light_run_staleness(parent, current)
    if parent_stale["stage_stale"]["tracks"] or parent_stale["stage_stale"]["light"]:
        reasons = list(
            dict.fromkeys([
                *parent_stale["stage_stale_reasons"]["tracks"],
                *parent_stale["stage_stale_reasons"]["light"],
            ])
        )
        raise HTTPException(
            409,
            detail={
                "code": "light_run_stale",
                "stale_reasons": reasons,
                "message": "Source run tracks or light are stale against current geometry, mesh, flow, or setup.",
            },
        )

    req = payload or LightThresholdRerunRequest()
    if req.dark_threshold_w_m2 is not None:
        exp_values: dict[str, Any] = {"dark_threshold_w_m2": req.dark_threshold_w_m2}
        exp_sources: dict[str, str] = {"dark_threshold_w_m2": req.source}
    else:
        with open_sqlite_connection() as connection:
            row = connection.execute(
                "SELECT settings_json FROM design_component_light_setups WHERE component_id = ?",
                (component_id,),
            ).fetchone()
        saved_exp = (json.loads(row["settings_json"]).get("exposure") or {}) if row is not None else {}
        exp_values, exp_sources = _explicit_values_and_sources(saved_exp)
        if not exp_values:
            raise HTTPException(
                409,
                detail={
                    "code": "exposure_not_configured",
                    "message": "Provide dark_threshold_w_m2 or save an exposure threshold first.",
                },
            )

    try:
        exposure_adm = light_settings.admit_exposure_settings(exp_values, exp_sources)
    except light_settings.LightSettingError as error:
        raise _light_setting_refusal(422, error) from error

    parent_limits = ((parent.get("settings") or {}).get("limits") or {}).get("values") or {}
    new_setup_digest = _light_setup_digest(
        str(parent["flow_run_id"]),
        str(parent["tracks_digest"]),
        parent.get("light_digest"),
        exposure_adm.digest,
        dict(parent_limits),
    )
    try:
        rerun = case_runs.rerun_light_history_threshold(
            workspace_id,
            component_id,
            run_id,
            exposure_adm,
            setup_digest=new_setup_digest,
            source=_template_source(actor),
        )
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error

    undo_token: str | None = None
    if req.dark_threshold_w_m2 is not None:
        now = utc_now()
        try:
            with open_sqlite_connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                _active_version(connection, project_id, version_id, version_id)
                comp = _component(connection, project_id, version_id, component_id)
                existing = connection.execute(
                    "SELECT * FROM design_component_light_setups WHERE component_id = ?",
                    (component_id,),
                ).fetchone()
                if (
                    existing is None
                    or str(existing["flow_run_id"]) != str(parent["flow_run_id"])
                    or str(existing["tracks_digest"]) != str(parent["tracks_digest"])
                    or existing["light_digest"] != parent.get("light_digest")
                ):
                    raise HTTPException(
                        409,
                        detail={
                            "code": "light_run_stale",
                            "message": "Saved light history setup changed before threshold rerun could commit.",
                        },
                    )
                saved_settings = json.loads(existing["settings_json"])
                saved_settings["exposure"] = {
                    "values": dict(exposure_adm.values),
                    "sources": dict(exposure_adm.sources),
                }
                saved_limits = (saved_settings.get("limits") or {}).get("values") or {}
                updated_digest = _light_setup_digest(
                    str(existing["flow_run_id"]),
                    str(existing["tracks_digest"]),
                    existing["light_digest"],
                    exposure_adm.digest,
                    dict(saved_limits),
                )
                next_revision = int(comp["revision"]) + 1
                if create_undo:
                    undo_token = uuid4().hex
                    connection.execute(
                        "INSERT INTO design_component_light_undo "
                        "(undo_token, component_id, previous_row_json, created_revision, created_setup_digest, "
                        "created_at, consumed_at) VALUES (?, ?, ?, ?, ?, ?, NULL)",
                        (
                            undo_token,
                            component_id,
                            json.dumps(dict(existing), sort_keys=True, separators=(",", ":"), allow_nan=False),
                            next_revision,
                            updated_digest,
                            now,
                        ),
                    )
                connection.execute(
                    "UPDATE design_component_light_setups SET settings_json = ?, setup_digest = ?, "
                    "exposure_digest = ?, updated_at = ?, updated_by = ? WHERE component_id = ?",
                    (
                        json.dumps(saved_settings, sort_keys=True, separators=(",", ":"), allow_nan=False),
                        updated_digest,
                        exposure_adm.digest,
                        now,
                        actor,
                        component_id,
                    ),
                )
                connection.execute(
                    "UPDATE design_components SET revision = ?, updated_at = ? WHERE id = ?",
                    (next_revision, now, component_id),
                )
                event_payload: dict[str, Any] = {
                    "version_id": version_id,
                    "flow_run_id": str(existing["flow_run_id"]),
                    "mesh_run_id": str(existing["mesh_run_id"]),
                    "setup_digest": updated_digest,
                    "tracks_digest": str(existing["tracks_digest"]),
                    "light_digest": existing["light_digest"],
                    "exposure_digest": exposure_adm.digest,
                    "revision": next_revision,
                    "threshold_rerun_of": run_id,
                }
                if undo_token is not None:
                    event_payload["undo_token"] = undo_token
                log_event(
                    connection,
                    event_type="DesignComponentLightHistorySetupSet",
                    actor=actor,
                    target_type="DesignComponent",
                    target_id=component_id,
                    workspace_id=project_id,
                    payload=event_payload,
                )
                connection.commit()
        except Exception:
            case_runs.discard_run_dir(workspace_id, component_id, rerun["run_id"])
            raise
        _, current = _light_run_context(project_id, version_id, component_id)

    result = _with_light_run_staleness(rerun, current)
    if undo_token is not None:
        result["undo_token"] = undo_token
    return result


@router.post("/{component_id}/light-history-runs/{run_id}/threshold-rerun", status_code=201)
def rerun_component_light_history_threshold(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    payload: LightThresholdRerunRequest | None = None,
) -> dict[str, Any]:
    """Recompute only exposure & dark spells for a new threshold, keeping tracks and G intact."""
    return perform_light_history_threshold_rerun(
        project_id, version_id, component_id, run_id, payload, actor="local-user"
    )


def _owned_light_run_scope(project_id: str, version_id: str, component_id: str, run_id: str) -> str:
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
    try:
        case_runs.read_light_history_run(workspace_id, component_id, run_id, include_results=False)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error
    return workspace_id


@router.get("/{component_id}/light-history-runs/{run_id}/events")
def get_component_light_history_run_events(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
    cursor: int = 0,
) -> dict[str, Any]:
    workspace_id = _owned_light_run_scope(project_id, version_id, component_id, run_id)
    try:
        return case_runs.read_events(workspace_id, component_id, run_id, cursor)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


@router.post("/{component_id}/light-history-runs/{run_id}/stop")
def stop_component_light_history_run(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
) -> dict[str, Any]:
    workspace_id = _owned_light_run_scope(project_id, version_id, component_id, run_id)
    try:
        return case_runs.request_stop(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error
