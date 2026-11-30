"""Offline acceptance tests for the single-login Claude renewal check."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_relay_continuity import rc

from app.modules.coding import provider_quota as pq

supervisor = sys.modules["relay_continuity_supervisor"]
NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)
EXPIRED = int((NOW - timedelta(hours=1)).timestamp() * 1000)
LATER = int((NOW + timedelta(hours=1)).timestamp() * 1000)
FAKE_ACCESS = "fake_access_marker_for_test_only"
FAKE_REFRESH = "fake_refresh_marker_for_test_only"


def credentials(path: Path, expiry: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"claudeAiOauth": {"accessToken": FAKE_ACCESS, "refreshToken": FAKE_REFRESH,
                                                    "expiresAt": expiry}}), encoding="utf-8")


def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cred: Path, mode: str) -> None:
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text(f"#!{sys.executable}\n" + '''import json, os, sys
from pathlib import Path
path = Path(os.environ["FAKE_CREDENTIALS"])
args = sys.argv[1:]
mode = os.environ["FAKE_MODE"]
if mode == "auth" and args[:2] == ["auth", "status"]:
    print("Please run /login", file=sys.stderr)
    sys.exit(1)
if mode == "transient":
    print("network error", file=sys.stderr)
    sys.exit(1)
if mode == "quota":
    print("usage limit reached", file=sys.stderr)
    sys.exit(1)
if mode == "status" and args[:2] == ["auth", "status"] or mode == "probe" and args[:1] == ["-p"]:
    data = json.loads(path.read_text())
    data["claudeAiOauth"]["expiresAt"] = int(os.environ["FAKE_LATER"])
    path.write_text(json.dumps(data))
print("ok")
''', encoding="utf-8")
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", str(binary.parent) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("FAKE_CREDENTIALS", str(cred))
    monkeypatch.setenv("FAKE_MODE", mode)
    monkeypatch.setenv("FAKE_LATER", str(LATER))


def host(now: datetime = NOW) -> supervisor.Host:
    return supervisor.Host(relay=None, now=lambda: now, log=lambda _: None)


@pytest.mark.parametrize(("mode", "via"), [("status", "auth_status"), ("probe", "minimal_turn")])
def test_renewal_uses_claude_code_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, via: str) -> None:
    home = tmp_path / "home"
    cred = home / ".claude" / ".credentials.json"
    credentials(cred, EXPIRED)
    monkeypatch.setenv("HOME", str(home))
    fake_cli(tmp_path, monkeypatch, cred, mode)
    root = tmp_path / "control"
    assert supervisor.renewal_check(root, host(), safe=True) == "renewed"
    state_text = (root / "claude-renewal.json").read_text()
    state = json.loads(state_text)
    assert state["outcome"] == "renewed" and state["via"] == via
    assert supervisor.renewal_check(root, host(), safe=True) is None
    monkeypatch.setattr(pq, "_resolve_claude_credentials_path", lambda: (cred, True))
    monkeypatch.setattr(pq, "_fetch_claude_usage", lambda token, **kw: (
        {"five_hour": {"utilization": 40, "resets_at": (NOW + timedelta(hours=3)).isoformat()}}, None))
    fresh, error = pq.read_claude_limits(now=NOW)
    assert error is None and fresh["status"] == "ok" and fresh["windows"][0]["used_percent"] == 40
    assert FAKE_ACCESS not in state_text and FAKE_REFRESH not in state_text
    assert FAKE_ACCESS not in json.dumps(fresh) and FAKE_REFRESH not in json.dumps(fresh)


def test_auth_failure_notifies_once_and_panel_is_unauthenticated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    cred = home / ".claude" / ".credentials.json"
    credentials(cred, EXPIRED)
    monkeypatch.setenv("HOME", str(home))
    fake_cli(tmp_path, monkeypatch, cred, "auth")
    root = tmp_path / "control"
    notes: list[tuple[str, str]] = []
    messages: list[str] = []
    h = supervisor.Host(relay=None, now=lambda: NOW, log=lambda _: None,
                        ledger=lambda kind, message: notes.append((kind, message)) or "q1",
                        auth_cred_fingerprint=lambda _: "fake-fingerprint")
    sup = supervisor.Supervisor(rc.Store(root), h, sender=lambda message: messages.append(message) or None)

    def failed(expiry: int) -> None:
        report = sys.modules["relay_continuity_turns"].TurnReport(
            outcome="auth", agent="claude", detail="renewal failed", turn_id=f"renewal:{expiry}")
        sup.set_cooldown("claude", report)

    assert supervisor.renewal_check(root, h, safe=True, on_auth_failed=failed) == "auth_failed"
    assert supervisor.renewal_check(root, h, safe=True, on_auth_failed=failed) is None
    assert len([kind for kind, _ in notes if kind == "question"]) == 1
    assert len(messages) == 1
    monkeypatch.setattr(pq, "_resolve_control_root", lambda: root)
    assert pq._claude_waiting(EXPIRED)[0]["status"] == "unauthenticated"
    all_output = json.dumps([notes, messages, json.loads((root / "claude-renewal.json").read_text())])
    assert FAKE_ACCESS not in all_output and FAKE_REFRESH not in all_output


@pytest.mark.parametrize("mode", ["transient", "quota"])
def test_transient_backoff_and_no_notice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    home = tmp_path / "home"
    cred = home / ".claude" / ".credentials.json"
    credentials(cred, EXPIRED)
    monkeypatch.setenv("HOME", str(home))
    fake_cli(tmp_path, monkeypatch, cred, mode)
    root = tmp_path / "control"
    notices: list[int] = []
    assert supervisor.renewal_check(root, host(), safe=True, on_auth_failed=notices.append) == "transient"
    assert supervisor.renewal_check(root, host(), safe=True, on_auth_failed=notices.append) is None
    assert supervisor.renewal_check(root, host(NOW + timedelta(minutes=10)), safe=True,
                                    on_auth_failed=notices.append) == "transient"
    state = json.loads((root / "claude-renewal.json").read_text())
    assert state["attempts"] == 2
    assert state["next_allowed_at"] == "2026-11-30T12:30:00Z"
    assert notices == []
    assert pq.normalize_window({"id": "five_hour", "used_percent": 100,
                                "resets_at": "2026-11-30T11:00:00Z"}, NOW,
                               NOW - timedelta(hours=2))["exhausted"] is False


def test_timeout_is_transient(tmp_path: Path) -> None:
    def timeout() -> str:
        raise subprocess.TimeoutExpired("fake-claude", 20)

    h = supervisor.Host(relay=None, now=lambda: NOW, renewal_credentials=lambda: (EXPIRED, True),
                        renewal_status=timeout, renewal_probe=timeout)
    assert supervisor.renewal_check(tmp_path, h, safe=True) == "transient"


def test_cli_success_without_later_expiry_is_not_renewed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    cred = home / ".claude" / ".credentials.json"
    credentials(cred, EXPIRED)
    monkeypatch.setenv("HOME", str(home))
    fake_cli(tmp_path, monkeypatch, cred, "none")
    assert supervisor.renewal_check(tmp_path / "control", host(), safe=True) == "transient"
    state = json.loads((tmp_path / "control" / "claude-renewal.json").read_text())
    assert state["via"] is None and state["outcome"] == "transient"


def test_active_or_starting_turn_blocks_check(tmp_path: Path) -> None:
    root = tmp_path / "control"
    calls: list[str] = []
    starting = {"nonce": "starting", "agent": "claude", "parent": None, "started_at": NOW.isoformat(),
                "pid": None, "pid_start": None, "fingerprint": "", "attempt": 1}
    for phase, pending in (("running", None), ("idle", starting)):
        state = rc.default_state()
        state["phase"] = phase
        state["pending"] = pending
        rc.Store(root).save(state, NOW)
        assert rc.serve_step(root, lambda *_: None, conflicts=lambda: [], renewal=lambda: calls.append("ran")) == "empty"
    assert calls == []


def test_panel_keeps_dated_old_reading_without_exhaustion() -> None:
    current = [NOW]
    readings = [{"claude": {"status": "ok", "as_of": NOW.isoformat(), "windows": [
        {"id": "five_hour", "used_percent": 100, "resets_at": (NOW + timedelta(minutes=30)).isoformat()}]},
        "free_models": [], "prepaid_balances": []}]
    cache = pq.QuotaCache(reader=lambda: readings[0], clock=lambda: current[0])
    assert cache.get()["providers"][0]["windows"][0]["exhausted"] is True
    current[0] += timedelta(hours=2)
    readings[0] = {"claude": {"status": "waiting_renewal", "reason": "waiting_next_claude_use", "windows": []},
                   "free_models": [], "prepaid_balances": []}
    claude = cache.get(refresh=True)["providers"][0]
    assert claude["status"] == "waiting_renewal" and claude["as_of"] == NOW.isoformat().replace("+00:00", "Z")
    old = claude["windows"][0]
    assert old["used_percent"] is None and old["last_used_percent"] == 100
    assert old["last_as_of"] == claude["as_of"] and old["exhausted"] is False


def test_panel_recovers_last_relay_reading_after_backend_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pq, "read_all", lambda **_: {"claude": {"status": "waiting_renewal", "windows": []},
                                                     "free_models": [], "prepaid_balances": []})
    snapshot = {"agents": [{"agent_key": "claude", "status": "ok", "as_of": (NOW - timedelta(hours=2)).isoformat(),
                            "windows": [{"id": "five_hour", "used_percent": 100,
                                         "resets_at": (NOW - timedelta(hours=1)).isoformat()}]}]}
    monkeypatch.setattr(pq, "_run", lambda *a, **k: (json.dumps(snapshot), None))
    cache = pq.QuotaCache(reader=pq.read_all, clock=lambda: NOW)
    claude = cache.get()["providers"][0]
    assert claude["status"] == "waiting_renewal"
    assert claude["windows"][0]["last_used_percent"] == 100
    assert claude["windows"][0]["exhausted"] is False
