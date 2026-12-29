from __future__ import annotations

import json
import sqlite3
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from app.core.database import open_sqlite_connection
from app.core.repository import row_to_model
from app.modules.events.service import log_event, utc_now
from app.modules.modeling.models import (
    AssumptionProjectUpdate,
    DecisionCreate,
    DecisionProjectUpdate,
    DesignCouplingCreate,
    DesignVariableCreate,
    DesignVariableProjectUpdate,
    ModelSpecCreate,
    ModelSpecProjectUpdate,
    RequirementCreate,
    RequirementProjectUpdate,
    RequirementRead,
)


class ProjectKnowledgeOwnerError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _row(
    connection: sqlite3.Connection,
    table: str,
    workspace_id: str,
    record_id: str,
) -> sqlite3.Row:
    row = connection.execute(
        f"SELECT * FROM {table} WHERE id = ? AND workspace_id = ?",
        (record_id, workspace_id),
    ).fetchone()
    if row is None:
        raise ProjectKnowledgeOwnerError("owner_not_found", "Canonical owner was not found in workspace.")
    return row


def _cas_update(
    connection: sqlite3.Connection,
    *,
    table: str,
    target_type: str,
    event_type: str,
    record_id: str,
    workspace_id: str,
    expected_updated_at: str,
    updates: dict[str, object],
    restore_updated_at: str | None = None,
) -> sqlite3.Row:
    row = _row(connection, table, workspace_id, record_id)
    if str(row["updated_at"]) != expected_updated_at:
        raise ProjectKnowledgeOwnerError("owner_stale", "Canonical owner changed since it was reviewed.")
    changed = {key: value for key, value in updates.items() if key in row.keys() and row[key] != value}
    if not changed and (restore_updated_at is None or str(row["updated_at"]) == restore_updated_at):
        return row
    next_updated_at = restore_updated_at if restore_updated_at is not None else utc_now()
    assignments = ", ".join(f"{key} = ?" for key in changed)
    set_clause = f"{assignments}, updated_at = ?" if assignments else "updated_at = ?"
    cursor = connection.execute(
        f"UPDATE {table} SET {set_clause} WHERE id = ? AND workspace_id = ? AND updated_at = ?",
        (*changed.values(), next_updated_at, record_id, workspace_id, expected_updated_at),
    )
    if cursor.rowcount != 1:
        raise ProjectKnowledgeOwnerError("owner_stale", "Canonical owner changed before commit.")
    log_event(
        connection,
        event_type=event_type,
        actor="local-user",
        target_type=target_type,
        target_id=record_id,
        workspace_id=workspace_id,
        payload={
            "operation": "edit",
            "prior": {key: row[key] for key in changed},
            "result": changed,
        },
    )
    return _row(connection, table, workspace_id, record_id)


