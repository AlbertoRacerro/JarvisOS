"""Routes of the static FEM section (spec 503). The source of a setting or override is always ``user`` here."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict

from app.core.database import open_sqlite_connection
from app.modules.bluecad.freecad_fem import service
from app.modules.bluecad.freecad_fem.execution import FemExecutionError

router = APIRouter(prefix="/workspaces/{workspace_id}/bluecad/freecad-fem", tags=["bluecad-freecad-fem"])
HTTP_SOURCE = "user"


class SetupPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_sha256: str
    values: dict[str, Any]


class UndoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_sha256: str
    undo_token: str


class ProposalRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: str


class PartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_sha256: str
    object_name: str | None = None
    parameter_overrides: list[dict[str, Any]] | None = None


def _require_workspace(workspace_id: str) -> None:
    with open_sqlite_connection() as connection:
        if connection.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone() is None:
            raise HTTPException(status_code=404, detail={"error": "Workspace not found."})


def _http(exc: FemExecutionError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message, **exc.detail})


@router.get("/status")
def status_endpoint(workspace_id: str) -> dict[str, Any]:
    _require_workspace(workspace_id)
    return service.status(workspace_id)


@router.get("/settings-contract")
def contract_endpoint(workspace_id: str) -> dict[str, Any]:
    _require_workspace(workspace_id)
    return service.contract()


@router.get("/setup")
def get_setup_endpoint(workspace_id: str, file_sha256: str = Query(min_length=64, max_length=64)) -> dict[str, Any]:
    _require_workspace(workspace_id)
    try:
        return service.get_setup(workspace_id, file_sha256)
    except FemExecutionError as exc:
        raise _http(exc) from exc


@router.put("/setup")
def put_setup_endpoint(workspace_id: str, body: SetupPut) -> dict[str, Any]:
    _require_workspace(workspace_id)
    try:
        return service.put_setup(workspace_id, body.file_sha256, body.values, HTTP_SOURCE)
    except FemExecutionError as exc:
        raise _http(exc) from exc


@router.post("/setup/inspect")
def inspect_endpoint(workspace_id: str, body: PartRequest) -> dict[str, Any]:
    _require_workspace(workspace_id)
    try:
        return service.inspect_part(workspace_id, body.file_sha256, body.object_name, body.parameter_overrides, HTTP_SOURCE)
    except FemExecutionError as exc:
        raise _http(exc) from exc


@router.post("/runs", status_code=201)
def start_run_endpoint(workspace_id: str, body: PartRequest) -> dict[str, Any]:
    _require_workspace(workspace_id)
    try:
        return service.start_run(workspace_id, body.file_sha256, body.object_name, body.parameter_overrides, HTTP_SOURCE)
    except FemExecutionError as exc:
        raise _http(exc) from exc


@router.get("/runs")
def list_runs_endpoint(workspace_id: str, limit: int = Query(default=50, ge=1, le=200)) -> list[dict[str, Any]]:
    _require_workspace(workspace_id)
    return service.list_runs(workspace_id, limit)


@router.get("/runs/{run_id}")
def get_run_endpoint(workspace_id: str, run_id: str) -> dict[str, Any]:
    _require_workspace(workspace_id)
    try:
        return service.get_run(workspace_id, run_id)
    except FemExecutionError as exc:
        raise _http(exc) from exc


@router.get("/runs/{run_id}/analysis.FCStd")
def download_run_analysis_endpoint(workspace_id: str, run_id: str) -> FileResponse:
    _require_workspace(workspace_id)
    try:
        path = service.get_run_analysis_file(workspace_id, run_id)
    except FemExecutionError as exc:
        raise _http(exc) from exc
    return FileResponse(path, media_type="application/octet-stream", filename=f"{run_id}-analysis.FCStd")


@router.get("/files")
def files_endpoint(workspace_id: str) -> list[dict[str, Any]]:
    _require_workspace(workspace_id)
    return service.list_files(workspace_id)


@router.get("/setup/inspection")
def cached_inspect_endpoint(workspace_id: str, file_sha256: str = Query(min_length=64, max_length=64)) -> dict[str, Any] | None:
    _require_workspace(workspace_id)
    try:
        return service.cached_inspect(workspace_id, file_sha256)
    except FemExecutionError as exc:
        raise _http(exc) from exc


@router.post("/setup/undo")
def undo_setup_endpoint(workspace_id: str, body: UndoRequest) -> dict[str, Any]:
    _require_workspace(workspace_id)
    try:
        return service.undo_setup(workspace_id, body.file_sha256, body.undo_token)
    except FemExecutionError as exc:
        raise _http(exc) from exc


@router.get("/run-proposal")
def get_proposal_endpoint(workspace_id: str) -> dict[str, Any] | None:
    _require_workspace(workspace_id)
    return service.get_proposal(workspace_id)


@router.post("/run-proposal/confirm", status_code=201)
def confirm_proposal_endpoint(workspace_id: str, body: ProposalRef) -> dict[str, Any]:
    _require_workspace(workspace_id)
    try:
        return service.confirm_proposal(workspace_id, body.proposal_id)
    except FemExecutionError as exc:
        raise _http(exc) from exc


@router.post("/run-proposal/dismiss")
def dismiss_proposal_endpoint(workspace_id: str, body: ProposalRef) -> dict[str, bool]:
    _require_workspace(workspace_id)
    try:
        service.dismiss_proposal(workspace_id, body.proposal_id)
    except FemExecutionError as exc:
        raise _http(exc) from exc
    return {"dismissed": True}
