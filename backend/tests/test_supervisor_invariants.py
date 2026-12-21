"""Spec 498: Supervisor state-machine invariants and real launch-path tests (offline)."""
from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "relay_continuity.py"
if "relay_continuity" not in sys.modules:
    _SPEC = importlib.util.spec_from_file_location("relay_continuity", SCRIPT)
    assert _SPEC and _SPEC.loader
    _MOD = importlib.util.module_from_spec(_SPEC)
    sys.modules["relay_continuity"] = _MOD
    _SPEC.loader.exec_module(_MOD)
rc = sys.modules["relay_continuity"]
rc_state = sys.modules["relay_continuity_state"]

T0 = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
HEAD = "20261220-080000-aaaaaa"


class _Clock:
    def __init__(self, start: datetime = T0) -> None:
        self.t = start
        self.slept: list[float] = []

    def now(self) -> datetime:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.t += timedelta(seconds=seconds)


def _write_turn(
    session_dir: Path,
    events: list[dict[str, Any]],
    *,
    agent: str = "claude",
    status: str = "propose_done",
    prompt: str = "task",
    number: int = 1,
    last_message: str | None = None,
) -> Path:
    turn = session_dir / "turns" / f"turn-{number:03d}"
    turn.mkdir(parents=True, exist_ok=True)
    (turn / "output.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    (turn / "state.json").write_text(json.dumps({"agent_key": agent, "status": status}), encoding="utf-8")
    (turn / "prompt.md").write_text(prompt, encoding="utf-8")
    if last_message is not None:
        (turn / "last-message.txt").write_text(last_message, encoding="utf-8")
    os.utime(turn / "output.jsonl", (T0.timestamp(), T0.timestamp()))
    return turn


def _claude_success(text: str = "ok") -> list[dict[str, Any]]:
    return [
        {"subtype": "init", "type": "system"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": text}], "usage": {"input_tokens": 100}}},
        {"type": "result", "subtype": "success", "is_error": False, "result": text, "terminal_reason": "completed"},
    ]


class _NullAdapter(rc.RelayAdapter):
    """Minimal non-launching adapter for pure state-machine invariant tests (waits, preflight)."""

    def __init__(self, repo: Path, *, start_exc: BaseException | None = None, readings: dict[str, Any] | None = None) -> None:
        super().__init__(repo, binary="/bin/false", env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"})
        self.start_exc = start_exc
        self.readings = readings or {}
        self.start_calls = 0

    def limits(self, coordinator_profile: str = "standard") -> dict[str, Any] | None:
        return self.readings

    def argon_limits(self, agent: str = "argon") -> dict[str, Any] | None:
        return self.readings.get(agent)

    def start(self, agent: str, parent: str | None, task: str, turns: int, **kwargs: Any) -> Any:
        self.start_calls += 1
        if self.start_exc is not None:
            raise self.start_exc
        raise AssertionError("unexpected start() in state-machine invariant test")


def _make_supervisor(
    tmp_path: Path,
    *,
    relay: rc.RelayAdapter,
    clock: _Clock | None = None,
    reachable: bool = True,
) -> tuple[rc.Supervisor, rc.Store, _Clock, list[tuple[str, str]]]:
    clk = clock or _Clock()
    repo = relay.repo
    (repo / ".agent-relay" / "sessions").mkdir(parents=True, exist_ok=True)
    store = rc.Store(tmp_path / "control")
    ledger: list[tuple[str, str]] = []
    host = rc.Host(
        relay=relay,
        now=clk.now,
        sleep=clk.sleep,
        fingerprint=lambda: "fp0",
        conflicts=lambda _own: [],
        ledger=lambda kind, text: ledger.append((kind, text)) or "L-1",
        permissions_digest=lambda: "perm-ok",
        log=lambda _msg: None,
        reachable=lambda: reachable,
    )
    sup = rc.Supervisor(store, host, rc.Limits(), allow_renewal=False)
    sup.state["permissions_digest"] = "perm-ok"
    sup.state["permissions_pinned"] = True
    return sup, store, clk, ledger


def _write_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


# ---------------------------------------------------------------------------
# Invariant 1: No transient strike without a real launch


@pytest.mark.parametrize(
    ("exc", "expected_outcome"),
    [
        (rc.CatalogRefused("catalog_unavailable"), "quota"),
        (OSError("exec failed"), "held"),
    ],
)
def test_invariant_no_transient_strike_on_preflight_failure(
    tmp_path: Path, exc: BaseException, expected_outcome: str
) -> None:
    repo = tmp_path / "repo"
    relay = _NullAdapter(repo, start_exc=exc)
    sup, _store, _clk, _ledger = _make_supervisor(tmp_path, relay=relay)
    prev = rc.TurnReport(
        outcome="transient",
        agent="claude",
        detail="network blip",
        harness_cause="provider_network",
        turn_id=f"{HEAD}/turn-001",
    )

    for _ in range(3):
        if expected_outcome == "held":
            sup.state["phase"] = "running"
            sup.state["hold"] = None
        result = sup._launch("claude", "[relay-continuity attempt {nonce}]\ntask", prev)
        if expected_outcome == "quota":
            assert isinstance(result, rc.TurnReport)
            assert result.outcome == "quota"
        else:
            assert result == "held"
            assert sup.state["hold"]["reason"] == "relay_invocation_failed"
        assert sup.state["counters"].get("transient_claude", 0) == 0
        assert sup.state["pending"] is None


def test_invariant_no_transient_strike_when_prelaunch_waits_or_permissions_change(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    relay = _NullAdapter(repo)
    sup, _store, _clk, _ledger = _make_supervisor(tmp_path, relay=relay, reachable=False)
    prev = rc.TurnReport(
        outcome="transient",
        agent="claude",
        detail="network blip",
        harness_cause="provider_network",
        turn_id=f"{HEAD}/turn-001",
    )

    assert sup._launch("claude", "[relay-continuity attempt {nonce}]\ntask", prev) == "waiting"
    assert sup.state["counters"].get("transient_claude", 0) == 0
    assert relay.start_calls == 0

    sup.host.reachable = lambda: True
    sup.host.permissions_digest = lambda: "perm-changed"
    assert sup._launch("claude", "[relay-continuity attempt {nonce}]\ntask", prev) == "held"
    assert sup.state["hold"]["reason"] == "permissions_changed"
    assert sup.state["counters"].get("transient_claude", 0) == 0
    assert relay.start_calls == 0


# ---------------------------------------------------------------------------
# Invariant 2: Every wait state (quota, network, jobs, ci, auth) is bounded


def test_invariant_quota_wait_is_bounded_and_terminates(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    relay = _NullAdapter(repo)
    sup, _store, clk, _ledger = _make_supervisor(tmp_path, relay=relay)
    sup.limits.max_wait = timedelta(hours=2)
    sup.limits.recheck = timedelta(minutes=30)
    far_future = rc.iso(T0 + timedelta(days=5))
    for agent in rc.AGENTS:
        sup.state["cooldowns"][agent] = {"until": far_future, "source": "limits", "reason": "quota", "since": rc.iso(T0)}

    res = sup._wait_or_hold(lambda a: f"resume {a}")
    assert res == "held"
    assert sup.state["hold"]["reason"] == "wait_exceeded"
    assert clk.now() - T0 > sup.limits.max_wait


def test_invariant_network_wait_is_bounded_and_wakes_when_reachable(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    reachable = [False]
    relay = _NullAdapter(repo)
    sup, _store, clk, _ledger = _make_supervisor(tmp_path, relay=relay)
    sup.limits.max_wait = timedelta(hours=4)
    sup.host.reachable = lambda: reachable[0]
    offline_report = rc.TurnReport(
        outcome="transient",
        agent="claude",
        detail="EAI_AGAIN",
        harness_cause="provider_network",
        turn_id=f"{HEAD}/turn-001",
    )

    # Offline -> returns bounded "waiting" immediately instead of looping or counting strikes
    assert sup._decide(offline_report, "task") == "waiting"
    assert sup.state["phase"] == "waiting"
    assert sup.state["network_outage"] is True
    assert sup.state["network_outage_since"] == rc.iso(T0)
    assert sup.state["waiting_since"] == rc.iso(T0)
    assert sup.state["counters"].get("transient_claude", 0) == 0

    # Once reachable again before max_wait, _pre_launch_probe clears outage and proceeds
    clk.sleep(3600)
    reachable[0] = True
    assert sup._pre_launch_probe() is None
    assert sup.state["network_outage"] is False
    assert sup.state["network_outage_since"] is None
    assert sup.state["waiting_since"] is None


def _make_success_script(tmp_path: Path, sid: str) -> Path:
    return _write_executable(
        tmp_path / "relay-ok.py",
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

args = sys.argv[1:]
repo = Path(args[args.index("--repo") + 1])
task = args[args.index("-t") + 1]
sid = {sid!r}
turn_dir = repo / ".agent-relay" / "sessions" / sid / "turns" / "turn-001"
turn_dir.mkdir(parents=True, exist_ok=True)
(turn_dir / "prompt.md").write_text(f"## Task\\n{{task}}\\n", encoding="utf-8")
events = [
    {{"type": "system", "subtype": "init"}},
    {{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "done"}}], "usage": {{"input_tokens": 120}}}}}},
    {{"type": "result", "subtype": "success", "is_error": False, "result": "done\\nRELAY_STATUS: {{\\"status\\": \\"propose_done\\"}}", "terminal_reason": "completed"}},
]
(turn_dir / "output.jsonl").write_text("".join(json.dumps(e) + "\\n" for e in events), encoding="utf-8")
(turn_dir / "last-message.txt").write_text("done\\nRELAY_STATUS: {{\\"status\\": \\"propose_done\\"}}\\n", encoding="utf-8")
(turn_dir / "state.json").write_text(json.dumps({{"agent_key": "claude", "status": "propose_done"}}), encoding="utf-8")
print(json.dumps({{"session_id": sid}}))
""",
    )


def _new_supervisor_for_restart(
    store: rc.Store,
    relay: rc.RelayAdapter,
    clk: _Clock,
    *,
    reachable_fn: Any,
    sent: list[str],
    ledger: list[tuple[str, str]],
    max_wait: timedelta,
) -> rc.Supervisor:
    host = rc.Host(
        relay=relay,
        now=clk.now,
        sleep=clk.sleep,
        fingerprint=lambda: "fp0",
        conflicts=lambda _own: [],
        ledger=lambda kind, text: ledger.append((kind, text)) or "L-1",
        permissions_digest=lambda: "perm-ok",
        log=lambda _msg: None,
        reachable=reachable_fn,
    )
    return rc.Supervisor(
        store,
        host,
        rc.Limits(max_wait=max_wait),
        sender=lambda text: sent.append(text) and None,
        allow_renewal=False,
    )


def test_invariant_prelaunch_network_outage_bounded_across_restart_and_preserves_recovery(tmp_path: Path) -> None:
    """Persistent pre-launch network outages are bounded by limits.max_wait across restarts via wait_exceeded,
    while recovery before max_wait resumes cleanly with zero transient strikes."""
    max_wait = timedelta(hours=4)

    # Branch A: recovery before max_wait across restart
    repo_a = tmp_path / "rec" / "repo"
    (repo_a / ".agent-relay" / "sessions").mkdir(parents=True)
    _write_turn(repo_a / ".agent-relay" / "sessions" / HEAD, _claude_success())
    sid_a = "20261220-100000-rec001"
    script_a = _make_success_script(tmp_path / "rec", sid_a)
    relay_a = rc.RelayAdapter(repo_a, binary=str(script_a), env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"}, turn_wall=10.0)
    store_a = rc.Store(tmp_path / "rec" / "control")
    clk_a = _Clock(T0)
    reachable_a = [False]
    sent_a: list[str] = []
    ledger_a: list[tuple[str, str]] = []

    sup1 = _new_supervisor_for_restart(
        store_a, relay_a, clk_a, reachable_fn=lambda: reachable_a[0], sent=sent_a, ledger=ledger_a, max_wait=max_wait
    )
    assert sup1.run(HEAD, task="follow up") == "waiting"
    assert sup1.state["network_outage"] is True
    assert sup1.state["network_outage_since"] == rc.iso(T0)
    assert sup1.state["waiting_since"] == rc.iso(T0)
    assert sup1.state["counters"].get("transient_claude", 0) == 0
    assert sup1.state["cooldowns"] == {}

    clk_a.sleep(3600)
    sup2 = _new_supervisor_for_restart(
        store_a, relay_a, clk_a, reachable_fn=lambda: reachable_a[0], sent=sent_a, ledger=ledger_a, max_wait=max_wait
    )
    assert sup2.run(HEAD, task="follow up") == "waiting"
    assert sup2.state["network_outage_since"] == rc.iso(T0)
    assert sup2.state["waiting_since"] == rc.iso(T0)
    assert sup2.state["counters"].get("transient_claude", 0) == 0

    clk_a.sleep(3600)
    reachable_a[0] = True
    sup3 = _new_supervisor_for_restart(
        store_a, relay_a, clk_a, reachable_fn=lambda: reachable_a[0], sent=sent_a, ledger=ledger_a, max_wait=max_wait
    )
    assert sup3.run(HEAD, task="follow up") == "idle"
    assert sup3.state["head_session"] == sid_a
    assert sup3.state["network_outage"] is False
    assert sup3.state["network_outage_since"] is None
    assert sup3.state["waiting_since"] is None
    assert sup3.state["counters"].get("transient_claude", 0) == 0
    assert sup3.state["cooldowns"] == {}
    assert any("Ero offline da" in msg for msg in sent_a)

    # Branch B: persistent outage past max_wait across restart holds with wait_exceeded and zero strikes
    repo_b = tmp_path / "hold" / "repo"
    (repo_b / ".agent-relay" / "sessions").mkdir(parents=True)
    _write_turn(repo_b / ".agent-relay" / "sessions" / HEAD, _claude_success())
    script_b = _make_success_script(tmp_path / "hold", "20261220-100000-unused")
    relay_b = rc.RelayAdapter(repo_b, binary=str(script_b), env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"}, turn_wall=10.0)
    store_b = rc.Store(tmp_path / "hold" / "control")
    clk_b = _Clock(T0)
    sent_b: list[str] = []
    ledger_b: list[tuple[str, str]] = []

    sup_b1 = _new_supervisor_for_restart(
        store_b, relay_b, clk_b, reachable_fn=lambda: False, sent=sent_b, ledger=ledger_b, max_wait=max_wait
    )
    assert sup_b1.run(HEAD, task="follow up") == "waiting"

    clk_b.sleep(int(max_wait.total_seconds()) + 1)
    sup_b2 = _new_supervisor_for_restart(
        store_b, relay_b, clk_b, reachable_fn=lambda: False, sent=sent_b, ledger=ledger_b, max_wait=max_wait
    )
    assert sup_b2.run(HEAD, task="follow up") == "held"
    assert sup_b2.state["phase"] == "held"
    assert sup_b2.state["hold"]["reason"] == "wait_exceeded"
    assert sup_b2.state["counters"].get("transient_claude", 0) == 0
    assert sup_b2.state["cooldowns"] == {}


def test_invariant_offline_turn_outage_bounded_across_restart_and_preserves_recovery(tmp_path: Path) -> None:
    """Persistent network outages after an offline turn are bounded by limits.max_wait across restarts via
    wait_exceeded, while recovery before max_wait resumes cleanly without transient strikes."""
    max_wait = timedelta(hours=4)
    offline_events = [
        {"type": "system", "subtype": "init"},
        {
            "type": "result",
            "subtype": "error",
            "is_error": True,
            "result": "API Error: Can't reach the API server — check your internet or DNS (EAI_AGAIN)",
        },
    ]

    # Branch A: recovery before max_wait across restart after an offline turn
    repo_a = tmp_path / "rec" / "repo"
    (repo_a / ".agent-relay" / "sessions").mkdir(parents=True)
    _write_turn(repo_a / ".agent-relay" / "sessions" / HEAD, offline_events, status="failed")
    sid_a = "20261220-110000-rec002"
    script_a = _make_success_script(tmp_path / "rec", sid_a)
    relay_a = rc.RelayAdapter(repo_a, binary=str(script_a), env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"}, turn_wall=10.0)
    store_a = rc.Store(tmp_path / "rec" / "control")
    clk_a = _Clock(T0)
    reachable_a = [False]
    sent_a: list[str] = []
    ledger_a: list[tuple[str, str]] = []

    sup1 = _new_supervisor_for_restart(
        store_a, relay_a, clk_a, reachable_fn=lambda: reachable_a[0], sent=sent_a, ledger=ledger_a, max_wait=max_wait
    )
    assert sup1.run(HEAD) == "waiting"
    assert sup1.state["network_outage"] is True
    assert sup1.state["network_outage_since"] == rc.iso(T0)
    assert sup1.state["waiting_since"] == rc.iso(T0)
    assert sup1.state["counters"].get("transient_claude", 0) == 0
    assert sup1.state["cooldowns"] == {}

    clk_a.sleep(3600)
    sup2 = _new_supervisor_for_restart(
        store_a, relay_a, clk_a, reachable_fn=lambda: reachable_a[0], sent=sent_a, ledger=ledger_a, max_wait=max_wait
    )
    assert sup2.run(HEAD) == "waiting"
    assert sup2.state["network_outage_since"] == rc.iso(T0)
    assert sup2.state["waiting_since"] == rc.iso(T0)
    assert sup2.state["counters"].get("transient_claude", 0) == 0

    clk_a.sleep(3600)
    reachable_a[0] = True
    sup3 = _new_supervisor_for_restart(
        store_a, relay_a, clk_a, reachable_fn=lambda: reachable_a[0], sent=sent_a, ledger=ledger_a, max_wait=max_wait
    )
    assert sup3.run(HEAD) == "idle"
    assert sup3.state["head_session"] == sid_a
    assert sup3.state["network_outage"] is False
    assert sup3.state["network_outage_since"] is None
    assert sup3.state["waiting_since"] is None
    assert sup3.state["counters"].get("transient_claude", 0) == 0
    assert sup3.state["cooldowns"] == {}
    assert any("Ero offline da" in msg for msg in sent_a)

    # Branch B: persistent outage past max_wait across restart after offline turn -> hold("wait_exceeded")
    repo_b = tmp_path / "hold" / "repo"
    (repo_b / ".agent-relay" / "sessions").mkdir(parents=True)
    _write_turn(repo_b / ".agent-relay" / "sessions" / HEAD, offline_events, status="failed")
    script_b = _make_success_script(tmp_path / "hold", "20261220-110000-unused")
    relay_b = rc.RelayAdapter(repo_b, binary=str(script_b), env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"}, turn_wall=10.0)
    store_b = rc.Store(tmp_path / "hold" / "control")
    clk_b = _Clock(T0)
    sent_b: list[str] = []
    ledger_b: list[tuple[str, str]] = []

    sup_b1 = _new_supervisor_for_restart(
        store_b, relay_b, clk_b, reachable_fn=lambda: False, sent=sent_b, ledger=ledger_b, max_wait=max_wait
    )
    assert sup_b1.run(HEAD) == "waiting"

    clk_b.sleep(int(max_wait.total_seconds()) + 1)
    sup_b2 = _new_supervisor_for_restart(
        store_b, relay_b, clk_b, reachable_fn=lambda: False, sent=sent_b, ledger=ledger_b, max_wait=max_wait
    )
    assert sup_b2.run(HEAD) == "held"
    assert sup_b2.state["phase"] == "held"
    assert sup_b2.state["hold"]["reason"] == "wait_exceeded"
    assert sup_b2.state["hold"]["turn"] == f"{HEAD}/turn-001"
    assert sup_b2.state["counters"].get("transient_claude", 0) == 0
    assert sup_b2.state["cooldowns"] == {}


def test_invariant_release_wait_exceeded_resets_waiting_since(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    (repo / ".agent-relay" / "sessions").mkdir(parents=True)
    store = rc.Store(tmp_path / "control")
    state = rc.default_state()
    state["phase"] = "held"
    state["head_session"] = HEAD
    state["network_outage"] = True
    state["network_outage_since"] = rc.iso(T0)
    state["waiting_since"] = rc.iso(T0)
    state["hold"] = {"reason": "wait_exceeded", "at": rc.iso(T0 + timedelta(days=9)), "attempt": None, "turn": f"{HEAD}/turn-001"}
    store.save(state, T0 + timedelta(days=9))

    relay = _NullAdapter(repo)
    sup, _, _, _ = _make_supervisor(tmp_path, relay=relay)
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(store.root))
    monkeypatch.setattr(rc, "repo_root", lambda: repo)
    monkeypatch.setattr(rc, "make_host", lambda _repo: sup.host)
    args = type("Args", (), {"note": "retry wait", "mission": None, "advance": False, "clear_cooldown": None, "drop_pending": False})()
    assert rc.command_release(args) == 0
    reloaded = store.load()
    assert reloaded["hold"] is None
    assert reloaded["network_outage_since"] == rc.iso(T0)
    assert reloaded["waiting_since"] is not None
    assert reloaded["waiting_since"] != rc.iso(T0)


def test_invariant_release_prelaunch_outage_wait_exceeded_resumes_waiting_not_rehold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Releasing a pre-launch wait_exceeded hold after a success turn must give a fresh max_wait window
    on resume while still offline, instead of clearing waiting_since and re-holding immediately."""
    max_wait = timedelta(hours=4)
    repo = tmp_path / "repo"
    (repo / ".agent-relay" / "sessions").mkdir(parents=True)
    _write_turn(repo / ".agent-relay" / "sessions" / HEAD, _claude_success())
    script = _make_success_script(tmp_path, "20261220-120000-unused")
    relay = rc.RelayAdapter(repo, binary=str(script), env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"}, turn_wall=10.0)
    store = rc.Store(tmp_path / "control")
    clk = _Clock(T0)
    sent: list[str] = []
    ledger: list[tuple[str, str]] = []

    sup1 = _new_supervisor_for_restart(
        store, relay, clk, reachable_fn=lambda: False, sent=sent, ledger=ledger, max_wait=max_wait
    )
    assert sup1.run(HEAD, task="follow up") == "waiting"
    assert sup1.state["network_outage"] is True
    assert sup1.state["network_outage_since"] == rc.iso(T0)
    assert sup1.state["waiting_since"] == rc.iso(T0)

    clk.sleep(int(max_wait.total_seconds()) + 60)
    sup2 = _new_supervisor_for_restart(
        store, relay, clk, reachable_fn=lambda: False, sent=sent, ledger=ledger, max_wait=max_wait
    )
    assert sup2.run(HEAD, task="follow up") == "held"
    assert sup2.state["hold"]["reason"] == "wait_exceeded"
    assert sup2.state["network_outage_since"] == rc.iso(T0)

    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(store.root))
    monkeypatch.setattr(rc, "repo_root", lambda: repo)
    monkeypatch.setattr(rc, "make_host", lambda _repo: sup2.host)
    monkeypatch.setattr(rc, "now_utc", clk.now)
    args = type("Args", (), {"note": "retry wait", "mission": None, "advance": False, "clear_cooldown": None, "drop_pending": False})()
    assert rc.command_release(args) == 0

    released_at = clk.now()
    sup3 = _new_supervisor_for_restart(
        store, relay, clk, reachable_fn=lambda: False, sent=sent, ledger=ledger, max_wait=max_wait
    )
    assert sup3.run(HEAD, task="follow up") == "waiting"
    assert sup3.state["phase"] == "waiting"
    assert sup3.state["hold"] is None
    assert sup3.state["network_outage"] is True
    assert sup3.state["network_outage_since"] == rc.iso(T0)
    assert sup3.state["waiting_since"] == rc.iso(released_at)


def test_invariant_jobs_and_ci_waits_terminate_on_completion_or_deadline(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    relay = _NullAdapter(repo)

    # 1. JOB-WAIT reaches terminal wake on completion, and on WAIT_TIMEOUT_SECONDS deadline
    sup_job, _store, clk, _ledger = _make_supervisor(tmp_path / "j", relay=relay)
    job_id = "j-20261220T080000Z-abcdef"
    sup_job.host.job_status = lambda jid: {"id": jid, "status": "running"} if jid == job_id else None
    wait_job = {
        "jobs": [job_id],
        "ci": [],
        "started_at": rc.iso(clk.now()),
        "last_job_poll": None,
        "last_ci_poll": None,
    }
    report = rc.TurnReport(outcome="success", agent="claude", detail="ok", turn_id=f"{HEAD}/turn-001")
    res_job = sup_job._poll_external_wait(wait_job, report)
    assert isinstance(res_job, tuple)
    assert wait_job["wake_reason"] == "wait_timeout"
    assert (clk.now() - T0).total_seconds() >= rc.WAIT_TIMEOUT_SECONDS

    # 2. CI-WAIT reaches terminal wake on WAIT_TIMEOUT_SECONDS deadline when PR remains unreadable
    sup_ci, _store2, clk2, _ledger2 = _make_supervisor(tmp_path / "c", relay=relay)
    sup_ci.host.pr_ci_status = lambda _pr, _sha: {"unreadable": True}
    wait_ci = {
        "jobs": [],
        "ci": [{"pr": 42, "sha": "a" * 40}],
        "started_at": rc.iso(clk2.now()),
        "last_job_poll": None,
        "last_ci_poll": None,
    }
    res_ci = sup_ci._poll_external_wait(wait_ci, report)
    assert isinstance(res_ci, tuple)
    assert wait_ci["wake_reason"] == "remote_unreadable"
    assert (clk2.now() - T0).total_seconds() >= rc.WAIT_TIMEOUT_SECONDS


def test_invariant_auth_wait_holds_when_no_timed_provider_available(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    relay = _NullAdapter(repo)
    sup, _store, _clk, _ledger = _make_supervisor(tmp_path, relay=relay)
    for agent in rc.AGENTS:
        sup.state["cooldowns"][agent] = {
            "until": None,
            "source": "auth",
            "reason": "auth",
            "since": rc.iso(T0),
            "question": "L-q1",
        }
    res = sup._wait_or_hold(lambda a: f"resume {a}")
    assert res == "held"
    assert sup.state["hold"]["reason"] == "no_provider_available"


# ---------------------------------------------------------------------------
# Invariant 3: Store.save/Store.load round-trips & validate_state rejects malformed invariants


def test_invariant_store_round_trips_pending_hold_and_last_launch_error(tmp_path: Path) -> None:
    store = rc.Store(tmp_path / "control")
    state = rc.default_state()
    pending = {
        "nonce": "rc-20261220T080000Z-12345678",
        "agent": "claude",
        "parent": HEAD,
        "started_at": rc.iso(T0),
        "pid": 12345,
        "pid_start": 999,
        "fingerprint": "fp0",
        "attempt": 2,
    }
    hold = {
        "reason": "attempt_unresolved",
        "at": rc.iso(T0),
        "attempt": 2,
        "turn": f"{HEAD}/turn-002",
        "detail": "exit 1 diagnostics",
    }
    last_launch_error = {
        "message": "relay exited 1",
        "attempt_id": "rc-20261220T080000Z-12345678",
        "ts": rc.iso(T0),
    }
    state["phase"] = "held"
    state["pending"] = pending
    state["hold"] = hold
    state["last_launch_error"] = last_launch_error

    store.save(state, T0)
    loaded = store.load()
    assert loaded["pending"] == pending
    assert loaded["hold"] == hold
    assert loaded["last_launch_error"] == last_launch_error


@pytest.mark.parametrize(
    ("mutator", "expected_error"),
    [
        (lambda s: s.update({"hold": {"at": rc.iso(T0)}}), "bad hold record"),
        (lambda s: s.update({"hold": {"reason": "attempt_unresolved"}}), "bad hold record"),
        (lambda s: s.update({"hold": {"reason": "", "at": rc.iso(T0)}}), "bad hold record"),
        (lambda s: s.update({"hold": {"reason": "attempt_unresolved", "at": "not-a-ts"}}), "bad hold record"),
        (lambda s: s.update({"phase": "held", "hold": None}), "bad hold record"),
        (lambda s: s.update({"pending": {"nonce": "rc-1"}}), "bad pending attempt"),
        (lambda s: s.update({"last_launch_error": 12345}), "bad last_launch_error"),
        (lambda s: s.update({"wait": {"jobs": [], "ci": [], "started_at": rc.iso(T0)}}), "bad wait record"),
    ],
)
def test_invariant_validate_state_rejects_malformed_records(
    mutator: Any, expected_error: str
) -> None:
    state = rc.default_state()
    mutator(state)
    assert rc_state.validate_state(state) == expected_error


# ---------------------------------------------------------------------------
# Invariant 4: Real launch path (NO MOCK of RelayAdapter.start or subprocess)


def test_invariant_real_launch_immediate_exit1_redacts_stderr_and_holds(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".agent-relay" / "sessions").mkdir(parents=True)
    fake_api_key = "sk-" + "invarianttestsecret" + "0001"
    fake_bearer = "bearer_" + "tokensecret" + "9999"

    script = _write_executable(
        tmp_path / "relay-fail.sh",
        "#!/bin/sh\n"
        f"echo 'fatal: relay bootstrap failed OPENAI_API_KEY={fake_api_key}' >&2\n"
        f"echo 'Authorization: Bearer {fake_bearer}' >&2\n"
        "exit 1\n",
    )
    adapter = rc.RelayAdapter(
        repo,
        binary=str(script),
        env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"},
        turn_wall=10.0,
    )
    sup, store, _clk, _ledger = _make_supervisor(tmp_path, relay=adapter)
    prev = rc.TurnReport(
        outcome="transient",
        agent="claude",
        detail="network blip",
        harness_cause="provider_network",
        turn_id=f"{HEAD}/turn-001",
    )

    result = sup._launch("claude", "[relay-continuity attempt {nonce}]\nRun task", prev)
    assert result == "held"
    assert sup.state["phase"] == "held"
    assert sup.state["pending"] is None
    assert sup.state["hold"]["reason"] == "attempt_unresolved"
    detail = sup.state["hold"]["detail"]
    assert "fatal: relay bootstrap failed" in detail
    assert "[redacted]" in detail
    assert fake_api_key not in detail
    assert fake_bearer not in detail
    # Real subprocess launch did occur -> transient strike counted once
    assert sup.state["counters"].get("transient_claude") == 1

    reloaded = store.load()
    assert reloaded["hold"]["detail"] == detail
    journal = [json.loads(line) for line in store.journal_path.read_text(encoding="utf-8").splitlines()]
    assert any(e.get("event") == "launch" for e in journal)
    assert any(e.get("event") == "settle" and e.get("outcome") == "unresolved" for e in journal)


def test_invariant_real_launch_missing_binary_oserror_does_not_count_strike(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".agent-relay" / "sessions").mkdir(parents=True)
    missing = tmp_path / "does-not-exist-relay"
    adapter = rc.RelayAdapter(
        repo,
        binary=str(missing),
        env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"},
        turn_wall=10.0,
    )
    sup, _store, _clk, _ledger = _make_supervisor(tmp_path, relay=adapter)
    prev = rc.TurnReport(
        outcome="transient",
        agent="claude",
        detail="network blip",
        harness_cause="provider_network",
        turn_id=f"{HEAD}/turn-001",
    )

    result = sup._launch("claude", "[relay-continuity attempt {nonce}]\nRun task", prev)
    assert result == "held"
    assert sup.state["hold"]["reason"] == "relay_invocation_failed"
    assert sup.state["pending"] is None
    assert sup.state["counters"].get("transient_claude", 0) == 0


def test_invariant_real_launch_catalog_refused_does_not_count_strike(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".agent-relay" / "sessions").mkdir(parents=True)
    script = _write_executable(tmp_path / "relay-unused.sh", "#!/bin/sh\nexit 0\n")
    adapter = rc.RelayAdapter(
        repo,
        binary=str(script),
        env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "1"},
        turn_wall=10.0,
    )
    sup, _store, _clk, _ledger = _make_supervisor(tmp_path, relay=adapter)
    prev = rc.TurnReport(
        outcome="transient",
        agent="claude",
        detail="network blip",
        harness_cause="provider_network",
        turn_id=f"{HEAD}/turn-001",
    )

    result = sup._launch("claude", "[relay-continuity attempt {nonce}]\nRun task", prev)
    assert isinstance(result, rc.TurnReport)
    assert result.outcome == "quota"
    assert result.detail == "catalog:catalog_unavailable"
    assert sup.state["pending"] is None
    assert sup.state["counters"].get("transient_claude", 0) == 0


def test_invariant_real_launch_creates_session_dir_and_settles_success(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".agent-relay" / "sessions").mkdir(parents=True)
    sid = "20261220-080000-real01"

    script = _write_executable(
        tmp_path / "relay-ok.py",
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

args = sys.argv[1:]
repo = Path(args[args.index("--repo") + 1])
task = args[args.index("-t") + 1]
sid = {sid!r}
turn_dir = repo / ".agent-relay" / "sessions" / sid / "turns" / "turn-001"
turn_dir.mkdir(parents=True, exist_ok=True)
(turn_dir / "prompt.md").write_text(f"## Task\\n{{task}}\\n", encoding="utf-8")
events = [
    {{"type": "system", "subtype": "init"}},
    {{"type": "assistant", "message": {{"content": [{{"type": "text", "text": "done"}}], "usage": {{"input_tokens": 120}}}}}},
    {{"type": "result", "subtype": "success", "is_error": False, "result": "done\\nRELAY_STATUS: {{\\"status\\": \\"propose_done\\"}}", "terminal_reason": "completed"}},
]
(turn_dir / "output.jsonl").write_text("".join(json.dumps(e) + "\\n" for e in events), encoding="utf-8")
(turn_dir / "last-message.txt").write_text("done\\nRELAY_STATUS: {{\\"status\\": \\"propose_done\\"}}\\n", encoding="utf-8")
(turn_dir / "state.json").write_text(json.dumps({{"agent_key": "claude", "status": "propose_done"}}), encoding="utf-8")
print(json.dumps({{"session_id": sid}}))
""",
    )
    adapter = rc.RelayAdapter(
        repo,
        binary=str(script),
        env={"JARVISOS_ACCOUNT_MODEL_RESOLUTION": "0"},
        turn_wall=10.0,
    )
    sup, store, _clk, _ledger = _make_supervisor(tmp_path, relay=adapter)
    prev = rc.TurnReport(outcome="success", agent="claude", detail="ok", turn_id=f"{HEAD}/turn-001")

    report = sup._launch("claude", "[relay-continuity attempt {nonce}]\nComplete real turn", prev)
    assert isinstance(report, rc.TurnReport)
    assert report.outcome == "success"
    assert report.agent == "claude"
    assert sup.state["head_session"] == sid
    assert sid in sup.state["chain"]
    assert sup.state["pending"] is None
    assert (repo / ".agent-relay" / "sessions" / sid / "turns" / "turn-001" / "output.jsonl").is_file()

    journal = [json.loads(line) for line in store.journal_path.read_text(encoding="utf-8").splitlines()]
    assert any(e.get("event") == "settle" and e.get("session") == sid and e.get("outcome") == "success" for e in journal)
