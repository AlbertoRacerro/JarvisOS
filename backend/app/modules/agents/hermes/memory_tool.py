"""Hermes broker tools ``jarvis_memory_read`` and ``jarvis_memory_act`` (local-only)."""
from __future__ import annotations

from typing import Any

from app.modules.agents.hermes.ip_boundary import is_local_route
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.memory.living_memory import (
    list_memory_files,
    read_memory_file,
    search_memory,
    search_past_chats,
)
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest


def _outside(grant: CapabilityGrantRef | None) -> bool:
    return grant is not None and not is_local_route(grant=grant)


def dispatch_memory_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Read/search the 7 Git-versioned living memory files or search past JarvisOS chats."""
    if grant is None and (call.session_ref is None or not workspace_id):
        return None, "capability_denied"
    if grant is not None and grant.scope.workspace_id != workspace_id:
        return None, "capability_denied"
    if _outside(grant):
        return None, "capability_denied"
    args = call.arguments if isinstance(call.arguments, dict) else {}
    op = str(args.get("op") or "list").strip()
    if op == "list":
        return {"op": "list", "files": list_memory_files()}, error
    if op == "read":
        filename = str(args.get("file") or "").strip()
        try:
            return {"op": "read", **read_memory_file(filename)}, error
        except ValueError:
            return None, "invalid_arguments"
    if op == "search":
        query = str(args.get("query") or "").strip()
        if not query:
            return None, "invalid_arguments"
        limit_raw = args.get("limit", 20)
        limit = int(limit_raw) if isinstance(limit_raw, int) and not isinstance(limit_raw, bool) else 20
        return {"op": "search", "query": query, "matches": search_memory(query, limit=limit)}, error
    if op == "search_chats":
        query = str(args.get("query") or "").strip()
        if not query:
            return None, "invalid_arguments"
        limit_raw = args.get("limit", 10)
        limit = int(limit_raw) if isinstance(limit_raw, int) and not isinstance(limit_raw, bool) else 10
        all_ws = bool(args.get("all_workspaces", True))
        matches = search_past_chats(query, workspace_id=None if all_ws else workspace_id, limit=limit)
        return {"op": "search_chats", "query": query, "matches": matches}, error
    return None, "invalid_arguments"


def dispatch_memory_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    interaction_id: str | None = None,
    ai_job_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Update living Git memory files immediately with Git commit + Undo (STYLE requires explicit user request)."""
    if grant is None and (call.session_ref is None or not workspace_id):
        return None, "capability_denied"
    if grant is not None and grant.scope.workspace_id != workspace_id:
        return None, "capability_denied"
    if _outside(grant):
        return None, "capability_denied"
    args = call.arguments
    if not isinstance(args, dict):
        return None, "invalid_arguments"
    raw_actions = args.get("actions")
    if not isinstance(raw_actions, list) or not (1 <= len(raw_actions) <= 6):
        return None, "invalid_arguments"

    scoped: dict[str, Any] = {
        "surface": "memory",
        "base_revision": "current",
        "actions": raw_actions,
    }
    if "rationale" in args and args["rationale"] is not None:
        scoped["rationale"] = args["rationale"]
    try:
        request = ActionRequest.model_validate(scoped)
    except ValueError:
        return None, "invalid_arguments"

    ref = call.session_ref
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
    return {
        "action_id": outcome.action_id,
        "state": outcome.state,
        "tier": outcome.tier,
        "applied": outcome.state == "applied",
        "summary": outcome.summary,
        "reason": outcome.reason,
        "reason_code": outcome.reason_code,
        "changes": [item.model_dump(mode="json") for item in outcome.changes],
        "undo_available": outcome.undo_available,
    }, error
