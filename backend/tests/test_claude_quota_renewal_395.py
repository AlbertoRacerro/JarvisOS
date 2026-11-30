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


@pytest.fixture(autouse=True)
def isolate_claude_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("JARVISOS_CLAUDE_CONFIG_DIR", raising=False)


def credentials(path: Path, expiry: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"claudeAiOauth": {"accessToken": FAKE_ACCESS, "refreshToken": FAKE_REFRESH,
                                                    "expiresAt": expiry}}), encoding="utf-8")


def fake_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cred: Path, mode: str) -> None:
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text(f"#!{sys.executable}\n" + '''import json, os, sys
from pathlib import Path
config = os.environ.get("CLAUDE_CONFIG_DIR")
path = (Path(config) if config else Path.home() / ".claude") / ".credentials.json"
if path.resolve() != Path(os.environ["FAKE_CREDENTIALS"]).resolve():
    sys.exit(2)
args = sys.argv[1:]
mode = os.environ["FAKE_MODE"]
if mode == "auth" and args[:2] == ["auth", "status"]:
    print("Please run /login", file=sys.stderr)
    sys.exit(1)
if mode == "transient":
    print("network error", file=sys.stderr)
    sys.exit(1)
if mode == "combined":
    print("Token refresh failed: network error", file=sys.stderr)
    sys.exit(1)
if mode == "auth_and_network":
    print("Token refresh failed: network error; invalid_grant", file=sys.stderr)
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


def test_renewal_uses_pinned_cli_login_through_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    canonical = home / ".claude" / ".credentials.json"
    credentials(canonical, EXPIRED)
    pinned_dir = tmp_path / "pinned_claude"
    cred = pinned_dir / ".credentials.json"
    credentials(cred, EXPIRED)
    linked_dir = tmp_path / "linked_claude"
    linked_dir.symlink_to(pinned_dir, target_is_directory=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(linked_dir))
    monkeypatch.setenv("JARVISOS_CLAUDE_CONFIG_DIR", str(pinned_dir))
    fake_cli(tmp_path, monkeypatch, cred, "status")

    assert supervisor.default_renewal_credentials() == (EXPIRED, True)
    assert supervisor.renewal_check(tmp_path / "control", host(), safe=True) == "renewed"
    assert json.loads(cred.read_text())["claudeAiOauth"]["expiresAt"] == LATER
    assert json.loads(canonical.read_text())["claudeAiOauth"]["expiresAt"] == EXPIRED
    resolved, configured = pq._resolve_claude_credentials_path()
    assert configured is True and resolved is not None and resolved.resolve() == cred.resolve()


def test_quota_only_override_is_the_owner_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    canonical = home / ".claude" / ".credentials.json"
    credentials(canonical, EXPIRED)
    quota_dir = tmp_path / "quota_login"
    cred = quota_dir / ".credentials.json"
    credentials(cred, EXPIRED)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("JARVISOS_CLAUDE_CONFIG_DIR", str(quota_dir))
    fake_cli(tmp_path, monkeypatch, cred, "status")

    assert supervisor._claude_credentials_path() == cred
    assert pq._resolve_claude_credentials_path() == (cred, True)
    assert supervisor.renewal_check(tmp_path / "control", host(), safe=True) == "renewed"
    assert json.loads(cred.read_text())["claudeAiOauth"]["expiresAt"] == LATER
    assert json.loads(canonical.read_text())["claudeAiOauth"]["expiresAt"] == EXPIRED


def test_renewal_fails_closed_for_divergent_cli_and_quota_logins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    credentials(home / ".claude" / ".credentials.json", EXPIRED)
    cli_dir = tmp_path / "cli_login"
    credentials(cli_dir / ".credentials.json", EXPIRED)
    quota_dir = tmp_path / "quota_login"
    credentials(quota_dir / ".credentials.json", EXPIRED)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cli_dir))
    monkeypatch.setenv("JARVISOS_CLAUDE_CONFIG_DIR", str(quota_dir))
    calls: list[str] = []
    h = supervisor.Host(relay=None, now=lambda: NOW, renewal_status=lambda: calls.append("status") or "ok")

    assert supervisor.default_renewal_credentials() is None
    assert pq._resolve_claude_credentials_path() == (None, True)
    assert supervisor.renewal_check(tmp_path / "control", h, safe=True) is None
    assert calls == []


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


@pytest.mark.parametrize("mode", ["transient", "combined", "quota"])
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


def test_explicit_auth_error_survives_network_wrapper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    cred = home / ".claude" / ".credentials.json"
    credentials(cred, EXPIRED)
    monkeypatch.setenv("HOME", str(home))
    fake_cli(tmp_path, monkeypatch, cred, "auth_and_network")
    notices: list[int] = []

    assert supervisor.renewal_check(tmp_path / "control", host(), safe=True,
                                    on_auth_failed=notices.append) == "auth_failed"
    assert notices == [EXPIRED]


def test_interrupted_check_reserves_expiry_without_retry(tmp_path: Path) -> None:
    root = tmp_path / "control"
    root.mkdir()
    (root / "claude-renewal.json").write_text(json.dumps({
        "expires_at": EXPIRED, "attempted_at": (NOW - timedelta(hours=2)).isoformat(),
        "outcome": "in_progress", "renewal_in_progress": True, "attempts": 1,
    }), encoding="utf-8")
    calls: list[str] = []
    expiry = [EXPIRED]
    h = supervisor.Host(relay=None, now=lambda: NOW, renewal_credentials=lambda: (expiry[0], True),
                        renewal_status=lambda: calls.append("status") or "ok",
                        renewal_probe=lambda: calls.append("probe") or "ok")

    assert supervisor.renewal_check(root, h, safe=True) is None
    assert calls == []
    assert json.loads((root / "claude-renewal.json").read_text())["outcome"] == "in_progress"
    expiry[0] += 1
    assert supervisor.renewal_check(root, h, safe=True) == "transient"
    assert calls == ["status", "probe"]
    assert json.loads((root / "claude-renewal.json").read_text())["attempts"] == 1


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


def test_renewal_excludes_coordinator_starting_after_conflict_check(tmp_path: Path) -> None:
    import fcntl

    repo = tmp_path / "repo"
    lease_path = repo / ".agent-relay" / "locks" / "coordinator.lease"
    lease_path.parent.mkdir(parents=True)
    root = tmp_path / "control"
    external = None
    calls: list[str] = []

    def conflict_check_with_starting_coordinator() -> list[str]:
        nonlocal external
        external = lease_path.open("a+")
        fcntl.flock(external, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return []

    assert rc.serve_step(root, lambda *_: None, conflicts=conflict_check_with_starting_coordinator,
                         renewal=lambda: calls.append("ran"), repo=repo) == "empty"
    assert calls == []
    assert external is not None
    external.close()

    def renewal_while_lease_is_exclusive() -> None:
        contender = lease_path.open("a+")
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(contender, fcntl.LOCK_SH | fcntl.LOCK_NB)
        finally:
            contender.close()
        calls.append("ran")

    assert rc.serve_step(root, lambda *_: None, conflicts=lambda: [],
                         renewal=renewal_while_lease_is_exclusive, repo=repo) == "empty"
    assert calls == ["ran"]
    with lease_path.open("a+") as contender:
        fcntl.flock(contender, fcntl.LOCK_SH | fcntl.LOCK_NB)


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
