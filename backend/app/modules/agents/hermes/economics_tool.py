"""Hermes ``jarvis_economics_read`` and ``jarvis_economics_act`` tools (spec 483)."""
from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.database import open_sqlite_connection
from app.modules.agents.hermes.refusals import note_refusal, unknown_fields
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.economics.models import (
    CapexItem,
    EconomicsAssumptions,
    EconomicsModelInput,
    OpexItem,
    ProductionDrivers,
)
from app.modules.economics.service import (
    ensure_workspace_exists,
    evaluate_economics,
    get_workspace_economics_response,
    list_workspace_design_components,
    load_workspace_economics_state,
    resolve_economics_workspace_id,
    resolve_workspace_component_volumes,
    save_assistant_workspace_economics,
)
from app.modules.workspaces.version_diff import diff_design_versions

_ACT_OPS = frozenset({
    "evaluate",
    "set_assumptions",
    "upsert_capex_item",
    "remove_capex_item",
    "upsert_opex_item",
    "remove_opex_item",
    "replace_model",
    "set_production_drivers",
})
_ACT_ALLOWED_KEYS = frozenset({"op", "assumptions", "capex_item", "opex_item", "item", "item_id", "model", "production_drivers"})


def _over(items: Sequence[CapexItem | OpexItem], given: dict[str, Any]) -> dict[str, Any]:
    """What was given, over the item already there: a new price does not wipe its quotation or its notes."""
    known = next((item for item in items if item.id == given.get("id")), None)
    return {**(known.model_dump(mode="json") if known else {}), **given}


def dispatch_economics_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Read the active Design version's economics model, evaluation, and components."""
    args = dict(call.arguments or {})
    if not set(args) <= {"include_components", "op", "base_version_id", "target_version_id"}:
        return None, "invalid_arguments"
    op = args.get("op", "get")
    if op not in {"get", "compare_versions"}:
        return None, "invalid_arguments"
    include_components = args.get("include_components", True)
    if not isinstance(include_components, bool):
        return None, "invalid_arguments"
    try:
        with open_sqlite_connection(read_only=True) as connection:
            if op == "compare_versions":
                base_id, target_id = args.get("base_version_id"), args.get("target_version_id")
                if not isinstance(base_id, str) or not base_id.strip() or not isinstance(target_id, str) or not target_id.strip():
                    return None, "invalid_arguments"
                row = connection.execute("SELECT project_id FROM design_project_versions WHERE data_workspace_id = ?",
                                         (workspace_id,)).fetchone()
                project_id = str(row["project_id"]) if row else workspace_id
                diff = diff_design_versions(connection, project_id, base_id, target_id)
                return {
                    "project_id": project_id,
                    "economics": diff.economics.model_dump(mode="json") if diff.economics is not None else None,
                }, error
            target_ws = resolve_economics_workspace_id(connection, workspace_id)
            response = get_workspace_economics_response(connection, target_ws)
            payload = response.model_dump(mode="json")
            if include_components:
                payload["design_components"] = list_workspace_design_components(connection, target_ws)
            return payload, error
    except (HTTPException, ValueError, sqlite3.Error, OSError):
        return None, "economics_unavailable"