def create_requirement_in_transaction(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: RequirementCreate,
    *,
    record_id: str | None = None,
) -> sqlite3.Row:
    record_id = record_id or str(uuid4())
    now = utc_now()
    connection.execute(
        """
        INSERT INTO requirements (
            id, workspace_id, statement, rationale, status, notes, schema_version,
            created_at, updated_at, basis_kind, reconciliation_gate,
            criterion_output_name, criterion_operator, criterion_expected_value,
            criterion_expected_unit, criterion_rule_version, horizon, scope_note
        ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record_id,
            workspace_id,
            payload.statement,
            payload.rationale,
            payload.status,
            payload.notes,
            now,
            now,
            payload.basis_kind,
            payload.reconciliation_gate,
            payload.criterion_output_name,
            payload.criterion_operator,
            payload.criterion_expected_value,
            payload.criterion_expected_unit,
            payload.criterion_rule_version,
            payload.horizon,
            payload.scope_note,
        ),
    )
    log_event(
        connection,
        event_type="RequirementCreated",
        actor="local-user",
        target_type="Requirement",
        target_id=record_id,
        workspace_id=workspace_id,
        payload={"statement": payload.statement[:160], "status": payload.status, "basis_kind": payload.basis_kind},
    )
    return _row(connection, "requirements", workspace_id, record_id)


RESULT_REQUIREMENT_FIELDS = frozenset({
    "statement", "rationale", "status", "criterion_output_name", "criterion_operator", "criterion_expected_value",
    "criterion_expected_unit", "margin_percent", "origin_json"})


def save_result_requirement_in_transaction(connection: sqlite3.Connection, workspace_id: str, record_id: str,
                                           changes: dict[str, Any], event_type: str, *, restore_updated_at: str | None = None) -> sqlite3.Row:
    """Change a requirement that was set on a calculated result; the event keeps what it was before."""
    if not changes or not changes.keys() <= RESULT_REQUIREMENT_FIELDS:
        raise ValueError("Unknown requirement field")
    prior = _row(connection, "requirements", workspace_id, record_id)
    connection.execute(
        f"UPDATE requirements SET {', '.join(f'{name} = ?' for name in changes)}, updated_at = ? WHERE id = ? AND workspace_id = ?",
        (*changes.values(), restore_updated_at or utc_now(), record_id, workspace_id))
    log_event(connection, event_type=event_type, actor="local-user", target_type="Requirement", target_id=record_id,
              workspace_id=workspace_id, payload={"prior": {name: prior[name] for name in changes}, "result": changes})
    return _row(connection, "requirements", workspace_id, record_id)


def update_requirement_in_transaction(
    connection: sqlite3.Connection,
    requirement_id: str,
    payload: RequirementProjectUpdate,
) -> sqlite3.Row:
    current = _row(connection, "requirements", payload.workspace_id, requirement_id)
    updates = payload.model_dump(exclude_unset=True, exclude={"workspace_id", "expected_updated_at"})
    candidate = {field: current[field] for field in RequirementCreate.model_fields}
    candidate.update(updates)
    try:
        RequirementCreate.model_validate(candidate)
    except ValidationError as exc:
        raise ProjectKnowledgeOwnerError(
            "requirement_invalid",
            "Requirement update would violate canonical invariants.",
        ) from exc
    return _cas_update(
        connection,
        table="requirements",
        target_type="Requirement",
        event_type="RequirementCanonicalEdited",
        record_id=requirement_id,
        workspace_id=payload.workspace_id,
        expected_updated_at=payload.expected_updated_at,
        updates=updates,
    )


def update_requirement(
    requirement_id: str,
    payload: RequirementProjectUpdate,
) -> RequirementRead:
    with open_sqlite_connection() as connection:
        row = update_requirement_in_transaction(connection, requirement_id, payload)
        connection.commit()
    return row_to_model(row, RequirementRead)


def retire_requirement_in_transaction(
    connection: sqlite3.Connection,
    requirement_id: str,
    *,
    workspace_id: str,
    expected_updated_at: str,
    reason: str | None,
) -> sqlite3.Row:
    row = _row(connection, "requirements", workspace_id, requirement_id)
    if row["status"] != "active":
        raise ProjectKnowledgeOwnerError("requirement_not_active", "Only an active Requirement may be retired.")
    result = _cas_update(
        connection,
        table="requirements",
        target_type="Requirement",
        event_type="RequirementRetired",
        record_id=requirement_id,
        workspace_id=workspace_id,
        expected_updated_at=expected_updated_at,
        updates={"status": "retired"},
    )
    if reason:
        log_event(
            connection,
            event_type="RequirementRetirementReason",
            actor="local-user",
            target_type="Requirement",
            target_id=requirement_id,
            workspace_id=workspace_id,
            payload={"reason": reason[:500]},
        )
    return result


def _assert_active_superseding_decision(
    connection: sqlite3.Connection,
    workspace_id: str,
    decision_id: str,
    superseding_id: str,
) -> None:
    if superseding_id == decision_id:
        raise ProjectKnowledgeOwnerError(
            "decision_superseded_by_invalid",
            "A decision cannot supersede itself.",
        )
    row = connection.execute(
        "SELECT id, basis_lifecycle_state FROM decisions WHERE id = ? AND workspace_id = ?",
        (superseding_id, workspace_id),
    ).fetchone()
    if row is None or str(row["basis_lifecycle_state"]) != "active":
        raise ProjectKnowledgeOwnerError(
            "decision_superseded_by_invalid",
            "superseded_by_decision_id must name an active decision of this workspace.",
        )


def create_decision_in_transaction(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: DecisionCreate,
    *,
    record_id: str | None = None,
) -> sqlite3.Row:
    if payload.case_verdict_id is not None:
        verdict = connection.execute(
            "SELECT status FROM case_verdicts WHERE id = ? AND workspace_id = ?",
            (payload.case_verdict_id, workspace_id),
        ).fetchone()
        if verdict is None or verdict["status"] != "accepted":
            raise ProjectKnowledgeOwnerError(
                "case_verdict_invalid",
                "case_verdict_id must name an accepted case verdict of this workspace.",
            )
    record_id = record_id or str(uuid4())
    if payload.superseded_by_decision_id is not None:
        _assert_active_superseding_decision(
            connection, workspace_id, record_id, payload.superseded_by_decision_id
        )
    now = utc_now()
    connection.execute(
        """
        INSERT INTO decisions (
            id, workspace_id, title, decision_text, rationale, status, linked_run_id,
            origin, source_ai_job_id, created_at, updated_at, notes, basis_lifecycle_state,
            case_verdict_id, horizon, scope_note, ledger_state, ledger_reason,
            reopen_condition, superseded_by_decision_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record_id,
            workspace_id,
            payload.title,
            payload.decision_text,
            payload.rationale,
            payload.status,
            payload.linked_run_id,
            payload.origin,
            payload.source_ai_job_id,
            now,
            now,
            payload.notes,
            payload.basis_lifecycle_state,
            payload.case_verdict_id,
            payload.horizon,
            payload.scope_note,
            payload.ledger_state,
            payload.ledger_reason,
            payload.reopen_condition,
            payload.superseded_by_decision_id,
        ),
    )
    log_event(
        connection,
        event_type="DecisionCreated",
        actor="assistant" if payload.origin == "assistant" else "local-user",
        target_type="Decision",
        target_id=record_id,
        workspace_id=workspace_id,
        payload={
            "title": payload.title,
            "status": payload.status,
            "origin": payload.origin,
            **({"ledger_state": payload.ledger_state} if payload.ledger_state is not None else {}),
        },
    )
    return _row(connection, "decisions", workspace_id, record_id)


