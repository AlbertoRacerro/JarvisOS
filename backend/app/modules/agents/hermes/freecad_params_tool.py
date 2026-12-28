"""Hermes ordinary-turn tools for FreeCAD named-parameter spreadsheets (Spec 492)."""

from __future__ import annotations

import re
from typing import Any

from app.modules.agents.hermes.refusals import note_refusal
from app.modules.ai.agent_contracts import CapabilityGrantRef, StructuredToolCall
from app.modules.bluecad import freecad_params
from app.modules.bluecad.freecad_bridge import FreecadBridgeError
from app.modules.workspace_actions import service as wa_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

_READ_OPS = frozenset({"status", "list_documents", "list_spreadsheets", "get_parameters", "history"})
_ACT_OPS = frozenset({"preview", "apply"})


def _tool_error_code(code: str) -> str:
    """Normalize FreecadBridgeError codes to StructuredToolResult ReasonCode (^[a-z][a-z0-9_]{0,63}$)."""
    lowered = re.sub(r"[^a-z0-9_]", "_", code.lower())
    if not lowered or not ("a" <= lowered[0] <= "z"):
        lowered = f"freecad_{lowered}"
    return lowered[:64]


def _check_grant(call: StructuredToolCall, workspace_id: str, grant: CapabilityGrantRef | None) -> str | None:
    if grant is None and (call.session_ref is None or not workspace_id):
        return "capability_denied"
    if grant is not None and grant.scope.workspace_id != workspace_id:
        return "capability_denied"
    return None


