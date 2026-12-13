"""Hermes ``jarvis_economics_read`` and ``jarvis_economics_act`` tools (spec 483)."""
from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.database import open_sqlite_connection
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.economics.models import (
    CapexItem,
    EconomicsAssumptions,
    EconomicsModelInput,
    OpexItem,
)
from app.modules.economics.service import (
    ensure_workspace_exists,
    evaluate_economics,
    get_workspace_economics_response,
    list_workspace_design_components,
    load_workspace_economics_state,
    resolve_economics_workspace_id,
    save_assistant_workspace_economics,
)

_ACT_OPS = frozenset({
    "evaluate",
    "set_assumptions",
    "upsert_capex_item",
    "remove_capex_item",
    "upsert_opex_item",
    "remove_opex_item",
    "replace_model",
})
_ACT_ALLOWED_KEYS = frozenset({"op", "assumptions", "item", "item_id", "model"})


def dispatch_economics_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Read the active Design version's economics model, evaluation, and components."""
    args = dict(call.arguments or {})
    if not set(args) <= {"include_components"}:
        return None, "invalid_arguments"
    include_components = args.get("include_components", True)
    if not isinstance(include_components, bool):
        return None, "invalid_arguments"
    try:
        with open_sqlite_connection(read_only=True) as connection:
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
                evaluation = evaluate_economics(eval_model, design_components=components)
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
            elif op == "upsert_capex_item":
                raw_item = args.get("item")
                if not isinstance(raw_item, dict):
                    return None, "invalid_arguments"
                capex_item = CapexItem.model_validate(raw_item)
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
                raw_item = args.get("item")
                if not isinstance(raw_item, dict):
                    return None, "invalid_arguments"
                opex_item = OpexItem.model_validate(raw_item)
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
    except ValidationError:
        return None, "invalid_arguments"
    except (HTTPException, ValueError, sqlite3.Error, OSError):
        return None, "economics_unavailable"
