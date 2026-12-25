"""Design component generic CFD flow & heat transfer setup and runs (spec 491)."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.database import open_sqlite_connection
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.bubble_regime import bubble_regime
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    GenericFlowSettingError,
    GenericFlowSettingsAdmission,
    admit_generic_flow_settings,
    generic_flow_schema,
    recorded_defaults,
    solid_wall_settings_without_body,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import MeshLimitError, read_host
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
        )
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


def _generic_run_context(project_id: str, version_id: str, component_id: str) -> tuple[str, dict[str, Any]]:
    with open_sqlite_connection() as connection:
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
    return workspace_id, {
        "candidate_digest": candidate_digest,
        "geometry_error": geom_err,
        "mesh_setup_digest": mesh_row["setup_digest"] if mesh_row else None,
        "setup_digest": setup_row["setup_digest"] if setup_row else None,
        "mesh_run_id": setup_row["mesh_run_id"] if setup_row else None,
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


@router.get("/{component_id}/generic-cfd-runs")
def list_component_generic_cfd_runs(project_id: str, version_id: str, component_id: str) -> list[dict[str, Any]]:
    workspace_id, current = _generic_run_context(project_id, version_id, component_id)
    return [
        _with_run_staleness(record, current)
        for record in case_runs.list_generic_flow_runs(workspace_id, component_id)
    ]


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


@router.post("/{component_id}/generic-cfd-runs/{run_id}/stop")
def stop_component_generic_cfd_run(
    project_id: str,
    version_id: str,
    component_id: str,
    run_id: str,
) -> dict[str, Any]:
    workspace_id = _owned_generic_run_scope(project_id, version_id, component_id, run_id)
    try:
        return case_runs.request_stop(workspace_id, component_id, run_id)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error
