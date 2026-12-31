from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from app.core.database import open_sqlite_connection
from app.modules.events.service import utc_now


class SimulatedConversationNotFoundError(LookupError):
    """Raised when a simulated conversation id does not exist."""


class SimulatedConversationValidationError(ValueError):
    """Raised when simulated conversation input is invalid."""


class SimulatedTurnInput(BaseModel):
    turn_index: int | None = None
    speaker: Literal["supervisor_sim", "assistant"]
    content: str
    elapsed_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    tokens_per_second: float | None = None
    tools_used: list[Any] = Field(default_factory=list)
    raw_usage: dict[str, Any] | None = None
    created_at: str | None = None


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
    turn_index: int | None = None
    author: str = "maintainer"
    verdict: str | None = None
    note: str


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
    raw_usage = _decode_json_object(row["raw_usage_json"]) if row["raw_usage_json"] else None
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
        turn_index=row["turn_index"],
        author=str(row["author"]),
        verdict=row["verdict"],
        note=str(row["note"]),
        created_at=str(row["created_at"]),
    )


def _get_detail_in_connection(
    connection: sqlite3.Connection, conversation_id: str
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
        SELECT id, conversation_id, turn_index, author, verdict, note, created_at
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
    with open_sqlite_connection(read_only=True) as connection:
        if workspace_id is not None and workspace_id.strip():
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
                (workspace_id.strip(),),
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


def get_simulated_conversation(conversation_id: str) -> SimulatedConversationDetail:
    with open_sqlite_connection(read_only=True) as connection:
        return _get_detail_in_connection(connection, conversation_id)


def import_simulated_conversation(payload: SimulatedConversationImport) -> SimulatedConversationDetail:
    title = payload.title.strip()
    if not title:
        raise SimulatedConversationValidationError("title must not be empty")

    external_id = payload.external_id.strip() if payload.external_id else None
    if external_id == "":
        external_id = None

    now = utc_now()
    created_at = payload.created_at or now
    updated_at = payload.updated_at or now
    metadata_json = json.dumps(payload.metadata, ensure_ascii=False, sort_keys=True)

    normalized_turns: list[tuple[int, SimulatedTurnInput]] = []
    seen_indices: set[int] = set()
    for pos, turn in enumerate(payload.turns):
        idx = pos if turn.turn_index is None else turn.turn_index
        if idx < 0:
            raise SimulatedConversationValidationError("turn_index must be >= 0")
        if idx in seen_indices:
            raise SimulatedConversationValidationError(f"Duplicate turn_index: {idx}")
        seen_indices.add(idx)
        normalized_turns.append((idx, turn))
    normalized_turns.sort(key=lambda item: item[0])

    with open_sqlite_connection() as connection:
        existing_row = None
        if external_id is not None:
            existing_row = connection.execute(
                "SELECT id FROM simulated_conversations WHERE external_id = ?",
                (external_id,),
            ).fetchone()

        if existing_row is not None:
            conversation_id = str(existing_row["id"])
            connection.execute(
                """
                UPDATE simulated_conversations
                SET workspace_id = ?,
                    title = ?,
                    subject = ?,
                    branch_ref = ?,
                    model_id = ?,
                    simulator_model = ?,
                    status = ?,
                    metadata_json = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    payload.workspace_id,
                    title,
                    payload.subject,
                    payload.branch_ref,
                    payload.model_id,
                    payload.simulator_model,
                    payload.status,
                    metadata_json,
                    updated_at,
                    conversation_id,
                ),
            )
            connection.execute(
                "DELETE FROM simulated_conversation_turns WHERE conversation_id = ?",
                (conversation_id,),
            )
        else:
            conversation_id = f"simconv_{uuid4().hex}"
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
                    payload.workspace_id,
                    title,
                    payload.subject,
                    payload.branch_ref,
                    payload.model_id,
                    payload.simulator_model,
                    payload.status,
                    metadata_json,
                    created_at,
                    updated_at,
                ),
            )

        for idx, turn in normalized_turns:
            turn_id = f"simturn_{uuid4().hex}"
            tools_json = json.dumps(turn.tools_used, ensure_ascii=False)
            raw_usage_json = (
                json.dumps(turn.raw_usage, ensure_ascii=False, sort_keys=True)
                if turn.raw_usage is not None
                else None
            )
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
                    idx,
                    turn.speaker,
                    turn.content,
                    turn.elapsed_ms,
                    turn.input_tokens,
                    turn.output_tokens,
                    turn.tokens_per_second,
                    tools_json,
                    raw_usage_json,
                    turn.created_at or now,
                ),
            )

        connection.commit()
        return _get_detail_in_connection(connection, conversation_id)


def list_simulated_conversation_feedback(conversation_id: str) -> list[SimulatedConversationFeedbackRead]:
    with open_sqlite_connection(read_only=True) as connection:
        exists = connection.execute(
            "SELECT 1 FROM simulated_conversations WHERE id = ?",
            (conversation_id,),
        ).fetchone()
        if exists is None:
            raise SimulatedConversationNotFoundError(f"Simulated conversation not found: {conversation_id}")
        rows = connection.execute(
            """
            SELECT id, conversation_id, turn_index, author, verdict, note, created_at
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
) -> SimulatedConversationFeedbackRead:
    note = payload.note.strip()
    if not note:
        raise SimulatedConversationValidationError("note must not be empty")
    author = payload.author.strip() or "maintainer"
    verdict = payload.verdict.strip() if payload.verdict and payload.verdict.strip() else None
    feedback_id = f"simfb_{uuid4().hex}"
    now = utc_now()

    with open_sqlite_connection() as connection:
        exists = connection.execute(
            "SELECT 1 FROM simulated_conversations WHERE id = ?",
            (conversation_id,),
        ).fetchone()
        if exists is None:
            raise SimulatedConversationNotFoundError(f"Simulated conversation not found: {conversation_id}")

        if payload.turn_index is not None:
            if payload.turn_index < 0:
                raise SimulatedConversationValidationError("turn_index must be non-negative")
            turn_exists = connection.execute(
                "SELECT 1 FROM simulated_conversation_turns WHERE conversation_id = ? AND turn_index = ?",
                (conversation_id, payload.turn_index),
            ).fetchone()
            if turn_exists is None:
                raise SimulatedConversationValidationError(
                    f"turn_index {payload.turn_index} does not exist in simulated conversation {conversation_id}"
                )

        connection.execute(
            """
            INSERT INTO simulated_conversation_feedback (
                id, conversation_id, turn_index, author, verdict, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (feedback_id, conversation_id, payload.turn_index, author, verdict, note, now),
        )
        connection.commit()

        row = connection.execute(
            """
            SELECT id, conversation_id, turn_index, author, verdict, note, created_at
            FROM simulated_conversation_feedback
            WHERE id = ?
            """,
            (feedback_id,),
        ).fetchone()
    return _row_to_feedback(row)
