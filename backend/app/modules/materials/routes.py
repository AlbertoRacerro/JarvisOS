"""Workspace-scoped Materials Library REST routes (spec 500)."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.core.database import open_sqlite_connection
from app.modules.materials.models import (
    MaterialCard,
    MaterialCreateRequest,
    MaterialUpdateRequest,
    WorkspaceMaterialsResponse,
)
from app.modules.materials.service import (
    create_material,
    delete_material,
    get_material,
    list_materials,
    seed_default_materials,
    undo_materials_edit,
    update_material,
)

router = APIRouter(prefix="/workspaces/{workspace_id}/materials", tags=["materials"])


@router.get("", response_model=WorkspaceMaterialsResponse)
def get_workspace_materials(workspace_id: str) -> WorkspaceMaterialsResponse:
    """List all material cards in the workspace, auto-seeding defaults on first read."""
    try:
        with open_sqlite_connection() as connection:
            return list_materials(connection, workspace_id)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.get("/{material_id}", response_model=MaterialCard)
def get_workspace_material(workspace_id: str, material_id: str) -> MaterialCard:
    """Get a single material card by ID."""
    try:
        with open_sqlite_connection() as connection:
            return get_material(connection, workspace_id, material_id)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.post("", response_model=MaterialCard)
def post_workspace_material(workspace_id: str, payload: MaterialCreateRequest) -> MaterialCard:
    """Create a new material card in the workspace."""
    try:
        with open_sqlite_connection() as connection:
            card, _ = create_material(connection, workspace_id, payload, written_by="user")
            return card
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.put("/{material_id}", response_model=MaterialCard)
def put_workspace_material(
    workspace_id: str,
    material_id: str,
    payload: MaterialUpdateRequest,
) -> MaterialCard:
    """Update a material card's metadata or upsert/remove properties."""
    try:
        with open_sqlite_connection() as connection:
            card, _ = update_material(connection, workspace_id, material_id, payload, written_by="user")
            return card
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.delete("/{material_id}", response_model=WorkspaceMaterialsResponse)
def delete_workspace_material(workspace_id: str, material_id: str) -> WorkspaceMaterialsResponse:
    """Delete a material card from the workspace."""
    try:
        with open_sqlite_connection() as connection:
            return delete_material(connection, workspace_id, material_id)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.post("/undo/{undo_token}", response_model=WorkspaceMaterialsResponse)
def post_undo_workspace_materials(workspace_id: str, undo_token: str) -> WorkspaceMaterialsResponse:
    """Restore the previous materials library snapshot matching undo_token."""
    try:
        with open_sqlite_connection() as connection:
            return undo_materials_edit(connection, workspace_id, undo_token)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.post("/seed-defaults", response_model=WorkspaceMaterialsResponse)
def post_seed_workspace_materials(workspace_id: str) -> WorkspaceMaterialsResponse:
    """Ensure all default prototype materials are present without overwriting existing cards."""
    try:
        with open_sqlite_connection() as connection:
            return seed_default_materials(connection, workspace_id)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc
