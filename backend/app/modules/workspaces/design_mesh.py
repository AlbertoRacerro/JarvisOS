"""Design component CFD mesh setup (spec 478): face catalogue, settings schema and the saved setup.

The setup is one explicit region mapping of the attached native candidate plus the user-editable
mesh settings and run limits, each with its source. Saving runs the same admission checks a mesh
run runs; reading compares the saved mapping with the current attachment and reports it stale
when the candidate changed. A mesh run starts only from a saved setup that still matches the current
attachment; it runs in the shared component run store (``case_runs``), whose events and stop routes
serve it too.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.database import open_sqlite_connection
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.mesh_limits import LIMIT_FIELDS, SOURCES, MeshLimitError, host_ceilings, read_host
from app.modules.bluecad.cfd_pipe.mesh_reading import DEFAULT_BANDS
from app.modules.bluecad.cfd_pipe.mesh_setup import BAND_DOMAIN, admit_mesh_setup
from app.modules.bluecad.cfd_pipe.region_mapping import (
    RegionMapping,
    RegionMappingError,
    face_catalogue,
    native_candidate_solids,
)
from app.modules.bluecad.cfd_pipe.snappy_settings import SETTING_FIELDS, MeshSettingError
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


class MeshSetupValues(BaseModel):
    model_config = {"extra": "forbid"}
    mapping: RegionMapping
    settings: SourcedValues = Field(default_factory=SourcedValues)
    limits: SourcedValues = Field(default_factory=SourcedValues)
    bands: SourcedValues = Field(default_factory=SourcedValues)
    location: dict[str, Any] = Field(default_factory=dict)  # {"point": [x, y, z] in m, "source": ...}; empty = automatic


class MeshSetupSet(MeshSetupValues):
    expected_revision: int
    expected_active_version_id: str


def _refusal(status: int, error: RegionMappingError | MeshSettingError | MeshLimitError) -> HTTPException:
    detail: dict[str, Any]
    if isinstance(error, RegionMappingError):
        detail = {"code": error.code, "identities": error.identities, "message": str(error)}
    else:
        detail = {"code": error.code, "field": error.field, "message": str(error), "detail": error.detail}
    return HTTPException(status, detail=detail)


def _current_spec(connection, project_id: str, version_id: str, component_id: str) -> dict:
    raw, why = _attached_geometry_spec(connection, _data_workspace_id(connection, project_id, version_id), component_id)
    if raw is None:
        raise HTTPException(409, detail={"code": "source_unverified", "identities": [], "message": why})
    return raw


def _vector(point: Any) -> list[float]:
    return [round(float(value), 9) + 0.0 for value in point]


@router.get("/{component_id}/cfd-mesh/faces")
def component_mesh_faces(project_id: str, version_id: str, component_id: str) -> dict:
    """Faces of the attached native candidate's solids (an enclosure and at most one internal solid), by stable
    identity, for explicit mapping."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        raw = _current_spec(connection, project_id, version_id, component_id)
    try:
        digest, sources = native_candidate_solids(raw)
        solids = [{
            "part_id": part_id, "units": solid.units, "units_provenance": solid.units_provenance,
            "faces": [{"id": identity, "type": str(face.geom_type), "area": round(float(face.area), 9),
                       "center": _vector(face.center())} for identity, face in face_catalogue(solid).items()],
        } for part_id, solid in sources.items()]
    except RegionMappingError as error:
        raise _refusal(409, error) from error
    return {"candidate_digest": digest, "solids": solids}


@router.get("/{component_id}/cfd-mesh/schema")
def component_mesh_schema(project_id: str, version_id: str, component_id: str) -> dict:
    """Every editable mesh setting and run limit with default, unit and bounds, and the host ceilings now."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
    settings = {name: {"dictionary": field.dictionary, "default": field.default, "unit": field.unit,
                       "kind": field.kind, "domain": field.domain} for name, field in SETTING_FIELDS.items()}
    limits = {name: {"default": field.default, "minimum": field.minimum, "maximum": field.maximum,
                     "unit": field.unit, "integer": field.integer} for name, field in LIMIT_FIELDS.items()}
    try:
        ceilings = host_ceilings(read_host(get_settings().data_root))
    except (MeshLimitError, OSError) as error:
        ceilings = {"unavailable": str(error)}
    bands = {name: {"default": value, "unit": "relative error", "domain": BAND_DOMAIN}
             for name, value in DEFAULT_BANDS.items()}
    location = {"default": None, "unit": "m", "kind": "real3",
                "domain": "a point in the fluid, clear of every surface by the finest cell size; empty = automatic"}
    return {"settings": settings, "limits": limits, "bands": bands, "locationInMesh": location,
            "sources": sorted(SOURCES), "host_ceilings": ceilings}


def _setup_digest(setup: dict) -> str:
    payload = json.dumps(setup, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


def _setup_read(row, current_digest: str | None, why: str | None) -> dict:
    if current_digest is None:
        stale, reason = True, why
    elif current_digest != row["candidate_digest"]:
        stale, reason = True, "the attached geometry changed since this mapping was saved"
    else:
        stale, reason = False, None
    settings = json.loads(row["settings_json"])
    return {"mapping": json.loads(row["mapping_json"]), "settings": settings["native"],
            "bands": settings["bands"], "location": settings["location"],
            "limits": json.loads(row["limits_json"]), "candidate_digest": row["candidate_digest"],
            "setup_digest": row["setup_digest"], "updated_at": row["updated_at"],
            "source": _template_source(row["updated_by"]), "stale": stale, "stale_reason": reason}


@router.get("/{component_id}/cfd-mesh/setup")
def get_component_mesh_setup(project_id: str, version_id: str, component_id: str) -> dict | None:
    """The saved mesh setup, marked stale when the attached candidate no longer matches its mapping."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        row = connection.execute(
            "SELECT * FROM design_component_mesh_setups WHERE component_id = ?", (component_id,)).fetchone()
        if row is None:
            return None
        raw, why = _attached_geometry_spec(connection, _data_workspace_id(connection, project_id, version_id),
                                           component_id)
    current = None
    if raw is not None:
        try:
            current, _ = native_candidate_solids(raw)
        except RegionMappingError as error:
            why = f"{error.code}: {error}"
    return _setup_read(row, current, why)


