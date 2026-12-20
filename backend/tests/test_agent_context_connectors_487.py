"""Spec 487: optional context connectors are selected once, applied by the mission shims and recorded per turn."""

from __future__ import annotations

import importlib.util
import json
import os
import runpy
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


conn = _load("relay_connectors")
report = _load("connector_report")


def _which(present: set[str]):
    return lambda program: f"/opt/bin/{program}" if program in present else None


def test_all_switches_off_selects_nothing_and_adds_no_variables() -> None:
    selection = conn.select({}, _which({"codebase-memory-mcp", "headroom", "context-mode"}))
    assert selection == {"active": {}, "missing": []}
    # Both variables are set even when empty, so an inherited value is overridden (full-diff review, finding 2).
    assert conn.to_env(selection) == {conn.ACTIVE_VAR: "{}", conn.MISSING_VAR: "[]"}
    assert conn.from_env(conn.to_env(selection)) == selection
    assert conn.from_env({}) == {"active": {}, "missing": []}
    assert conn.claude_args({}) == [] and conn.codex_args({}) == []


@pytest.mark.parametrize("name", sorted(conn.CONNECTORS))
def test_each_switch_on_present_and_missing(name: str) -> None:
    var, default = conn.CONNECTORS[name]
    on = conn.select({var: "1"}, _which({default[0]}))
    assert list(on["active"]) == [name] and on["active"][name][0] == f"/opt/bin/{default[0]}"
    assert on["missing"] == []
    absent = conn.select({var: "1"}, _which(set()))
    assert absent["active"] == {} and [m["name"] for m in absent["missing"]] == [name]
    assert conn.from_env(conn.to_env(absent)) == absent


def test_switch_may_name_its_own_command_line() -> None:
    selection = conn.select({"JARVISOS_CONNECTOR_HEADROOM": "headroom serve --mcp"}, _which({"headroom"}))
    assert selection["active"] == {"headroom": ["/opt/bin/headroom", "serve", "--mcp"]}


def test_cli_arguments_carry_exactly_the_selection() -> None:
    active = {"codebase_memory": ["/opt/bin/codebase-memory-mcp"]}
    flag, config = conn.claude_args(active)
    assert flag == "--mcp-config"
    assert json.loads(config) == {"mcpServers": {"codebase_memory": {"type": "stdio",
                                                                       "command": "/opt/bin/codebase-memory-mcp", "args": []}}}
    assert conn.codex_args(active) == ["-c", 'mcp_servers.codebase_memory.command="/opt/bin/codebase-memory-mcp"',
                                       "-c", "mcp_servers.codebase_memory.args=[]"]


def test_unreadable_selection_is_never_active() -> None:
    assert conn.from_env({conn.ACTIVE_VAR: "not json"})["active"] == {}
    assert conn.from_env({conn.ACTIVE_VAR: json.dumps({"x": "not a list"})})["active"] == {}


def _run_shim(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str],
              argv: list[str]) -> list[str]:
    entrypoint = SCRIPTS / "relay_mission_bin" / name
    real = tmp_path / f"{name}-real"
    real.write_text("real")
    main = runpy.run_path(str(entrypoint))["main"]
    monkeypatch.setattr("socket.gethostname", lambda: "jarvis-sandbox")
    monkeypatch.setenv("JARVISOS_MISSION_PROFILE", "1")
    monkeypatch.setenv(f"RELAY_{name.upper()}_REAL_BIN", str(real))
    for key in (conn.ACTIVE_VAR, conn.MISSING_VAR):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("sys.argv", [str(entrypoint), *argv])
    invoked: list[list[str]] = []

    def execv(path: str, args: list[str]) -> None:
        invoked.append(args[1:])
        raise RuntimeError("captured exec")

    monkeypatch.setattr("os.execv", execv)
    with pytest.raises(RuntimeError, match="captured exec"):
        main()
    return invoked[0]


def test_codex_shim_is_a_pass_through_when_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = ["exec", "--json", "-m", "gpt", "task"]
    assert _run_shim("codex", tmp_path, monkeypatch, {}, args) == args


def test_codex_shim_refuses_outside_the_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    main = runpy.run_path(str(SCRIPTS / "relay_mission_bin" / "codex"))["main"]
    monkeypatch.setattr("socket.gethostname", lambda: "ordinary-host")
    assert main() == 2


def test_shims_add_the_selected_connector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = conn.to_env({"active": {"headroom": ["/opt/bin/headroom", "mcp"]}, "missing": []})
    codex = _run_shim("codex", tmp_path, monkeypatch, env, ["exec", "task"])
    assert codex[:4] == conn.codex_args({"headroom": ["/opt/bin/headroom", "mcp"]}) and codex[4:] == ["exec", "task"]
    claude = _run_shim("claude", tmp_path, monkeypatch, env, ["-p", "task"])
    assert claude[:2] == ["-p", "task"] and claude[2] == "--mcp-config"
    assert claude[-2:] == ["--permission-mode", "bypassPermissions"]


