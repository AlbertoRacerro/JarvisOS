"""Take back what the chat changed, when the user says so in words instead of pressing Undo on the card.

It is at hand only in a chat that changed something: whether to go back is read by the model that answers."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from app.core.database import open_sqlite_connection
from app.modules.agents.hermes.ip_boundary import is_real_local_route, is_synthetic_route
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall

MAX_BACK = 20


def changes_to_take_back(workspace_id: str, thread_id: str) -> list[dict[str, Any]]:
    """What this chat changed and can still be taken back, newest first."""
    with open_sqlite_connection(read_only=True) as connection:
        rows = connection.execute(
            "SELECT id, surface, COALESCE(interaction_id, relay_run_id, id) AS message, outcome_json "
            "FROM workspace_actions WHERE workspace_id = ? AND thread_id = ? "
            "AND state = 'applied' ORDER BY updated_at DESC, rowid DESC LIMIT 60", (workspace_id, thread_id)).fetchall()
    found = []
    for row in rows:
        outcome = json.loads(row["outcome_json"])
        if outcome.get("undo_available"):
            found.append({
                "id": row["id"],
                "surface": row["surface"],
                "message": row["message"],
                "summary": outcome.get("summary", ""),
            })
    return found


def _verify_queue_undo_authority(
    *,
    workspace_id: str,
    thread_id: str,
    grant: CapabilityGrantRef | None,
    interaction_id: str | None,
    live_grants: dict[str, CapabilityGrantRef] | None,
) -> tuple[str | None, str | None]:
    """Verify real local route and paired direct-human composer provenance for queue undos.

    Returns ``(error_code, error_message)`` when refused, or ``(None, None)`` when allowed.
    """
    from app.modules.workspace_actions.queue_actions import _load_verified_interaction

    now = datetime.now(UTC)
    if grant is not None:
        if grant.capability_id and grant.capability_id != "jarvis.take_back":
            return "capability_denied", "Grant capability does not authorize queue undo."
        if not grant.is_active(now):
            return "capability_denied", "Grant expired or revoked for queue undo."
        if grant.scope.workspace_id != workspace_id or grant.scope.jarvis_thread_id not in (None, thread_id):
            return "capability_denied", "Grant scope does not match this workspace/thread."
        if is_synthetic_route(grant=grant) or not is_real_local_route(grant=grant):
            return "capability_denied", "Queue undo requires a real local route."
    else:
        from app.modules.workspace_actions.queue_actions import _is_synthetic_origin

        saw_real_local_grant = False
        if live_grants:
            for active in live_grants.values():
                if not active.is_active(now):
                    continue
                if active.scope.workspace_id != workspace_id or active.scope.jarvis_thread_id not in (None, thread_id):
                    continue
                if is_synthetic_route(grant=active) or (
                    (active.constraints.get("is_local") is False or "route_class" in active.constraints)
                    and not is_real_local_route(grant=active)
                ):
                    return "capability_denied", "Queue undo requires a real local route."
                if is_real_local_route(grant=active):
                    saw_real_local_grant = True
        if not saw_real_local_grant and _is_synthetic_origin(None):
            return "capability_denied", "Queue undo is refused on synthetic or non-local routes."
    if not isinstance(interaction_id, str) or not interaction_id.strip():
        return "unverified_provenance", "Verifica la sessione di chat per modificare la coda."
    _, _, _, verify_err = _load_verified_interaction(workspace_id, thread_id, interaction_id.strip())
    if verify_err is not None:
        return "unverified_provenance", verify_err
    return None, None


def dispatch_take_back_tool(
    call: StructuredToolCall,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    interaction_id: str | None = None,
    live_grants: dict[str, CapabilityGrantRef] | None = None,
) -> tuple[dict[str, Any] | None, str]:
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
    queue_auth_checked = False
    queue_auth_error: tuple[str | None, str | None] = (None, None)
    auth_denied_codes: list[str] = []
    for item in chosen:
        if item.get("surface") == "queue":
            if not queue_auth_checked:
                queue_auth_error = _verify_queue_undo_authority(
                    workspace_id=ref.workspace_id,
                    thread_id=ref.jarvis_thread_id,
                    grant=grant,
                    interaction_id=interaction_id,
                    live_grants=live_grants,
                )
                queue_auth_checked = True
            err_code, err_msg = queue_auth_error
            if err_code is not None:
                auth_denied_codes.append(err_code)
                left.append({"change": item["summary"], "why": err_msg or err_code})
                continue
        try:
            service.undo(ref.workspace_id, item["id"])
            done.append(item["summary"])
        except service.ActionError as exc:
            left.append({"change": item["summary"], "why": str(exc)[:300]})
        except sqlite3.OperationalError:
            left.append({"change": item["summary"], "why": "the archive was busy: try again"})
    if not done and auth_denied_codes and len(auth_denied_codes) == len(left):
        return None, auth_denied_codes[0]
    return {"taken_back": done, "could_not": left,
            "changes_before_these": [item["summary"] for item in changes if item not in chosen][:5]}, error