def record_mesh_setup(project_id: str, version_id: str, component_id: str, payload: MeshSetupSet, *,
                      actor: str, only_if_changed: bool = False) -> dict:
    """The one typed write of a component mesh setup; refuses what the mesh run would refuse before launch."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        raw = _current_spec(connection, project_id, version_id, component_id)
    try:
        readings = read_host(get_settings().data_root)
    except (MeshLimitError, OSError) as error:
        raise HTTPException(409, detail={"code": "HOST_READING_UNAVAILABLE", "message": str(error)}) from error
    try:
        admitted = admit_mesh_setup(payload.model_dump(mode="json"), raw, readings)
    except (RegionMappingError, MeshSettingError, MeshLimitError) as error:
        raise _refusal(422, error) from error
    settings, limits, region = admitted.settings, admitted.limits, admitted.region
    mapping = payload.mapping.model_dump(mode="json")
    stored_settings = {
        "native": {"values": payload.settings.values, "sources": settings.sources,
                   "disabled_checks": list(settings.disabled_checks)},
        "bands": {"values": payload.bands.values, "sources": admitted.band_sources},
        "location": {"point": list(admitted.location_point) if admitted.location_point else None,
                     "source": admitted.location_source},
    }
    stored_limits = {"values": payload.limits.values, "sources": limits.sources, "warnings": list(limits.warnings)}
    digest = _setup_digest({"mapping": mapping, "settings": stored_settings, "limits": stored_limits})
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        _active_version(connection, project_id, version_id, payload.expected_active_version_id)
        current = _component(connection, project_id, version_id, component_id)
        if current["revision"] != payload.expected_revision:
            raise HTTPException(409, detail={"code": "revision_changed",
                                             "message": "Component changed; reload before saving the mesh setup."})
        if _current_spec(connection, project_id, version_id, component_id) != raw:
            raise HTTPException(409, detail={"code": "source_mismatch", "message":
                                             "Attached geometry changed while the mapping was checked; reload."})
        if only_if_changed:
            saved = connection.execute(
                "SELECT * FROM design_component_mesh_setups WHERE component_id = ?", (component_id,)).fetchone()
            if saved is not None and saved["setup_digest"] == digest:
                return {**_setup_read(saved, payload.mapping.candidate_digest, None),
                        "revision": payload.expected_revision}
        now = utc_now()
        connection.execute(
            "INSERT INTO design_component_mesh_setups (component_id, mapping_json, settings_json, limits_json, "
            "candidate_digest, setup_digest, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(component_id) DO UPDATE SET mapping_json = excluded.mapping_json, "
            "settings_json = excluded.settings_json, limits_json = excluded.limits_json, "
            "candidate_digest = excluded.candidate_digest, setup_digest = excluded.setup_digest, "
            "updated_at = excluded.updated_at, updated_by = excluded.updated_by",
            (component_id, *(json.dumps(item, sort_keys=True, separators=(",", ":"), allow_nan=False)
                             for item in (mapping, stored_settings, stored_limits)),
             payload.mapping.candidate_digest, digest, now, actor))
        connection.execute(
            "UPDATE design_components SET revision = revision + 1, updated_at = ? WHERE id = ?", (now, component_id))
        log_event(connection, event_type="DesignComponentMeshSetupSet", actor=actor,
                  target_type="DesignComponent", target_id=component_id, workspace_id=project_id,
                  payload={"version_id": version_id, "setup_digest": digest,
                           "candidate_digest": payload.mapping.candidate_digest,
                           "revision": payload.expected_revision + 1})
        row = connection.execute(
            "SELECT * FROM design_component_mesh_setups WHERE component_id = ?", (component_id,)).fetchone()
        connection.commit()
    result = _setup_read(row, payload.mapping.candidate_digest, None)
    result["revision"] = payload.expected_revision + 1
    # clearance_m is null without an internal body (spec 506): no containment check applies.
    result["region"] = {"fluid_volume_m3": region.fluid_volume_m3, "clearance_m": region.clearance_m,
                        "tolerance_m": region.tolerance_m, "kernel_version": region.kernel_version}
    result["effective"] = {"settings": settings.values, "limits": limits.values, "host_ceilings": limits.ceilings,
                           "bands": admitted.bands}
    return result


@router.put("/{component_id}/cfd-mesh/setup")
def set_component_mesh_setup(project_id: str, version_id: str, component_id: str, payload: MeshSetupSet) -> dict:
    """Save the explicit region mapping, mesh settings and run limits after the run's admission checks."""
    return record_mesh_setup(project_id, version_id, component_id, payload, actor="local-user")


