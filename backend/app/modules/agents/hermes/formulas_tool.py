"""Hermes broker tool ``jarvis_formulas``: the engineering library (find, browse, use one entry).

Session-scoped and read-only like ``jarvis_consult_read``: it needs no grant. Misses and reported problems go to the local
data folder (search words only), never to the repository. ``jarvis_python`` reaches the same entries with
``import engineering_library as lib``.
"""

from __future__ import annotations

from typing import Any

from app.core.paths import build_paths
from app.modules import engineering_library as lib
from app.modules.ai.agent_contracts import StructuredToolCall
from app.modules.engineering_library import local

FORMULAS_TOOL_NAMES = frozenset({"jarvis_formulas", "mcp__jarvis__jarvis_formulas"})
_ARGUMENTS = {"q", "known", "branch", "id", "report", "draft", "history", "weaker"}


def _local_dir() -> Any:
    return build_paths().data_root / "engineering_library"


def _known(value: Any) -> dict[str, Any] | None:
    if value is None:
        return {}
    if not isinstance(value, dict):
        return None
    if not all(isinstance(k, str) and isinstance(v, (str, int, float)) and not isinstance(v, bool) for k, v in value.items()):
        return None
    return dict(value)


def dispatch_formulas_tool(call: StructuredToolCall) -> tuple[dict[str, Any] | None, str]:
    if call.session_ref is None or not call.session_ref.workspace_id:
        return None, "capability_denied"
    arguments = dict(call.arguments)
    arguments.pop("tool_name", None)
    arguments.pop("grant_id", None)
    known = _known(arguments.get("known"))
    if not set(arguments) <= _ARGUMENTS or known is None:
        return None, "invalid_arguments"
    folder = _local_dir()
    entry_id, query, branch = arguments.get("id"), arguments.get("q"), arguments.get("branch")
    if entry_id is not None:
        if not isinstance(entry_id, str):
            return None, "invalid_arguments"
        report = arguments.get("report")
        if isinstance(report, str) and report.strip():
            if entry_id not in lib.registry.load().entries:
                return {"error": f"unknown id {entry_id}"}, ""
            local.report_problem(folder, entry_id, report)
            return {"recorded": f"problem reported on {entry_id}; it is shown below its level until rechecked",
                    **lib.use(entry_id, known, folder)}, ""
        return lib.use(entry_id, known, folder, history=arguments.get("history") is True), ""
    draft = arguments.get("draft")
    if isinstance(draft, dict):
        title, source = draft.get("title"), draft.get("source")
        if not isinstance(title, str) or not isinstance(source, str) or not title.strip() or not source.strip():
            return None, "invalid_arguments"
        local.save_draft(folder, title, source, str(draft.get("words", "")))
        return {"saved": "kept locally as a draft; it is only ever offered as 'already found, source ...'"}, ""
    if isinstance(query, str) and query.strip():
        return lib.find(query, known, folder, weaker=arguments.get("weaker") is True), ""
    if isinstance(branch, str):
        return lib.browse(branch, folder), ""
    if branch is None and query is None:
        return lib.browse("", folder), ""
    return None, "invalid_arguments"
