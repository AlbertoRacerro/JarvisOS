"""Hermes ``jarvis_freecad_fem_read`` and ``jarvis_freecad_fem_act`` tools (spec 503).

The chat changes the same settings the Design section shows, through the same validation; its changes are always
labelled ``chat`` (the source is fixed here, never read from the arguments). ``run`` runs the analysis; its results
appear in the section too.
"""

from __future__ import annotations

import re
from typing import Any

from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.bluecad.freecad_fem import service
from app.modules.bluecad.freecad_fem.execution import FemExecutionError

CHAT_SOURCE = "chat"
_READ_OPS = frozenset({"status", "settings_contract", "list_files", "faces", "setup", "list_runs", "get_run"})
_READ_KEYS = frozenset({"op", "file_sha256", "run_id", "limit"})
_ACT_OPS = frozenset({"set_setup", "undo", "run"})
_ACT_KEYS = frozenset({"op", "file_sha256", "values", "undo_token", "object_name", "parameter_overrides"})


def _tool_error_code(code: str) -> str:
    lowered = re.sub(r"[^a-z0-9_]", "_", code.lower())
    if not lowered or not ("a" <= lowered[0] <= "z"):
        lowered = f"freecad_fem_{lowered}"
    return lowered[:64]


def _check_grant(call: StructuredToolCall, workspace_id: str) -> str | None:
    if call.session_ref is None or not workspace_id:
        return "capability_denied"
    return None


def _sha(args: dict[str, Any]) -> str | None:
    value = args.get("file_sha256")
    return value if isinstance(value, str) else None


def dispatch_freecad_fem_read_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Read FEM status, the settings contract, registered parts, faces, setup with sources, runs, logs and errors."""
    denied = _check_grant(call, workspace_id)
    if denied is not None:
        return None, denied
    args = call.arguments
    if not isinstance(args, dict) or not set(args) <= _READ_KEYS:
        return None, "invalid_arguments"
    op = args.get("op")
    if not isinstance(op, str) or op not in _READ_OPS:
        return None, "invalid_arguments"
    allowed = {"status": {"op"}, "settings_contract": {"op"}, "list_files": {"op"}, "list_runs": {"op", "limit"},
               "get_run": {"op", "run_id"}, "faces": {"op", "file_sha256"}, "setup": {"op", "file_sha256"}}[op]
    if not set(args) <= allowed:
        return None, "invalid_arguments"
    try:
        if op == "status":
            return service.status(workspace_id), error
        if op == "settings_contract":
            return service.contract(), error
        if op == "list_files":
            return {"files": service.list_files(workspace_id)}, error
        if op == "list_runs":
            limit = args.get("limit", 20)
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
                return None, "invalid_arguments"
            return {"runs": service.list_runs(workspace_id, limit)}, error
        if op == "get_run":
            run_id = args.get("run_id")
            if not isinstance(run_id, str):
                return None, "invalid_arguments"
            return service.get_run(workspace_id, run_id), error
        sha = _sha(args)
        if sha is None:
            return None, "invalid_arguments"
        if op == "faces":
            return {"inspection": service.cached_inspect(workspace_id, sha)}, error
        return service.get_setup(workspace_id, sha), error
    except FemExecutionError as exc:
        return None, _tool_error_code(exc.code)


def dispatch_freecad_fem_act_tool(
    call: StructuredToolCall,
    workspace_id: str,
    error: str,
) -> tuple[dict[str, Any] | None, str]:
    """Set settings (source ``chat``, one-click Undo), undo that change, or start an analysis."""
    denied = _check_grant(call, workspace_id)
    if denied is not None:
        return None, denied
    args = call.arguments
    if not isinstance(args, dict) or not set(args) <= _ACT_KEYS:
        return None, "invalid_arguments"
    op = args.get("op")
    sha = _sha(args)
    if not isinstance(op, str) or op not in _ACT_OPS or sha is None:
        return None, "invalid_arguments"
    allowed = {"set_setup": {"op", "file_sha256", "values"}, "undo": {"op", "file_sha256", "undo_token"},
               "run": {"op", "file_sha256", "object_name", "parameter_overrides"}}[op]
    if not set(args) <= allowed:
        return None, "invalid_arguments"
    try:
        if op == "set_setup":
            values = args.get("values")
            if not isinstance(values, dict) or not values:
                return None, "invalid_arguments"
            saved = service.put_setup(workspace_id, sha, values, CHAT_SOURCE, undo=True)
            return {**saved, "source": CHAT_SOURCE, "applied": True,
                    "summary": "Settings saved with source chat; the user can undo them in the section."}, error
        if op == "undo":
            restored = service.undo_setup(workspace_id, sha, args.get("undo_token"))
            return {**restored, "applied": True, "summary": "Previous settings restored."}, error
        proposal = service.propose_run(workspace_id, sha, args.get("object_name"), args.get("parameter_overrides"))
        try:
            run = service.confirm_proposal(workspace_id, proposal["proposal_id"])
        except FemExecutionError as exc:
            if exc.code == "FREECAD_FEM_BUSY":  # nothing is left waiting for a click
                service.dismiss_proposal(workspace_id, proposal["proposal_id"])
            raise
        return {"state": run["status"], "applied": True, "source": CHAT_SOURCE, "proposal": proposal, "run": run,
                "summary": f"The analysis ran ({run['status']}); it is also in the Analisi statica (FreeCAD) section."}, error
    except FemExecutionError as exc:
        return None, _tool_error_code(exc.code)
