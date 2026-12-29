"""Hermes broker tools ``jarvis_records_read`` and ``jarvis_records_act`` (Spec 465)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.agents.hermes.ip_boundary import is_local_route
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

_ROADMAP_LIMIT = 50
_REMINDER_LIMIT = 50
_REMINDER_HORIZON_DAYS = 30
_DECISION_LIMIT = 100
_MAX_READ_PAYLOAD_CHARS = 56_000

_DEVELOPMENT_OPS = frozenset({"add_roadmap_item", "add_reminder"})
_DECISION_OPS = frozenset({"record_decision", "set_decision_state", "record_value", "open_question", "close_question", "set_requirement"})


def _outside(grant: CapabilityGrantRef | None) -> bool:
    """Whether what is answered here goes to a model that does not run on this computer."""
    return grant is not None and not is_local_route(grant=grant)


def _compact_record(row: dict[str, Any]) -> dict[str, Any]:
    """Drop None optional fields so max-bound reads stay compact inside StructuredToolResult."""
    return {key: value for key, value in row.items() if value is not None}


def dispatch_records_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Read open roadmap items, upcoming reminders (next 30 days), and active decisions."""
    if grant is None and (call.session_ref is None or not workspace_id):
        return None, "capability_denied"
    if grant is not None and grant.scope.workspace_id != workspace_id:
        return None, "capability_denied"
    if not isinstance(call.arguments, dict) or call.arguments:
        return None, "invalid_arguments"

    now_utc = datetime.now(UTC)
    horizon_utc = now_utc + timedelta(days=_REMINDER_HORIZON_DAYS)

    with open_sqlite_connection(read_only=True) as connection:
        ws_row = connection.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
        if ws_row is None:
            return None, "workspace_not_found"

        roadmap_total_row = connection.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM roadmap_items
            WHERE workspace_id = ? AND status NOT IN ('Done', 'Cancelled')
            """,
            (workspace_id,),
        ).fetchone()
        roadmap_total = int(roadmap_total_row["cnt"]) if roadmap_total_row is not None else 0
        roadmap_rows = connection.execute(
            """
            SELECT id, title, item_type, status, priority, cannot_start_before,
                   must_finish_before, window_start_date, window_end_date, done_when,
                   notes, created_by, created_at, updated_at, revision
            FROM roadmap_items
            WHERE workspace_id = ? AND status NOT IN ('Done', 'Cancelled')
            ORDER BY CASE WHEN must_finish_before IS NULL THEN 1 ELSE 0 END,
                     must_finish_before ASC,
                     created_at ASC,
                     id ASC
            LIMIT ?
            """,
            (workspace_id, _ROADMAP_LIMIT),
        ).fetchall()
        roadmap_items = [_compact_record(dict(row)) for row in roadmap_rows]

        reminder_candidates = connection.execute(
            """
            SELECT id, title, roadmap_item_id, start_instant, end_instant, timezone,
                   all_day, description, created_by, created_at, updated_at, revision
            FROM calendar_allocations
            WHERE workspace_id = ? AND event_type = 'reminder'
            ORDER BY start_instant ASC, id ASC
            """,
            (workspace_id,),
        ).fetchall()
        upcoming_reminders: list[tuple[datetime, str, dict[str, Any]]] = []
        for row in reminder_candidates:
            start_dt = datetime.fromisoformat(str(row["start_instant"])).astimezone(UTC)
            end_dt = datetime.fromisoformat(str(row["end_instant"])).astimezone(UTC)
            if end_dt >= now_utc and start_dt <= horizon_utc:
                item = dict(row)
                item["all_day"] = bool(item["all_day"])
                upcoming_reminders.append((start_dt, str(row["id"]), _compact_record(item)))
        upcoming_reminders.sort(key=lambda entry: (entry[0], entry[1]))
        reminders_total = len(upcoming_reminders)
        reminders = [entry[2] for entry in upcoming_reminders[:_REMINDER_LIMIT]]

        decisions_total_row = connection.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM decisions
            WHERE workspace_id = ? AND COALESCE(basis_lifecycle_state, 'active') = 'active'
            """,
            (workspace_id,),
        ).fetchone()
        decisions_total = int(decisions_total_row["cnt"]) if decisions_total_row is not None else 0
        decision_rows = connection.execute(
            """
            SELECT id, title, decision_text, rationale, status, origin, source_ai_job_id,
                   ledger_state, ledger_reason, reopen_condition, superseded_by_decision_id,
                   created_at, updated_at
            FROM decisions
            WHERE workspace_id = ? AND COALESCE(basis_lifecycle_state, 'active') = 'active'
            ORDER BY updated_at DESC, id ASC
            LIMIT ?
            """,
            (workspace_id, _DECISION_LIMIT),
        ).fetchall()
        decisions = [_compact_record(dict(row)) for row in decision_rows]

        values = [_compact_record(dict(row)) for row in connection.execute(
            "SELECT name, value, value_min, value_max, unit, value_status, source_ref, updated_at FROM parameters "
            "WHERE workspace_id = ? AND COALESCE(lifecycle_state, 'active') = 'active' AND status != 'proposed' "
            "ORDER BY updated_at DESC, rowid DESC", (workspace_id,))]
        questions = [_compact_record(dict(row)) for row in connection.execute(
            "SELECT id, title, what_changes FROM design_questions WHERE workspace_id = ? AND status = 'open' "
            "ORDER BY created_at, rowid", (workspace_id,))]

    # Decisions are the project's own words, like the project sheet: a route outside this computer never reads them.
    values_total, questions_total, withheld = len(values), len(questions), ""
    values, questions = values[:_DECISION_LIMIT], questions[:_DECISION_LIMIT]
    if _outside(grant):
        withheld = (f" {decisions_total} decisions exist but are only read by a model on this computer, "
                    f"like {values_total} values and {questions_total} open questions.")
        decisions, values, questions = [], [], []

    lists = {"roadmap_items": (roadmap_items, roadmap_total, _ROADMAP_LIMIT), "reminders": (reminders, reminders_total, _REMINDER_LIMIT),
             "decisions": (decisions, decisions_total, _DECISION_LIMIT), "values": (values, values_total, _DECISION_LIMIT),
             "open_questions": (questions, questions_total, _DECISION_LIMIT)}
    cut = {name for name, (_items, total, limit) in lists.items() if total > limit}

    def _build_payload() -> dict[str, Any]:
        notice = (
            "One or more lists were truncated beyond the read bound (roadmap 50, reminders 50, the others 100); "
            "a missing item may lie beyond the bound."
            if cut
            else "All matching records returned within bounds."
        )
        return {"notice": notice + withheld, **{name: {"items": items, "total": total, "truncated": name in cut}
                                     for name, (items, total, _limit) in lists.items()}}

    payload = _build_payload()
    while len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False)) > _MAX_READ_PAYLOAD_CHARS:
        name = max(lists, key=lambda key: len(lists[key][0]))
        if not lists[name][0]:
            break
        lists[name][0].pop()
        cut.add(name)
        payload = _build_payload()
    return payload, error


