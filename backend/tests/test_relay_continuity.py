"""Spec 195: Relay provider continuity supervisor and Slack outbound monitor (offline, injected Relay)."""
from __future__ import annotations

import collections
import hashlib
import importlib.util
import json
import os
import runpy
import secrets
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "relay_continuity.py"
SPEC = importlib.util.spec_from_file_location("relay_continuity", SCRIPT)
assert SPEC and SPEC.loader
rc = importlib.util.module_from_spec(SPEC)
sys.modules["relay_continuity"] = rc
SPEC.loader.exec_module(rc)
rc_missions = sys.modules["relay_continuity_missions"]
rc_roadmap = sys.modules["relay_continuity_roadmap"]

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "relay_continuity"
T0 = datetime(2026, 10, 18, 8, 0, tzinfo=UTC)
HEAD = "20261018-080000-aaaaaa"
SECRET_URL = "https://hooks.slack.com/services/T000/B000/abcdefghijklmnopqrstuvwx"


# ---------------------------------------------------------------------------
# Harness


class Clock:
    def __init__(self, start: datetime = T0):
        self.t = start
        self.slept: list[float] = []

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += timedelta(seconds=seconds)


def write_turn(session_dir: Path, events: list[dict[str, Any]], *, agent: str = "claude", status: str = "propose_done",
               prompt: str = "task", number: int = 1, last_message: str | None = None,
               context_used_tokens: int | None = None) -> Path:
    turn = session_dir / "turns" / f"turn-{number:03d}"
    turn.mkdir(parents=True, exist_ok=True)
    (turn / "output.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    state_data: dict[str, Any] = {"agent_key": agent, "status": status}
    if context_used_tokens is not None:
        state_data["context_used_tokens"] = context_used_tokens
        state_data["metadata"] = {"context_used_tokens": context_used_tokens}
    (turn / "state.json").write_text(json.dumps(state_data))
    (turn / "prompt.md").write_text(prompt)
    if last_message is not None:
        (turn / "last-message.txt").write_text(last_message, encoding="utf-8")
    pin_to_t0(turn)
    return turn


def relay_prompt(task: str) -> str:
    """Relay's real prompt layout (v0.7.7): rules, then the task, then continuation context."""
    return (f"You are participating in a Relay-managed single-agent session.\n\n## Rules\n- Focus on the task.\n\n"
            f"## Task\n\n{task}\n\n\n## Continuation Context\n\n- This run continues prior relay session: x\n")


def copy_fixture(name: str, session_dir: Path) -> Path:
    turn = session_dir / "turns" / "turn-001"
    shutil.copytree(FIXTURES / name, turn)
    (turn / "prompt.md").write_text("fixture")
    pin_to_t0(turn)
    return turn


def pin_to_t0(turn: Path) -> None:
    """Date the turn output at the fake clock: the supervisor reads a printed reset relative to its mtime, so a
    wall-clock mtime makes reset parsing depend on the day the suite runs."""
    os.utime(turn / "output.jsonl", (T0.timestamp(), T0.timestamp()))


def claude_result(text: str = "done", *, error: bool = False, status: int | None = None) -> dict[str, Any]:
    return {"type": "result", "subtype": "success", "is_error": error, "result": text, "api_error_status": status,
            "terminal_reason": "api_error" if error else "completed"}


def tool_use(tid: str, name: str, **inp: Any) -> dict[str, Any]:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": inp}]}}


def tool_result(tid: str) -> dict[str, Any]:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "is_error": False}]}}


SUCCESS = [claude_result("ok")]
def claude_turn_events(text: str = "ok", *, input_tokens: int = 50_000,
                       cache_creation: int = 0, cache_read: int = 0) -> list[dict[str, Any]]:
    return [
        {"subtype": "init", "type": "system"},
        {"type": "assistant", "message": {
            "content": [{"type": "text", "text": text}],
            "usage": {
                "input_tokens": input_tokens,
                "cache_creation_input_tokens": cache_creation,
                "cache_read_input_tokens": cache_read,
                "output_tokens": 100,
            },
        }},
        claude_result("ok"),
    ]

CODEX_SUCCESS = [{"type": "thread.started"}, {"type": "turn.completed"}]
QUOTA = [claude_result("You've hit your session limit · resets 11:50pm (Europe/Rome)", error=True, status=429)]
CODEX_QUOTA = [{"type": "thread.started"}, {"type": "error", "message": "You've hit your usage limit. try again at 11:38 PM."},
               {"type": "turn.failed", "error": {"message": "You've hit your usage limit. try again at 11:38 PM."}}]
EAI = [claude_result("API Error: Can't reach the API server — check your internet or DNS (EAI_AGAIN)", error=True)]


class FakeProc:
    def __init__(self, pid: int | None):
        self.pid = pid


class FakeRelay(rc.RelayAdapter):
    """Relay runner double: each launch consumes one scripted turn and writes a real session directory."""

    def __init__(self, repo: Path, script: list[tuple[str, list[dict[str, Any]]] | None], readings: Any = None):
        super().__init__(repo)
        self.script = list(script)
        self.launches: list[dict[str, Any]] = []
        self.readings = readings
        self.clock: Clock | None = None
        (repo / ".agent-relay" / "sessions").mkdir(parents=True, exist_ok=True)
        self._conv_store = repo / ".agent-relay" / "conversations"
        self._conv_store.mkdir(parents=True, exist_ok=True)

    def conversation_store(self) -> Path:
        return self._conv_store

    def limits(self) -> dict[str, Any] | None:
        return self.readings() if callable(self.readings) else self.readings

    def start(self, agent: str, parent: str, task: str, turns: int,
              resume: str | None = None, **kwargs: Any) -> FakeProc:
        if not self.script:
            raise AssertionError("unexpected Relay invocation")
        self.launches.append({"agent": agent, "parent": parent, "task": task, "turns": turns,
                              "resume": resume, "at": self.clock.now() if self.clock else None, **kwargs})
        step = self.script.pop(0)
        self._current = (step, agent, task)
        return FakeProc(None)

    def finish(self, proc: FakeProc, timeout: float | None = None) -> Any:
        step, agent, task = self._current
        if step is None:
            return rc.RunResult(None, 1, False)
        _, events, *reported = step
        if callable(events):  # a reply that depends on the task (a diagnostic answers its own nonce)
            events = events(task)
        sid = f"20261018-{len(self.launches):06d}-{'b' * 6}"
        status = reported[0] if reported else "propose_done"
        last_msg = reported[1] if len(reported) > 1 else None
        tokens = reported[2] if len(reported) > 2 else None
        turn = write_turn(self.sessions_dir() / sid, events, agent=agent, prompt=relay_prompt(task),
                          status=status, last_message=last_msg, context_used_tokens=tokens)
        if agent in rc.NATIVE_AGENTS and not (turn / "native-result.json").exists():
            (turn / "native-result.json").write_text(
                json.dumps({"schema": "argon-coordinator.v1", "launched": True, "exit_code": 0, "quota": [], "reason": None,
                            "model": rc.relay_argon.model_for(agent, {}), "agent": agent})
            )
        return rc.RunResult(sid, 0, True)


class Env:
    def __init__(self, tmp: Path, script: list[Any] | None = None, *, readings: Any = None,
                 limits: Any = None, sender: Any = None):
        self.tmp = tmp
        self.repo = tmp / "repo"
        self.relay = FakeRelay(self.repo, script or [], readings)
        self.clock = Clock()
        self.relay.clock = self.clock
        self.fp = {"v": "fp0"}
        self.perm = {"v": "perm0"}
        self.conflicts: list[str] = []
        self.ledger: list[tuple[str, str]] = []
        self.logs: list[str] = []
        self.alive: dict[int, int] = {}
        self.sent: list[str] = []
        self.store = rc.Store(tmp / "control")
        self.jobs: dict[str, dict[str, Any]] = {}
        self.ci: dict[tuple[int, str], dict[str, Any]] = {}
        self.host = rc.Host(
            relay=self.relay, now=self.clock.now, sleep=self.clock.sleep, fingerprint=lambda: self.fp["v"],
            conflicts=lambda own: list(self.conflicts), pid_alive=self._alive,
            ledger=lambda kind, text: self.ledger.append((kind, text)), permissions_digest=lambda: self.perm["v"],
            log=self.logs.append,
            job_status=lambda jid: self.jobs.get(jid),
            pr_ci_status=lambda pr, sha: self.ci.get((pr, sha)),
            reachable=lambda: True,
            renewal_credentials=lambda: None)
        self.limits = limits or rc.Limits()
        self.sender = sender if sender is not None else self._send

    def _alive(self, pid: int, start: int | None) -> bool:
        left = self.alive.get(pid, 0)
        if left > 0:
            self.alive[pid] = left - 1
            if left == 1:
                # The adopted Relay run finishes while we wait.
                self.relay.finish_pending()
            return True
        return False

    def _send(self, text: str) -> str | None:
        self.sent.append(text)
        return None

    def head(self, events: list[dict[str, Any]] | None = None, *, fixture: str | None = None, agent: str = "claude",
             sid: str = HEAD) -> Path:
        session = self.relay.sessions_dir() / sid
        return copy_fixture(fixture, session) if fixture else write_turn(session, events or SUCCESS, agent=agent)

    def supervisor(self, turns: int = 1) -> Any:
        return rc.Supervisor(self.store, self.host, self.limits, turns=turns, sender=self.sender)

    def run(self, sid: str = HEAD, task: str | None = None) -> tuple[str, Any]:
        sup = self.supervisor()
        return sup.run(sid, task=task), sup

    def events(self) -> list[str]:
        """What the supervisor announced, paged or quiet (spec 490), from its journal; `sent` holds the Slack posts."""
        announced = []
        for line in self.store.journal_path.read_text(encoding="utf-8").splitlines() if self.store.journal_path.exists() else []:
            record = json.loads(line)
            if record.get("event") == "notify":
                announced.append(rc.render(record["name"], record["fields"]).splitlines()[0])
        return announced


def reading(agent: str, used: float, resets_at: datetime, as_of: datetime) -> dict[str, Any]:
    return {"agent_key": agent, "status": "ok", "as_of": rc.iso(as_of),
            "windows": [{"id": "session", "used_percent": used, "resets_at": rc.iso(resets_at)}]}


def room(env: Env, *agents: str, exhausted: dict[str, datetime] | None = None) -> Any:
    """Fresh limits readings at the env clock: listed agents have room, `exhausted` agents are capped until a time."""
    def readings() -> dict[str, Any]:
        now = env.clock.now()
        out = {a: reading(a, 5, now + timedelta(hours=5), now) for a in agents}
        for agent, until in (exhausted or {}).items():
            out[agent] = reading(agent, 100, until, now) if now < until else reading(agent, 5, now + timedelta(hours=5), now)
        return out
    return readings


# ---------------------------------------------------------------------------
# Classification from real recorded turns


@pytest.mark.parametrize(("fixture", "outcome", "agent", "relay_status"), [
    ("codex_usage_limit", "quota", "codex", "completed"),
    ("claude_eai_again", "transient", "claude", "completed"),
    ("claude_session_limit", "quota", "claude", "completed"),
    ("claude_session_limit_bg_killed", "quota", "claude", "completed"),
    ("claude_spend_limit", "quota", "claude", "completed"),
    ("claude_crash_no_terminal", "crash", "claude", None),
    ("claude_success", "success", "claude", "completed"),
    ("codex_success_misreported", "success", "codex", "continue"),
    ("claude_invalid_model", "unknown", "claude", "continue"),
])
def test_real_turns_classify_from_raw_evidence(fixture: str, outcome: str, agent: str, relay_status: str | None) -> None:
    report = rc.classify_turn(FIXTURES / fixture, ref=T0)
    assert (report.outcome, report.agent, report.relay_status) == (outcome, agent, relay_status)
    assert report.bad_lines == 0
    assert rc.gate(report) is None


@pytest.mark.parametrize("fixture", ["claude_raw_nel_in_tool_result_a", "claude_raw_nel_in_tool_result_b"])
def test_raw_line_separator_inside_a_record_is_not_unparseable(fixture: str) -> None:
    # Two held turns (directive b707): a subagent's fetched binary file put a raw U+0085 inside one JSON string.
    assert "\x85" in (FIXTURES / fixture / "output.jsonl").read_text(encoding="utf-8")
    report = rc.classify_turn(FIXTURES / fixture, ref=T0)
    assert (report.outcome, report.bad_lines, report.relay_status) == ("success", 0, "propose_done")
    assert rc.gate(report) is None


def test_native_reader_splits_records_on_newline_only(tmp_path: Path) -> None:
    out = tmp_path / "output.jsonl"
    out.write_text('{"a": "x\u0085y\u2028z"}\n\n{"b": 2}\n', encoding="utf-8")
    assert rc.relay_argon.read_events(out) == ([{"a": "x\x85y\u2028z"}, {"b": 2}], 1)


def test_relay_completed_status_never_means_success() -> None:
    for name in ("codex_usage_limit", "claude_eai_again", "claude_session_limit", "claude_spend_limit",
                 "claude_session_limit_bg_killed"):
        state = json.loads((FIXTURES / name / "state.json").read_text())
        assert state["status"] == "completed"
        assert rc.classify_turn(FIXTURES / name, ref=T0).outcome != "success"
    misreported = json.loads((FIXTURES / "codex_success_misreported" / "state.json").read_text())
    assert "couldn't reach" in misreported["summary"]
    assert rc.classify_turn(FIXTURES / "codex_success_misreported", ref=T0).outcome == "success"


def test_missing_and_empty_output_are_crashes(tmp_path: Path) -> None:
    turn = tmp_path / "turn-001"
    turn.mkdir()
    assert rc.classify_turn(turn).outcome == "crash"
    (turn / "output.jsonl").write_text("")
    assert rc.classify_turn(turn).detail == "output empty"


def test_torn_output_is_unparseable(tmp_path: Path) -> None:
    turn = write_turn(tmp_path / "s", [tool_use("t1", "Read", file_path="/x")])
    with open(turn / "output.jsonl", "a") as handle:
        handle.write('{"type": "result", "is_err')
    report = rc.classify_turn(turn)
    assert report.outcome == "crash" and report.bad_lines == 1
    assert rc.gate(report) == "output_unparseable"


@pytest.mark.parametrize(("text", "status", "expected"), [
    ("You've hit your monthly spend limit · your session limit resets 12:40pm (Europe/Rome)", 429, "spend_limit"),
    ("You've hit your weekly limit · resets Oct 20, 9am (Europe/Rome)", 429, "quota"),
    ("Invalid API key · Please run /login", 401, "auth"),
    ("OAuth token has expired", None, "auth"),
    ("API Error: 529 Overloaded", 529, "transient"),
    ("stream disconnected before completion", None, "transient"),
    ("There's an issue with the selected model", 404, "unknown"),
])
def test_text_classification(text: str, status: int | None, expected: str) -> None:
    assert rc.classify_text(text, status) == expected


def test_reset_times_are_parsed_as_next_occurrence() -> None:
    ref = datetime(2026, 10, 18, 20, 0, tzinfo=UTC)  # 22:00 in Rome
    assert rc.parse_reset("resets 11:50pm (Europe/Rome)", ref) == datetime(2026, 10, 18, 21, 50, tzinfo=UTC)
    assert rc.parse_reset("resets 4:20pm (Europe/Rome)", ref) == ref  # 5h40m behind: stale, due now
    assert rc.parse_reset("resets 1am (Europe/Rome)", ref) == datetime(2026, 10, 18, 23, 0, tzinfo=UTC)
    assert rc.parse_reset("resets Oct 20, 9am (Europe/Rome)", ref) == datetime(2026, 10, 20, 7, 0, tzinfo=UTC)
    rome = ZoneInfo("Europe/Rome")
    assert rc.parse_reset("try again at 11:38 PM.", ref, rome) == datetime(2026, 10, 18, 21, 38, tzinfo=UTC)
    assert rc.parse_reset("no time here", ref) is None
    # A time-only reset slightly behind the turn's end is stale: due now, not tomorrow.
    late = datetime(2026, 10, 18, 10, 45, tzinfo=UTC)  # 12:45 in Rome
    assert rc.parse_reset("resets 12:40pm (Europe/Rome)", late) == late
    assert rc.parse_reset("resets 4:20am (Europe/Rome)", late) == datetime(2026, 10, 19, 2, 20, tzinfo=UTC)


def test_spend_cap_with_timed_reset_is_a_session_quota(tmp_path: Path) -> None:
    report = rc.classify_turn(FIXTURES / "claude_spend_limit", ref=datetime(2026, 9, 24, 9, 0, tzinfo=UTC))
    assert report.outcome == "quota" and report.reset_at == "2026-09-24T10:40:00Z"
    turn = write_turn(tmp_path / "s", [claude_result("You've hit your monthly spend limit", error=True, status=429)])
    assert rc.classify_turn(turn).outcome == "spend_limit"


@pytest.mark.parametrize(("command", "kind"), [
    ("git status && git log -1", "read_only"),
    ("cd /x && git fetch -q && gh pr checks 5", "read_only"),
    ("git push origin HEAD", "external"),
    ("(cd x && git push)", "external"),
    ("echo $(git push)", "external"),
    ("x=`gh pr merge 3`", "external"),
    ("gh pr merge 828 --merge --match-head-commit abc", "external"),
    ("gh api repos/a/b/pulls -X PATCH -f state=closed", "external"),
    ("gh api repos/a/b/pulls", "read_only"),
    ("curl -s https://example.com", "read_only"),
    ("curl -X POST -d x https://example.com", "external"),
    ("git commit -qm \"$(cat <<'EOF'\nmsg; git push\nEOF\n)\"", "local_write"),
    ("cat > f.py <<'EOF'\ngit push\nrm -rf /\nEOF", "local_write"),
    ("echo 'a; git push' | grep x", "read_only"),
    ("sed -i s/a/b/ f", "local_write"),
    ("sleep 30 &", "background"),
    ("nohup python3 run.py > log 2>&1 &", "unknown"),
    ("python3 scripts/devctx.py recover", "read_only"),
    ("python3 scripts/devctx.py note finding x", "local_write"),
    ("find . -name x -exec rm {} \\;", "unknown"),
    ("for f in a b; do cat $f; done", "read_only"),
    ("ls > out.txt", "local_write"),
    ("ls >/dev/null 2>&1", "read_only"),
])
def test_command_effect_classes(command: str, kind: str) -> None:
    assert rc.classify_command(command)[0] == kind


def test_subagent_calls_settle_with_their_parent(tmp_path: Path) -> None:
    child = tool_use("c1", "Bash", command="git push")
    child["parent_tool_use_id"] = "p1"
    turn = write_turn(tmp_path / "s", [tool_use("p1", "Agent"), child, tool_result("p1"), claude_result("ok")])
    report = rc.classify_turn(turn)
    assert report.in_flight == []
    assert {c.label for c in report.effects} == {"Agent", "git push"}


# ---------------------------------------------------------------------------
# Continuation policy


def test_choose_skips_current_coordinator_with_low_headroom(tmp_path: Path) -> None:
    env = Env(tmp_path, readings={"claude": reading("claude", 86, T0 + timedelta(days=5), T0),
                                  "codex": reading("codex", 10, T0 + timedelta(days=5), T0)})
    assert env.supervisor()._choose("claude") == "codex"


def test_choose_keeps_first_available_when_everyone_is_low(tmp_path: Path) -> None:
    env = Env(tmp_path, readings={"claude": reading("claude", 86, T0 + timedelta(days=5), T0),
                                  "codex": reading("codex", 90, T0 + timedelta(days=5), T0)})
    assert env.supervisor()._choose("claude") == "claude"


@pytest.mark.parametrize("kind", ["missing", "stale", "unusable"])
def test_choose_does_not_treat_unproven_headroom_as_low(tmp_path: Path, kind: str) -> None:
    readings = {"codex": reading("codex", 10, T0 + timedelta(days=5), T0)}
    if kind == "stale":
        readings["claude"] = reading("claude", 86, T0 + timedelta(days=5), T0 - timedelta(hours=2))
    elif kind == "unusable":
        readings["claude"] = reading("claude", 86, T0 - timedelta(hours=1), T0)
    env = Env(tmp_path, readings=readings)
    assert env.supervisor()._choose("claude") == "claude"


def test_choose_skips_native_coordinator_with_low_headroom(tmp_path: Path) -> None:
    env = Env(tmp_path, readings={"claude": reading("claude", 10, T0 + timedelta(days=5), T0)})
    env.relay.argon_limits = lambda agent: {"windows": [{"used_percent": 86}]} if agent == "argon" else None
    assert env.supervisor()._choose("argon") == "claude"


def test_last_completed_agent_outside_preferred_seeds_preferred(tmp_path: Path) -> None:
    # Acceptance criterion 2: A last completed agent outside PREFERRED_AGENTS (codex) seeds the
    # next mission with PREFERRED, launches claude, and emits no spurious provider-switched ledger/notification.
    root = tmp_path / "control"
    env = Env(tmp_path, [("claude", SUCCESS, "propose_done")])
    env.relay.readings = {
        "claude": reading("claude", 30, T0 + timedelta(days=5), T0),
        "codex": reading("codex", 20, T0 + timedelta(days=5), T0),
    }

    def factory(store: Any, _m: Any) -> rc.Supervisor:
        return rc.Supervisor(store, env.host, env.limits, sender=env.sender)

    # 1. Previous mission completed on codex (outside PREFERRED_AGENTS)
    m_codex = mission_def("cycle codex", mid="m-20261018T080001Z-aabbc1", submitted=T0)
    _write_mission(root, m_codex)
    store_codex = rc.mission_store(root, m_codex["id"])
    state_codex = rc.default_state()
    state_codex.update({
        "phase": "idle",
        "agent": "codex",
        "mission": {
            "id": m_codex["id"],
            "next": 1,
            "total": 1,
            "done": [{"task": 0, "outcome": "verified"}],
            "completed_at": rc.iso(T0),
        },
    })
    store_codex.save(state_codex, T0)

    # 2. Next mission with no initial state definition
    m_next = mission_def("cycle next", mid="m-20261018T080002Z-aabbc2", submitted=T0 + timedelta(seconds=1))
    _write_mission(root, m_next)

    mid_next = m_next["id"]
    outcome = rc.serve_step(root, factory, conflicts=lambda: [], now=lambda: T0 + timedelta(seconds=1))
    assert outcome == f"ran:{mid_next}:idle"

    # Verify state was seeded with PREFERRED ("claude")
    next_store = rc.mission_store(root, mid_next)
    saved_state = next_store.load()
    assert saved_state["agent"] == rc.PREFERRED
    assert saved_state["agent"] == "claude"

    # Proving real serve_step/Supervisor launched claude without spurious provider switch
    assert len(env.relay.launches) == 1
    assert env.relay.launches[0]["agent"] == "claude"
    assert not any("switched coordinator" in text for _, text in env.ledger)
    assert not any("cambiato assistente" in msg for msg in env.sent)


def test_choose_headroom_ordering_prefers_agent_with_more_free_room(tmp_path: Path) -> None:
    # Acceptance criterion 3: Seeded agent (claude) is low. Between argon and agy_opus,
    # agy_opus has more room (70% vs 40%), so agy_opus is chosen despite tuple order.
    env = Env(tmp_path, readings={"claude": reading("claude", 90, T0 + timedelta(days=5), T0)})
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 60 if a == "argon" else 30}]} if a in ("argon", "agy_opus") else None
    assert env.supervisor()._choose("claude") == "agy_opus"

    # When argon has more room (70% vs 40%), argon is chosen.
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 30 if a == "argon" else 60}]} if a in ("argon", "agy_opus") else None
    assert env.supervisor()._choose("claude") == "argon"

    # With equal room (both 50%), tuple order decides (argon before agy_opus).
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 50}]} if a in ("argon", "agy_opus") else None
    assert env.supervisor()._choose("claude") == "argon"


def test_choose_ranks_agents_without_usable_reading_after_those_with_room(tmp_path: Path) -> None:
    # Acceptance criterion 4: An agent with no usable reading is chosen only after every
    # available agent with a usable reading and enough room.
    # Seeded agent argon is low on headroom (85% used, 15% room).
    # claude has no usable reading (empty readings dict), while agy_opus has room (40% used, 60% room).
    env = Env(tmp_path, readings={})
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 85 if a == "argon" else 40}]} if a in ("argon", "agy_opus") else None
    assert env.supervisor()._choose("argon") == "agy_opus"

    # When claude has a usable reading with room (30% used) and agy_opus has no usable reading, claude is chosen.
    env = Env(tmp_path, readings={"claude": reading("claude", 30, T0 + timedelta(days=5), T0)})
    env.relay.argon_limits = lambda a: (
        {"windows": [{"used_percent": 85}]} if a == "argon"
        else {"windows": [{"used_percent": -5}]} if a == "agy_opus"
        else None
    )
    assert env.supervisor()._choose("argon") == "claude"

    # When neither has a usable reading, tuple order applies as today (claude before agy_opus).
    env = Env(tmp_path, readings={})
    env.relay.argon_limits = lambda a: (
        {"windows": [{"used_percent": 85}]} if a == "argon"
        else {"windows": [{"used_percent": -5}]} if a == "agy_opus"
        else None
    )
    assert env.supervisor()._choose("argon") == "claude"

    # When an agent with a usable reading is LOW on headroom, an agent with no usable reading is chosen over it.
    # claude (seeded) is low (90% used). argon has a usable reading but is LOW (85% used -> 15% room < 25%).
    # agy_opus has no usable reading (used_percent -5). agy_opus is chosen because argon has low headroom.
    env = Env(tmp_path, readings={"claude": reading("claude", 90, T0 + timedelta(days=5), T0)})
    env.relay.argon_limits = lambda a: (
        {"windows": [{"used_percent": 85}]} if a == "argon"
        else {"windows": [{"used_percent": -5}]} if a == "agy_opus"
        else None
    )
    assert env.supervisor()._choose("claude") == "agy_opus"


def test_choose_all_low_fallback_and_codex_last_resort(tmp_path: Path) -> None:
    # Acceptance criterion 5: When every available agent is low, the first available one in the
    # headroom ordering is returned, and codex is chosen only when no preferred agent is available.

    # 1. Every available agent is low. current (claude) is in cooldown.
    # argon has 20% room (80% used), agy_opus has 15% room (85% used), codex has 5% room (95% used).
    # Headroom ordering of remaining preferred agents: argon (20%) before agy_opus (15%).
    # Since all are low, first available in headroom ordering (argon) is returned. codex is NOT chosen.
    env = Env(tmp_path, readings={
        "claude": reading("claude", 90, T0 + timedelta(days=5), T0),
        "codex": reading("codex", 95, T0 + timedelta(days=5), T0),
    })
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 80 if a == "argon" else 85}]} if a in ("argon", "agy_opus") else None
    sup = env.supervisor()
    sup.state["cooldowns"]["claude"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    assert sup._choose("claude") == "argon"

    # If agy_opus has 22% room and argon has 18% room, agy_opus is first available in headroom order.
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 82 if a == "argon" else 78}]} if a in ("argon", "agy_opus") else None
    sup = env.supervisor()
    sup.state["cooldowns"]["claude"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    assert sup._choose("claude") == "agy_opus"

    # 2. Codex is chosen only when no preferred agent is available.
    # All preferred agents in cooldown / unavailable; codex is available (even if low).
    env = Env(tmp_path, readings={"codex": reading("codex", 95, T0 + timedelta(days=5), T0)})
    env.relay.argon_limits = lambda a: None
    sup = env.supervisor()
    sup.state["cooldowns"]["claude"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    assert sup._choose("claude") == "codex"


def test_choose_hydrogen_fallback_and_headroom_order(tmp_path: Path) -> None:
    # Required test 2: Outside the spend-down window, _choose picks claude, argon, agy_opus,
    # then codex ahead of hydrogen when each in turn has headroom, and picks hydrogen
    # when the earlier four are below min_free_percent or unavailable.
    env = Env(tmp_path, readings={
        "claude": reading("claude", 30, T0 + timedelta(days=5), T0),
        "codex": reading("codex", 30, T0 + timedelta(days=5), T0),
    })
    # Reset is 48 hours away (outside spend-down SPEND_DOWN=24h)
    env.relay.argon_limits = lambda a: {
        "windows": [
            {"id": "gemini-5h" if a != "agy_opus" else "3p-5h", "used_percent": 30},
            {"id": "gemini-weekly" if a != "agy_opus" else "3p-weekly", "used_percent": 30, "resets_at": rc.iso(T0 + timedelta(hours=48))},
        ]
    }
    sup = env.supervisor()

    # When switching from codex, claude has headroom -> picks claude
    assert sup._choose("codex") == "claude"

    # When claude is low (90% used), neon has headroom -> picks neon
    env.relay.readings["claude"] = reading("claude", 90, T0 + timedelta(days=5), T0)
    assert sup._choose("claude") == "neon"

    # When neon is low (90% used), argon has headroom -> picks argon
    env.relay.argon_limits = lambda a: {
        "windows": [
            {"id": "gemini-5h" if a != "agy_opus" else "3p-5h", "used_percent": 90 if a == "neon" else 30},
            {"id": "gemini-weekly" if a != "agy_opus" else "3p-weekly", "used_percent": 90 if a == "neon" else 30, "resets_at": rc.iso(T0 + timedelta(hours=48))},
        ]
    }
    assert sup._choose("claude") == "argon"

    # When argon is also low (90% used), agy_opus has headroom -> picks agy_opus
    env.relay.argon_limits = lambda a: {
        "windows": [
            {"id": "gemini-5h" if a != "agy_opus" else "3p-5h", "used_percent": 90 if a in ("neon", "argon") else 30},
            {"id": "gemini-weekly" if a != "agy_opus" else "3p-weekly", "used_percent": 90 if a in ("neon", "argon") else 30, "resets_at": rc.iso(T0 + timedelta(hours=48))},
        ]
    }
    assert sup._choose("claude") == "agy_opus"

    # When agy_opus is also low (90% used), codex has headroom -> picks codex
    env.relay.argon_limits = lambda a: {
        "windows": [
            {"id": "gemini-5h" if a != "agy_opus" else "3p-5h", "used_percent": 90 if a in ("neon", "argon", "agy_opus") else 30},
            {"id": "gemini-weekly" if a != "agy_opus" else "3p-weekly", "used_percent": 90 if a in ("neon", "argon", "agy_opus") else 30, "resets_at": rc.iso(T0 + timedelta(hours=48))},
        ]
    }
    assert sup._choose("claude") == "codex"

    # When codex is also low (90% used), but hydrogen has headroom (30% used) -> picks hydrogen
    env.relay.readings["codex"] = reading("codex", 90, T0 + timedelta(days=5), T0)
    assert sup._choose("claude") == "hydrogen"

    # When the earlier 4 are unavailable (in cooldown), hydrogen with headroom is chosen
    env.relay.readings["claude"] = reading("claude", 30, T0 + timedelta(days=5), T0)
    env.relay.readings["codex"] = reading("codex", 30, T0 + timedelta(days=5), T0)
    sup.state["cooldowns"]["claude"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    sup.state["cooldowns"]["neon"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    sup.state["cooldowns"]["argon"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    sup.state["cooldowns"]["agy_opus"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    sup.state["cooldowns"]["codex"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    assert sup._choose("claude") == "hydrogen"


def test_choose_hydrogen_spend_down_exception(tmp_path: Path) -> None:
    # Required test 3: When gemini-weekly resets in 6 hours (<= 24h) and has >= min_free_percent free,
    # _choose selects hydrogen on the next switch ahead of claude/codex and records gemini_spend_down
    # in the switch decision.
    env = Env(tmp_path, readings={
        "claude": reading("claude", 30, T0 + timedelta(days=5), T0),
        "codex": reading("codex", 30, T0 + timedelta(days=5), T0),
    })
    # hydrogen has gemini-weekly resetting in 6 hours with 40% free (60% used)
    # argon and agy_opus have room
    env.relay.argon_limits = lambda a: {
        "windows": [
            {"id": "gemini-5h", "used_percent": 30},
            {"id": "gemini-weekly", "used_percent": 60, "resets_at": rc.iso(T0 + timedelta(hours=6))},
        ]
    } if a == "hydrogen" else {
        "windows": [
            {"id": "3p-5h" if a == "agy_opus" else "gemini-5h", "used_percent": 30},
            {"id": "3p-weekly" if a == "agy_opus" else "gemini-weekly", "used_percent": 30, "resets_at": rc.iso(T0 + timedelta(days=5))},
        ]
    }
    sup = env.supervisor()

    # Sticky coordinator: if current is claude and available with room, claude is kept
    assert sup._choose("claude") == "claude"

    # On next switch (e.g. claude in cooldown/unavailable), hydrogen is chosen ahead of argon/agy_opus/codex
    sup.state["cooldowns"]["claude"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    sup.state["last_outcome"] = "quota"
    chosen = sup._choose("claude")
    assert chosen == "hydrogen"

    # Switch decision records gemini_spend_down
    decisions = [text for kind, text in env.ledger if kind == "decision" and "switched coordinator" in text]
    assert len(decisions) == 1
    assert "gemini_spend_down" in decisions[0]
    assert "switched coordinator claude -> hydrogen (gemini_spend_down)" in decisions[0]

    # One provider_switched notification sent
    assert any("cambiato assistente" in msg for msg in env.events())


def test_choose_hydrogen_spend_down_not_triggered_when_too_far_or_low_room(tmp_path: Path) -> None:
    # Required test 4: When gemini-weekly resets in 36 hours (> 24h) or has < min_free_percent free,
    # _choose does not trigger the spend-down exception.
    env = Env(tmp_path, readings={
        "claude": reading("claude", 30, T0 + timedelta(days=5), T0),
        "codex": reading("codex", 30, T0 + timedelta(days=5), T0),
    })

    # Case A: reset is 36 hours away (> 24h SPEND_DOWN)
    env.relay.argon_limits = lambda a: {
        "windows": [
            {"id": "gemini-5h", "used_percent": 30},
            {"id": "gemini-weekly", "used_percent": 40, "resets_at": rc.iso(T0 + timedelta(hours=36))},
        ]
    } if a == "hydrogen" else {
        "windows": [{"id": "gemini-5h", "used_percent": 30}, {"id": "gemini-weekly", "used_percent": 30}]
    }
    sup = env.supervisor()
    sup.state["cooldowns"]["claude"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    # claude is unavailable; neon has room; hydrogen spend-down does NOT trigger, so neon is chosen
    assert sup._choose("claude") == "neon"
    decisions = [text for kind, text in env.ledger if kind == "decision" and "switched coordinator" in text]
    assert not any("gemini_spend_down" in d for d in decisions)

    # Case B: reset is in 6 hours (<= 24h) but free percent is < min_free_percent (e.g. 85% used -> 15% free < 25%)
    env.ledger.clear()
    env.relay.argon_limits = lambda a: {
        "windows": [
            {"id": "gemini-5h", "used_percent": 30},
            {"id": "gemini-weekly", "used_percent": 85, "resets_at": rc.iso(T0 + timedelta(hours=6))},
        ]
    } if a == "hydrogen" else {
        "windows": [{"id": "gemini-5h", "used_percent": 30}, {"id": "gemini-weekly", "used_percent": 30}]
    }
    sup = env.supervisor()
    sup.state["cooldowns"]["claude"] = {"until": rc.iso(T0 + timedelta(hours=1))}
    assert sup._choose("claude") == "neon"
    decisions = [text for kind, text in env.ledger if kind == "decision" and "switched coordinator" in text]
    assert not any("gemini_spend_down" in d for d in decisions)


def test_available_clears_limits_cooldown_with_null_until_but_keeps_manual(tmp_path: Path) -> None:
    env = Env(tmp_path)
    sup = env.supervisor()
    sup.state["cooldowns"]["neon"] = {"until": None, "source": "limits", "reason": "quota", "since": rc.iso(T0 - timedelta(hours=2))}
    sup.state["cooldowns"]["argon"] = {"until": None, "source": "manual", "reason": "spend_limit", "since": rc.iso(T0 - timedelta(hours=2))}
    env.relay.argon_limits = lambda a: {
        "as_of": rc.iso(T0),
        "windows": [{"id": "gemini-5h", "used_percent": 1}, {"id": "gemini-weekly", "used_percent": 1}],
    }
    assert sup.available("neon") is True
    assert "neon" not in sup.state["cooldowns"]
    assert sup.available("argon") is False
    assert "argon" in sup.state["cooldowns"]


def test_new_mission_never_seeds_on_hydrogen(tmp_path: Path) -> None:
    # Acceptance criterion 2: With claude, argon and agy_opus available with room, a new mission
    # never runs on hydrogen, including after a mission that hydrogen completed (seeded with PREFERRED).
    root = tmp_path / "control"
    env = Env(tmp_path, [("claude", SUCCESS, "propose_done")])
    env.relay.readings = {"claude": reading("claude", 30, T0 + timedelta(days=5), T0)}
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 30}]} if a in ("argon", "agy_opus", "hydrogen") else None

    def factory(store, m):
        return rc.Supervisor(store, env.host, env.limits, sender=env.sender)

    # 1. Previous mission completed on hydrogen (outside PREFERRED_AGENTS)
    m_hydrogen = mission_def("cycle hydrogen", mid="m-20261018T080001Z-aabbc1", submitted=T0)
    _write_mission(root, m_hydrogen)
    store_hydrogen = rc.mission_store(root, m_hydrogen["id"])
    state_hydrogen = rc.default_state()
    state_hydrogen.update({
        "phase": "idle",
        "agent": "hydrogen",
        "mission": {
            "id": m_hydrogen["id"],
            "next": 1,
            "total": 1,
            "done": [{"task": 0, "outcome": "verified"}],
            "completed_at": rc.iso(T0),
        },
    })
    store_hydrogen.save(state_hydrogen, T0)

    # 2. Next mission with no initial state definition
    m_next = mission_def("cycle next", mid="m-20261018T080002Z-aabbc2", submitted=T0 + timedelta(seconds=1))
    _write_mission(root, m_next)

    mid_next = m_next["id"]
    outcome = rc.serve_step(root, factory, conflicts=lambda: [], now=lambda: T0 + timedelta(seconds=1))
    assert outcome == f"ran:{mid_next}:idle"

    # Verify state was seeded with PREFERRED ("claude"), not "hydrogen"
    next_store = rc.mission_store(root, mid_next)
    saved_state = next_store.load()
    assert saved_state["agent"] == rc.PREFERRED
    assert saved_state["agent"] == "claude"


def test_low_headroom_and_free_room_conformance(tmp_path: Path) -> None:
    # Acceptance criterion 6: low_headroom returns identical results and is backed by free_room.
    # Usable reading with room (30% free >= 25%)
    env = Env(tmp_path, readings={"claude": reading("claude", 70, T0 + timedelta(days=1), T0)})
    sup = env.supervisor()
    assert sup.free_room("claude") == 30.0
    assert not sup.low_headroom("claude")

    # Usable reading with low headroom (20% free < 25%)
    env = Env(tmp_path, readings={"claude": reading("claude", 80, T0 + timedelta(days=1), T0)})
    sup = env.supervisor()
    assert sup.free_room("claude") == 20.0
    assert sup.low_headroom("claude")

    # Multiple windows: smallest free room over windows is returned
    multi = {
        "agent_key": "claude", "status": "ok", "as_of": rc.iso(T0),
        "windows": [
            {"id": "session", "used_percent": 50, "resets_at": rc.iso(T0 + timedelta(days=1))},
            {"id": "weekly", "used_percent": 85, "resets_at": rc.iso(T0 + timedelta(days=3))},
        ],
    }
    env = Env(tmp_path, readings={"claude": multi})
    sup = env.supervisor()
    assert sup.free_room("claude") == 15.0
    assert sup.low_headroom("claude")

    # Stale or unusable readings return None and low_headroom is False
    stale = reading("claude", 90, T0 + timedelta(days=1), T0 - timedelta(hours=2))
    env = Env(tmp_path, readings={"claude": stale})
    sup = env.supervisor()
    assert sup.free_room("claude") is None
    assert not sup.low_headroom("claude")

    past_reset = reading("claude", 90, T0 - timedelta(hours=1), T0)
    env = Env(tmp_path, readings={"claude": past_reset})
    sup = env.supervisor()
    assert sup.free_room("claude") is None
    assert not sup.low_headroom("claude")

    # Native agents
    env = Env(tmp_path)
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 80}]} if a == "argon" else None
    sup = env.supervisor()
    assert sup.free_room("argon") == 20.0
    assert sup.low_headroom("argon")

    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 60}]} if a == "argon" else None
    sup = env.supervisor()
    assert sup.free_room("argon") == 40.0
    assert not sup.low_headroom("argon")

    # Missing native limits
    env.relay.argon_limits = lambda a: None
    sup = env.supervisor()
    assert sup.free_room("argon") is None
    assert not sup.low_headroom("argon")


def test_choose_reads_quota_at_most_once_per_agent_per_choice(tmp_path: Path) -> None:
    # Scope item 2/3: quota readings stay at most one per agent per decision.
    class CountingSupervisor(rc.Supervisor):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.readings_by_agent: dict[str, int] = collections.defaultdict(int)

        def _raw_reading(self, agent: str) -> dict[str, Any] | None:
            self.readings_by_agent[agent] += 1
            return super()._raw_reading(agent)

    argon_reads: dict[str, int] = collections.defaultdict(int)
    limits_reads = 0

    def track_argon(a: str, fn: Callable[[str], dict[str, Any] | None]) -> dict[str, Any] | None:
        argon_reads[a] += 1
        return fn(a)

    # 1. Seeded agent claude is low on headroom, argon is low, agy_opus is low, codex has room.
    # _choose evaluates every candidate in order, proving at most one quota reading per agent.
    env = Env(
        tmp_path,
        readings={
            "claude": reading("claude", 90, T0 + timedelta(days=5), T0),
            "codex": reading("codex", 20, T0 + timedelta(days=5), T0),
        },
    )
    def base_argon(a: str) -> dict[str, Any] | None:
        return {"windows": [{"used_percent": 85 if a == "argon" else 80}]} if a in ("argon", "agy_opus") else None

    env.relay.argon_limits = lambda a: track_argon(a, base_argon)
    orig_limits = env.relay.limits

    def track_limits() -> dict[str, Any] | None:
        nonlocal limits_reads
        limits_reads += 1
        return orig_limits()

    env.relay.limits = track_limits
    sup = CountingSupervisor(env.store, env.host, env.limits, sender=env.sender)
    assert sup._choose("claude") == "codex"
    assert sup.readings_by_agent["claude"] == 1
    assert sup.readings_by_agent["codex"] == 1
    assert argon_reads["argon"] == 1
    assert argon_reads["agy_opus"] == 1
    assert limits_reads == 1

    # 2. When seeded agent (claude) has headroom, codex is never read,
    # native agents are not probed, and healthy claude is kept directly.
    argon_reads.clear()
    limits_reads = 0
    sup2 = CountingSupervisor(env.store, env.host, env.limits, sender=env.sender)
    env.relay.readings = {
        "claude": reading("claude", 30, T0 + timedelta(days=5), T0),
        "codex": reading("codex", 20, T0 + timedelta(days=5), T0),
    }
    assert sup2._choose("claude") == "claude"
    assert sup2.readings_by_agent["claude"] == 1
    assert sup2.readings_by_agent["codex"] == 0
    assert argon_reads["argon"] == 0
    assert argon_reads["agy_opus"] == 0
    assert limits_reads == 1

    # 3. Seeded with a non-preferred agent (codex): preferred agents are ordered by headroom,
    # codex is not re-read, and no agent is read more than once.
    argon_reads.clear()
    limits_reads = 0
    sup3 = CountingSupervisor(env.store, env.host, env.limits, sender=env.sender)
    env.relay.readings = {
        "claude": reading("claude", 90, T0 + timedelta(days=5), T0),
        "codex": reading("codex", 20, T0 + timedelta(days=5), T0),
    }
    def base_argon3(a: str) -> dict[str, Any] | None:
        return {"windows": [{"used_percent": 30 if a == "argon" else 90}]} if a in ("argon", "agy_opus") else None

    env.relay.argon_limits = lambda a: track_argon(a, base_argon3)
    assert sup3._choose("codex") == "argon"
    assert sup3.readings_by_agent["claude"] == 1
    assert sup3.readings_by_agent["codex"] == 0
    assert argon_reads["argon"] == 1
    assert limits_reads == 1


def test_choose_healthy_current_does_not_abort_on_raising_native_probe(tmp_path: Path) -> None:
    # A healthy current coordinator is kept without probing remaining agents;
    # a native probe that raises does not abort the decision.
    env = Env(tmp_path, readings={"claude": reading("claude", 30, T0 + timedelta(days=5), T0)})
    def probe_raises(_agent: str) -> Any:
        raise RuntimeError("native quota probe failed")
    env.relay.argon_limits = probe_raises
    sup = env.supervisor()
    assert sup._choose("claude") == "claude"


def test_choose_snapshot_restore_on_return_and_raise(tmp_path: Path) -> None:
    # Snapshot is restored to previous value (None) on normal return and on exceptions.
    env = Env(tmp_path, readings={"claude": reading("claude", 90, T0 + timedelta(days=5), T0)})
    argon_reads: list[str] = []
    def probe(a: str) -> dict[str, Any] | None:
        argon_reads.append(a)
        return {"windows": [{"used_percent": 30 if a == "argon" else 80}]} if a in ("argon", "agy_opus") else None
    env.relay.argon_limits = probe
    sup = env.supervisor()

    assert sup._snapshot is None
    assert sup._choose("claude") == "argon"
    # 1. sup._snapshot is None after _choose returns
    assert sup._snapshot is None

    # 2. A second _choose re-reads (no stale reading reused)
    env.clock.sleep(150)
    env.relay.readings = {"claude": reading("claude", 20, T0 + timedelta(days=5), T0)}
    argon_reads_before = len(argon_reads)
    assert sup._choose("claude") == "claude"
    assert sup._snapshot is None
    # Claude was healthy so remaining agents were not read again
    assert len(argon_reads) == argon_reads_before

    # 3. sup._snapshot is restored when _choose raises
    def raising_probe(_a: str) -> Any:
        raise RuntimeError("quota probe exploded")

    env.clock.sleep(150)
    env.relay.readings = {"claude": reading("claude", 90, T0 + timedelta(days=5), T0)}
    env.relay.argon_limits = raising_probe
    with pytest.raises(RuntimeError, match="quota probe exploded"):
        sup._choose("claude")
    assert sup._snapshot is None


def test_choose_changing_readings_across_calls_exposes_double_read(tmp_path: Path) -> None:
    # A single validated per-decision snapshot prevents double reads when provider
    # readings fluctuate between availability and headroom checks.
    argon_reads: dict[str, int] = collections.defaultdict(int)
    limits_reads = 0

    # 1. Native replacement agent has room on call 1 (20% used), but blocked on call 2 (100% used).
    # If double-read, free_room ranks argon first, but available blocks it and sets cooldown.
    # The per-decision snapshot ensures exactly one read: argon is chosen and not placed on cooldown.
    env = Env(
        tmp_path,
        readings={
            "claude": reading("claude", 90, T0 + timedelta(days=5), T0),
            "codex": reading("codex", 20, T0 + timedelta(days=5), T0),
        },
    )

    def argon_flip(a: str) -> dict[str, Any] | None:
        argon_reads[a] += 1
        if a == "argon":
            return {"windows": [{"used_percent": 20 if argon_reads[a] == 1 else 100}]}
        if a == "agy_opus":
            return {"windows": [{"used_percent": 50}]}
        return None

    orig_limits = env.relay.limits

    def count_limits() -> dict[str, Any] | None:
        nonlocal limits_reads
        limits_reads += 1
        return orig_limits()

    env.relay.argon_limits = argon_flip
    env.relay.limits = count_limits
    sup = env.supervisor()

    assert sup._choose("claude") == "argon"
    assert argon_reads["argon"] == 1
    assert argon_reads["agy_opus"] == 1
    assert limits_reads == 1
    assert "argon" not in sup.state["cooldowns"]

    # 2. Native current coordinator (argon) has room on call 1 (20% used), but low on call 2 (90% used).
    # If double-read, available accepts argon, but low_headroom rejects it.
    # The snapshot ensures argon is kept based on the single reading.
    argon_reads.clear()
    limits_reads = 0
    env2 = Env(
        tmp_path,
        readings={
            "claude": reading("claude", 90, T0 + timedelta(days=5), T0),
            "codex": reading("codex", 20, T0 + timedelta(days=5), T0),
        },
    )

    def argon_current_flip(a: str) -> dict[str, Any] | None:
        argon_reads[a] += 1
        if a == "argon":
            return {"windows": [{"used_percent": 20 if argon_reads[a] == 1 else 90}]}
        if a == "agy_opus":
            return {"windows": [{"used_percent": 50}]}
        return None

    env2.relay.argon_limits = argon_current_flip
    env2.relay.limits = count_limits
    sup2 = env2.supervisor()

    assert sup2._choose("argon") == "argon"
    assert argon_reads["argon"] == 1
    assert limits_reads == 0
    assert "argon" not in sup2.state["cooldowns"]

    # 3. Seeded agent claude has room on call 1 (30% used), but low on call 2 (90% used).
    # Advancing the clock past the 2-minute limits cache during the read proves that
    # the non-native snapshot branch in reading() prevents re-reading and keeps claude.
    limits_call_count = 0

    def limits_flip() -> dict[str, Any] | None:
        nonlocal limits_call_count
        limits_call_count += 1
        env3.clock.sleep(150)
        return {
            "claude": reading("claude", 30 if limits_call_count == 1 else 90, T0 + timedelta(days=5), T0),
            "codex": reading("codex", 20, T0 + timedelta(days=5), T0),
        }

    env3 = Env(tmp_path)
    env3.relay.limits = limits_flip
    env3.relay.argon_limits = lambda a: {"windows": [{"used_percent": 50}]} if a in ("argon", "agy_opus") else None
    sup3 = env3.supervisor()

    assert sup3._choose("claude") == "claude"
    assert limits_call_count == 1


def test_claude_quota_switches_to_codex_and_goes_idle(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.head(fixture="claude_session_limit")
    result, sup = env.run()
    assert result == "idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert env.relay.launches[0]["parent"] is None  # fresh Relay and native Codex session on takeover
    task = env.relay.launches[0]["task"]
    assert "[relay-continuity attempt rc-" in task and "devctx.py recover" in task
    assert "grants no new authority" in task
    cooldown = sup.state["cooldowns"]["claude"]
    assert cooldown["reason"] == "quota" and cooldown["source"] in ("message", "estimate")
    events = env.events()
    assert any("ha cambiato assistente" in e for e in events) and any("ha completato un passaggio" in e for e in events)
    assert sup.state["head_session"] != HEAD and sup.state["chain"][0] == HEAD


def test_provider_reported_reset_is_preferred_and_validated(tmp_path: Path) -> None:
    reset = T0 + timedelta(hours=2)
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)],
              readings={"claude": reading("claude", 100, reset, T0), "codex": reading("codex", 10, reset, T0)})
    env.head(QUOTA)
    _, sup = env.run()
    assert sup.state["cooldowns"]["claude"] == {"until": rc.iso(reset), "source": "limits", "reason": "quota",
                                                "since": rc.iso(T0), "turn": f"{HEAD}/turn-001"}


@pytest.mark.parametrize("stale", ["old_as_of", "past_reset"])
def test_stale_limit_readings_are_discarded(tmp_path: Path, stale: str) -> None:
    as_of = T0 - timedelta(hours=3) if stale == "old_as_of" else T0
    reset = T0 + timedelta(hours=2) if stale == "old_as_of" else T0 - timedelta(hours=5)
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = lambda: {"claude": reading("claude", 100, reset, as_of),
                                  "codex": reading("codex", 5, T0 + timedelta(hours=5), env.clock.now())}
    env.head(QUOTA)
    _, sup = env.run()
    cooldown = sup.state["cooldowns"]["claude"]
    assert cooldown["source"] in ("message", "estimate")
    assert rc.parse_ts(cooldown["until"]) > T0


def test_codex_quota_returns_to_preferred_claude(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.relay.readings = room(env, "claude")
    env.head(fixture="codex_usage_limit")
    result, _ = env.run()
    assert result == "idle" and env.relay.launches[0]["agent"] == "claude"


@pytest.mark.parametrize("readings", ["none", "failed", "stale", "implausible"])
def test_claude_quota_fails_over_to_codex_without_any_usable_reading(tmp_path: Path, readings: str) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    entry = {"none": None,
             "failed": {"codex": {"agent_key": "codex", "status": "error"}},
             "stale": {"codex": reading("codex", 5, T0 + timedelta(hours=5), T0 - timedelta(hours=2))},
             "implausible": {"codex": reading("codex", 100, T0 + timedelta(days=30), T0)}}[readings]
    env.relay.readings = entry
    env.head(QUOTA)
    result, sup = env.run()
    # Usage metadata is optional: with no usable reading Codex is simply tried, at once, and its run decides.
    assert result == "idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert env.relay.launches[0]["at"] == T0 and "codex" not in sup.state["cooldowns"]


def test_unavailable_fallback_waits_for_earliest_validated_reset(tmp_path: Path) -> None:
    codex_reset = T0 + timedelta(hours=1)

    def readings() -> dict[str, Any]:
        now = env.clock.now()
        used = 100 if now < codex_reset else 5
        return {"codex": reading("codex", used, codex_reset if now < codex_reset else now + timedelta(hours=5), now)}

    env = Env(tmp_path, [("codex", CODEX_SUCCESS)], readings=readings)
    env.head(QUOTA)  # Claude resets later (message time), Codex resets in one hour
    result, sup = env.run()
    assert result == "idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert env.clock.now() >= codex_reset
    assert any("Gli assistenti non sono disponibili" in e for e in env.events())


def test_spend_limits_on_both_agents_hold(tmp_path: Path) -> None:
    spend = [claude_result("You've hit your monthly spend limit", error=True, status=429)]
    codex_spend = [{"type": "thread.started"},
                   {"type": "turn.failed", "error": {"message": "purchase more credits to continue"}}]
    env = Env(tmp_path, [("codex", codex_spend)])
    env.relay.readings = room(env, "codex")
    env.head(spend)
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "no_provider_available"
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert sup.state["cooldowns"]["claude"]["until"] is None and sup.state["cooldowns"]["codex"]["until"] is None


CODEX_EAI = [{"type": "thread.started"}, {"type": "turn.failed", "error": {"message": "stream error: EAI_AGAIN"}}]
CRASH = [tool_use("r", "Read", file_path="/x"), tool_result("r")]


def test_transient_failure_backs_off_that_provider_and_the_other_continues(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head(fixture="claude_eai_again")
    result, sup = env.run()
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert env.relay.launches[0]["at"] == T0  # no wait: only Claude is backing off
    assert sup.state["cooldowns"]["claude"]["reason"] == "transient"
    assert rc.parse_ts(sup.state["cooldowns"]["claude"]["until"]) == T0 + timedelta(seconds=60)


def test_an_outage_on_both_providers_waits_with_bounded_backoff_then_resumes(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_EAI), ("claude", EAI), ("codex", CODEX_SUCCESS)])
    env.head(EAI)
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    agents, at = [launch["agent"] for launch in env.relay.launches], [launch["at"] for launch in env.relay.launches]
    assert agents[0] == "codex" and set(agents) == {"claude", "codex"}
    assert at[0] == T0 and at[1] == T0 + timedelta(seconds=60)  # the first backoffs end together
    assert at[2] - at[1] <= timedelta(seconds=120)
    assert max(env.clock.slept) <= 5.0  # interruptible, never a busy loop


def test_crashes_retry_the_same_provider_until_the_failure_circuit_opens(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", CRASH)] * 2, limits=rc.Limits(max_consecutive_failures=2))
    env.relay.readings = room(env, "claude", "codex")
    env.head(CRASH)
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "circuit_failures"
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"] * 2  # exactly the bound


def test_provider_failures_break_the_crash_streak(tmp_path: Path) -> None:
    env = Env(tmp_path, [("a", CRASH), ("a", QUOTA), ("a", CRASH), ("a", EAI), ("a", CRASH), ("a", SUCCESS)],
              limits=rc.Limits(max_consecutive_failures=2))
    env.head(CRASH)
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None and len(env.relay.launches) == 6


def test_serve_decides_a_legacy_mission_hold_again_once(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    root = tmp_path / "control"
    mission = mission_def("cycle", checks={0: {"kind": "coordinator_cycle"}})
    _write_mission(root, mission)
    env.head([tool_use("x", "Bash", command="python3 scripts/capture.py"), *QUOTA])
    store = rc.mission_store(root, mission["id"])
    state = rc.default_state()
    state.update({"phase": "held", "head_session": HEAD, "chain": [HEAD], "agent": "claude",
                  "permissions_digest": "perm0", "permissions_pinned": True,
                  "hold": {"reason": "live_work", "at": rc.iso(T0), "attempt": None, "turn": f"{HEAD}/turn-001"},
                  "mission": {"id": mission["id"], "next": 0, "total": 1, "done": []}})
    store.save(state, T0)
    factory = lambda s, m: rc.Supervisor(s, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]


def test_pause_holds_the_next_turn_of_a_cycle_until_it_is_lifted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    root = tmp_path / "control"
    mission = mission_def("cycle", checks={0: {"kind": "coordinator_cycle"}})
    _write_mission(root, mission)
    road = root / "roadmap.json"
    road.write_text(json.dumps({"enabled": True, "paused": "maintainer_stop"}), encoding="utf-8")
    slept, launched_paused, resumed = [], [], []
    sleep = env.host.sleep

    def lift_after_two(seconds: float) -> None:
        slept.append(seconds)
        launched_paused.append(len(env.relay.launches))
        if len(slept) == 12:
            road.write_text(json.dumps({"enabled": True, "paused": None}), encoding="utf-8")
        sleep(seconds)

    monkeypatch.setattr(env.host, "sleep", lift_after_two)
    monkeypatch.setattr(rc.relay_jobs, "resume_cut_off", lambda r: resumed.append(r) or [])
    rc.serve_step(root, lambda s, m: rc.Supervisor(s, env.host, env.limits), conflicts=lambda: [], now=env.clock.now)
    assert len(slept) >= 12 and set(launched_paused[:12]) == {0} and env.relay.launches
    assert resumed and resumed[0] == root


def test_a_hold_that_stands_when_decided_again_is_not_decided_on_every_poll(tmp_path: Path) -> None:
    env = Env(tmp_path)
    root = tmp_path / "control"
    mission = mission_def("cycle")
    _write_mission(root, mission)
    write_turn(env.relay.sessions_dir() / HEAD, [])
    store = rc.mission_store(root, mission["id"])
    state = rc.default_state()
    state.update({"phase": "held", "head_session": HEAD, "chain": [HEAD], "agent": "claude",
                  "permissions_digest": "perm0", "permissions_pinned": True,
                  "hold": {"reason": "effects_uncertain", "at": rc.iso(T0), "attempt": None,
                           "turn": f"{HEAD}/turn-001"},
                  "mission": {"id": mission["id"], "next": 0, "total": 1, "done": []}})
    store.save(state, T0)
    factory = lambda s, m: rc.Supervisor(s, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:held"
    held = store.load()["hold"]
    assert held["reason"] == "output_missing"
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"held:{mission['id']}"
    assert env.relay.launches == []


@pytest.mark.parametrize(("events", "agents"), [
    ([claude_result("There's an issue with the selected model", error=True, status=404)], ["claude"]),
    ([claude_result("Invalid API key · Please run /login", error=True, status=401)], ["codex"]),
])
def test_auth_failure_disables_only_that_provider_and_unknown_failure_retries(
        tmp_path: Path, events: list[Any], agents: list[str]) -> None:
    env = Env(tmp_path, [("any", SUCCESS)])
    env.head(events)
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == agents
    if agents == ["codex"]:
        cooldown = sup.state["cooldowns"]["claude"]
        assert cooldown["reason"] == "auth" and cooldown["until"] is None and cooldown["source"] == "auth"
        assert any("Autenticazione scaduta per claude" in e for e in env.events())


def test_codex_exhausted_returns_to_recovered_claude(tmp_path: Path) -> None:
    claude_reset, codex_reset = T0 + timedelta(minutes=5), T0 + timedelta(hours=1)

    def readings() -> dict[str, Any]:
        now = env.clock.now()
        out = {"claude": reading("claude", 100 if now < claude_reset else 5,
                                 claude_reset if now < claude_reset else now + timedelta(hours=5), now)}
        out["codex"] = reading("codex", 100 if env.relay.launches else 5, codex_reset, now)
        return out

    env = Env(tmp_path, [("codex", CODEX_QUOTA), ("claude", SUCCESS)], readings=readings)
    env.head(QUOTA)
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["codex", "claude"]
    assert env.relay.launches[1]["at"] >= claude_reset


NO_RESET_QUOTA = [claude_result("You've hit your session limit", error=True, status=429)]
CODEX_NO_RESET_QUOTA = [{"type": "thread.started"},
                        {"type": "turn.failed", "error": {"message": "You've hit your usage limit."}}]


def test_both_exhausted_without_resets_alternate_with_capped_backoff_and_never_hold(tmp_path: Path) -> None:
    # Neither provider prints a reset and no reading exists: each retry waits a doubling estimate, capped.
    env = Env(tmp_path, [("any", NO_RESET_QUOTA)] * 5 + [("any", SUCCESS)],
              limits=rc.Limits(recheck_cap=timedelta(hours=1)))
    env.head(NO_RESET_QUOTA)
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    agents = [launch["agent"] for launch in env.relay.launches]
    assert agents[0] == "codex" and len(agents) == 6 and {"claude", "codex"} == set(agents)
    at = [T0] + [launch["at"] for launch in env.relay.launches]
    assert all(b - a <= timedelta(hours=1) for a, b in zip(at, at[1:], strict=False))
    assert min(env.clock.slept) > 0 and max(env.clock.slept) <= 5.0
    assert sup.state["counters"]["consecutive_failures"] == 0  # quota never counts towards the circuit


def test_fallback_codex_returns_to_an_available_preferred_coordinator(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.relay.readings = room(env, "claude", "codex")
    state = rc.default_state()
    state.update({"head_session": HEAD, "chain": [HEAD], "permissions_digest": "perm0", "permissions_pinned": True,
                  "agent": "codex"})
    env.store.save(state, T0)
    env.head(CODEX_SUCCESS, agent="codex")
    result, _ = env.run(task="next step")
    # The new allocation reserves Codex for delegated work when a preferred coordinator can run.
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["claude"]
    assert env.relay.launches[0]["parent"] == HEAD  # Relay retains the authoritative handoff chain
    assert env.relay.launches[0]["task"].endswith("next step")


def test_misreported_success_head_needs_nothing(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(fixture="codex_success_misreported")
    assert env.run()[0] == "idle"
    assert env.relay.launches == []


# ---------------------------------------------------------------------------
# Side-effect gate: recovery never silently duplicates a non-idempotent operation


IN_FLIGHT = {
    "git push": tool_use("x", "Bash", command="cd /r && git push origin HEAD"),
    "gh pr merge": tool_use("x", "Bash", command="gh pr merge 1 --merge"),
    "gh pr comment": tool_use("x", "Bash", command="gh pr comment 7 --body done"),
    "mcp tool": tool_use("x", "mcp__slack__post_message", channel="c"),
    "Write": tool_use("x", "Write", file_path="/r/a.py"),
    "subagent": tool_use("x", "Agent", subagent_type="general-purpose"),
    "unknown script": tool_use("x", "Bash", command="./deploy.sh"),
    "server": tool_use("x", "Bash", command="nohup .venv/bin/python -m uvicorn app.main:app &"),
}
EXTERNAL = ("git push", "gh pr merge", "gh pr comment", "mcp tool")


@pytest.mark.parametrize("name", EXTERNAL)
@pytest.mark.parametrize(("terminal", "successor"), [("quota", "codex"), ("transient", "codex"), ("crash", "claude")])
def test_interrupted_external_operation_without_a_settling_probe_parks_and_continues(
        tmp_path: Path, name: str, terminal: str, successor: str) -> None:
    tail = {"quota": QUOTA, "transient": EAI, "crash": []}[terminal]
    env = Env(tmp_path, [("any", SUCCESS)])
    env.head([tool_use("r", "Read", file_path="/x"), tool_result("r"), IN_FLIGHT[name], *tail])
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == [successor]
    task = env.relay.launches[0]["task"]
    assert rc.PARKED_TEXT in task
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())
    assert any(kind == "finding" and "parked interrupted external operation(s)" in text for kind, text in env.ledger)
    record = [r for r in journal(env) if r.get("event") == "reconcile"][-1]
    assert record["result"] == "effects_uncertain" and record["verdicts"][0]["verdict"] == "unresolved"


@pytest.mark.parametrize("name", sorted(set(IN_FLIGHT) - set(EXTERNAL)))
@pytest.mark.parametrize(("terminal", "successor"), [("quota", "codex"), ("transient", "codex"), ("crash", "claude")])
def test_interrupted_local_operation_continues_and_the_successor_verifies_it(
        tmp_path: Path, name: str, terminal: str, successor: str) -> None:
    tail = {"quota": QUOTA, "transient": EAI, "crash": []}[terminal]
    env = Env(tmp_path, [("any", SUCCESS)])
    env.head([tool_use("r", "Read", file_path="/x"), tool_result("r"), IN_FLIGHT[name], *tail])
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == [successor]
    task = env.relay.launches[0]["task"]
    assert ": INTERRUPTED" in task and "Inspect its effects" in task and "RELAY_STATUS blocked" in task
    assert rc.PROCESSES_UNKNOWN in task  # the head turn predates this supervisor: survivors are not ruled out


def test_probe_settled_external_operations_continue_with_their_verdicts(tmp_path: Path) -> None:
    verdicts = {"git push": ("completed", "remote branch b is at the pushed commit abc"),
                "gh pr merge": ("not_started", "PR #1 is still open: the merge did not take effect")}
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.host.probe = lambda call: verdicts["git push" if "push" in call.label else "gh pr merge"]
    env.head([IN_FLIGHT["git push"], tool_use("y", "Bash", command="gh pr merge 1 --merge"), *QUOTA])
    result, sup = env.run()
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["codex"]
    task = env.relay.launches[0]["task"]
    assert "git push: COMPLETED: it took effect; do not repeat it" in task
    assert "gh pr merge: NOT STARTED: it did not take effect" in task
    record = [r for r in journal(env) if r.get("event") == "reconcile"][-1]
    assert record["result"] == "settled" and {v["verdict"] for v in record["verdicts"]} == {"completed", "not_started"}
    assert any(kind == "decision" and "settled interrupted external" in text for kind, text in env.ledger)


def test_an_unsettled_external_operation_parks_even_beside_settled_ones(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.host.probe = lambda call: ("completed", "pushed") if "push" in call.label else None
    env.head([IN_FLIGHT["git push"], tool_use("y", "Bash", command="gh pr comment 7 --body done"), *QUOTA])
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    task = env.relay.launches[0]["task"]
    assert "git push: COMPLETED: it took effect; do not repeat it" in task
    assert rc.PARKED_TEXT in task
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())
    assert any(kind == "finding" and "parked interrupted external operation(s)" in text for kind, text in env.ledger)


def test_a_failing_probe_settles_nothing(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])

    def broken(call: Any) -> Any:
        raise RuntimeError("gh unavailable")
    env.host.probe = broken
    env.head([IN_FLIGHT["gh pr merge"], *QUOTA])
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    task = env.relay.launches[0]["task"]
    assert rc.PARKED_TEXT in task
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())


def test_processes_a_turn_leaves_running_are_stopped_and_named_to_the_successor(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", [IN_FLIGHT["server"], tool_result("x"), *QUOTA]), ("codex", CODEX_SUCCESS)])
    reaps: list[int] = []

    def reap() -> list[str]:
        reaps.append(len(env.relay.launches))
        return ["python3", "node"] if len(reaps) == 1 else []
    env.host.reap = reap
    env.head(CRASH)
    result, sup = env.run()
    assert result == "idle"
    assert reaps == [1, 2]  # after every finished turn, before anything is decided
    task = env.relay.launches[1]["task"]
    assert "stopped by the supervisor: node, python3" in task and "python &: INTERRUPTED" in task
    assert rc.PROCESSES_STOPPED in task
    settle = [r for r in journal(env) if r.get("event") == "settle"]
    assert settle[0]["reaped"] == ["node", "python3"] and settle[1]["reaped"] == []


def test_crash_after_the_repository_changed_is_retried_not_held(tmp_path: Path) -> None:
    # Local changes are the successor's to inspect; only an interrupted external operation could not be undone.
    env = Env(tmp_path, [("claude", CRASH), ("claude", SUCCESS)])
    env.head(CRASH)
    env.host.fingerprint = lambda: "fp-after" if env.relay.launches else "fp0"
    result, sup = env.run()
    assert result == "idle" and len(env.relay.launches) == 2


def test_in_flight_read_only_call_does_not_block(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head([tool_use("x", "Bash", command="git status"), *QUOTA])
    assert env.run()[0] == "idle"


def test_completed_effects_are_reported_to_the_successor_not_replayed(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.head([tool_use("p", "Bash", command="git push origin HEAD"), tool_result("p"),
              tool_use("m", "Bash", command="gh pr merge 5 --merge"), tool_result("m"), *QUOTA])
    assert env.run()[0] == "idle"
    task = env.relay.launches[0]["task"]
    assert "[external] git push" in task and "[external] gh pr merge" in task
    assert "do not repeat them blindly" in task


def test_crash_without_output_holds_when_repository_changed(tmp_path: Path) -> None:
    env = Env(tmp_path, [None])  # Relay dies without creating a session
    env.head(EAI)

    def changed_fingerprint() -> str:
        return "fp-after" if env.relay.launches else "fp0"
    env.host.fingerprint = changed_fingerprint
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "attempt_unresolved"
    assert len(env.relay.launches) == 1


def test_attempt_without_session_holds_even_when_repository_unchanged(tmp_path: Path) -> None:
    # A remote effect (a merge, a PR comment) leaves the local fingerprint unchanged: no proof of no effect.
    env = Env(tmp_path, [None])
    env.head(EAI)
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "attempt_unresolved"
    assert len(env.relay.launches) == 1
    assert env.run()[0] == "held" and len(env.relay.launches) == 1


# ---------------------------------------------------------------------------
# Restart recovery and process safety


def _pending(env: Env, nonce: str, pid: int | None) -> None:
    state = rc.default_state()
    state.update({"phase": "running", "head_session": HEAD, "chain": [HEAD], "agent": "codex",
                  "permissions_digest": "perm0",
                  "pending": {"nonce": nonce, "agent": "codex", "parent": HEAD, "started_at": rc.iso(T0),
                              "pid": pid, "pid_start": 42, "fingerprint": "fp0", "attempt": 1}})
    env.store.save(state, T0)


def test_restart_during_failover_adopts_running_attempt_without_relaunch(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(QUOTA)
    nonce = "rc-20261018T080000Z-deadbeef"
    _pending(env, nonce, pid=4242)
    env.alive[4242] = 2

    def finish_pending() -> None:
        write_turn(env.relay.sessions_dir() / "20261018-080100-cccccc", CODEX_SUCCESS, agent="codex",
                   prompt=relay_prompt(f"[relay-continuity attempt {nonce}]"))
    env.relay.finish_pending = finish_pending  # type: ignore[attr-defined]
    result, sup = env.run()
    assert result == "idle"
    assert env.relay.launches == []
    assert sup.state["head_session"] == "20261018-080100-cccccc" and sup.state["pending"] is None


def test_restart_with_dead_attempt_and_changed_repository_holds(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(QUOTA)
    _pending(env, "rc-x", pid=4243)
    env.fp["v"] = "fp-changed"
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "attempt_unresolved"
    assert env.relay.launches == []


def test_restart_with_dead_attempt_found_by_nonce_settles(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.head(QUOTA)
    nonce = "rc-20261018T080000Z-cafef00d"
    _pending(env, nonce, pid=None)
    write_turn(env.relay.sessions_dir() / "20261018-080030-dddddd",
               [tool_use("x", "Bash", command="git push"), *CODEX_QUOTA], agent="codex",
               prompt=relay_prompt(f"[relay-continuity attempt {nonce}]"))
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]
    task = env.relay.launches[0]["task"]
    assert rc.PARKED_TEXT in task
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())
    assert any(kind == "finding" and "parked interrupted external operation(s)" in text for kind, text in env.ledger)
    assert env.relay.launches[0]["parent"] == "20261018-080030-dddddd"


def test_concurrent_supervisors_are_refused(tmp_path: Path) -> None:
    first, second = rc.Lock(tmp_path / "supervisor.lock"), rc.Lock(tmp_path / "supervisor.lock")
    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()


def test_cli_run_refuses_when_lock_is_held(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path))
    holder = rc.Lock(tmp_path / "supervisor.lock")
    assert holder.acquire()
    try:
        assert rc.main(["run", "--session", HEAD, "--no-notify"]) == 3
    finally:
        holder.release()


def test_live_conflicts_detects_real_relay_repl_and_legacy_autopilot(tmp_path: Path) -> None:
    repo, elsewhere = tmp_path / "repo", tmp_path / "other"
    repo.mkdir()
    elsewhere.mkdir()
    procs = [subprocess.Popen(["bash", "-c", f"exec -a {name} sleep 30"], cwd=cwd)
             for name, cwd in (("relay", repo), ("relay", elsewhere),
                               ("/home/u/jarvis-control/autopilot/watchdog.sh", elsewhere))]
    try:
        for _ in range(50):
            if all(Path(f"/proc/{p.pid}/cmdline").read_bytes().startswith((b"relay", b"/home")) for p in procs):
                break
            time.sleep(0.05)
        assert rc.live_conflicts(repo, {os.getpid()}) == ["legacy_autopilot", "repl_active"]
        assert rc.live_conflicts(elsewhere, {os.getpid(), procs[1].pid}) == ["legacy_autopilot"]
    finally:
        for proc in procs:
            proc.kill()
            proc.wait()


RELAY_SAFE = Path(__file__).resolve().parents[2] / "scripts" / "relay_safe.py"


def _lease_holder(repo: Path, *argv: str, **env: str) -> subprocess.Popen[bytes]:
    """A process that takes the coordinator lease exactly as scripts/relay_safe.py does, then idles."""
    code = ("import os, runpy, sys, time; from pathlib import Path\n"
            f"lease = runpy.run_path({str(RELAY_SAFE)!r})['hold_coordinator_lease'](sys.argv, Path.cwd(), dict(os.environ))\n"
            "Path('ready').write_text(str(lease is not None)); time.sleep(30)\n")
    proc = subprocess.Popen([sys.executable, "-c", code, *argv], cwd=repo,
                            env={**os.environ, "JARVISOS_MISSION_PROFILE": "", **env})
    deadline = time.monotonic() + 10
    while not (repo / "ready").exists() and time.monotonic() < deadline:
        assert proc.poll() is None
        time.sleep(0.01)
    return proc


@pytest.mark.parametrize(("argv", "env", "held"), [
    ((), {}, True),                                     # a REPL
    (("run", "--agent", "claude"), {}, True),           # a headless coordinator run
    (("daemon",), {}, False),
    (("hook", "pre-tool"), {}, False),
    (("run",), {"JARVISOS_MISSION_PROFILE": "1"}, False),  # the mission owner's own turn
])
def test_coordinator_lease_is_seen_across_pid_namespaces(
    tmp_path: Path, argv: tuple[str, ...], env: dict[str, str], held: bool,
) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "sub").mkdir()
    assert rc.coordinator_lease_held(repo) is False  # no lease file yet
    proc = _lease_holder(repo, *argv, **env)
    try:
        assert (repo / "ready").read_text() == str(held)
        # Excluding the holder's pid stands in for another sandbox instance, whose process table is invisible.
        assert rc.live_conflicts(repo, {os.getpid(), proc.pid}) == (["repl_active"] if held else [])
    finally:
        proc.kill()
        proc.wait(timeout=5)
    assert rc.coordinator_lease_held(repo) is False  # the kernel released it with the process


def test_coordinator_lease_found_from_a_subdirectory_and_never_outside_a_repository(tmp_path: Path) -> None:
    safe = runpy.run_path(str(RELAY_SAFE))
    assert safe["hold_coordinator_lease"](["relay"], tmp_path, {}) is None
    (tmp_path / "repo/.git").mkdir(parents=True)
    (tmp_path / "repo/a/b").mkdir(parents=True)
    lease = safe["hold_coordinator_lease"](["relay"], tmp_path / "repo/a/b", {})
    try:
        assert lease is not None and (tmp_path / "repo/.agent-relay/locks/coordinator.lease").exists()
    finally:
        lease.close()


@pytest.mark.parametrize("entry", ["relay", "agent-relay", "relay_safe.py", "unrelated.py"])
@pytest.mark.parametrize("mode", ["interactive", "daemon", "hook"])
def test_python_relay_launchers_are_detected_without_claiming_unrelated_python(
    tmp_path: Path, entry: str, mode: str,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    script = tmp_path / entry
    ready = script.with_suffix(".ready")
    script.write_text(
        "from pathlib import Path\nimport time\n"
        "Path(__file__).with_suffix('.ready').touch()\ntime.sleep(30)\n"
    )
    args = ["--no-tmux", "--no-onboarding"] if mode == "interactive" else [mode]
    proc = subprocess.Popen([sys.executable, str(script), *args], cwd=repo)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and time.monotonic() < deadline:
            assert proc.poll() is None
            time.sleep(0.01)
        assert ready.exists()
        recognized = entry != "unrelated.py"
        assert rc.live_conflicts(repo, {os.getpid()}) == (
            ["repl_active"] if recognized and mode == "interactive" else []
        )
        assert rc.live_conflicts(repo, {os.getpid(), proc.pid}) == []
    finally:
        proc.kill()
        proc.wait(timeout=5)


@pytest.mark.parametrize("interpreter", [None, "python", "python3", "python3.12"])
def test_relay_safe_direct_or_python_entry_keeps_command_positions(interpreter: str | None) -> None:
    command = ["/opt/tools/relay_safe.py", "--no-tmux", "daemon"]
    argv = [f"/opt/venv/bin/{interpreter}", *command] if interpreter else command
    assert rc._relay_argv(argv) == command


def test_live_repl_on_the_repository_defers_launch_without_a_hold(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.conflicts = ["repl_active"]
    env.head(QUOTA)
    result, sup = env.run()
    assert result == "waiting" and sup.state["hold"] is None and sup.state["phase"] == "waiting"
    assert env.relay.launches == []
    env.conflicts = []  # the REPL exited: the same decision is taken again, once
    result, sup = env.run()
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert sup.state["counters"]["consecutive_failures"] == 0


def test_permission_change_holds(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head(SUCCESS)
    assert env.run()[0] == "idle"
    env.perm["v"] = "perm-widened"
    env.head(QUOTA, sid="20261018-090000-eeeeee")
    result, sup = env.run("20261018-090000-eeeeee")
    assert result == "held" and sup.state["hold"]["reason"] == "permissions_changed"
    assert env.relay.launches == []


def test_pager_posts_only_what_needs_the_maintainer() -> None:
    notify = sys.modules["relay_continuity_notify"]
    assert notify.PAGER_EVENTS | notify.QUIET_EVENTS == set(rc.EVENTS)
    assert not notify.PAGER_EVENTS & notify.QUIET_EVENTS and notify.PAGER_EVENTS <= set(rc.EVENTS)
    state = rc.default_state()
    sent: list[str] = []
    notifier = rc.Notifier(state, sender=lambda t: sent.append(t), log=lambda m: None)
    for minute, (event, fields) in enumerate([
            ("turn_completed", {"session": HEAD, "agent": "claude"}),
            ("task_completed", {"mission": "m-20261104T120000Z-aabbcc", "task": "1/2", "agent": "claude",
                                "session": HEAD}),
            ("provider_switched", {"session": HEAD, "from_agent": "claude", "agent": "codex", "outcome": "quota"}),
            ("supervisor_started", {"session": HEAD, "agent": "claude"}),
            ("master_advanced", {"sha": "abcdef1", "pr": "830"}),
            ("mission_held", {"owner": "control-plane", "mission": "m-20261104T120000Z-aabbcc", "task": "1/2",
                              "agent": "claude", "session": HEAD, "reason": "effects_uncertain"})]):
        assert rc.render(event, fields) is not None, event
        assert notifier.send(event, T0 + timedelta(minutes=minute), **fields) is False
    assert sent == [] and state["notify"]["retry"] is None
    for reason in ("idle", "waiting", "held", "stop_requested", "signal"):
        notifier.send("supervisor_stopped", T0, session=HEAD, reason=reason, phase="stopped")
    assert sent == []
    assert notifier.send("supervisor_stopped", T0, session=HEAD, reason="error", phase="stopped")
    assert notifier.send("provider_auth_expired", T0, agent="claude")
    assert len(sent) == 2


def test_a_journal_failure_never_blocks_a_page(tmp_path: Path) -> None:
    env = Env(tmp_path)
    sup = env.supervisor()

    def full_disk(_record: dict[str, Any]) -> None:
        raise OSError("no space left on device")
    sup.store.journal = full_disk  # type: ignore[method-assign]
    sup.notify("provider_auth_expired", agent="claude")
    assert len(env.sent) == 1 and env.sent[0].startswith("Autenticazione scaduta per claude")
    assert any("notify: journal error OSError" in line for line in env.logs)


def test_a_hold_is_paged_by_the_supervisor_only_without_an_active_mission(tmp_path: Path) -> None:
    hold_text = rc.EVENTS["hold"][0]
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head(SUCCESS)
    assert env.run()[0] == "idle"
    env.perm["v"] = "perm-widened"
    env.head(QUOTA, sid="20261018-090000-eeeeee")
    assert env.run("20261018-090000-eeeeee")[0] == "held"
    assert [t for t in env.sent if t.startswith(hold_text)]  # no mission: the observer reports no held state

    env = Env(tmp_path / "mission")
    mission = mission_def("first task")
    start_mission(env, mission)
    env.store.journal({"event": "launch", "nonce": "rc-20261018T075900Z-feedface"})
    result, _ = run_mission(env, mission)
    assert result == "held"
    # With a mission the observer's held incident is the single page; both announcements stay in the journal.
    assert env.sent == []
    assert hold_text in env.events() and rc.EVENTS["mission_held"][0] in env.events()


def test_permission_digest_ignores_model_but_not_authority(tmp_path: Path) -> None:
    path = tmp_path / "permissions.toml"
    base = '[claude.allow]\npatterns = []\n\n[claude.backend]\nmode = "default"\nmodel = "opus"\n'
    path.write_text(base)
    digest = rc.permissions_digest(path)
    path.write_text(base.replace('"opus"', '"haiku"'))
    assert rc.permissions_digest(path) == digest
    path.write_text(base.replace('"default"', '"bypassPermissions"'))
    assert rc.permissions_digest(path) != digest
    path.write_text(base.replace("patterns = []", 'patterns = ["Bash(*)"]'))
    assert rc.permissions_digest(path) != digest
    path.write_text("not = [valid")
    assert rc.permissions_digest(path) == "unreadable"


def test_interrupted_state_write_keeps_previous_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = rc.Store(tmp_path)
    good = rc.default_state()
    good["head_session"] = HEAD
    store.save(good, T0)

    def crash(*_args: Any) -> None:
        raise OSError("power loss")
    monkeypatch.setattr(rc.os, "replace", crash)
    broken = rc.default_state()
    broken["head_session"] = "20261018-999999-ffffff"
    with pytest.raises(OSError):
        store.save(broken, T0)
    monkeypatch.undo()
    assert store.load()["head_session"] == HEAD


@pytest.mark.parametrize("content", ["{not json", json.dumps({"schema": "other"}),
                                     json.dumps({"schema": rc.SCHEMA, "phase": "bogus"})])
def test_corrupt_state_holds_without_acting(tmp_path: Path, content: str) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head(QUOTA)
    env.store.root.mkdir(parents=True, exist_ok=True)
    env.store.state_path.write_text(content)
    result, _ = env.run()
    assert result == "held" and env.relay.launches == []
    assert env.store.state_path.read_text() == content
    assert any("JarvisOS ha messo in pausa il lavoro e attende una decisione in Jarvis." in text for text in env.sent)


def test_stop_request_and_resume(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head(QUOTA)
    env.store.root.mkdir(parents=True, exist_ok=True)
    env.store.stop_path.write_text("now")
    result, sup = env.run()
    assert result == "stopped" and env.relay.launches == []
    assert sup.state["phase"] == "stopped"
    env.store.stop_path.unlink()
    result, _ = env.run()
    assert result == "idle" and len(env.relay.launches) == 1


def test_release_clears_hold_and_records_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path)
    write_turn(env.relay.sessions_dir() / HEAD, [])
    assert env.run()[0] == "held"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--note", "verified push landed on origin; safe to continue"]) == 0
    state = env.store.load()
    assert state["hold"] is None and state["phase"] == "idle"
    assert "release" in env.store.journal_path.read_text()
    assert any(kind == "decision" for kind, _ in env.ledger)
    assert rc.main(["release", "--note", "token ghp_abcdefghijklmnopqrstuvwxyz0123"]) == 2


def test_released_turn_is_continued_not_regated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    write_turn(env.relay.sessions_dir() / HEAD, [])  # empty output holds with output_missing
    assert env.run()[0] == "held"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--note", "model fixed in permissions; continue"]) == 0
    result, sup = env.run(task="Retry the step")
    assert result == "idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]
    assert env.relay.launches[0]["task"].endswith("Retry the step")
    assert sup.state["acknowledged"] is None
    # The acknowledgement covers only that turn: a new failure on the chain is gated again.
    env.relay.script = [("claude", [])]
    assert env.run(task="again")[0] == "held"


# ---------------------------------------------------------------------------
# Live work: detached jobs that outlive the call that launched them


def test_task_notification_never_closes_command_level_detachment(tmp_path: Path) -> None:
    """A notification proves the launching shell ended, not the job it detached."""
    events = [tool_use("x", "Bash", command="npm run dev >/tmp/dev.log 2>&1 &", run_in_background=True),
              tool_result("x"),
              {"type": "system", "subtype": "task_started", "task_id": "t1", "tool_use_id": "x"},
              {"type": "system", "subtype": "task_notification", "task_id": "t1", "tool_use_id": "x",
               "status": "completed"}, *QUOTA]
    turn = write_turn(tmp_path / "s", events)
    assert [c.label for c in rc.classify_turn(turn).in_flight] == ["npm &"]
    plain = [tool_use("y", "Bash", command="python -m pytest -q", run_in_background=True), tool_result("y"),
             {"type": "system", "subtype": "task_started", "task_id": "t2", "tool_use_id": "y"},
             {"type": "system", "subtype": "task_notification", "task_id": "t2", "tool_use_id": "y",
              "status": "completed"}, *QUOTA]
    assert rc.classify_turn(write_turn(tmp_path / "s2", plain)).in_flight == []


# ---------------------------------------------------------------------------
# Slack outbound (Phase 2)


def test_render_accepts_only_allowlisted_validated_fields() -> None:
    assert rc.render("turn_failed", {"session": HEAD, "agent": "claude", "outcome": "quota", "action": "switch"})
    assert rc.render("turn_failed", {"session": HEAD, "agent": "claude", "outcome": "quota", "action": "switch",
                                     "detail": "raw transcript"}) is None
    assert rc.render("hold", {"session": "rm -rf /", "reason": "effects_uncertain", "attempt": "1"}) is None
    assert rc.render("master_advanced", {"sha": "ghp_abcdefghijklmnopqrstuvwxyz0123"}) is None
    assert rc.render("hold", {"session": HEAD, "reason": "free text reason", "attempt": "1"}) is None
    assert rc.render("not_an_event", {}) is None


@pytest.mark.parametrize("failure", ["raises", "error", "timeout"])
def test_webhook_failure_never_interrupts_supervision(tmp_path: Path, failure: str) -> None:
    def sender(_text: str) -> str | None:
        if failure == "raises":
            raise RuntimeError(SECRET_URL)
        return "http_500" if failure == "error" else "TimeoutError"
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)], sender=sender)
    env.head(QUOTA)
    result, sup = env.run()
    assert result == "idle" and len(env.relay.launches) == 1
    sup.notify("test")  # the run itself announces only quiet events (spec 490); a paged one meets the failing sender
    assert sup.state["notify"]["failures"] >= 1
    assert SECRET_URL not in env.store.state_path.read_text()
    assert all(SECRET_URL not in line for line in env.logs)


def test_notifications_are_deduplicated_and_rate_limited() -> None:
    state = rc.default_state()
    sent: list[str] = []
    notifier = rc.Notifier(state, sender=lambda t: sent.append(t), log=lambda m: None, max_per_hour=3)
    for _ in range(3):
        notifier.send("test", T0)
    assert len(sent) == 1
    for i in range(5):
        notifier.send("hold", T0 + timedelta(minutes=i), session=HEAD, reason="effects_uncertain", attempt=str(i))
    assert len(sent) == 3 and state["notify"]["dropped"] >= 3
    notifier.send("hold", T0 + timedelta(hours=2), session=HEAD, reason="effects_uncertain", attempt="9")
    assert len(sent) == 4


def test_failed_delivery_is_retried_at_most_once() -> None:
    state = rc.default_state()
    calls: list[str] = []
    notifier = rc.Notifier(state, sender=lambda t: calls.append(t) or "http_500", log=lambda m: None)
    notifier.send("test", T0)
    assert state["notify"]["retry"] is not None
    notifier.retry_pending(T0 + timedelta(minutes=5))
    notifier.retry_pending(T0 + timedelta(minutes=10))
    assert len(calls) == 2 and state["notify"]["retry"] is None


def test_post_webhook_never_exposes_the_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hook = tmp_path / "hook"
    hook.write_text(SECRET_URL + "\n")

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise urllib.error.URLError(f"failed to reach {SECRET_URL}")
    monkeypatch.setattr(rc._WEBHOOK_OPENER, "open", boom)
    error = rc.post_webhook("hello", webhook_file=hook)
    assert error == "URLError" and SECRET_URL not in error

    def http_error(*_args: Any, **_kwargs: Any) -> Any:
        raise urllib.error.HTTPError(SECRET_URL, 404, "no_service", {}, None)  # type: ignore[arg-type]
    monkeypatch.setattr(rc._WEBHOOK_OPENER, "open", http_error)
    assert rc.post_webhook("hello", webhook_file=hook) == "http_404"
    hook.write_text("https://evil.example/collect")
    assert rc.post_webhook("hello", webhook_file=hook) == "webhook_invalid"
    assert rc.post_webhook("hello", webhook_file=tmp_path / "missing") == "webhook_missing"


@pytest.mark.parametrize(("url", "valid"), [
    (SECRET_URL, True), ("http://hooks.slack.com/services/T/B/x", False),
    ("https://hooks.slack.com.evil.example/services/T/B/x", False), ("https://hooks.slack.com:8443/services/T/B/x", False),
    ("https://u:p@hooks.slack.com/services/T/B/x", False), ("https://hooks.slack.com/@evil.example/services/x", False),
    ("https://hooks.slack.com/services/T/B/x?redirect=1", False), ("https://hooks.slack.com:bad/services/x", False),
])
def test_webhook_url_is_strictly_validated(url: str, valid: bool) -> None:
    assert rc._valid_webhook_url(url) is valid


def test_webhook_transport_rejects_redirects_and_ignores_proxies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    handlers = {type(h) for h in rc._WEBHOOK_OPENER.handlers}
    assert rc._RejectRedirects in handlers and urllib.request.HTTPRedirectHandler not in handlers
    # The explicit empty ProxyHandler replaces the default environment-proxy handler and installs no proxy route.
    assert not any(isinstance(h, urllib.request.ProxyHandler) for h in rc._WEBHOOK_OPENER.handlers)
    request = urllib.request.Request(SECRET_URL, data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        rc._RejectRedirects().redirect_request(request, None, 302, "Found", {}, "https://evil.example/x")
    assert excinfo.value.code == 302

    def redirected(*_args: Any, **_kwargs: Any) -> Any:
        raise urllib.error.HTTPError(SECRET_URL, 302, "redirect rejected", {}, None)  # type: ignore[arg-type]
    hook = tmp_path / "hook"
    hook.write_text(SECRET_URL)
    monkeypatch.setattr(rc._WEBHOOK_OPENER, "open", redirected)
    assert rc.post_webhook("hello", webhook_file=hook) == "http_302"


def test_world_readable_webhook_file_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hook = tmp_path / "hook"
    hook.write_text(SECRET_URL)
    os.chmod(hook, 0o644)
    monkeypatch.setattr(rc_missions, "WEBHOOK_FILE", hook)
    assert rc.webhook_sender() is None
    os.chmod(hook, 0o600)
    assert rc.webhook_sender() is not None


def test_every_supervisor_message_is_template_only(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head([tool_use("p", "Bash", command="git push https://user:pw@host/repo"), tool_result("p"), *QUOTA])
    env.run()
    assert env.events()
    for text in env.sent + env.events():
        assert "git push" not in text and "pw@" not in text and "/home" not in text
        assert text in {title for title, _ in rc.EVENTS.values()}


def test_supervisor_templates_do_not_expose_machine_fields() -> None:
    for event, (_, fields) in rc.EVENTS.items():
        values = {key: {
            "session": HEAD, "mission": "m-20261104T120000Z-aabbcc", "sha": "abcdef0123456789",
            "task": "1/3", "pr": "123", "agent": "claude", "from_agent": "codex",
            "outcome": "quota", "action": "switch", "reason": "effects_uncertain", "phase": "idle",
            "reset_at": "none", "next_check_at": "none", "reset_source": "limits",
            "attempt": "1", "owner": "control-plane", "count": "2",
        }[key] for key in fields}
        if event == "roadmap_paused":
            values["reason"] = "no_progress"
        rendered = rc.render(event, values)
        assert rendered is not None, event
        assert HEAD not in rendered and "abcdef0" not in rendered and "m-2026" not in rendered
        if event != "provider_auth_expired":
            assert "/" not in rendered
        assert "`" not in rendered


def test_watch_notifies_repl_failures_once_and_master_merges(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    sessions = repo / ".agent-relay" / "sessions"
    write_turn(sessions / HEAD, QUOTA)
    write_turn(sessions / "20261018-070000-ababab", SUCCESS)
    write_turn(sessions / "20261018-075000-cdcdcd", EAI)
    state = rc.default_state()
    sent: list[str] = []
    notifier = rc.Notifier(state, sender=lambda t: sent.append(t), log=lambda m: None)
    announced: list[str] = []
    real_send = notifier.send

    def recording_send(event: str, *args: Any, **kwargs: Any) -> bool:
        announced.append(event)
        return real_send(event, *args, **kwargs)
    notifier.send = recording_send  # type: ignore[method-assign]
    now = datetime.now(UTC)
    master = iter([("a" * 40, None), ("b" * 40, "830")])
    rc.watch_once(state, notifier, repo, now, supervised={"20261018-075000-cdcdcd"}, master=lambda: next(master))
    rc.watch_once(state, notifier, repo, now, supervised=set(), master=lambda: next(master))
    assert announced.count("repl_turn_failed") == 1 and announced.count("master_advanced") == 1
    # Both are quiet (spec 490): the failure is seen in the chat, the merge in the digest.
    assert sent == []


def test_watch_alerts_when_claude_repl_effective_mode_is_dont_ask(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    sessions = repo / ".agent-relay" / "sessions"
    write_turn(sessions / HEAD, [
        {"type": "system", "subtype": "init", "permissionMode": "dontAsk"}, *SUCCESS,
    ])
    write_turn(sessions / "20261018-070000-ababab", [
        {"type": "system", "subtype": "init", "permissionMode": "default"}, *SUCCESS,
    ])
    state = rc.default_state()
    sent: list[str] = []
    notifier = rc.Notifier(state, sender=lambda text: sent.append(text), log=lambda message: None)
    now = datetime.now(UTC)
    for _ in range(2):
        rc.watch_once(state, notifier, repo, now, supervised=set(), master=lambda: (None, None))
    alerts = [text for text in sent if "potrebbe non poter eseguire comandi" in text]
    assert len(alerts) == 1 and HEAD not in alerts[0]


# ---------------------------------------------------------------------------
# Regressions from the independent review of the first implementation head


def test_restart_with_dead_unfound_attempt_holds_even_when_repository_unchanged(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(QUOTA)
    _pending(env, "rc-20261018T080000Z-0badf00d", pid=4244)
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "attempt_unresolved"
    assert env.relay.launches == []


def test_nonce_lookup_ignores_sessions_that_merely_quote_it(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.head(QUOTA)
    nonce = "rc-20261018T080000Z-0ddba11e"
    _pending(env, nonce, pid=None)
    # The real attempt pushed and was cut off; a later session's prompt quotes the nonce and failed harmlessly.
    write_turn(env.relay.sessions_dir() / "20261018-080030-ffffff",
               [tool_use("x", "Bash", command="git push"), *CODEX_QUOTA], agent="codex",
               prompt=relay_prompt(f"[relay-continuity attempt {nonce}]\ntask"))
    write_turn(env.relay.sessions_dir() / "20261018-080500-aaaaab", EAI,
               prompt=relay_prompt(f"[relay-continuity attempt rc-20261018T080500Z-12345678]\nAudit of {nonce}:\n"
                                   f"[relay-continuity attempt {nonce}]"))
    assert env.relay.find_by_nonce(nonce, T0) == "20261018-080030-ffffff"
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]
    task = env.relay.launches[0]["task"]
    assert rc.PARKED_TEXT in task
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())
    assert any(kind == "finding" and "parked interrupted external operation(s)" in text for kind, text in env.ledger)
    assert env.relay.launches[0]["parent"] == "20261018-080030-ffffff"


def test_nonce_lookup_refuses_ambiguous_matches(tmp_path: Path) -> None:
    env = Env(tmp_path)
    nonce = "rc-20261018T080000Z-abad1dea"
    for sid in ("20261018-080030-aaaaaa", "20261018-080040-bbbbbb"):
        write_turn(env.relay.sessions_dir() / sid, SUCCESS, prompt=relay_prompt(f"[relay-continuity attempt {nonce}]"))
    assert env.relay.find_by_nonce(nonce, T0) is None


@pytest.mark.parametrize("command", [
    "env git push origin HEAD", "env -i PATH=/bin git push", "awk 'BEGIN {system(\"git push\")}'",
    "awk '{print > \"out\"}' f", "curl -XPOST https://example.invalid", "curl -sSd@body https://example.invalid",
    "curl --request=DELETE https://example.invalid", "gh api repos/o/r/issues -ftitle=hello",
    "gh api -XPATCH repos/o/r", "gh api graphql -f query=q", "cat <<EOF > notes\n$(git push)\nEOF",
    "cat <<<x\ngh pr merge 1", "sed 's/a/b/e' f", "sed -n '/x/w out' f", "find . -fprint list",
])
def test_execution_capable_arguments_are_not_read_only(command: str) -> None:
    assert rc.classify_command(command)[0] != "read_only"


@pytest.mark.parametrize("command", [
    "env", "awk '{print $1}' f", "curl -sSL -o /dev/null https://example.invalid", "gh api repos/o/r",
    "cat <<'EOF'\n$(git push)\nEOF", "sed 's/x/error/' f", "sed -n 1,5p f",
])
def test_plain_reads_stay_read_only(command: str) -> None:
    assert rc.classify_command(command)[0] == "read_only"


def test_background_acknowledgement_is_not_completion(tmp_path: Path) -> None:
    bg_agent = tool_use("a", "Agent", subagent_type="general-purpose", run_in_background=True)
    child = tool_use("c", "Bash", command="git push")
    child["parent_tool_use_id"] = "a"
    # Real Claude stream-json shapes: tasks are keyed by task_id; only backgrounded ones stay open.
    started = {"type": "system", "subtype": "task_started", "task_id": "t-a", "tool_use_id": "a",
               "is_backgrounded": True, "task_type": "local_agent"}
    turn = write_turn(tmp_path / "s", [bg_agent, tool_result("a"), started, child, *QUOTA])
    report = rc.classify_turn(turn)
    assert {c.label for c in report.in_flight} == {"Agent &", "git push"}
    assert any(rc.external(c) for c in report.in_flight)
    done = write_turn(tmp_path / "t", [bg_agent, tool_result("a"), started,
                                       {"type": "system", "subtype": "task_notification", "task_id": "t-a",
                                        "tool_use_id": "a", "status": "completed"}, *QUOTA])
    assert rc.classify_turn(done).in_flight == []
    updated = write_turn(tmp_path / "v", [bg_agent, tool_result("a"), started,
                                          {"type": "system", "subtype": "task_updated", "task_id": "t-a",
                                           "patch": {"status": "killed"}}, *QUOTA])
    assert rc.classify_turn(updated).in_flight == []
    # A foreground task reports task_started too; its tool result completes it.
    fg = write_turn(tmp_path / "w", [tool_use("f", "Bash", command="./build.sh"),
                                     {"type": "system", "subtype": "task_started", "task_id": "t-f", "tool_use_id": "f",
                                      "is_backgrounded": False}, tool_result("f"), *QUOTA])
    assert rc.classify_turn(fg).in_flight == []
    # ... unless it was moved to the background while running.
    moved = write_turn(tmp_path / "x", [tool_use("f", "Bash", command="./build.sh"),
                                        {"type": "system", "subtype": "task_started", "task_id": "t-f", "tool_use_id": "f",
                                         "is_backgrounded": False},
                                        {"type": "system", "subtype": "task_updated", "task_id": "t-f",
                                         "patch": {"is_backgrounded": True}}, tool_result("f"), *QUOTA])
    assert [c.label for c in rc.classify_turn(moved).in_flight] == ["build.sh"]
    # A background shell job that was never reported finished is still running.
    shell = write_turn(tmp_path / "u", [tool_use("b", "Bash", command="./deploy.sh", run_in_background=True),
                                        tool_result("b"), *QUOTA])
    assert [c.label for c in rc.classify_turn(shell).in_flight] == ["deploy.sh &"]


def test_creating_permissions_after_an_absent_pin_holds(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.perm["v"] = None
    env.head(SUCCESS)
    assert env.run()[0] == "idle"
    env.perm["v"] = "perm-created"
    env.head(QUOTA, sid="20261018-090000-eeeeee")
    result, sup = env.run("20261018-090000-eeeeee")
    assert result == "held" and sup.state["hold"]["reason"] == "permissions_changed"
    assert env.relay.launches == []


def test_released_permission_hold_repins_the_reviewed_authority(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.head(SUCCESS)
    assert env.run()[0] == "idle"
    env.perm["v"] = "perm-widened"
    env.head(QUOTA, sid="20261018-090000-eeeeee")
    assert env.run("20261018-090000-eeeeee")[0] == "held"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--note", "reviewed the new permissions"]) == 0
    assert env.run("20261018-090000-eeeeee")[0] == "idle"
    assert env.store.load()["permissions_digest"] == "perm-widened"


@pytest.mark.parametrize("events", [
    # A subagent's successful result after the coordinator's own failure decides nothing.
    [*QUOTA, {**claude_result("child ok"), "parent_tool_use_id": "p1"}],
    # Missing or null is_error is not success.
    [{"type": "result", "subtype": "success", "result": "x", "terminal_reason": "completed"}],
    [{"type": "result", "subtype": "success", "is_error": None, "result": "x", "terminal_reason": "completed"}],
    # An empty result without a completed reason is not success.
    [{"type": "result", "subtype": "success", "is_error": False, "result": "", "terminal_reason": None}],
])
def test_ambiguous_terminal_evidence_is_never_success(tmp_path: Path, events: list[Any]) -> None:
    assert rc.classify_turn(write_turn(tmp_path / "s", events)).outcome != "success"


def test_auth_diagnostics_without_terminal_disable_that_provider(tmp_path: Path) -> None:
    turn = write_turn(tmp_path / "s", [{"type": "system", "subtype": "init"}])
    assert rc.classify_turn(turn).outcome == "crash"
    assert rc.classify_turn(turn, diagnostics="Error: Invalid API key · Please run /login").outcome == "auth"
    (turn / "stderr.log").write_text("OAuth token has expired")
    assert rc.classify_turn(turn).outcome == "auth"

    class AuthRelay(FakeRelay):
        def finish(self, proc: FakeProc) -> Any:
            result = super().finish(proc)
            return rc.RunResult(result.session_id, 1, True, "401 Unauthorized: please run /login")
    env = Env(tmp_path / "e")
    env.relay = AuthRelay(env.repo, [("claude", [{"type": "system", "subtype": "init"}]), ("codex", CODEX_SUCCESS)])
    env.relay.clock = env.clock
    env.host.relay = env.relay
    env.head(CRASH)
    result, sup = env.run()
    # Never a retryable crash: Claude's login is broken, so Claude backs off and Codex continues.
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["claude", "codex"]
    assert sup.state["cooldowns"]["claude"]["reason"] == "auth"


@pytest.mark.parametrize("drop", [k for k in rc.default_state() if k not in rc.ADDED_STATE_KEYS])
def test_structurally_incomplete_state_is_corrupt_not_repaired(tmp_path: Path, drop: str) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head(QUOTA)
    state = rc.default_state()
    state.update({"phase": "running", "head_session": HEAD, "chain": [HEAD]})
    del state[drop]
    env.store.root.mkdir(parents=True, exist_ok=True)
    env.store.state_path.write_text(json.dumps(state))
    result, _ = env.run()
    assert result == "held" and env.relay.launches == []
    assert any("JarvisOS ha messo in pausa il lavoro e attende una decisione in Jarvis." in text for text in env.sent)


@pytest.mark.parametrize("corrupt_key,corrupt_val", [("pending", 123), ("counters", "bad"), ("permissions_pinned", "bad")])
def test_corrupt_state_type_holds_without_acting(tmp_path: Path, corrupt_key: str, corrupt_val: Any) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head(QUOTA)
    state = rc.default_state()
    state.update({"phase": "running", "head_session": HEAD, "chain": [HEAD]})
    state[corrupt_key] = corrupt_val
    env.store.root.mkdir(parents=True, exist_ok=True)
    env.store.state_path.write_text(json.dumps(state))
    result, _ = env.run()
    assert result == "held" and env.relay.launches == []
    assert any("JarvisOS ha messo in pausa il lavoro e attende una decisione in Jarvis." in text for text in env.sent)


def test_journal_launch_missing_from_state_holds(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.head(QUOTA)
    env.store.journal({"event": "launch", "nonce": "rc-20261018T075900Z-feedface", "agent": "codex"})
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "attempt_unresolved"
    assert env.relay.launches == []
    assert rc.unsettled_nonces(env.store.journal_path) == ["rc-20261018T075900Z-feedface"]


def test_release_with_drop_pending_settles_unaccounted_journal_attempts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.head(QUOTA)
    env.store.journal({"event": "launch", "nonce": "rc-20261018T075900Z-feedface", "agent": "codex"})
    assert env.run()[0] == "held"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--drop-pending", "--note", "checked: that attempt never ran"]) == 0
    assert rc.unsettled_nonces(env.store.journal_path) == []
    assert env.run()[0] == "idle" and [launch["agent"] for launch in env.relay.launches] == ["codex"]


def test_retried_delivery_counts_against_the_hourly_limit() -> None:
    state = rc.default_state()
    calls: list[str] = []
    outcomes = iter(["http_500", None, None])
    notifier = rc.Notifier(state, sender=lambda t: calls.append(t) or next(outcomes), log=lambda m: None, max_per_hour=1)
    notifier.send("test", T0)  # fails, queued for one retry
    notifier.send("hold", T0 + timedelta(minutes=1), session=HEAD, reason="effects_uncertain", attempt="1")  # fills the hour
    notifier.retry_pending(T0 + timedelta(minutes=2))
    assert len(calls) == 2 and state["notify"]["dropped"] >= 1


def test_fixtures_carry_no_coordinator_narrative() -> None:
    placeholder = "<coordinator narrative removed from fixture>"
    for path in FIXTURES.glob("*/output.jsonl"):
        for line in path.read_text(encoding="utf-8").split("\n"):
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("type") == "result" and event.get("is_error") is False:
                assert event.get("result") in (placeholder, ""), path
    for path in FIXTURES.glob("*/state.json"):
        summary = json.loads(path.read_text()).get("summary") or ""
        assert summary == placeholder or rc.classify_text(summary, None) != "unknown" or len(summary) < 40, path


# ---------------------------------------------------------------------------
# Regressions from the independent Gemini audit of the historical corpus


def test_turn_that_kept_the_previous_output_has_no_evidence_and_holds(tmp_path: Path) -> None:
    # Relay's "No response captured" turn keeps a byte-identical copy of the previous turn's output, while
    # the agent may have worked (and merged) for hours. It must never inherit the previous outcome.
    env = Env(tmp_path)
    session = env.relay.sessions_dir() / HEAD
    write_turn(session, QUOTA, number=1)
    second = write_turn(session, QUOTA, number=2)
    report = rc.classify_turn(second)
    assert (report.outcome, report.no_evidence, report.calls) == ("crash", True, [])
    assert rc.gate(report) == "output_missing"
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "output_missing"
    assert env.relay.launches == []


@pytest.mark.parametrize("content", [None, ""])
def test_missing_or_empty_output_holds(tmp_path: Path, content: str | None) -> None:
    env = Env(tmp_path)
    turn = write_turn(env.relay.sessions_dir() / HEAD, [])
    if content is None:
        (turn / "output.jsonl").unlink()
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "output_missing"
    assert env.relay.launches == []


def test_spend_cap_that_survives_its_session_reset_becomes_a_manual_cap(tmp_path: Path) -> None:
    capped = [claude_result("You've hit your monthly spend limit · raise it at claude.ai/settings/usage · "
                            "your session limit resets 11:50pm (Europe/Rome)", error=True, status=429)]
    # Codex is spend-capped, so the chain waits for Claude's printed reset and retries Claude, which
    # hits the same spend cap again (as in the 2026-09-24 corpus): that is a real cap, held for the maintainer.
    env = Env(tmp_path, [("claude", capped)])
    codex_spend_capped(env)
    env.head(capped)
    result, sup = env.run()
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]
    assert result == "held" and sup.state["hold"]["reason"] == "no_provider_available"
    assert sup.state["cooldowns"]["claude"]["until"] is None
    assert sup.state["cooldowns"]["claude"]["reason"] == "spend_limit"


def test_success_clears_the_spend_cap_memory(tmp_path: Path) -> None:
    capped = [claude_result("You've hit your monthly spend limit · your session limit resets 11:50pm (Europe/Rome)",
                            error=True, status=429)]
    env = Env(tmp_path, [("claude", SUCCESS)])
    codex_spend_capped(env)
    env.head(capped)
    result, sup = env.run()
    assert result == "idle" and sup.state["spend_caps"] == {}


def test_real_corpus_no_response_turn_shape() -> None:
    # The fixture pair is synthetic, but the rule mirrors corpus turns d31beb/turn-013 and bb14c2/turn-012.
    assert rc.same_output_as_previous_turn(FIXTURES / "claude_success") is False


def test_empty_reasonless_result_never_overrides_a_real_terminal(tmp_path: Path) -> None:
    artifact = {"type": "result", "subtype": "success", "is_error": False, "result": "", "terminal_reason": None}
    assert rc.classify_turn(write_turn(tmp_path / "a", [*EAI, artifact])).outcome == "transient"
    assert rc.classify_turn(write_turn(tmp_path / "b", [*QUOTA, artifact])).outcome == "quota"
    # Alone, it is still not success.
    assert rc.classify_turn(write_turn(tmp_path / "c", [artifact])).outcome == "unknown"



# ---------------------------------------------------------------------------
# Regressions from the second independent review


def test_unresolved_hold_is_durable_before_the_attempt_is_journalled_settled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [None])
    env.head(EAI)
    real = env.store.journal

    def dies_on_settle(record: dict[str, Any]) -> None:
        if record.get("event") == "settle":
            raise SystemExit("killed between the hold and its settle record")
        real(record)
    monkeypatch.setattr(env.store, "journal", dies_on_settle)
    with pytest.raises(SystemExit):
        env.run()
    state = env.store.load()
    assert state["phase"] == "held" and state["hold"]["reason"] == "attempt_unresolved" and state["pending"] is None
    monkeypatch.setattr(env.store, "journal", real)
    assert env.run()[0] == "held" and len(env.relay.launches) == 1


def test_marker_quoted_later_in_another_task_is_not_the_attempt(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(QUOTA)
    nonce = "rc-20261018T080000Z-5eedf00d"
    _pending(env, nonce, pid=None)
    # The original session is gone; a maintainer audit prompt quotes the marker on a later line.
    write_turn(env.relay.sessions_dir() / "20261018-080500-aaaaab", SUCCESS,
               prompt=relay_prompt(f"Audit the earlier attempt.\n[relay-continuity attempt {nonce}]"))
    assert env.relay.find_by_nonce(nonce, T0) is None
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "attempt_unresolved"


@pytest.mark.parametrize("command", [
    "sed -e's/.*/git push/e' input", "sed --expression='s/.*/git push/e' input", "sed -ne 's/x/y/w out' f",
    "sed -f prog.sed f", "awk -f deploy.awk", "gawk -i inplace '{print}' f", "awk --file=deploy.awk",
])
def test_program_text_in_options_or_files_is_not_read_only(command: str) -> None:
    assert rc.classify_command(command)[0] != "read_only"


def test_killed_background_subagent_leaves_its_unanswered_calls_in_flight(tmp_path: Path) -> None:
    parent = tool_use("a", "Agent", subagent_type="general-purpose", run_in_background=True)
    child = tool_use("c", "Bash", command="git push")
    child["parent_tool_use_id"] = "a"
    turn = write_turn(tmp_path / "s", [
        parent, tool_result("a"),
        {"type": "system", "subtype": "task_started", "task_id": "t", "tool_use_id": "a", "is_backgrounded": True},
        child, {"type": "system", "subtype": "task_notification", "task_id": "t", "tool_use_id": "a", "status": "killed"},
        *QUOTA])
    report = rc.classify_turn(turn)
    assert [c.label for c in report.in_flight] == ["git push"]
    assert any(rc.external(c) for c in report.in_flight)


@pytest.mark.parametrize("windows", [None, [], [{}], [{"id": "s", "used_percent": "100"}], [{"id": "s", "used_percent": True}]])
def test_unusable_usage_windows_never_block_a_try(tmp_path: Path, windows: Any) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = lambda: {"codex": {"agent_key": "codex", "status": "ok", "as_of": rc.iso(env.clock.now()),
                                            "windows": windows}}
    env.head(QUOTA)
    result, _ = env.run()
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["codex"]


def test_codex_transient_hands_over_to_claude_with_room(tmp_path: Path) -> None:
    # Codex hits a transient and a fresh reading shows Codex capped: Claude, which has room, takes over at once.
    codex_reset = T0 + timedelta(minutes=12)
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.relay.readings = room(env, "claude", exhausted={"codex": codex_reset})
    state = rc.default_state()
    state.update({"head_session": HEAD, "chain": [HEAD], "agent": "codex", "permissions_digest": "perm0",
                  "permissions_pinned": True, "last_switch_at": rc.iso(T0 - timedelta(hours=2))})
    env.store.save(state, T0)
    env.head(CODEX_EAI, agent="codex")
    assert env.run()[0] == "idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]
    assert env.relay.launches[0]["at"] == T0 < codex_reset


def codex_spend_capped(env: Env) -> None:
    """Codex already carries a manual spend cap on this chain, so only Claude can be retried."""
    state = rc.default_state()
    state.update({"head_session": HEAD, "chain": [HEAD], "permissions_digest": "perm0", "permissions_pinned": True,
                  "cooldowns": {"codex": {"until": None, "source": "manual", "reason": "spend_limit", "since": rc.iso(T0)}}})
    env.store.save(state, T0)


SPEND_WITH_RESET = [claude_result("You've hit your monthly spend limit · your session limit resets 11:50pm (Europe/Rome)",
                                  error=True, status=429)]


def test_restart_does_not_escalate_the_same_spend_cap_turn(tmp_path: Path) -> None:
    env = Env(tmp_path)  # any Relay invocation fails the test
    codex_spend_capped(env)
    env.head(SPEND_WITH_RESET)

    def stop_while_waiting(seconds: float) -> None:
        env.store.stop_path.write_text("now")  # the maintainer stops the supervisor during the wait
        env.clock.sleep(seconds)
    env.host.sleep = stop_while_waiting
    for _ in range(2):  # run, stop while waiting, restart on the same head turn, stop again
        assert env.run()[0] == "stopped"
        env.store.stop_path.unlink()
        cooldown = env.store.load()["cooldowns"]["claude"]
        assert cooldown["reason"] == "quota" and cooldown["until"] is not None
    assert env.relay.launches == []


def test_release_clearing_a_spend_cap_retries_the_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spend = [claude_result("You've hit your monthly spend limit", error=True, status=429)]
    env = Env(tmp_path, [("claude", SUCCESS)])
    codex_spend_capped(env)
    env.head(spend)
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "no_provider_available"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--clear-cooldown", "claude", "--note", "spend cap raised"]) == 0
    result, sup = env.run()
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["claude"]
    assert "claude" not in sup.state["cooldowns"]


def test_releasing_a_permissions_hold_does_not_waive_the_side_effect_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.head(SUCCESS)
    assert env.run()[0] == "idle"
    env.perm["v"] = "perm-widened"
    sid = "20261018-090000-eeeeee"
    env.head([tool_use("x", "Bash", command="git push origin HEAD"), *QUOTA], sid=sid)
    result, sup = env.run(sid)
    assert result == "held" and sup.state["hold"]["reason"] == "permissions_changed"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--note", "reviewed the permissions change only"]) == 0
    result, sup = env.run(sid)
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    task = env.relay.launches[0]["task"]
    assert rc.PARKED_TEXT in task
    assert any(kind == "finding" and "parked interrupted external operation(s)" in text for kind, text in env.ledger)
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())


def test_spend_cap_reported_after_its_printed_reset_is_a_spend_limit(tmp_path: Path) -> None:
    # Corpus 20260924-083444-1d5541/turn-004: still capped at 14:27 Rome with "resets 12:40pm".
    late = datetime(2026, 9, 24, 12, 27, 7, tzinfo=UTC)
    turn = write_turn(tmp_path / "s", [claude_result(
        "You've hit your monthly spend limit · raise it at claude.ai/settings/usage · your session limit resets "
        "12:40pm (Europe/Rome)", error=True, status=429)])
    assert rc.classify_turn(turn, ref=late).outcome == "spend_limit"
    assert rc.classify_turn(turn, ref=datetime(2026, 9, 24, 9, 28, tzinfo=UTC)).outcome == "quota"


# ---------------------------------------------------------------------------
# Regressions from the third independent review


@pytest.mark.parametrize(("command", "read_only"), [
    ("sed '1s/.*/git push/e' input", False), ("sed '/x/,/y/s/a/b/w out' f", False), ("sed '$e date' f", False),
    ("sed '2!s/a/b/e' f", False), ("awk 'BEGIN {cmd=\"git push\"; print \"\" | cmd}'", False),
    ("sed 's|a|b|g;s/c/d/' f", True), ("sed '2!d' f", True), ("sed 'y/abc/xyz/' f", True), ("sed '1a hello' f", True),
])
def test_sed_addresses_and_awk_pipes(command: str, read_only: bool) -> None:
    assert (rc.classify_command(command)[0] == "read_only") is read_only


def test_release_acknowledges_only_the_held_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path)  # any Relay invocation fails the test
    session = env.relay.sessions_dir() / HEAD
    write_turn(session, [], number=1)
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["turn"] == f"{HEAD}/turn-001"
    assert sup.state["hold"]["reason"] == "output_missing"
    # Meanwhile a manual REPL turn on the same session leaves an unanswered empty turn.
    write_turn(session, [], number=2)
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--note", "turn 1 cleared"]) == 0
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "output_missing"
    assert sup.state["hold"]["turn"] == f"{HEAD}/turn-002" and env.relay.launches == []


def test_waiting_keeps_the_completed_effects_record(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.head([tool_use("c", "Bash", command="gh pr comment 5 --body done"), tool_result("c"), *QUOTA])
    assert env.run()[0] == "idle"
    task = env.relay.launches[0]["task"]
    assert "[external] gh pr comment" in task and "do not repeat them blindly" in task


def test_returned_session_without_turn_files_holds(tmp_path: Path) -> None:
    class NoTurns(FakeRelay):
        def finish(self, proc: FakeProc) -> Any:
            sid = "20261018-090909-ffffff"
            (self.sessions_dir() / sid).mkdir(parents=True)
            return rc.RunResult(sid, 0, True)
    env = Env(tmp_path)
    env.relay = NoTurns(env.repo, [("claude", SUCCESS)])
    env.relay.clock = env.clock
    env.host.relay = env.relay
    env.head(EAI)
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "output_missing"
    assert len(env.relay.launches) == 1


def test_manual_spend_cap_survives_restart_on_the_same_turn(tmp_path: Path) -> None:
    env = Env(tmp_path)  # any Relay invocation fails the test
    env.head(SPEND_WITH_RESET)
    state = rc.default_state()
    state.update({"head_session": HEAD, "chain": [HEAD], "agent": "claude", "permissions_digest": "perm0",
                  "permissions_pinned": True,
                  "cooldowns": {a: {"until": None, "source": "manual", "reason": "spend_limit", "since": rc.iso(T0)}
                                for a in ("claude", "codex")},
                  "spend_caps": {"claude": {"turn": f"{HEAD}/turn-001", "at": rc.iso(T0)}}})
    env.store.save(state, T0)
    result, sup = env.run()
    assert result == "held" and sup.state["cooldowns"]["claude"]["until"] is None
    assert env.relay.launches == []


def test_released_gate_still_applies_the_provider_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head([tool_use("p", "Bash", command="git push origin HEAD"),
              claude_result("Invalid API key · Please run /login", error=True, status=401)])
    state = rc.default_state()
    state.update({"phase": "held", "head_session": HEAD, "chain": [HEAD],
                  "hold": {"reason": "effects_uncertain", "at": rc.iso(T0), "attempt": None,
                           "turn": f"{HEAD}/turn-001"}})
    env.store.save(state, T0)
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--note", "the push landed"]) == 0
    result, sup = env.run()
    # The release waives the reviewed gate only: Claude's login failure still takes Claude out.
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert sup.state["cooldowns"]["claude"]["reason"] == "auth"


# ---------------------------------------------------------------------------
# Regressions from the fourth independent review


def test_sed_transliteration_does_not_hide_a_following_command() -> None:
    assert rc.classify_command("sed 'y/a/b/;e git push' f")[0] != "read_only"
    assert rc.classify_command("sed 'y/a\\/b/xy/;p' f")[0] == "read_only"


def test_detached_job_in_a_compound_command_stays_in_flight(tmp_path: Path) -> None:
    command = "gh pr comment 5 --body started; nohup git push origin HEAD >/dev/null 2>&1 &"
    assert rc.classify_command(command) == ("external", "git push &")
    turn = write_turn(tmp_path / "s", [tool_use("x", "Bash", command=command), tool_result("x"), *QUOTA])
    report = rc.classify_turn(turn)
    assert [c.label for c in report.in_flight] == ["git push &"]
    assert any(rc.external(c) for c in report.in_flight)



# ---------------------------------------------------------------------------
# Regressions from the fifth independent review


@pytest.mark.parametrize(("command", "expected"), [
    ("bash -lc 'git push origin HEAD' >/tmp/push.log 2>&1 &", ("external", "git push &")),
    ("bash -lc 'echo hi' > out.txt", ("local_write", "bash > file")),
    ("bash -c 'ls; git push'", ("external", "git push")),
    ("bash -lc 'git status'", ("read_only", "git status")),
    ("bash -lc 'npm run dev >/tmp/dev.log 2>&1 &' ; python scripts/smoke_test.py", ("unknown", "npm &")),
])
def test_shell_wrappers_keep_the_outer_commands_effects(command: str, expected: tuple[str, str]) -> None:
    assert rc.classify_command(command) == expected


def test_inner_detachment_survives_a_worse_outer_command(tmp_path: Path) -> None:
    command = "bash -lc 'npm run dev >/tmp/dev.log 2>&1 &' ; python scripts/smoke_test.py"
    turn = write_turn(tmp_path / "s", [tool_use("x", "Bash", command=command), tool_result("x"), *QUOTA])
    assert [(c.label, c.detached) for c in rc.classify_turn(turn).in_flight] == [("npm &", True)]


@pytest.mark.parametrize("command", ["tmux new-session -d -s dev 'npm run dev'", "tmux send-keys -t dev 'make' Enter",
                                     "screen -dmS dev npm run dev", "tmux -L dev new-session -d -s web 'npm run dev'",
                                     "screen -d -m -S web npm run dev", "docker compose up -d", "docker run -d nginx",
                                     "docker start web", "podman-compose up --detach", "systemd-run --user npm run dev",
                                     "vite preview --background", "docker compose up --wait", "pm2 start server.js",
                                     "gunicorn -D app:app", "redis-server --daemonize yes",
                                     "docker compose -f compose.dev.yml restart backend",
                                     "docker run -dt -v \"$PWD:/work\" -w /work python:3.12 python -m pytest -q",
                                     "docker run -itd img", "docker compose -p dev -f c.yml up --detach"])
def test_terminal_multiplexer_launches_stay_in_flight(tmp_path: Path, command: str) -> None:
    turn = write_turn(tmp_path / "s", [tool_use("x", "Bash", command=command), tool_result("x"), *QUOTA])
    assert [c.detached for c in rc.classify_turn(turn).in_flight] == [True]


@pytest.mark.parametrize("command", ["tmux -L dev ls", "docker compose up", "docker run --rm img pytest",
                                     "docker compose logs -f", "docker compose -f compose.dev.yml build",
                                     "docker run --rm -it -v \"$PWD:/w\" img pytest", "docker ps -a"])
def test_attached_multiplexer_and_container_commands_are_not_detached(command: str) -> None:
    assert not rc.classify_command(command)[1].endswith(" &")


@pytest.mark.parametrize(("command", "label"), [("git -C ../wt checkout --detach origin/master", "git checkout"),
                                              ("git switch --detach HEAD~1", "git switch"),
                                              ("git worktree add --detach ../wt origin/master", "git worktree")])
def test_git_detached_head_is_not_a_detached_process(tmp_path: Path, command: str, label: str) -> None:
    """`--detach` on checkout/switch/worktree detaches HEAD; the command has ended when its result arrives."""
    assert rc.classify_command(command) == ("local_write", label)
    full = f"{command} && python3 scripts/devctx.py note proof done"
    turn = write_turn(tmp_path / "s", [tool_use("x", "Bash", command=full), tool_result("x"), *QUOTA])
    assert rc.classify_turn(turn).in_flight == []


@pytest.mark.parametrize(("command", "label"), [("git daemon --detach --base-path=/srv", "git daemon &"),
                                              ("git checkout --detach origin/master &", "git checkout &")])
def test_git_process_detachment_stays_in_flight(tmp_path: Path, command: str, label: str) -> None:
    turn = write_turn(tmp_path / "s", [tool_use("x", "Bash", command=command), tool_result("x"), *QUOTA])
    assert [(c.label, c.detached) for c in rc.classify_turn(turn).in_flight] == [(label, True)]


def test_detached_wrapped_push_stays_in_flight(tmp_path: Path) -> None:
    command = "bash -lc 'git push origin HEAD' >/tmp/push.log 2>&1 &"
    turn = write_turn(tmp_path / "s", [tool_use("x", "Bash", command=command), tool_result("x"), *QUOTA])
    assert [c.label for c in rc.classify_turn(turn).in_flight] == ["git push &"]


@pytest.mark.parametrize(("command", "kind"), [
    ('curl -fsSL "$SCHEMA_URL" -o frontend/openapi.json', "local_write"), ("curl -O https://example.invalid/f", "local_write"),
    ("curl --output=x https://example.invalid", "local_write"), ("wget https://example.invalid/f", "local_write"),
    ("curl -sS https://example.invalid", "read_only"), ("curl -sSo /dev/null https://example.invalid", "read_only"),
    ("wget -qO- https://example.invalid", "read_only"), ("wget --spider https://example.invalid", "read_only"),
    ("curl -XPOST -o out https://example.invalid", "external"),
])
def test_downloads_to_files_are_local_writes(command: str, kind: str) -> None:
    assert rc.classify_command(command)[0] == kind



@pytest.mark.parametrize(("command", "kind"), [
    ("> build.log", "local_write"), ("sort -o out.txt in.txt", "local_write"), ("uniq in.txt out.txt", "local_write"),
    ("sort in.txt", "read_only"), ("uniq -c in.txt", "read_only"),
    ("sort -uo names.txt names.txt", "local_write"), ("sort --output names.txt in.txt", "local_write"),
    ("sort -u in.txt", "read_only"), ("git diff --output=/tmp/review.patch HEAD~1 HEAD", "local_write"),
    ("git log -p --output /tmp/log.txt", "local_write"), ("git diff HEAD~1 HEAD", "read_only"),
    ("sed --in-place=.bak 's/old/new/g' config.txt", "local_write"), ("sed -Ei 's/old/new/g' config.txt", "local_write"),
    ("sed -E 's/old/new/' config.txt", "read_only"), ("xxd -r fixture.hex fixture.bin", "local_write"),
    ("xxd -l 16 file.bin", "read_only"), ("xxd -r -p in.hex", "read_only"),
])
def test_other_file_writing_forms(command: str, kind: str) -> None:
    assert rc.classify_command(command)[0] == kind


@pytest.mark.parametrize(("command", "kind"), [
    ('case "$suite" in backend) python -m pytest -q backend/tests ;; esac', "unknown"),
    ('case "$x" in a) echo hi ;; esac', "read_only"),
    ("git diff 1>/tmp/review.patch", "local_write"), ("git status 2>/tmp/status.err", "local_write"),
    ("gh pr checks 831 &>/tmp/checks.log", "local_write"), ("git status 2>>/tmp/err", "local_write"),
    ("git status 2>/dev/null", "read_only"), ("ls 2>&1", "read_only"), ("git log >&2", "read_only"),
    ("sed ':join;N;$!b join;w /tmp/joined.txt' input.txt", "unknown"), (r"sed ':a;N;$!ba;s/\n/ /g' f", "read_only"),
    ("git branch --set-upstream-to=origin/master", "local_write"), ("git branch --unset-upstream", "local_write"),
    ("git branch newfeature", "local_write"), ("git branch -a", "read_only"), ("git branch -vv", "read_only"),
    ("git branch --merged master", "read_only"), ("git reflog expire --expire=now --all", "local_write"),
    ("git reflog", "read_only"), ("git remote -v set-url origin https://example.invalid/r.git", "local_write"),
    ("git remote -v", "read_only"), ("git remote get-url origin", "read_only"),
    ("curl --config /tmp/backend-smoke.curl", "unknown"), ("curl -sK cfg", "unknown"),
    ("curl -s http://127.0.0.1:8000/health", "read_only"),
    ("wget -qO- -o /tmp/health.log http://127.0.0.1:8000/health", "local_write"), ("wget -qO- http://x", "read_only"),
    (r"tmux has-session -t dev \; send-keys -t dev 'python -m pytest -q' Enter", "unknown"),
    ("tmux source-file /tmp/dev.tmux", "unknown"), ("tmux new-s -d -s web 'npm run dev'", "unknown"),
    ("tmux ls", "read_only"), ("tmux list-windows -t dev", "read_only"),
    ("screen -S dev -X screen python -m pytest -q", "unknown"),
])
def test_review_10_write_and_launch_forms(command: str, kind: str) -> None:
    assert rc.classify_command(command)[0] == kind


# ---------------------------------------------------------------------------
# Spec 197: autonomous incident reconciliation of uncertain operations


def journal(env: Env) -> list[dict[str, Any]]:
    return [json.loads(line) for line in env.store.journal_path.read_text().splitlines()]


def fake_runner(responses: dict[str, tuple[int, str]]) -> Any:
    calls: list[list[str]] = []

    def run(args: list[str], cwd: Path | None = None, timeout: float = 20.0) -> tuple[int | None, str]:
        calls.append(args)
        for key, value in responses.items():
            if key in " ".join(args):
                return value
        return 1, "unexpected"
    run.calls = calls  # type: ignore[attr-defined]
    return run


def bash(command: str) -> Any:
    return rc._claude_call({"id": "x", "name": "Bash", "input": {"command": command}})


@pytest.mark.parametrize(("command", "responses", "expected"), [
    ("cd /r && git push origin feat", {"show-ref": (0, ""), "rev-parse --verify": (0, "a" * 40 + "\n"),
                                       "ls-remote": (0, f"{'a' * 40}\trefs/heads/feat\n")}, "completed"),
    ("cd /wt && git push -u origin HEAD:feat 2>&1", {"abbrev-ref HEAD": (0, "feat"), "rev-parse --verify": (0, "a" * 40),
                                                     "ls-remote": (0, "")}, "not_started"),
    ("git push origin feat", {"show-ref": (0, ""), "rev-parse --verify": (0, "a" * 40),
                              "ls-remote": (0, f"{'b' * 40}\trefs/heads/feat"), "merge-base": (0, "")}, "not_started"),
    ("git push origin feat", {"show-ref": (0, ""), "rev-parse --verify": (0, "a" * 40),
                              "ls-remote": (0, f"{'b' * 40}\trefs/heads/feat"), "merge-base": (1, "")}, None),
    ("git push --force origin feat", {"show-ref": (0, ""), "rev-parse --verify": (0, "a" * 40), "ls-remote": (0, "")}, None),
    ("git push origin feat", {"show-ref": (0, ""), "rev-parse --verify": (0, "a" * 40),
                              "ls-remote": (128, "fatal: Authentication failed")}, "insufficient_permissions"),
    # Review 1: the agent's working directory persists across calls, so HEAD/upstream are unknown without a cd.
    ("git push", {"abbrev-ref": (0, "origin/master"), "rev-parse --verify": (0, "a" * 40),
                  "ls-remote": (0, f"{'a' * 40}\trefs/heads/master")}, None),
    ("git push origin HEAD", {"abbrev-ref HEAD": (0, "master"), "rev-parse --verify": (0, "a" * 40),
                              "ls-remote": (0, f"{'a' * 40}\trefs/heads/master")}, None),
    ("cd wt && git push origin feat", {}, None),
    # Review 2: a tag (or any non-branch) push is never probed as a branch.
    ("git push origin v1", {"show-ref": (1, ""), "rev-parse --verify": (0, "a" * 40), "ls-remote": (0, "")}, None),
    ("git push origin refs/tags/v1", {}, None),
    ("git push --tags origin", {}, None),
    ("git push origin feat && gh pr create --fill", {}, None),  # two effectful steps: only a diagnosis can tell
    ("git push origin $BRANCH", {}, None),
    ("gh pr merge 12 --squash", {"pr view 12": (0, '{"number": 12, "state": "MERGED"}')}, "completed"),
    ("gh pr merge 12 --squash", {"pr view 12": (0, '{"number": 12, "state": "OPEN"}')}, "not_started"),
    ("gh pr merge 12 --auto --squash", {}, None),
    ("gh pr merge -m 42", {"pr view 42": (0, '{"number": 42, "state": "MERGED"}')}, "completed"),  # -m is --merge
    ("gh pr merge -r --delete-branch", {"pr view": (0, '{"number": 7, "state": "MERGED"}')}, None),  # target unknown
    ("gh pr create --head feat --fill", {"pr list": (0, '[{"number": 2, "state": "MERGED"}]')}, None),
    ("gh pr create --fill", {}, None),
    ("gh pr merge 12", {"pr view 12": (1, "HTTP 401: Bad credentials (gh auth login)")}, "insufficient_permissions"),
    ("gh pr create --head feat --fill", {"pr list": (0, '[{"number": 3, "state": "OPEN"}]')}, "completed"),
    ("gh pr create --head feat --fill", {"pr list": (0, "[]")}, "not_started"),
    ("gh pr comment 3 --body hi", {}, None),
    ("./deploy.sh", {}, None),
])
def test_deterministic_probes(command: str, responses: dict[str, tuple[int, str]], expected: str | None) -> None:
    run = fake_runner(responses)
    probed = rc.probe_call(bash(command), Path("/r"), run)
    assert (probed[0] if probed else None) == expected
    for args in run.calls:  # probes only read
        assert (args[3] if args[:2] == ["git", "-C"] else " ".join(args[1:3])) in (
            "rev-parse", "ls-remote", "merge-base", "show-ref", "pr view", "pr list")


def test_file_probes(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    edit = rc._claude_call({"id": "e", "name": "Edit", "input": {"file_path": str(target), "old_string": "x = 1",
                                                                  "new_string": "x = 2"}})
    write = rc._claude_call({"id": "w", "name": "Write", "input": {"file_path": str(target), "content": "x = 2\n"}})
    assert rc.probe_call(write, tmp_path)[0] == "not_started"
    target.write_text("x = 1\n")
    assert rc.probe_call(edit, tmp_path)[0] == "not_started"
    assert rc.probe_call(write, tmp_path) is None
    target.write_text("x = 2\n")
    assert rc.probe_call(edit, tmp_path)[0] == "completed" and rc.probe_call(write, tmp_path)[0] == "completed"
    assert "content" not in json.dumps(rc.TurnReport("crash", "claude", "", calls=[write]).to_json())


# ---------------------------------------------------------------------------
# Spec 197 review wave 2: durable provider wait and pre-execution read-only enforcement


# ---------------------------------------------------------------------------
# Spec 201: durable missions and the persistent owner

DIRECTIVE = "L20261020085928-0431"


def mission_def(*texts: str, checks: dict[int, dict[str, Any] | None] | None = None, session: str | None = None,
                mid: str = "m-20261018T075500Z-abc123", submitted: datetime = T0 - timedelta(minutes=5)) -> dict[str, Any]:
    # The fake host accepts checks by default. Explicit None models a legacy unchecked mission.
    tasks = [{"text": t, **({"check": check} if check is not None else {})}
             for i, t in enumerate(texts)
             for check in [(checks or {}).get(i, {"kind": "pr_merged", "pr": 1})]]
    return {"schema": rc.MISSION_SCHEMA, "id": mid, "authority": DIRECTIVE, "tasks": tasks,
            "submitted_at": rc.iso(submitted), "session": session, "repo": "/repo"}


def start_mission(env: Env, mission: dict[str, Any]) -> None:
    state = rc.default_state()
    state["mission"] = {"id": mission["id"], "next": 0, "total": len(mission["tasks"]), "done": []}
    env.store.save(state, T0)


def run_mission(env: Env, mission: dict[str, Any], session: str | None = None) -> tuple[str, Any]:
    sup = env.supervisor()
    sup.mission = mission
    return sup.run(session), sup


def journal_events(store: Any) -> list[str]:
    return [json.loads(line)["event"] for line in store.journal_path.read_text().splitlines()]


def test_mission_validation_rejects_unsafe_definitions() -> None:
    assert rc.validate_mission(mission_def("a", checks={0: {"kind": "pr_merged", "pr": 846}})) is None
    assert rc.validate_mission(mission_def("a", checks={0: {"kind": "path_exists", "path": "docs/x.md"}})) is None
    bad = [
        {**mission_def("a"), "authority": "maintainer said so"},
        {**mission_def("a"), "id": "m-1"},
        {**mission_def("a"), "tasks": []},
        mission_def(" "),
        mission_def("use token ghp_" + "a" * 36),
        mission_def("a", checks={0: {"kind": "shell", "cmd": "true"}}),
        mission_def("a", checks={0: {"kind": "path_exists", "path": "/etc/passwd"}}),
        mission_def("a", checks={0: {"kind": "path_exists", "path": "../outside"}}),
        mission_def("a", checks={0: {"kind": "pr_merged", "pr": True}}),
        {**mission_def("a"), "tasks": [{"text": "a", "agent": "codex"}]},
    ]
    assert [n for n, m in enumerate(bad) if rc.validate_mission(m) is None] == []


def test_mission_advances_each_task_only_on_success_and_completes(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS), ("claude", SUCCESS), ("claude", SUCCESS)])
    mission = mission_def("first task", "second task", "third task")
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "idle"
    launches = env.relay.launches
    assert [launch["parent"] for launch in launches] == [None, "20261018-000001-bbbbbb", "20261018-000002-bbbbbb"]
    for n, (launch, text) in enumerate(zip(launches, ("first task", "second task", "third task"), strict=True), 1):
        assert f"task {n}/3" in launch["task"] and launch["task"].endswith(f"{rc.MISSION_HEADER}\n{text}")
        assert DIRECTIVE in launch["task"] and "devctx.py recover" in launch["task"]
    rec = sup.state["mission"]
    assert rec["next"] == 3 and rec["completed_at"] and [d["task"] for d in rec["done"]] == [0, 1, 2]
    assert journal_events(env.store).count("task_completed") == 3 and "mission_completed" in journal_events(env.store)
    assert sup.state["phase"] == "idle"
    assert sum("ha completato una parte del lavoro" in e for e in env.events()) == 3
    assert any("ha completato il lavoro richiesto" in e for e in env.events())
    assert not any("awaiting maintainer" in e for e in env.events())


def test_mission_quota_fails_over_to_codex_with_task_context_and_continues(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS), ("claude", QUOTA), ("codex", CODEX_SUCCESS), ("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    mission = mission_def("first task", "second task", "third task")
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["claude", "claude", "codex", "codex"]
    takeover = env.relay.launches[2]["task"]
    assert "grants no new authority" in takeover  # the spec 195 recovery prompt, not a fresh task
    assert takeover.endswith(f"task 2/3, which has not been recorded complete:\n{rc.MISSION_HEADER}\nsecond task")
    done = sup.state["mission"]["done"]
    assert [(d["task"], d["agent"]) for d in done] == [(0, "claude"), (1, "codex"), (2, "codex")]
    assert sup.state["cooldowns"]["claude"]["reason"] == "quota"
    assert any("ha cambiato assistente" in e for e in env.events())


def test_mission_fails_over_on_a_stale_codex_reading_without_probing(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", QUOTA), ("codex", CODEX_SUCCESS)])
    stale = reading("codex", 4, T0 - timedelta(hours=3), T0 - timedelta(hours=6))  # an idle host's old rollout
    env.relay.readings = lambda: {**room(env, "claude")(), "codex": stale}
    mission = mission_def("one task")
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "idle" and not hasattr(env.host, "refresh_codex_quota")
    assert [launch["agent"] for launch in env.relay.launches] == ["claude", "codex"]
    assert env.relay.launches[1]["at"] == T0  # tried at once: no probe turn, no recheck wait
    assert sup.state["mission"]["done"][0]["agent"] == "codex"


def test_mission_fallback_returns_to_recovered_claude_without_retrying_codex(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.relay.readings = None  # `agent-relay limits` returned nothing usable
    mission = mission_def("one task")
    state = rc.default_state()
    state.update({"mission": {"id": mission["id"], "next": 0, "total": 1, "done": []}, "agent": "codex",
                  "last_switch_at": rc.iso(T0 - timedelta(minutes=1)), "switches": [rc.iso(T0 - timedelta(minutes=1))],
                  "cooldowns": {"claude": {"until": rc.iso(T0 - timedelta(seconds=1)), "source": "limits",
                                           "reason": "quota", "since": rc.iso(T0 - timedelta(hours=5))}}})
    env.store.save(state, T0)
    result, sup = run_mission(env, mission)
    # Claude's expired cooldown ends by itself (no `release --clear-cooldown`), and the dwell never pins the
    # chain to fallback Codex: Claude starts at once without an unnecessary Codex turn.
    assert result == "idle"
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]
    assert env.relay.launches[0]["at"] == T0
    assert "claude" not in sup.state["cooldowns"]
    assert sup.state["mission"]["done"][0]["agent"] == "claude"


def test_restart_preserves_the_pending_mission_and_recovers_providers_by_time(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", NO_RESET_QUOTA), ("codex", CODEX_NO_RESET_QUOTA), ("claude", SUCCESS)])

    def stop_during_wait(seconds: float) -> None:  # the owner is stopped while both providers are out
        env.store.stop_path.write_text("x")
        env.clock.sleep(seconds)
    env.host.sleep = stop_during_wait
    mission = mission_def("one task")
    start_mission(env, mission)
    assert run_mission(env, mission)[0] == "stopped"
    saved = env.store.load()
    assert saved["phase"] == "waiting" and saved["mission"]["next"] == 0 and saved["pending"] is None
    assert {a: c["until"] for a, c in saved["cooldowns"].items()} == {"claude": rc.iso(T0 + timedelta(minutes=30)),
                                                                     "codex": rc.iso(T0 + timedelta(minutes=30))}
    env.store.stop_path.unlink()
    env.host.sleep = env.clock.sleep
    env.clock.t = T0 + timedelta(minutes=10)  # restarted before the resets: the same turn is decided again
    result, sup = run_mission(env, mission, saved["head_session"])  # as `serve` resumes it
    assert result == "idle"
    # Re-deciding Codex's quota turn kept its recorded cooldown (no extension, no extra backoff strike): the
    # providers recovered by time alone, at the original reset, and finished the preserved task.
    assert [launch["agent"] for launch in env.relay.launches] == ["claude", "codex", "claude"]
    assert env.relay.launches[2]["at"] == T0 + timedelta(minutes=30)
    assert [d["task"] for d in sup.state["mission"]["done"]] == [0] and sup.state["mission"]["next"] == 1


def test_mission_restart_adopts_running_attempt_and_continues_remaining_tasks(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    mission = mission_def("first task", "second task")
    env.head(SUCCESS)  # task 1's session
    nonce = "rc-20261018T080000Z-0badf00d"
    state = rc.default_state()
    state.update({"phase": "running", "head_session": HEAD, "chain": [HEAD], "agent": "codex", "permissions_digest": "perm0",
                  "permissions_pinned": True,
                  "mission": {"id": mission["id"], "next": 1, "total": 2,
                              "done": [{"task": 0, "session": HEAD, "agent": "claude", "at": rc.iso(T0),
                                        "outcome": "verified"}]},
                  "pending": {"nonce": nonce, "agent": "codex", "parent": HEAD, "started_at": rc.iso(T0), "pid": 4242,
                              "pid_start": 42, "fingerprint": "fp0", "attempt": 1, "task": 1}})
    env.store.save(state, T0)
    env.store.journal({"event": "launch", "nonce": nonce})
    env.alive[4242] = 2

    def finish_pending() -> None:
        write_turn(env.relay.sessions_dir() / "20261018-080100-cccccc", CODEX_SUCCESS, agent="codex",
                   prompt=relay_prompt(f"[relay-continuity attempt {nonce}]"))
    env.relay.finish_pending = finish_pending  # type: ignore[attr-defined]
    result, sup = run_mission(env, mission, HEAD)
    assert result == "idle"
    assert env.relay.launches == []  # the adopted attempt was never relaunched, and it was the last task
    assert sup.state["mission"]["next"] == 2 and sup.state["mission"]["done"][-1]["session"] == "20261018-080100-cccccc"
    assert sup.state["mission"]["completed_at"]


def test_mission_crash_while_settling_success_adopts_instead_of_relaunching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = Env(tmp_path)
    mission = mission_def("one task")
    start_mission(env, mission)
    nonce = "rc-20261018T080000Z-0badf00d"
    pending = {"nonce": nonce, "agent": "claude", "parent": None, "started_at": rc.iso(T0),
               "pid": None, "pid_start": None, "fingerprint": "fp0", "attempt": 1, "task": 0}
    state = env.store.load()
    state["pending"] = pending
    env.store.save(state, T0)
    session = "20261018-080100-cccccc"
    write_turn(env.relay.sessions_dir() / session, SUCCESS, agent="claude",
               prompt=relay_prompt(f"[relay-continuity attempt {nonce}]"))
    sup = env.supervisor()
    sup.mission = mission
    sup.state = env.store.load()

    def crash_before_progress(*_: Any) -> None:
        raise RuntimeError("simulated process death")

    monkeypatch.setattr(sup, "_advance", crash_before_progress)
    with pytest.raises(RuntimeError, match="simulated process death"):
        sup._settle(pending, session)
    assert env.store.load()["pending"]["nonce"] == nonce

    result, restarted = run_mission(env, mission)
    assert result == "idle"
    assert env.relay.launches == []
    assert restarted.state["mission"]["next"] == 1
    assert restarted.state["mission"]["completed_at"]


def test_mission_restart_with_unsettled_journal_launch_holds(tmp_path: Path) -> None:
    env = Env(tmp_path)
    mission = mission_def("first task")
    start_mission(env, mission)
    env.store.journal({"event": "launch", "nonce": "rc-20261018T075900Z-feedface"})  # launched; state lost it
    result, sup = run_mission(env, mission)
    assert result == "held" and sup.state["hold"]["reason"] == "attempt_unresolved"
    assert env.relay.launches == [] and sup.state["mission"]["next"] == 0


def test_mission_uncertain_external_effect_parks_and_continues(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS),
                         ("claude", [tool_use("p", "Bash", command="git push origin x"), *QUOTA]),
                         ("codex", CODEX_SUCCESS),
                         ("claude", SUCCESS)])
    env.relay.readings = room(env, "codex")
    mission = mission_def("first task", "second task", "third task")
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["hold"] is None
    assert len(env.relay.launches) == 4
    assert env.relay.launches[2]["agent"] == "codex"
    assert rc.PARKED_TEXT in env.relay.launches[2]["task"]
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())
    assert any(kind == "finding" and "parked interrupted external operation(s)" in text for kind, text in env.ledger)
    assert "mission_completed" in journal_events(env.store)


def test_mission_task_check_must_pass_before_advancing(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS), ("claude", SUCCESS)])
    seen: list[dict[str, Any]] = []
    env.host.task_check = lambda check: seen.append(check) or (None if len(seen) > 2 else "PR #846 is OPEN")
    mission = mission_def("merge 846", checks={0: {"kind": "pr_merged", "pr": 846}})
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    # An unconfirmed claim of completion does not advance the task: it is a checkpoint, resumed until confirmed.
    assert result == "idle" and sup.state["mission"]["completed_at"]
    assert seen == [{"kind": "pr_merged", "pr": 846}] * 3 and len(env.relay.launches) == 2
    events = journal_events(env.store)
    assert events.index("task_check_failed") < events.index("task_checkpointed") < events.index("task_completed")


def test_unchecked_mission_cannot_complete_on_successful_provider_turn(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    mission = mission_def("implement, test and merge an engineering deliverable", checks={0: None})
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "held"
    assert sup.state["hold"]["reason"] == "task_check_failed"
    assert sup.state["mission"]["next"] == 0
    assert "mission_completed" not in journal_events(env.store)
    assert len(env.relay.launches) == 1


def test_release_advancing_the_last_task_completes_without_relaunching(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Incident 2026-10-30: the released turn had failed, so the owner relaunched it for task index `total`.
    env = Env(tmp_path, [("claude", SUCCESS)])
    root = tmp_path / "control"
    mission = mission_def("cycle")
    _write_mission(root, mission)
    env.head([IN_FLIGHT["git push"], *QUOTA])
    store = rc.mission_store(root, mission["id"])
    state = rc.default_state()
    state.update({"phase": "held", "head_session": HEAD, "chain": [HEAD], "agent": "claude",
                  "permissions_digest": "perm0", "permissions_pinned": True,
                  "hold": {"reason": "effects_uncertain", "at": rc.iso(T0), "attempt": None, "turn": f"{HEAD}/turn-001"},
                  "mission": {"id": mission["id"], "next": 0, "total": 1, "done": []}})
    store.save(state, T0)
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    assert rc.main(["release", "--mission", mission["id"], "--advance", "--note", "merged and verified by hand"]) == 0
    factory = lambda s, m: rc.Supervisor(s, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:idle"
    rec = store.load()["mission"]
    assert rec["completed_at"] and rec["next"] == 1 and [rc.task_outcome(d) for d in rec["done"]] == ["maintainer_attested"]
    assert env.relay.launches == [] and "mission_completed" in journal_events(store)
    assert rc.mission_status(store)[0] == "complete"


def test_mission_checkpoint_stays_pending_until_check_passes(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS, "continue"), ("claude", SUCCESS, "propose_done")])
    checks: list[dict[str, Any]] = []
    env.host.task_check = lambda check: checks.append(check) or None
    mission = mission_def("merge the deliverable", checks={0: {"kind": "pr_merged", "pr": 846}})
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["mission"]["next"] == 1
    assert len(env.relay.launches) == 2 and len(checks) == 1
    assert journal_events(env.store).count("task_checkpointed") == 1
    assert journal_events(env.store).count("task_completed") == 1


def test_mission_repeated_checkpoints_have_a_finite_bound(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS, "continue")] * rc.MAX_TASK_CHECKPOINTS)
    mission = mission_def("unfinished", checks={0: {"kind": "pr_merged", "pr": 1}})
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "held" and sup.state["hold"]["reason"] == "task_checkpoint_limit"
    assert sup.state["mission"]["next"] == 0
    assert len(env.relay.launches) == rc.MAX_TASK_CHECKPOINTS


def test_check_task_is_read_only_and_bounded_to_the_repository(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "x.md").write_text("x")
    assert rc.check_task(tmp_path, {"kind": "path_exists", "path": "docs/x.md"}) is None
    assert rc.check_task(tmp_path, {"kind": "path_exists", "path": "docs/y.md"})
    calls: list[list[str]] = []

    def gh(args: list[str], **_: Any) -> tuple[int, str]:
        calls.append(args)
        return 0, "MERGED\n"
    assert rc.check_task(tmp_path, {"kind": "pr_merged", "pr": 846}, run=gh) is None
    assert calls == [["gh", "pr", "view", "846", "--json", "state", "-q", ".state"]]
    assert rc.check_task(tmp_path, {"kind": "pr_merged", "pr": 846}, run=lambda *a, **k: (0, "OPEN")) == "PR #846 is OPEN"
    assert rc.check_task(tmp_path, {"kind": "pr_merged", "pr": 846}, run=lambda *a, **k: (1, ""))


def _write_mission(root: Path, mission: dict[str, Any]) -> None:
    rc.write_json_atomic(rc.missions_dir(root) / f"{mission['id']}.json", mission)


def test_serve_step_runs_missions_one_at_a_time_in_submission_order(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS), ("claude", SUCCESS)])
    root = tmp_path / "control"
    first = mission_def("first mission", mid="m-20261018T070000Z-aaaaaa", submitted=T0 - timedelta(hours=1))
    second = mission_def("second mission", mid="m-20261018T060000Z-bbbbbb", submitted=T0 - timedelta(minutes=30))
    _write_mission(root, second)
    _write_mission(root, first)  # file names sort the other way: order is by submission time
    factory = lambda store, mission: rc.Supervisor(store, env.host, env.limits, sender=env.sender)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{first['id']}:idle"
    assert "first mission" in env.relay.launches[0]["task"]
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{second['id']}:idle"
    assert "second mission" in env.relay.launches[1]["task"]
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == "empty"
    assert journal_events(rc.mission_store(root, first["id"]))[0] == "mission_started"


def test_serve_step_waits_for_a_live_repl_and_a_held_mission_blocks_the_queue(tmp_path: Path) -> None:
    env = Env(tmp_path)
    root = tmp_path / "control"
    held = mission_def("held one", mid="m-20261018T070000Z-aaaaaa", submitted=T0 - timedelta(hours=1))
    later = mission_def("later one", mid="m-20261018T070100Z-bbbbbb", submitted=T0 - timedelta(minutes=30))
    _write_mission(root, held)
    _write_mission(root, later)
    factory = lambda store, mission: rc.Supervisor(store, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: ["repl_active"]) == f"waiting:{held['id']}:repl_active"
    assert env.relay.launches == []
    store = rc.mission_store(root, held["id"])
    state = rc.default_state()
    state.update({"phase": "held", "hold": {"reason": "permissions_changed", "at": rc.iso(T0), "attempt": 1, "turn": "x"},
                  "mission": {"id": held["id"], "next": 0, "total": 1, "done": []}})
    store.save(state, T0)
    assert rc.serve_step(root, factory, conflicts=lambda: []) == f"held:{held['id']}"
    assert env.relay.launches == []
    busy = rc.Lock(root / "supervisor.lock")
    assert busy.acquire()
    try:
        assert rc.serve_step(root, factory, conflicts=lambda: []) == "busy"
    finally:
        busy.release()


def test_serve_step_holds_on_a_corrupt_earlier_mission(tmp_path: Path) -> None:
    root = tmp_path / "control"
    first = mission_def("first", mid="m-20261018T070000Z-aaaaaa", submitted=T0 - timedelta(hours=1))
    later = mission_def("later", mid="m-20261018T070100Z-bbbbbb", submitted=T0 - timedelta(minutes=30))
    _write_mission(root, first)
    _write_mission(root, later)
    first_path = rc.missions_dir(root) / f"{first['id']}.json"
    first_path.write_text("{")
    assert rc.serve_step(root, lambda *_: pytest.fail("should not execute"), conflicts=lambda: []) == f"corrupt:{first['id']}"
    first_path.write_text(json.dumps(first))
    state = rc.default_state()
    state["mission"] = {"id": first["id"], "next": 0, "total": 2, "done": []}
    rc.mission_store(root, first["id"]).save(state, T0)
    assert rc.serve_step(root, lambda *_: pytest.fail("should not execute"), conflicts=lambda: []) == f"corrupt:{first['id']}"


def test_mission_store_keeps_the_existing_chain_hold_untouched(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    root = tmp_path / "control"
    chain = rc.Store(root)
    held = rc.default_state()
    held.update({"phase": "held", "head_session": HEAD, "chain": [HEAD],
                 "hold": {"reason": "effects_uncertain", "at": rc.iso(T0), "attempt": 6, "turn": f"{HEAD}/turn-006"}})
    chain.save(held, T0)
    before = chain.state_path.read_bytes()
    _write_mission(root, mission_def("independent work"))
    factory = lambda store, mission: rc.Supervisor(store, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: []).endswith(":idle")
    assert chain.state_path.read_bytes() == before and not chain.journal_path.exists()


def test_cli_submit_requires_a_recorded_directive_and_is_durable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "control"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(rc, "repo_root", lambda: tmp_path)
    ledger = [{"id": DIRECTIVE, "kind": "directive"}, {"id": "L20261020121757-26d5", "kind": "claim"}]
    monkeypatch.setattr(rc.devctx, "read_ledger", lambda env: ledger)
    notes: list[Any] = []
    monkeypatch.setattr(rc.devctx, "append_entry", lambda env, entry: notes.append(entry))
    spec = tmp_path / "m.json"
    spec.write_text(json.dumps({"authority": "L20261020121757-26d5", "tasks": [{"text": "a"}]}))
    assert rc.main(["submit", "--mission-file", str(spec)]) == 2  # a claim is not a maintainer directive
    spec.write_text(json.dumps({"authority": DIRECTIVE, "tasks": [{"text": "a"}], "agent": "codex"}))
    assert rc.main(["submit", "--mission-file", str(spec)]) == 2
    spec.write_text(json.dumps({"authority": DIRECTIVE, "tasks": [{"text": "a"}, {"text": "b"}]}))
    assert rc.main(["submit", "--mission-file", str(spec)]) == 0
    [(mission, mid, problem)] = rc.load_missions(root)
    assert problem is None and mission["tasks"][1]["text"] == "b" and mission["authority"] == DIRECTIVE
    assert rc.mission_status(rc.mission_store(root, mid))[0] == "queued" and len(notes) == 1


def test_cli_serve_refuses_outside_the_sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path))
    monkeypatch.setattr(rc_roadmap, "in_sandbox", lambda: False)
    assert rc.main(["serve", "--once", "--no-notify"]) == 2
    assert not (tmp_path / "serve.lock").exists()


def test_cli_serve_keeps_an_operator_stop_across_restart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path))
    monkeypatch.setattr(rc_roadmap, "in_sandbox", lambda: True)
    (tmp_path / "STOP").write_text("operator stop")
    assert rc.main(["serve", "--once", "--no-notify"]) == 0
    assert (tmp_path / "STOP").read_text() == "operator stop"
    assert not (tmp_path / "serve.lock").exists()


def test_cli_serve_pins_the_sandbox_provider_logins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    login = home / ".local/share/jarvisos-sandbox/state/claude"
    login.mkdir(parents=True)
    (login / ".credentials.json").write_text("{}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))  # what a Claude shell's launcher leaves behind
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home / ".claude"))
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path / "control"))
    monkeypatch.setattr(rc_roadmap, "in_sandbox", lambda: True)
    monkeypatch.setattr(rc.shutil, "which", lambda _name: None)  # stop right after the environment is set
    assert rc.main(["serve", "--once", "--no-notify"]) == 2
    assert os.environ["CODEX_HOME"] == str(home / ".local/share/jarvisos-sandbox/state/codex")
    assert os.environ["CLAUDE_CONFIG_DIR"] == str(login)
    assert (home / ".claude/.credentials.json").resolve() == (login / ".credentials.json").resolve()


def test_sandbox_provider_env_pins_the_github_login_only_when_installed(tmp_path: Path) -> None:
    state = tmp_path / ".local/share/jarvisos-sandbox/state"
    assert "GH_CONFIG_DIR" not in rc.sandbox_provider_env(tmp_path)
    assert "GIT_CONFIG_GLOBAL" not in rc.sandbox_provider_env(tmp_path)
    (state / "gh").mkdir(parents=True)
    (state / "gh/hosts.yml").write_text("github.com: {}\n")
    (state / "gitconfig").write_text("[credential]\n")
    env = rc.sandbox_provider_env(tmp_path)
    assert env["GH_CONFIG_DIR"] == str(state / "gh") and env["GIT_CONFIG_GLOBAL"] == str(state / "gitconfig")


def test_relay_claude_credentials_link_never_replaces_an_existing_file(tmp_path: Path) -> None:
    login, home = tmp_path / "login", tmp_path / "home"
    rc.link_relay_claude_credentials(login, home)
    assert not (home / ".claude").exists()  # no sandbox login: nothing to point at
    login.mkdir()
    (login / ".credentials.json").write_text("sandbox")
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/.credentials.json").write_text("own")
    with pytest.raises(ValueError, match="credential paths differ"):
        rc.link_relay_claude_credentials(login, home)
    assert (home / ".claude/.credentials.json").read_text() == "own"
    assert (login / ".credentials.json").read_text() == "sandbox"


def test_relay_claude_credentials_link_accepts_same_file(tmp_path: Path) -> None:
    login, home = tmp_path / "login", tmp_path / "home"
    login.mkdir()
    (login / ".credentials.json").write_text("sandbox")
    rc.link_relay_claude_credentials(login, home)
    rc.link_relay_claude_credentials(login, home)
    assert (home / ".claude/.credentials.json").is_symlink()
    assert (home / ".claude/.credentials.json").samefile(login / ".credentials.json")


def test_cli_serve_refuses_divergent_relay_claude_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    login = home / ".local/share/jarvisos-sandbox/state/claude/.credentials.json"
    canonical = home / ".claude/.credentials.json"
    login.parent.mkdir(parents=True)
    canonical.parent.mkdir(parents=True)
    login.write_text("sandbox")
    canonical.write_text("own")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path / "control"))
    monkeypatch.setattr(rc_roadmap, "in_sandbox", lambda: True)
    monkeypatch.setattr(rc.shutil, "which", lambda _name: pytest.fail("owner reached CLI startup"))

    assert rc.main(["serve", "--once", "--no-notify"]) == 2
    next_owner = rc.Lock(tmp_path / "control/serve.lock")
    assert next_owner.acquire()  # refusal released the owner lock
    next_owner.release()
    assert login.read_text() == "sandbox" and canonical.read_text() == "own"
    assert "sandbox" not in capsys.readouterr().err


def test_relay_start_opens_a_new_session_with_closed_stdin_and_profile_env(tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(rc.subprocess, "Popen", lambda args, **kw: seen.update(args=args, **kw))
    rc.RelayAdapter(tmp_path, env={"AGENT_RELAY_CLAUDE_PERMISSION_MODE": "bypassPermissions"}).start("claude", None, "t", 1)
    assert "--continue" not in seen["args"] and seen["stdin"] is subprocess.DEVNULL
    # model and effort are stated at launch, never left to a CLI alias or default
    assert seen["args"][-2:] == ["--model", "claude-opus-5-6"] and seen["env"]["CLAUDE_CODE_EFFORT_LEVEL"] == "high"
    assert seen["env"]["AGENT_RELAY_CLAUDE_PERMISSION_MODE"] == "bypassPermissions" and "PATH" in seen["env"]
    rc.RelayAdapter(tmp_path).start("codex", HEAD, "t", 1)
    assert seen["args"][4:6] == ["--continue", HEAD] and seen["env"] is None


def test_mission_claude_entrypoint_replaces_relays_default_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import runpy

    entrypoint = Path(rc.__file__).resolve().parent / "relay_mission_bin" / "claude"
    real = tmp_path / "claude-real"
    real.write_text("real")
    main = runpy.run_path(str(entrypoint))["main"]
    monkeypatch.setattr("socket.gethostname", lambda: "jarvis-sandbox")
    monkeypatch.setenv("JARVISOS_MISSION_PROFILE", "1")
    monkeypatch.setenv("RELAY_CLAUDE_REAL_BIN", str(real))
    monkeypatch.setattr("sys.argv", [str(entrypoint), "--permission-mode", "default", "--settings", "rules.json",
                                    "-p", "task"])
    invoked: list[Any] = []

    def execv(path: str, argv: list[str]) -> None:
        invoked.append((path, argv))
        raise RuntimeError("captured exec")

    monkeypatch.setattr("os.execv", execv)
    with pytest.raises(RuntimeError, match="captured exec"):
        main()
    assert invoked == [(str(real), [str(real), "--settings", "rules.json", "-p", "task",
                                    "--permission-mode", "bypassPermissions"])]
    monkeypatch.setattr("socket.gethostname", lambda: "ordinary-host")
    assert main() == 2


def test_release_mission_hold_and_advance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    root = tmp_path / "control"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    mission = mission_def("merge it", "then this", checks={0: None})
    _write_mission(root, mission)  # task 1 has no completion check: its claimed finish holds
    factory = lambda store, m: rc.Supervisor(store, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:held"
    assert rc.main(["release", "--mission", mission["id"], "--advance", "--note", "merged by hand"]) == 0
    env.relay.script = [("claude", SUCCESS)]
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:idle"
    assert "then this" in env.relay.launches[-1]["task"]
    state = rc.mission_store(root, mission["id"]).load()
    assert [d.get("by") for d in state["mission"]["done"]] == ["maintainer", None] and state["mission"]["completed_at"]
    assert rc.Store(root).state_path.exists() is False  # the `run` chain store was never touched


def test_cancel_refuses_an_unsettled_attempt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "control"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    mission = mission_def("x")
    _write_mission(root, mission)
    store = rc.mission_store(root, mission["id"])
    state = rc.default_state()
    state.update({"mission": {"id": mission["id"], "next": 0, "total": 1, "done": []},
                  "pending": {"nonce": "rc-1", "agent": "claude", "parent": None, "started_at": rc.iso(T0), "pid": None,
                              "pid_start": None, "fingerprint": "f", "attempt": 1, "task": 0}})
    store.save(state, T0)
    assert rc.main(["cancel", mission["id"], "--note", "n"]) == 3
    state["pending"] = None
    store.save(state, T0)
    assert rc.main(["cancel", mission["id"], "--note", "n"]) == 0
    assert rc.mission_status(store)[0] == "cancelled"


# ---------------------------------------------------------------------------
# Spec 203: roadmap continuation cycles


class Roadmap:
    """A control root whose missions are submitted for real and completed or cancelled on demand."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *refs: str | None) -> None:
        self.root, self.repo = tmp_path / "control", tmp_path / "repo"
        self.repo.mkdir()
        monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(self.root))
        monkeypatch.setattr(rc, "repo_root", lambda: self.repo)
        host_paths = rc.host_ops.Paths
        monkeypatch.setattr(rc.host_ops, "Paths", lambda _home: host_paths(tmp_path))
        monkeypatch.setattr(rc.devctx, "read_ledger", lambda env: [{"id": DIRECTIVE, "kind": "directive"}])
        monkeypatch.setattr(rc.devctx, "append_entry", lambda env, entry: None)
        monkeypatch.setattr(rc_roadmap, "roadmap_ci_fingerprint", lambda repo: "ci0")
        self.prs: list[int] = []
        monkeypatch.setattr(rc_roadmap, "roadmap_pr_ids", lambda repo: self.prs.copy())
        self.refs = list(refs)
        self.minute = 0

    def fingerprint(self) -> str | None:
        return self.refs.pop(0) if self.refs else "same"

    def step(self) -> str | None:
        self.minute += 1
        return rc.roadmap_step(self.root, self.repo, fingerprint=self.fingerprint,
                               submit=self.submit, now=lambda: T0 + timedelta(minutes=self.minute))

    def submit(self, authority: str, tasks: list[dict[str, Any]], mission_id: str) -> Any:
        return rc.submit_mission(self.root, self.repo, authority, tasks, mission_id=mission_id,
                                 now=T0 + timedelta(minutes=self.minute))

    def finish(self, mission_id: str, *, relay_status: str = "propose_done", cancelled: bool = False) -> None:
        session = f"20261018-0800{self.minute:02d}-cccccc"
        write_turn(self.repo / ".agent-relay" / "sessions" / session, SUCCESS, status=relay_status)
        state = rc.default_state()
        state["head_session"] = session
        state["mission"] = {"id": mission_id, "next": 1, "total": 1, "done": [],
                            **({"cancelled_at": rc.iso(T0)} if cancelled else {"completed_at": rc.iso(T0)})}
        rc.mission_store(self.root, mission_id).save(state, T0)


def test_roadmap_is_off_until_started_and_needs_a_recorded_directive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch)
    assert road.step() is None and not rc.missions_dir(road.root).exists()
    assert rc.main(["roadmap", "start", "--authority", "L20261020121757-26d5"]) == 2  # not a recorded directive
    assert rc.main(["roadmap", "stop", "--note", "x"]) == 2  # nothing to stop
    assert rc.main(["roadmap", "start", "--authority", DIRECTIVE]) == 0
    outcome = road.step()
    assert outcome and outcome.startswith("roadmap:submitted:")
    [(mission, _, problem)] = rc.load_missions(road.root)
    assert problem is None and mission["authority"] == DIRECTIVE and len(mission["tasks"]) == 1
    assert "cycle 1" in mission["tasks"][0]["text"] and "docs/PROCESS.md" in mission["tasks"][0]["text"]


def test_roadmap_keeps_one_cycle_queued_and_never_runs_beside_a_queued_mission(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1", "r2")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    assert road.step() == f"roadmap:waiting:{first}"  # its cycle has not finished: no second one
    road.finish(first)
    second = road.step().split(":")[2]
    assert second != first and rc.load_roadmap(road.root)["cycle"] == 2
    road.finish(second)
    assert road.step().startswith("roadmap:submitted:")
    events = [json.loads(line)["event"] for line in (rc.missions_dir(road.root) / "journal.jsonl").read_text().splitlines()]
    assert events.count("roadmap_cycle_submitted") == 3 and events[0] == "roadmap_started"


def test_roadmap_pauses_when_the_coordinator_reports_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first, relay_status="blocked")
    assert road.step() == "roadmap:paused:coordinator_blocked"
    assert road.step() == "roadmap:paused:coordinator_blocked" and len(rc.load_missions(road.root)) == 1
    assert rc.main(["roadmap", "start", "--authority", DIRECTIVE]) == 0  # the maintainer resumes it
    assert road.step().startswith("roadmap:submitted:")  # the blocked cycle is not re-judged


def test_roadmap_pauses_after_one_cycle_without_commit_pr_merge_or_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1", "r1", "r1", "r1")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    outcomes = []
    while (outcome := road.step()).startswith("roadmap:submitted:"):
        outcomes.append(outcome)
        road.finish(outcome.split(":")[2])
    # Baseline r0; cycle 1 moved the heads to r1 (progress); cycle 2 did no durable work.
    assert outcome == "roadmap:paused:no_progress" and len(outcomes) == 1 + rc.ROADMAP_NO_PROGRESS


def test_roadmap_no_progress_resumes_only_on_a_new_event(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r0", "r0", "r1")
    ci = {"value": "ci0"}
    monkeypatch.setattr(rc_roadmap, "roadmap_ci_fingerprint", lambda repo: ci["value"])
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first)
    assert road.step() == "roadmap:paused:no_progress"
    assert road.step() == "roadmap:paused:no_progress"
    ci["value"] = "ci1"
    assert road.step().startswith("roadmap:submitted:")


def test_roadmap_pr_creation_counts_as_progress_and_wakes_pause(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r0", "r0", "r0", "r0")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.prs.append(933)
    road.finish(first)
    second = road.step().split(":")[2]
    assert rc.load_roadmap(road.root)["no_progress"] == 0
    road.finish(second)
    assert road.step() == "roadmap:paused:no_progress"
    road.prs.append(934)
    assert road.step().startswith("roadmap:submitted:")


def test_roadmap_registered_job_counts_as_progress_and_job_result_wakes_it(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r0", "r0", "r0", "r0")
    jobs: dict[str, str] = {}
    monkeypatch.setattr(rc_roadmap, "roadmap_job_ids", lambda root: sorted(jobs))
    monkeypatch.setattr(rc_roadmap, "roadmap_job_states", lambda root: jobs.copy())
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    jobs["j-20261025T094500Z-123456"] = "running"
    road.finish(first)
    second = road.step().split(":")[2]
    assert rc.load_roadmap(road.root)["no_progress"] == 0
    road.finish(second)
    assert road.step() == "roadmap:paused:no_progress"
    jobs["j-20261025T094500Z-123456"] = "succeeded"
    assert road.step().startswith("roadmap:submitted:")


def test_roadmap_no_progress_waits_for_known_provider_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r0", "r0", "r0", "r0")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first)
    store = rc.mission_store(road.root, first)
    state = store.load()
    state["cooldowns"] = {"claude": {"until": rc.iso(T0 + timedelta(minutes=4))}}
    store.save(state, T0)
    assert road.step() == "roadmap:paused:no_progress"
    assert road.step() == "roadmap:paused:no_progress"
    assert road.step().startswith("roadmap:submitted:")


def test_roadmap_waits_while_remote_heads_are_unreadable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, None, "r0", "r1", None, "r2")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    assert road.step() == "roadmap:waiting:remote_unreadable" and not rc.missions_dir(road.root).joinpath("x").exists()
    first = road.step().split(":")[2]
    road.finish(first)
    second = road.step().split(":")[2]
    road.finish(second)
    assert road.step() == "roadmap:waiting:remote_unreadable"
    assert road.step().startswith("roadmap:submitted:") and rc.load_roadmap(road.root)["no_progress"] == 0


def test_roadmap_pauses_on_a_cancelled_cycle_and_on_maintainer_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first, cancelled=True)
    assert road.step() == "roadmap:paused:cycle_cancelled"
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    assert road.step().startswith("roadmap:submitted:")
    assert rc.main(["roadmap", "stop"]) == 2  # a note is required
    assert rc.main(["roadmap", "stop", "--note", "reviewing direction"]) == 0
    assert road.step() == "roadmap:paused:maintainer_stop"
    rc.roadmap_path(road.root).write_text("{")
    assert road.step() == "roadmap:corrupt" and rc.main(["roadmap", "start", "--authority", DIRECTIVE]) == 2


def test_roadmap_pause_notification_uses_the_fixed_template() -> None:
    assert rc.render("roadmap_paused", {"owner": "control-plane", "reason": "no_progress"})
    assert rc.render("roadmap_paused", {"owner": "control-plane", "reason": "anything else"}) is None


def test_roadmap_stop_is_never_overwritten_by_a_concurrent_owner_step(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    road.finish(road.step().split(":")[2])
    monkeypatch.setattr(rc, "ROADMAP_LOCK_WAIT", 0.0)
    stops: list[int] = []

    def slow_remote() -> str:  # the maintainer stops while the owner is reading the remote heads
        stops.append(rc.main(["roadmap", "stop", "--note", "stop now"]))
        return "r1"
    road.fingerprint = slow_remote  # type: ignore[method-assign]
    assert road.step().startswith("roadmap:submitted:") and stops == [3]  # refused while the step held the lock
    assert rc.main(["roadmap", "stop", "--note", "stop now"]) == 0
    assert road.step() == "roadmap:paused:maintainer_stop"
    lock = rc.roadmap_lock(road.root)
    assert lock is not None
    try:
        assert road.step() == "roadmap:waiting:busy"  # and a held lock never lets the owner write around a stop
    finally:
        lock.release()


def test_roadmap_cycle_identity_survives_a_crash_around_submission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    real = road.submit

    def crash_before_queueing(authority: str, tasks: list[dict[str, Any]], mission_id: str) -> Any:
        raise OSError("killed before the mission file was written")
    road.submit = crash_before_queueing  # type: ignore[method-assign]
    with pytest.raises(OSError):
        road.step()
    recorded = rc.load_roadmap(road.root)["last_mission"]
    assert not rc.load_missions(road.root)

    def crash_after_queueing(authority: str, tasks: list[dict[str, Any]], mission_id: str) -> Any:
        real(authority, tasks, mission_id)
        raise OSError("killed during the ledger note")
    road.submit = crash_after_queueing  # type: ignore[method-assign]
    with pytest.raises(OSError):
        road.step()  # the recorded cycle is queued under its own id, not a new one
    [(mission, mid, _)] = rc.load_missions(road.root)
    assert mid == recorded and "cycle 1" in mission["tasks"][0]["text"]
    road.submit = real  # type: ignore[method-assign]
    road.finish(mid, relay_status="blocked")
    assert road.step() == "roadmap:paused:coordinator_blocked"  # the crashed-around cycle is still judged
    assert len(rc.load_missions(road.root)) == 1


def test_atomic_write_survives_a_stale_temp_file_from_a_killed_write(tmp_path: Path) -> None:
    target = tmp_path / "missions" / "m-20261018T080000Z-aaaaaa.json"
    target.parent.mkdir()
    (target.parent / f".{target.name}.{os.getpid()}.tmp").write_text("{")  # what a killed write left behind
    rc.write_json_atomic(target, {"ok": True})
    assert json.loads(target.read_text()) == {"ok": True}


def test_resumed_roadmap_reads_the_remote_before_submitting(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1", None, "r2")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    road.finish(road.step().split(":")[2], relay_status="blocked")
    assert road.step() == "roadmap:paused:coordinator_blocked"  # blocked is judged before any remote read
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    assert road.refs == ["r1", None, "r2"]
    road.refs.pop(0)  # consume r1 so the next read fails
    assert road.step() == "roadmap:waiting:remote_unreadable"  # a cached baseline is not a fresh reading
    assert len(rc.load_missions(road.root)) == 1
    assert road.step().startswith("roadmap:submitted:")


# ---------------------------------------------------------------------------
# Spec 204: evidence-backed completion, legacy missions and checkpoints


def legacy_done(task: int, session: str) -> dict[str, Any]:
    """A completion recorded by the pre-204 owner on a successful provider return alone."""
    return {"task": task, "session": session, "agent": "codex", "at": rc.iso(T0)}


def test_204_legacy_counted_tasks_are_reopened_not_completed(tmp_path: Path) -> None:
    # The m-20261021T125949Z-2e0739 shape: 3/3 counted on provider returns, no completed_at, owner stopped.
    env = Env(tmp_path, [("claude", SUCCESS, "blocked")])
    root = tmp_path / "control"
    mission = mission_def("phase A", "phase B", "phase C", checks={0: None, 1: None, 2: None},
                          mid="m-20261018T070000Z-aaaaaa")
    _write_mission(root, mission)
    env.head(SUCCESS)
    store = rc.mission_store(root, mission["id"])
    state = rc.default_state()
    state.update({"phase": "stopped", "head_session": HEAD, "chain": [HEAD], "permissions_digest": "perm0",
                  "permissions_pinned": True, "last_attempt": {"nonce": "rc-x", "agent": "codex", "attempt": 3,
                                                               "fingerprint": "fp0", "task": 2},
                  "mission": {"id": mission["id"], "next": 3, "total": 3,
                              "done": [legacy_done(0, HEAD), legacy_done(1, HEAD), legacy_done(2, HEAD)]}})
    store.save(state, T0)
    assert rc.mission_status(store)[0] == "active"  # never read as complete
    factory = lambda s, m: rc.Supervisor(s, env.host, env.limits, sender=env.sender)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:held"
    after = store.load()
    rec = after["mission"]
    assert rec["next"] == 0 and rec["done"] == [] and [d["task"] for d in rec["reopened"]] == [0, 1, 2]
    assert "completed_at" not in rec and "mission_completed" not in journal_events(store)
    assert "mission_reopened" in journal_events(store) and "task_blocked" in journal_events(store)
    assert "phase A" in env.relay.launches[0]["task"]  # resumed at the first unverified task, on the same chain
    assert env.relay.launches[0]["parent"] == HEAD
    assert "no independent completion check" in env.relay.launches[0]["task"]


def test_204_completed_legacy_mission_is_not_reinterpreted_as_verified(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "control"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    mission = mission_def("old cycle", checks={0: None})
    _write_mission(root, mission)
    state = rc.default_state()
    state["mission"] = {"id": mission["id"], "next": 1, "total": 1, "done": [legacy_done(0, HEAD)],
                        "completed_at": rc.iso(T0)}
    rc.mission_store(root, mission["id"]).save(state, T0)
    assert rc.reopen_unverified(state) == []  # a finished record stays as it is (the audit judges it)
    assert rc.main(["missions"]) == 0
    [row] = json.loads(capsys.readouterr().out)["missions"]
    assert row["status"] == "complete" and row["verified"] is False and row["outcomes"] == ["legacy_unverified"]


def test_204_lying_provider_then_merged_evidence_completes_without_relaunch(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("claude", SUCCESS), ("claude", SUCCESS)])
    root = tmp_path / "control"
    mission = mission_def("merge it", "then this", checks={0: {"kind": "pr_merged", "pr": 7}})
    _write_mission(root, mission)
    calls: list[Any] = []
    # The provider claims the merge before it happened; the PR merges right after (e.g. once checks pass).
    env.host.task_check = lambda check: calls.append(check) or ("PR #7 is OPEN" if len(calls) == 1 else None)
    factory = lambda store, m: rc.Supervisor(store, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:idle"
    store = rc.mission_store(root, mission["id"])
    assert "task_check_failed" in journal_events(store)
    assert len(env.relay.launches) == 2 and "then this" in env.relay.launches[1]["task"]  # task 1 never relaunched
    done = store.load()["mission"]["done"]
    assert [(d["task"], d["outcome"]) for d in done] == [(0, "verified"), (1, "verified")]


def test_204_relay_status_routes_but_never_completes(tmp_path: Path) -> None:
    env = Env(tmp_path / "blocked", [("claude", SUCCESS, "blocked")])
    checks: list[Any] = []
    env.host.task_check = lambda check, seen=checks: seen.append(check)
    mission = mission_def("do it")
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "held" and sup.state["hold"]["reason"] == "task_blocked"
    assert checks == [] and sup.state["mission"]["next"] == 0
    # An unknown report is a checkpoint: the task is resumed, and completes only on a checked claim.
    env = Env(tmp_path / "unknown", [("claude", SUCCESS, "needs_review"), ("claude", SUCCESS)])
    checks.clear()
    env.host.task_check = lambda check, seen=checks: seen.append(check)
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "idle" and len(checks) == 1 and len(env.relay.launches) == 2
    assert "task_report_unverified" in journal_events(env.store)


def test_204_unreadable_remote_evidence_fails_closed(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)] * rc.MAX_TASK_CHECKPOINTS)

    def offline(check: dict[str, Any]) -> str | None:
        raise TimeoutError("gh timed out")
    env.host.task_check = offline
    mission = mission_def("merge it")
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    # Never completed on an unverifiable check; resumed a bounded number of times, then held.
    assert result == "held" and sup.state["hold"]["reason"] == "task_checkpoint_limit"
    assert sup.state["mission"]["next"] == 0
    assert "unverifiable" in [json.loads(x) for x in env.store.journal_path.read_text().splitlines()
                              if '"task_check_failed"' in x][0]["problem"]


def test_204_checkpoint_bound_survives_restarts(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS, "continue")])
    mission = mission_def("long task")
    start_mission(env, mission)
    state = env.store.load()
    state["mission"]["checkpoints"] = {"0": rc.MAX_TASK_CHECKPOINTS - 1}  # earlier owner runs checkpointed it
    env.store.save(state, T0)
    result, sup = run_mission(env, mission)
    assert result == "held" and sup.state["hold"]["reason"] == "task_checkpoint_limit"
    assert sup.state["mission"]["next"] == 0 and len(env.relay.launches) == 1


def test_204_contract_attaches_only_to_pending_unchecked_tasks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    root = tmp_path / "control"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    mission = mission_def("legacy", "checked", checks={0: None, 1: {"kind": "pr_merged", "pr": 2}})
    _write_mission(root, mission)
    spec = '{"kind": "spec_merged", "spec": "204"}'
    base = ["contract", "--mission", mission["id"], "--note", "spec 204 row is the deliverable"]
    assert rc.main([*base, "--task", "2", "--check", spec]) == 2  # immutable definition contract
    assert rc.main([*base, "--task", "1", "--check", '{"kind": "shell"}']) == 2
    assert rc.main([*base, "--task", "1", "--check", '{"kind": "coordinator_cycle"}']) == 2  # not a roadmap cycle
    assert rc.main([*base, "--task", "1", "--check", spec]) == 0
    store = rc.mission_store(root, mission["id"])
    assert store.load()["mission"]["contracts"] == {"0": {"kind": "spec_merged", "spec": "204"}}
    assert "contract_attached" in journal_events(store)
    seen: list[Any] = []
    env.host.task_check = lambda check: seen.append(check)
    factory = lambda s, m: rc.Supervisor(s, env.host, env.limits)  # noqa: E731
    env.relay.script = [("claude", SUCCESS), ("claude", SUCCESS)]
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:idle"
    assert seen == [{"kind": "spec_merged", "spec": "204"}, {"kind": "pr_merged", "pr": 2}]
    assert "spec 204 is `merged`" in env.relay.launches[0]["task"]
    assert rc.main([*base, "--task", "1", "--check", spec]) == 2  # complete now


def test_204_check_task_spec_merged_reads_the_remote_registry(tmp_path: Path) -> None:
    registry = ("| Spec | State | PRs |\n|---|---|---|\n"
                "| 203 | merged | [#854](https://x/854) | ROADMAP |\n"
                "| 204 | merged | [#865](https://x/865), [#870](https://x/870) | MISSION |\n"
                "| 205 | ready | [#871](https://x/871) | X |\n| 206 | merged | — | Y |\n")
    states = {"865": "MERGED", "870": "MERGED", "854": "MERGED"}

    def remote(args: list[str], **_: Any) -> tuple[int, str]:
        if args[:2] == ["gh", "api"]:
            assert "ref=master" in args[-1]
            return 0, registry
        return 0, states[args[3]] + "\n"
    check = lambda spec, run=remote: rc.check_task(tmp_path, {"kind": "spec_merged", "spec": spec}, run=run)  # noqa: E731
    assert check("204") is None
    states["870"] = "OPEN"
    assert check("204") == "PR #870 is OPEN"
    assert check("205") == "spec 205 is ready in STATUS.md"
    assert check("206") == "spec 206 links no PR in STATUS.md"
    assert check("299") == "spec 299 has 0 STATUS.md rows"
    assert check("204", lambda *a, **k: (1, "")) == "STATUS.md on GitHub master is unreadable"
    assert rc.check_task(tmp_path, {"kind": "coordinator_cycle"}, run=lambda *a, **k: (0, "abc\trefs/heads/master\n")) is None
    assert rc.check_task(tmp_path, {"kind": "coordinator_cycle"}, run=lambda *a, **k: (128, ""))
    assert rc.validate_check({"kind": "spec_merged", "spec": "100g"}) is None
    assert rc.validate_check({"kind": "spec_merged", "spec": "../x"})
    assert rc.validate_check({"kind": "coordinator_cycle", "pr": 1})


def test_273_check_task_spec_merged_accepts_in_review_with_merged_prs(tmp_path: Path) -> None:
    assert ("is `merged` in docs/specs/STATUS.md on GitHub master, or `in_review` there with every linked PR merged"
            in rc.describe_check({"kind": "spec_merged", "spec": "273"}))

    registry = ("| Spec | State | PRs |\n|---|---|---|\n"
                "| 271 | merged | [#901](https://x/901) | A |\n"
                "| 272 | in_review | [#902](https://x/902), [#903](https://x/903) | B |\n"
                "| 273 | in_review | [#904](https://x/904) | C |\n"
                "| 274 | in_review | — | D |\n"
                "| 275 | ready | — | E |\n")
    states = {"901": "MERGED", "902": "MERGED", "903": "MERGED", "904": "OPEN"}

    def remote(args: list[str], **_: Any) -> tuple[int, str]:
        if args[:2] == ["gh", "api"]:
            assert "ref=master" in args[-1]
            return 0, registry
        return 0, states[args[3]] + "\n"

    check = lambda spec, run=remote: rc.check_task(tmp_path, {"kind": "spec_merged", "spec": spec}, run=run)  # noqa: E731

    assert check("271") is None
    assert check("272") is None
    assert check("273") == "PR #904 is OPEN"
    assert check("274") == "spec 274 links no PR in STATUS.md"
    assert check("275") == "spec 275 is ready in STATUS.md"


def test_204_roadmap_cycle_settles_on_blocked_as_unverified_cycle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    cycle = road.step().split(":")[2]
    [(mission, _, _)] = rc.load_missions(road.root)
    assert mission["tasks"][0]["check"] == {"kind": "coordinator_cycle"}
    env = Env(tmp_path / "exec", [("claude", SUCCESS, "blocked")])
    env.relay.repo = road.repo
    env.relay.sessions_dir().mkdir(parents=True, exist_ok=True)
    seen: list[Any] = []
    env.host.task_check = lambda check: seen.append(check)
    factory = lambda s, m: rc.Supervisor(s, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(road.root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{cycle}:idle"
    done = rc.mission_store(road.root, cycle).load()["mission"]["done"]
    assert seen == [{"kind": "coordinator_cycle"}] and [(d["outcome"], d["status"]) for d in done] == [("cycle_settled", "blocked")]
    assert road.step() == "roadmap:paused:coordinator_blocked"


def test_204_submit_refuses_coordinator_cycle_contracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch)
    spec = tmp_path / "m.json"
    spec.write_text(json.dumps({"authority": DIRECTIVE, "tasks": [{"text": "x", "check": {"kind": "coordinator_cycle"}}]}))
    assert rc.main(["submit", "--mission-file", str(spec)]) == 2
    spec.write_text(json.dumps({"authority": DIRECTIVE, "tasks": [{"text": "x", "check": {"kind": "spec_merged", "spec": "204"}}]}))
    assert rc.main(["submit", "--mission-file", str(spec)]) == 0
    assert len(rc.load_missions(road.root)) == 1


def test_204_legacy_completion_is_reopened_after_a_pending_final_task_settles(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS, "blocked")])
    root = tmp_path / "control"
    mission = mission_def("first", "second", checks={0: None}, mid="m-20261018T070000Z-aaaaaa")
    _write_mission(root, mission)
    nonce = "rc-20261018T080000Z-0badf00d"
    store = rc.mission_store(root, mission["id"])
    state = rc.default_state()
    state.update({"phase": "stopped", "head_session": HEAD, "chain": [HEAD], "permissions_digest": "perm0",
                  "permissions_pinned": True,
                  "mission": {"id": mission["id"], "next": 1, "total": 2, "done": [legacy_done(0, HEAD)]},
                  "pending": {"nonce": nonce, "agent": "claude", "parent": HEAD, "started_at": rc.iso(T0), "pid": None,
                              "pid_start": None, "fingerprint": "fp0", "attempt": 1, "task": 1}})
    store.save(state, T0)
    store.journal({"event": "launch", "nonce": nonce})
    write_turn(env.relay.sessions_dir() / "20261018-080100-cccccc", SUCCESS,
               prompt=relay_prompt(f"[relay-continuity attempt {nonce}]"))
    factory = lambda s, m: rc.Supervisor(s, env.host, env.limits)  # noqa: E731
    assert rc.serve_step(root, factory, conflicts=lambda: [], now=env.clock.now) == f"ran:{mission['id']}:held"
    rec = store.load()["mission"]
    assert "completed_at" not in rec and rec["next"] == 0 and "mission_completed" not in journal_events(store)
    assert "mission_reopened" in journal_events(store) and "first" in env.relay.launches[0]["task"]


@pytest.mark.parametrize("check,valid", [
    ({"kind": "host_receipt", "op": "service.status"}, True),
    ({"kind": "host_receipt", "op": "service.status", "sha": "a" * 40}, True),
    ({"kind": "host_receipt", "op": "shell"}, False),
    ({"kind": "host_receipt"}, False),
    ({"kind": "host_receipt", "op": "service.status", "sha": None}, False),
    ({"kind": "host_receipt", "op": "service.status", "sha": "bad"}, False),
    ({"kind": "host_receipt", "op": "service.status", "extra": 1}, False),
])
def test_host_receipt_contract_validation(check, valid):
    assert (rc.validate_check(check) is None) == valid


def test_host_receipt_evaluation(tmp_path, monkeypatch):
    calls = []

    def find(paths, op, sha):
        calls.append((paths.home, op, sha))
        return None

    monkeypatch.setattr(rc.host_ops, "find_ok_receipt", find)
    check = {"kind": "host_receipt", "op": "service.status", "sha": "a" * 40}
    assert rc.check_task(tmp_path, check)
    assert calls == [(Path.home(), "service.status", "a" * 40)]
    monkeypatch.setattr(rc.host_ops, "find_ok_receipt", lambda *a: {"outcome": "ok"})
    assert rc.check_task(tmp_path, check) is None


def test_roadmap_hostops_waits_for_all_verified_receipts(tmp_path, monkeypatch):
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first, relay_status="blocked")
    state = rc.mission_store(road.root, first).load()
    turn = rc.last_turn_dir(road.repo / ".agent-relay/sessions" / state["head_session"])
    ids = ["a" * 32, "b" * 32]
    (turn / "last-message.txt").write_text("\n".join(f"HOSTOPS-WAIT: {i}" for i in ids) + "\nRELAY_STATUS blocked")
    assert road.step() == "roadmap:paused:coordinator_blocked"
    assert rc.load_roadmap(road.root)["hostops_wait"] == ids
    available = {}
    monkeypatch.setattr(rc.host_ops, "load_receipt", lambda paths, rid: (available.get(rid), ""))
    assert road.step() == "roadmap:paused:coordinator_blocked"
    available[ids[0]] = {"outcome": "refused"}
    assert road.step() == "roadmap:paused:coordinator_blocked"
    available[ids[1]] = {"outcome": "failed"}
    assert road.step().startswith("roadmap:submitted:")
    assert not rc.load_roadmap(road.root).get("hostops_wait")
    assert rc.load_roadmap(road.root)["cycle"] == 2


# ---------------------------------------------------------------------------
# Process ownership, migration of the earlier controller's state, and the 2026-10-22 incident


REAPER_PROBE = r'''
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import relay_continuity as rc
assert rc.become_subreaper()
# A turn in its own session that leaves detached work behind in every common way, then exits.
subprocess.run(["sh", "-c", "setsid sleep 301 & nohup sleep 302 >/dev/null 2>&1 & (setsid sh -c 'sleep 303' &) ; "
                "python3 -c 'import os,time\nif os.fork()==0:\n os.setsid()\n if os.fork()==0:\n  time.sleep(304)\n "
                "os._exit(0)\nos._exit(0)'; sleep 0.3"], start_new_session=True, check=True)
time.sleep(0.5)
left = rc.descendants(os.getpid())
print(len(left), ",".join(rc.reap_descendants(grace=2.0)), len(rc.descendants(os.getpid())))
'''


@pytest.mark.skipif(not Path("/proc/self/task").exists(), reason="Linux process table")
def test_subreaper_owns_and_stops_everything_a_turn_detached(tmp_path: Path) -> None:
    out = subprocess.run([sys.executable, "-c", REAPER_PROBE, str(SCRIPT.parent)], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    found, names, after = out.stdout.split()
    assert int(found) >= 4 and after == "0"  # setsid, nohup, setsid sh and a double fork were all owned
    assert {"sleep", "python3"} <= set(names.split(","))


def test_reaper_escalates_to_sigkill_and_never_reports_arguments(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "100" / "task" / "100").mkdir(parents=True)
    (proc / "100" / "task" / "100" / "children").write_text("200")
    (proc / "200" / "task" / "200").mkdir(parents=True)
    (proc / "200" / "task" / "200" / "children").write_text("")
    (proc / "200" / "stat").write_text("200 (stubborn) S 100")
    (proc / "200" / "comm").write_text("stubborn --token=x\n")
    sent: list[int] = []
    clock = {"t": 0.0}

    def kill(pid: int, sig: int) -> None:
        sent.append(sig)
        if sig == signal.SIGKILL:
            (proc / "200" / "stat").write_text("200 (stubborn) Z 100")

    def sleep(seconds: float) -> None:
        clock["t"] += seconds
    names = rc.reap_descendants(1.0, pid=100, proc_root=proc, kill=kill, sleep=sleep, clock=lambda: clock["t"])
    assert sent[0] == signal.SIGTERM and sent[-1] == signal.SIGKILL and len(sent) <= 12
    assert names == ["stubborn_--token_x"]  # the name is sanitized; no argv is ever read
    assert rc.descendants(100, proc) == set()


def test_cli_run_refuses_without_process_ownership(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path))
    monkeypatch.setattr(rc_missions, "become_subreaper", lambda: False)
    monkeypatch.setattr(rc_missions, "live_conflicts", lambda repo, own: [])
    assert rc.main(["run", "--session", HEAD, "--no-notify"]) == 2


def _held_state(env: Env, reason: str, turn: str = f"{HEAD}/turn-001", **extra: Any) -> None:
    state = rc.default_state()
    state.update({"phase": "held", "head_session": HEAD, "chain": [HEAD], "agent": "claude",
                  "permissions_digest": "perm0", "permissions_pinned": True,
                  "hold": {"reason": reason, "at": rc.iso(T0), "attempt": None, "turn": turn}, **extra})
    env.store.save(state, T0)


@pytest.mark.parametrize("reason", ["live_work", "reconcile_no_sandbox", "reconcile_failed", "auth_failure",
                                    "effects_uncertain", "circuit_attempts"])
def test_holds_the_current_policy_would_not_raise_are_decided_again(tmp_path: Path, reason: str) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head([tool_use("x", "Bash", command="python3 scripts/capture.py"), *QUOTA])
    _held_state(env, reason)
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert "hold_redecided" in journal_events(env.store)


def test_redecided_hold_on_a_moved_chain_or_another_session_is_kept(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(QUOTA)
    _held_state(env, "live_work", turn=f"{HEAD}/turn-000")  # the chain moved past the held turn
    result, sup = env.run()
    assert result == "held" and sup.state["hold"]["reason"] == "live_work" and sup.state["hold"]["resumable"] is False
    assert env.run()[0] == "held" and env.relay.launches == []
    env2 = Env(tmp_path / "other")
    env2.head(QUOTA)
    _held_state(env2, "live_work")
    assert env2.run(sid="20261018-090000-cccccc")[0] == "held" and env2.relay.launches == []


@pytest.mark.parametrize("reason", ["permissions_changed", "output_missing", "attempt_unresolved", "task_blocked",
                                    "no_provider_available"])
def test_holds_that_still_need_review_are_never_decided_again(tmp_path: Path, reason: str) -> None:
    env = Env(tmp_path)
    env.head(QUOTA)
    _held_state(env, reason)
    assert env.run()[0] == "held" and env.relay.launches == []


def test_a_pending_diagnosis_of_the_earlier_controller_is_abandoned_not_a_lost_attempt(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.head([tool_use("x", "Bash", command="./deploy.sh"), *QUOTA])
    diag = {"nonce": "rc-20261018T075900Z-0d0d0d0d", "agent": "codex", "parent": HEAD, "started_at": rc.iso(T0),
            "pid": None, "pid_start": None, "fingerprint": "fp0", "attempt": 1, "ops": ["x"]}
    state = rc.default_state()
    state.update({"phase": "waiting", "head_session": HEAD, "chain": [HEAD], "agent": "claude",
                  "permissions_digest": "perm0", "permissions_pinned": True,
                  "reconcile": {"turn": f"{HEAD}/turn-001", "since": rc.iso(T0), "attempts": 1, "verdicts": {},
                                "diag": diag}})
    env.store.save(state, T0)
    env.store.journal({"event": "launch", "purpose": "diagnostic", "nonce": diag["nonce"]})
    result, sup = env.run()
    assert result == "idle" and "reconcile" not in sup.state
    abandoned = [r for r in journal(env) if r.get("outcome") == "abandoned"]
    assert abandoned and abandoned[0]["nonce"] == diag["nonce"]


def test_incident_20261022_three_interrupted_local_commands_continue_on_recovered_claude(tmp_path: Path) -> None:
    # The preserved m-20261022T181241Z-3c9f97 shape: Codex ran out of quota while uvicorn, `npm run preview` and
    # a capture script were running; the earlier controller waited for Codex to diagnose them although Claude's
    # cooldown had ended. Now the processes are gone and Claude, available, continues the task at once.
    now = T0
    env = Env(tmp_path, [("claude", SUCCESS)])
    started = [{"type": "item.started", "item": {"id": f"i{k}", "type": "command_execution", "command": cmd}}
               for k, cmd in enumerate(["/bin/bash -lc '.venv/bin/python -m uvicorn app.main:app --port 8199'",
                                        "/bin/bash -lc 'npm run preview -- --port 4199'",
                                        "/bin/bash -lc 'python3 /tmp/capture_audit.py'"])]
    env.head([{"type": "thread.started"}, *started,
              {"type": "error", "message": "You've hit your usage limit. try again at 10:34 PM."},
              {"type": "turn.failed", "error": {"message": "You've hit your usage limit. try again at 10:34 PM."}}],
             agent="codex")
    mission = mission_def("Continue developing JarvisOS according to the roadmap",
                          checks={0: {"kind": "coordinator_cycle"}})
    state = rc.default_state()
    state.update({
        "phase": "waiting", "head_session": HEAD, "chain": [HEAD], "agent": "codex", "last_outcome": "quota",
        "permissions_digest": "perm0", "permissions_pinned": True,
        "counters": {"consecutive_failures": 1, "crash_retries": 0, "transient_streak": 0},
        "cooldowns": {"claude": {"reason": "quota", "since": rc.iso(now - timedelta(hours=2)), "source": "limits",
                                 "until": rc.iso(now - timedelta(minutes=10))},
                      "codex": {"reason": "quota", "since": rc.iso(now), "source": "limits",
                                "until": rc.iso(now + timedelta(hours=2))}},
        "last_attempt": {"agent": "codex", "attempt": 2, "fingerprint": "fp0", "nonce": "rc-x", "task": 0},
        "mission": {"id": mission["id"], "next": 0, "total": 1, "done": [], "checkpoints": {"0": 1}},
        "reconcile": {"attempts": 0, "diag": None, "since": rc.iso(now), "turn": f"{HEAD}/turn-001", "verdicts": {},
                      "waiting_since": rc.iso(now), "wake_at": rc.iso(now + timedelta(hours=2))}})
    env.store.save(state, now)
    result, sup = run_mission(env, mission, HEAD)
    assert result == "idle" and sup.state["hold"] is None
    assert [(launch["agent"], launch["at"]) for launch in env.relay.launches] == [("claude", now)]
    task = env.relay.launches[0]["task"]
    assert task.count(": INTERRUPTED") == 3 and rc.MISSION_HEADER in task
    # That turn ran under the stopped owner, not this one: the successor is told to check for survivors.
    assert rc.PROCESSES_UNKNOWN in task and rc.PROCESSES_STOPPED not in task
    assert sup.state["mission"]["completed_at"] and "reconcile" not in sup.state


def test_a_successful_turn_with_an_interrupted_background_push_parks_and_continues(tmp_path: Path) -> None:
    push = tool_use("p", "Bash", command="nohup git push origin HEAD >/dev/null 2>&1 &")
    env = Env(tmp_path)
    mission = mission_def("first", "second")
    start_mission(env, mission)
    env.relay.script = [("claude", [push, tool_result("p"), *SUCCESS]), ("claude", SUCCESS)]
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["hold"] is None
    assert len(env.relay.launches) == 2
    assert rc.PARKED_TEXT in env.relay.launches[1]["task"]
    assert sum(1 for kind, text in env.ledger if kind == "finding" and "parked interrupted" in text) == 1
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())


def test_an_interrupted_background_push_on_the_last_task_parks_instead_of_holding(tmp_path: Path) -> None:
    push = tool_use("p", "Bash", command="nohup git push origin HEAD >/dev/null 2>&1 &")
    env = Env(tmp_path, [("claude", [push, tool_result("p"), *SUCCESS])])
    mission = mission_def("only task")
    start_mission(env, mission)
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["hold"] is None
    assert sum(1 for kind, text in env.ledger if kind == "finding" and "parked interrupted" in text) == 1
    assert any("ha messo da parte un'operazione non verificabile" in e for e in env.events())


def test_the_next_task_is_told_which_processes_were_stopped(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS), ("claude", SUCCESS)])
    env.host.reap = lambda: ["node"] if len(env.relay.launches) == 1 else []
    mission = mission_def("first", "second")
    start_mission(env, mission)
    assert run_mission(env, mission)[0] == "idle"
    assert "stopped processes the previous turn left running (node)" in env.relay.launches[1]["task"]


def test_relay_run_ends_when_relay_exits_even_if_a_detached_process_keeps_its_output(tmp_path: Path) -> None:
    fake = tmp_path / "agent-relay"
    fake.write_text(f"#!/bin/sh\n(sleep 30 & echo $! > {tmp_path}/pid)\n"
                    "echo '{\"session_id\": \"20261018-080000-abcdef\"}'\necho note >&2\n")
    fake.chmod(0o755)
    adapter = rc.RelayAdapter(tmp_path, binary=str(fake))
    started = time.monotonic()
    proc = adapter.start("claude", None, "t", 1)
    result = adapter.finish(proc)
    assert time.monotonic() - started < 10  # not held until the detached `sleep 30` closes the inherited output
    assert result.session_id == "20261018-080000-abcdef" and "note" in result.diagnostics
    os.kill(int((tmp_path / "pid").read_text()), signal.SIGKILL)  # this test's own leftover


def test_reaper_reports_a_process_that_survives(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    for pid, children in ((100, "200"), (200, "")):
        (proc / str(pid) / "task" / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "task" / str(pid) / "children").write_text(children)
    (proc / "200" / "stat").write_text("200 (stuck) D 100")
    (proc / "200" / "comm").write_text("stuck\n")
    clock = {"t": 0.0}

    def sleep(seconds: float) -> None:
        clock["t"] += seconds
    with pytest.raises(RuntimeError, match="survived"):
        rc.reap_descendants(1.0, pid=100, proc_root=proc, kill=lambda pid, sig: None, sleep=sleep,
                            clock=lambda: clock["t"])


def test_nothing_launches_while_a_process_of_the_turn_survives(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", [IN_FLIGHT["server"], tool_result("x"), *QUOTA]), ("codex", CODEX_SUCCESS)])
    outcomes = iter([RuntimeError("1 process(es) survived SIGKILL")] * 3 + [["python3"]] + [[]] * 5)

    def reap() -> list[str]:
        item = next(outcomes)
        if isinstance(item, Exception):
            raise item
        return item
    env.host.reap = reap
    env.head(CRASH)
    result, sup = env.run()
    assert result == "idle" and [launch["agent"] for launch in env.relay.launches] == ["claude", "codex"]
    # Codex started only after the cleanup succeeded, three 30 s retries later.
    assert env.relay.launches[1]["at"] - env.relay.launches[0]["at"] >= timedelta(seconds=90)
    assert "stopped by the supervisor: python3" in env.relay.launches[1]["task"]


def test_a_stop_while_a_process_survives_keeps_the_attempt_pending(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", [IN_FLIGHT["server"], tool_result("x"), *QUOTA])])

    def reap() -> list[str]:
        env.store.stop_path.write_text("x")
        raise RuntimeError("1 process(es) survived SIGKILL")
    env.host.reap = reap
    env.head(CRASH)
    result, sup = env.run()
    assert result == "stopped" and sup.state["pending"] is not None  # adopted on restart, never relaunched
    assert len(env.relay.launches) == 1


# ---------------------------------------------------------------------------
# Spec 218: durable registered jobs, JOB-WAIT, and Codex transport exhaustion as transient

jobs = rc.relay_jobs

CODEX_ROUTING = ([{"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"}]
                 + [{"type": "error", "message": f"Reconnecting... {i}/5 (workspace routing discovery failed)"}
                    for i in range(1, 6)]
                 + [{"type": "error", "message": "workspace routing discovery failed"},
                    {"type": "turn.failed", "error": {"message": "workspace routing discovery failed"}}])


def test_codex_workspace_routing_failure_is_transient_not_unknown(tmp_path: Path) -> None:
    # The 2026-10-24 05:42-06:03Z outage: eight such turns were `unknown` and opened circuit_failures.
    turn = write_turn(tmp_path / "s", CODEX_ROUTING, agent="codex", status="")
    assert rc.classify_turn(turn).outcome == "transient"
    assert rc.classify_text("Codex couldn’t reach the service. Check your connection", None) == "transient"
    assert rc.classify_text("Reconnecting... 3/5 (stream closed)", None) == "transient"


def test_reaper_spares_registered_job_trees(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    tree = {100: [200, 300], 200: [210], 210: [], 300: [310], 310: []}
    for pid, children in tree.items():
        (proc / str(pid) / "task" / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "task" / str(pid) / "children").write_text(" ".join(map(str, children)))
        (proc / str(pid) / "stat").write_text(f"{pid} (p{pid}) S 1")
        (proc / str(pid) / "comm").write_text(f"p{pid}\n")
    killed: list[int] = []

    def kill(pid: int, sig: int) -> None:
        killed.append(pid)
        (proc / str(pid) / "stat").write_text(f"{pid} (p{pid}) Z 1")
    names = rc.reap_descendants(1.0, pid=100, proc_root=proc, kill=kill, sleep=lambda s: None,
                                clock=lambda: 0.0, keep=lambda: {300, 999})
    assert sorted(set(killed)) == [200, 210] and names == ["p200", "p210"]
    assert rc.descendants(100, proc) == {300, 310}  # the job wrapper and its solver keep running


def job_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "control"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(jobs, "allowed_roots", lambda: (tmp_path,))
    monkeypatch.setattr(jobs, "ledger", lambda *a: None)
    return root


def test_job_start_refuses_unbounded_or_unattributed_requests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_env(tmp_path, monkeypatch)
    ok = {"label": "run", "authority": "spec 216", "cwd": tmp_path, "wall_hours": 1.0, "spawn": lambda c: None,
          "wait": 0.0}
    for bad in ({"label": "bad;label$"}, {"authority": " "}, {"wall_hours": 0.0}, {"wall_hours": 25.0},
                {"cwd": Path("/")}, {"inputs": [tmp_path / "missing"]}):
        with pytest.raises(ValueError):
            jobs.start(["true"], **{**ok, **bad})
    with pytest.raises(ValueError):
        jobs.start([], **ok)
    (tmp_path / "mesh.msh").write_text("mesh")
    job = jobs.start(["true"], **{**ok, "inputs": [Path("mesh.msh")], "spec": "216"})
    assert job["status"] == "starting" and job["inputs"][str(tmp_path / "mesh.msh")].startswith("sha256:")
    assert job["deadline"] > job["created_at"] and job["authority"] == "spec 216"


def test_job_limit_counts_only_live_jobs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = job_env(tmp_path, monkeypatch)
    for i in range(jobs.MAX_RUNNING):
        jobs.write_json_atomic(root / "jobs" / f"j-20261025T0000{i:02d}Z-aaaaaa.json",
                               {"schema": jobs.SCHEMA, "id": f"j-20261025T0000{i:02d}Z-aaaaaa", "status": "running",
                                "pid": os.getpid(), "pid_start": jobs.pid_start(os.getpid())})
    # This test process is not a job wrapper, so every record above reads as lost and none blocks a new job.
    assert {jobs.effective_status(j) for j in jobs.all_jobs()} == {"lost"}
    assert jobs.start(["true"], label="x", authority="spec 216", cwd=tmp_path, wall_hours=1, spawn=lambda c: None,
                      wait=0)["status"] == "starting"
    monkeypatch.setattr(jobs, "is_wrapper", lambda job, proc_root=Path("/proc"): True)
    with pytest.raises(ValueError, match="already running"):
        jobs.start(["true"], label="x", authority="spec 216", cwd=tmp_path, wall_hours=1, spawn=lambda c: None, wait=0)


def wait_status(job_id: str, want: str, timeout: float = 20.0) -> dict[str, Any]:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        job = jobs.load(job_id)
        if job and jobs.effective_status(job) == want:
            return job
        time.sleep(0.1)
    raise AssertionError(f"{job_id} never reached {want}: {jobs.load(job_id)}")


@pytest.mark.skipif(not Path("/proc/self/task").exists(), reason="Linux process table")
def test_job_lifecycle_success_timeout_cancel_and_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_env(tmp_path, monkeypatch)
    common = {"authority": "spec 218 test", "cwd": tmp_path, "spec": "218",
              "retry_reason": "independent lifecycle regression case"}
    done = jobs.start(["sh", "-c", "echo solved; exit 3"], label="exit", wall_hours=1, **common)
    finished = wait_status(done["id"], "failed")
    assert finished["exit_code"] == 3 and "solved" in Path(finished["log"]).read_text()
    slow = jobs.start(["sleep", "300"], label="timeout", wall_hours=1.5 / 3600, **common)
    assert slow["status"] == "running" and slow["pid"] in jobs.live_roots()
    wait_status(slow["id"], "timeout")
    held = jobs.start(["sleep", "300"], label="cancel", wall_hours=1, **common)
    assert jobs.cancel(held["id"]) == "cancelling"
    assert wait_status(held["id"], "cancelled")["exit_code"] == -signal.SIGTERM
    assert jobs.cancel(held["id"]) == "cancelled"
    gone = jobs.start(["sleep", "300"], label="lost", wall_hours=1, **common)
    assert gone["pid"] in jobs.live_roots()
    end = time.monotonic() + 10
    while not (solver := rc.descendants(gone["pid"])) and time.monotonic() < end:
        time.sleep(0.05)
    os.kill(gone["pid"], signal.SIGKILL)  # what an owner restart does to the job's namespace
    wait_status(gone["id"], "orphaned")
    assert gone["pid"] not in jobs.live_roots()
    assert solver & jobs.live_roots()  # preserve verified live command until reconciliation
    for pid in solver:
        os.kill(pid, signal.SIGKILL)
    wait_status(gone["id"], "lost")


@pytest.mark.parametrize("terminal", ["succeeded", "failed", "lost", "timeout"])
def test_roadmap_job_wait_resumes_when_the_first_job_finishes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                        terminal: str) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first, relay_status="blocked")
    state = rc.mission_store(road.root, first).load()
    turn = rc.last_turn_dir(road.repo / ".agent-relay/sessions" / state["head_session"])
    ids = ["j-20261025T080000Z-aaaaaa", "j-20261025T080001Z-bbbbbb"]
    (turn / "last-message.txt").write_text("\n".join(f"JOB-WAIT: {i}" for i in ids) + "\nRELAY_STATUS blocked")
    assert road.step() == "roadmap:paused:coordinator_blocked"
    assert rc.load_roadmap(road.root)["job_wait"] == ids
    assert road.step() == "roadmap:paused:coordinator_blocked"  # unknown ids never resume by themselves

    def record(job_id: str, status: str) -> None:
        jobs.write_json_atomic(road.root / "jobs" / f"{job_id}.json",
                               {"schema": jobs.SCHEMA, "id": job_id, "status": status, "pid": None, "pid_start": None})
    record(ids[0], "running")
    record(ids[1], "running")
    monkeypatch.setattr(jobs, "is_wrapper", lambda job, proc_root=Path("/proc"): True)
    assert road.step() == "roadmap:paused:coordinator_blocked"
    record(ids[1], terminal)
    assert road.step().startswith("roadmap:submitted:")
    assert not rc.load_roadmap(road.root).get("job_wait")


JOB_PROBE = r'''
import os, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import relay_continuity as rc
jobs = rc.relay_jobs
assert rc.become_subreaper()
cwd = sys.argv[2]
turn = ("import sys; sys.path.insert(0, %r); import relay_jobs as j; from pathlib import Path; "
        "j.allowed_roots = lambda: (Path(%r),); j.ledger = lambda *a: None; "
        "print(j.start(['sh', '-c', 'sleep 400; echo never'], label='cfd', authority='spec 218 probe', "
        "cwd=Path(%r), wall_hours=1)['id'])") % (sys.argv[1], cwd, cwd)
# Turn 1 registers a job and leaves a stray server behind; then two handoffs each reap what their turn left.
out = subprocess.run(["sh", "-c", f"setsid sleep 401 >/dev/null 2>&1 & {sys.executable} -c \"{turn}\""], start_new_session=True,
                     check=True, capture_output=True, text=True).stdout.split()[-1]
time.sleep(0.5)
stray1 = rc.reap_descendants(grace=2.0, keep=jobs.live_roots)
subprocess.run(["sh", "-c", "setsid sleep 402 &"], start_new_session=True, check=True)
time.sleep(0.3)
stray2 = rc.reap_descendants(grace=2.0, keep=jobs.live_roots)
alive = jobs.effective_status(jobs.load(out))
jobs.cancel(out)
end = time.time() + 20
while jobs.effective_status(jobs.load(out)) == "running" and time.time() < end:
    time.sleep(0.1)
time.sleep(0.3)
rc._reap_zombies()
print(alive, jobs.effective_status(jobs.load(out)), ",".join(stray1), ",".join(stray2),
      len(rc.descendants(os.getpid())))
'''


@pytest.mark.skipif(not Path("/proc/self/task").exists(), reason="Linux process table")
def test_registered_job_survives_two_turn_handoffs_while_strays_are_reaped(tmp_path: Path) -> None:
    env = {**os.environ, "RELAY_CONTINUITY_DIR": str(tmp_path / "control")}
    out = subprocess.run([sys.executable, "-c", JOB_PROBE, str(SCRIPT.parent), str(tmp_path)], capture_output=True,
                         text=True, timeout=90, env=env)
    assert out.returncode == 0, out.stderr
    alive, final, stray1, stray2, left = out.stdout.split()
    assert (alive, final, left) == ("running", "cancelled", "0")
    assert stray1 == "sleep" and stray2 == "sleep"  # the strays went; the job tree was never named


def test_concurrent_starts_never_exceed_the_job_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    job_env(tmp_path, monkeypatch)
    results: list[str] = []

    def one(index: int, **resources: Any) -> None:
        try:
            jobs.start(["true", str(index)], label="race", authority="spec 218", cwd=tmp_path,
                       wall_hours=1, spawn=lambda c: time.sleep(0.05), wait=0, **resources)
            results.append("ok")
        except ValueError:
            results.append("refused")

    def race(**resources: Any) -> int:
        results.clear()
        threads = [threading.Thread(target=one, args=(i,), kwargs=resources) for i in range(3 * jobs.MAX_RUNNING)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return results.count("ok")
    # CPU-only one-core jobs: the job count is the binding limit; unlaunched `starting` records hold their slots.
    assert race(job_type="compute", cores=1, gpus=0) == jobs.MAX_RUNNING
    for path in jobs.jobs_dir().glob("*.json"):
        path.unlink()
    # An unqualified legacy start reserves the whole host, so exactly one wins the race.
    assert race() == 1


@pytest.mark.skipif(not Path("/proc/self/task").exists(), reason="Linux process table")
def test_job_end_stops_everything_the_command_left_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job_env(tmp_path, monkeypatch)
    marker = tmp_path / "bg.pid"
    job = jobs.start(["sh", "-c", f"setsid sh -c 'echo $$ > {marker}; exec sleep 300' >/dev/null 2>&1 & sleep 0.5"],
                     label="leaky", authority="spec 218 test", cwd=tmp_path, wall_hours=1)
    done = wait_status(job["id"], "succeeded")
    assert done["leftovers_stopped"] >= 1 and "survivors" not in done
    background = int(marker.read_text())
    assert not rc._running(background, Path("/proc"))  # stopped (at most a zombie awaiting its new parent)


STOP_TREE_PROBE = r'''
import os, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import relay_jobs as j
assert j.become_subreaper()
# The command exits on SIGTERM; a detached grandchild ignores SIGTERM and must still be stopped.
child = subprocess.Popen(["sh", "-c", "setsid sh -c 'trap \"\" TERM; while :; do sleep 1; done' & exec sleep 300"])
time.sleep(0.5)
before = len(j._descendants(os.getpid()))
t0 = time.monotonic()
others = j._stop_tree(child, 1.0)
print(before, others, len(j._descendants(os.getpid())), child.returncode, round(time.monotonic() - t0))
'''


@pytest.mark.skipif(not Path("/proc/self/task").exists(), reason="Linux process table")
def test_stop_tree_escalates_for_descendants_that_ignore_sigterm(tmp_path: Path) -> None:
    out = subprocess.run([sys.executable, "-c", STOP_TREE_PROBE, str(SCRIPT.parent)], capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    before, others, after, code, seconds = out.stdout.split()
    assert int(before) >= 2 and int(others) >= 1 and after == "0"
    assert code == str(-signal.SIGTERM) and int(seconds) <= 5


def test_wrapper_publishes_no_terminal_status_while_a_descendant_survives(tmp_path: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    # Peer review P1: a worker stuck in uninterruptible I/O outlives SIGKILL for a while. The job must stay
    # `running` (holding its slot and any JOB-WAIT) until it is really gone.
    root = job_env(tmp_path, monkeypatch)
    job = jobs.start(["true"], label="stuck", authority="spec 218", cwd=tmp_path, wall_hours=1, spawn=lambda c: None,
                     wait=0)

    class Child:
        pid, returncode = 4242, 0

        def poll(self) -> int:
            return 0

        def wait(self) -> int:
            return 0
    survive = {"rounds": 0}
    writes: list[tuple[str, int]] = []

    def descendants(pid: int, proc_root: Path = Path("/proc")) -> set[int]:
        return {4243} if survive["rounds"] < 400 else set()  # beyond the bounded SIGTERM/SIGKILL rounds

    def sleep(seconds: float) -> None:
        survive["rounds"] += 1
    real_write = jobs.write_json_atomic
    monkeypatch.setattr(jobs, "write_json_atomic", lambda p, d: (writes.append((d["status"], survive["rounds"])),
                                                                 real_write(p, d)))
    monkeypatch.setattr(jobs, "become_subreaper", lambda: True)
    monkeypatch.setattr(jobs, "_descendants", descendants)
    monkeypatch.setattr(jobs.subprocess, "Popen", lambda *a, **k: Child())
    monkeypatch.setattr(jobs.os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(jobs.time, "sleep", sleep)
    monkeypatch.setattr(jobs.signal, "signal", lambda *a: None)
    assert jobs.run_wrapper(job["id"], root, grace=0.0) == 0
    assert writes[-1] == ("succeeded", 400)  # written only after the last descendant had gone
    assert all(status == "running" for status, _ in writes[:-1])


def test_final_status_comes_from_the_reply_not_relays_rewritten_state(tmp_path: Path) -> None:
    # Cycle 87: the reply ended propose_done, but Relay's word scan of the whole stream recorded `continue`.
    session = tmp_path / ".agent-relay" / "sessions" / HEAD
    reply = ('done\nRELAY_STATE: {"summary":"x"}\nRELAY_STATUS: {"status":"propose_done","reason":"merged",'
             '"remaining_work":[],"verification":["ci"]}')
    write_turn(session, [{"type": "result", "subtype": "success", "is_error": False, "terminal_reason": "completed",
                          "result": reply}], status="continue")
    assert rc.final_relay_status(tmp_path, HEAD) == "propose_done"
    # A later, malformed or unknown line never overrides an earlier valid one; no line falls back to the state.
    assert rc.reply_relay_status(reply + "\nRELAY_STATUS: {broken") == "propose_done"
    assert rc.reply_relay_status('RELAY_STATUS: {"status":"done"}') is None
    write_turn(session, [{"type": "result", "subtype": "success", "is_error": False, "terminal_reason": "completed",
                          "result": "no status line"}], status="blocked")
    assert rc.final_relay_status(tmp_path, HEAD) == "blocked"
    assert rc.final_relay_status(tmp_path, None) is None


def test_roadmap_unknown_after_namespace_restart_wakes_once_for_diagnosis(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    road = Roadmap(tmp_path, monkeypatch, "r0", "r1", "r2")
    rc.main(["roadmap", "start", "--authority", DIRECTIVE])
    first = road.step().split(":")[2]
    road.finish(first, relay_status="blocked")
    ids = ["j-20261025T080000Z-aaaaaa", "j-20261025T080001Z-bbbbbb"]

    def wait_reply(mid: str) -> None:
        state = rc.mission_store(road.root, mid).load()
        turn = rc.last_turn_dir(road.repo / ".agent-relay/sessions" / state["head_session"])
        (turn / "last-message.txt").write_text("\n".join(f"JOB-WAIT: {i}" for i in ids) + "\nRELAY_STATUS blocked")

    wait_reply(first)
    for jid in ids:
        jobs.write_json_atomic(jobs.job_path(jid, road.root),
                               {"schema": jobs.SCHEMA, "id": jid, "status": "running"})
    statuses = {ids[0]: "unknown", ids[1]: "running"}
    monkeypatch.setattr(jobs, "effective_status", lambda job: statuses[job["id"]])
    assert road.step() == "roadmap:paused:coordinator_blocked"
    assert road.step() == "roadmap:paused:coordinator_blocked"  # verified work still alive: no premature wake
    statuses[ids[1]] = "orphaned"
    assert road.step() == "roadmap:paused:coordinator_blocked"
    statuses[ids[1]] = "succeeded"
    second = road.step().split(":")[2]
    assert second != first  # one diagnostic turn, not a fabricated terminal outcome
    assert jobs.load(ids[0], road.root)["status"] == "running"
    road.finish(second, relay_status="blocked")
    wait_reply(second)
    assert road.step() == "roadmap:paused:coordinator_blocked"
    assert road.step() == "roadmap:paused:coordinator_blocked"  # durable dedupe, not a polling-turn loop
    statuses[ids[0]] = "lost"
    assert road.step().startswith("roadmap:submitted:")


def test_idle_owner_reaps_adopted_jobs_before_next_mission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(tmp_path / "control"))
    monkeypatch.setattr(rc_roadmap, "in_sandbox", lambda: True)
    monkeypatch.setattr(rc_roadmap, "become_subreaper", lambda: True)
    monkeypatch.setattr(rc_roadmap, "sandbox_provider_env", lambda home: {"CLAUDE_CONFIG_DIR": str(tmp_path / "claude")})
    monkeypatch.setattr(rc_roadmap, "link_relay_claude_credentials", lambda *args: None)
    monkeypatch.setattr(rc_roadmap, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(rc.shutil, "which", lambda name: "/test/claude")
    monkeypatch.setattr(rc.signal, "signal", lambda *args: None)
    calls = []
    monkeypatch.setattr(rc_roadmap, "_reap_zombies", lambda: calls.append("reap"))
    monkeypatch.setattr(rc_roadmap, "serve_step", lambda *args, **kwargs: calls.append("serve") or "empty")
    monkeypatch.setattr(rc_roadmap, "roadmap_step", lambda *args, **kwargs: calls.append("roadmap") or "roadmap:waiting:jobs")
    assert rc.main(["serve", "--once", "--no-notify"]) == 0
    assert calls == ["reap", "serve", "roadmap"]


# ---------------------------------------------------------------------------
# Spec 218 amendment (2026-10-26): a running job blocks only the work that depends on it


def test_prompts_keep_working_on_job_independent_work_while_a_job_runs() -> None:
    mission = rc.MISSION_PROMPT
    assert "blocks only the work that depends on its result" in mission
    assert "In a roadmap cycle a wait line never suspends you" in mission and "NOTHING-ELSE: <why>" in mission
    assert "focused tests only, full suites to CI" in mission
    assert "a running job or CI blocks only the work that needs its result" in rc.ROADMAP_TASK
    assert "A running registered job never idles the cycle" not in rc.ROADMAP_TASK
    assert "`JOB-WAIT: <job id>` or `CI-WAIT: <pr number>@<full 40-character head sha>`, which never " in rc.ROADMAP_TASK
    assert "`NOTHING-ELSE: <why>`" in rc.ROADMAP_TASK and "several workers" in rc.ROADMAP_TASK
    assert "next directive item" in rc.ROADMAP_TASK


def _routed_launch(tmp_path: Path) -> tuple[Env, str]:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.host.worker_routing = rc.worker_routing_block
    env.head(fixture="claude_session_limit")
    env.run()
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    return env, env.relay.launches[0]["task"]


def test_launch_prompt_carries_the_worker_routing_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rc.worker_routing, "cached_summary", lambda: "worker quota: gemini 99% free (5h 100%)")
    _, task = _routed_launch(tmp_path)
    assert "devctx.py recover" in task  # the recovery prompt is intact
    block = task[task.index("Worker routing"):]
    assert "worker quota: gemini 99% free (5h 100%)" in block
    assert "python3 scripts/worker_routing.py pick --difficulty D --risk R" in block
    assert "durable registered job that outlives the coordinator turn" in block
    assert "a later turn collects it with `relay_jobs.py list`" in block
    assert "do not implement delegable work yourself unless pick returns no_worker" in block
    assert len(block.splitlines()) <= 8


def test_worker_routing_block_survives_a_reader_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def explode() -> str:
        raise OSError("quota readers crashed")

    monkeypatch.setattr(rc.worker_routing, "cached_summary", explode)
    _, task = _routed_launch(tmp_path)
    assert "worker quota: unreadable" in task and "pick --difficulty D --risk R" in task


def test_worker_routing_failure_never_blocks_a_launch(tmp_path: Path) -> None:
    def broken() -> str:
        raise RuntimeError("no block at all")

    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.host.worker_routing = broken
    env.head(fixture="claude_session_limit")
    result, _ = env.run()
    assert result == "idle" and "Worker routing" not in env.relay.launches[0]["task"]
    assert any("worker routing block skipped" in line for line in env.logs)


def test_hosts_without_worker_routing_launch_unchanged(tmp_path: Path) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "codex")
    env.head(fixture="claude_session_limit")
    env.run()
    assert "Worker routing" not in env.relay.launches[0]["task"]


def test_supervisor_block_persists_the_quota_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pools = {"codex": rc.worker_routing.Pool("codex", {"5h": 1.0, "weekly": 0.9}, 0.9),
             "gemini": rc.worker_routing.Pool("gemini", {"5h": 1.0, "weekly": 0.99}, 0.99)}
    monkeypatch.setattr(rc.worker_routing, "read_pools", lambda: pools)
    rc.worker_routing._cache.update(at=None, line=None, ttl=0.0)
    assert "worker quota: codex 90% free" in rc.worker_routing_block(tmp_path)
    saved = json.loads((tmp_path / ".agent-relay" / "worker-quota.json").read_text())
    assert saved["schema"] == "worker-quota.v1" and saved["pools"]["codex"]["windows"]["weekly"] == 0.9
    rc.worker_routing._cache.update(at=None, line=None, ttl=0.0)


# ---------------------------------------------------------------------------
# Spec 254: never stop for checkable, compound push probe, park and continue


PUSH_COMPLETED = {
    "show-ref": (0, ""),
    "rev-parse --verify": (0, "a" * 40 + "\n"),
    "ls-remote": (0, f"{'a' * 40}\trefs/heads/b\n"),
}


@pytest.mark.parametrize(("command", "responses", "expected"), [
    (
        "cd /r && git add -A && git commit -m x && git push origin b",
        {**PUSH_COMPLETED, "status --porcelain": (0, "")},
        "completed",
    ),
    (
        "cd /r && git add -A && git commit -m x && git push origin b",
        {"show-ref": (0, ""), "rev-parse --verify": (0, "a" * 40 + "\n"), "ls-remote": (0, "")},
        "not_started",
    ),
    (
        "cd /r && git add -A && git commit -m x && git push origin b",
        {**PUSH_COMPLETED, "status --porcelain": (0, " M a.py\n")},
        None,
    ),
    (
        "git add -A && git commit -m x && git push origin b",
        {**PUSH_COMPLETED, "status --porcelain": (0, "")},
        None,
    ),
    (
        "cd /r && rm -rf x && git push origin b",
        {**PUSH_COMPLETED, "status --porcelain": (0, "")},
        None,
    ),
    (
        "cd /r && git commit -m x && gh pr create --fill",
        {**PUSH_COMPLETED, "status --porcelain": (0, "")},
        None,
    ),
])
def test_compound_commit_and_push_is_settled_by_the_push_probe(
    command: str, responses: dict[str, tuple[int, str]], expected: str | None,
) -> None:
    run = fake_runner(responses)
    probed = rc.probe_call(bash(command), Path("/r"), run)
    assert (probed[0] if probed else None) == expected
    for args in run.calls:
        cmd = args[4] if "--no-optional-locks" in args else (args[3] if args[:2] == ["git", "-C"] else " ".join(args[1:3]))
        assert cmd in ("rev-parse", "ls-remote", "merge-base", "show-ref", "status")


@pytest.mark.parametrize("command", [
    "cd /r && git add -A && git commit -m x && git push origin b",
    "cd /r && git push origin b",
    "cd /r && git push origin b && gh pr create --fill",
    "gh pr comment 7 --body done",
])
def test_interrupted_commit_push_and_comment_park_once_and_continue(tmp_path: Path, command: str) -> None:
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.host.probe = lambda call: None
    env.head([tool_use("x", "Bash", command=command), *QUOTA])
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert len(env.relay.launches) == 1
    task = env.relay.launches[0]["task"]
    label = rc.classify_command(command)[1]
    assert rc.PARKED_TEXT in task and label in task
    assert sum(1 for kind, text in env.ledger if kind == "finding" and "parked interrupted external operation(s)" in text) == 1
    assert sum(1 for text in env.events() if "ha messo da parte un'operazione non verificabile" in text) == 1
    env.relay.script = [("codex", CODEX_SUCCESS)]
    result2, sup2 = env.run()
    assert result2 == "idle" and sup2.state["hold"] is None
    assert sum(1 for kind, text in env.ledger if kind == "finding" and "parked interrupted external operation(s)" in text) == 1
    assert sum(1 for text in env.events() if "ha messo da parte un'operazione non verificabile" in text) == 1


def test_a_successful_turn_with_an_unresolved_external_operation_continues(tmp_path: Path) -> None:
    env = Env(tmp_path)
    mission = mission_def("first", "second")
    start_mission(env, mission)
    env.relay.script = [("claude", [IN_FLIGHT["gh pr comment"], *SUCCESS]), ("claude", SUCCESS)]
    result, sup = run_mission(env, mission)
    assert result == "idle" and sup.state["hold"] is None
    assert len(env.relay.launches) == 2
    assert rc.PARKED_TEXT in env.relay.launches[1]["task"]
    assert sum(1 for kind, text in env.ledger if kind == "finding" and "parked interrupted" in text) == 1


def test_turn_failed_is_sent_only_from_the_second_consecutive_failure(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", CRASH), ("claude", CRASH), ("claude", SUCCESS)])
    failed_counts_at_start: list[int] = []
    real_start = env.relay.start

    def record_start(agent: str, parent: str, task: str, turns: int) -> FakeProc:
        failed_counts_at_start.append(
            sum(1 for t in env.events() if t.startswith("Alcuni tentativi di lavoro di seguito non sono riusciti"))
        )
        return real_start(agent, parent, task, turns)

    env.relay.start = record_start  # type: ignore[method-assign]
    env.head(CRASH)
    result, sup = env.run()
    assert result == "idle" and sup.state["hold"] is None
    assert failed_counts_at_start == [0, 0, 1]
    turn_failed_events = [e for e in env.events() if e.startswith("Alcuni tentativi di lavoro di seguito non sono riusciti")]
    assert len(turn_failed_events) == 1


def test_no_supervisor_event_tells_the_maintainer_to_write_in_chat() -> None:
    assert not any("scrivi a Claude in chat" in text for text, _ in rc.EVENTS.values())


def test_roadmap_task_readiness_is_yours_to_give() -> None:
    assert "readiness is yours to give" in rc.ROADMAP_TASK
    assert "still requires explicit readiness" not in rc.ROADMAP_TASK


# ---------------------------------------------------------------------------
# Spec 264 (SESSION-BRIEF-1): operator mission brief and standing directives at session start


def test_no_session_context_configured_journal_and_prompt_unchanged(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.head(SUCCESS)
    assert env.host.session_context is None
    result, sup = env.run(task="do next step {nonce}")
    assert result == "idle"
    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    assert "brief" not in launch_events[0]
    assert "directives" not in launch_events[0]
    launched_task = env.relay.launches[0]["task"]
    assert rc.BRIEF_HEADER not in launched_task
    assert rc.DIRECTIVES_HEADER not in launched_task


def test_session_context_block_no_setting_no_authority(tmp_path: Path) -> None:
    control = tmp_path / "control"
    control.mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    dev_env = rc.devctx.Env(repo=repo, control=control, relay_sessions=None)
    text, fields = rc.session_context_block(control, dev_env, None)
    assert text == ""
    assert fields == {"brief": None, "directives": []}


def test_setting_present_fresh_launch_includes_brief_before_worker_routing(tmp_path: Path) -> None:
    brief_file = tmp_path / "operator_brief.md"
    brief_file.write_text("Execute the plan strictly in order.", encoding="utf-8")
    control = tmp_path / "control"
    control.mkdir(parents=True)
    (control / "mission-brief").write_text(str(brief_file), encoding="utf-8")

    env = Env(tmp_path, [("claude", SUCCESS)])
    env.host.worker_routing = lambda: "## Worker routing\npick: auto"
    dev_env = rc.devctx.Env(repo=env.repo, control=control, relay_sessions=None)
    env.host.session_context = lambda authority: rc.session_context_block(control, dev_env, authority)
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()

    result = sup._launch("claude", "fresh turn {nonce}", previous=None)
    assert isinstance(result, rc.TurnReport) or result in ("success", "idle", "waiting")
    assert env.relay.launches[0]["parent"] is None
    launched_task = env.relay.launches[0]["task"]
    assert launched_task.count(rc.BRIEF_HEADER) == 1
    assert "Execute the plan strictly in order." in launched_task
    assert "## Worker routing" in launched_task
    assert launched_task.index(rc.BRIEF_HEADER) < launched_task.index("## Worker routing")

    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    assert launch_events[0]["brief"] == hashlib.sha256(b"Execute the plan strictly in order.").hexdigest()[:12]
    assert launch_events[0]["directives"] == []


def test_resumed_same_agent_turn_skips_session_context(tmp_path: Path) -> None:
    brief_file = tmp_path / "operator_brief.md"
    brief_file.write_text("Private brief.", encoding="utf-8")
    control = tmp_path / "control"
    control.mkdir(parents=True)
    (control / "mission-brief").write_text(str(brief_file), encoding="utf-8")

    env = Env(tmp_path, [("claude", SUCCESS)])
    dev_env = rc.devctx.Env(repo=env.repo, control=control, relay_sessions=None)
    calls: list[str | None] = []

    def mock_context(authority: str | None) -> tuple[str, dict[str, Any]]:
        calls.append(authority)
        return rc.session_context_block(control, dev_env, authority)

    env.host.session_context = mock_context
    sup = env.supervisor()
    sup.state["head_session"] = "20261018-000001-bbbbbb"
    sup.state["agent"] = "claude"
    sup.state["permissions_digest"] = env.host.permissions_digest()
    sup.save()

    report = rc.TurnReport(
        turn_id="20261018-000001-bbbbbb/turn-001",
        outcome="success",
        agent="claude",
        detail="turn complete",
    )
    sup._launch("claude", "continue cycle {nonce}", report)
    assert calls == []
    launched_task = env.relay.launches[0]["task"]
    assert rc.BRIEF_HEADER not in launched_task
    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    assert launch_events[0]["brief"] is None
    assert launch_events[0]["directives"] == []


def test_native_retry_resuming_conversation_skips_session_context(tmp_path: Path) -> None:
    brief_file = tmp_path / "operator_brief.md"
    brief_file.write_text("Private brief for native agent.", encoding="utf-8")
    control = tmp_path / "control"
    control.mkdir(parents=True)
    (control / "mission-brief").write_text(str(brief_file), encoding="utf-8")

    env = Env(tmp_path, [("argon", SUCCESS)])
    dev_env = rc.devctx.Env(repo=env.repo, control=control, relay_sessions=None)
    calls: list[str | None] = []

    def mock_context(authority: str | None) -> tuple[str, dict[str, Any]]:
        calls.append(authority)
        return rc.session_context_block(control, dev_env, authority)

    env.host.session_context = mock_context
    sup = env.supervisor()
    sup.state["head_session"] = "20261018-000001-bbbbbb"
    sup.state["agent"] = "argon"
    sup.state["permissions_digest"] = env.host.permissions_digest()
    sup.save()

    # Create previous native turn output with conversation_id
    turn_dir = env.relay.sessions_dir() / "20261018-000001-bbbbbb" / "turns" / "turn-001"
    turn_dir.mkdir(parents=True)
    cid = "5b934b69-1847-40af-93ec-eefda93178a5"
    (turn_dir / "output.jsonl").write_text(
        json.dumps({"event": "init", "conversation_id": cid, "init": {"model": "argon"}}) + "\n",
        encoding="utf-8",
    )
    # Store file exists and is within cap: conversation is resumable
    (env.relay.conversation_store() / f"{cid}.db").write_bytes(b"x" * 1024)

    report = rc.TurnReport(
        turn_id="20261018-000001-bbbbbb/turn-001",
        outcome="transient",
        agent="argon",
        detail="network blip",
    )
    sup._launch("argon", "retry turn {nonce}", report)
    # Native retry resumes the same conversation, so session_context must NOT be attached:
    assert calls == []
    launched_task = env.relay.launches[0]["task"]
    assert rc.BRIEF_HEADER not in launched_task
    assert env.relay.launches[0]["resume"] == cid
    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    assert launch_events[0]["resume"] == cid
    assert launch_events[0]["brief"] is None
    assert launch_events[0]["directives"] == []


def test_native_retry_missing_conversation_store_attaches_session_context(tmp_path: Path) -> None:
    brief_file = tmp_path / "operator_brief.md"
    brief_file.write_text("Private brief for native agent.", encoding="utf-8")
    control = tmp_path / "control"
    control.mkdir(parents=True)
    (control / "mission-brief").write_text(str(brief_file), encoding="utf-8")

    env = Env(tmp_path, [("argon", SUCCESS)])
    dev_env = rc.devctx.Env(repo=env.repo, control=control, relay_sessions=None)
    calls: list[str | None] = []

    def mock_context(authority: str | None) -> tuple[str, dict[str, Any]]:
        calls.append(authority)
        return rc.session_context_block(control, dev_env, authority)

    env.host.session_context = mock_context
    sup = env.supervisor()
    sup.state["head_session"] = "20261018-000001-bbbbbb"
    sup.state["agent"] = "argon"
    sup.state["permissions_digest"] = env.host.permissions_digest()
    sup.save()

    # Create previous native turn output with conversation_id, but NO store file
    turn_dir = env.relay.sessions_dir() / "20261018-000001-bbbbbb" / "turns" / "turn-001"
    turn_dir.mkdir(parents=True)
    cid = "5b934b69-1847-40af-93ec-eefda93178a5"
    (turn_dir / "output.jsonl").write_text(
        json.dumps({"event": "init", "conversation_id": cid, "init": {"model": "argon"}}) + "\n",
        encoding="utf-8",
    )
    # Notice: env.relay.conversation_store() / f"{cid}.db" does NOT exist (missing store)

    report = rc.TurnReport(
        turn_id="20261018-000001-bbbbbb/turn-001",
        outcome="transient",
        agent="argon",
        detail="network blip",
    )
    sup._launch("argon", "retry turn {nonce}", report)
    # Missing store causes runner rejection -> fresh context actually starts -> session_context MUST be attached:
    assert len(calls) == 1
    launched_task = env.relay.launches[0]["task"]
    assert rc.BRIEF_HEADER in launched_task
    assert "Private brief for native agent." in launched_task
    assert env.relay.launches[0]["resume"] is None
    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    assert "resume" not in launch_events[0] or launch_events[0]["resume"] is None
    assert launch_events[0]["brief"] is not None
    # Verify logs do NOT leak brief content
    assert any("native conversation store missing; starting fresh context" in line for line in env.logs)
    assert not any("Private brief for native agent." in line for line in env.logs)


def test_native_retry_oversize_conversation_store_attaches_session_context(tmp_path: Path) -> None:
    brief_file = tmp_path / "operator_brief.md"
    brief_file.write_text("Private brief for native agent.", encoding="utf-8")
    control = tmp_path / "control"
    control.mkdir(parents=True)
    (control / "mission-brief").write_text(str(brief_file), encoding="utf-8")

    env = Env(tmp_path, [("argon", SUCCESS)])
    dev_env = rc.devctx.Env(repo=env.repo, control=control, relay_sessions=None)
    calls: list[str | None] = []

    def mock_context(authority: str | None) -> tuple[str, dict[str, Any]]:
        calls.append(authority)
        return rc.session_context_block(control, dev_env, authority)

    env.host.session_context = mock_context
    sup = env.supervisor()
    sup.state["head_session"] = "20261018-000001-bbbbbb"
    sup.state["agent"] = "argon"
    sup.state["permissions_digest"] = env.host.permissions_digest()
    sup.save()

    # Create previous native turn output with conversation_id
    turn_dir = env.relay.sessions_dir() / "20261018-000001-bbbbbb" / "turns" / "turn-001"
    turn_dir.mkdir(parents=True)
    cid = "5b934b69-1847-40af-93ec-eefda93178a5"
    (turn_dir / "output.jsonl").write_text(
        json.dumps({"event": "init", "conversation_id": cid, "init": {"model": "argon"}}) + "\n",
        encoding="utf-8",
    )
    # Store file exists but is oversize (> RESUME_MAX_BYTES)
    with (env.relay.conversation_store() / f"{cid}.db").open("wb") as handle:
        handle.truncate(rc.relay_argon.RESUME_MAX_BYTES + 1)

    report = rc.TurnReport(
        turn_id="20261018-000001-bbbbbb/turn-001",
        outcome="transient",
        agent="argon",
        detail="network blip",
    )
    sup._launch("argon", "retry turn {nonce}", report)
    # Oversize store causes runner rejection -> fresh context actually starts -> session_context MUST be attached:
    assert len(calls) == 1
    launched_task = env.relay.launches[0]["task"]
    assert rc.BRIEF_HEADER in launched_task
    assert "Private brief for native agent." in launched_task
    assert env.relay.launches[0]["resume"] is None
    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    assert "resume" not in launch_events[0] or launch_events[0]["resume"] is None
    assert launch_events[0]["brief"] is not None
    # Verify logs do NOT leak brief content
    assert any("oversize" in line and "starting fresh context" in line for line in env.logs)
    assert not any("Private brief for native agent." in line for line in env.logs)


def test_agent_switch_with_non_null_parent_attaches_block(tmp_path: Path) -> None:
    brief_file = tmp_path / "operator_brief.md"
    brief_file.write_text("Operator brief on switch.", encoding="utf-8")
    control = tmp_path / "control"
    control.mkdir(parents=True)
    (control / "mission-brief").write_text(str(brief_file), encoding="utf-8")

    env = Env(tmp_path, [("claude", SUCCESS)])
    dev_env = rc.devctx.Env(repo=env.repo, control=control, relay_sessions=None)
    calls: list[str | None] = []

    def mock_context(authority: str | None) -> tuple[str, dict[str, Any]]:
        calls.append(authority)
        return rc.session_context_block(control, dev_env, authority)

    env.host.session_context = mock_context
    sup = env.supervisor()
    sup.state["head_session"] = "20261018-000001-bbbbbb"
    sup.state["agent"] = "claude_prior"
    sup.state["permissions_digest"] = env.host.permissions_digest()
    sup.save()

    report = rc.TurnReport(
        turn_id="20261018-000001-bbbbbb/turn-001",
        outcome="success",
        agent="claude_prior",
        detail="turn complete",
    )
    sup._launch("claude", "takeover turn {nonce}", report)
    assert len(calls) == 1
    launched_task = env.relay.launches[0]["task"]
    assert rc.BRIEF_HEADER in launched_task
    assert "Operator brief on switch." in launched_task
    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    assert launch_events[0]["brief"] == hashlib.sha256(b"Operator brief on switch.").hexdigest()[:12]


def test_brief_failure_modes_produce_one_line_notice_without_path(tmp_path: Path) -> None:
    control = tmp_path / "control"
    control.mkdir(parents=True)
    setting = control / "mission-brief"
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    dev_env = rc.devctx.Env(repo=repo, control=control, relay_sessions=None)

    # 1. Relative path
    setting.write_text("relative/path/brief.md", encoding="utf-8")
    logs: list[str] = []
    text, fields = rc.session_context_block(control, dev_env, None, log=logs.append)
    assert text == "Operator mission brief not attached: not an absolute path"
    assert "relative" not in text
    assert fields["brief"] is None
    assert logs == ["Operator mission brief not attached: not an absolute path"]

    # 2. Missing file
    missing = tmp_path / "missing_brief.md"
    setting.write_text(str(missing), encoding="utf-8")
    logs.clear()
    text, fields = rc.session_context_block(control, dev_env, None, log=logs.append)
    assert text == "Operator mission brief not attached: missing"
    assert str(tmp_path) not in text
    assert fields["brief"] is None
    assert logs == ["Operator mission brief not attached: missing"]

    # 3. Unreadable file
    unreadable = tmp_path / "unreadable_brief.md"
    unreadable.write_text("Secret content", encoding="utf-8")
    unreadable.chmod(0o000)
    setting.write_text(str(unreadable), encoding="utf-8")
    logs.clear()
    try:
        text, fields = rc.session_context_block(control, dev_env, None, log=logs.append)
        assert text == "Operator mission brief not attached: unreadable"
        assert str(tmp_path) not in text
        assert fields["brief"] is None
        assert logs == ["Operator mission brief not attached: unreadable"]
    finally:
        unreadable.chmod(0o644)

    # 4. A long brief is attached whole
    long_brief = tmp_path / "long_brief.md"
    long_brief.write_bytes(b"A" * 90_000)
    setting.write_text(str(long_brief), encoding="utf-8")
    logs.clear()
    text, fields = rc.session_context_block(control, dev_env, None, log=logs.append)
    assert text.endswith("A" * 90_000) and fields["brief"] and logs == []


def _anchor_directives(env: Any) -> None:
    for entry in rc.devctx.read_ledger(env):
        prompt = env.relay_sessions / entry["id"] / "turns" / "001" / "prompt.md"
        prompt.parent.mkdir(parents=True, exist_ok=True)
        if not prompt.exists():
            prompt.write_bytes(Path(entry["directive"]["path"]).read_bytes())


def test_a_task_too_long_for_one_argument_reaches_the_agent_whole_in_a_file(tmp_path: Path) -> None:
    control = tmp_path / "control"
    control.mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    dev_env = rc.devctx.Env(repo=repo, control=control, relay_sessions=repo / "sessions")
    entry = rc.devctx.record_directive(dev_env, "D " + "è" * 90_000, source=None, supersedes=None, author="maintainer")

    _anchor_directives(dev_env)
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.host.session_context = lambda _authority: rc.session_context_block(control, dev_env, entry["id"])
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    sup._launch("claude", "[relay-continuity attempt {nonce}]\nwork", previous=None)
    launched = env.relay.launches[0]["task"]
    assert len(launched.encode("utf-8")) < rc.INLINE_TASK_LIMIT_BYTES
    assert launched.startswith("[relay-continuity attempt rc-")
    path = sup.store.journal_path.parent / "current-task.md"
    assert str(path) in launched
    whole = path.read_text(encoding="utf-8")
    assert whole.startswith(launched.splitlines()[0]) and "è" * 90_000 in whole and whole.endswith("END OF TASK\n")


def test_directives_authority_superseded_and_mismatch(tmp_path: Path) -> None:
    control = tmp_path / "control"
    control.mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    dev_env = rc.devctx.Env(repo=repo, control=control, relay_sessions=repo / "sessions")

    # D1: Older than authority -> must not be included
    e1 = rc.devctx.record_directive(dev_env, "D1 older directive", source=None, supersedes=None, author="maintainer")
    # D2: Authority directive -> included
    e2 = rc.devctx.record_directive(dev_env, "D2 authority directive text", source=None, supersedes=None, author="maintainer")
    # D3: Recorded after authority, but later superseded -> absent
    e3 = rc.devctx.record_directive(dev_env, "D3 old standing directive", source=None, supersedes=None, author="maintainer")
    # D4: Supersedes D3 -> included
    e4 = rc.devctx.record_directive(dev_env, "D4 supersedes D3 directive text", source=None, supersedes=[e3["id"]], author="maintainer")
    # D5: Hash mismatched -> replaced by notice
    e5 = rc.devctx.record_directive(dev_env, "D5 original text", source=None, supersedes=None, author="maintainer")
    Path(e5["directive"]["path"]).write_text("D5 tampered text", encoding="utf-8")

    _anchor_directives(dev_env)
    text, fields = rc.session_context_block(control, dev_env, e2["id"])
    assert rc.DIRECTIVES_HEADER in text
    assert e1["id"] not in text
    assert f"### Directive {e2['id']}\nD2 authority directive text" in text
    assert e3["id"] not in text
    assert f"### Directive {e4['id']}\nD4 supersedes D3 directive text" in text
    assert f"Directive {e5['id']} not attached: file modified after recording" in text
    # D2 and D4 were attached in order; D5 was replaced by notice, so not in attached directives
    assert fields["directives"] == [e2["id"], e4["id"]]
    # Oldest-first order verification
    pos_d2 = text.index(f"### Directive {e2['id']}")
    pos_d4 = text.index(f"### Directive {e4['id']}")
    pos_d5 = text.index(f"Directive {e5['id']} not attached")
    assert pos_d2 < pos_d4 < pos_d5

    # A long newer directive takes nothing away from the older ones
    e6 = rc.devctx.record_directive(dev_env, "X" * 90_000, source=None, supersedes=None, author="maintainer")
    _anchor_directives(dev_env)
    text_long, fields_long = rc.session_context_block(control, dev_env, e2["id"])
    assert f"### Directive {e6['id']}\n{'X' * 90_000}" in text_long
    assert "D2 authority directive text" in text_long and "D4 supersedes D3 directive text" in text_long
    assert fields_long["directives"] == [e2["id"], e4["id"], e6["id"]]


def test_directives_authority_not_found(tmp_path: Path) -> None:
    control = tmp_path / "control"
    control.mkdir(parents=True)
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    dev_env = rc.devctx.Env(repo=repo, control=control, relay_sessions=repo / "sessions")
    text, fields = rc.session_context_block(control, dev_env, "L20261113000000-0000")
    assert text == "Directive L20261113000000-0000 not attached: not found in ledger"
    assert fields["directives"] == []


def test_launch_journal_records_brief_and_directives_never_text_or_path(tmp_path: Path) -> None:
    brief_file = tmp_path / "operator_secret_brief.md"
    brief_file.write_text("Strict secret instructions: deploy alpha first.", encoding="utf-8")
    control = tmp_path / "control"
    control.mkdir(parents=True)
    (control / "mission-brief").write_text(str(brief_file), encoding="utf-8")

    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    dev_env = rc.devctx.Env(repo=repo, control=control, relay_sessions=repo / "sessions")
    d_auth = rc.devctx.record_directive(dev_env, "Maintainer directive content", source=None, supersedes=None, author="maintainer")

    _anchor_directives(dev_env)
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.host.session_context = lambda authority: rc.session_context_block(control, dev_env, authority)
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    sup.mission = {"id": "M100", "authority": d_auth["id"], "tasks": [{"text": "Task A"}]}
    sup.state["mission"] = {"id": "M100", "next": 0, "total": 1}

    sup._launch("claude", "execute task {nonce}", previous=None)

    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    event = launch_events[0]
    expected_brief_digest = hashlib.sha256(b"Strict secret instructions: deploy alpha first.").hexdigest()[:12]
    assert event["brief"] == expected_brief_digest
    assert event["directives"] == [d_auth["id"]]

    event_str = json.dumps(event)
    assert "Strict secret instructions" not in event_str
    assert "Maintainer directive content" not in event_str
    assert str(brief_file) not in event_str
    assert str(tmp_path) not in event_str


def test_session_context_raising_logs_and_launches_without_it(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])

    def failing_context(authority: str | None) -> tuple[str, dict[str, Any]]:
        raise ValueError("simulated session context reader crash")

    env.host.session_context = failing_context
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    result = sup._launch("claude", "perform turn {nonce}", previous=None)
    assert isinstance(result, rc.TurnReport) or result in ("success", "idle", "waiting")
    assert any("session context skipped: ValueError" in log for log in env.logs)

    launch_events = [j for j in journal(env) if j.get("event") == "launch"]
    assert len(launch_events) == 1
    assert launch_events[0]["brief"] is None
    assert launch_events[0]["directives"] == []


def test_gitignore_contains_agent_relay() -> None:
    gitignore_path = Path(__file__).resolve().parents[2] / ".gitignore"
    assert gitignore_path.exists()
    lines = [line.strip() for line in gitignore_path.read_text(encoding="utf-8").splitlines()]
    assert ".agent-relay/" in lines


def test_make_host_wires_session_context(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    host = rc.make_host(repo)
    assert host.session_context is not None
    assert callable(host.session_context)
    text, fields = host.session_context(None)
    assert text == ""
    assert fields == {"brief": None, "directives": []}


# ---------------------------------------------------------------------------
# Spec 267: Session continuity across external waits


def test_wait_parsing_strict_and_deduplicated() -> None:
    text = (
        "Some thoughts and progress...\n"
        "RELAY_STATUS continue\n"
        "JOB-WAIT: j-20261113T120000Z-111111\n"
        "CI-WAIT: 42@0123456789abcdef0123456789abcdef01234567\n"
        "JOB-WAIT: j-20261113T120000Z-222222\n"
        "JOB-WAIT: j-20261113T120000Z-111111\n"  # duplicate
        "CI-WAIT: 42@0123456789abcdef0123456789abcdef01234567\n"  # duplicate
        "JOB-WAIT: `j-20261113T120000Z-333333`\n"  # backticks: rejected
        "JOB-WAIT: j-20261113T120000Z-444444; rm -rf /\n"  # shell injection: rejected
        "CI-WAIT: 42@0123456789abcdef0123456789abcdef01234567 | cat\n"  # shell pipe: rejected
        "CI-WAIT: 42@shortsha\n"  # short sha: rejected
        "CI-WAIT: https://github.com/org/repo/pull/42\n"  # url: rejected
        "CI-WAIT: 0@0123456789abcdef0123456789abcdef01234567\n"  # pr 0: rejected
        "JOB-WAIT: \n"  # empty: rejected
        "CI-WAIT: \n"  # empty: rejected
    )
    jobs, ci_waits = rc.parse_wait_directives(text)
    assert jobs == ["j-20261113T120000Z-111111", "j-20261113T120000Z-222222"]
    assert ci_waits == [(42, "0123456789abcdef0123456789abcdef01234567")]
    _, zero_waits = rc.parse_wait_directives("CI-WAIT: 0@0123456789abcdef0123456789abcdef01234567")
    assert zero_waits == []


def test_job_wait_satisfaction_and_resume_prompt(tmp_path: Path) -> None:
    env = Env(tmp_path)
    mission = mission_def("run worker jobs")
    start_mission(env, mission)
    t0 = env.clock.now()

    def job_status(jid: str) -> dict[str, Any] | None:
        if jid == "j-20261113T120000Z-111111":
            if (env.clock.now() - t0).total_seconds() >= 15:
                return {"status": "failed"}
            return {"status": "running"}
        if jid == "j-20261113T120000Z-222222":
            return {"status": "succeeded"}
        return None

    env.host.job_status = job_status

    turn1_msg = (
        "Started background solver jobs.\n"
        "RELAY_STATUS continue\n"
        "JOB-WAIT: j-20261113T120000Z-111111\n"
        "JOB-WAIT: j-20261113T120000Z-222222"
    )
    env.relay.script = [
        ("claude", SUCCESS, "continue", turn1_msg),
        ("claude", SUCCESS, "propose_done"),
    ]
    result, sup = run_mission(env, mission)
    assert result == "idle"
    assert len(env.relay.launches) == 2
    l2 = env.relay.launches[1]
    assert l2["parent"] is not None
    assert "External wait satisfied:" in l2["task"]
    assert "- JOB j-20261113T120000Z-111111: failed" in l2["task"]
    assert "- JOB j-20261113T120000Z-222222: succeeded" in l2["task"]
    assert f"Resume work on mission {mission['id']} task 1/1." in l2["task"]


def test_ci_wait_satisfaction_and_unrelated_ci_ignored(tmp_path: Path) -> None:
    env = Env(tmp_path)
    mission = mission_def("wait for PR checks")
    start_mission(env, mission)
    t0 = env.clock.now()
    head_sha = "1111111111111111111111111111111111111111"

    # Unrelated CI run on another PR / head exists
    env.ci[(99, "9999999999999999999999999999999999999999")] = {
        "observed_head": "9999999999999999999999999999999999999999",
        "state": "open",
        "required_checks": ["backend"],
        "checks": [{"name": "backend", "status": "completed", "conclusion": "success"}],
    }

    def pr_status(pr: int, sha: str) -> dict[str, Any] | None:
        if pr == 42 and sha == head_sha:
            if (env.clock.now() - t0).total_seconds() >= 60:
                return {
                    "observed_head": head_sha,
                    "state": "open",
                    "required_checks": ["backend"],
                    "checks": [{"name": "backend", "status": "completed", "conclusion": "success"}],
                }
            return {
                "observed_head": head_sha,
                "state": "open",
                "required_checks": ["backend"],
                "checks": [{"name": "backend", "status": "in_progress", "conclusion": ""}],
            }
        return env.ci.get((pr, sha))

    env.host.pr_ci_status = pr_status

    turn1_msg = f"Waiting for PR checks.\nRELAY_STATUS continue\nCI-WAIT: 42@{head_sha}"
    env.relay.script = [
        ("claude", SUCCESS, "continue", turn1_msg),
        ("claude", SUCCESS, "propose_done"),
    ]
    result, sup = run_mission(env, mission)
    assert result == "idle"
    assert len(env.relay.launches) == 2
    l2 = env.relay.launches[1]
    assert l2["parent"] is not None
    assert "External wait satisfied:" in l2["task"]
    assert f"- CI PR #42@{head_sha}: success" in l2["task"]
    assert sum(env.clock.slept) >= rc.CI_POLL_INTERVAL_SECONDS


def test_pr_head_change_or_closure_wakes_immediately_with_uncertainty(tmp_path: Path) -> None:
    head_sha = "1111111111111111111111111111111111111111"

    # Part A: Head changes
    env_a = Env(tmp_path / "a")
    mission_a = mission_def("pr head advances")
    start_mission(env_a, mission_a)
    env_a.jobs["j-20261113T120000Z-111111"] = {"status": "running"}
    env_a.ci[(42, head_sha)] = {
        "observed_head": "2222222222222222222222222222222222222222",  # advanced!
        "state": "open",
        "required_checks": ["backend"],
        "checks": [{"name": "backend", "status": "in_progress", "conclusion": ""}],
    }
    msg_a = f"RELAY_STATUS continue\nJOB-WAIT: j-20261113T120000Z-111111\nCI-WAIT: 42@{head_sha}"
    env_a.relay.script = [
        ("claude", SUCCESS, "continue", msg_a),
        ("claude", SUCCESS, "propose_done"),
    ]
    result_a, sup_a = run_mission(env_a, mission_a)
    assert result_a == "idle"
    assert len(env_a.relay.launches) == 2
    l2_a = env_a.relay.launches[1]
    assert "External wait terminated (head_changed):" in l2_a["task"]
    assert "- JOB j-20261113T120000Z-111111: uncertain" in l2_a["task"]
    assert f"- CI PR #42@{head_sha}: head_changed (uncertain)" in l2_a["task"]

    # Part B: PR closed
    env_b = Env(tmp_path / "b")
    mission_b = mission_def("pr closed")
    start_mission(env_b, mission_b)
    env_b.ci[(42, head_sha)] = {
        "observed_head": head_sha,
        "state": "closed",
        "required_checks": ["backend"],
        "checks": [],
    }
    msg_b = f"RELAY_STATUS continue\nCI-WAIT: 42@{head_sha}"
    env_b.relay.script = [
        ("claude", SUCCESS, "continue", msg_b),
        ("claude", SUCCESS, "propose_done"),
    ]
    result_b, sup_b = run_mission(env_b, mission_b)
    assert result_b == "idle"
    assert len(env_b.relay.launches) == 2
    l2_b = env_b.relay.launches[1]
    assert "External wait terminated (pr_closed):" in l2_b["task"]
    assert f"- CI PR #42@{head_sha}: pr_closed (uncertain)" in l2_b["task"]


def test_unregistered_job_wakes_immediately_with_uncertainty(tmp_path: Path) -> None:
    env = Env(tmp_path)
    mission = mission_def("unregistered job")
    start_mission(env, mission)
    env.jobs["j-20261113T120000Z-888888"] = {"status": "running"}  # registered
    # j-20261113T120000Z-999999 is NOT in env.jobs

    turn_msg = (
        "RELAY_STATUS continue\n"
        "JOB-WAIT: j-20261113T120000Z-999999\n"
        "JOB-WAIT: j-20261113T120000Z-888888"
    )
    env.relay.script = [
        ("claude", SUCCESS, "continue", turn_msg),
        ("claude", SUCCESS, "propose_done"),
    ]
    result, sup = run_mission(env, mission)
    assert result == "idle"
    assert len(env.relay.launches) == 2
    l2 = env.relay.launches[1]
    assert "External wait terminated (unregistered_job):" in l2["task"]
    assert "- JOB j-20261113T120000Z-999999: unregistered_job (uncertain)" in l2["task"]
    assert "- JOB j-20261113T120000Z-888888: uncertain" in l2["task"]


def test_wait_timeout_wakes_with_uncertainty(tmp_path: Path) -> None:
    env = Env(tmp_path)
    mission = mission_def("wait timeout")
    start_mission(env, mission)
    env.jobs["j-20261113T120000Z-111111"] = {"status": "running"}  # never finishes

    turn_msg = "RELAY_STATUS continue\nJOB-WAIT: j-20261113T120000Z-111111"
    env.relay.script = [
        ("claude", SUCCESS, "continue", turn_msg),
        ("claude", SUCCESS, "propose_done"),
    ]
    result, sup = run_mission(env, mission)
    assert result == "idle"
    assert len(env.relay.launches) == 2
    l2 = env.relay.launches[1]
    assert "External wait terminated (wait_timeout):" in l2["task"]
    assert "- JOB j-20261113T120000Z-111111: wait_timeout (uncertain)" in l2["task"]
    assert sum(env.clock.slept) >= rc.WAIT_TIMEOUT_SECONDS


def test_no_checks_or_unreadable_ci_fails_closed(tmp_path: Path) -> None:
    head_sha = "1111111111111111111111111111111111111111"

    # Part A: Zero checks after 120s
    env_a = Env(tmp_path / "a")
    mission_a = mission_def("no checks")
    start_mission(env_a, mission_a)
    env_a.ci[(42, head_sha)] = {
        "observed_head": head_sha,
        "state": "open",
        "required_checks": ["backend"],
        "checks": [],
    }
    msg_a = f"RELAY_STATUS continue\nCI-WAIT: 42@{head_sha}"
    env_a.relay.script = [
        ("claude", SUCCESS, "continue", msg_a),
        ("claude", SUCCESS, "propose_done"),
    ]
    result_a, _ = run_mission(env_a, mission_a)
    assert result_a == "idle"
    l2_a = env_a.relay.launches[1]
    assert "External wait terminated (no_checks_reported):" in l2_a["task"]
    assert f"- CI PR #42@{head_sha}: no_checks_reported (uncertain)" in l2_a["task"]
    assert sum(env_a.clock.slept) >= 120

    # Part B: Unreadable through timeout
    env_b = Env(tmp_path / "b")
    mission_b = mission_def("unreadable ci")
    start_mission(env_b, mission_b)
    env_b.ci[(42, head_sha)] = {"unreadable": True}
    msg_b = f"RELAY_STATUS continue\nCI-WAIT: 42@{head_sha}"
    env_b.relay.script = [
        ("claude", SUCCESS, "continue", msg_b),
        ("claude", SUCCESS, "propose_done"),
    ]
    result_b, _ = run_mission(env_b, mission_b)
    assert result_b == "idle"
    l2_b = env_b.relay.launches[1]
    assert "External wait terminated (remote_unreadable):" in l2_b["task"]
    assert f"- CI PR #42@{head_sha}: remote_unreadable (uncertain)" in l2_b["task"]
    assert sum(env_b.clock.slept) >= rc.WAIT_TIMEOUT_SECONDS


def test_satisfied_waits_do_not_consume_checkpoint_limit(tmp_path: Path) -> None:
    env = Env(tmp_path)
    mission = mission_def("checkpoints test")
    start_mission(env, mission)
    env.jobs["j-20261113T120000Z-111111"] = {"status": "succeeded"}
    msg = "RELAY_STATUS continue\nJOB-WAIT: j-20261113T120000Z-111111"

    # 12 consecutive satisfied waits
    env.relay.script = [("claude", SUCCESS, "continue", msg) for _ in range(12)]
    env.relay.script.append(("claude", SUCCESS, "propose_done"))
    result, sup = run_mission(env, mission)
    assert result == "idle"
    assert sup.state["hold"] is None
    # Verify checkpoints were not consumed by satisfied waits
    rec = sup.state["mission"]
    assert rec.get("checkpoints", {}).get("0", 0) == 0

    # Now run 12 bare checkpoints:
    env2 = Env(tmp_path / "bare")
    mission2 = mission_def("bare checkpoints")
    start_mission(env2, mission2)
    env2.relay.script = [("claude", SUCCESS, "continue", "bare checkpoint") for _ in range(13)]
    result2, sup2 = run_mission(env2, mission2)
    assert result2 == "held"
    assert sup2.state["hold"]["reason"] == "task_checkpoint_limit"


def test_bare_checkpoint_enforces_minimum_interval(tmp_path: Path) -> None:
    env = Env(tmp_path)
    mission = mission_def("bare checkpoint interval")
    start_mission(env, mission)
    env.relay.script = [
        ("claude", SUCCESS, "continue", "first checkpoint"),
        ("claude", SUCCESS, "propose_done"),
    ]
    result, sup = run_mission(env, mission)
    assert result == "idle"
    # Bare continue turn must sleep MIN_CHECKPOINT_INTERVAL_SECONDS (60s) before relaunch
    assert sum(env.clock.slept) >= rc.MIN_CHECKPOINT_INTERVAL_SECONDS


def test_context_cap_and_resume_limits_force_fresh_context(tmp_path: Path) -> None:
    jid = "j-20261113T120000Z-111111"
    msg = f"RELAY_STATUS continue\nJOB-WAIT: {jid}"
    ev_under = claude_turn_events("continue", input_tokens=40_000, cache_creation=10_000, cache_read=10_000)
    ev_over = claude_turn_events("continue", input_tokens=100_000, cache_creation=20_000, cache_read=40_000)

    # Under cap (<= 150_000 tokens) and under 4 resumes: continues session
    env1 = Env(tmp_path / "under")
    mission1 = mission_def("under cap")
    start_mission(env1, mission1)
    env1.jobs[jid] = {"status": "succeeded"}
    env1.relay.script = [
        ("claude", ev_under, "continue", msg, 60_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    result1, sup1 = run_mission(env1, mission1)
    assert result1 == "idle"
    assert env1.relay.launches[1]["parent"] is not None
    assert "External wait satisfied:" in env1.relay.launches[1]["task"]

    # Over cap (> 150_000 tokens): forces fresh context (parent = None)
    env2 = Env(tmp_path / "over")
    mission2 = mission_def("over cap")
    start_mission(env2, mission2)
    env2.jobs[jid] = {"status": "succeeded"}
    env2.relay.script = [
        ("claude", ev_over, "continue", msg, 160_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    result2, sup2 = run_mission(env2, mission2)
    assert result2 == "idle"
    assert env2.relay.launches[1]["parent"] is None
    assert "[Durable handoff summary]" in env2.relay.launches[1]["task"]

    # Missing context_used_tokens (and no assistant events): does not force fresh context
    env3 = Env(tmp_path / "missing")
    mission3 = mission_def("missing tokens")
    start_mission(env3, mission3)
    env3.jobs[jid] = {"status": "succeeded"}
    env3.relay.script = [
        ("claude", SUCCESS, "continue", msg, None),
        ("claude", SUCCESS, "propose_done"),
    ]
    result3, sup3 = run_mission(env3, mission3)
    assert result3 == "idle"
    assert env3.relay.launches[1]["parent"] is not None

    # 5th consecutive resume forces fresh context
    env4 = Env(tmp_path / "fifth")
    mission4 = mission_def("consecutive resumes")
    start_mission(env4, mission4)
    env4.jobs[jid] = {"status": "succeeded"}
    # 5 "continue"+JOB-WAIT turns then propose_done
    env4.relay.script = [
        ("claude", ev_under, "continue", msg, 60_000),
        ("claude", ev_under, "continue", msg, 60_000),
        ("claude", ev_under, "continue", msg, 60_000),
        ("claude", ev_under, "continue", msg, 60_000),
        ("claude", ev_under, "continue", msg, 60_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    result4, sup4 = run_mission(env4, mission4)
    assert result4 == "idle"
    for i in range(1, 5):
        assert env4.relay.launches[i]["parent"] is not None
        assert env4.relay.launches[i]["task"].startswith("[relay-continuity resume")
    assert env4.relay.launches[5]["parent"] is None
    assert "[Durable handoff summary]" in env4.relay.launches[5]["task"]


def test_spec_277_turn_context_tokens_and_decisions_from_real_fixtures(tmp_path: Path) -> None:
    over_turn = FIXTURES / "claude_context_over_cap"
    under_turn = FIXTURES / "claude_context_under_cap"
    codex_turn = FIXTURES / "codex_context_cumulative"

    tokens_over = rc.turn_context_tokens(over_turn)
    tokens_under = rc.turn_context_tokens(under_turn)
    tokens_codex = rc.turn_context_tokens(codex_turn)

    # 2 + 1020 + 198706 = 199_728
    assert tokens_over == 199_728
    assert tokens_over > rc.RESUME_CONTEXT_CAP_TOKENS
    # 2 + 209 + 60189 = 60_400
    assert tokens_under == 60_400
    assert tokens_under <= rc.RESUME_CONTEXT_CAP_TOKENS
    # Criterion 2: Codex only has cumulative turn usage, so return None for its cap
    assert tokens_codex is None

    # Criterion 3: TurnReport.context_used_tokens is filled from metadata.context_used_tokens
    rep_over = rc.classify_turn(over_turn)
    assert rep_over.context_used_tokens == 1583217
    rep_under = rc.classify_turn(under_turn)
    assert rep_under.context_used_tokens == 1080361
    rep_codex = rc.classify_turn(codex_turn)
    assert rep_codex.context_used_tokens == 2901816

    # Codex fixture event usage has exact measured split totaling 2901816
    codex_events = [json.loads(line) for line in (codex_turn / "output.jsonl").read_text().splitlines()]
    completed_event = next(e for e in codex_events if e.get("type") == "turn.completed")
    assert completed_event["usage"]["input_tokens"] == 2891987
    assert completed_event["usage"]["output_tokens"] == 9829
    assert completed_event["usage"]["input_tokens"] + completed_event["usage"]["output_tokens"] == 2901816

    # Top-level fallback when metadata is absent (older state files)
    legacy_turn = tmp_path / "legacy_turn"
    legacy_turn.mkdir(parents=True)
    (legacy_turn / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "completed", "context_used_tokens": 123456}))
    (legacy_turn / "output.jsonl").write_text("")
    rep_legacy = rc.classify_turn(legacy_turn)
    assert rep_legacy.context_used_tokens == 123456


def test_spec_277_missing_final_usage_starts_fresh_safely(tmp_path: Path) -> None:
    """When the final Claude assistant call lacks usage, do not return an earlier call's

    count (which could allow an over-cap turn to resume); return UNMEASURABLE_CONTEXT_TOKENS
    so supervisor starts fresh safely."""
    jid = "j-20261113T120000Z-111111"
    msg = f"RELAY_STATUS continue\nJOB-WAIT: {jid}"

    turn = tmp_path / "missing_final_usage"
    turn.mkdir(parents=True)
    events = [
        {"subtype": "init", "type": "system"},
        # Earlier call has small usage under cap
        {"type": "assistant", "message": {
            "content": [{"type": "text", "text": "earlier call"}],
            "usage": {"input_tokens": 40_000, "cache_creation_input_tokens": 5_000, "cache_read_input_tokens": 5_000},
        }},
        {"message": {"content": [{"is_error": False, "type": "tool_result"}]}, "type": "user"},
        # Final call lacks usage entirely
        {"type": "assistant", "message": {
            "content": [{"type": "text", "text": msg}],
        }},
        claude_result("ok"),
    ]
    (turn / "output.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (turn / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))

    tokens = rc.turn_context_tokens(turn)
    assert tokens == rc.UNMEASURABLE_CONTEXT_TOKENS
    assert tokens > rc.RESUME_CONTEXT_CAP_TOKENS

    # Verify supervisor starts fresh context when running this turn
    env = Env(tmp_path / "mission_missing_usage")
    m = mission_def("missing final usage")
    start_mission(env, m)
    env.jobs[jid] = {"status": "succeeded"}
    env.relay.script = [
        ("claude", events, "continue", msg, None),
        ("claude", SUCCESS, "propose_done"),
    ]
    res, _ = run_mission(env, m)
    assert res == "idle"
    # Fresh context forced because tokens is sentinel > cap, never resumed on stale earlier usage
    assert env.relay.launches[1]["parent"] is None
    assert "[Durable handoff summary]" in env.relay.launches[1]["task"]
    assert "resume decision (wake): last-call context unmeasurable; fresh" in env.logs
    assert "resume decision (launch): last-call context unmeasurable; fresh" in env.logs


def test_spec_277_malformed_usage_starts_fresh_without_raising(tmp_path: Path) -> None:
    """Non-numeric, boolean, negative or malformed usage must not raise TypeError

    or crash the supervisor; returns UNMEASURABLE_CONTEXT_TOKENS to fail safe."""
    malformed_cases = [
        {"input_tokens": "invalid"},
        {"input_tokens": True},
        {"input_tokens": False},
        {"input_tokens": -100},
        {"input_tokens": 50_000, "cache_creation_input_tokens": "bad"},
        {"input_tokens": 50_000, "cache_creation_input_tokens": True},
        {"input_tokens": 50_000, "cache_read_input_tokens": -500},
        {"input_tokens": 50_000, "cache_read_input_tokens": False},
        "not_a_dict",
        [],
        {"other_key": 100},  # missing input_tokens
    ]

    for i, bad_usage in enumerate(malformed_cases):
        case_dir = tmp_path / f"case_{i}"
        case_dir.mkdir(parents=True)
        event = {"type": "assistant", "message": {"content": [{"type": "text", "text": "bad"}]}}
        if isinstance(bad_usage, dict):
            event["message"]["usage"] = bad_usage
        else:
            event["usage"] = bad_usage
        (case_dir / "output.jsonl").write_text(json.dumps(event) + "\n")
        (case_dir / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))

        # Must not raise TypeError, must return sentinel
        tokens = rc.turn_context_tokens(case_dir)
        assert tokens == rc.UNMEASURABLE_CONTEXT_TOKENS, f"case {i}: {bad_usage}"
        assert tokens > rc.RESUME_CONTEXT_CAP_TOKENS


def test_spec_277_nested_and_top_level_usage_shapes(tmp_path: Path) -> None:
    """Usage may be nested under message.usage (Claude Code default) or top-level event.usage."""
    # 1. Nested in message
    nested_dir = tmp_path / "nested"
    nested_dir.mkdir(parents=True)
    nested_ev = {"type": "assistant", "message": {
        "content": [{"type": "text", "text": "nested"}],
        "usage": {"input_tokens": 45_000, "cache_creation_input_tokens": 5_000, "cache_read_input_tokens": 10_000},
    }}
    (nested_dir / "output.jsonl").write_text(json.dumps(nested_ev) + "\n")
    (nested_dir / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))
    assert rc.turn_context_tokens(nested_dir) == 60_000

    # 2. Top-level usage
    top_dir = tmp_path / "top_level"
    top_dir.mkdir(parents=True)
    top_ev = {
        "type": "assistant",
        "usage": {"input_tokens": 45_000, "cache_creation_input_tokens": 5_000, "cache_read_input_tokens": 10_000},
        "message": {"content": [{"type": "text", "text": "top"}]},
    }
    (top_dir / "output.jsonl").write_text(json.dumps(top_ev) + "\n")
    (top_dir / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))
    assert rc.turn_context_tokens(top_dir) == 60_000


def test_spec_277_codex_remains_none_while_unmeasurable_claude_starts_fresh(tmp_path: Path) -> None:
    """Explicitly distinguish unmeasurable Claude (which starts fresh) from Codex

    (which returns None per spec and resumes within MAX_SESSION_RESUMES)."""
    # Claude turn whose final assistant call lacks usage: unmeasurable -> starts fresh
    claude_unmeas = tmp_path / "claude_unmeas"
    claude_unmeas.mkdir(parents=True)
    (claude_unmeas / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))
    ev = {"type": "assistant", "message": {"content": [{"type": "text", "text": "continue"}]}}
    (claude_unmeas / "output.jsonl").write_text(json.dumps(ev) + "\n")
    assert rc.turn_context_tokens(claude_unmeas) == rc.UNMEASURABLE_CONTEXT_TOKENS

    # Codex turn: returns None per spec even when events are completed
    codex_turn = tmp_path / "codex_turn"
    codex_turn.mkdir(parents=True)
    (codex_turn / "state.json").write_text(json.dumps({"agent_key": "codex", "status": "continue"}))
    (codex_turn / "output.jsonl").write_text('{"type": "thread.started"}\n{"type": "turn.completed"}\n')
    assert rc.turn_context_tokens(codex_turn) is None


def test_spec_277_claude_over_cap_starts_fresh_under_cap_resumes(tmp_path: Path) -> None:
    jid = "j-20261113T120000Z-111111"
    msg = f"RELAY_STATUS continue\nJOB-WAIT: {jid}"

    # Over cap copied fixture: next turn starts fresh context
    env_over = Env(tmp_path / "over")
    m_over = mission_def("over cap real fixture")
    start_mission(env_over, m_over)
    env_over.jobs[jid] = {"status": "succeeded"}
    over_events = [json.loads(line) for line in (FIXTURES / "claude_context_over_cap" / "output.jsonl").read_text().splitlines()]
    env_over.relay.script = [
        ("claude", over_events, "continue", msg, 1_583_217),
        ("claude", SUCCESS, "propose_done"),
    ]
    res_over, _ = run_mission(env_over, m_over)
    assert res_over == "idle"
    assert env_over.relay.launches[1]["parent"] is None
    assert "[Durable handoff summary]" in env_over.relay.launches[1]["task"]
    assert "resume decision (wake): last-call context 199728 tokens; fresh" in env_over.logs
    assert "resume decision (launch): last-call context 199728 tokens; fresh" in env_over.logs

    # Under cap copied fixture: next turn resumes
    env_under = Env(tmp_path / "under")
    m_under = mission_def("under cap real fixture")
    start_mission(env_under, m_under)
    env_under.jobs[jid] = {"status": "succeeded"}
    under_events = [json.loads(line) for line in (FIXTURES / "claude_context_under_cap" / "output.jsonl").read_text().splitlines()]
    env_under.relay.script = [
        ("claude", under_events, "continue", msg, 1_080_361),
        ("claude", SUCCESS, "propose_done"),
    ]
    res_under, _ = run_mission(env_under, m_under)
    assert res_under == "idle"
    assert env_under.relay.launches[1]["parent"] is not None
    assert "External wait satisfied:" in env_under.relay.launches[1]["task"]
    assert "resume decision (wake): last-call context 60400 tokens; resume" in env_under.logs
    assert "resume decision (launch): last-call context 60400 tokens; resume" in env_under.logs


def test_spec_277_codex_never_triggers_cap_from_cumulative_usage(tmp_path: Path) -> None:
    jid = "j-20261113T120000Z-111111"
    msg = f"RELAY_STATUS continue\nJOB-WAIT: {jid}"

    env = Env(tmp_path / "codex_cumulative")
    m = mission_def("codex cumulative")
    start_mission(env, m)
    env.jobs[jid] = {"status": "succeeded"}
    codex_events = [json.loads(line) for line in (FIXTURES / "codex_context_cumulative" / "output.jsonl").read_text().splitlines()]
    # Codex has cumulative usage of 2_901_816 tokens (way above 150_000 cap)
    env.relay.script = [
        ("codex", codex_events, "continue", msg, 2_901_816),
        ("codex", CODEX_SUCCESS, "propose_done"),
    ]
    res, _ = run_mission(env, m)
    assert res == "idle"
    # Resumes because turn_context_tokens returns None for Codex, never cumulative usage
    assert env.relay.launches[1]["parent"] is not None
    assert "External wait satisfied:" in env.relay.launches[1]["task"]
    assert "resume decision (wake): last-call context unmeasured; resume" in env.logs
    assert "resume decision (launch): last-call context unmeasured; resume" in env.logs


def test_spec_277_resume_decision_logging_causal(tmp_path: Path) -> None:
    """Causal test verifying that context size measurements strictly control

    the logged decision and context outcome at both decision sites (wake and launch),
    without leaking private prompt content."""
    jid = "j-20261113T120000Z-111111"
    msg = f"RELAY_STATUS continue\nJOB-WAIT: {jid}"

    def make_claude_events(last_tokens: int) -> list[dict[str, Any]]:
        return [
            {"subtype": "init", "type": "system"},
            {"type": "assistant", "message": {
                "content": [{"type": "text", "text": msg}],
                "usage": {"input_tokens": last_tokens, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
            }},
            claude_result("ok"),
        ]

    # 1. Exactly at cap (150_000) -> resumes at wake and launch
    env_cap = Env(tmp_path / "at_cap")
    m_cap = mission_def("mission at cap tokens")
    start_mission(env_cap, m_cap)
    env_cap.jobs[jid] = {"status": "succeeded"}
    env_cap.relay.script = [
        ("claude", make_claude_events(rc.RESUME_CONTEXT_CAP_TOKENS), "continue", msg, 500_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    res_cap, _ = run_mission(env_cap, m_cap)
    assert res_cap == "idle"
    assert env_cap.relay.launches[1]["parent"] is not None
    assert f"resume decision (wake): last-call context {rc.RESUME_CONTEXT_CAP_TOKENS} tokens; resume" in env_cap.logs
    assert f"resume decision (launch): last-call context {rc.RESUME_CONTEXT_CAP_TOKENS} tokens; resume" in env_cap.logs

    # 2. 1 token over cap (150_001) -> fresh context at wake and launch
    env_over = Env(tmp_path / "just_over_cap")
    m_over = mission_def("mission over cap tokens")
    start_mission(env_over, m_over)
    env_over.jobs[jid] = {"status": "succeeded"}
    env_over.relay.script = [
        ("claude", make_claude_events(rc.RESUME_CONTEXT_CAP_TOKENS + 1), "continue", msg, 500_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    res_over, _ = run_mission(env_over, m_over)
    assert res_over == "idle"
    assert env_over.relay.launches[1]["parent"] is None
    assert f"resume decision (wake): last-call context {rc.RESUME_CONTEXT_CAP_TOKENS + 1} tokens; fresh" in env_over.logs
    assert f"resume decision (launch): last-call context {rc.RESUME_CONTEXT_CAP_TOKENS + 1} tokens; fresh" in env_over.logs

    # 3. Unmeasurable context -> fresh context at wake and launch
    env_unmeas = Env(tmp_path / "unmeasurable")
    m_unmeas = mission_def("mission unmeasurable usage")
    start_mission(env_unmeas, m_unmeas)
    env_unmeas.jobs[jid] = {"status": "succeeded"}
    unmeas_wake_events = [
        {"subtype": "init", "type": "system"},
        {"type": "assistant", "message": {
            "content": [{"type": "text", "text": msg}],
            "usage": {"input_tokens": "malformed"},
        }},
        claude_result("ok"),
    ]
    env_unmeas.relay.script = [
        ("claude", unmeas_wake_events, "continue", msg, 500_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    res_unmeas, _ = run_mission(env_unmeas, m_unmeas)
    assert res_unmeas == "idle"
    assert env_unmeas.relay.launches[1]["parent"] is None
    assert "resume decision (wake): last-call context unmeasurable; fresh" in env_unmeas.logs
    assert "resume decision (launch): last-call context unmeasurable; fresh" in env_unmeas.logs

    # 4. Direct launch site without wake (e.g. transient retry)
    # Under cap retry resumes
    env_retry_under = Env(tmp_path / "retry_under")
    m_retry_under = mission_def("transient retry under cap")
    start_mission(env_retry_under, m_retry_under)
    env_retry_under.relay.script = [
        ("claude", make_claude_events(60_400), "transient", "network timeout", 500_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    res_retry_under, _ = run_mission(env_retry_under, m_retry_under)
    assert res_retry_under == "idle"
    assert env_retry_under.relay.launches[1]["parent"] is not None
    assert "resume decision (launch): last-call context 60400 tokens; resume" in env_retry_under.logs

    # Over cap retry starts fresh
    env_retry_over = Env(tmp_path / "retry_over")
    m_retry_over = mission_def("transient retry over cap")
    start_mission(env_retry_over, m_retry_over)
    env_retry_over.relay.script = [
        ("claude", make_claude_events(199_728), "transient", "network timeout", 500_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    res_retry_over, _ = run_mission(env_retry_over, m_retry_over)
    assert res_retry_over == "idle"
    assert env_retry_over.relay.launches[1]["parent"] is None
    assert "resume decision (launch): last-call context 199728 tokens; fresh" in env_retry_over.logs

    # Unmeasurable retry starts fresh
    env_retry_unmeas = Env(tmp_path / "retry_unmeas")
    m_retry_unmeas = mission_def("transient retry unmeasurable")
    start_mission(env_retry_unmeas, m_retry_unmeas)
    unmeas_retry_events = [
        {"subtype": "init", "type": "system"},
        {"type": "assistant", "message": {
            "content": [{"type": "text", "text": "retry me"}],
            "usage": {"input_tokens": "invalid"},
        }},
        claude_result("ok"),
    ]
    env_retry_unmeas.relay.script = [
        ("claude", unmeas_retry_events, "transient", "network timeout", 500_000),
        ("claude", SUCCESS, "propose_done"),
    ]
    res_retry_unmeas, _ = run_mission(env_retry_unmeas, m_retry_unmeas)
    assert res_retry_unmeas == "idle"
    assert env_retry_unmeas.relay.launches[1]["parent"] is None
    assert "resume decision (launch): last-call context unmeasurable; fresh" in env_retry_unmeas.logs

    # 5. Strict content isolation: verify no prompt text or file path appears in resume decision logs
    all_logs = env_cap.logs + env_over.logs + env_unmeas.logs + env_retry_under.logs + env_retry_over.logs + env_retry_unmeas.logs
    decision_logs = [log for log in all_logs if log.startswith("resume decision")]
    assert len(decision_logs) >= 9
    for log in decision_logs:
        assert "mission" not in log
        assert "task" not in log
        assert "http" not in log
        assert "/" not in log
        assert "\\" not in log


def test_spec_277_last_assistant_call_defines_context_size(tmp_path: Path) -> None:
    turn = tmp_path / "multi_assistant_turn"
    turn.mkdir(parents=True)
    events = [
        {"subtype": "init", "type": "system"},
        {"type": "assistant", "message": {
            "content": [{"type": "text", "text": "step 1"}],
            "usage": {"input_tokens": 20_000, "cache_creation_input_tokens": 5_000, "cache_read_input_tokens": 10_000},
        }},
        {"message": {"content": [{"is_error": False, "type": "tool_result"}]}, "type": "user"},
        {"type": "assistant", "message": {
            "content": [{"type": "text", "text": "step 2"}],
            "usage": {"input_tokens": 60_000, "cache_creation_input_tokens": 10_000, "cache_read_input_tokens": 20_000},
        }},
        {"message": {"content": [{"is_error": False, "type": "tool_result"}]}, "type": "user"},
        {"type": "assistant", "message": {
            "content": [{"type": "text", "text": "step 3 final call"}],
            "usage": {"input_tokens": 90_000, "cache_creation_input_tokens": 15_000, "cache_read_input_tokens": 30_000},
        }},
        claude_result("done"),
    ]
    (turn / "output.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (turn / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "completed"}))

    tokens = rc.turn_context_tokens(turn)
    # Last call was step 3: 90_000 + 15_000 + 30_000 = 135_000
    assert tokens == 135_000


def test_provider_change_and_native_agents_force_fresh_context(tmp_path: Path) -> None:
    jid = "j-20261113T120000Z-111111"
    msg = f"RELAY_STATUS continue\nJOB-WAIT: {jid}"

    # Provider switch from claude to codex forces parent = None
    env1 = Env(tmp_path / "switch")
    mission1 = mission_def("switch agent")
    start_mission(env1, mission1)
    env1.jobs[jid] = {"status": "succeeded"}
    env1.relay.readings = room(env1, "codex")
    env1.head(SUCCESS, agent="claude")
    sup1 = env1.supervisor()
    sup1.mission = mission1
    sup1.state = env1.store.load()
    sup1.state["head_session"] = HEAD
    sup1.state["agent"] = "claude"
    sup1.state["cooldowns"]["claude"] = {"until": rc.iso(env1.clock.now() + timedelta(hours=2)), "reason": "quota"}
    sup1.save()
    turn_dir = env1.relay.sessions_dir() / HEAD / "turns" / "turn-001"
    (turn_dir / "last-message.txt").write_text(msg, encoding="utf-8")
    (turn_dir / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))
    env1.relay.script = [("codex", CODEX_SUCCESS, "propose_done")]
    result1 = sup1.run(HEAD)
    assert result1 == "idle"
    assert env1.relay.launches[0]["agent"] == "codex"
    assert env1.relay.launches[0]["parent"] is None

    # Native agent (argon) forces parent = None
    env2 = Env(tmp_path / "native")
    mission2 = mission_def("native agent")
    start_mission(env2, mission2)
    env2.jobs[jid] = {"status": "succeeded"}
    env2.relay.argon_limits = lambda agent: {"windows": [{"used_percent": 10}]} if agent == "argon" else None

    ra = rc.relay_argon
    argon_ev = [
        {"event": "init", "conversation_id": "c1", "init": {"model": ra.MODEL}},
        {"event": "step_update", "step_update": {"step_index": 2, "state": "ACTIVE", "conversation_id": "c1",
         "step_type": "tool", "tool_name": "read_file", "tool_info": {"parameters": {"Path": "/tmp/test"}}}},
        {"event": "step_update", "step_update": {"step_index": 2, "state": "DONE", "conversation_id": "c1",
         "step_type": "tool", "tool_name": "read_file", "tool_info": {"parameters": {"Path": "/tmp/test"}}}},
        {"event": "result", "result": {"conversation_id": "c1", "status": "SUCCESS", "response": msg}},
    ]
    meta = {"schema": "argon-coordinator.v1", "launched": True, "exit_code": 0, "quota": [], "reason": None, "model": ra.MODEL}

    turn_dir2 = env2.relay.sessions_dir() / HEAD / "turns" / "turn-001"
    turn_dir2.mkdir(parents=True, exist_ok=True)
    (turn_dir2 / "last-message.txt").write_text(msg, encoding="utf-8")
    (turn_dir2 / "state.json").write_text(json.dumps({"agent_key": "argon", "status": "continue"}))
    (turn_dir2 / "output.jsonl").write_text("".join(json.dumps(e) + "\n" for e in argon_ev))
    (turn_dir2 / "native-result.json").write_text(json.dumps(meta))
    pin_to_t0(turn_dir2)

    sup2 = env2.supervisor()
    sup2.mission = mission2
    sup2.state = env2.store.load()
    sup2.state["head_session"] = HEAD
    sup2.state["agent"] = "argon"
    sup2.save()
    env2.relay.script = [("argon", argon_ev, "propose_done")]
    result2 = sup2.run(HEAD)
    assert result2 == "idle"
    assert len(env2.relay.launches) == 1
    assert env2.relay.launches[0]["agent"] == "argon"
    assert env2.relay.launches[0]["parent"] is None


def test_wait_persists_across_restart_and_honors_stop(tmp_path: Path) -> None:
    jid = "j-20261113T120000Z-111111"
    env = Env(tmp_path)
    mission = mission_def("wait persists")
    start_mission(env, mission)
    env.jobs[jid] = {"status": "running"}

    msg = f"RELAY_STATUS continue\nJOB-WAIT: {jid}"
    env.head(SUCCESS, agent="claude")
    turn_dir = env.relay.sessions_dir() / HEAD / "turns" / "turn-001"
    (turn_dir / "last-message.txt").write_text(msg, encoding="utf-8")
    (turn_dir / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))

    sup = env.supervisor()
    sup.mission = mission
    sup.state["mission"] = {"id": mission["id"], "next": 0, "total": 1, "done": []}

    # Request stop before running
    env.store.stop_path.write_text("stop requested")
    res = sup.run(HEAD)
    assert res == "stopped"
    assert sup.state["phase"] == "stopped"
    assert sup.state["wait"] is not None
    assert sup.state["wait"]["jobs"] == [jid]
    # No new launch occurred
    assert len(env.relay.launches) == 0

    # Restart: clear stop, job is still running, stop again while waiting
    env.store.stop_path.unlink()

    def dynamic_job(job_id: str) -> dict[str, Any] | None:
        if env.clock.now() > T0 + timedelta(seconds=20):
            return {"status": "succeeded"}
        return {"status": "running"}

    env.host.job_status = dynamic_job
    env.relay.script = [("claude", SUCCESS, "propose_done")]

    sup2 = env.supervisor()
    sup2.mission = mission
    res2 = sup2.run(HEAD)
    assert res2 == "idle"
    assert len(env.relay.launches) == 1
    assert "External wait satisfied:" in env.relay.launches[0]["task"]


def test_side_effect_holds_preempt_external_waits(tmp_path: Path) -> None:
    jid = "j-20261113T120000Z-111111"
    msg = f"RELAY_STATUS continue\nJOB-WAIT: {jid}"

    # Part A: gate hold (output_unparseable) preempts wait
    env_a = Env(tmp_path / "a")
    mission_a = mission_def("gate hold preempts")
    start_mission(env_a, mission_a)
    env_a.head(SUCCESS, agent="claude")
    turn_a = env_a.relay.sessions_dir() / HEAD / "turns" / "turn-001"
    (turn_a / "last-message.txt").write_text(msg, encoding="utf-8")
    (turn_a / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))
    (turn_a / "output.jsonl").write_text("{bad json\n")
    sup_a = env_a.supervisor()
    sup_a.mission = mission_a
    sup_a.state["mission"] = {"id": mission_a["id"], "next": 0, "total": 1, "done": []}
    res_a = sup_a.run(HEAD)
    assert res_a == "held"
    assert sup_a.state["hold"]["reason"] == "output_unparseable"
    assert sup_a.state["wait"] is None

    # Part B: effects_uncertain (unresolved push) preempts wait
    env_b = Env(tmp_path / "b")
    mission_b = mission_def("effects uncertain preempts")
    start_mission(env_b, mission_b)
    env_b.head([IN_FLIGHT["git push"], *SUCCESS], agent="claude")
    turn_b = env_b.relay.sessions_dir() / HEAD / "turns" / "turn-001"
    (turn_b / "last-message.txt").write_text(msg, encoding="utf-8")
    (turn_b / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "continue"}))
    sup_b = env_b.supervisor()
    sup_b.mission = mission_b
    sup_b.state["mission"] = {"id": mission_b["id"], "next": 0, "total": 1, "done": []}
    res_b = sup_b.run(HEAD)
    assert res_b == "held"
    assert sup_b.state["hold"]["reason"] == "effects_uncertain"
    assert sup_b.state["wait"] is None


def test_default_pr_ci_status_ruleset_and_fallback(tmp_path: Path) -> None:
    head = "a" * 40
    pr_json = json.dumps({
        "state": "OPEN",
        "headRefOid": head,
        "baseRefName": "main",
        "statusCheckRollup": [
            {"name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"name": "test", "status": "IN_PROGRESS", "conclusion": ""},
        ],
    })

    # Case 1: ruleset provides required checks
    ruleset_json = json.dumps([
        {
            "type": "required_status_checks",
            "parameters": {
                "required_status_checks": [
                    {"context": "build"},
                    "test",
                ],
            },
        },
    ])

    def mock_run_ruleset(cmd: list[str], **kwargs: Any) -> tuple[int, str]:
        if cmd[:3] == ["gh", "pr", "view"]:
            return 0, pr_json
        if cmd[:4] == ["gh", "api", "repos/:owner/:repo/rules/branches/main"]:
            return 0, ruleset_json
        return 1, "not found"

    res = rc.default_pr_ci_status(tmp_path, 42, head, run=mock_run_ruleset)
    assert not res.get("unreadable")
    assert res["required_checks"] == ["build", "test"]
    assert res["observed_head"] == head
    assert res["base_ref"] == "main"

    # Case 2: ruleset fails, branch protection fallback provides required checks
    prot_json = json.dumps({
        "contexts": ["lint"],
        "checks": [{"context": "backend"}],
        "enforcement_level": "non_admins",
    })

    def mock_run_fallback(cmd: list[str], **kwargs: Any) -> tuple[int, str]:
        if cmd[:3] == ["gh", "pr", "view"]:
            return 0, pr_json
        if cmd[:4] == ["gh", "api", "repos/:owner/:repo/rules/branches/main"]:
            return 1, "404 Not Found"
        if cmd[:4] == ["gh", "api", "repos/:owner/:repo/branches/main/protection/required_status_checks"]:
            return 0, prot_json
        return 1, "not found"

    res_fb = rc.default_pr_ci_status(tmp_path, 42, head, run=mock_run_fallback)
    assert not res_fb.get("unreadable")
    assert res_fb["required_checks"] == ["backend", "lint"]

    # Case 3: both surfaces fail or yield empty required checks -> fails closed
    def mock_run_fail_closed(cmd: list[str], **kwargs: Any) -> tuple[int, str]:
        if cmd[:3] == ["gh", "pr", "view"]:
            return 0, pr_json
        return 1, "404 Not Found"

    res_fc = rc.default_pr_ci_status(tmp_path, 42, head, run=mock_run_fail_closed)
    assert res_fc == {"unreadable": True}

    # Case 4: PR view fails -> fails closed
    def mock_run_pr_fail(cmd: list[str], **kwargs: Any) -> tuple[int, str]:
        return 1, "error"

    res_pf = rc.default_pr_ci_status(tmp_path, 42, head, run=mock_run_pr_fail)
    assert res_pf == {"unreadable": True}

    # Case 5: PR view JSON has no headRefOid -> fails closed
    pr_json_no_head = json.dumps({
        "state": "OPEN",
        "baseRefName": "main",
        "statusCheckRollup": [
            {"name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"},
        ],
    })

    def mock_run_no_head(cmd: list[str], **kwargs: Any) -> tuple[int, str]:
        if cmd[:3] == ["gh", "pr", "view"]:
            return 0, pr_json_no_head
        if cmd[:4] == ["gh", "api", "repos/:owner/:repo/rules/branches/main"]:
            return 0, ruleset_json
        return 1, "not found"

    res_nh = rc.default_pr_ci_status(tmp_path, 42, head, run=mock_run_no_head)
    assert res_nh == {"unreadable": True}


def test_status_context_ci_checks(tmp_path: Path) -> None:
    head = "a" * 40

    def make_mock(rollup: list[dict[str, Any]]) -> rc.Runner:
        pr_json = json.dumps({
            "state": "OPEN",
            "headRefOid": head,
            "baseRefName": "main",
            "statusCheckRollup": rollup,
        })
        ruleset_json = json.dumps([
            {
                "type": "required_status_checks",
                "parameters": {
                    "required_status_checks": [
                        {"context": "ci/jenkins"},
                    ]
                },
            },
        ])

        def mock_run(cmd: list[str], **kwargs: Any) -> tuple[int, str]:
            if cmd[:3] == ["gh", "pr", "view"]:
                return 0, pr_json
            if cmd[:4] == ["gh", "api", "repos/:owner/:repo/rules/branches/main"]:
                return 0, ruleset_json
            return 1, "not found"

        return mock_run

    # 1. Success case: SUCCESS state maps to completed success
    runner_success = make_mock([{"context": "ci/jenkins", "state": "SUCCESS"}])
    res_success = rc.default_pr_ci_status(tmp_path, 42, head, run=runner_success)
    assert not res_success.get("unreadable")
    assert res_success["checks"] == [{"name": "ci/jenkins", "status": "success", "conclusion": "success"}]
    assert rc.evaluate_pr_ci(res_success, head, 0.0) == ("completed", "success")

    # 2. Failure case: FAILURE state maps to failure
    runner_failure = make_mock([{"context": "ci/jenkins", "state": "FAILURE"}])
    res_failure = rc.default_pr_ci_status(tmp_path, 42, head, run=runner_failure)
    assert not res_failure.get("unreadable")
    assert res_failure["checks"] == [{"name": "ci/jenkins", "status": "failure", "conclusion": "failure"}]
    assert rc.evaluate_pr_ci(res_failure, head, 0.0) == ("immediate_wake", "check_failed")

    # 3. Error case: ERROR state maps to failure (error in CI_FAILURE_CONCLUSIONS)
    runner_error = make_mock([{"context": "ci/jenkins", "state": "ERROR"}])
    res_error = rc.default_pr_ci_status(tmp_path, 42, head, run=runner_error)
    assert not res_error.get("unreadable")
    assert res_error["checks"] == [{"name": "ci/jenkins", "status": "error", "conclusion": "error"}]
    assert rc.evaluate_pr_ci(res_error, head, 0.0) == ("immediate_wake", "check_failed")

    # 4. Pending cases: PENDING / EXPECTED state stays pending
    runner_pending = make_mock([{"context": "ci/jenkins", "state": "PENDING"}])
    res_pending = rc.default_pr_ci_status(tmp_path, 42, head, run=runner_pending)
    assert not res_pending.get("unreadable")
    assert res_pending["checks"] == [{"name": "ci/jenkins", "status": "pending", "conclusion": "pending"}]
    assert rc.evaluate_pr_ci(res_pending, head, 0.0) == ("pending", "in_progress")

    runner_expected = make_mock([{"context": "ci/jenkins", "state": "EXPECTED"}])
    res_expected = rc.default_pr_ci_status(tmp_path, 42, head, run=runner_expected)
    assert not res_expected.get("unreadable")
    assert res_expected["checks"] == [{"name": "ci/jenkins", "status": "expected", "conclusion": "expected"}]
    assert rc.evaluate_pr_ci(res_expected, head, 0.0) == ("pending", "in_progress")


def test_evaluate_pr_ci_acceptance_criteria() -> None:
    head = "a" * 40
    # 1. unreadable input
    assert rc.evaluate_pr_ci({"unreadable": True}, head, 0.0) == ("unreadable", "remote_unreadable")
    assert rc.evaluate_pr_ci({}, head, 0.0) == ("unreadable", "remote_unreadable")
    # missing or empty required_checks fails closed
    empty_req = {"observed_head": head, "state": "open", "required_checks": [], "checks": []}
    assert rc.evaluate_pr_ci(empty_req, head, 0.0) == ("unreadable", "remote_unreadable")
    # missing or empty observed_head fails closed
    info_no_head = {
        "state": "open",
        "required_checks": ["backend"],
        "checks": [{"name": "backend", "status": "completed", "conclusion": "success"}],
    }
    assert rc.evaluate_pr_ci(info_no_head, head, 0.0) == ("unreadable", "remote_unreadable")
    info_empty_head = {
        "observed_head": "",
        "state": "open",
        "required_checks": ["backend"],
        "checks": [{"name": "backend", "status": "completed", "conclusion": "success"}],
    }
    assert rc.evaluate_pr_ci(info_empty_head, head, 0.0) == ("unreadable", "remote_unreadable")

    # 2. head changed -> immediate wake
    info_changed = {"observed_head": "b" * 40, "state": "open", "required_checks": ["backend"], "checks": []}
    assert rc.evaluate_pr_ci(info_changed, head, 0.0) == ("immediate_wake", "head_changed")

    # 3. PR closed / merged -> immediate wake
    info_closed = {"observed_head": head, "state": "closed", "required_checks": ["backend"], "checks": []}
    assert rc.evaluate_pr_ci(info_closed, head, 0.0) == ("immediate_wake", "pr_closed")
    info_merged = {"observed_head": head, "state": "merged", "required_checks": ["backend"], "checks": []}
    assert rc.evaluate_pr_ci(info_merged, head, 0.0) == ("immediate_wake", "pr_closed")

    # 4. Immediate wake on required check failure
    info_failed = {
        "observed_head": head,
        "state": "open",
        "required_checks": ["backend", "frontend"],
        "checks": [
            {"name": "backend", "status": "completed", "conclusion": "failure"},
            {"name": "frontend", "status": "in_progress", "conclusion": ""},
        ],
    }
    assert rc.evaluate_pr_ci(info_failed, head, 0.0) == ("immediate_wake", "check_failed")

    # 5. Non-required check failure does not fail if required checks pass
    info_non_req_failed = {
        "observed_head": head,
        "state": "open",
        "required_checks": ["backend"],
        "checks": [
            {"name": "backend", "status": "completed", "conclusion": "success"},
            {"name": "optional_check", "status": "completed", "conclusion": "failure"},
        ],
    }
    assert rc.evaluate_pr_ci(info_non_req_failed, head, 0.0) == ("completed", "success")

    # 6. Zero checks reported rule: 120s threshold
    info_zero = {"observed_head": head, "state": "open", "required_checks": ["backend"], "checks": []}
    assert rc.evaluate_pr_ci(info_zero, head, 60.0) == ("pending", "no_checks_reported")
    assert rc.evaluate_pr_ci(info_zero, head, 120.0) == ("immediate_wake", "no_checks_reported")
    assert rc.evaluate_pr_ci(info_zero, head, 150.0) == ("immediate_wake", "no_checks_reported")

    # 7. In progress pending
    info_running = {
        "observed_head": head,
        "state": "open",
        "required_checks": ["backend"],
        "checks": [{"name": "backend", "status": "in_progress", "conclusion": ""}],
    }
    assert rc.evaluate_pr_ci(info_running, head, 60.0) == ("pending", "in_progress")


def test_validate_state_spec_267_fields() -> None:
    state = rc.default_state()
    assert rc.validate_state(state) is None

    # resumes validation
    bad_resumes = {**state, "resumes": -1}
    assert rc.validate_state(bad_resumes) == "bad resumes"
    bad_resumes_bool = {**state, "resumes": True}
    assert rc.validate_state(bad_resumes_bool) == "bad resumes"
    valid_resumes = {**state, "resumes": 3}
    assert rc.validate_state(valid_resumes) is None

    # last_checkpoint_at validation
    bad_cp = {**state, "last_checkpoint_at": "not-a-timestamp"}
    assert rc.validate_state(bad_cp) == "bad last_checkpoint_at"
    valid_cp = {**state, "last_checkpoint_at": rc.iso(T0)}
    assert rc.validate_state(valid_cp) is None

    # wait validation
    bad_wait_empty = {**state, "wait": {"jobs": [], "ci": [], "started_at": rc.iso(T0)}}
    assert rc.validate_state(bad_wait_empty) == "bad wait record"
    bad_wait_job = {**state, "wait": {"jobs": ["invalid_job_id"], "ci": [], "started_at": rc.iso(T0)}}
    assert rc.validate_state(bad_wait_job) == "bad wait record"
    bad_wait_ci_sha = {**state, "wait": {"jobs": [], "ci": [{"pr": 1, "sha": "short"}], "started_at": rc.iso(T0)}}
    assert rc.validate_state(bad_wait_ci_sha) == "bad wait record"
    bad_wait_ci_pr = {**state, "wait": {"jobs": [], "ci": [{"pr": 0, "sha": "a" * 40}], "started_at": rc.iso(T0)}}
    assert rc.validate_state(bad_wait_ci_pr) == "bad wait record"
    bad_wait_ts = {**state, "wait": {"jobs": ["j-20261113T120000Z-111111"], "ci": [], "started_at": "bogus"}}
    assert rc.validate_state(bad_wait_ts) == "bad wait record"

    valid_wait = {
        **state,
        "wait": {
            "jobs": ["j-20261113T120000Z-111111"],
            "ci": [{"pr": 42, "sha": "a" * 40}],
            "started_at": rc.iso(T0),
            "last_job_poll": rc.iso(T0),
            "last_ci_poll": None,
        },
    }
    assert rc.validate_state(valid_wait) is None


# ---------------------------------------------------------------------------
# Spec 268: Bounded turns and provider failure handling


def test_relay_turn_wall_limit_terminates_process_group_and_settles(tmp_path: Path) -> None:
    """Criterion 1: Fake Relay turn running past wall limit is terminated with process group,
    reaped, settled as not successful with wall limit named in report, and leaves cooldowns unchanged."""
    signals_sent: list[tuple[int, int]] = []
    fake_pid = 42424

    class HungProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.returncode = None
            self.alive = True

        def poll(self) -> int | None:
            return None if self.alive else self.returncode

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

    hung = HungProc(fake_pid)

    def fake_killpg(pgid: int, sig: int) -> None:
        signals_sent.append((pgid, sig))
        if sig == signal.SIGKILL:
            hung.alive = False
            hung.returncode = -signal.SIGKILL
        elif sig == signal.SIGTERM:
            pass  # simulate hanging on SIGTERM

    sim_time = [0.0]

    def fake_clock() -> float:
        return sim_time[0]

    def fake_sleep(duration: float) -> None:
        sim_time[0] += duration

    adapter = rc.RelayAdapter(
        tmp_path,
        turn_wall=10.0,
        clock=fake_clock,
        sleep=fake_sleep,
        killpg=fake_killpg,
    )
    result = adapter.finish(hung)
    assert not result.raw_ok
    assert "turn wall limit (10s) exceeded" in result.diagnostics
    assert (fake_pid, signal.SIGTERM) in signals_sent
    assert (fake_pid, signal.SIGKILL) in signals_sent

    # Integration with Supervisor: verify settlement as unsuccessful, naming limit in report, cooldowns unchanged
    env = Env(tmp_path)
    env.host.relay.turn_wall = 10.0
    env.host.relay.clock = fake_clock
    env.host.relay.sleep = fake_sleep
    env.host.relay.killpg = fake_killpg
    hung2 = HungProc(fake_pid)
    launches: list[str] = []

    def hung_start(agent: str, parent: str | None, text: str, turns: int, **kw: Any) -> Any:
        launches.append(text)
        return hung2

    def hung_finish(proc: Any, timeout: float | None = None) -> rc.RunResult:
        return adapter.finish(hung2)

    env.relay.start = hung_start
    env.relay.finish = hung_finish
    sid = "20261018-000001-bbbbbb"
    t_dir = env.relay.sessions_dir() / sid / "turns" / "turn-001"
    t_dir.mkdir(parents=True)
    (t_dir / "state.json").write_text(json.dumps({"agent_key": "claude"}))
    (t_dir / "output.jsonl").write_text("")
    (t_dir / "prompt.md").write_text(f"## Task\n[relay-continuity attempt {env.store.root.name}]\ntask")

    env.relay.find_by_nonce = lambda nonce, since: sid
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.perm["v"]
    report = sup._launch("claude", "[relay-continuity attempt {nonce}]\ntask", None)
    assert isinstance(report, rc.TurnReport)
    assert report.outcome != "success"
    assert "turn wall limit" in report.detail.lower()
    assert sup.state["cooldowns"] == {}
    assert "Your turn has a hard limit of 60 minutes." in launches[0]


def test_relay_turn_wall_limit_forces_non_success_even_if_success_terminal_written(tmp_path: Path) -> None:
    """Finding P1: Even if the turn wrote a success terminal before hanging, settlement must force
    a non-success outcome while preserving effect reconciliation."""
    fake_pid = 43434

    class HungProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.returncode = None
            self.alive = True

        def poll(self) -> int | None:
            return None if self.alive else self.returncode

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

    hung = HungProc(fake_pid)
    sim_time = [0.0]

    def fake_clock() -> float:
        return sim_time[0]

    def fake_sleep(duration: float) -> None:
        sim_time[0] += duration

    def fake_killpg(pgid: int, sig: int) -> None:
        if sig == signal.SIGKILL:
            hung.alive = False
            hung.returncode = -signal.SIGKILL

    adapter = rc.RelayAdapter(
        tmp_path,
        turn_wall=10.0,
        clock=fake_clock,
        sleep=fake_sleep,
        killpg=fake_killpg,
    )

    env = Env(tmp_path)
    env.host.relay.turn_wall = 10.0
    env.host.relay.clock = fake_clock
    env.host.relay.sleep = fake_sleep
    env.host.relay.killpg = fake_killpg

    def hung_start(agent: str, parent: str | None, text: str, turns: int, **kw: Any) -> Any:
        return hung

    def hung_finish(proc: Any, timeout: float | None = None) -> rc.RunResult:
        return adapter.finish(hung)

    env.relay.start = hung_start
    env.relay.finish = hung_finish
    sid = "20261018-000002-cccccc"
    t_dir = env.relay.sessions_dir() / sid / "turns" / "turn-001"
    t_dir.mkdir(parents=True)
    (t_dir / "state.json").write_text(json.dumps({"agent_key": "claude"}))
    events = [
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "call_1", "name": "bash", "input": {"command": "echo done"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "call_1", "content": "done"}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "call_2", "name": "bash", "input": {"command": "sleep 100"}}]}},
        {"type": "result", "is_error": False, "terminal_reason": "completed"},
    ]
    (t_dir / "output.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")
    (t_dir / "prompt.md").write_text(f"## Task\n[relay-continuity attempt {env.store.root.name}]\ntask")

    env.relay.find_by_nonce = lambda nonce, since: sid
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.perm["v"]
    report = sup._launch("claude", "[relay-continuity attempt {nonce}]\ntask", None)
    assert isinstance(report, rc.TurnReport)
    assert report.outcome != "success"
    assert "turn wall limit" in report.detail.lower()
    # Preserves effect reconciliation: call_1 was completed, call_2 was in flight
    assert any(c.id == "call_1" for c in report.effects)
    assert any(c.id == "call_2" for c in report.in_flight)
    # Cooldowns untouched
    assert sup.state["cooldowns"] == {}
    # Journal records non-success outcome with reconciled effects
    settle_events = [j for j in journal(env) if j.get("event") == "settle"]
    assert len(settle_events) == 1
    assert settle_events[0]["outcome"] != "success"
    assert len(settle_events[0]["effects"]) == 1
    assert len(settle_events[0]["in_flight"]) == 1


def test_relay_turn_wall_limit_kills_surviving_process_group_after_leader_exits(tmp_path: Path) -> None:
    """Finding P1: Process group can survive timeout if leader exits on SIGTERM while child remains.
    SIGKILL must be sent to surviving group members even when the leader is dead."""
    fake_pid = 55555
    signals_sent: list[tuple[int, int]] = []
    leader_alive = [True]
    child_alive = [True]

    class LeaderProc:
        def __init__(self, pid: int) -> None:
            self.pid = pid
            self.returncode = None

        def poll(self) -> int | None:
            return None if leader_alive[0] else (self.returncode or 0)

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode or 0

    proc = LeaderProc(fake_pid)
    sim_time = [0.0]

    def fake_clock() -> float:
        return sim_time[0]

    def fake_sleep(duration: float) -> None:
        sim_time[0] += duration

    def fake_killpg(pgid: int, sig: int) -> None:
        signals_sent.append((pgid, sig))
        if sig == 0:
            if not leader_alive[0] and not child_alive[0]:
                raise ProcessLookupError("No such process group")
            return
        if sig == signal.SIGTERM:
            # Simulate leader exiting on SIGTERM, but child surviving
            leader_alive[0] = False
            proc.returncode = -signal.SIGTERM
        elif sig == signal.SIGKILL:
            child_alive[0] = False
            leader_alive[0] = False
            proc.returncode = -signal.SIGKILL

    adapter = rc.RelayAdapter(
        tmp_path,
        turn_wall=10.0,
        clock=fake_clock,
        sleep=fake_sleep,
        killpg=fake_killpg,
    )
    result = adapter.finish(proc)
    assert not result.raw_ok
    assert "turn wall limit (10s) exceeded" in result.diagnostics
    assert (fake_pid, signal.SIGTERM) in signals_sent
    # SIGKILL must be sent to the group to terminate surviving child
    assert (fake_pid, signal.SIGKILL) in signals_sent
    assert not child_alive[0]


def test_pre_launch_reachable_probe_waiting_and_single_ledger_finding(tmp_path: Path) -> None:
    """Criterion 2: Failing Host.reachable makes _launch return 'waiting' with attempts, pending,
    counters and cooldowns unchanged and nothing passed to relay.start; repeated failing probes write
    one ledger finding; once probe succeeds launch proceeds."""
    env = Env(tmp_path, [("claude", SUCCESS)])
    reachable_status = [False]
    env.host.reachable = lambda: reachable_status[0]

    sup = env.supervisor()
    sup.state["permissions_digest"] = env.perm["v"]
    # First failing probe
    res1 = sup._launch("claude", "[relay-continuity attempt {nonce}]\ntask", None)
    assert res1 == "waiting"
    assert sup.attempts == 0
    assert sup.state["pending"] is None
    assert sup.state["cooldowns"] == {}
    assert sup.state["counters"]["consecutive_failures"] == 0
    assert len(env.relay.launches) == 0
    findings1 = [t for k, t in env.ledger if k == "finding" and "probe failed" in t]
    assert len(findings1) == 1

    # Second failing probe across supervisor restart (repeated failure during outage)
    sup2 = env.supervisor()
    sup2.state = env.store.load()
    res2 = sup2._launch("claude", "[relay-continuity attempt {nonce}]\ntask", None)
    assert res2 == "waiting"
    assert sup2.attempts == 0
    assert sup2.state["pending"] is None
    assert len(env.relay.launches) == 0
    # Exactly one ledger finding per outage
    findings2 = [t for k, t in env.ledger if k == "finding" and "probe failed" in t]
    assert len(findings2) == 1

    # Network recovers: probe succeeds (resets outage state)
    reachable_status[0] = True
    res3 = sup2._launch("claude", "[relay-continuity attempt {nonce}]\ntask", None)
    assert res3 != "waiting"
    assert sup2.attempts == 1
    assert len(env.relay.launches) == 1

    # After recovery, a new outage writes a finding
    reachable_status[0] = False
    sup3 = env.supervisor()
    sup3.state = env.store.load()
    res4 = sup3._launch("claude", "[relay-continuity attempt {nonce}]\ntask", None)
    assert res4 == "waiting"
    findings3 = [t for k, t in env.ledger if k == "finding" and "probe failed" in t]
    assert len(findings3) == 2


def test_auth_failure_writes_single_question_with_two_options_and_cooldown_until_none(tmp_path: Path) -> None:
    """Criterion 3: An 'auth' outcome writes exactly one ledger question whose text
    parse_open_questions accepts with two options, records a cooldown with until: None and source: 'auth',
    and no further question or retry follows on later decisions, restarts or polls."""
    obs_spec = importlib.util.spec_from_file_location("relay_observe", SCRIPT.parent / "relay_observe.py")
    assert obs_spec and obs_spec.loader
    obs = importlib.util.module_from_spec(obs_spec)
    obs_spec.loader.exec_module(obs)

    env = Env(tmp_path, [("any", SUCCESS)])
    entries: list[dict[str, Any]] = []

    def fake_ledger(kind: str, text: str) -> str:
        qid = f"L{env.clock.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2)}"
        entry = {"id": qid, "kind": kind, "text": text, "ts": rc.iso(env.clock.now())}
        entries.append(entry)
        env.ledger.append((kind, text))
        return qid

    env.host.ledger = fake_ledger
    env.host.read_ledger = lambda: list(entries)

    events = [claude_result("Invalid API key · Please run /login", error=True, status=401)]
    env.head(events)
    result, sup = env.run()
    assert result == "idle"

    cooldown = sup.state["cooldowns"]["claude"]
    assert cooldown["reason"] == "auth"
    assert cooldown["until"] is None
    assert cooldown["source"] == "auth"
    qid = cooldown["question"]
    assert qid is not None

    # Check the question with parse_open_questions
    q_entries = [e for e in entries if e["kind"] == "question" and e["id"] == qid]
    assert len(q_entries) == 1
    parsed = obs.parse_open_questions(q_entries)
    assert len(parsed) == 1
    opts = parsed[0]["options"]
    assert len(opts) == 2
    assert opts[0]["index"] == 1
    assert opts[0]["recommended"] is True
    assert opts[1]["index"] == 2
    assert opts[1]["recommended"] is False

    # Deduplication: later decision/set_cooldown produces no new question
    rep = rc.TurnReport(outcome="auth", agent="claude", detail="unauthorized", turn_id="t1")
    sup.set_cooldown("claude", rep)
    assert len([e for e in entries if e["kind"] == "question"]) == 1

    # Restart produces no new question and no retry of claude
    sup2 = rc.Supervisor(env.store, env.host, env.limits)
    sup2.state = env.store.load()
    assert not sup2.available("claude")
    assert len([e for e in entries if e["kind"] == "question"]) == 1


def test_clearing_auth_cooldown_by_decision_or_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Criterion 4: Maintainer answer 1 to that question makes agent available again; answer 2 or other text
    leaves it excluded; release --clear-cooldown clears it; limits reading with room does not."""
    env = Env(tmp_path)
    qid = "L20261018080000-q001"
    sup = env.supervisor()
    sup.state["cooldowns"]["claude"] = {
        "until": None, "source": "auth", "reason": "auth", "since": rc.iso(T0), "turn": "turn-1", "question": qid,
    }
    env.store.save(sup.state, T0)

    # 1. Limits reading with room does NOT clear auth cooldown
    env.relay.readings = room(env, "claude")
    assert not sup.available("claude")
    assert "claude" in sup.state["cooldowns"]

    # 2. Answer 2 leaves it excluded
    ledger_entries = [
        {"id": "L20261018080500-d001", "kind": "decision", "status": "accepted",
         "text": f"Maintainer answer to question {qid} (via slack): 2 - Mantieni escluso",
         "supersedes": [qid]},
    ]
    env.host.read_ledger = lambda: list(ledger_entries)
    assert not sup.available("claude")
    assert "claude" in sup.state["cooldowns"]

    # 3. Answer with other text leaves it excluded
    ledger_entries = [
        {"id": "L20261018080500-d001", "kind": "decision", "status": "accepted",
         "text": f"Maintainer answer to question {qid} (via slack): altro - non so",
         "supersedes": [qid]},
    ]
    assert not sup.available("claude")
    assert "claude" in sup.state["cooldowns"]

    # 4. Answer 1 clears cooldown and makes agent available
    ledger_entries = [
        {"id": "L20261018080500-d002", "kind": "decision", "status": "accepted",
         "text": f"Maintainer answer to question {qid} (via slack): 1 - Ho ripristinato l'accesso",
         "supersedes": [qid]},
    ]
    assert not sup.available("claude")
    env.host.read_relay_texts = lambda: [("human", ledger_entries[0]["text"])]
    assert sup.available("claude")
    assert "claude" not in sup.state["cooldowns"]

    # 5. release --clear-cooldown claude clears it
    sup.state["cooldowns"]["claude"] = {
        "until": None, "source": "auth", "reason": "auth", "since": rc.iso(T0), "turn": "turn-1", "question": qid,
    }
    env.store.save(sup.state, T0)
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(env.store.root))
    monkeypatch.setattr(rc, "make_host", lambda repo: env.host)
    monkeypatch.setattr(rc, "repo_root", lambda: env.repo)
    env.host.read_ledger = lambda: []  # no decision
    assert rc.main(["release", "--clear-cooldown", "claude", "--note", "manual clear"]) == 0
    sup2 = env.supervisor()
    sup2.state = env.store.load()
    assert "claude" not in sup2.state["cooldowns"]


def test_fresh_reading_ends_limits_or_message_cooldown_for_relay_and_native(tmp_path: Path) -> None:
    """Criterion 5: A future 'limits' or 'message' cooldown with a fresh reading showing room and
    newer than 'since' makes the agent available and drops the cooldown, for a Relay agent and for a native agent."""
    env = Env(tmp_path)
    sup = env.supervisor()
    cooldown_since = T0 - timedelta(minutes=10)
    cooldown_until = T0 + timedelta(hours=4)
    as_of = T0 - timedelta(minutes=5)

    # 1. Relay agent with limits cooldown
    sup.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.readings = lambda: {
        "claude": reading("claude", 5.0, T0 + timedelta(days=1), as_of),
        "codex": reading("codex", 10.0, T0 + timedelta(days=1), as_of),
    }
    assert sup.available("claude")
    assert "claude" not in sup.state["cooldowns"]
    assert sup.state["counters"]["reading_clear_claude"] == 1
    findings = [t for k, t in env.ledger if k == "finding" and "cleared limits cooldown for claude" in t]
    assert len(findings) == 1

    # 2. Relay agent with message cooldown
    sup.state["cooldowns"]["codex"] = {
        "until": rc.iso(cooldown_until), "source": "message", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    assert sup.available("codex")
    assert "codex" not in sup.state["cooldowns"]
    assert sup.state["counters"]["reading_clear_codex"] == 1

    # 3. Native agent with limits cooldown
    sup.state["cooldowns"]["argon"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.argon_limits = lambda agent: {
        "as_of": rc.iso(as_of),
        "windows": [{"used_percent": 15.0, "disabled": False, "resets_at": rc.iso(T0 + timedelta(days=1))}],
    } if agent == "argon" else None
    assert sup.available("argon")
    assert "argon" not in sup.state["cooldowns"]
    assert sup.state["counters"]["reading_clear_argon"] == 1


def test_stale_native_reading_does_not_clear_quota_cooldown(tmp_path: Path) -> None:
    """Finding P1: A day-old native reading newer than cooldown since must not clear a future cooldown;
    freshness (abs(now - as_of) <= reading_freshness) and plausibility checks must apply."""
    env = Env(tmp_path)
    sup = env.supervisor()
    # Cooldown recorded 2 days ago, valid until 4 hours in the future
    cooldown_since = T0 - timedelta(days=2)
    cooldown_until = T0 + timedelta(hours=4)
    # Reading from 1 day ago (newer than since, but 24 hours stale compared to now=T0)
    stale_as_of = T0 - timedelta(days=1)
    sup.state["cooldowns"]["argon"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.argon_limits = lambda agent: {
        "as_of": rc.iso(stale_as_of),
        "windows": [{"used_percent": 15.0, "disabled": False}],
    } if agent == "argon" else None

    assert not sup.available("argon")
    assert "argon" in sup.state["cooldowns"]
    assert sup.state["counters"].get("reading_clear_argon", 0) == 0


def test_reading_clear_only_once_until_successful_turn(tmp_path: Path) -> None:
    """Criterion 6: After a reading clear, a new quota failure records a cooldown that a further reading with
    room does not clear until a successful turn resets the counter."""
    env = Env(tmp_path)
    sup = env.supervisor()
    cooldown_since = T0 - timedelta(minutes=10)
    cooldown_until = T0 + timedelta(hours=4)
    as_of = T0 - timedelta(minutes=5)

    # First clear succeeds
    sup.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.readings = lambda: {"claude": reading("claude", 5.0, T0 + timedelta(days=1), as_of)}
    assert sup.available("claude")
    assert "claude" not in sup.state["cooldowns"]
    assert sup.state["counters"]["reading_clear_claude"] == 1

    # New quota failure occurs
    report_quota = rc.TurnReport(outcome="quota", agent="claude", detail="hit usage limit", reset_at=rc.iso(cooldown_until))
    sup.set_cooldown("claude", report_quota)
    assert "claude" in sup.state["cooldowns"]

    # Even with fresh reading with room, second clear does NOT happen
    as_of2 = T0 - timedelta(minutes=2)
    env.relay.readings = lambda: {"claude": reading("claude", 5.0, T0 + timedelta(days=1), as_of2)}
    assert not sup.available("claude")
    assert "claude" in sup.state["cooldowns"]

    # A successful turn resets the counter
    success_report = rc.TurnReport(outcome="success", agent="claude", detail="result ok")
    sup._decide(success_report, None)
    assert "reading_clear_claude" not in sup.state["counters"]

    # Now a third quota cooldown CAN be cleared by a reading with room
    cooldown_since3 = T0
    sup.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since3),
    }
    as_of3 = T0 + timedelta(minutes=1)
    env.clock.sleep(120)
    sup._reading = None
    env.relay.readings = lambda: {"claude": reading("claude", 5.0, T0 + timedelta(days=1), as_of3)}
    assert sup.available("claude")
    assert "claude" not in sup.state["cooldowns"]
    assert sup.state["counters"]["reading_clear_claude"] == 1


def test_reading_clear_boundaries_estimate_manual_stale_missing_unparseable_exhausted(tmp_path: Path) -> None:
    """Criterion 7: estimate and manual cooldowns are not cleared by a reading with room;
    stale, missing, unparseable and exhausted readings leave limits and message cooldowns intact."""
    env = Env(tmp_path)
    cooldown_since = T0 - timedelta(minutes=10)
    cooldown_until = T0 + timedelta(hours=4)
    as_of = T0 - timedelta(minutes=5)

    def good_readings() -> dict[str, Any]:
        return {"claude": reading("claude", 5.0, T0 + timedelta(days=1), as_of)}

    # 1. estimate cooldown not cleared by reading with room
    sup1 = env.supervisor()
    sup1.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "estimate", "reason": "transient", "since": rc.iso(cooldown_since),
    }
    env.relay.readings = good_readings
    assert not sup1.available("claude")
    assert sup1.state["cooldowns"]["claude"]["source"] == "estimate"

    # 2. manual cooldown not cleared by reading with room
    sup2 = env.supervisor()
    sup2.state["cooldowns"]["claude"] = {
        "until": None, "source": "manual", "reason": "spend_limit", "since": rc.iso(cooldown_since),
    }
    env.relay.readings = good_readings
    assert not sup2.available("claude")
    assert sup2.state["cooldowns"]["claude"]["source"] == "manual"

    # 3. stale reading (as_of <= since) leaves limits cooldown intact
    sup3 = env.supervisor()
    sup3.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    stale_as_of = cooldown_since - timedelta(minutes=1)
    env.relay.readings = lambda: {"claude": reading("claude", 5.0, T0 + timedelta(days=1), stale_as_of)}
    assert not sup3.available("claude")
    assert "claude" in sup3.state["cooldowns"]

    # 4. missing reading leaves limits cooldown intact
    sup4 = env.supervisor()
    sup4.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.readings = lambda: {}
    assert not sup4.available("claude")
    assert "claude" in sup4.state["cooldowns"]

    # 5. unparseable reading leaves limits cooldown intact
    sup5 = env.supervisor()
    sup5.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.readings = lambda: {"claude": {"status": "error", "windows": "bad"}}
    assert not sup5.available("claude")
    assert "claude" in sup5.state["cooldowns"]

    # 6. exhausted reading (>= 99.5% used) leaves limits cooldown intact
    sup6 = env.supervisor()
    sup6.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.readings = lambda: {"claude": reading("claude", 100.0, T0 + timedelta(hours=2), as_of)}
    assert not sup6.available("claude")
    assert "claude" in sup6.state["cooldowns"]

    # 7. missing native reading leaves limits cooldown intact
    sup7 = env.supervisor()
    sup7.state["cooldowns"]["argon"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.argon_limits = lambda agent: None
    assert not sup7.available("argon")
    assert "argon" in sup7.state["cooldowns"]

    # 8. unparseable native reading leaves limits cooldown intact
    sup8 = env.supervisor()
    sup8.state["cooldowns"]["argon"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.argon_limits = lambda agent: {"as_of": rc.iso(as_of), "windows": "bad"}
    assert not sup8.available("argon")
    assert "argon" in sup8.state["cooldowns"]

    # 9. exhausted native reading leaves limits cooldown intact
    sup9 = env.supervisor()
    sup9.state["cooldowns"]["argon"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.relay.argon_limits = lambda agent: {
        "as_of": rc.iso(as_of),
        "windows": [{"used_percent": 100.0, "disabled": False}],
    }
    assert not sup9.available("argon")
    assert "argon" in sup9.state["cooldowns"]


def test_auth_failure_diagnostic_secret_never_enters_question_or_notification(tmp_path: Path) -> None:
    """A secret in auth failure diagnostics never enters the recorded ledger question or outbound notification."""
    env = Env(tmp_path)
    entries: list[dict[str, Any]] = []

    def fake_ledger(kind: str, text: str) -> str:
        qid = f"L{env.clock.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2)}"
        entry = {"id": qid, "kind": kind, "text": text, "ts": rc.iso(env.clock.now())}
        entries.append(entry)
        env.ledger.append((kind, text))
        return qid

    env.host.ledger = fake_ledger
    secret = "sk-test-secret-deadbeef0011"
    raw_diagnostic = f"401 Unauthorized: token={secret} in /var/secrets/key.json"
    rep = rc.TurnReport(outcome="auth", agent="claude", detail=raw_diagnostic, turn_id="t-auth-sec")
    sup = env.supervisor()
    sup.set_cooldown("claude", rep)

    # 1. Proving the secret-like diagnostic content never enters the recorded question
    q_entries = [e for e in entries if e["kind"] == "question"]
    assert len(q_entries) == 1
    question_text = q_entries[0]["text"]
    assert secret not in question_text
    assert "token=" not in question_text
    assert "/var/secrets" not in question_text
    assert "Autenticazione fallita per l'agente claude" in question_text

    # 2. Proving it never enters outbound notification
    assert len(env.sent) == 1
    assert not any(secret in msg for msg in env.sent)

    # 3. Proving outbound question delivery via relay_observe never carries the secret
    obs_spec = importlib.util.spec_from_file_location("relay_observe", SCRIPT.parent / "relay_observe.py")
    assert obs_spec and obs_spec.loader
    obs = importlib.util.module_from_spec(obs_spec)
    obs_spec.loader.exec_module(obs)

    parsed = obs.parse_open_questions(q_entries)
    assert len(parsed) == 1
    outbound = obs.question_text(parsed[0])
    assert secret not in outbound
    opts = parsed[0]["options"]
    assert len(opts) == 2
    assert opts[0]["index"] == 1
    assert opts[0]["recommended"] is True
    assert opts[1]["index"] == 2
    assert opts[1]["recommended"] is False


def test_timed_out_turn_stopped_during_reap_stays_crash_on_restart(tmp_path: Path) -> None:
    """When a turn times out and stop arrives during _reap, restart recovery still settles it as a timed-out crash."""
    env = Env(tmp_path)
    sid = "20261018-090000-to0001"
    session_dir = env.relay.sessions_dir() / sid

    def fake_start(agent: str, parent: str | None, text: str, turns: Any, **kw: Any) -> Any:
        # Include the nonce in prompt.md so find_by_nonce can adopt it on restart
        write_turn(session_dir, [*SUCCESS], agent=agent, prompt=relay_prompt(text))
        return FakeProc(4242)

    def fake_finish(proc: Any, timeout: float | None = None) -> rc.RunResult:
        return rc.RunResult(
            session_id=sid, exit_code=124, raw_ok=False,
            diagnostics="turn exceeded wall limit (3600s); process group terminated",
            timed_out=True,
        )

    env.relay.start = fake_start  # type: ignore[method-assign]
    env.relay.finish = fake_finish  # type: ignore[method-assign]

    # Stop arrives while _reap is waiting on a surviving child
    def failing_reap() -> list[str]:
        env.store.stop_path.write_text("stop\n", encoding="utf-8")
        raise RuntimeError("child still alive")

    env.host.reap = failing_reap
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    prev_rep = rc.TurnReport(outcome="crash", agent="claude", detail="prev", turn_id="t0")
    res = sup._launch("claude", "[relay-continuity attempt {nonce}]\ndo task", prev_rep)
    assert res == "stopped"
    assert sup.state["pending"] is not None
    assert sup.state["pending"].get("timed_out") is True

    # Restart supervisor: process is now gone, _resolve_pending adopts the pending attempt
    env.store.stop_path.unlink(missing_ok=True)
    env.host.pid_alive = lambda pid, start=None: False
    env.host.reap = lambda: []
    sup2 = rc.Supervisor(env.store, env.host, env.limits)
    sup2.state = env.store.load()
    resolved = sup2._resolve_pending()
    assert isinstance(resolved, rc.TurnReport)
    assert resolved.outcome == "crash"
    assert "wall limit" in resolved.detail


def test_malformed_negative_or_nan_quota_reading_never_clears_cooldown(tmp_path: Path) -> None:
    """Negative, >100, or NaN used_percent in a Relay or native reading never clears a quota cooldown."""
    env = Env(tmp_path)
    cooldown_since = T0 - timedelta(minutes=10)
    cooldown_until = T0 + timedelta(hours=4)
    as_of = T0 - timedelta(minutes=2)

    for bad_used in (-5.0, 105.0, float("nan"), float("inf"), float("-inf"), 10**400, -10**400):
        sup = env.supervisor()
        sup.state["cooldowns"]["claude"] = {
            "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
        }
        env.relay.readings = lambda u=bad_used: {"claude": reading("claude", u, T0 + timedelta(days=1), as_of)}
        assert not sup.available("claude")
        assert "claude" in sup.state["cooldowns"]

        sup_n = env.supervisor()
        sup_n.state["cooldowns"]["argon"] = {
            "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
        }
        env.relay.argon_limits = lambda agent, u=bad_used: {
            "as_of": rc.iso(as_of),
            "windows": [{"used_percent": u, "disabled": False}],
        }
        assert not sup_n.available("argon")
        assert "argon" in sup_n.state["cooldowns"]


def test_reading_clear_counter_survives_new_chain_and_unrelated_release(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """reading_clear_<agent> is preserved across new-chain initialization and unrelated release commands."""
    env = Env(tmp_path)
    cooldown_since = T0 - timedelta(minutes=10)
    cooldown_until = T0 + timedelta(hours=4)
    as_of = T0 - timedelta(minutes=2)

    sup = env.supervisor()
    sup.state["counters"]["reading_clear_claude"] = 1
    sup.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    env.store.save(sup.state, T0)

    # New-chain initialization in run() preserves reading_clear_claude
    write_turn(env.relay.sessions_dir() / "20261018-090000-newchn", [*SUCCESS], agent="codex")
    sup_chain = rc.Supervisor(env.store, env.host, env.limits)
    assert sup_chain.run("20261018-090000-newchn") == "idle"
    assert sup_chain.state["counters"].get("reading_clear_claude") == 1
    env.relay.readings = lambda: {"claude": reading("claude", 5.0, T0 + timedelta(days=1), as_of)}
    assert not sup_chain.available("claude")

    # Unrelated release preserves reading_clear_claude unless --clear-cooldown claude is passed
    sup_chain.state["phase"] = "held"
    sup_chain.state["hold"] = {"reason": "effects_uncertain", "at": rc.iso(T0), "attempt": 1, "turn": "t1"}
    env.store.save(sup_chain.state, T0)
    monkeypatch.setattr(rc, "control_root", lambda: tmp_path / "control")
    monkeypatch.setattr(rc, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(rc, "make_host", lambda repo, relay_env=None: env.host)
    assert rc.main(["release", "--note", "reviewed", "--clear-cooldown", "codex"]) == 0
    reloaded = env.store.load()
    assert reloaded["counters"].get("reading_clear_claude") == 1

    # Explicit --clear-cooldown claude clears both cooldown and reading_clear_claude
    reloaded["phase"] = "held"
    reloaded["hold"] = {"reason": "effects_uncertain", "at": rc.iso(T0), "attempt": 1, "turn": "t1"}
    env.store.save(reloaded, T0)
    assert rc.main(["release", "--note", "cleared claude", "--clear-cooldown", "claude"]) == 0
    reloaded2 = env.store.load()
    assert "reading_clear_claude" not in reloaded2["counters"]


def test_empty_turn_with_auth_diagnostic_records_auth_cooldown_and_question(tmp_path: Path) -> None:
    """An empty-output turn classified as auth from stderr/diagnostics records an auth cooldown and question instead of holding on output_missing."""
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    entries: list[dict[str, Any]] = []

    def fake_ledger(kind: str, text: str) -> str:
        qid = f"L{env.clock.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2)}"
        entries.append({"id": qid, "kind": kind, "text": text, "ts": rc.iso(env.clock.now())})
        env.ledger.append((kind, text))
        return qid

    env.host.ledger = fake_ledger
    turn = env.relay.sessions_dir() / HEAD / "turns" / "turn-001"
    turn.mkdir(parents=True, exist_ok=True)
    (turn / "output.jsonl").write_text("", encoding="utf-8")
    (turn / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "error"}), encoding="utf-8")
    (turn / "stderr.log").write_text("HTTP 401 Unauthorized: Invalid API key\n", encoding="utf-8")
    pin_to_t0(turn)

    result, sup = env.run()
    assert result == "idle"
    assert sup.state["hold"] is None
    assert "claude" in sup.state["cooldowns"]
    assert sup.state["cooldowns"]["claude"]["source"] == "auth"
    q_entries = [e for e in entries if e["kind"] == "question"]
    assert len(q_entries) == 1
    assert "output empty; runner reported an authentication failure" in q_entries[0]["text"]



def test_choose_ranks_using_refreshed_reading_when_cooldown_clears(tmp_path: Path) -> None:
    """When available() refreshes a cached reading older than a cooldown, _choose ranks with the refreshed room."""
    env = Env(tmp_path)
    cooldown_since = T0 - timedelta(minutes=5)
    cooldown_until = T0 + timedelta(hours=4)
    stale_as_of = cooldown_since - timedelta(minutes=1)
    fresh_as_of = T0 - timedelta(minutes=1)

    sup = env.supervisor()
    # Current is argon, which is unavailable so _choose evaluates remaining = ["claude"]
    sup.state["cooldowns"]["argon"] = {
        "until": rc.iso(cooldown_until), "source": "estimate", "reason": "transient", "since": rc.iso(cooldown_since),
    }
    sup.state["cooldowns"]["claude"] = {
        "until": rc.iso(cooldown_until), "source": "limits", "reason": "quota", "since": rc.iso(cooldown_since),
    }
    # Pre-seed a cached reading for claude that was fetched 1 min ago, with as_of older than cooldown_since
    # and showing 95% used (5% free room, below min_free_percent=10%).
    sup._reading = {"claude": reading("claude", 95.0, T0 + timedelta(days=1), stale_as_of)}
    sup._reading_at = T0 - timedelta(seconds=30)

    # Fresh fetch returns a reading newer than cooldown_since with 80% free room (20% used).
    env.relay.readings = lambda: {"claude": reading("claude", 20.0, T0 + timedelta(days=1), fresh_as_of)}
    chosen = sup._choose("argon")
    assert chosen == "claude"
    assert "claude" not in sup.state["cooldowns"]


def test_auth_failure_saves_cooldown_before_ledger_and_never_asks_twice_on_restart(tmp_path: Path) -> None:
    """If the owner crashes right after appending the auth question, the auth cooldown is already on disk so restart does not ask again."""
    env = Env(tmp_path)
    questions_asked: list[str] = []

    def crashing_ledger(kind: str, text: str) -> str:
        if kind == "question":
            questions_asked.append(text)
            on_disk = env.store.load()
            assert on_disk["cooldowns"].get("claude", {}).get("source") == "auth"
            raise SystemExit("simulated crash right after ledger append")
        return "L1"

    env.host.ledger = crashing_ledger
    env.head([claude_result("Invalid API key · Please run /login", error=True, status=401)])

    sup1 = env.supervisor()
    with pytest.raises(SystemExit):
        sup1.run(HEAD)
    assert len(questions_asked) == 1

    # Now restart with a normal ledger and codex succeeding; no second question is written for claude
    env.relay.script.append(("codex", CODEX_SUCCESS))
    env.host.ledger = lambda kind, text: (questions_asked.append(text) if kind == "question" else None) or "L2"
    sup2 = rc.Supervisor(env.store, env.host, env.limits)
    assert sup2.run(HEAD) == "idle"
    assert len(questions_asked) == 1


def test_adopted_pending_turn_enforces_wall_limit_on_restart(tmp_path: Path) -> None:
    """An adopted pending turn that exceeds turn_wall during _resolve_pending terminates its process group (even when
    the leader exits on SIGTERM while a group member survives), calls _reap, and settles as timed_out."""
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.limits = rc.Limits(turn_wall=120.0, min_free_percent=10.0)
    signals: list[tuple[int, int]] = []
    leader_alive = [True]
    group_alive = [True]
    reap_called = [0]

    def fake_killpg(pgid: int, sig: int) -> None:
        if sig == 0:
            if not group_alive[0]:
                raise ProcessLookupError
            return
        signals.append((pgid, sig))
        if sig == signal.SIGTERM:
            # Leader exits on SIGTERM, but a child in the process group survives until SIGKILL
            leader_alive[0] = False
        elif sig == signal.SIGKILL:
            group_alive[0] = False

    def fake_reap() -> list[str]:
        reap_called[0] += 1
        return ["stray_child"]

    env.relay.killpg = fake_killpg
    env.host.pid_alive = lambda pid, start: leader_alive[0]
    env.host.reap = fake_reap

    nonce = "rc-20261018T080000Z-deadbeef"
    sess_dir = env.relay.sessions_dir() / "20261018-080000-adopted"
    write_turn(
        sess_dir,
        [claude_result("completed before timeout check", error=False, status=200)],
        agent="claude",
        prompt=relay_prompt(f"[relay-continuity attempt {nonce}]\ndo work"),
        status="ok",
    )

    state = rc.default_state()
    state.update({
        "phase": "running", "head_session": HEAD, "chain": [HEAD], "agent": "claude",
        "permissions_digest": env.host.permissions_digest(), "permissions_pinned": True,
        "pending": {
            "nonce": nonce, "agent": "claude", "parent": HEAD,
            "started_at": rc.iso(T0), "pid": 42424, "pid_start": 999,
            "fingerprint": "", "attempt": 1,
        },
    })
    env.store.save(state, T0)
    env.store.journal({"event": "launch", "nonce": nonce, "agent": "claude", "parent": HEAD,
                       "started_at": rc.iso(T0), "pid": 42424, "pid_start": 999, "attempt": 1})

    sup = rc.Supervisor(env.store, env.host, env.limits)
    assert sup.run(HEAD) == "idle"
    assert (42424, signal.SIGTERM) in signals
    assert (42424, signal.SIGKILL) in signals
    assert reap_called[0] >= 1
    assert "claude" not in sup.state["cooldowns"]


# ---------------------------------------------------------------------------
# Spec 274: Supervisor state keys default on load


def test_pre267_mission_state_fixture_loads_and_serves(tmp_path: Path) -> None:
    fixture_path = FIXTURES / "pre267_mission_state.json"
    assert fixture_path.is_file()

    # Load the fixture via Store(tmp) (copy to tmp/state.json):
    # loads, wait None, resumes 0, last_checkpoint_at None, parked_turns [], network_outage False
    store = rc.Store(tmp_path)
    shutil.copyfile(fixture_path, store.state_path)
    state = store.load()
    assert state["wait"] is None
    assert state["resumes"] == 0
    assert state["last_checkpoint_at"] is None
    assert state["parked_turns"] == []
    assert state["network_outage"] is False
    assert set(rc.ADDED_STATE_KEYS) <= set(rc.default_state())

    # A state with "resumes": "x" still raises StateCorrupt
    corrupt_state = json.loads(fixture_path.read_text(encoding="utf-8"))
    corrupt_state["resumes"] = "x"
    store.state_path.write_text(json.dumps(corrupt_state), encoding="utf-8")
    with pytest.raises(rc.StateCorrupt):
        store.load()

    # With the fixture as a mission store (copy into the missions layout used by existing serve_step tests,
    # with a matching mission definition of total 1, completed) serve_step does not return a corrupt: outcome.
    root = tmp_path / "control"
    mid = "m-20261001T000000Z-aaaaaa"
    mdef = mission_def("task1", mid=mid)
    _write_mission(root, mdef)
    mstore = rc.mission_store(root, mid)
    mstore.root.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(fixture_path, mstore.state_path)
    outcome = rc.serve_step(root, lambda *_: pytest.fail("should not execute"), conflicts=lambda: [])
    assert not outcome.startswith("corrupt:")


def test_command_watch_logs_and_deduplicates_corrupt_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "continuity"
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(rc, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(rc, "load_observe", lambda: type("Obs", (), {
        "snapshot": lambda *a: {}, "observe_step": lambda *a, **kw: None
    })())
    monkeypatch.setattr(rc, "mission_sessions", lambda root: set())
    monkeypatch.setattr(rc, "watch_once", lambda *a, **kw: None)

    watch_dir = root / "watch"
    watch_dir.mkdir(parents=True, exist_ok=True)
    (watch_dir / "state.json").write_text("{not json", encoding="utf-8")
    (root / "state.json").write_text("{not json", encoding="utf-8")

    iterations = 0

    def fake_sleep(_: float) -> None:
        nonlocal iterations
        iterations += 1
        if iterations >= 2:
            os.kill(os.getpid(), signal.SIGINT)

    monkeypatch.setattr(rc.time, "sleep", fake_sleep)

    args = rc.argparse.Namespace(digest_hours=2, no_notify=True, once=False, interval=1)
    res = rc.command_watch(args)
    assert res == 0

    err = capsys.readouterr().err
    assert "watch: state corrupt" in err
    assert "supervisor: state corrupt" in err
    assert "; using defaults" in err
    assert err.count("watch: state corrupt") == 1
    assert err.count("supervisor: state corrupt") == 1


def test_isolated_entrypoint_from_other_cwd(tmp_path: Path) -> None:
    """Spec 265: python3 -I scripts/relay_continuity.py --help works from an unrelated working directory."""
    proc = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--help"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr
    assert "usage: relay_continuity.py" in proc.stdout
    for subcmd in ("run", "serve", "watch", "status", "roadmap"):
        sub = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), subcmd, "--help"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert sub.returncode == 0, f"{subcmd}: {sub.stderr}"


# ---------------------------------------------------------------------------
# Spec 306: Coordinator token usage per settled turn


def test_spec_306_classify_turn_claude_model_usage(tmp_path: Path) -> None:
    events = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "Starting work"}]}},
        {
            "type": "result",
            "is_error": False,
            "terminal_reason": "completed",
            "modelUsage": {
                "claude-opus-5-5": {
                    "inputTokens": 164,
                    "outputTokens": 33200,
                    "thinkingTokens": 5526,
                    "cacheReadInputTokens": 7811592,
                    "cacheCreationInputTokens": 130244,
                },
                "claude-haiku-5-5": {
                    "inputTokens": 20,
                    "outputTokens": 50,
                    "cacheReadInputTokens": 1000,
                    "cacheCreationInputTokens": 0,
                },
            },
            "usage": {
                "input_tokens": 10,
                "output_tokens": 10,
            },
        },
    ]
    turn = write_turn(tmp_path / "claude_mu", events, agent="claude")
    report = rc.classify_turn(turn)
    assert report.outcome == "success"
    # Sum across models: inputTokens: 164 + 20 = 184, outputTokens: 33200 + 50 = 33250
    # cache: (7811592 + 130244) + 1000 = 7942836
    # total: 184 + 33250 + 7942836 = 7976270
    assert report.usage == {
        "input_tokens": 184,
        "output_tokens": 33250,
        "cache_tokens": 7942836,
        "total_tokens": 7976270,
    }


def test_spec_306_classify_turn_claude_terminal_usage(tmp_path: Path) -> None:
    events = [
        {
            "type": "result",
            "is_error": False,
            "terminal_reason": "completed",
            "modelUsage": {},  # empty modelUsage falls back to terminal usage
            "usage": {
                "input_tokens": 150,
                "output_tokens": 45,
                "cache_read_input_tokens": 1200,
                "cache_creation_input_tokens": 300,
            },
        },
    ]
    turn = write_turn(tmp_path / "claude_tu", events, agent="claude")
    report = rc.classify_turn(turn)
    assert report.outcome == "success"
    assert report.usage == {
        "input_tokens": 150,
        "output_tokens": 45,
        "cache_tokens": 1500,
        "total_tokens": 1695,
    }


def test_spec_306_classify_turn_claude_assistant_fallback(tmp_path: Path) -> None:
    events = [
        {
            "type": "assistant",
            "parent_tool_use_id": None,
            "usage": {
                "input_tokens": 100,
                "output_tokens": 25,
                "cache_read_input_tokens": 500,
                "cache_creation_input_tokens": 100,
            },
        },
        {
            "type": "assistant",
            "parent_tool_use_id": "p1",  # subagent call, should not be included when top-level exists
            "usage": {
                "input_tokens": 9999,
                "output_tokens": 9999,
            },
        },
        {
            "type": "assistant",
            "parent_tool_use_id": None,
            "message": {
                "id": "msg_01_stream",
                "usage": {
                    "input_tokens": 200,
                    "output_tokens": 10,
                    "cache_read_input_tokens": 600,
                    "cache_creation_input_tokens": 0,
                },
            },
        },
        {
            "type": "assistant",
            "parent_tool_use_id": None,
            "message": {
                "id": "msg_01_stream",  # repeated stream event for same message id, latest wins
                "usage": {
                    "input_tokens": 200,
                    "output_tokens": 50,
                    "cache_read_input_tokens": 600,
                    "cache_creation_input_tokens": 0,
                },
            },
        },
    ]
    turn = write_turn(tmp_path / "claude_ast", events, agent="claude")
    report = rc.classify_turn(turn)
    # top-level sum (deduplicated by message.id): input = 100 + 200 = 300, output = 25 + 50 = 75, cache = (500+100) + 600 = 1200
    assert report.usage == {
        "input_tokens": 300,
        "output_tokens": 75,
        "cache_tokens": 1200,
        "total_tokens": 1575,
    }


def test_spec_306_classify_turn_codex_usage(tmp_path: Path) -> None:
    events = [
        {"type": "item.completed", "item": {"id": "c1", "type": "command_execution", "command": "ls", "exit_code": 0}},
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 3128471,
                "cached_input_tokens": 3031936,
                "cache_write_input_tokens": 100,
                "output_tokens": 11475,
            },
        },
    ]
    turn = write_turn(tmp_path / "codex_turn", events, agent="codex")
    report = rc.classify_turn(turn)
    assert report.outcome == "success"
    # Codex: raw_in=3128471, cached=3031936 -> inp_tok = 96535
    # cache_tok = 3031936 + 100 = 3032036
    # out_tok = 11475
    # total = 96535 + 11475 + 3032036 = 3140046
    assert report.usage == {
        "input_tokens": 96535,
        "output_tokens": 11475,
        "cache_tokens": 3032036,
        "total_tokens": 3140046,
    }


def test_spec_306_classify_turn_native_usage(tmp_path: Path) -> None:
    events = [
        {"event": "init", "conversation_id": "conv-1", "init": {"model": rc.relay_argon.MODEL}},
        {
            "event": "result",
            "result": {
                "conversation_id": "conv-1",
                "status": "SUCCESS",
                "response": "Done with changes",
                "usage": {
                    "input_tokens": 51492,
                    "output_tokens": 4971,
                    "thinking_tokens": 0,
                    "cache_read_tokens": 580788,
                    "total_tokens": 56463,
                },
            },
        },
    ]
    meta = {"schema": "argon-coordinator.v1", "agent": "argon", "launched": True, "exit_code": 0,
            "quota": [], "reason": None, "model": rc.relay_argon.MODEL}
    turn = write_turn(tmp_path / "argon_turn", events, agent="argon")
    (turn / "native-result.json").write_text(json.dumps(meta))
    report = rc.classify_turn(turn)
    assert report.outcome == "success"
    # raw_total (56463) >= inp (51492) + out (4971) -> total_tokens = 56463
    assert report.usage == {
        "input_tokens": 51492,
        "output_tokens": 4971,
        "cache_tokens": 580788,
        "total_tokens": 56463,
    }


def test_spec_306_classify_turn_fallback_context_used_tokens(tmp_path: Path) -> None:
    events = [
        {"type": "result", "is_error": False, "terminal_reason": "completed"},  # no usage
    ]
    turn = write_turn(tmp_path / "fallback_turn", events, agent="claude", context_used_tokens=12345)
    report = rc.classify_turn(turn)
    assert report.usage == {
        "input_tokens": 12345,
        "output_tokens": 0,
        "cache_tokens": 0,
        "total_tokens": 12345,
    }

    # If context_used_tokens is missing / None, usage is None
    turn2 = write_turn(tmp_path / "no_tokens_turn", events, agent="claude")
    report2 = rc.classify_turn(turn2)
    assert report2.usage is None


def test_spec_306_supervisor_settle_records_tokens_in_journal(tmp_path: Path) -> None:
    claude_ev = [
        {
            "type": "result",
            "is_error": False,
            "terminal_reason": "completed",
            "usage": {
                "input_tokens": 200,
                "output_tokens": 50,
                "cache_read_input_tokens": 800,
                "cache_creation_input_tokens": 0,
            },
        },
    ]
    env = Env(tmp_path, [("claude", claude_ev, "propose_done")])
    env.head(QUOTA)
    nonce = "rc-20261018T080000Z-cafef00d"
    _pending(env, nonce, pid=None)
    sid = "20261018-080030-settle_tok"
    write_turn(env.relay.sessions_dir() / sid, claude_ev, agent="claude",
               prompt=relay_prompt(f"[relay-continuity attempt {nonce}]"))
    result, sup = env.run()
    assert result == "idle"

    settle_records = [r for r in journal(env) if r.get("event") == "settle" and r.get("nonce") == nonce]
    assert len(settle_records) == 1
    rec = settle_records[0]
    assert rec["session"] == sid
    assert isinstance(rec.get("at"), str) and rec["at"]  # ISO timestamp present
    assert rec["usage"] == {
        "input_tokens": 200,
        "output_tokens": 50,
        "cache_tokens": 800,
        "total_tokens": 1050,
    }
    assert rec["coordinator_tokens"] == 1050
    assert rec["connectors"] == []  # spec 487: every switch off (and a pending record from before 487)
    assert "connectors_missing" not in rec


def test_launch_and_settle_record_the_connector_selection_spec_487(tmp_path: Path) -> None:
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.relay.env = rc.relay_connectors.to_env({"active": {"headroom": ["/opt/bin/headroom", "mcp"]},
                                                "missing": [{"name": "codebase_memory", "reason": "not found"}]})
    env.head(SUCCESS)
    env.run(task="do next step {nonce}")
    launches = [r for r in journal(env) if r.get("event") == "launch"]
    settles = [r for r in journal(env) if r.get("event") == "settle" and r.get("session")]
    assert launches and settles
    assert launches[0]["connectors"] == ["headroom"]
    assert settles[0]["connectors"] == ["headroom"]
    assert settles[0]["connectors_missing"] == [{"name": "codebase_memory", "reason": "not found"}]


def test_native_agent_turn_never_records_connectors_as_active_spec_487(tmp_path: Path) -> None:
    neon_success = [
        {"event": "init", "conversation_id": "c1", "init": {"model": rc.relay_argon.model_for("neon", {})}},
        {"event": "result", "result": {"conversation_id": "c1", "status": "SUCCESS", "response": "ok"}},
    ]
    env = Env(tmp_path, [("neon", neon_success)])
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 10.0, "disabled": False}]} if a == "neon" else None
    env.relay.env = rc.relay_connectors.to_env({"active": {"headroom": ["/opt/bin/headroom", "mcp"]}, "missing": []})
    env.head(QUOTA)
    env.run(task="do next step {nonce}")
    launches = [r for r in journal(env) if r.get("event") == "launch" and r.get("agent") == "neon"]
    assert launches, [r.get("agent") for r in journal(env) if r.get("event") == "launch"]
    assert launches[0]["connectors"] == []
    assert launches[0]["connectors_missing"] == [{"name": "headroom",
                                                  "reason": "neon does not launch through the mission shims"}]


def test_claude_zero_token_auth_failure_fails_over_to_neon_without_circuit_trip(tmp_path: Path) -> None:
    neon_model = rc.relay_argon.model_for("neon", {})
    neon_success = [
        {"event": "init", "conversation_id": "c1", "init": {"model": neon_model}},
        {"event": "step_update", "step_update": {"step_index": 2, "state": "ACTIVE", "conversation_id": "c1",
         "step_type": "tool", "tool_name": "read_file", "tool_info": {"parameters": {"Path": "/tmp/test"}}}},
        {"event": "step_update", "step_update": {"step_index": 2, "state": "DONE", "conversation_id": "c1",
         "step_type": "tool", "tool_name": "read_file", "tool_info": {"parameters": {"Path": "/tmp/test"}}}},
        {"event": "result", "result": {"conversation_id": "c1", "status": "SUCCESS", "response": "ok"}},
    ]
    env = Env(tmp_path, [("neon", neon_success)])
    env.relay.argon_limits = lambda a: {"windows": [{"used_percent": 10.0, "disabled": False}]} if a == "neon" else None

    # Claude turn fails with zero tokens and OAuth session expired
    claude_ev = [
        {
            "type": "result",
            "is_error": True,
            "result": "OAuth session expired. Please log in again.",
            "terminal_reason": "error",
            "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        }
    ]
    turn_dir = env.head(claude_ev, agent="claude")
    (turn_dir / "stderr.log").write_text("Error: OAuth session expired. Please run /login to authenticate.\n")

    # Verify classification of turn is outcome == "auth"
    report = rc.classify_turn(turn_dir)
    assert report.outcome == "auth"

    # Run supervisor
    result, sup = env.run()
    assert result == "idle"

    # Verify immediate failover to neon
    assert len(env.relay.launches) == 1
    assert env.relay.launches[0]["agent"] == "neon"

    # Verify circuit_failures was not tripped (consecutive_failures is 0)
    assert sup.state["counters"]["consecutive_failures"] == 0
    assert "circuit_failures" not in (sup.state.get("hold") or {}).get("reason", "")

    # Verify Claude is in auth cooldown
    assert "claude" in sup.state["cooldowns"]
    assert sup.state["cooldowns"]["claude"]["source"] == "auth"

    # Verify UI question was recorded containing exact plain host login command
    q_entries = [text for kind, text in env.ledger if kind == "question"]
    assert len(q_entries) == 1
    assert "claude (senza CLAUDE_CONFIG_DIR), poi /login" in q_entries[0]

    # Verify exactly one Italian Slack notice was sent with exact host login command
    auth_notices = [m for m in env.sent if "Autenticazione scaduta per claude" in m]
    assert len(auth_notices) == 1
    assert "claude (senza CLAUDE_CONFIG_DIR), poi /login" in auth_notices[0]

    # Call set_cooldown again while cooldown lasts -> verify deduplication (no duplicate question or notice)
    sup.set_cooldown("claude", report)
    q_entries_after = [text for kind, text in env.ledger if kind == "question"]
    assert len(q_entries_after) == 1
    auth_notices_after = [m for m in env.sent if "Autenticazione scaduta per claude" in m]
    assert len(auth_notices_after) == 1


def test_zero_token_auth_failures_classified_across_agents(tmp_path: Path) -> None:
    # 1. Codex turn with token refresh failed in turn.failed
    codex_turn_dir = tmp_path / "sessions" / "codex_sess" / "turns" / "turn-01"
    codex_turn_dir.mkdir(parents=True)
    codex_ev = [
        {"type": "thread.started"},
        {"type": "error", "message": "token refresh failed: invalid_grant"},
        {"type": "turn.failed", "error": {"message": "token refresh failed: invalid_grant"}},
    ]
    (codex_turn_dir / "output.jsonl").write_text("\n".join(json.dumps(e) for e in codex_ev) + "\n")
    (codex_turn_dir / "state.json").write_text(json.dumps({"agent_key": "codex", "status": "failed"}))
    (codex_turn_dir / "stderr.log").write_text("failed to refresh oauth token\n")
    rep_codex = rc.classify_turn(codex_turn_dir)
    assert rep_codex.outcome == "auth"

    # 2. Native Argon / agy turn with login required in stderr.log
    argon_turn_dir = tmp_path / "sessions" / "argon_sess" / "turns" / "turn-01"
    argon_turn_dir.mkdir(parents=True)
    ra = rc.relay_argon
    argon_ev = [
        {"event": "init", "conversation_id": "c2", "init": {"model": ra.MODEL}},
        {"event": "result", "conversation_id": "c2", "result": {"status": "ERROR", "error": "agy: please log in to continue"}},
    ]
    (argon_turn_dir / "output.jsonl").write_text("\n".join(json.dumps(e) for e in argon_ev) + "\n")
    (argon_turn_dir / "state.json").write_text(json.dumps({"agent_key": "argon", "status": "failed"}))
    (argon_turn_dir / "native-result.json").write_text(json.dumps({
        "schema": "argon-coordinator.v1", "launched": True, "exit_code": 1, "agent": "argon",
        "model": ra.MODEL, "reason": "auth_failure"
    }))
    (argon_turn_dir / "stderr.log").write_text("Error: credentials expired, please log in again\n")
    rep_argon = rc.classify_turn(argon_turn_dir)
    assert rep_argon.outcome == "auth"

    # 3. Claude turn where result JSON has empty error but stderr.log has "oauth session expired"
    claude_turn_dir = tmp_path / "sessions" / "claude_sess" / "turns" / "turn-01"
    claude_turn_dir.mkdir(parents=True)
    claude_ev = [
        {"type": "result", "is_error": True, "terminal_reason": "error", "result": ""},
    ]
    (claude_turn_dir / "output.jsonl").write_text("\n".join(json.dumps(e) for e in claude_ev) + "\n")
    (claude_turn_dir / "state.json").write_text(json.dumps({"agent_key": "claude", "status": "failed"}))
    (claude_turn_dir / "stderr.log").write_text("oauth session expired\n")
    rep_claude = rc.classify_turn(claude_turn_dir)
    assert rep_claude.outcome == "auth"


def test_auth_cooldown_credentials_change_auto_recovery(tmp_path: Path) -> None:
    env = Env(tmp_path)
    sup = env.supervisor()

    probe_results = {"claude": False}
    fingerprints = {"claude": "fp_v1"}

    env.host.auth_probe = lambda a: probe_results.get(a, False)
    env.host.auth_cred_fingerprint = lambda a: fingerprints.get(a)

    rep = rc.TurnReport(outcome="auth", agent="claude", detail="classified auth failure", turn_id="t1")
    sup.set_cooldown("claude", rep)
    assert "claude" in sup.state["cooldowns"]
    assert sup.state["cooldowns"]["claude"]["cred_fingerprint"] == "fp_v1"

    # While probe returns False, claude remains unavailable
    assert sup.available("claude") is False
    assert "claude" in sup.state["cooldowns"]

    # Fingerprint changes and probe now returns True (login succeeded)
    fingerprints["claude"] = "fp_v2"
    probe_results["claude"] = True

    # Available check detects fingerprint change, runs probe, clears cooldown and records finding
    assert sup.available("claude") is True
    assert "claude" not in sup.state["cooldowns"]

    findings = [text for kind, text in env.ledger if kind == "finding"]
    assert any("cleared auth cooldown for claude after in-sandbox login probe succeeded" in f for f in findings)


def test_auth_cooldown_periodic_probe_auto_recovery(tmp_path: Path) -> None:
    env = Env(tmp_path)
    sup = env.supervisor()
    sup.limits.auth_probe_interval = 300.0

    probe_results = {"claude": False}
    env.host.auth_probe = lambda a: probe_results.get(a, False)
    env.host.auth_cred_fingerprint = lambda a: "static_fp"

    rep = rc.TurnReport(outcome="auth", agent="claude", detail="classified auth failure", turn_id="t1")
    sup.set_cooldown("claude", rep)
    assert "claude" in sup.state["cooldowns"]

    # Probe returns True now, but interval hasn't elapsed -> not due yet, stays unavailable
    probe_results["claude"] = True
    assert sup.available("claude") is False
    assert "claude" in sup.state["cooldowns"]

    # Advance clock by 301 seconds -> probe is due, runs, and clears cooldown
    env.clock.sleep(301.0)
    assert sup.available("claude") is True
    assert "claude" not in sup.state["cooldowns"]

    findings = [text for kind, text in env.ledger if kind == "finding"]
    assert any("cleared auth cooldown for claude after in-sandbox login probe succeeded" in f for f in findings)


def test_default_auth_probe_and_cred_fingerprint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)

    # Fingerprint returns None when credentials file absent
    assert rc.default_auth_cred_fingerprint("claude") is None

    # Write Claude credentials file
    claude_cred = fake_home / ".claude" / ".credentials.json"
    claude_cred.parent.mkdir(parents=True)
    content = b'{"token": "sample"}'
    claude_cred.write_bytes(content)
    st = claude_cred.stat()
    expected_sha = hashlib.sha256(content).hexdigest()
    expected_fp = f"{st.st_mtime_ns}:{st.st_size}:{expected_sha}"

    assert rc.default_auth_cred_fingerprint("claude") == expected_fp

    # Probe tests with mocked subprocess
    recorded_commands: list[list[str]] = []

    class FakeCompletedProc:
        def __init__(self, code: int, stdout: str, stderr: str = ""):
            self.returncode = code
            self.stdout = stdout
            self.stderr = stderr

    def mock_run(cmd: list[str], **kwargs: Any) -> FakeCompletedProc:
        recorded_commands.append(cmd)
        return FakeCompletedProc(0, "ok haiku output", "")

    monkeypatch.setattr(rc.subprocess, "run", mock_run)
    monkeypatch.setattr(rc.shutil, "which", lambda b: f"/bin/{b}")

    # Success probe
    assert rc.default_auth_probe("claude") is True
    assert len(recorded_commands) == 1
    assert recorded_commands[0] == ["/bin/claude", "-p", "ok", "--model", "haiku", "--max-turns", "1",
                                    "--no-session-persistence", "--tools", ""]

    # Probe returns False when command output matches AUTH_RE
    def mock_run_auth_fail(cmd: list[str], **kwargs: Any) -> FakeCompletedProc:
        return FakeCompletedProc(0, "", "OAuth session has expired. Please run /login")

    monkeypatch.setattr(rc.subprocess, "run", mock_run_auth_fail)
    assert rc.default_auth_probe("claude") is False

    # Probe returns False when exit code != 0
    def mock_run_nonzero(cmd: list[str], **kwargs: Any) -> FakeCompletedProc:
        return FakeCompletedProc(1, "", "connection error")

    monkeypatch.setattr(rc.subprocess, "run", mock_run_nonzero)
    assert rc.default_auth_probe("claude") is False

    # Native agy fingerprint uses antigravity-oauth-token and probe uses `agy -p /quota --output-format json`
    agy_token = fake_home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    agy_token.parent.mkdir(parents=True)
    agy_token.write_bytes(b"oauth-sample")
    assert rc.default_auth_cred_fingerprint("neon") is not None

    agy_cmds: list[list[str]] = []

    def mock_agy_ok(cmd: list[str], **kwargs: Any) -> FakeCompletedProc:
        agy_cmds.append(cmd)
        return FakeCompletedProc(0, json.dumps({"status": "SUCCESS", "buckets": []}), "")

    monkeypatch.setattr(rc.subprocess, "run", mock_agy_ok)
    assert rc.default_auth_probe("neon") is True
    assert agy_cmds == [["/bin/agy", "-p", "/quota", "--output-format", "json"]]

    monkeypatch.setattr(rc.subprocess, "run", lambda cmd, **kw: FakeCompletedProc(0, json.dumps({"status": "ERROR"}), ""))
    assert rc.default_auth_probe("neon") is False


def test_settle_unresolved_preserves_bounded_redacted_diagnostics(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(EAI)
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    pending = {
        "nonce": "rc-20261018T080000Z-deadbeef",
        "agent": "codex",
        "parent": HEAD,
        "started_at": rc.iso(T0),
        "pid": None,
        "pid_start": None,
        "fingerprint": "fp0",
        "attempt": 1,
    }
    prefix = "noise-" * 500
    diagnostics = (
        f"{prefix}\n"
        "Traceback (most recent call last):\n"
        "  File 'permissions.py', line 271, in save\n"
        "OSError: [Errno 16] Device or resource busy: '/repo/.agent-relay/permissions.toml'\n"
        "env: token=abc123 api_key=key456 PASSWORD=pass789 Bearer bearer999 sk-secret001 ghp_secret002 "
        "ANTHROPIC_API_KEY=anth003 OPENAI_API_KEY=open004 GEMINI_API_KEY=gem005 "
        "x-api-key: hdr006 Authorization: Basic dXNlcjpwYXNz AIzaSyFakeGoogleKey1234567890 "
        '{"OPENAI_API_KEY":"json_open007","x-api-key":"json_hdr008"}\n'
    )
    result = sup._settle(pending, session_id=None, diagnostics=diagnostics)
    assert result == "held"
    hold = sup.state["hold"]
    assert hold["reason"] == "attempt_unresolved"
    detail = hold["detail"]
    assert "Device or resource busy" in detail
    assert "[redacted]" in detail
    for secret in (
        "abc123", "key456", "pass789", "bearer999", "sk-secret001", "ghp_secret002",
        "anth003", "open004", "gem005", "hdr006", "dXNlcjpwYXNz", "AIzaSyFakeGoogleKey1234567890",
        "json_open007", "json_hdr008",
    ):
        assert secret not in detail
    assert len(detail) <= 2000

    entries = journal(env)
    hold_entries = [e for e in entries if e.get("event") == "hold"]
    settle_entries = [e for e in entries if e.get("event") == "settle"]
    assert hold_entries and hold_entries[-1]["detail"] == detail
    assert settle_entries and settle_entries[-1]["detail"] == detail
    assert all("Device or resource busy" not in msg for msg in env.sent)


def test_adapter_finish_preserves_stderr_when_selected_model_launch_has_no_session(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".agent-relay" / "sessions").mkdir(parents=True)
    adapter = rc.RelayAdapter(repo)

    class _ExitedProc:
        pid = 99999
        returncode = 1

        def wait(self, timeout: float | None = None) -> int:
            return 1

    proc = _ExitedProc()
    out_f = tmp_path / "out.txt"
    err_f = tmp_path / "err.txt"
    out_f.write_text("", encoding="utf-8")
    err_f.write_text(
        "Traceback (most recent call last):\n"
        "OSError: [Errno 16] Device or resource busy: '/repo/.agent-relay/permissions.toml'\n"
        "OPENAI_API_KEY=secret-leak-999\n",
        encoding="utf-8",
    )
    adapter._outputs[id(proc)] = (out_f.open("r", encoding="utf-8"), err_f.open("r", encoding="utf-8"))
    adapter._resolved_models[id(proc)] = "gpt-6.3-astra"
    adapter._model_launches[id(proc)] = ("rc-20261220T071906Z-deadbeef", None, "specialist")

    run_result = adapter.finish(proc)  # type: ignore[arg-type]
    assert run_result.session_id is None
    assert run_result.raw_ok is False
    assert "model_record_failed" in run_result.diagnostics
    assert "Device or resource busy" in run_result.diagnostics

    env = Env(tmp_path / "sup")
    env.head(EAI)
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    pending = {
        "nonce": "rc-20261220T071906Z-deadbeef",
        "agent": "codex",
        "parent": HEAD,
        "started_at": rc.iso(T0),
        "pid": None,
        "pid_start": None,
        "fingerprint": "fp0",
        "attempt": 1,
    }
    assert sup._settle(pending, session_id=run_result.session_id, diagnostics=run_result.diagnostics) == "held"
    detail = sup.state["hold"]["detail"]
    assert "Device or resource busy" in detail
    assert "secret-leak-999" not in detail


def test_settle_unresolved_with_empty_diagnostics_omits_detail(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(EAI)
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    pending = {
        "nonce": "rc-20261018T080000Z-empty",
        "agent": "codex",
        "parent": HEAD,
        "started_at": rc.iso(T0),
        "pid": None,
        "pid_start": None,
        "fingerprint": "fp0",
        "attempt": 1,
    }
    result = sup._settle(pending, session_id=None, diagnostics="   \n")
    assert result == "held"
    assert "detail" not in sup.state["hold"]
    entries = journal(env)
    hold_entries = [e for e in entries if e.get("event") == "hold"]
    settle_entries = [e for e in entries if e.get("event") == "settle"]
    assert hold_entries and "detail" not in hold_entries[-1]
    assert settle_entries and "detail" not in settle_entries[-1]


@pytest.mark.parametrize(
    "error_output",
    [
        "no pull requests found for branch impl/x",
        "GraphQL: Could not resolve to a PullRequest with the number of 999.",
    ],
)
def test_d1_3_missing_pr_returns_not_found_and_wakes_ci_wait(tmp_path: Path, error_output: str) -> None:
    """D1.3: default_pr_ci_status distinguishes PR-specific missing evidence from generic HTTP 404 /
    transient unreadable, and evaluate_pr_ci / _poll_external_wait wake immediately on not_found."""
    head = "a" * 40

    def missing_pr_run(cmd: list[str], **kwargs: Any) -> tuple[int, str]:
        return 1, error_output

    status = rc.default_pr_ci_status(tmp_path, 999, head, run=missing_pr_run)
    assert status == {"not_found": True}
    assert rc.evaluate_pr_ci(status, head, 0.0) == ("immediate_wake", "pr_not_found")

    # Generic HTTP 404 and transient gateway failures remain {"unreadable": True}
    for transient_out in ("gh: Not Found (HTTP 404)", "HTTP 404", "HTTP 502 Bad Gateway"):
        transient = rc.default_pr_ci_status(tmp_path, 999, head, run=lambda _cmd, msg=transient_out, **_kw: (1, msg))
        assert transient == {"unreadable": True}
        assert rc.evaluate_pr_ci(transient, head, 0.0) == ("unreadable", "remote_unreadable")

    # Supervisor _poll_external_wait wakes immediately on not_found without waiting WAIT_TIMEOUT_SECONDS
    env = Env(tmp_path / "sup")
    env.host.pr_ci_status = lambda _pr, _sha: {"not_found": True}
    sup = env.supervisor()
    wait = {
        "jobs": [],
        "ci": [{"pr": 999, "sha": head}],
        "started_at": rc.iso(env.clock.now()),
        "last_job_poll": None,
        "last_ci_poll": None,
    }
    report = rc.TurnReport(outcome="success", agent="claude", detail="ok", turn_id=f"{HEAD}/turn-001")
    res = sup._poll_external_wait(wait, report)
    assert isinstance(res, tuple)
    assert wait["wake_reason"] == "pr_not_found"
    assert env.clock.slept == []


def test_d1_5_job_wait_for_independent_review_terminates_on_completion_and_deadline(tmp_path: Path) -> None:
    """D1.5: v2 JOB-WAIT for independent review jobs terminates cleanly on job completion,
    on WAIT_TIMEOUT_SECONDS deadline, and enforces MAX_UNSATISFIED_WAKES."""
    job_id = "j-20261220T090000Z-123456"

    # 1. Terminal completion (succeeded) wakes satisfied
    env_ok = Env(tmp_path / "ok")
    polls = {"n": 0}

    def job_status_ok(jid: str) -> dict[str, Any] | None:
        polls["n"] += 1
        return {"id": jid, "status": "running" if polls["n"] == 1 else "succeeded"}

    env_ok.host.job_status = job_status_ok
    sup_ok = env_ok.supervisor()
    wait_ok = {
        "jobs": [job_id],
        "ci": [],
        "started_at": rc.iso(env_ok.clock.now()),
        "last_job_poll": None,
        "last_ci_poll": None,
    }
    report = rc.TurnReport(outcome="success", agent="claude", detail="ok", turn_id=f"{HEAD}/turn-001")
    res_ok = sup_ok._poll_external_wait(wait_ok, report)
    assert isinstance(res_ok, tuple)
    assert wait_ok["wake_reason"] == "satisfied"
    assert f"JOB {job_id}: succeeded" in res_ok[1]

    # 2. Stalled job hits WAIT_TIMEOUT_SECONDS deadline -> wait_timeout and bounded mission holds after MAX_UNSATISFIED_WAKES
    env_to = Env(tmp_path / "timeout")
    env_to.host.job_status = lambda jid: {"id": jid, "status": "running"}
    sup_to = env_to.supervisor()
    sup_to.mission = {
        "id": "m-20261220T090000Z-abcdef",
        "authority": "L20261220000000-1234",
        "tasks": [{"text": "independent review", "check": {"kind": "path_exists", "path": "x"}}],
    }
    sup_to.state["mission"] = {"id": "m-20261220T090000Z-abcdef", "next": 0, "total": 1, "done": []}

    for expected_wakes in range(1, rc.MAX_UNSATISFIED_WAKES + 1):
        wait_to = {
            "jobs": [job_id],
            "ci": [],
            "started_at": rc.iso(env_to.clock.now()),
            "last_job_poll": None,
            "last_ci_poll": None,
        }
        res_to = sup_to._poll_external_wait(wait_to, report)
        assert isinstance(res_to, tuple)
        assert wait_to["wake_reason"] == "wait_timeout"
        assert sup_to.state["mission"]["unsatisfied_wakes"]["0"] == expected_wakes

    # Next unsatisfied wake trips MAX_UNSATISFIED_WAKES -> hold("task_wait_limit")
    wait_limit = {
        "jobs": [job_id],
        "ci": [],
        "started_at": rc.iso(env_to.clock.now()),
        "last_job_poll": None,
        "last_ci_poll": None,
    }
    assert sup_to._poll_external_wait(wait_limit, report) == "held"
    assert sup_to.state["hold"]["reason"] == "task_wait_limit"


def test_last_launch_error_records_redacted_summary_and_clears_on_session_start(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(EAI)
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    pending_fail = {
        "nonce": "rc-20261221T000000Z-fail0001",
        "agent": "codex",
        "parent": HEAD,
        "started_at": rc.iso(T0),
        "pid": None,
        "pid_start": None,
        "fingerprint": "fp0",
        "attempt": 1,
    }
    fake_sk = "sk-" + "secret99999999999999999999"
    fake_aws = "AKIA" + "IOSFODNN7EXAMPLE"
    diagnostics = (
        "Traceback (most recent call last):\n"
        "  File 'permissions.py', line 271, in save\n"
        "OSError: [Errno 16] Device or resource busy: '/repo/.agent-relay/permissions.toml'\n"
        f"OPENAI_API_KEY={fake_sk} Bearer bearer-tok-123 {fake_aws}\n"
    )
    assert sup._settle(pending_fail, session_id=None, diagnostics=diagnostics) == "held"
    lle = sup.state["last_launch_error"]
    assert isinstance(lle, dict)
    assert lle["attempt_id"] == "rc-20261221T000000Z-fail0001"
    assert lle["ts"] == rc.iso(T0)
    assert "\n" not in lle["message"] and "\r" not in lle["message"]
    assert len(lle["message"]) <= 220
    assert "Device or resource busy" in lle["message"]
    for secret in (fake_sk, "bearer-tok-123", fake_aws):
        assert secret not in lle["message"]
    assert rc.devctx.find_secret(lle["message"]) is None

    # Session without turns also records concise redacted last_launch_error.
    empty_sid = "20261221-000100-noturn"
    (env.relay.sessions_dir() / empty_sid).mkdir(parents=True, exist_ok=True)
    pending_noturn = {**pending_fail, "nonce": "rc-20261221T000100Z-noturn02", "attempt": 2}
    report = sup._settle(pending_noturn, session_id=empty_sid, diagnostics="error: unexpected argument --bad\npassword=verysecretpass")
    assert report.outcome == "crash"
    lle2 = sup.state["last_launch_error"]
    assert lle2 is not None and lle2["attempt_id"] == "rc-20261221T000100Z-noturn02"
    assert "unexpected argument --bad" in lle2["message"]
    assert "verysecretpass" not in lle2["message"]
    assert len(lle2["message"]) <= 220

    # A subsequent launch that starts a real session with turns clears last_launch_error automatically.
    ok_sid = "20261221-000200-good01"
    write_turn(env.relay.sessions_dir() / ok_sid, SUCCESS, agent="claude", status="propose_done")
    pending_ok = {**pending_fail, "nonce": "rc-20261221T000200Z-good0003", "agent": "claude", "attempt": 3}
    ok_report = sup._settle(pending_ok, session_id=ok_sid)
    assert ok_report.outcome == "success"
    assert sup.state["last_launch_error"] is None
    assert env.store.load()["last_launch_error"] is None


def test_launch_oserror_records_last_launch_error(tmp_path: Path) -> None:
    env = Env(tmp_path)
    env.head(EAI)
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()

    def broken_start(*_args: Any, **_kwargs: Any) -> Any:
        raise FileNotFoundError(2, "No such file or directory", "agent-relay")

    env.relay.start = broken_start  # type: ignore[method-assign]
    assert sup._launch("claude", "run task", rc.TurnReport(outcome="success", agent="claude", detail="ok")) == "held"
    assert sup.state["hold"]["reason"] == "relay_invocation_failed"
    lle = sup.state["last_launch_error"]
    assert lle is not None
    assert "FileNotFoundError" in lle["message"]
    assert len(lle["message"]) <= 220


# ---------------------------------------------------------------------------
# Rule req-8f386134: a provider the maintainer keeps out of routing until a date is never started, and with every
# allowed provider out of quota the supervisor waits for the first reset instead of holding.


def exclude(tmp_path: Path, **until: str) -> None:
    (tmp_path / "worker-exclusions.json").write_text(json.dumps(until), encoding="utf-8")


def test_claude_excluded_and_codex_exhausted_waits_for_the_first_reset(tmp_path: Path) -> None:
    exclude(tmp_path, claude="2027-01-04T00:00:00Z")
    codex_reset = T0 + timedelta(hours=2)
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "claude", exhausted={"codex": codex_reset})
    env.head(SUCCESS)
    result, sup = env.run(task="next step")
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert env.relay.launches[0]["at"] >= codex_reset
    assert any("waiting for the first reset" in line and "claude excluded until 2027-01-04" in line for line in env.logs)
    assert "claude" not in sup.state["cooldowns"]  # the exclusion is not recorded as a failure of the provider


def test_claude_excluded_with_nothing_else_known_waits_for_the_exclusion_to_end(tmp_path: Path) -> None:
    exclude(tmp_path, claude=rc.iso(T0 + timedelta(hours=3)))
    env = Env(tmp_path, [("claude", SUCCESS)])
    env.relay.readings = room(env, "claude", exhausted={"codex": T0 + timedelta(hours=9)})
    env.head(SUCCESS)
    result, sup = env.run(task="next step")
    assert result == "idle" and sup.state["hold"] is None
    assert [launch["agent"] for launch in env.relay.launches] == ["claude"]
    assert env.relay.launches[0]["at"] >= T0 + timedelta(hours=3)  # only once its date has passed


def test_excluded_agent_is_never_available_whatever_its_quota(tmp_path: Path) -> None:
    exclude(tmp_path, claude="2027-01-04T00:00:00Z", gemini="2027-01-04T00:00:00Z", bad="x")
    env = Env(tmp_path)
    env.relay.readings = room(env, "claude", "codex")
    sup = env.supervisor()
    sup.state = rc.default_state()
    assert not sup.available("claude") and not sup.available("hydrogen") and not sup.available("neon")
    assert sup.available("codex")
    assert sup._choose("claude") == "codex"
    assert sup._unavailable_reason("claude") == "excluded"


def test_renewal_ping_does_not_touch_an_excluded_claude(tmp_path: Path) -> None:
    exclude(tmp_path, claude="2027-01-04T00:00:00Z")
    env = Env(tmp_path)
    calls: list[str] = []
    env.host.renewal_credentials = lambda: calls.append("credentials")  # type: ignore[assignment]
    sup = env.supervisor()
    sup.state = rc.default_state()
    assert sup._maybe_renewal_check() is None and calls == []
    assert rc.renewal_check(tmp_path / "control", env.host, safe=True) is None and calls == []  # the serve loop's own call
    (tmp_path / "worker-exclusions.json").unlink()
    sup._maybe_renewal_check()
    assert calls == ["credentials"]


def test_cut_off_claude_worker_is_not_resumed_while_excluded(tmp_path: Path) -> None:
    exclude(tmp_path, claude="2027-01-04T00:00:00Z")
    model = next(m for m in rc.worker_routing.all_models() if m.kind == "claude")
    with pytest.raises(ValueError, match="excluded until 2027-01-04"):
        rc.relay_jobs.resume({"id": "j-1", "worker": model.key}, "0" * 8)


def test_launch_of_an_excluded_agent_chooses_again_or_waits_and_never_starts_it(tmp_path: Path) -> None:
    """The retry-same path and the default to the preferred agent reach _launch without asking available(): with Claude
    excluded and Codex out of quota, nothing starts Claude; the launch waits for Codex's reset."""
    exclude(tmp_path, claude="2027-01-04T00:00:00Z")
    codex_reset = T0 + timedelta(hours=2)
    env = Env(tmp_path, [("codex", CODEX_SUCCESS)])
    env.relay.readings = room(env, "claude", exhausted={"codex": codex_reset})
    sup = env.supervisor()
    sup.state["permissions_digest"] = env.host.permissions_digest()
    sup._launch("claude", "retry turn {nonce}", previous=None)
    assert [launch["agent"] for launch in env.relay.launches] == ["codex"]
    assert env.relay.launches[0]["at"] >= codex_reset
    assert "claude" not in sup.state["cooldowns"] and sup.state["hold"] is None
