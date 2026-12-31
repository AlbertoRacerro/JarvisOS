from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from app.core.database import open_sqlite_connection
from app.modules.events.service import utc_now


class SimulatedConversationNotFoundError(LookupError):
    """Raised when a simulated conversation id does not exist or is outside the requested workspace."""


class SimulatedConversationValidationError(ValueError):
    """Raised when simulated conversation input is invalid."""


class SimulatedConversationConflictError(RuntimeError):
    """Raised when re-importing an existing external_id with a different snapshot or workspace scope."""


class SimulatedTurnInput(BaseModel):
    turn_index: int | None = Field(default=None, ge=0)
    speaker: Literal["supervisor_sim", "assistant"]
    content: str
    elapsed_ms: int | None = Field(default=None, ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    tokens_per_second: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    tools_used: list[Any] = Field(default_factory=list)
    raw_usage: dict[str, Any] | None = None
    created_at: str | None = None

    @field_validator(
        "turn_index",
        "elapsed_ms",
        "input_tokens",
        "output_tokens",
        "tokens_per_second",
        mode="before",
    )
    @classmethod
    def _reject_bool_numbers(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("numeric field must not be a boolean")
        return value


class SimulatedConversationImport(BaseModel):
    external_id: str | None = None
    workspace_id: str | None = None
    title: str
    subject: str | None = None
    branch_ref: str | None = None
    model_id: str | None = None
    simulator_model: str | None = None
    status: str = "completed"
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None
    turns: list[SimulatedTurnInput] = Field(default_factory=list)


class SimulatedConversationFeedbackCreate(BaseModel):
    turn_index: int | None = Field(default=None, ge=0)
    author: str = "maintainer"
    verdict: str | None = None
    note: str

    @field_validator("turn_index", mode="before")
    @classmethod
    def _reject_bool_turn_index(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("turn_index must not be a boolean")
        return value


class SimulatedConversationTurnRead(BaseModel):
    id: str
    conversation_id: str
    turn_index: int
    speaker: Literal["supervisor_sim", "assistant"]
    content: str
    elapsed_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    tokens_per_second: float | None = None
    tools_used: list[Any] = Field(default_factory=list)
    raw_usage: dict[str, Any] | None = None
    created_at: str


class SimulatedConversationFeedbackRead(BaseModel):
    id: str
    conversation_id: str
    turn_id: str | None = None
    turn_index: int | None = None
    author: str
    verdict: str | None = None
    note: str
    created_at: str


class SimulatedConversationSummary(BaseModel):
    id: str
    external_id: str | None = None
    workspace_id: str | None = None
    title: str
    subject: str | None = None
    branch_ref: str | None = None
    model_id: str | None = None
    simulator_model: str | None = None
    status: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    turn_count: int
    feedback_count: int
    created_at: str
    updated_at: str


class SimulatedConversationDetail(BaseModel):
    id: str
    external_id: str | None = None
    workspace_id: str | None = None
    title: str
    subject: str | None = None
    branch_ref: str | None = None
    model_id: str | None = None
    simulator_model: str | None = None
    status: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    turn_count: int
    feedback_count: int
    created_at: str
    updated_at: str
    turns: list[SimulatedConversationTurnRead] = Field(default_factory=list)
    feedback: list[SimulatedConversationFeedbackRead] = Field(default_factory=list)


@dataclass(frozen=True)
class _NormalizedTurn:
    turn_index: int
    speaker: Literal["supervisor_sim", "assistant"]
    content: str
    elapsed_ms: int | None
    input_tokens: int | None
    output_tokens: int | None
    tokens_per_second: float | None
    tools_used_json: str
    raw_usage_json: str | None
    created_at: str | None


def _normalize_optional_workspace_id(workspace_id: str | None) -> str | None:
    if workspace_id is None:
        return None
    normalized = workspace_id.strip()
    if not normalized:
        raise SimulatedConversationValidationError("workspace_id must not be empty")
    return normalized


def _normalize_optional_external_id(external_id: str | None) -> str | None:
    if external_id is None:
        return None
    normalized = external_id.strip()
    if not normalized:
        raise SimulatedConversationValidationError("external_id must not be empty")
    return normalized


def _dump_canonical_json(value: Any, *, field_name: str) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise SimulatedConversationValidationError(
            f"{field_name} must be valid finite JSON: {exc}"
        ) from exc


def _canonicalize_stored_json(raw: str | None, *, fallback: str) -> str:
    if not raw:
        return fallback
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    return json.dumps(parsed, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _decode_json_object(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _decode_json_list(raw: str | None) -> list[Any]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except json.JSONDecodeError:
        return []


def _float_values_equal(left: float | None, right: float | None) -> bool:
    if left is None or right is None:
        return left is None and right is None
    return float(left) == float(right)


def _row_to_summary(row: sqlite3.Row) -> SimulatedConversationSummary:
    return SimulatedConversationSummary(
        id=str(row["id"]),
        external_id=row["external_id"],
        workspace_id=row["workspace_id"],
        title=str(row["title"]),
        subject=row["subject"],
        branch_ref=row["branch_ref"],
        model_id=row["model_id"],
        simulator_model=row["simulator_model"],
        status=str(row["status"]),
        metadata=_decode_json_object(row["metadata_json"]),
        turn_count=int(row["turn_count"]),
        feedback_count=int(row["feedback_count"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_turn(row: sqlite3.Row) -> SimulatedConversationTurnRead:
    raw_usage = _decode_json_object(row["raw_usage_json"]) if row["raw_usage_json"] is not None else None
    return SimulatedConversationTurnRead(
        id=str(row["id"]),
        conversation_id=str(row["conversation_id"]),
        turn_index=int(row["turn_index"]),
        speaker=row["speaker"],
        content=str(row["content"]),
        elapsed_ms=row["elapsed_ms"],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        tokens_per_second=row["tokens_per_second"],
        tools_used=_decode_json_list(row["tools_used_json"]),
        raw_usage=raw_usage,
        created_at=str(row["created_at"]),
    )


def _row_to_feedback(row: sqlite3.Row) -> SimulatedConversationFeedbackRead:
    return SimulatedConversationFeedbackRead(
        id=str(row["id"]),
        conversation_id=str(row["conversation_id"]),
        turn_id=row["turn_id"],
        turn_index=row["turn_index"],
        author=str(row["author"]),
        verdict=row["verdict"],
        note=str(row["note"]),
        created_at=str(row["created_at"]),
    )


def _check_workspace_scope(
    *,
    conversation_id: str,
    stored_workspace_id: str | None,
    requested_workspace_id: str | None,
) -> None:
    # Global records (workspace_id IS NULL) are intentionally visible from any workspace view.
    if requested_workspace_id is None or stored_workspace_id is None:
        return
    if stored_workspace_id != requested_workspace_id:
        raise SimulatedConversationNotFoundError(
            f"Simulated conversation not found in workspace {requested_workspace_id}: {conversation_id}"
        )


def _assert_immutable_snapshot_matches(
    *,
    existing_row: sqlite3.Row,
    existing_turns: list[sqlite3.Row],
    external_id: str,
    workspace_id: str | None,
    title: str,
    subject: str | None,
    branch_ref: str | None,
    model_id: str | None,
    simulator_model: str | None,
    status: str,
    metadata_json: str,
    created_at: str | None,
    updated_at: str | None,
    normalized_turns: list[_NormalizedTurn],
) -> None:
    if existing_row["workspace_id"] != workspace_id:
        raise SimulatedConversationConflictError(
            f"Simulated conversation external_id '{external_id}' already exists in a different workspace scope"
        )

    existing_metadata = _canonicalize_stored_json(existing_row["metadata_json"], fallback="{}")
    if (
        str(existing_row["title"]) != title
        or existing_row["subject"] != subject
        or existing_row["branch_ref"] != branch_ref
        or existing_row["model_id"] != model_id
        or existing_row["simulator_model"] != simulator_model
        or str(existing_row["status"]) != status
        or existing_metadata != metadata_json
        or (created_at is not None and str(existing_row["created_at"]) != created_at)
        or (updated_at is not None and str(existing_row["updated_at"]) != updated_at)
    ):
        raise SimulatedConversationConflictError(
            f"Simulated conversation external_id '{external_id}' is immutable and differs from the stored snapshot"
        )

    if len(existing_turns) != len(normalized_turns):
        raise SimulatedConversationConflictError(
            f"Simulated conversation external_id '{external_id}' is immutable and its turn count differs from the stored snapshot"
        )

    for stored_turn, incoming_turn in zip(existing_turns, normalized_turns, strict=True):
        stored_tools = _canonicalize_stored_json(stored_turn["tools_used_json"], fallback="[]")
        stored_raw_usage = (
            _canonicalize_stored_json(stored_turn["raw_usage_json"], fallback="{}")
            if stored_turn["raw_usage_json"] is not None
            else None
        )
        if (
            int(stored_turn["turn_index"]) != incoming_turn.turn_index
            or str(stored_turn["speaker"]) != incoming_turn.speaker
            or str(stored_turn["content"]) != incoming_turn.content
            or stored_turn["elapsed_ms"] != incoming_turn.elapsed_ms
            or stored_turn["input_tokens"] != incoming_turn.input_tokens
            or stored_turn["output_tokens"] != incoming_turn.output_tokens
            or not _float_values_equal(stored_turn["tokens_per_second"], incoming_turn.tokens_per_second)
            or stored_tools != incoming_turn.tools_used_json
            or stored_raw_usage != incoming_turn.raw_usage_json
            or (
                incoming_turn.created_at is not None
                and str(stored_turn["created_at"]) != incoming_turn.created_at
            )
        ):
            raise SimulatedConversationConflictError(
                f"Simulated conversation external_id '{external_id}' is immutable and turn {incoming_turn.turn_index} differs from the stored snapshot"
            )


def _get_detail_in_connection(
    connection: sqlite3.Connection,
    conversation_id: str,
    *,
    workspace_id: str | None = None,
) -> SimulatedConversationDetail:
    row = connection.execute(
        """
        SELECT
            c.id, c.external_id, c.workspace_id, c.title, c.subject,
            c.branch_ref, c.model_id, c.simulator_model, c.status,
            c.metadata_json, c.created_at, c.updated_at,
            (SELECT COUNT(*) FROM simulated_conversation_turns t WHERE t.conversation_id = c.id) AS turn_count,
            (SELECT COUNT(*) FROM simulated_conversation_feedback f WHERE f.conversation_id = c.id) AS feedback_count
        FROM simulated_conversations c
        WHERE c.id = ?
        """,
        (conversation_id,),
    ).fetchone()
    if row is None:
        raise SimulatedConversationNotFoundError(f"Simulated conversation not found: {conversation_id}")
    _check_workspace_scope(
        conversation_id=conversation_id,
        stored_workspace_id=row["workspace_id"],
        requested_workspace_id=workspace_id,
    )

    turn_rows = connection.execute(
        """
        SELECT id, conversation_id, turn_index, speaker, content,
               elapsed_ms, input_tokens, output_tokens, tokens_per_second,
               tools_used_json, raw_usage_json, created_at
        FROM simulated_conversation_turns
        WHERE conversation_id = ?
        ORDER BY turn_index ASC
        """,
        (conversation_id,),
    ).fetchall()

    feedback_rows = connection.execute(
        """
        SELECT id, conversation_id, turn_id, turn_index, author, verdict, note, created_at
        FROM simulated_conversation_feedback
        WHERE conversation_id = ?
        ORDER BY created_at ASC, rowid ASC
        """,
        (conversation_id,),
    ).fetchall()

    return SimulatedConversationDetail(
        id=str(row["id"]),
        external_id=row["external_id"],
        workspace_id=row["workspace_id"],
        title=str(row["title"]),
        subject=row["subject"],
        branch_ref=row["branch_ref"],
        model_id=row["model_id"],
        simulator_model=row["simulator_model"],
        status=str(row["status"]),
        metadata=_decode_json_object(row["metadata_json"]),
        turn_count=int(row["turn_count"]),
        feedback_count=int(row["feedback_count"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        turns=[_row_to_turn(turn_row) for turn_row in turn_rows],
        feedback=[_row_to_feedback(fb_row) for fb_row in feedback_rows],
    )


def list_simulated_conversations(workspace_id: str | None = None) -> list[SimulatedConversationSummary]:
    normalized_workspace_id = _normalize_optional_workspace_id(workspace_id)
    with open_sqlite_connection(read_only=True) as connection:
        if normalized_workspace_id is not None:
            rows = connection.execute(
                """
                SELECT
                    c.id, c.external_id, c.workspace_id, c.title, c.subject,
                    c.branch_ref, c.model_id, c.simulator_model, c.status,
                    c.metadata_json, c.created_at, c.updated_at,
                    (SELECT COUNT(*) FROM simulated_conversation_turns t WHERE t.conversation_id = c.id) AS turn_count,
                    (SELECT COUNT(*) FROM simulated_conversation_feedback f WHERE f.conversation_id = c.id) AS feedback_count
                FROM simulated_conversations c
                WHERE c.workspace_id = ? OR c.workspace_id IS NULL
                ORDER BY c.updated_at DESC, c.id ASC
                """,
                (normalized_workspace_id,),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT
                    c.id, c.external_id, c.workspace_id, c.title, c.subject,
                    c.branch_ref, c.model_id, c.simulator_model, c.status,
                    c.metadata_json, c.created_at, c.updated_at,
                    (SELECT COUNT(*) FROM simulated_conversation_turns t WHERE t.conversation_id = c.id) AS turn_count,
                    (SELECT COUNT(*) FROM simulated_conversation_feedback f WHERE f.conversation_id = c.id) AS feedback_count
                FROM simulated_conversations c
                ORDER BY c.updated_at DESC, c.id ASC
                """
            ).fetchall()
    return [_row_to_summary(row) for row in rows]


def get_simulated_conversation(
    conversation_id: str,
    *,
    workspace_id: str | None = None,
) -> SimulatedConversationDetail:
    normalized_workspace_id = _normalize_optional_workspace_id(workspace_id)
    with open_sqlite_connection(read_only=True) as connection:
        return _get_detail_in_connection(
            connection,
            conversation_id,
            workspace_id=normalized_workspace_id,
        )


def import_simulated_conversation(payload: SimulatedConversationImport) -> SimulatedConversationDetail:
    """Import an immutable simulated conversation snapshot.

    Each call without ``external_id`` creates a distinct record. When ``external_id`` is
    provided, writes are serialized with ``BEGIN IMMEDIATE``: an identical retry returns
    the stored snapshot without modifying or replacing rows, and any changed field, turn,
    or ``workspace_id`` raises ``SimulatedConversationConflictError`` (HTTP 409) even
    before the first feedback record exists.
    """
    title = payload.title.strip()
    if not title:
        raise SimulatedConversationValidationError("title must not be empty")
    status = payload.status.strip()
    if not status:
        raise SimulatedConversationValidationError("status must not be empty")

    external_id = _normalize_optional_external_id(payload.external_id)
    workspace_id = _normalize_optional_workspace_id(payload.workspace_id)
    metadata_json = _dump_canonical_json(payload.metadata, field_name="metadata")

    normalized_turns: list[_NormalizedTurn] = []
    seen_indices: set[int] = set()
    for pos, turn in enumerate(payload.turns):
        idx = pos if turn.turn_index is None else turn.turn_index
        if idx < 0:
            raise SimulatedConversationValidationError("turn_index must be >= 0")
        if idx in seen_indices:
            raise SimulatedConversationValidationError(f"Duplicate turn_index: {idx}")
        seen_indices.add(idx)
        tps = None if turn.tokens_per_second is None else (0.0 if turn.tokens_per_second == 0 else float(turn.tokens_per_second))
        tools_json = _dump_canonical_json(turn.tools_used, field_name=f"turns[{pos}].tools_used")
        raw_usage_json = (
            _dump_canonical_json(turn.raw_usage, field_name=f"turns[{pos}].raw_usage")
            if turn.raw_usage is not None
            else None
        )
        normalized_turns.append(
            _NormalizedTurn(
                turn_index=idx,
                speaker=turn.speaker,
                content=turn.content,
                elapsed_ms=turn.elapsed_ms,
                input_tokens=turn.input_tokens,
                output_tokens=turn.output_tokens,
                tokens_per_second=tps,
                tools_used_json=tools_json,
                raw_usage_json=raw_usage_json,
                created_at=turn.created_at,
            )
        )
    normalized_turns.sort(key=lambda item: item.turn_index)

    now = utc_now()
    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            if workspace_id is not None:
                ws_row = connection.execute(
                    "SELECT 1 FROM workspaces WHERE id = ?",
                    (workspace_id,),
                ).fetchone()
                if ws_row is None:
                    raise SimulatedConversationValidationError(f"Unknown workspace_id: {workspace_id}")

            existing_row = None
            if external_id is not None:
                existing_row = connection.execute(
                    """
                    SELECT id, external_id, workspace_id, title, subject,
                           branch_ref, model_id, simulator_model, status,
                           metadata_json, created_at, updated_at
                    FROM simulated_conversations
                    WHERE external_id = ?
                    """,
                    (external_id,),
                ).fetchone()

            if existing_row is not None and external_id is not None:
                conversation_id = str(existing_row["id"])
                existing_turns = connection.execute(
                    """
                    SELECT id, turn_index, speaker, content,
                           elapsed_ms, input_tokens, output_tokens, tokens_per_second,
                           tools_used_json, raw_usage_json, created_at
                    FROM simulated_conversation_turns
                    WHERE conversation_id = ?
                    ORDER BY turn_index ASC
                    """,
                    (conversation_id,),
                ).fetchall()
                _assert_immutable_snapshot_matches(
                    existing_row=existing_row,
                    existing_turns=existing_turns,
                    external_id=external_id,
                    workspace_id=workspace_id,
                    title=title,
                    subject=payload.subject,
                    branch_ref=payload.branch_ref,
                    model_id=payload.model_id,
                    simulator_model=payload.simulator_model,
                    status=status,
                    metadata_json=metadata_json,
                    created_at=payload.created_at,
                    updated_at=payload.updated_at,
                    normalized_turns=normalized_turns,
                )
                detail = _get_detail_in_connection(connection, conversation_id)
                connection.commit()
                return detail

            conversation_id = f"simconv_{uuid4().hex}"
            created_at = payload.created_at or now
            updated_at = payload.updated_at or now
            connection.execute(
                """
                INSERT INTO simulated_conversations (
                    id, external_id, workspace_id, title, subject,
                    branch_ref, model_id, simulator_model, status,
                    metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id,
                    external_id,
                    workspace_id,
                    title,
                    payload.subject,
                    payload.branch_ref,
                    payload.model_id,
                    payload.simulator_model,
                    status,
                    metadata_json,
                    created_at,
                    updated_at,
                ),
            )

            for normalized_turn in normalized_turns:
                turn_id = f"simturn_{uuid4().hex}"
                connection.execute(
                    """
                    INSERT INTO simulated_conversation_turns (
                        id, conversation_id, turn_index, speaker, content,
                        elapsed_ms, input_tokens, output_tokens, tokens_per_second,
                        tools_used_json, raw_usage_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        turn_id,
                        conversation_id,
                        normalized_turn.turn_index,
                        normalized_turn.speaker,
                        normalized_turn.content,
                        normalized_turn.elapsed_ms,
                        normalized_turn.input_tokens,
                        normalized_turn.output_tokens,
                        normalized_turn.tokens_per_second,
                        normalized_turn.tools_used_json,
                        normalized_turn.raw_usage_json,
                        normalized_turn.created_at or now,
                    ),
                )

            detail = _get_detail_in_connection(connection, conversation_id)
            connection.commit()
            return detail
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise


def list_simulated_conversation_feedback(
    conversation_id: str,
    *,
    workspace_id: str | None = None,
) -> list[SimulatedConversationFeedbackRead]:
    normalized_workspace_id = _normalize_optional_workspace_id(workspace_id)
    with open_sqlite_connection(read_only=True) as connection:
        conv_row = connection.execute(
            "SELECT workspace_id FROM simulated_conversations WHERE id = ?",
            (conversation_id,),
        ).fetchone()
        if conv_row is None:
            raise SimulatedConversationNotFoundError(f"Simulated conversation not found: {conversation_id}")
        _check_workspace_scope(
            conversation_id=conversation_id,
            stored_workspace_id=conv_row["workspace_id"],
            requested_workspace_id=normalized_workspace_id,
        )
        rows = connection.execute(
            """
            SELECT id, conversation_id, turn_id, turn_index, author, verdict, note, created_at
            FROM simulated_conversation_feedback
            WHERE conversation_id = ?
            ORDER BY created_at ASC, rowid ASC
            """,
            (conversation_id,),
        ).fetchall()
    return [_row_to_feedback(row) for row in rows]


def add_simulated_conversation_feedback(
    conversation_id: str,
    payload: SimulatedConversationFeedbackCreate,
    *,
    workspace_id: str | None = None,
) -> SimulatedConversationFeedbackRead:
    normalized_workspace_id = _normalize_optional_workspace_id(workspace_id)
    note = payload.note.strip()
    if not note:
        raise SimulatedConversationValidationError("note must not be empty")
    author = payload.author.strip() or "maintainer"
    verdict = payload.verdict.strip() if payload.verdict and payload.verdict.strip() else None
    feedback_id = f"simfb_{uuid4().hex}"
    now = utc_now()

    with open_sqlite_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            conv_row = connection.execute(
                "SELECT workspace_id FROM simulated_conversations WHERE id = ?",
                (conversation_id,),
            ).fetchone()
            if conv_row is None:
                raise SimulatedConversationNotFoundError(f"Simulated conversation not found: {conversation_id}")
            _check_workspace_scope(
                conversation_id=conversation_id,
                stored_workspace_id=conv_row["workspace_id"],
                requested_workspace_id=normalized_workspace_id,
            )

            turn_id: str | None = None
            if payload.turn_index is not None:
                if payload.turn_index < 0:
                    raise SimulatedConversationValidationError("turn_index must be non-negative")
                turn_row = connection.execute(
                    "SELECT id FROM simulated_conversation_turns WHERE conversation_id = ? AND turn_index = ?",
                    (conversation_id, payload.turn_index),
                ).fetchone()
                if turn_row is None:
                    raise SimulatedConversationValidationError(
                        f"turn_index {payload.turn_index} does not exist in simulated conversation {conversation_id}"
                    )
                turn_id = str(turn_row["id"])

            connection.execute(
                """
                INSERT INTO simulated_conversation_feedback (
                    id, conversation_id, turn_id, turn_index, author, verdict, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (feedback_id, conversation_id, turn_id, payload.turn_index, author, verdict, note, now),
            )
            row = connection.execute(
                """
                SELECT id, conversation_id, turn_id, turn_index, author, verdict, note, created_at
                FROM simulated_conversation_feedback
                WHERE id = ?
                """,
                (feedback_id,),
            ).fetchone()
            connection.commit()
            return _row_to_feedback(row)
        except Exception:
            if connection.in_transaction:
                connection.rollback()
            raise