def dispatch_freecad_params_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Read FreeCAD bridge status, open documents, spreadsheets, aliased parameters, or edit history."""
    denied = _check_grant(call, workspace_id, grant)
    if denied is not None:
        return None, denied
    args = call.arguments
    if not isinstance(args, dict) or not (set(args) <= {"op", "document", "sheet", "limit"}):
        return None, "invalid_arguments"
    op = args.get("op")
    if not isinstance(op, str) or op not in _READ_OPS:
        return None, "invalid_arguments"

    try:
        if op == "status":
            if set(args) != {"op"}:
                return None, "invalid_arguments"
            return freecad_params.freecad_status(workspace_id), error
        if op == "list_documents":
            if set(args) != {"op"}:
                return None, "invalid_arguments"
            return {"documents": freecad_params.list_documents(workspace_id)}, error
        if op == "list_spreadsheets":
            doc = args.get("document")
            if set(args) != {"op", "document"} or not isinstance(doc, str):
                return None, "invalid_arguments"
            return {"document": doc, "spreadsheets": freecad_params.list_spreadsheets(workspace_id, doc)}, error
        if op == "get_parameters":
            doc = args.get("document")
            sheet = args.get("sheet")
            if set(args) != {"op", "document", "sheet"} or not isinstance(doc, str) or not isinstance(sheet, str):
                return None, "invalid_arguments"
            return freecad_params.get_spreadsheet_params(workspace_id, doc, sheet), error
        # op == "history"
        if not set(args) <= {"op", "limit"}:
            return None, "invalid_arguments"
        limit = args.get("limit", 20)
        if isinstance(limit, bool) or not isinstance(limit, int) or not (1 <= limit <= 100):
            return None, "invalid_arguments"
        return {"history": freecad_params.list_spreadsheet_history(workspace_id, limit=limit)}, error
    except FreecadBridgeError as exc:
        return None, _tool_error_code(exc.code)


def dispatch_freecad_params_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
    *,
    grant: CapabilityGrantRef | None = None,
    interaction_id: str | None = None,
    ai_job_id: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Preview or propose confirm-tier FreeCAD named-parameter spreadsheet edits (source='chat')."""
    denied = _check_grant(call, workspace_id, grant)
    if denied is not None:
        return None, denied
    args = call.arguments
    if not isinstance(args, dict) or not (set(args) <= {"op", "document", "sheet", "edits", "snapshot_digest", "rationale"}):
        return None, "invalid_arguments"
    op = args.get("op")
    document = args.get("document")
    sheet = args.get("sheet")
    raw_edits = args.get("edits")
    if (
        not isinstance(op, str)
        or op not in _ACT_OPS
        or not isinstance(document, str)
        or not isinstance(sheet, str)
        or not isinstance(raw_edits, list)
    ):
        return None, "invalid_arguments"
    edits: list[dict[str, Any]] = [dict(item) for item in raw_edits if isinstance(item, dict)]
    if len(edits) != len(raw_edits):
        return None, "invalid_arguments"

    if op == "preview":
        if not set(args) <= {"op", "document", "sheet", "edits"}:
            return None, "invalid_arguments"
        try:
            preview = freecad_params.preview_spreadsheet_params(workspace_id, document, sheet, edits)
            return {"dry_run": True, **preview}, error
        except FreecadBridgeError as exc:
            return None, _tool_error_code(exc.code)

    # op == "apply": requires per-edit expected_expression and runs at confirm tier.
    snapshot_digest = args.get("snapshot_digest")
    rationale = args.get("rationale")
    if snapshot_digest is not None and not isinstance(snapshot_digest, str):
        return None, "invalid_arguments"
    if rationale is not None and not isinstance(rationale, str):
        return None, "invalid_arguments"
    if not all(isinstance(item, dict) and "expected_expression" in item for item in edits):
        return None, "invalid_arguments"
    try:
        freecad_params.require_workspace(workspace_id)
        cleaned_edits = freecad_params.validate_apply_inputs(
            document,
            sheet,
            edits,
            snapshot_digest=snapshot_digest,
        )
    except FreecadBridgeError as exc:
        return None, _tool_error_code(exc.code)

    action_payload: dict[str, Any] = {
        "op": "freecad_set_params",
        "document": document,
        "sheet": sheet,
        "edits": cleaned_edits,
    }
    if snapshot_digest is not None:
        action_payload["snapshot_digest"] = snapshot_digest

    req_payload: dict[str, Any] = {
        "surface": "bluecad",
        "base_revision": snapshot_digest or f"{document}.{sheet}",
        "actions": [action_payload],
    }
    if rationale is not None:
        req_payload["rationale"] = rationale

    try:
        request = ActionRequest.model_validate(req_payload)
    except ValueError:
        return None, "invalid_arguments"

    effective_interaction_id = interaction_id or call.call_id
    previous = wa_service.find_local_duplicate(workspace_id, effective_interaction_id, request)
    if previous is not None:
        return {
            "action_id": previous.action_id,
            "state": previous.state,
            "tier": previous.tier,
            "applied": previous.state == "applied",
            "duplicate": True,
            "source": "chat",
            "document": document,
            "sheet": sheet,
            "summary": (
                f"Already submitted in this turn ({previous.state}): {previous.summary}. "
                "Do not submit it again; answer the operator now."
            ),
            "reason": previous.reason,
            "reason_code": previous.reason_code,
            "changes": [item.model_dump(mode="json") for item in previous.changes],
        }, error

    ref = call.session_ref
    try:
        outcome = wa_service.submit(
            workspace_id,
            request,
            ActionOrigin(
                kind="local",
                thread_id=ref.jarvis_thread_id if ref else "unknown",
                interaction_id=effective_interaction_id,
                model="local-agent",
                ai_job_id=ai_job_id,
            ),
        )
    except wa_service.ActionError as exc:
        note_refusal(call.call_id, str(exc))
        return None, "invalid_or_unavailable_action"
    if outcome.state == "proposed":
        summary = (
            f"Proposed (NOT applied yet): {outcome.summary} "
            "The operator must click Apply on the card to confirm and recompute FreeCAD."
        )
    elif outcome.state == "applied":
        summary = f"Applied: {outcome.summary}"
    else:
        summary = f"Not applied: {outcome.summary}"
    return {
        "action_id": outcome.action_id,
        "state": outcome.state,
        "tier": outcome.tier,
        "applied": outcome.state == "applied",
        "source": "chat",
        "document": document,
        "sheet": sheet,
        "summary": summary,
        "reason": outcome.reason,
        "reason_code": outcome.reason_code,
        "changes": [item.model_dump(mode="json") for item in outcome.changes],
    }, error
