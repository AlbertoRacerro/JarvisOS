"""Spec 420: a rejected agy model name fails over instead of holding."""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from test_relay_continuity import T0, Env, rc

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load(name: str, filename: str) -> Any:
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ra = rc.relay_argon
aw = _load("agy_worker", "agy_worker.py")
wr = _load("worker_routing", "worker_routing.py")

REJECTED_STDERR = (
    'error: invalid model selection (--model "gemini-3.8-flash-high" --effort ""): '
    "model gemini-3.8-flash-high is not recognized as a known model or custom model in settings\n"
    "Available models:\n  Gemini 4 Neon (Medium)\n"
)


def _pool(name: str, free: float = 0.8) -> Any:
    return wr.Pool(name, {"5h": free, "weekly": free}, free)


def _all_pools() -> dict[str, Any]:
    return {
        "gemini": _pool("gemini", 0.9),
        "argon": _pool("argon", 0.8),
        "codex": _pool("codex", 0.8),
        "claude": _pool("claude", 0.7),
        "copilot": wr.Pool("copilot", {"monthly": 0.8}, 0.8),
        "agy3p": _pool("agy3p", 0.7),
    }


def _write_native_turn(
    tmp: Path,
    events: list[dict[str, Any]] | str,
    *,
    agent: str = "neon",
    model: str = "gemini-4-neon-medium",
    stderr: str = "",
    exit_code: int = 1,
) -> Path:
    turn = tmp / "sessions/20261202-221219-8b822f/turns/turn-001"
    turn.mkdir(parents=True, exist_ok=True)
    (turn / "state.json").write_text(json.dumps({"agent_key": agent, "status": "continue"}), encoding="utf-8")
    if isinstance(events, str):
        (turn / "output.jsonl").write_text(events, encoding="utf-8")
    else:
        (turn / "output.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    (turn / "stderr.log").write_text(stderr, encoding="utf-8")
    meta = {
        "schema": "argon-coordinator.v1",
        "agent": agent,
        "launched": True,
        "exit_code": exit_code,
        "quota": [],
        "reason": None,
        "model": model,
    }
    (turn / "native-result.json").write_text(json.dumps(meta), encoding="utf-8")
    return turn


# ---------------------------------------------------------------------------
# Criterion 1: harness_cause -> model_invalid, failure_class -> model_unavailable


def test_criterion_1_harness_cause_and_failure_class() -> None:
    err = ra.native_error(REJECTED_STDERR)
    assert err is not None
    assert ra.harness_cause(err) == ("model_invalid", "model_invalid")
    assert ra.harness_cause(REJECTED_STDERR) == ("model_invalid", "model_invalid")

    # Unknown errors never classify as model_invalid.
    assert ra.harness_cause(ra.native_error("error: something else went wrong\n")) is None
    assert ra.harness_cause({"status": "FAILED_PRECONDITION", "short_error": "disk full"}) is None

    # Rejected model overrides stream_status_ERROR -> model_unavailable; other stream errors stay harness.
    assert aw.failure_class("failed", "stream_status_ERROR", REJECTED_STDERR) == "model_unavailable"
    assert aw.failure_class("failed", "exit_code_1", REJECTED_STDERR) == "model_unavailable"
    assert aw.failure_class("failed", "stream_status_ERROR", "generic stream error\n") == "harness"
    assert aw.failure_class("failed", "stream_status_ERROR", "") == "harness"


def test_criterion_1_cmd_run_prints_model_unavailable_advice(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fake_result = {
        "status": "failed",
        "reason": "stream_status_ERROR",
        "failure_class": "model_unavailable",
        "diff_bytes": 0,
        "conversation_id": None,
    }
    monkeypatch.setattr(aw, "execute", lambda args: (Path("/tmp/fake/result.json"), fake_result))
    code = aw.cmd_run(aw.build_parser().parse_args(["run", "--task-file", "/tmp/t", "--worktree", "/tmp/w"]))
    assert code == 1
    out = capsys.readouterr().out
    assert "failure_class: model_unavailable (this model name is not available on this account: route to another worker)" in out


# ---------------------------------------------------------------------------
# Criterion 2: pick skips a model with a model_unavailable record newer than 24 h


def test_criterion_2_pick_skips_recent_model_unavailable(tmp_path: Path) -> None:
    now = datetime(2026, 12, 3, 21, 0, tzinfo=UTC)
    rf = tmp_path / "worker-outcomes.jsonl"
    wr.record(
        task="t-unavail",
        kind="feature",
        worker="hydrogen-high",
        failure="model_unavailable",
        record_file=rf,
        now=now - timedelta(hours=2),
    )

    outcomes = wr.load_records(rf)
    decision = wr.decide("medium", "high", _all_pools(), outcomes=outcomes, now=now)
    assert decision["status"] == "ok"
    assert decision["worker"] == "argon-high"
    skipped = next(s for s in decision["skipped"] if s["worker"] == "hydrogen-high")
    assert skipped["skipped"] == "model_unavailable"

    # After 24 h (2 h + 23 h = 25 h > 24 h), hydrogen-high is eligible again.
    expired_decision = wr.decide("medium", "high", _all_pools(), outcomes=outcomes, now=now + timedelta(hours=23))
    assert expired_decision["status"] == "ok"
    assert expired_decision["worker"] == "hydrogen-high"
    assert not any(s["worker"] == "hydrogen-high" for s in expired_decision["skipped"])


def test_criterion_2_pick_cli_with_fake_record_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rf = tmp_path / "worker-outcomes.jsonl"
    wr.record(
        task="t-unavail-cli",
        kind="feature",
        worker="hydrogen-high",
        failure="model_unavailable",
        record_file=rf,
    )
    monkeypatch.setattr(wr, "resolve_pools", lambda _qf: _all_pools())
    exit_code = wr.main(["pick", "--difficulty", "medium", "--risk", "high", "--record-file", str(rf), "--json"])
    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["worker"] == "argon-high"
    assert any(s["worker"] == "hydrogen-high" and s["skipped"] == "model_unavailable" for s in payload["skipped"])


# ---------------------------------------------------------------------------
# Criterion 3: mission turn rejection -> model_invalid, 6 h per-agent cooldown, failover, Italian alert


def test_criterion_3_mission_turn_only_rejection_classifies_and_fails_over(tmp_path: Path) -> None:
    # Real agy rejection shape: single ERROR result event with num_turns=0, no init event, plain stderr.
    rejection_events = [
        {
            "event": "result",
            "result": {
                "conversation_id": "",
                "status": "ERROR",
                "response": "",
                "error": 'invalid model selection (--model "gemini-4-neon-medium" --effort ""): '
                         "model gemini-4-neon-medium is not recognized as a known model or custom model in settings",
                "duration_seconds": 0,
                "num_turns": 0,
                "usage": {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0},
                "finished_reason": "error",
            },
        }
    ]
    turn = _write_native_turn(tmp_path, rejection_events, agent="neon", stderr=REJECTED_STDERR)
    report = rc.classify_turn(turn)
    assert report.outcome == "model_invalid"
    assert report.harness_cause == "model_invalid"
    assert rc.gate(report) is None

    # Empty output.jsonl with rejected-model stderr also classifies as model_invalid (no output_missing hold).
    empty_turn = _write_native_turn(tmp_path / "empty", [], agent="neon", stderr=REJECTED_STDERR)
    empty_report = rc.classify_turn(empty_turn)
    assert empty_report.outcome == "model_invalid"
    assert empty_report.harness_cause == "model_invalid"
    assert rc.gate(empty_report) is None

    # Drive the supervisor with fake clock: 6 h per-agent cooldown, no hold, failover to another agent, Italian notification.
    env = Env(tmp_path / "sup")
    env.relay.argon_limits = lambda agent="argon": {
        "as_of": rc.iso(env.clock.now()),
        "windows": [{"id": "gemini-5h", "used_percent": 10.0, "disabled": False}],
    }
    sup = env.supervisor()
    sup.state = sup.store.load()
    sup.notifier = rc.Notifier(sup.state, sender=sup.sender, log=sup.host.log)
    sup.state["agent"] = "neon"
    sup.state["head_session"] = "20261202-221219-8b822f"
    sup.save()

    decision = sup._decide(report, None)
    assert isinstance(decision, tuple), f"expected failover tuple, got {decision!r}"
    next_agent, _prompt = decision
    assert next_agent != "neon"
    assert sup.state["phase"] != "held"

    cd = sup.state["cooldowns"]["neon"]
    assert cd["source"] == "model_invalid"
    assert cd["reason"] == "model_invalid"
    assert cd["until"] == rc.iso(T0 + timedelta(hours=6))

    # One Italian notification naming the agent was sent.
    model_invalid_msgs = [m for m in env.sent if "neon" in m and "Modello non riconosciuto" in m]
    assert len(model_invalid_msgs) == 1

    # Cooldown is per-agent, never per-pool: hydrogen (same Gemini pool) remains available,
    # and a fresh quota reading with headroom does NOT clear neon's model_invalid cooldown early.
    env.clock.t = T0 + timedelta(minutes=5)
    assert sup.available("neon") is False
    assert sup.available("hydrogen") is True

    # Advancing fake clock past 6 h lets the cooldown expire by itself.
    env.clock.t = T0 + timedelta(hours=6, seconds=1)
    assert sup.available("neon") is True


def test_criterion_3_tool_call_or_effect_with_rejection_text_still_uses_gate(tmp_path: Path) -> None:
    # A turn that executed a tool call before failing with the same stderr text must still go through the gate.
    events_with_tool = [
        {
            "event": "step_update",
            "step_update": {
                "step_index": 1,
                "state": "ACTIVE",
                "conversation_id": "conv-1",
                "step_type": "tool",
                "tool_name": "run_command",
                "tool_info": {"parameters": {"CommandLine": "git push origin main"}},
            },
        },
        {
            "event": "result",
            "result": {
                "conversation_id": "conv-1",
                "status": "ERROR",
                "response": "",
                "error": "invalid model selection",
                "num_turns": 1,
            },
        },
    ]
    turn = _write_native_turn(tmp_path / "with_tool", events_with_tool, agent="neon", stderr=REJECTED_STDERR)
    report = rc.classify_turn(turn)
    assert report.outcome != "model_invalid"
    assert rc.gate(report) == "output_unparseable"

    # Corrupt JSON line with the same stderr also still hits output_unparseable.
    corrupt_turn = _write_native_turn(tmp_path / "corrupt", "{not-json\n", agent="neon", stderr=REJECTED_STDERR)
    corrupt_report = rc.classify_turn(corrupt_turn)
    assert corrupt_report.outcome != "model_invalid"
    assert rc.gate(corrupt_report) == "output_unparseable"


# ---------------------------------------------------------------------------
# Criterion 4: pick never returns flash, flash-medium, or flash-high


def test_criterion_4_flash_rows_removed_from_routing_and_fixed_models() -> None:
    dead = {"flash", "flash-medium", "flash-high"}
    assert dead.isdisjoint({m.key for m in wr.MODELS})
    assert dead.isdisjoint(set(aw.FIXED_MODELS))

    line = wr.summary_line(_all_pools())
    for key in dead:
        assert f"{key} t" not in line

    for diff in ("low", "medium", "high"):
        for risk in ("low", "medium", "high"):
            decision = wr.decide(diff, risk, _all_pools())
            assert decision["status"] == "ok"
            assert decision["worker"] not in dead
            assert dead.isdisjoint({a["worker"] for a in decision["alternatives"]})
            assert dead.isdisjoint({s["worker"] for s in decision["skipped"]})
