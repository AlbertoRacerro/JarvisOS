"""Hermes ``jarvis_materials_read`` and ``jarvis_materials_act`` tools (spec 500)."""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.database import open_sqlite_connection
from app.modules.agents.hermes.refusals import note_refusal
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.materials.models import (
    CANONICAL_PROPERTIES,
    MISSING_DATA_LABEL,
    MaterialCreateRequest,
    MaterialPropertyWrite,
    MaterialUpdateRequest,
)
from app.modules.materials.service import (
    create_material,
    ensure_workspace_exists,
    find_material_by_id_or_name,
    list_materials,
    resolve_materials_workspace_id,
    update_material,
)

_READ_ALLOWED_KEYS = frozenset({"op", "material_id", "name", "include_missing"})
_ACT_ALLOWED_KEYS = frozenset(
    {"op", "material_id", "name", "family", "notes", "properties", "remove_property_keys"}
)
_ACT_OPS = frozenset({"create_material", "upsert_properties", "remove_properties"})


def _missing_canonical_keys(card_properties: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "key": item.key,
            "category": item.category,
            "label": item.label,
            "default_unit": item.default_unit,
            "status": MISSING_DATA_LABEL,
        }
        for item in CANONICAL_PROPERTIES
        if item.key not in card_properties
    ]


def dispatch_materials_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Read workspace material cards and inspect missing canonical properties."""
    args = dict(call.arguments or {})
    if not set(args) <= _READ_ALLOWED_KEYS:
        return None, "invalid_arguments"
    op = args.get("op", "list")
    if op not in {"list", "get", "missing"}:
        return None, "invalid_arguments"
    try:
        with open_sqlite_connection() as connection:
            target_ws = resolve_materials_workspace_id(connection, workspace_id)
            ensure_workspace_exists(connection, target_ws)
            response = list_materials(connection, target_ws)
            if op == "list":
                payload = response.model_dump(mode="json")
                if args.get("include_missing"):
                    payload["missing_by_material"] = {
                        card.material_id: _missing_canonical_keys(card.properties)
                        for card in response.materials
                    }
                return payload, error
            identifier = args.get("material_id") or args.get("name")
            if op == "get":
                if not isinstance(identifier, str) or not identifier.strip():
                    return None, "invalid_arguments"
                card = find_material_by_id_or_name(response.materials, identifier)
                if card is None:
                    return None, "material_not_found"
                return {
                    "material": card.model_dump(mode="json"),
                    "missing_properties": _missing_canonical_keys(card.properties),
                    "missing_label": MISSING_DATA_LABEL,
                }, error
            # op == "missing"
            if isinstance(identifier, str) and identifier.strip():
                card = find_material_by_id_or_name(response.materials, identifier)
                if card is None:
                    return None, "material_not_found"
                return {
                    "material_id": card.material_id,
                    "name": card.name,
                    "missing_properties": _missing_canonical_keys(card.properties),
                    "missing_label": MISSING_DATA_LABEL,
                }, error
            return {
                "missing_label": MISSING_DATA_LABEL,
                "materials": [
                    {
                        "material_id": card.material_id,
                        "name": card.name,
                        "missing_properties": _missing_canonical_keys(card.properties),
                    }
                    for card in response.materials
                ],
            }, error
    except (HTTPException, ValueError, sqlite3.Error, OSError):
        return None, "materials_unavailable"


def _parse_property_writes(raw_props: Any) -> tuple[list[MaterialPropertyWrite] | None, str | None]:
    if not isinstance(raw_props, list):
        return None, "invalid_arguments"
    parsed: list[MaterialPropertyWrite] = []
    for item in raw_props:
        if not isinstance(item, dict):
            return None, "invalid_arguments"
        prop = MaterialPropertyWrite.model_validate(item)
        if not prop.source.strip():
            return None, "missing_source"
        parsed.append(prop)
    return parsed, None


def dispatch_materials_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Create or update material cards with cited sources and single-step undo."""
    args = dict(call.arguments or {})
    if not set(args) <= _ACT_ALLOWED_KEYS:
        return None, "invalid_arguments"
    op = args.get("op")
    if not isinstance(op, str) or op not in _ACT_OPS:
        return None, "invalid_arguments"
    try:
        with open_sqlite_connection() as connection:
            target_ws = resolve_materials_workspace_id(connection, workspace_id)
            ensure_workspace_exists(connection, target_ws)

            if op == "create_material":
                raw_props = args.get("properties", [])
                props, prop_err = _parse_property_writes(raw_props)
                if prop_err is not None or props is None:
                    return None, prop_err or "invalid_arguments"
                req = MaterialCreateRequest.model_validate(
                    {
                        "material_id": args.get("material_id"),
                        "name": args.get("name", ""),
                        "family": args.get("family", "other"),
                        "notes": args.get("notes", ""),
                        "properties": [p.model_dump(mode="python") for p in props],
                    }
                )
                card, undo_token = create_material(connection, target_ws, req, written_by="assistant")
                return {
                    "material": card.model_dump(mode="json"),
                    "undo_token": undo_token,
                    "provenance_badge": card.provenance_badge,
                }, error

            identifier = args.get("material_id") or args.get("name")
            if not isinstance(identifier, str) or not identifier.strip():
                return None, "invalid_arguments"
            response = list_materials(connection, target_ws)
            existing = find_material_by_id_or_name(response.materials, identifier)
            if existing is None:
                return None, "material_not_found"

            if op == "upsert_properties":
                props, prop_err = _parse_property_writes(args.get("properties"))
                if prop_err is not None or props is None or not props:
                    return None, prop_err or "invalid_arguments"
                raw_notes = args.get("notes")
                if raw_notes is not None and not isinstance(raw_notes, str):
                    return None, "invalid_arguments"
                req_update = MaterialUpdateRequest(
                    notes=raw_notes,
                    upsert_properties=props,
                )
            else:  # remove_properties
                raw_remove_keys = args.get("remove_property_keys")
                if not isinstance(raw_remove_keys, list) or not raw_remove_keys or not all(
                    isinstance(k, str) and k.strip() for k in raw_remove_keys
                ):
                    return None, "invalid_arguments"
                remove_keys = [str(k) for k in raw_remove_keys]
                req_update = MaterialUpdateRequest(remove_property_keys=remove_keys)

            card, undo_token = update_material(
                connection,
                target_ws,
                existing.material_id,
                req_update,
                written_by="assistant",
            )
            return {
                "material": card.model_dump(mode="json"),
                "undo_token": undo_token,
                "provenance_badge": card.provenance_badge,
            }, error
    except (ValidationError, ValueError) as exc:
        note_refusal(call.call_id, exc)
        return None, "invalid_arguments"
    except HTTPException as exc:
        note_refusal(call.call_id, exc)
        if exc.status_code == 409:
            return None, "material_already_exists"
        if exc.status_code == 404:
            return None, "material_not_found"
        return None, "materials_unavailable"
    except (sqlite3.Error, OSError):
        return None, "materials_unavailable"
