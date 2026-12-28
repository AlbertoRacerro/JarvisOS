"""Take back what the chat changed, when the user says so in words instead of pressing Undo on the card.

It is at hand only in a chat that changed something: whether to go back is read by the model that answers."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.ai.agent_contracts import StructuredToolCall

MAX_BACK = 20


def changes_to_take_back(workspace_id: str, thread_id: str) -> list[dict[str, Any]]:
    """What this chat changed and can still be taken back, newest first."""
    with open_sqlite_connection(read_only=True) as connection:
        rows = connection.execute(
            "SELECT id, COALESCE(interaction_id, relay_run_id, id) AS message, outcome_json FROM workspace_actions WHERE workspace_id = ? AND thread_id = ? "
            "AND state = 'applied' ORDER BY updated_at DESC, rowid DESC LIMIT 60", (workspace_id, thread_id)).fetchall()
    found = []
    for row in rows:
        outcome = json.loads(row["outcome_json"])
        if outcome.get("undo_available"):
            found.append({"id": row["id"], "message": row["message"], "summary": outcome.get("summary", ""),
                          "surface": outcome.get("surface")})
    return found


def dispatch_take_back_tool(call: StructuredToolCall, error: str,
                            interaction_id: str | None = None) -> tuple[dict[str, Any] | None, str]:
    from app.modules.ai.paper_sketch import PHOTO_DRAFT_REFUSAL, blocks_direct_action
    from app.modules.workspace_actions import service

    ref = call.session_ref
    if ref is None or not ref.workspace_id or not ref.jarvis_thread_id:
        return None, "capability_denied"
    last = call.arguments.get("last")
    if set(call.arguments) - {"last"} or (last is not None and (type(last) is not int or not 1 <= last <= MAX_BACK)):
        return None, "invalid_arguments"
    changes = changes_to_take_back(ref.workspace_id, ref.jarvis_thread_id)
    if not changes:
        return {"taken_back": [], "notice": "This chat has changed nothing that can still be taken back."}, error
    chosen = changes[:last] if last else [item for item in changes if item["message"] == changes[0]["message"]]
    done, left = [], []
    photo_gate = blocks_direct_action(ref.workspace_id, ref.jarvis_thread_id, interaction_id, new_draft=False)
    for item in chosen:
        if photo_gate and item["surface"] in {"process", "bluecad"}:
            left.append({"change": item["summary"], "why": PHOTO_DRAFT_REFUSAL})
            continue
        try:
            service.undo(ref.workspace_id, item["id"])
            done.append(item["summary"])
        except service.ActionError as exc:
            left.append({"change": item["summary"], "why": str(exc)[:300]})
        except sqlite3.OperationalError:
            left.append({"change": item["summary"], "why": "the archive was busy: try again"})
    return {"taken_back": done, "could_not": left,
            "changes_before_these": [item["summary"] for item in changes if item not in chosen][:5]}, error
