"""Optional context connectors (MCP servers installed outside this repository) for mission turns (spec 487).

The mission owner decides the selection once, inside the sandbox, and hands it to the CLI shims and to the
supervisor's launch record through one environment variable, so what a turn records is what it was given.
Every switch is off by default; a switched-on connector whose program is not found is recorded as missing."""

from __future__ import annotations

import json
import shlex
import shutil
from collections.abc import Callable, Mapping, MutableMapping
from typing import Any

# name -> (switch variable, default command line)
CONNECTORS: dict[str, tuple[str, list[str]]] = {
    "codebase_memory": ("JARVISOS_CONNECTOR_CODEBASE_MEMORY", ["codebase-memory-mcp"]),
    "headroom": ("JARVISOS_CONNECTOR_HEADROOM", ["headroom", "mcp"]),
    "context_mode": ("JARVISOS_CONNECTOR_CONTEXT_MODE", ["context-mode"]),
}
ACTIVE_VAR = "JARVISOS_CONNECTORS_ACTIVE"
MISSING_VAR = "JARVISOS_CONNECTORS_MISSING"
OFF = ("", "0", "off", "false", "no")


def select(environ: Mapping[str, str], which: Callable[[str], str | None] = shutil.which) -> dict[str, Any]:
    """`{"active": {name: argv}, "missing": [{"name", "reason"}]}`. A switch is `1`/`on` for the default command
    line, or a whole command line to use instead (the connectors' server sub-commands are checked at trial time)."""
    active: dict[str, list[str]] = {}
    missing: list[dict[str, str]] = []
    for name, (var, default) in sorted(CONNECTORS.items()):
        raw = environ.get(var, "").strip()
        if raw.lower() in OFF:
            continue
        try:
            argv = default if raw.lower() in ("1", "on", "true", "yes") else shlex.split(raw)
        except ValueError:
            missing.append({"name": name, "reason": "unparsable command line"})
            continue
        program = which(argv[0]) if argv else None
        if program is None:
            missing.append({"name": name, "reason": f"{argv[0] if argv else 'empty command'} not found in the sandbox"})
            continue
        active[name] = [program, *argv[1:]]
    return {"active": active, "missing": missing}


def to_env(selection: dict[str, Any]) -> dict[str, str]:
    """Variables for the relay environment. Both are always set, empty when every switch is off, so a value inherited
    from the shell that started the owner can never reach a shim while the launch record says none."""
    return {ACTIVE_VAR: json.dumps(selection["active"], sort_keys=True),
            MISSING_VAR: json.dumps(selection["missing"], sort_keys=True)}


def from_env(environ: Mapping[str, str] | None) -> dict[str, Any]:
    """The selection the shims will apply, read back from the same variables. Unreadable means none active."""
    environ = environ or {}
    try:
        active = json.loads(environ.get(ACTIVE_VAR) or "{}")
        missing = json.loads(environ.get(MISSING_VAR) or "[]")
    except json.JSONDecodeError:
        return {"active": {}, "missing": [{"name": "*", "reason": "unreadable connector selection"}]}
    if not isinstance(active, dict) or not all(isinstance(v, list) and v and all(isinstance(a, str) for a in v)
                                               for v in active.values()):
        return {"active": {}, "missing": [{"name": "*", "reason": "unreadable connector selection"}]}
    return {"active": active, "missing": missing if isinstance(missing, list) else []}


def consume(environ: MutableMapping[str, str]) -> dict[str, Any]:
    """The selection for this one CLI call, removed from `environ` so that nothing the turn starts (a delegated worker,
    a catalog probe) inherits connectors the launch record does not list."""
    selection = from_env(environ)
    for var in (ACTIVE_VAR, MISSING_VAR):
        environ.pop(var, None)
    return selection


def claude_args(active: dict[str, list[str]]) -> list[str]:
    if not active:
        return []
    servers = {name: {"type": "stdio", "command": argv[0], "args": argv[1:]} for name, argv in sorted(active.items())}
    return ["--mcp-config", json.dumps({"mcpServers": servers}, sort_keys=True)]


def codex_args(active: dict[str, list[str]]) -> list[str]:
    args: list[str] = []
    for name, argv in sorted(active.items()):
        args += ["-c", f"mcp_servers.{name}.command={json.dumps(argv[0])}",
                 "-c", f"mcp_servers.{name}.args={json.dumps(argv[1:])}"]
    return args