def dispatch_economics_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Evaluate or update the active Design version's economics model with single-step undo."""
    args = dict(call.arguments or {})
    if not set(args) <= _ACT_ALLOWED_KEYS:
        return None, "invalid_arguments"
    op = args.get("op")
    if not isinstance(op, str) or op not in _ACT_OPS:
        return None, "invalid_arguments"

    try:
        with open_sqlite_connection() as connection:
            target_ws = resolve_economics_workspace_id(connection, workspace_id)
            ensure_workspace_exists(connection, target_ws)
            current_model, _updated_at, _written_by, _undo_token = load_workspace_economics_state(target_ws)

            if op == "evaluate":
                raw_model = args.get("model")
                raw_assumptions = args.get("assumptions")
                if raw_model is not None:
                    if not isinstance(raw_model, dict):
                        return None, "invalid_arguments"
                    eval_model = EconomicsModelInput.model_validate(raw_model)
                elif raw_assumptions is not None:
                    if not isinstance(raw_assumptions, dict):
                        return None, "invalid_arguments"
                    merged = {**current_model.assumptions.model_dump(mode="json"), **raw_assumptions}
                    eval_model = current_model.model_copy(
                        update={"assumptions": EconomicsAssumptions.model_validate(merged)}
                    )
                else:
                    eval_model = current_model
                components = list_workspace_design_components(connection, target_ws)
                evaluation = evaluate_economics(eval_model, design_components=components,
                    component_volumes_mm3=resolve_workspace_component_volumes(connection, target_ws))
                return {
                    "workspace_id": target_ws,
                    "dry_run": True,
                    "evaluation": evaluation.model_dump(mode="json"),
                }, error

            if op == "set_assumptions":
                raw_assumptions = args.get("assumptions")
                if not isinstance(raw_assumptions, dict):
                    return None, "invalid_arguments"
                merged = {**current_model.assumptions.model_dump(mode="json"), **raw_assumptions}
                next_model = current_model.model_copy(
                    update={"assumptions": EconomicsAssumptions.model_validate(merged)}
                )
            elif op == "set_production_drivers":
                raw_drivers = args.get("production_drivers")
                if not isinstance(raw_drivers, dict):
                    return None, "invalid_arguments"
                merged = {**current_model.production_drivers.model_dump(mode="json"), **raw_drivers}
                next_model = current_model.model_copy(update={"production_drivers": ProductionDrivers.model_validate(merged)})
            elif op == "upsert_capex_item":
                raw_item = args.get("capex_item", args.get("item"))
                if not isinstance(raw_item, dict):
                    note_refusal(call.call_id, "upsert_capex_item needs capex_item")
                    return None, "invalid_arguments"
                if unknown := unknown_fields(raw_item, CapexItem.model_fields, "a capex item"):
                    note_refusal(call.call_id, unknown)
                    return None, "invalid_arguments"
                capex_item = CapexItem.model_validate(_over(current_model.capex_items, raw_item))
                items = list(current_model.capex_items)
                for idx, existing in enumerate(items):
                    if existing.id == capex_item.id:
                        items[idx] = capex_item
                        break
                else:
                    items.append(capex_item)
                next_model = current_model.model_copy(update={"capex_items": items})
            elif op == "remove_capex_item":
                item_id = args.get("item_id")
                if not isinstance(item_id, str) or not item_id.strip():
                    return None, "invalid_arguments"
                items = [item for item in current_model.capex_items if item.id != item_id]
                if len(items) == len(current_model.capex_items):
                    return None, "not_found"
                next_model = current_model.model_copy(update={"capex_items": items})
            elif op == "upsert_opex_item":
                raw_item = args.get("opex_item", args.get("item"))
                if not isinstance(raw_item, dict):
                    note_refusal(call.call_id, "upsert_opex_item needs opex_item")
                    return None, "invalid_arguments"
                if unknown := unknown_fields(raw_item, OpexItem.model_fields, "an opex item"):
                    note_refusal(call.call_id, unknown)
                    return None, "invalid_arguments"
                opex_item = OpexItem.model_validate(_over(current_model.opex_items, raw_item))
                items_opex = list(current_model.opex_items)
                for idx, existing_opex in enumerate(items_opex):
                    if existing_opex.id == opex_item.id:
                        items_opex[idx] = opex_item
                        break
                else:
                    items_opex.append(opex_item)
                next_model = current_model.model_copy(update={"opex_items": items_opex})
            elif op == "remove_opex_item":
                item_id = args.get("item_id")
                if not isinstance(item_id, str) or not item_id.strip():
                    return None, "invalid_arguments"
                items_opex = [item for item in current_model.opex_items if item.id != item_id]
                if len(items_opex) == len(current_model.opex_items):
                    return None, "not_found"
                next_model = current_model.model_copy(update={"opex_items": items_opex})
            else:  # replace_model
                raw_model = args.get("model")
                if not isinstance(raw_model, dict):
                    return None, "invalid_arguments"
                next_model = EconomicsModelInput.model_validate(raw_model)

            response = save_assistant_workspace_economics(connection, target_ws, next_model)
            return {
                "workspace_id": response.workspace_id,
                "written_by": response.written_by,
                "undo_token": response.undo_token,
                "model": response.model.model_dump(mode="json"),
                "evaluation": response.evaluation.model_dump(mode="json"),
            }, error
    except ValidationError as exc:
        note_refusal(call.call_id, exc)
        return None, "invalid_arguments"
    except (HTTPException, ValueError, sqlite3.Error, OSError):
        return None, "economics_unavailable"