def test_shims_do_not_pass_connectors_to_what_the_turn_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A worker or probe started inside the turn runs the same shim through PATH; it must get no connector.
    env = conn.to_env({"active": {"headroom": ["/opt/bin/headroom", "mcp"]}, "missing": []})
    for name, argv in (("codex", ["exec", "task"]), ("claude", ["-p", "task"])):
        first = _run_shim(name, tmp_path, monkeypatch, env, argv)
        assert any("headroom" in arg for arg in first)
        assert conn.ACTIVE_VAR not in os.environ and conn.MISSING_VAR not in os.environ
        nested: list[list[str]] = []

        def execv(path: str, args: list[str], nested: list[list[str]] = nested) -> None:
            nested.append(args[1:])
            raise RuntimeError("captured exec")

        monkeypatch.setattr("os.execv", execv)
        monkeypatch.setattr("sys.argv", [name, *argv])
        with pytest.raises(RuntimeError, match="captured exec"):
            runpy.run_path(str(SCRIPTS / "relay_mission_bin" / name))["main"]()
        assert not any("headroom" in arg or arg == "--mcp-config" for arg in nested[0])


def test_claude_shim_unchanged_when_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run_shim("claude", tmp_path, monkeypatch, {}, ["-p", "task"]) == [
        "-p", "task", "--permission-mode", "bypassPermissions"]


def _journal(path: Path, events: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in events))


def test_report_groups_marks_insufficient_and_keeps_missing(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = []
    for i in range(12):
        events += [{"event": "launch", "nonce": f"a{i}", "agent": "claude", "task": i, "connectors": []},
                   {"event": "settle", "nonce": f"a{i}", "session": f"s{i}", "agent": "claude", "outcome": "success",
                    "at": "2026-12-15T00:00:00Z", "coordinator_tokens": 1000 + i, "connectors": []}]
    events += [{"event": "launch", "nonce": "b0", "agent": "claude", "task": 0, "connectors": ["headroom"]},
               {"event": "settle", "nonce": "b0", "session": "t0", "agent": "claude", "outcome": "crash",
                "at": "2026-12-15T00:00:00Z", "coordinator_tokens": None, "connectors": ["headroom"]},
               {"event": "settle", "nonce": "x", "session": None, "outcome": "unresolved"}]
    _journal(tmp_path / "missions" / "m1" / "attempts.jsonl", events)
    groups = report.collect(tmp_path)
    assert groups[("claude", ())]["turns"] == 12 and len(groups[("claude", ())]["tasks"]) == 12
    trial = groups[("claude", ("headroom",))]
    assert trial["turns"] == 1 and trial["tokens"] == [] and trial["tokens_missing"] == 1
    lines = report.render(groups).splitlines()
    assert lines[1].endswith("comparable") and "\tnone\t" in lines[1]
    assert lines[2].split("\t")[4] == "-" and lines[2].endswith("insufficient")
    assert lines[1].split("\t")[-2] == "0.00" and lines[2].split("\t")[-2] == "0.00"


def test_report_counts_task_level_rework(tmp_path: Path) -> None:
    # Task 1 needed two settled turns, task 2 one: half of the group's tasks were reworked.
    events: list[dict[str, Any]] = []
    for nonce, task in (("a", 1), ("b", 1), ("c", 2)):
        events += [{"event": "launch", "nonce": nonce, "agent": "codex", "task": task, "connectors": []},
                   {"event": "settle", "nonce": nonce, "session": nonce, "agent": "codex", "outcome": "success",
                    "at": "2026-12-15T00:00:00Z", "coordinator_tokens": 10, "connectors": []}]
    _journal(tmp_path / "missions" / "m1" / "attempts.jsonl", events)
    assert report.render(report.collect(tmp_path)).splitlines()[1].split("\t")[-2] == "0.50"


def test_report_on_empty_root(tmp_path: Path) -> None:
    assert report.render(report.collect(tmp_path)).splitlines()[0].startswith("agent\t")


def test_report_falls_back_to_the_launch_when_settle_connectors_are_null(tmp_path: Path) -> None:
    events: list[dict[str, Any]] = [
        {"event": "launch", "nonce": "a", "agent": "claude", "task": 1, "connectors": ["headroom"]},
        {"event": "settle", "nonce": "a", "session": "a", "agent": "claude", "outcome": "success",
         "at": "2026-12-15T00:00:00Z", "coordinator_tokens": 10, "connectors": None},
        {"event": "settle", "nonce": ["bad"], "session": "b", "agent": "claude", "outcome": "success",
         "at": "2026-12-15T00:00:00Z", "connectors": [1]},
    ]
    _journal(tmp_path / "missions" / "m1" / "attempts.jsonl", events)
    assert set(report.collect(tmp_path)) == {("claude", ("headroom",)), ("claude", ("1",))}
