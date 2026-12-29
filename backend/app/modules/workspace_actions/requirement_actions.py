"""Set or change a requirement on a calculated result from the chat: at once, shown in the drawer, with Undo.

The numbers, the units and the verdicts are the Design requirements service's own; this file only reads the words of the
call, finds the one result they name, and keeps what Undo needs."""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import ValidationError

from app.core.database import open_sqlite_connection
from app.modules.modeling.project_knowledge_owner import (
    ProjectKnowledgeOwnerError,
    save_result_requirement_in_transaction,
)
from app.modules.workspace_actions.models import ChangeLine, SetRequirementAction
from app.modules.workspace_actions.records_actions import _plain_number, _RefusalError
from app.modules.workspaces import design_requirements as service
from app.modules.workspaces.kpi_preferences import DesignProjectNotFoundError, resolve_design_project_id

OPERATORS: dict[str, Literal["<=", ">="]] = {"<=": "<=", "<": "<=", "max": "<=", "at most": "<=", "al massimo": "<=",
             ">=": ">=", ">": ">=", "min": ">=", "at least": ">=", "almeno": ">="}
HOW = ('write it as {"op": "set_requirement", "number": "P-101 pressure drop", "operator": "<=", "limit": 20, "unit": "kPa", '
       '"margin_percent": 10}')
PRIOR = ("statement", "rationale", "criterion_output_name", "criterion_operator", "criterion_expected_value",
         "criterion_expected_unit", "margin_percent", "origin_json")


def _number(value: float | str, name: str) -> float:
    if isinstance(value, str):
        try:
            return float(_plain_number(value.strip()))
        except (_RefusalError, ValueError) as exc:
            raise _RefusalError(f"invalid_{name}", f"{name} must be one plain number, dot for the decimals: {HOW}.") from exc
    return float(value)


def prepare(workspace_id: str, action: SetRequirementAction) -> dict[str, Any]:
    """Everything the write needs, or a refusal that says how to write the call."""
    operator = OPERATORS.get(action.operator.strip().casefold())
    if operator is None:
        raise _RefusalError("invalid_operator", f'operator must be "<=" (at most) or ">=" (at least): {HOW}.')
    limit, margin = _number(action.limit, "limit"), _number(action.margin_percent, "margin_percent")
    if not 0 <= margin <= 90:
        raise _RefusalError("invalid_margin", f"margin_percent is a percentage from 0 to 90: {HOW}.")
    with open_sqlite_connection(read_only=True) as connection:
        try:
            project_id = resolve_design_project_id(connection, workspace_id)
        except DesignProjectNotFoundError as exc:
            raise _RefusalError("no_design_project", "Requirements are set in a Design project, and this workspace has none.") from exc
        version = service.active_version(connection, project_id)
        if version is None:
            raise _RefusalError("no_active_version", "This Design project has no active version to read results from.")
        numbers, _ = service.collect_numbers(connection, project_id, version)
    try:
        number = service.find_number(numbers, action.number)
        payload = service.RequirementWrite(key=number.key, operator=operator, limit=limit, unit=action.unit.strip(),
                                           margin_percent=margin, reason=(action.reason or "").strip())
    except LookupError as exc:
        raise _RefusalError("number_not_found", str(exc)) from exc
    except ValidationError as exc:
        raise _RefusalError("invalid_requirement", f"A field is out of range: {HOW}.") from exc
    try:
        service.check_target(number, payload)
    except HTTPException as exc:
        detail: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
        raise _RefusalError(str(detail.get("code", "invalid_requirement")), str(detail.get("message", exc.detail))) from exc
    return {"project_id": project_id, "number": number, "payload": payload}


def _words(operator: str, limit: str, unit: str, margin: float) -> str:
    return f"{'at most' if operator == '<=' else 'at least'} {float(limit):g} {unit}, margin {margin:g}%"


def write(connection: sqlite3.Connection, prepared: dict[str, Any]) -> tuple[dict[str, Any], ChangeLine]:
    project_id, number, payload = prepared["project_id"], prepared["number"], prepared["payload"]
    label = f"Requirement: {number.where} · {number.label}"
    existing = service.same_key(connection, project_id, number.key)
    if existing is None:
        row = service.create_in_transaction(connection, project_id, number, payload)
        undo = {"kind": "requirement_created", "id": row["id"], "project_id": project_id, "expected_updated_at": row["updated_at"]}
        before = None
    else:
        row = service.change_in_transaction(connection, project_id, existing, number, payload)
        undo = {"kind": "requirement_changed", "id": row["id"], "project_id": project_id, "expected_updated_at": row["updated_at"],
                "prior_updated_at": existing["updated_at"], "prior": {name: existing[name] for name in PRIOR}}
        before = _words(existing["criterion_operator"], existing["criterion_expected_value"], existing["criterion_expected_unit"],
                        float(existing["margin_percent"] or 0))
    return undo, ChangeLine(label=label, before=before, after=_words(payload.operator, repr(payload.limit), payload.unit, payload.margin_percent))


def undo(connection: sqlite3.Connection, op: dict[str, Any]) -> None:
    current = connection.execute("SELECT updated_at FROM requirements WHERE id = ? AND workspace_id = ?", (op["id"], op["project_id"])).fetchone()
    if current is None or current["updated_at"] != op["expected_updated_at"]:
        raise ProjectKnowledgeOwnerError("owner_stale", "This requirement was changed after this action: change it again from Requisiti.")
    if op["kind"] == "requirement_created":
        save_result_requirement_in_transaction(connection, op["project_id"], op["id"], {"status": "retired"}, "RequirementRetired")
        return
    # Back to the time it had, so the change before this one can be taken back too.
    save_result_requirement_in_transaction(connection, op["project_id"], op["id"], dict(op["prior"]), "RequirementUpdated",
                                           restore_updated_at=op["prior_updated_at"])
