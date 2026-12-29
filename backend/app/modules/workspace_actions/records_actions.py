"""Spec 465: immediate transactional Development and Decisions workspace actions + Undo."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.core.database import open_sqlite_connection
from app.modules.ai.sensitivity import deterministic_floor_trigger
from app.modules.development.models import CalendarAllocationCreate, RoadmapItemCreate
from app.modules.development.service import (
    DevelopmentError,
    create_calendar_allocation_in_transaction,
    create_roadmap_item_in_transaction,
    delete_calendar_allocation_in_transaction,
    delete_roadmap_item_in_transaction,
)
from app.modules.development.time import DevelopmentTimeError, resolve_interval
from app.modules.engineering.guided_flow import create_question, get_question, update_question
from app.modules.modeling.models import (
    DecisionCreate,
    DecisionProjectUpdate,
    ParameterCreate,
    ParameterLifecycleCommand,
    ParameterUpdate,
)
from app.modules.modeling.parameter_lifecycle import (
    ParameterLifecycleError,
    transition_parameter_in_transaction,
    update_parameter_in_transaction,
)
from app.modules.modeling.project_knowledge_owner import (
    ProjectKnowledgeOwnerError,
    create_decision_in_transaction,
    retire_decision_in_transaction,
    update_decision_in_transaction,
)
from app.modules.modeling.service import create_parameter
from app.modules.process_kernel.units import unit_registry
from app.modules.workspace_actions.models import (
    ActionOrigin,
    ActionOutcome,
    ActionRequest,
    AddReminderAction,
    AddRoadmapItemAction,
    ChangeLine,
    CloseQuestionAction,
    OpenQuestionAction,
    RecordDecisionAction,
    RecordValueAction,
    SetDecisionStateAction,
    SetRequirementAction,
)


class _RefusalError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class _StaleError(ValueError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _secret_like(*texts: str | None) -> bool:
    trigger = deterministic_floor_trigger("\n".join(text for text in texts if text))
    return bool(trigger and trigger[0] == "S4")


def _redact_action(action: Any) -> Any:
    if isinstance(action, AddRoadmapItemAction):
        return action.model_copy(
            update={
                "title": "[redacted]",
                "description": "[redacted]" if action.description is not None else None,
                "cannot_start_before": "[redacted]" if action.cannot_start_before is not None else None,
                "must_finish_before": "[redacted]" if action.must_finish_before is not None else None,
                "done_when": "[redacted]" if action.done_when is not None else None,
                "user_words": "[redacted]" if action.user_words is not None else None,
                "said_on": "[redacted]" if action.said_on is not None else None,
            }
        )
    if isinstance(action, AddReminderAction):
        return action.model_copy(
            update={
                "title": "[redacted]",
                "date": "[redacted]",
                "time": "[redacted]" if action.time is not None else None,
                "timezone": "[redacted]",
                "description": "[redacted]" if action.description is not None else None,
                "roadmap_item_id": "[redacted]" if isinstance(action.roadmap_item_id, str) else action.roadmap_item_id,
            }
        )
    if isinstance(action, RecordDecisionAction):
        return action.model_copy(
            update={
                "title": "[redacted]",
                "decision_text": "[redacted]",
                "rationale": "[redacted]" if action.rationale is not None else None,
                "ledger_reason": "[redacted]" if action.ledger_reason is not None else None,
                "reopen_condition": "[redacted]" if action.reopen_condition is not None else None,
                "superseded_by": "[redacted]" if isinstance(action.superseded_by, str) else action.superseded_by,
            }
        )
    if isinstance(action, SetDecisionStateAction):
        return action.model_copy(
            update={
                "decision_id": "[redacted]",
                "expected_updated_at": "[redacted]",
                "ledger_reason": "[redacted]" if action.ledger_reason is not None else None,
                "reopen_condition": "[redacted]" if action.reopen_condition is not None else None,
                "superseded_by": "[redacted]" if isinstance(action.superseded_by, str) else action.superseded_by,
            }
        )
    if isinstance(action, (RecordValueAction, OpenQuestionAction, CloseQuestionAction, SetRequirementAction)):
        return action.model_copy(update={
            key: "[redacted]" for key, value in action if isinstance(value, str) and key not in ("op", "known_as")})
    return action


def redact_records_request(request: ActionRequest) -> ActionRequest:
    return request.model_copy(
        update={
            "base_revision": "[redacted]",
            "draft_id": None,
            "rationale": None,
            "actions": [_redact_action(action) for action in request.actions],
        }
    )


def records_has_secret(request: ActionRequest) -> bool:
    return _secret_like(
        _canonical([action.model_dump(mode="json") for action in request.actions]),
        request.rationale,
        request.base_revision,
        request.draft_id,
    )


def _parse_iso_date(raw: str, field_name: str) -> date:
    cleaned = raw.strip()
    try:
        return date.fromisoformat(cleaned)
    except ValueError as exc:
        raise _RefusalError("invalid_date", f"{field_name} must be a valid YYYY-MM-DD date.") from exc


def _parse_local_time(raw: str) -> time:
    cleaned = raw.strip()
    try:
        parsed = time.fromisoformat(cleaned)
    except ValueError as exc:
        raise _RefusalError("invalid_time", "time must be a valid HH:MM local time.") from exc
    if parsed.tzinfo is not None:
        raise _RefusalError("invalid_time", "time must be a local wall-clock time without a UTC offset.")
    return parsed


def _clean_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _require_non_empty(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise _RefusalError("invalid_action", f"{field_name} must not be blank.")
    return stripped


def _validate_development_actions(request: ActionRequest) -> list[dict[str, Any]]:
    now_utc = datetime.now(UTC)
    today_utc = now_utc.date()
    prepared: list[dict[str, Any]] = []
    for idx, action in enumerate(request.actions):
        if isinstance(action, AddRoadmapItemAction):
            title = _require_non_empty(action.title, "title")
            description = _clean_optional_text(action.description)
            done_when = _clean_optional_text(action.done_when)
            user_words = _clean_optional_text(action.user_words)
            cannot_start = (
                _parse_iso_date(action.cannot_start_before, "cannot_start_before")
                if action.cannot_start_before is not None and action.cannot_start_before.strip()
                else None
            )
            must_finish = (
                _parse_iso_date(action.must_finish_before, "must_finish_before")
                if action.must_finish_before is not None and action.must_finish_before.strip()
                else None
            )
            if cannot_start is not None and must_finish is not None and must_finish < cannot_start:
                raise _RefusalError(
                    "invalid_date",
                    "must_finish_before cannot be earlier than cannot_start_before.",
                )
            said_on_date: date | None = None
            if action.said_on is not None and action.said_on.strip():
                said_on_date = _parse_iso_date(action.said_on, "said_on")
                if said_on_date > today_utc:
                    raise _RefusalError("future_said_on", "said_on cannot be in the future.")
            notes: str | None = None
            if user_words is not None:
                date_str = (said_on_date or today_utc).isoformat()
                notes = f"Chat request ({date_str}): {user_words}"
            elif said_on_date is not None:
                notes = f"Chat request ({said_on_date.isoformat()})"
            prepared.append(
                {
                    "kind": "roadmap",
                    "title": title,
                    "description": description,
                    "item_type": action.item_type,
                    "priority": action.priority,
                    "cannot_start_before": cannot_start,
                    "must_finish_before": must_finish,
                    "done_when": done_when,
                    "notes": notes,
                }
            )
        elif isinstance(action, AddReminderAction):
            title = _require_non_empty(action.title, "title")
            description = _clean_optional_text(action.description)
            tz_name = _require_non_empty(action.timezone, "timezone")
            parsed_date = _parse_iso_date(action.date, "date")
            raw_time = _clean_optional_text(action.time)
            all_day = raw_time is None
            if all_day:
                start_local = datetime(parsed_date.year, parsed_date.month, parsed_date.day, 0, 0, 0)
                end_local = start_local + timedelta(days=1)
            else:
                parsed_time = _parse_local_time(raw_time)  # type: ignore[arg-type]
                start_local = datetime(
                    parsed_date.year,
                    parsed_date.month,
                    parsed_date.day,
                    parsed_time.hour,
                    parsed_time.minute,
                    parsed_time.second,
                )
                end_local = start_local + timedelta(minutes=15)
            try:
                resolved_start, resolved_end = resolve_interval(start_local, end_local, tz_name)
            except DevelopmentTimeError as exc:
                raise _RefusalError(exc.code, exc.message) from exc
            if all_day:
                local_today = now_utc.astimezone(ZoneInfo(tz_name)).date()
                if parsed_date < local_today or resolved_end.instant_utc <= now_utc:
                    raise _RefusalError("reminder_in_past", "Reminder date is in the past.")
            else:
                if resolved_start.instant_utc < now_utc:
                    raise _RefusalError("reminder_in_past", "Reminder time is in the past.")

            ref = action.roadmap_item_id
            ref_mode: Literal["none", "index", "id"] = "none"
            ref_value: int | str | None = None
            if ref is not None:
                if isinstance(ref, bool):
                    raise _RefusalError("invalid_roadmap_ref", "roadmap_item_id must be a string id or integer index.")
                if isinstance(ref, int):
                    if not (0 <= ref < idx) or not isinstance(request.actions[ref], AddRoadmapItemAction):
                        raise _RefusalError(
                            "invalid_roadmap_ref",
                            "Intra-request roadmap_item_id index must reference an earlier add_roadmap_item in the same request.",
                        )
                    ref_mode, ref_value = "index", ref
                elif isinstance(ref, str):
                    stripped = ref.strip()
                    if not stripped:
                        raise _RefusalError("invalid_roadmap_ref", "roadmap_item_id must not be blank.")
                    ref_mode, ref_value = "id", stripped
            prepared.append(
                {
                    "kind": "reminder",
                    "title": title,
                    "description": description,
                    "timezone": tz_name,
                    "all_day": all_day,
                    "start_local": start_local,
                    "end_local": end_local,
                    "ref_mode": ref_mode,
                    "ref_value": ref_value,
                }
            )
        else:
            raise _RefusalError("invalid_action", f"Unsupported development action: {action.op}")
    return prepared


def _validate_ledger_fields(
    *,
    idx: int,
    actions: list[Any],
    ledger_state: str,
    ledger_reason: str | None,
    reopen_condition: str | None,
    superseded_by: str | int | None,
    self_decision_id: str | None = None,
) -> tuple[str | None, str | None, Literal["none", "index", "id"], int | str | None]:
    clean_reason = _clean_optional_text(ledger_reason)
    clean_reopen = _clean_optional_text(reopen_condition)

    if ledger_state == "discarded" and clean_reason is None:
        raise _RefusalError("missing_ledger_reason", "ledger_reason is required when ledger_state is discarded.")
    if ledger_state == "parked" and clean_reopen is None:
        raise _RefusalError("missing_reopen_condition", "reopen_condition is required when ledger_state is parked.")
    if ledger_state == "superseded":
        if clean_reason is None:
            raise _RefusalError("missing_ledger_reason", "ledger_reason is required when ledger_state is superseded.")
        if superseded_by is None or isinstance(superseded_by, bool):
            raise _RefusalError(
                "missing_superseded_by",
                "superseded_by is required when ledger_state is superseded.",
            )
        if isinstance(superseded_by, int):
            if not (0 <= superseded_by < idx) or not isinstance(actions[superseded_by], RecordDecisionAction):
                raise _RefusalError(
                    "invalid_superseded_by",
                    "Intra-request superseded_by index must reference an earlier record_decision in the same request.",
                )
            return clean_reason, clean_reopen, "index", superseded_by
        cleaned_sup = superseded_by.strip()
        if not cleaned_sup:
            raise _RefusalError("missing_superseded_by", "superseded_by must not be blank.")
        if self_decision_id is not None and cleaned_sup == self_decision_id:
            raise _RefusalError("invalid_superseded_by", "A decision cannot supersede itself.")
        return clean_reason, clean_reopen, "id", cleaned_sup

    if superseded_by is not None:
        raise _RefusalError(
            "invalid_superseded_by",
            "superseded_by is only allowed when ledger_state is superseded.",
        )
    if ledger_state != "parked" and clean_reopen is not None:
        raise _RefusalError(
            "invalid_reopen_condition",
            "reopen_condition is only allowed when ledger_state is parked.",
        )
    return clean_reason, clean_reopen, "none", None


def _validate_decision_actions(request: ActionRequest, workspace_id: str) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for idx, action in enumerate(request.actions):
        if isinstance(action, RecordDecisionAction):
            title = _require_non_empty(action.title, "title")
            decision_text = _require_non_empty(action.decision_text, "decision_text")
            rationale = _clean_optional_text(action.rationale)
            clean_reason, clean_reopen, sup_mode, sup_value = _validate_ledger_fields(
                idx=idx,
                actions=request.actions,
                ledger_state=action.ledger_state,
                ledger_reason=action.ledger_reason,
                reopen_condition=action.reopen_condition,
                superseded_by=action.superseded_by,
            )
            prepared.append(
                {
                    "kind": "record_decision",
                    "title": title,
                    "decision_text": decision_text,
                    "rationale": rationale,
                    "ledger_state": action.ledger_state,
                    "ledger_reason": clean_reason,
                    "reopen_condition": clean_reopen,
                    "sup_mode": sup_mode,
                    "sup_value": sup_value,
                }
            )
        elif isinstance(action, SetDecisionStateAction):
            decision_id = _require_non_empty(action.decision_id, "decision_id")
            expected_updated_at = _require_non_empty(action.expected_updated_at, "expected_updated_at")
            clean_reason, clean_reopen, sup_mode, sup_value = _validate_ledger_fields(
                idx=idx,
                actions=request.actions,
                ledger_state=action.ledger_state,
                ledger_reason=action.ledger_reason,
                reopen_condition=action.reopen_condition,
                superseded_by=action.superseded_by,
                self_decision_id=decision_id,
            )
            prepared.append(
                {
                    "kind": "set_decision_state",
                    "decision_id": decision_id,
                    "expected_updated_at": expected_updated_at,
                    "ledger_state": action.ledger_state,
                    "ledger_reason": clean_reason,
                    "reopen_condition": clean_reopen,
                    "sup_mode": sup_mode,
                    "sup_value": sup_value,
                }
            )
        elif isinstance(action, (RecordValueAction, OpenQuestionAction, CloseQuestionAction)):
            prepared.append({"kind": action.op, "action": action, "sup_mode": "none"})
        elif isinstance(action, SetRequirementAction):
            from app.modules.workspace_actions.requirement_actions import prepare

            prepared.append({"kind": "set_requirement", "requirement": prepare(workspace_id, action), "sup_mode": "none"})
        else:
            raise _RefusalError("invalid_action", f"Unsupported decisions action: {action.op}")
    return prepared


def _format_local_interval(start_local: datetime, end_local: datetime, timezone: str, all_day: bool) -> str:
    if all_day:
        return f"{start_local.strftime('%Y-%m-%d %H:%M')} → {end_local.strftime('%Y-%m-%d %H:%M')} ({timezone}, all day)"
    return f"{start_local.strftime('%Y-%m-%d %H:%M')} → {end_local.strftime('%Y-%m-%d %H:%M')} ({timezone})"


def _decision_title(connection: sqlite3.Connection, workspace_id: str, decision_id: str | None) -> str | None:
    if not decision_id:
        return None
    row = connection.execute(
        "SELECT title FROM decisions WHERE workspace_id = ? AND id = ?",
        (workspace_id, decision_id),
    ).fetchone()
    return f"{row['title']} ({decision_id})" if row is not None else decision_id


def submit_development(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions import service as wa_service

    if records_has_secret(request):
        redacted = redact_records_request(request)
        return wa_service._store(
            wa_service._outcome(
                workspace_id,
                redacted,
                origin,
                "refused",
                "none",
                "Development record write refused.",
                reason="Secret-like content cannot be stored in roadmap items or reminders.",
                reason_code="secret_detected",
            ),
            redacted,
            origin,
        )
    try:
        prepared = _validate_development_actions(request)
    except _RefusalError as exc:
        return wa_service._store(
            wa_service._outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "Development record write refused.",
                reason=exc.message,
                reason_code=exc.code,
            ),
            request,
            origin,
        )

    fallback: ActionOutcome | None = None
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            created_by_idx: dict[int, dict[str, Any]] = {}
            created_items_snap: list[dict[str, Any]] = []
            created_reminders_snap: list[dict[str, Any]] = []
            changes: list[ChangeLine] = []
            summaries: list[str] = []

            for idx, item in enumerate(prepared):
                if item["kind"] == "roadmap":
                    created = create_roadmap_item_in_transaction(
                        connection,
                        RoadmapItemCreate(
                            workspace_id=workspace_id,
                            title=item["title"],
                            description=item["description"],
                            item_type=item["item_type"],
                            priority=item["priority"],
                            cannot_start_before=item["cannot_start_before"],
                            must_finish_before=item["must_finish_before"],
                            done_when=item["done_when"],
                            notes=item["notes"],
                            created_by="assistant",
                        ),
                    )
                    created_by_idx[idx] = created
                    created_items_snap.append({"id": created["id"], "revision": created["revision"]})
                    summaries.append(f"Add roadmap item {created['title']}")
                    changes.append(
                        ChangeLine(
                            label=f"Roadmap item: {created['title']}",
                            before=None,
                            after=f"{created['item_type']} · {created['priority']} · {created['status']} (id: {created['id']})",
                        )
                    )
                    for field, label in (
                        ("description", "Description"),
                        ("cannot_start_before", "Cannot start before"),
                        ("must_finish_before", "Must finish before"),
                        ("done_when", "Done when"),
                        ("notes", "Notes"),
                    ):
                        if created.get(field):
                            changes.append(
                                ChangeLine(
                                    label=f"{created['title']} — {label}",
                                    before=None,
                                    after=str(created[field]),
                                )
                            )
                    changes.append(
                        ChangeLine(
                            label=f"{created['title']} — Origin",
                            before=None,
                            after=f"created_by={created['created_by']}",
                        )
                    )
                else:
                    linked_id: str | None = None
                    linked_title: str | None = None
                    if item["ref_mode"] == "index":
                        target = created_by_idx[int(item["ref_value"])]
                        linked_id = str(target["id"])
                        linked_title = str(target["title"])
                    elif item["ref_mode"] == "id":
                        linked_id = str(item["ref_value"])
                        row = connection.execute(
                            "SELECT id, title FROM roadmap_items WHERE workspace_id = ? AND id = ?",
                            (workspace_id, linked_id),
                        ).fetchone()
                        if row is None:
                            raise DevelopmentError("roadmap_item_not_found", "Referenced roadmap item was not found.")
                        linked_title = str(row["title"])
                    alloc = create_calendar_allocation_in_transaction(
                        connection,
                        CalendarAllocationCreate(
                            workspace_id=workspace_id,
                            roadmap_item_id=linked_id,
                            title=item["title"],
                            event_type="reminder",
                            start_local=item["start_local"],
                            end_local=item["end_local"],
                            timezone=item["timezone"],
                            all_day=item["all_day"],
                            description=item["description"],
                            created_by="assistant",
                        ),
                    )
                    created_reminders_snap.append({"id": alloc["id"], "revision": alloc["revision"]})
                    interval_text = _format_local_interval(
                        item["start_local"], item["end_local"], item["timezone"], item["all_day"]
                    )
                    summaries.append(f"Add reminder {alloc['title']}")
                    changes.append(
                        ChangeLine(
                            label=f"Reminder: {alloc['title']}",
                            before=None,
                            after=f"{interval_text} (id: {alloc['id']})",
                        )
                    )
                    if alloc.get("description"):
                        changes.append(
                            ChangeLine(
                                label=f"{alloc['title']} — Description",
                                before=None,
                                after=str(alloc["description"]),
                            )
                        )
                    if linked_id is not None:
                        changes.append(
                            ChangeLine(
                                label=f"{alloc['title']} — Linked roadmap item",
                                before=None,
                                after=f"{linked_title} ({linked_id})",
                            )
                        )
                    changes.append(
                        ChangeLine(
                            label=f"{alloc['title']} — Origin",
                            before=None,
                            after=f"created_by={alloc['created_by']}",
                        )
                    )

            outcome = wa_service._outcome(
                workspace_id,
                request,
                origin,
                "applied",
                "immediate",
                "; ".join(summaries)[:400] or "Development records saved",
                changes=changes,
            )
            outcome.undo_available = True
            outcome.result_revision = "1"
            snapshot = {
                "kind": "development_records",
                "created_items": created_items_snap,
                "created_reminders": created_reminders_snap,
            }
            wa_service._store(outcome, request, origin, connection=connection, undo_snapshot=snapshot)
            connection.commit()
            return outcome
        except DevelopmentError as exc:
            connection.rollback()
            fallback = wa_service._outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "Development record write refused.",
                reason=exc.message,
                reason_code=exc.code,
            )
        except Exception:
            connection.rollback()
            raise
    assert fallback is not None
    return wa_service._store(fallback, request, origin)


def _plain_number(text: str) -> str:
    """"5,5" is five and a half; "10,000" may be ten or ten thousand, and a wrong guess is a factor of a thousand."""
    if not re.fullmatch(r"[+-]?\d+([.,]\d+)?([eE][+-]?\d+)?", text):
        raise _RefusalError("invalid_value", "value must be one plain number, with a dot for the decimals and nothing else: "
                                             "a range or a doubt goes in the source or in an open question.")
    if re.match(r"[+-]?[1-9]\d{0,2},\d{3}($|[eE])", text):
        raise _RefusalError("ambiguous_value", f"\"{text}\" can be read in two ways: write it with a dot for the decimals and "
                                               "no separator for the thousands.")
    return text.replace(",", ".")


def _same_kind(unit: str, other: str) -> bool:
    if unit == other:
        return True
    try:
        return unit_registry().Unit(unit).dimensionality == unit_registry().Unit(other).dimensionality
    except Exception:  # noqa: BLE001 - a unit Pint does not know is no reason to refuse
        return True


def _write_value(connection: sqlite3.Connection, workspace_id: str, action: RecordValueAction) -> tuple[dict[str, Any], ChangeLine]:
    """One value per name: a new figure takes the place of the old one, which stays in the history and in Undo."""
    name, unit = _require_non_empty(action.name, "name"), _require_non_empty(action.unit, "unit")
    value = _plain_number(_require_non_empty(action.value, "value"))
    source, known_as = _clean_optional_text(action.source), action.known_as
    active = connection.execute(
        "SELECT * FROM parameters WHERE workspace_id = ? AND COALESCE(lifecycle_state, 'active') = 'active' "
        "AND status != 'proposed'", (workspace_id,)).fetchall()
    found = [row for row in active if str(row["name"]).strip().casefold() == name.casefold()]
    if len(found) != 1:
        found = [row for row in active if row["symbol"] and row["symbol"] == name] or found
    if len(found) > 1:
        kept = "; ".join(f"{row['symbol'] or '-'} = {row['value']} {row['unit']}" for row in found)
        raise _RefusalError("ambiguous_name", f"More than one value is called \"{name}\" ({kept}): give the symbol as the name.")
    prior = found[0] if found else None
    if prior is not None and not _same_kind(unit, str(prior["unit"])):
        raise _RefusalError("another_quantity", f"\"{prior['name']}\" is {prior['value']} {prior['unit']}: a quantity in {unit} "
                                                "is another one and needs its own name.")
    if prior is not None and (value, unit) == (prior["value"], prior["unit"]):  # the same figure: what is not said stays
        source, known_as = source or prior["source_ref"], known_as or prior["value_status"]
    source, known_as = source or f"said in the chat, {datetime.now().date().isoformat()}", known_as or "candidate"
    after = f"{value} {unit} ({known_as})"
    if prior is None:
        created = create_parameter(workspace_id, ParameterCreate(
            name=name, value=value, unit=unit, value_status=known_as, source_ref=source), connection)
        return ({"kind": "value_created", "id": created.id, "expected_updated_at": created.updated_at},
                ChangeLine(label=f"Value: {name}", before=None, after=after))
    fields: dict[str, Any] = {"value": value, "unit": unit, "value_status": known_as, "source_ref": source}
    if (value, unit) != (prior["value"], prior["unit"]):
        fields.update(value_min=None, value_max=None)  # the old bounds belonged to the old figure
    updated = update_parameter_in_transaction(connection, prior["id"], ParameterUpdate(
        workspace_id=workspace_id, expected_updated_at=prior["updated_at"], **fields))
    return ({"kind": "value_changed", "id": prior["id"], "expected_updated_at": updated.updated_at,
             "prior_updated_at": prior["updated_at"], "prior": {key: prior[key] for key in fields}},
            ChangeLine(label=f"Value: {prior['name']}", before=f"{prior['value']} {prior['unit']} ({prior['value_status']})",
                       after=after))


def _write_question(
    connection: sqlite3.Connection, workspace_id: str, action: OpenQuestionAction | CloseQuestionAction,
    decisions: dict[int, sqlite3.Row],
) -> tuple[dict[str, Any], ChangeLine]:
    if isinstance(action, OpenQuestionAction):
        title = _require_non_empty(action.title, "title")
        asked = connection.execute("SELECT title FROM design_questions WHERE workspace_id = ? AND status = 'open'",
                                   (workspace_id,)).fetchall()
        if title.casefold() in {str(row["title"]).strip().casefold() for row in asked}:
            raise _RefusalError("question_already_open", "This question is already open.")
        created = create_question(connection, workspace_id, title, _clean_optional_text(action.what_changes), commit=False)
        return ({"kind": "question_opened", "id": created["id"], "expected_updated_at": created["updated_at"]},
                ChangeLine(label="Open question", before=None, after=title))
    prior = get_question(connection, workspace_id, action.question_id.strip())
    if prior is None or prior["status"] != "open":
        raise _RefusalError("question_not_open", "No open question has this id: read them with jarvis_records_read.")
    decision_id: str | None = None
    if isinstance(action.decision, int) and not isinstance(action.decision, bool):
        if action.decision not in decisions:
            raise _RefusalError("invalid_decision", "decision must point to an earlier record_decision of the same request.")
        decision_id = str(decisions[action.decision]["id"])
    elif isinstance(action.decision, str) and action.decision.strip():
        decision_id = action.decision.strip()
        if connection.execute("SELECT 1 FROM decisions WHERE workspace_id = ? AND id = ?", (workspace_id, decision_id)).fetchone() is None:
            raise _RefusalError("invalid_decision", "The decision that answers the question was not found.")
    closed = update_question(connection, workspace_id, prior["id"], {
        "status": "closed", **({"linked_decision_id": decision_id} if decision_id else {})}, commit=False)
    return ({"kind": "question_closed", "id": prior["id"], "expected_updated_at": closed["updated_at"],
             "prior_updated_at": prior["updated_at"], "prior": {"linked_decision_id": prior["linked_decision_id"]}},
            ChangeLine(label=f"Question: {prior['title']}", before="open",
                       after="closed" + (f" by {_decision_title(connection, workspace_id, decision_id)}" if decision_id else "")))


def _undo_value_or_question(connection: sqlite3.Connection, workspace_id: str, op: dict[str, Any]) -> None:
    if op["kind"].startswith("requirement_"):
        from app.modules.workspace_actions.requirement_actions import undo

        undo(connection, op)
    elif op["kind"] == "value_created":
        transition_parameter_in_transaction(connection, op["id"], ParameterLifecycleCommand(
            workspace_id=workspace_id, action="delete", expected_lifecycle_state="active",
            expected_updated_at=op["expected_updated_at"], reason="undone"))
    elif op["kind"] == "value_changed":
        update_parameter_in_transaction(connection, op["id"], ParameterUpdate(
            workspace_id=workspace_id, expected_updated_at=op["expected_updated_at"], **op["prior"]),
            restore_updated_at=op["prior_updated_at"])  # so the change before this one can be taken back too
    else:
        current = get_question(connection, workspace_id, op["id"])
        if current is None or current["updated_at"] != op["expected_updated_at"]:
            raise ParameterLifecycleError("question_stale", "The question changed after this action.")
        update_question(connection, workspace_id, op["id"], {"status": "closed"} if op["kind"] == "question_opened"
                        else {"status": "open", **op["prior"]}, commit=False, restore_updated_at=op.get("prior_updated_at"))


def submit_decisions(workspace_id: str, request: ActionRequest, origin: ActionOrigin) -> ActionOutcome:
    from app.modules.workspace_actions import service as wa_service

    if records_has_secret(request):
        redacted = redact_records_request(request)
        return wa_service._store(
            wa_service._outcome(
                workspace_id,
                redacted,
                origin,
                "refused",
                "none",
                "Decision write refused.",
                reason="Secret-like content cannot be stored in project decisions.",
                reason_code="secret_detected",
            ),
            redacted,
            origin,
        )
    try:
        prepared = _validate_decision_actions(request, workspace_id)
    except _RefusalError as exc:
        return wa_service._store(
            wa_service._outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "Decision write refused.",
                reason=exc.message,
                reason_code=exc.code,
            ),
            request,
            origin,
        )

    fallback: ActionOutcome | None = None
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            ws_row = connection.execute("SELECT 1 FROM workspaces WHERE id = ?", (workspace_id,)).fetchone()
            if ws_row is None:
                raise _RefusalError("workspace_not_found", "Workspace was not found.")

            created_by_idx: dict[int, sqlite3.Row] = {}
            undo_ops: list[dict[str, Any]] = []
            changes: list[ChangeLine] = []
            summaries: list[str] = []

            for idx, item in enumerate(prepared):
                if item["kind"] == "set_requirement":
                    from app.modules.workspace_actions.requirement_actions import write

                    undo, change = write(connection, item["requirement"])
                    undo_ops.append(undo)
                    changes.append(change)
                    summaries.append(f"{change.label}: {change.after}")
                    continue
                if "action" in item:
                    if item["kind"] == "record_value":
                        undo, change = _write_value(connection, workspace_id, item["action"])
                    else:
                        undo, change = _write_question(connection, workspace_id, item["action"], created_by_idx)
                    undo_ops.append(undo)
                    changes.append(change)
                    summaries.append(f"{change.label}: {change.after}")
                    continue
                sup_id: str | None = None
                if item["sup_mode"] == "index":
                    sup_id = str(created_by_idx[int(item["sup_value"])]["id"])
                elif item["sup_mode"] == "id":
                    sup_id = str(item["sup_value"])

                if item["kind"] == "record_decision":
                    row = create_decision_in_transaction(
                        connection,
                        workspace_id,
                        DecisionCreate(
                            title=item["title"],
                            decision_text=item["decision_text"],
                            rationale=item["rationale"],
                            status="accepted",
                            origin="assistant",
                            source_ai_job_id=origin.ai_job_id,
                            ledger_state=item["ledger_state"],
                            ledger_reason=item["ledger_reason"],
                            reopen_condition=item["reopen_condition"],
                            superseded_by_decision_id=sup_id,
                        ),
                    )
                    created_by_idx[idx] = row
                    undo_ops.append(
                        {
                            "kind": "created",
                            "decision_id": str(row["id"]),
                            "expected_updated_at": str(row["updated_at"]),
                        }
                    )
                    summaries.append(f"Record decision {row['title']} ({row['ledger_state']})")
                    changes.append(
                        ChangeLine(
                            label=f"Decision: {row['title']}",
                            before=None,
                            after=f"{row['ledger_state']} · status={row['status']} (id: {row['id']})",
                        )
                    )
                    changes.append(
                        ChangeLine(
                            label=f"{row['title']} — Decision",
                            before=None,
                            after=str(row["decision_text"]),
                        )
                    )
                    if row["rationale"]:
                        changes.append(
                            ChangeLine(
                                label=f"{row['title']} — Rationale",
                                before=None,
                                after=str(row["rationale"]),
                            )
                        )
                    changes.append(
                        ChangeLine(
                            label=f"{row['title']} — Ledger state",
                            before=None,
                            after=str(row["ledger_state"]),
                        )
                    )
                    if row["ledger_reason"]:
                        changes.append(
                            ChangeLine(
                                label=f"{row['title']} — Ledger reason",
                                before=None,
                                after=str(row["ledger_reason"]),
                            )
                        )
                    if row["reopen_condition"]:
                        changes.append(
                            ChangeLine(
                                label=f"{row['title']} — Reopen condition",
                                before=None,
                                after=str(row["reopen_condition"]),
                            )
                        )
                    if row["superseded_by_decision_id"]:
                        changes.append(
                            ChangeLine(
                                label=f"{row['title']} — Superseded by",
                                before=None,
                                after=_decision_title(connection, workspace_id, str(row["superseded_by_decision_id"])),
                            )
                        )
                else:
                    decision_id = item["decision_id"]
                    prior = connection.execute(
                        "SELECT * FROM decisions WHERE id = ? AND workspace_id = ?",
                        (decision_id, workspace_id),
                    ).fetchone()
                    if prior is None:
                        raise _RefusalError("decision_not_found", f"Decision {decision_id} was not found.")
                    if str(prior["basis_lifecycle_state"]) != "active":
                        raise _RefusalError("decision_not_active", "Only an active decision can change ledger state.")
                    if str(prior["updated_at"]) != item["expected_updated_at"]:
                        raise _StaleError(
                            f"Decision '{prior['title']}' changed since it was read; refresh and retry."
                        )
                    updated = update_decision_in_transaction(
                        connection,
                        decision_id,
                        DecisionProjectUpdate(
                            workspace_id=workspace_id,
                            expected_updated_at=item["expected_updated_at"],
                            ledger_state=item["ledger_state"],
                            ledger_reason=item["ledger_reason"],
                            reopen_condition=item["reopen_condition"],
                            superseded_by_decision_id=sup_id,
                        ),
                    )
                    undo_ops.append(
                        {
                            "kind": "updated",
                            "decision_id": str(updated["id"]),
                            "expected_updated_at": str(updated["updated_at"]),
                            "prior_updated_at": str(prior["updated_at"]),
                            "prior": {
                                "ledger_state": prior["ledger_state"],
                                "ledger_reason": prior["ledger_reason"],
                                "reopen_condition": prior["reopen_condition"],
                                "superseded_by_decision_id": prior["superseded_by_decision_id"],
                            },
                        }
                    )
                    before_state = str(prior["ledger_state"] or "none")
                    after_state = str(updated["ledger_state"])
                    summaries.append(f"Set {updated['title']} ledger state to {after_state}")
                    changes.append(
                        ChangeLine(
                            label=f"Decision: {updated['title']} — Ledger state",
                            before=before_state,
                            after=after_state,
                        )
                    )
                    if prior["ledger_reason"] or updated["ledger_reason"]:
                        changes.append(
                            ChangeLine(
                                label=f"{updated['title']} — Ledger reason",
                                before=str(prior["ledger_reason"]) if prior["ledger_reason"] else None,
                                after=str(updated["ledger_reason"]) if updated["ledger_reason"] else None,
                            )
                        )
                    if prior["reopen_condition"] or updated["reopen_condition"]:
                        changes.append(
                            ChangeLine(
                                label=f"{updated['title']} — Reopen condition",
                                before=str(prior["reopen_condition"]) if prior["reopen_condition"] else None,
                                after=str(updated["reopen_condition"]) if updated["reopen_condition"] else None,
                            )
                        )
                    if prior["superseded_by_decision_id"] or updated["superseded_by_decision_id"]:
                        changes.append(
                            ChangeLine(
                                label=f"{updated['title']} — Superseded by",
                                before=_decision_title(connection, workspace_id, prior["superseded_by_decision_id"]),
                                after=_decision_title(connection, workspace_id, updated["superseded_by_decision_id"]),
                            )
                        )

            outcome = wa_service._outcome(
                workspace_id,
                request,
                origin,
                "applied",
                "immediate",
                "; ".join(summaries)[:400] or "Project decisions updated",
                changes=changes,
            )
            outcome.undo_available = True
            outcome.result_revision = "1"
            snapshot = {"kind": "decision_records", "ops": undo_ops}
            wa_service._store(outcome, request, origin, connection=connection, undo_snapshot=snapshot)
            connection.commit()
            return outcome
        except _StaleError as exc:
            connection.rollback()
            fallback = wa_service._outcome(
                workspace_id,
                request,
                origin,
                "stale",
                "none",
                "Decision changed since it was read; refresh and retry.",
                reason=exc.message,
                reason_code="stale",
            )
        except ParameterLifecycleError as exc:
            connection.rollback()
            reason = ("Computed results use this value: replace it from Project, where they are marked to be reviewed."
                      if "dependents" in exc.code else exc.message)
            fallback = wa_service._outcome(workspace_id, request, origin, "refused", "none", "Value not changed.",
                                           reason=reason, reason_code=exc.code)
        except _RefusalError as exc:
            connection.rollback()
            fallback = wa_service._outcome(
                workspace_id,
                request,
                origin,
                "refused",
                "none",
                "Decision write refused.",
                reason=exc.message,
                reason_code=exc.code,
            )
        except ProjectKnowledgeOwnerError as exc:
            connection.rollback()
            is_stale = exc.code == "owner_stale"
            fallback = wa_service._outcome(
                workspace_id,
                request,
                origin,
                "stale" if is_stale else "refused",
                "none",
                "Decision changed since it was read; refresh and retry." if is_stale else "Decision write refused.",
                reason=exc.message,
                reason_code="stale" if is_stale else exc.code,
            )
        except Exception:
            connection.rollback()
            raise
    assert fallback is not None
    return wa_service._store(fallback, request, origin)


def undo_development(workspace_id: str, outcome: ActionOutcome, row: sqlite3.Row) -> ActionOutcome:
    from app.modules.workspace_actions import service as wa_service

    raw_snapshot = row["undo_snapshot_json"]
    if not raw_snapshot:
        raise wa_service.ActionError("undo_unavailable", "Development undo snapshot is unavailable.", 409)
    snapshot = json.loads(raw_snapshot)
    if snapshot.get("kind") != "development_records":
        raise wa_service.ActionError("undo_unavailable", "Development undo snapshot is invalid.", 409)
    origin = ActionOrigin.model_validate_json(row["origin_json"])
    actor = wa_service._actor(origin)
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise wa_service.ActionError("undo_unavailable", "This action is already being undone.", 409)
            for rem in reversed(snapshot.get("created_reminders", [])):
                delete_calendar_allocation_in_transaction(
                    connection, workspace_id, str(rem["id"]), int(rem["revision"]), actor
                )
            for item in reversed(snapshot.get("created_items", [])):
                delete_roadmap_item_in_transaction(
                    connection, workspace_id, str(item["id"]), int(item["revision"]), actor
                )
            outcome.state = "undone"
            outcome.undo_available = False
            wa_service._save_outcome(outcome, connection=connection)
            connection.commit()
            return outcome
        except wa_service.ActionError:
            raise
        except DevelopmentError as exc:
            connection.rollback()
            stale_codes = {
                "roadmap_item_stale",
                "calendar_allocation_stale",
                "roadmap_item_not_found",
                "calendar_allocation_not_found",
            }
            if exc.code in stale_codes:
                wa_service._finalize_stale_undo(outcome, exc.message)
                raise wa_service.ActionError("stale", exc.message, 409) from exc
            raise wa_service.ActionError("undo_conflict", exc.message, 409) from exc
        except sqlite3.Error:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise wa_service.ActionError("undo_failed", str(exc)[:500], 409) from exc


def undo_decisions(workspace_id: str, outcome: ActionOutcome, row: sqlite3.Row) -> ActionOutcome:
    from app.modules.workspace_actions import service as wa_service

    raw_snapshot = row["undo_snapshot_json"]
    if not raw_snapshot:
        raise wa_service.ActionError("undo_unavailable", "Decisions undo snapshot is unavailable.", 409)
    snapshot = json.loads(raw_snapshot)
    if snapshot.get("kind") != "decision_records":
        raise wa_service.ActionError("undo_unavailable", "Decisions undo snapshot is invalid.", 409)
    ops: list[dict[str, Any]] = list(snapshot.get("ops") or [])
    retiring_ids = {str(op["decision_id"]) for op in ops if op.get("kind") == "created"}

    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            claimed = connection.execute(
                "UPDATE workspace_actions SET state='undoing' WHERE id=? AND workspace_id=? AND state='applied'",
                (outcome.action_id, workspace_id),
            ).rowcount == 1
            if not claimed:
                connection.rollback()
                raise wa_service.ActionError("undo_unavailable", "This action is already being undone.", 409)
            for op in reversed(ops):
                if "decision_id" not in op:
                    _undo_value_or_question(connection, workspace_id, op)
                    continue
                decision_id = str(op["decision_id"])
                expected_updated_at = str(op["expected_updated_at"])
                if op["kind"] == "updated":
                    prior = op["prior"]
                    update_decision_in_transaction(
                        connection,
                        decision_id,
                        DecisionProjectUpdate(
                            workspace_id=workspace_id,
                            expected_updated_at=expected_updated_at,
                            ledger_state=prior.get("ledger_state"),
                            ledger_reason=prior.get("ledger_reason"),
                            reopen_condition=prior.get("reopen_condition"),
                            superseded_by_decision_id=prior.get("superseded_by_decision_id"),
                        ),
                        restore_updated_at=str(op["prior_updated_at"]),
                    )
                elif op["kind"] == "created":
                    ext_sup = connection.execute(
                        "SELECT id, title FROM decisions WHERE workspace_id = ? AND superseded_by_decision_id = ? AND COALESCE(basis_lifecycle_state, 'active') = 'active'",
                        (workspace_id, decision_id),
                    ).fetchone()
                    if ext_sup is not None and str(ext_sup["id"]) not in retiring_ids:
                        raise ProjectKnowledgeOwnerError(
                            "decision_undo_blocked",
                            f"Decision is referenced as superseded_by by active decision '{ext_sup['title']}'.",
                        )
                    ext_var = connection.execute(
                        "SELECT id, name FROM design_variables WHERE workspace_id = ? AND decision_id = ? AND lifecycle_state = 'live'",
                        (workspace_id, decision_id),
                    ).fetchone()
                    if ext_var is not None:
                        raise ProjectKnowledgeOwnerError(
                            "decision_undo_blocked",
                            f"Decision is linked to live design variable '{ext_var['name']}'.",
                        )
                    retire_decision_in_transaction(
                        connection,
                        decision_id,
                        workspace_id=workspace_id,
                        expected_updated_at=expected_updated_at,
                    )
            outcome.state = "undone"
            outcome.undo_available = False
            wa_service._save_outcome(outcome, connection=connection)
            connection.commit()
            return outcome
        except wa_service.ActionError:
            raise
        except (ProjectKnowledgeOwnerError, ParameterLifecycleError) as exc:
            connection.rollback()
            if exc.code in {"owner_stale", "owner_not_found", "decision_not_active", "parameter_stale", "question_stale"}:
                wa_service._finalize_stale_undo(outcome, exc.message)
                raise wa_service.ActionError("stale", exc.message, 409) from exc
            raise wa_service.ActionError("undo_conflict", exc.message, 409) from exc
        except sqlite3.Error:
            connection.rollback()
            raise
        except Exception as exc:
            connection.rollback()
            raise wa_service.ActionError("undo_failed", str(exc)[:500], 409) from exc