def update_decision_in_transaction(
    connection: sqlite3.Connection,
    decision_id: str,
    payload: DecisionProjectUpdate,
    *,
    restore_updated_at: str | None = None,
) -> sqlite3.Row:
    current = _row(connection, "decisions", payload.workspace_id, decision_id)
    updates = payload.model_dump(exclude_unset=True, exclude={"workspace_id", "expected_updated_at"})
    if updates.get("superseded_by_decision_id") is not None:
        _assert_active_superseding_decision(
            connection,
            payload.workspace_id,
            decision_id,
            str(updates["superseded_by_decision_id"]),
        )
    candidate = {field: current[field] for field in DecisionCreate.model_fields}
    candidate.update(updates)
    try:
        DecisionCreate.model_validate(candidate)
    except ValidationError as exc:
        raise ProjectKnowledgeOwnerError(
            "decision_invalid",
            f"Decision update would violate canonical invariants: {exc}",
        ) from exc
    return _cas_update(
        connection,
        table="decisions",
        target_type="Decision",
        event_type="DecisionCanonicalEdited",
        record_id=decision_id,
        workspace_id=payload.workspace_id,
        expected_updated_at=payload.expected_updated_at,
        updates=updates,
        restore_updated_at=restore_updated_at,
    )


def retire_decision_in_transaction(
    connection: sqlite3.Connection,
    decision_id: str,
    *,
    workspace_id: str,
    expected_updated_at: str,
) -> sqlite3.Row:
    row = _row(connection, "decisions", workspace_id, decision_id)
    if row["basis_lifecycle_state"] != "active":
        raise ProjectKnowledgeOwnerError("decision_not_active", "Only an active Decision may be retired.")
    return _cas_update(
        connection,
        table="decisions",
        target_type="Decision",
        event_type="DecisionRetired",
        record_id=decision_id,
        workspace_id=workspace_id,
        expected_updated_at=expected_updated_at,
        updates={"basis_lifecycle_state": "retired"},
    )


