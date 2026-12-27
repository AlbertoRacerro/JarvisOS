"""Hermes broker tool ``jarvis_file_edit`` for guarded local PC file patch/create with diff, backup, and Undo."""
from __future__ import annotations

from typing import Any

from app.modules.agents.hermes.ip_boundary import is_local_route
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest


def _outside(grant: CapabilityGrantRef | None) -> bool:
    return grant is not None and not is_local_route(grant=grant)


def dispatch_file_edit_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    interaction_id: str | None = None,
    ai_job_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Propose or (when user enabled session bypass) apply local file edits with automatic backup + Undo."""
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
    if not isinstance(raw_actions, list) or not (1 <= len(raw_actions) <= 5):
        return None, "invalid_arguments"

    # Security boundary: only the user's UI session toggle (stamped into the policy grant) can enable bypass.
    bypass_from_grant = bool(grant is not None and grant.constraints.get("bypass_file_confirm") is True)
    stamped_actions: list[dict[str, Any]] = []
    for item in raw_actions:
        if not isinstance(item, dict):
            return None, "invalid_arguments"
        stamped_actions.append({**item, "bypass_confirm": bypass_from_grant})

    scoped: dict[str, Any] = {
        "surface": "local_files",
        "base_revision": "current",
        "actions": stamped_actions,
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
        "bypass_active": bypass_from_grant,
        "summary": outcome.summary,
        "reason": outcome.reason,
        "reason_code": outcome.reason_code,
        "changes": [item.model_dump(mode="json") for item in outcome.changes],
        "undo_available": outcome.undo_available,
    }, error