@router.post("/{component_id}/cfd-mesh-runs", status_code=202)
def start_component_mesh_run(project_id: str, version_id: str, component_id: str) -> dict:
    """Start a background mesh run of the saved setup; refused while the setup is stale or the geometry unreadable."""
    return start_saved_mesh_run(project_id, version_id, component_id)


def start_saved_mesh_run(project_id: str, version_id: str, component_id: str, *, extra: dict | None = None,
                         then: Callable[[], None] | None = None) -> dict:
    """The one start of a mesh run from the saved setup; ``extra`` and ``then`` as in ``case_runs``."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        row = connection.execute(
            "SELECT * FROM design_component_mesh_setups WHERE component_id = ?", (component_id,)).fetchone()
        if row is None:
            raise HTTPException(409, detail={"code": "mesh_setup_missing", "message":
                                             "No saved mesh setup; map the geometry and save the setup first."})
        raw = _current_spec(connection, project_id, version_id, component_id)
    try:
        current, _ = native_candidate_solids(raw)
    except RegionMappingError as error:
        raise _refusal(409, error) from error
    if current != row["candidate_digest"]:
        raise HTTPException(409, detail={"code": "mesh_setup_stale", "message":
                                         "Attached geometry changed since the mesh setup was saved; "
                                         "update the mapping before running."})
    saved = _setup_read(row, current, None)
    setup = {key: saved[key] for key in ("mapping", "settings", "limits", "bands", "location")}
    try:
        return case_runs.start_mesh_run(workspace_id, component_id, setup, row["setup_digest"],
                                        row["candidate_digest"], raw, source=_template_source(row["updated_by"]),
                                        extra=extra, then=then)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error


def _mesh_run_context(project_id: str, version_id: str, component_id: str) -> tuple[str, dict]:
    """The data workspace and what a mesh run must match to be current: the saved setup and the attachment."""
    with open_sqlite_connection() as connection:
        _component(connection, project_id, version_id, component_id)
        workspace_id = _data_workspace_id(connection, project_id, version_id)
        row = connection.execute("SELECT setup_digest FROM design_component_mesh_setups WHERE component_id = ?",
                                 (component_id,)).fetchone()
        raw, _ = _attached_geometry_spec(connection, workspace_id, component_id)
    candidate = None
    if raw is not None:
        try:
            candidate = geometry_spec_id(raw)  # the candidate digest, without rebuilding the CAD
        except ValueError:
            candidate = None
    return workspace_id, {"setup_digest": row["setup_digest"] if row else None, "candidate_digest": candidate}


def _with_staleness(record: dict, current: dict) -> dict:
    """Mark a run stale when the saved setup or the attached geometry no longer matches what it ran on."""
    reasons = []
    if current["setup_digest"] != record.get("setup_digest"):
        reasons.append("setup_changed" if current["setup_digest"] else "setup_missing")
    if current["candidate_digest"] != record.get("candidate_digest"):
        reasons.append("geometry_changed" if current["candidate_digest"] else "geometry_unreadable")
    return {**record, "stale": bool(reasons), "stale_reasons": reasons}


def find_current_checked_mesh_run(project_id: str, version_id: str, component_id: str) -> dict | None:
    """Return the newest finished, meshed, non-stale mesh run without the UI list cap."""
    workspace_id, current = _mesh_run_context(project_id, version_id, component_id)
    for record in case_runs.list_mesh_runs(workspace_id, component_id, limit=None):
        run = _with_staleness(record, current)
        if run["state"] == "finished" and (run.get("mesh") or {}).get("status") == "meshed" and not run["stale"]:
            return run
    return None


@router.get("/{component_id}/cfd-mesh-runs")
def list_component_mesh_runs(project_id: str, version_id: str, component_id: str) -> list[dict]:
    workspace_id, current = _mesh_run_context(project_id, version_id, component_id)
    return [_with_staleness(record, current) for record in case_runs.list_mesh_runs(workspace_id, component_id)]


@router.get("/{component_id}/cfd-mesh-runs/{run_id}")
def get_component_mesh_run(project_id: str, version_id: str, component_id: str, run_id: str) -> dict:
    workspace_id, current = _mesh_run_context(project_id, version_id, component_id)
    try:
        return _with_staleness(case_runs.read_mesh_run(workspace_id, component_id, run_id), current)
    except case_runs.CaseRunError as error:
        raise HTTPException(error.status, detail={"code": error.code, "message": error.message}) from error
