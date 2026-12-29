"""Read-only MCP stdio server that lends Jarvis's own read tools to a local Hermes outside the chat.

It has no turn, no broker token and no write path: project tools run on query-only SQLite connections (reading
materials may still create the empty library file the app itself would create), and the
web tools are the guarded ones (a private query is refused; the guard keeps its usual log of what went out).
Start it only for a Hermes whose model runs on this computer.
"""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import sys
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

from app.core import packs
from app.modules.agents.hermes import broker_mcp
from app.modules.ai.readable import said_once

_WORKSPACE = os.environ.get("JARVIS_DESKTOP_WORKSPACE", "")
_LIFETIME = timedelta(minutes=5)
_READ_TOOLS: dict[str, tuple[dict[str, Any], str]] = {
    str(tool["name"]): (tool, module) for tool, module in (
        (broker_mcp._DEV_READ_TOOL, "dev_read_tool"),
        (broker_mcp._REPO_READ_TOOL, "repo_read_tool"),
        (broker_mcp._KNOWLEDGE_READ_TOOL, "knowledge_read_tool"),
        (broker_mcp._RECORDS_READ_TOOL, "records_tool"),
        (broker_mcp._MATERIALS_READ_TOOL, "materials_tool"),
        (broker_mcp._ECONOMICS_READ_TOOL, "economics_tool"),
        (broker_mcp._GENERIC_CFD_READ_TOOL, "generic_cfd_tool"),
        (broker_mcp._DESIGN_DATASHEET_READ_TOOL, "design_datasheet_tool"),
    )
}
_GRANTED = frozenset({"jarvis_repo_read", "jarvis_knowledge_read", "jarvis_records_read"})
_DESCRIPTIONS = {
    "jarvis_dev_read": "State of Jarvis: activity (everything that runs, waits or just ended), supervisor (what it is doing now), plan, recent_work, "
                       "specs, spec_text, directives, quotas, runtime_health.",
    "jarvis_repo_read": "Read, search or list the JarvisOS source code (scope public) or the loaded private "
                        "pack (scope pack). Paths are relative to the repository root.",
    "jarvis_knowledge_read": "Read the project database: design versions, calculation runs, simulation "
                             "reports, literature, memory, economics summary.",
}
_SURFACE_TOOL = {
    "name": "jarvis_design_read",
    "description": "Read what is currently in Jarvis's Design: the process flowsheet, the CAD candidate or the versions.",
    "inputSchema": {"type": "object", "properties": {
        "surface": {"type": "string", "enum": ["process", "bluecad", "versions"]}},
        "required": ["surface"], "additionalProperties": False}}


def tools() -> list[dict[str, Any]]:
    """The chat's own definitions, without the per-turn grant argument."""
    from app.modules.consult.mcp_server import TOOL_DEFINITIONS

    listed = []
    for name, (tool, _module) in _READ_TOOLS.items():
        shown = copy.deepcopy(tool)
        schema = shown["inputSchema"]
        schema["properties"].pop("grant_id", None)
        schema["required"] = [key for key in schema.get("required", []) if key != "grant_id"]
        shown["description"] = _DESCRIPTIONS.get(name, shown["description"])
        listed.append(shown)
    guarded = [{**tool, "name": f"jarvis_{tool['name']}"} for tool in TOOL_DEFINITIONS
               if tool["name"] in {"web_search", "paper_search"}]
    return [*listed, _SURFACE_TOOL, *guarded]


@contextmanager
def _reads_only() -> Iterator[None]:
    """Any connection opened inside can read and nothing else, whatever a tool does."""
    connect = sqlite3.connect

    def guarded(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)
        connection.execute("PRAGMA query_only = ON")
        return connection

    with patch.object(sqlite3, "connect", guarded):
        yield


