"""Hermes broker tool ``jarvis_shell`` for guarded local PC command execution."""
from __future__ import annotations

from typing import Any

from app.modules.agents.hermes.document_chat import is_pc_access_enabled
from app.modules.agents.hermes.ip_boundary import is_local_route
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest


def dispatch_shell_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    interaction_id: str | None = None,
    ai_job_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Run a local command with the network closed; ask the user when it needs the internet or cannot be undone."""
    if not is_pc_access_enabled():
        return None, "capability_denied"
    if grant is None and (call.session_ref is None or not workspace_id):
        return None, "capability_denied"
    if grant is not None and grant.scope.workspace_id != workspace_id:
        return None, "capability_denied"
    if grant is not None and not is_local_route(grant=grant):
        return None, "capability_denied"

    args = call.arguments
    if not isinstance(args, dict):
        return None, "invalid_arguments"
    command = args.get("command")
    if not isinstance(command, str) or not command.strip() or len(command) > 4000:
        return None, "invalid_arguments"

    cwd = args.get("cwd")
    if cwd is not None and (not isinstance(cwd, str) or len(cwd) > 1024):
        return None, "invalid_arguments"
    timeout_s = args.get("timeout_s", 30)
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or not (1 <= timeout_s <= 120):
        return None, "invalid_arguments"
    reason = args.get("reason")
    if reason is not None and (not isinstance(reason, str) or len(reason) > 240):
        return None, "invalid_arguments"

    # Security boundaries stamped solely by the server policy grant:
    bypass_from_grant = bool(grant is not None and grant.constraints.get("bypass_file_confirm") is True)
    # The network is closed for every command; one that needs it says so and always waits for the user's click.
    network = args.get("network", False)
    if not isinstance(network, bool):
        return None, "invalid_arguments"
    isolate_network = not network

    scoped: dict[str, Any] = {
        "surface": "local_shell",
        "base_revision": "current",
        "actions": [{
            "op": "shell_exec",
            "command": command,
            "cwd": cwd,
            "timeout_s": timeout_s,
            "isolate_network": isolate_network,
            "bypass_confirm": bypass_from_grant,
            "reason": reason,
        }],
    }
    if reason:
        scoped["rationale"] = reason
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
    from app.modules.workspace_actions.local_shell_actions import pop_shell_exec_result

    meta: dict[str, Any] = pop_shell_exec_result(outcome.action_id)
    return {
        "action_id": outcome.action_id,
        "state": outcome.state,
        "tier": outcome.tier,
        "executed": outcome.state == "applied",
        "bypass_active": bypass_from_grant,
        "classification": meta.get("classification"),
        "cwd": meta.get("cwd"),
        "network_isolated": meta.get("network_isolated", isolate_network),
        "exit_code": meta.get("exit_code"),
        "timed_out": meta.get("timed_out", False),
        "stdout": meta.get("stdout", ""),
        "stderr": meta.get("stderr", ""),
        "stdout_truncated": meta.get("stdout_truncated", False),
        "stderr_truncated": meta.get("stderr_truncated", False),
        "summary": outcome.summary,
        "reason": outcome.reason,
        "reason_code": outcome.reason_code,
    }, error