def update_assumption_in_transaction(
    connection: sqlite3.Connection,
    assumption_id: str,
    payload: AssumptionProjectUpdate,
) -> sqlite3.Row:
    updates = payload.model_dump(exclude_unset=True, exclude={"workspace_id", "expected_updated_at"})
    return _cas_update(
        connection,
        table="assumptions",
        target_type="Assumption",
        event_type="AssumptionCanonicalEdited",
        record_id=assumption_id,
        workspace_id=payload.workspace_id,
        expected_updated_at=payload.expected_updated_at,
        updates=updates,
    )


def create_model_spec_in_transaction(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: ModelSpecCreate,
    *,
    actor: str = "local-user",
    event_payload: dict[str, object] | None = None,
) -> sqlite3.Row:
    record_id = str(uuid4())
    now = utc_now()
    connection.execute(
        """
        INSERT INTO model_specs (
            id, workspace_id, title, engineering_question, scope, status,
            maturity_status, assumptions_summary, inputs_summary, outputs_summary,
            raw_payload, schema_version, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (
            record_id,
            workspace_id,
            payload.title,
            payload.engineering_question,
            payload.scope,
            payload.status,
            payload.maturity_status,
            payload.assumptions_summary,
            payload.inputs_summary,
            payload.outputs_summary,
            payload.raw_payload,
            now,
            now,
        ),
    )
    log_event(
        connection,
        event_type="ModelSpecCreated",
        actor=actor,
        target_type="ModelSpec",
        target_id=record_id,
        workspace_id=workspace_id,
        payload={"title": payload.title, **(event_payload or {})},
    )
    return _row(connection, "model_specs", workspace_id, record_id)


def update_model_spec_in_transaction(
    connection: sqlite3.Connection,
    model_spec_id: str,
    payload: ModelSpecProjectUpdate,
    *,
    restore_updated_at: str | None = None,
) -> sqlite3.Row:
    updates = payload.model_dump(exclude_unset=True, exclude={"workspace_id", "expected_updated_at"})
    return _cas_update(
        connection,
        table="model_specs",
        target_type="ModelSpec",
        event_type="ModelSpecCanonicalEdited",
        record_id=model_spec_id,
        workspace_id=payload.workspace_id,
        expected_updated_at=payload.expected_updated_at,
        updates=updates,
        restore_updated_at=restore_updated_at,
    )


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(x) for x in err.get("loc", ()))
        msg = str(err.get("msg", "invalid"))
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts)


def _assert_live_variable_name_unique(
    connection: sqlite3.Connection,
    workspace_id: str,
    name: str,
    *,
    exclude_id: str | None = None,
) -> None:
    folded = name.strip().casefold()
    rows = connection.execute(
        "SELECT id, name FROM design_variables WHERE workspace_id = ? AND lifecycle_state = 'live'",
        (workspace_id,),
    ).fetchall()
    for row in rows:
        if exclude_id is not None and str(row["id"]) == exclude_id:
            continue
        if str(row["name"]).strip().casefold() == folded:
            raise ProjectKnowledgeOwnerError(
                "design_variable_name_duplicate",
                "name matches an existing live design variable in this workspace.",
            )


def _assert_live_decision(
    connection: sqlite3.Connection,
    workspace_id: str,
    decision_id: str,
) -> None:
    row = connection.execute(
        "SELECT id, basis_lifecycle_state FROM decisions WHERE id = ? AND workspace_id = ?",
        (decision_id, workspace_id),
    ).fetchone()
    if row is None or str(row["basis_lifecycle_state"]) == "retired":
        raise ProjectKnowledgeOwnerError(
            "design_variable_decision_invalid",
            "decision_id must reference a live decision of the same workspace.",
        )


def create_design_variable_in_transaction(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: DesignVariableCreate,
    *,
    record_id: str | None = None,
) -> sqlite3.Row:
    _assert_live_variable_name_unique(connection, workspace_id, payload.name)
    if payload.decision_id is not None:
        _assert_live_decision(connection, workspace_id, payload.decision_id)
    record_id = record_id or str(uuid4())
    now = utc_now()
    options_json = json.dumps(payload.options, ensure_ascii=True) if payload.options is not None else None
    connection.execute(
        """
        INSERT INTO design_variables (
            id, workspace_id, name, unit, state, value_min, value_max, options_json,
            horizon, decision_id, notes, lifecycle_state, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?, ?)
        """,
        (
            record_id,
            workspace_id,
            payload.name,
            payload.unit,
            payload.state,
            payload.value_min,
            payload.value_max,
            options_json,
            payload.horizon,
            payload.decision_id,
            payload.notes,
            now,
            now,
        ),
    )
    log_event(
        connection,
        event_type="DesignVariableCreated",
        actor="local-user",
        target_type="DesignVariable",
        target_id=record_id,
        workspace_id=workspace_id,
        payload={"name": payload.name, "state": payload.state},
    )
    return _row(connection, "design_variables", workspace_id, record_id)


def update_design_variable_in_transaction(
    connection: sqlite3.Connection,
    variable_id: str,
    payload: DesignVariableProjectUpdate,
) -> sqlite3.Row:
    current = _row(connection, "design_variables", payload.workspace_id, variable_id)
    if str(current["lifecycle_state"]) != "live":
        raise ProjectKnowledgeOwnerError(
            "design_variable_not_live",
            "Only a live design variable may be updated.",
        )
    raw_updates = payload.model_dump(exclude_unset=True, exclude={"workspace_id", "expected_updated_at"})
    existing_options = json.loads(current["options_json"]) if current["options_json"] is not None else None
    candidate: dict[str, object] = {
        "name": current["name"],
        "unit": current["unit"],
        "state": current["state"],
        "value_min": current["value_min"],
        "value_max": current["value_max"],
        "options": existing_options,
        "horizon": current["horizon"],
        "decision_id": current["decision_id"],
        "notes": current["notes"],
    }
    candidate.update(raw_updates)
    try:
        validated = DesignVariableCreate.model_validate(candidate)
    except ValidationError as exc:
        raise ProjectKnowledgeOwnerError(
            "design_variable_invalid",
            _format_validation_error(exc),
        ) from exc
    _assert_live_variable_name_unique(
        connection,
        payload.workspace_id,
        validated.name,
        exclude_id=variable_id,
    )
    if validated.decision_id is not None:
        _assert_live_decision(connection, payload.workspace_id, validated.decision_id)
    db_updates: dict[str, object] = {}
    for key in raw_updates:
        if key == "options":
            db_updates["options_json"] = (
                json.dumps(validated.options, ensure_ascii=True)
                if validated.options is not None
                else None
            )
        else:
            db_updates[key] = getattr(validated, key)
    return _cas_update(
        connection,
        table="design_variables",
        target_type="DesignVariable",
        event_type="DesignVariableCanonicalEdited",
        record_id=variable_id,
        workspace_id=payload.workspace_id,
        expected_updated_at=payload.expected_updated_at,
        updates=db_updates,
    )


def retire_design_variable_in_transaction(
    connection: sqlite3.Connection,
    variable_id: str,
    *,
    workspace_id: str,
    expected_updated_at: str,
    reason: str | None = None,
) -> sqlite3.Row:
    row = _row(connection, "design_variables", workspace_id, variable_id)
    if str(row["lifecycle_state"]) != "live":
        raise ProjectKnowledgeOwnerError(
            "design_variable_not_live",
            "Only a live design variable may be retired.",
        )
    result = _cas_update(
        connection,
        table="design_variables",
        target_type="DesignVariable",
        event_type="DesignVariableRetired",
        record_id=variable_id,
        workspace_id=workspace_id,
        expected_updated_at=expected_updated_at,
        updates={"lifecycle_state": "retired"},
    )
    if reason:
        log_event(
            connection,
            event_type="DesignVariableRetirementReason",
            actor="local-user",
            target_type="DesignVariable",
            target_id=variable_id,
            workspace_id=workspace_id,
            payload={"reason": reason[:500]},
        )
    return result


def create_design_coupling_in_transaction(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: DesignCouplingCreate,
    *,
    record_id: str | None = None,
) -> sqlite3.Row:
    from_row = connection.execute(
        "SELECT id, lifecycle_state FROM design_variables WHERE id = ? AND workspace_id = ?",
        (payload.from_id, workspace_id),
    ).fetchone()
    if from_row is None or str(from_row["lifecycle_state"]) != "live":
        raise ProjectKnowledgeOwnerError(
            "design_coupling_from_invalid",
            "from_id must reference a live design variable in the same workspace.",
        )
    normalized_to_id = payload.to_id
    if payload.to_kind == "design_variable":
        if normalized_to_id == payload.from_id:
            raise ProjectKnowledgeOwnerError(
                "design_coupling_self_loop",
                "to_id cannot equal from_id (self-coupling is forbidden).",
            )
        to_row = connection.execute(
            "SELECT id, lifecycle_state FROM design_variables WHERE id = ? AND workspace_id = ?",
            (normalized_to_id, workspace_id),
        ).fetchone()
        if to_row is None or str(to_row["lifecycle_state"]) != "live":
            raise ProjectKnowledgeOwnerError(
                "design_coupling_to_invalid",
                "to_id must reference a live design variable in the same workspace.",
            )
    elif payload.to_kind == "requirement":
        req_row = connection.execute(
            "SELECT id, status FROM requirements WHERE id = ? AND workspace_id = ?",
            (normalized_to_id, workspace_id),
        ).fetchone()
        if req_row is None or str(req_row["status"]) == "retired":
            raise ProjectKnowledgeOwnerError(
                "design_coupling_to_invalid",
                "to_id must reference a live requirement in the same workspace.",
            )
    elif payload.to_kind == "kpi":
        normalized_to_id = normalized_to_id.strip().casefold()

    dup = connection.execute(
        """
        SELECT id FROM design_couplings
        WHERE workspace_id = ? AND from_id = ? AND to_kind = ? AND to_id = ? AND effect = ?
          AND lifecycle_state = 'live'
        """,
        (workspace_id, payload.from_id, payload.to_kind, normalized_to_id, payload.effect),
    ).fetchone()
    if dup is not None:
        raise ProjectKnowledgeOwnerError(
            "design_coupling_duplicate",
            "A live coupling with the same from_id, to_id, and effect already exists.",
        )
    record_id = record_id or str(uuid4())
    now = utc_now()
    connection.execute(
        """
        INSERT INTO design_couplings (
            id, workspace_id, from_id, to_kind, to_id, effect, explanation,
            source, source_ref, lifecycle_state, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'live', ?, ?)
        """,
        (
            record_id,
            workspace_id,
            payload.from_id,
            payload.to_kind,
            normalized_to_id,
            payload.effect,
            payload.explanation,
            payload.source,
            payload.source_ref,
            now,
            now,
        ),
    )
    log_event(
        connection,
        event_type="DesignCouplingCreated",
        actor="local-user",
        target_type="DesignCoupling",
        target_id=record_id,
        workspace_id=workspace_id,
        payload={
            "from_id": payload.from_id,
            "to_kind": payload.to_kind,
            "to_id": normalized_to_id,
            "effect": payload.effect,
        },
    )
    return _row(connection, "design_couplings", workspace_id, record_id)


def retire_design_coupling_in_transaction(
    connection: sqlite3.Connection,
    coupling_id: str,
    *,
    workspace_id: str,
    expected_updated_at: str,
    reason: str | None = None,
) -> sqlite3.Row:
    row = _row(connection, "design_couplings", workspace_id, coupling_id)
    if str(row["lifecycle_state"]) != "live":
        raise ProjectKnowledgeOwnerError(
            "design_coupling_not_live",
            "Only a live design coupling may be retired.",
        )
    result = _cas_update(
        connection,
        table="design_couplings",
        target_type="DesignCoupling",
        event_type="DesignCouplingRetired",
        record_id=coupling_id,
        workspace_id=workspace_id,
        expected_updated_at=expected_updated_at,
        updates={"lifecycle_state": "retired"},
    )
    if reason:
        log_event(
            connection,
            event_type="DesignCouplingRetirementReason",
            actor="local-user",
            target_type="DesignCoupling",
            target_id=coupling_id,
            workspace_id=workspace_id,
            payload={"reason": reason[:500]},
        )
    return result