def _read(name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    import importlib

    from app.modules.ai.agent_contracts import CapabilityGrantRef, CapabilityScope, StructuredToolCall

    capability = name.replace("_", ".", 1)
    now = datetime.now(UTC)
    grant = CapabilityGrantRef(
        grant_id=f"desktop-{uuid.uuid4().hex}", capability_id=capability, issuer="operator",
        scope=CapabilityScope(workspace_id=_WORKSPACE), constraints={"route_class": "local:desktop", "is_local": True},
        issued_at=now, expires_at=now + _LIFETIME)
    call = StructuredToolCall(
        call_id=f"desktop-{uuid.uuid4().hex}", capability_id=capability, grant_id=grant.grant_id,
        correlation_id="desktop-hermes", arguments=arguments, requested_at=now, deadline_at=now + _LIFETIME)
    module = importlib.import_module(f"app.modules.agents.hermes.{_READ_TOOLS[name][1]}")
    dispatch: Callable[..., tuple[dict[str, Any] | None, str]] = getattr(
        module, f"dispatch_{name.removeprefix('jarvis_')}_tool")
    extra = {"grant": grant} if name in _GRANTED else {}
    return dispatch(call, _WORKSPACE, "unavailable", **extra)


def _design(surface: Any) -> dict[str, Any]:
    from app.modules.workspace_actions import service
    from app.modules.workspace_actions.models import SurfaceRef

    if surface not in _SURFACE_TOOL["inputSchema"]["properties"]["surface"]["enum"]:  # type: ignore[index]
        raise ValueError("unknown surface")
    return service.surface_brief(_WORKSPACE, SurfaceRef(route_id=f"design-{surface}")).model_dump(mode="json")


def _may_leave(text: str, kind: str, target_url: str | None = None) -> tuple[bool, str]:
    """The search guard, refused outright when no private terms are loaded: it could not recognise any."""
    from app.modules.consult.mcp_server import evaluate_search_guard
    from app.modules.consult.outgoing_query import NOTHING_LEFT, prepare_outgoing_query, search_words_in

    if not packs.sensitivity_terms():
        return False, "private_terms_not_loaded"
    asked = " ".join(filter(None, [text if kind != "read_page" else "", search_words_in(target_url or "")]))
    if asked:
        outgoing = prepare_outgoing_query(asked, _WORKSPACE)
        if outgoing.text is None or outgoing.removed:
            if outgoing.text:
                return False, f"too_specific: send this instead: {outgoing.text}"
            return False, NOTHING_LEFT if outgoing.removed else "outgoing_check_unavailable"
    return evaluate_search_guard(text, kind=kind, target_url=target_url)


def call_tool(name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Run one read; a refusal comes back as a reason the model can act on."""
    try:
        if name == "jarvis_design_read":
            with _reads_only():
                return _design(arguments.get("surface")), True
        if name == "jarvis_web_search":
            from app.modules.consult.mcp_server import execute_web_search

            if not packs.sensitivity_terms():
                return {"error": "search_guard_blocked:private_terms_not_loaded"}, False
            found = execute_web_search(str(arguments.get("query", "")), count=int(arguments.get("count", 5)),
                                       workspace_id=_WORKSPACE)
            return found, not found.get("error")
        if name == "jarvis_paper_search":
            from app.modules.agents.hermes.paper_search_tool import execute_paper_search

            if not packs.sensitivity_terms():
                return {"error": "search_guard_blocked:private_terms_not_loaded"}, False
            query = str(arguments.get("query", ""))
            papers = execute_paper_search(query, limit=int(arguments.get("limit", 5)),
                                          source=str(arguments.get("source", "all")), workspace_id=_WORKSPACE)
            return papers, not papers.get("error")
        with _reads_only():
            result, error = _read(name, arguments)
    except Exception as exc:  # noqa: BLE001 - one failed read must not close the connection
        return {"error": f"read_failed:{type(exc).__name__}"}, False
    return (result, True) if result is not None else ({"error": error}, False)


def reply(message: dict[str, Any]) -> dict[str, Any] | None:
    request_id, method = message.get("id"), message.get("method")
    if request_id is None:
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
            "serverInfo": {"name": "jarvis-read", "version": "1"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": tools()}}
    if method == "tools/call":
        params = message.get("params") or {}
        name, arguments = str(params.get("name")), params.get("arguments") or {}
        if name not in {tool["name"] for tool in tools()} or not isinstance(arguments, dict):
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "unknown tool"}}
        content, succeeded = call_tool(name, arguments)
        return {"jsonrpc": "2.0", "id": request_id, "result": {
            "content": [{"type": "text", "text": json.dumps(said_once(content), ensure_ascii=False, default=str)}],
            "isError": not succeeded}}
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "unknown method"}}


def check() -> None:
    """``--check``: say whether the request on stdin ({kind, text, url}) may leave this machine."""
    out, sys.stdout = sys.stdout, sys.stderr
    request = json.load(sys.stdin)
    allowed, reason = _may_leave(
        str(request.get("text") or ""), str(request.get("kind") or "web_search"),
        target_url=request.get("url") or None)
    out.write(json.dumps({"allowed": allowed, "reason": reason}) + "\n")


def main() -> None:
    out, sys.stdout = sys.stdout, sys.stderr  # a stray print must not corrupt the protocol
    for line in sys.stdin:
        try:
            answer = reply(json.loads(line))
        except ValueError:
            continue
        if answer is not None:
            out.write(json.dumps(answer, ensure_ascii=False) + "\n")
            out.flush()


if __name__ == "__main__":
    check() if sys.argv[1:] == ["--check"] else main()