def dispatch_records_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    interaction_id: str | None = None,
    ai_job_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Write roadmap items, dated reminders, or project decisions immediately with Undo."""
    if grant is None and (call.session_ref is None or not workspace_id):
        return None, "capability_denied"
    if grant is not None and grant.scope.workspace_id != workspace_id:
        return None, "capability_denied"
    args = call.arguments
    if not isinstance(args, dict):
        return None, "invalid_arguments"
    raw_actions = args.get("actions")
    if not isinstance(raw_actions, list) or not (1 <= len(raw_actions) <= 8):
        return None, "invalid_arguments"
    actions: list[dict[str, Any]] = [item for item in raw_actions if isinstance(item, dict)]
    if len(actions) != len(raw_actions):
        return None, "invalid_arguments"

    ops = {item.get("op") for item in actions}
    if ops <= _DEVELOPMENT_OPS:
        surface = "development"
    elif ops <= _DECISION_OPS:
        surface = "decisions"
    elif ops & _DEVELOPMENT_OPS and ops & _DECISION_OPS:
        return {
            "state": "refused",
            "applied": False,
            "summary": "Not applied: mixed development and decisions actions in one request.",
            "reason": "One owner per request: submit development actions separately from decisions actions.",
            "reason_code": "mixed_owner_request",
            "changes": [],
            "undo_available": False,
        }, error
    else:
        return None, "invalid_arguments"

    scoped: dict[str, Any] = {
        "surface": surface,
        "base_revision": "current",
        "actions": actions,
    }
    if "rationale" in args and args["rationale"] is not None:
        scoped["rationale"] = args["rationale"]

    try:
        request = ActionRequest.model_validate(scoped)
    except ValueError:
        return None, "invalid_arguments"

    ref = call.session_ref
    if interaction_id:
        previous = wa_service.find_local_duplicate(workspace_id, interaction_id, request)
        if previous is not None and _outside(grant):
            return {"action_id": previous.action_id, "state": previous.state, "applied": previous.state == "applied",
                    "duplicate": True, "undo_available": previous.undo_available}, error
        if previous is not None:
            return {
                "action_id": previous.action_id,
                "state": previous.state,
                "applied": previous.state == "applied",
                "duplicate": True,
                "summary": (
                    f"Already submitted in this turn ({previous.state}): {previous.summary}. "
                    "Do not submit it again; answer the operator now."
                ),
                "reason": previous.reason,
                "reason_code": previous.reason_code,
                "changes": [],
                "result_revision": previous.result_revision,
                "undo_available": previous.undo_available,
            }, error

    outcome = wa_service.submit(
        workspace_id,
        request,
        ActionOrigin(
            kind="local",
            thread_id=ref.jarvis_thread_id if ref else "unknown",
            interaction_id=interaction_id,
            model="local-agent",
            ai_job_id=ai_job_id,
        ),
    )
    applied = outcome.state == "applied"
    if _outside(grant):  # what was there before, and the titles of the project, are not for it
        return {"action_id": outcome.action_id, "state": outcome.state, "applied": applied, "reason_code": outcome.reason_code,
                "undo_available": outcome.undo_available}, error
    summary = f"Applied: {outcome.summary}." if applied else f"Not applied: {outcome.summary}"
    return {
        "action_id": outcome.action_id,
        "state": outcome.state,
        "applied": applied,
        "summary": summary,
        "reason": outcome.reason,
        "reason_code": outcome.reason_code,
        "changes": [item.model_dump(mode="json") for item in outcome.changes],
        "result_revision": outcome.result_revision,
        "undo_available": outcome.undo_available,
    }, error
