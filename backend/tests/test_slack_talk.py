"""Offline unit tests for scripts/slack_talk.py routing, sandbox, privacy, and no-cap guarantees."""
from __future__ import annotations

import errno
import importlib.util
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _load_slack_talk():
    if "slack_talk" in sys.modules:
        return sys.modules["slack_talk"]
    spec = importlib.util.spec_from_file_location("slack_talk", SCRIPTS / "slack_talk.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["slack_talk"] = mod
    spec.loader.exec_module(mod)
    return mod


talk = _load_slack_talk()
wr = talk.worker_routing

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
FAKE_TOKEN = "xoxb-" + "1234567890-" * 3 + "abcdefghijkl"


def _pool(name: str, free: float = 0.8, *, source: str = "live", reason: str | None = None,
          resets_in_hours: float = 72.0) -> wr.Pool:
    reset = NOW + timedelta(hours=resets_in_hours)
    if reason is not None:
        return wr.Pool(name, {}, None, reason, source)
    return wr.Pool(name, {"5h": free, "weekly": free}, free, None, source, {"5h": reset, "weekly": reset})


def _done(stdout: str, returncode: int = 0) -> SimpleNamespace:
    return SimpleNamespace(returncode=returncode, stdout=stdout)


@pytest.fixture
def clean_exclusions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "worker-exclusions.json"
    monkeypatch.setenv("WORKER_EXCLUSIONS_FILE", str(path))
    monkeypatch.delenv("JARVISOS_ACCOUNT_MODEL_RESOLUTION", raising=False)
    monkeypatch.setattr(wr.relay_argon, "subscription_settings", lambda home=None: None)
    return path


def test_only_trusted_subscribed_providers_are_selected_and_routed_by_quota(clean_exclusions: Path) -> None:
    pools = {
        "copilot": _pool("copilot", 1.0),
        "temp-free": wr.Pool("temp-free", {"free": 1.0}, 1.0, None, "live"),
        "local-ollama": wr.Pool("local-ollama", {"gpu": 1.0}, 1.0, None, "live"),
        "codex": _pool("codex", 0.9),
        "gemini": _pool("gemini", 0.5),
        "claude": _pool("claude", 0.9),
        "argon": _pool("argon", 0.7),
        "agy3p": _pool("agy3p", 0.6),
    }
    candidates = talk.select_candidates(pools, now=NOW)
    assert candidates
    assert all((m.kind, m.pool) in talk.TRUSTED_SUBSCRIBED_ROUTES for m, _ in candidates)
    assert all(m.pool not in ("copilot", "temp-free", "local-ollama") for m, _ in candidates)
    assert all(m.kind not in ("copilot", "opencode", "local") for m, _ in candidates)
    # worker_routing.FIRST_POOLS prefers gemini before codex/claude at equal tier (tier 1)
    assert candidates[0][0].pool == "gemini"


def test_snapshot_only_unreadable_and_below_reserve_pools_fail_closed(clean_exclusions: Path, tmp_path: Path) -> None:
    pools = {
        "gemini": _pool("gemini", 0.9, source="snapshot"),
        "codex": _pool("codex", 0.01),  # below reserve
        "claude": _pool("claude", reason="auth_required"),
        "argon": wr.Pool("argon", {"5h": float("nan")}, float("nan"), None, "live"),
        "agy3p": wr.Pool("agy3p", {"5h": 0.9, "weekly": 0.2}, 0.9, None, "live"),  # free != min(windows)
    }
    assert talk.select_candidates(pools, now=NOW) == []
    called = False

    def run(*_a, **_k):
        nonlocal called
        called = True
        return _done(json.dumps({"reply": "should not run"}))

    assert talk.ask("ciao", tmp_path, run=run, pools=pools, now=NOW) is None
    assert not called


def test_exclusions_file_is_respected_and_corrupt_file_fails_closed_for_all_pools(
    clean_exclusions: Path, tmp_path: Path
) -> None:
    clean_exclusions.write_text(json.dumps({
        "claude": (NOW + timedelta(days=2)).isoformat(),
        "gemini": (NOW + timedelta(days=2)).isoformat(),
    }), encoding="utf-8")
    probed: list[str] = []

    def reader_for(name: str):
        def _read():
            probed.append(name)
            return _pool(name, 0.8)
        return _read

    readers = {n: reader_for(n) for n in (*talk.TRUSTED_SUBSCRIBED_POOLS, "copilot", "temp-free")}
    pools = talk.read_trusted_pools(readers=readers, now=NOW)
    assert "claude" not in probed
    assert "gemini" not in probed
    assert "copilot" not in probed
    assert "temp-free" not in probed
    assert set(probed) == {"codex", "argon", "agy3p"}
    assert pools["claude"].free is None
    assert pools["gemini"].free is None
    assert {m.pool for m, _ in talk.select_candidates(pools, now=NOW)} == {"codex", "argon", "agy3p"}

    # Corrupt exclusions file fails closed for ALL pools (not only claude).
    clean_exclusions.write_text("{not valid json", encoding="utf-8")
    assert talk.read_trusted_pools(readers=readers, now=NOW) == {}
    assert talk.select_candidates({"codex": _pool("codex", 0.9)}, now=NOW) == []
    assert talk.ask("ciao", tmp_path, run=lambda *a, **k: pytest.fail("must not run"),
                    pools={"codex": _pool("codex", 0.9)}, now=NOW) is None

    # Non-object JSON fails closed for ALL pools.
    clean_exclusions.write_text("[]", encoding="utf-8")
    assert talk.select_candidates({"codex": _pool("codex", 0.9)}, now=NOW) == []

    # Broken symlink fails closed for ALL pools.
    clean_exclusions.unlink()
    clean_exclusions.symlink_to(tmp_path / "does-not-exist.json")
    assert talk.select_candidates({"codex": _pool("codex", 0.9)}, now=NOW) == []


def test_exclusions_file_unreadable_date_keeps_only_that_pool_excluded(clean_exclusions: Path) -> None:
    clean_exclusions.write_text(json.dumps({"codex": "not-a-date"}), encoding="utf-8")
    pools = {"codex": _pool("codex", 0.9), "gemini": _pool("gemini", 0.9)}
    assert {m.pool for m, _ in talk.select_candidates(pools, now=NOW)} == {"gemini"}


def test_read_only_sandbox_flags_and_no_lossy_limits(
    clean_exclusions: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", FAKE_TOKEN)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake-key-12345678901234567890")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-fake-openai-12345678901234567890")
    monkeypatch.setenv("GH_TOKEN", "ghp_fake1234567890")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/fake-sock")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fake-oauth-token")

    long_reply = "a" * 3200
    calls: list[dict] = []

    def fake_run(argv, *, input, timeout, env):
        calls.append({"argv": argv, "input": input, "timeout": timeout, "env": env})
        if "claude" in argv:
            return _done(json.dumps({"result": json.dumps({"reply": long_reply, "hand_over": False})}))
        if "codex" in argv:
            return _done(json.dumps({"reply": long_reply, "hand_over": False}))
        return _done(json.dumps({"status": "SUCCESS", "response": json.dumps({"reply": long_reply, "hand_over": False})}))

    sandbox = str(Path.home() / ".local/bin/jarvis-sandbox")

    # Claude converse
    out = talk.ask("ciao", tmp_path, run=fake_run, pools={"claude": _pool("claude", 0.9)}, now=NOW)
    assert out is not None and out["reply"] == long_reply
    c_call = calls[-1]
    assert c_call["argv"][:4] == [sandbox, "--cwd", str(tmp_path), "--"]
    assert "--tools" in c_call["argv"] and c_call["argv"][c_call["argv"].index("--tools") + 1] == "Read,Grep,Glob"
    assert "--allowedTools" in c_call["argv"]
    assert "--strict-mcp-config" in c_call["argv"]
    assert "--disable-slash-commands" in c_call["argv"]
    assert "--permission-mode" in c_call["argv"] and c_call["argv"][c_call["argv"].index("--permission-mode") + 1] == "dontAsk"
    assert "--no-session-persistence" in c_call["argv"]
    assert "--max-turns" not in c_call["argv"]
    assert c_call["timeout"] is None
    assert c_call["input"] == "ciao"
    for secret_var in ("SLACK_BOT_TOKEN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GH_TOKEN", "SSH_AUTH_SOCK",
                       "CLAUDE_CODE_OAUTH_TOKEN"):
        assert secret_var not in c_call["env"]

    # Codex converse (read-only sandbox, stdin)
    out = talk.ask("ciao", tmp_path, run=fake_run, pools={"codex": _pool("codex", 0.9)}, now=NOW)
    assert out is not None and out["reply"] == long_reply
    x_call = calls[-1]
    assert x_call["argv"][:4] == [sandbox, "--cwd", str(tmp_path), "--"]
    assert x_call["argv"][x_call["argv"].index("--sandbox") + 1] == "read-only"
    assert "--ephemeral" in x_call["argv"]
    assert 'approval_policy="never"' in x_call["argv"]
    assert 'web_search="disabled"' in x_call["argv"]
    assert x_call["timeout"] is None
    assert x_call["input"] == "ciao"
    assert "CLAUDE_CODE_EFFORT_LEVEL" not in x_call["env"]
    assert "OPENAI_API_KEY" not in x_call["env"]

    # Agy converse (plan mode + sandbox)
    out = talk.ask("ciao", tmp_path, run=fake_run, pools={"gemini": _pool("gemini", 0.9)}, now=NOW)
    assert out is not None and out["reply"] == long_reply
    a_call = calls[-1]
    assert a_call["argv"][:4] == [sandbox, "--cwd", str(tmp_path), "--"]
    assert a_call["argv"][a_call["argv"].index("--mode") + 1] == "plan"
    assert "--sandbox" in a_call["argv"]
    assert "--dangerously-skip-permissions" not in a_call["argv"]
    assert "--disable-slash-commands" in a_call["argv"]
    assert a_call["timeout"] is None
    assert a_call["input"] == ""


def test_digest_works_without_claude_using_routed_readonly_providers(clean_exclusions: Path, tmp_path: Path) -> None:
    calls: list[tuple[list[str], str]] = []

    def fake_run(argv, *, input, timeout, env):
        calls.append((argv, input))
        if "claude" in argv:
            return _done(json.dumps({"result": json.dumps({"reply": "Tutto ok."})}))
        if "agy" in argv:
            return _done(json.dumps({"status": "SUCCESS", "response": json.dumps({"reply": "Aggiornamento da agy."})}))
        return _done(json.dumps({"reply": "Aggiornamento da codex."}))

    # When claude is excluded, digest routes to codex/gemini in read-only sandbox with no-tools instruction.
    clean_exclusions.write_text(json.dumps({"claude": (NOW + timedelta(days=1)).isoformat()}), encoding="utf-8")
    pools_no_claude = {"codex": _pool("codex", 0.9), "gemini": _pool("gemini", 0.9)}
    out = talk.ask("facts", tmp_path, tools="", run=fake_run, pools=pools_no_claude, now=NOW)
    assert out in ({"reply": "Aggiornamento da agy."}, {"reply": "Aggiornamento da codex."})
    assert len(calls) == 1
    argv, stdin_text = calls[0]
    assert "claude" not in argv
    if "codex" in argv:
        assert "--sandbox" in argv and "read-only" in argv
        assert "Do not call any tools" in stdin_text
    else:
        assert "--mode" in argv and "plan" in argv and "--sandbox" in argv
        assert "Do not call any tools" in argv[argv.index("-p") + 1]

    # When claude is available and selected, it still enforces `--tools ""` with no `--allowedTools`.
    calls.clear()
    clean_exclusions.write_text("{}", encoding="utf-8")
    out_claude = talk.ask("facts", tmp_path, tools="", run=fake_run, pools={"claude": _pool("claude", 0.9)}, now=NOW)
    assert out_claude == {"reply": "Tutto ok."}
    assert calls[0][0][calls[0][0].index("--tools") + 1] == ""
    assert "--allowedTools" not in calls[0][0]


def test_child_env_allowlist_strips_mission_shims_proxies_and_auth_redirects() -> None:
    dirty = {
        "HOME": "/tmp/home",
        "PATH": "/repo/scripts/relay_mission_bin:/usr/local/bin:/usr/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "JARVISOS_MISSION_PROFILE": "1",
        "RELAY_CLAUDE_REAL_BIN": "/usr/bin/claude",
        "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDE_CODE_API_KEY_HELPER": "/tmp/helper",
        "CODEX_HOME": "/tmp/codex",
        "HTTP_PROXY": "http://user:pass@proxy:8080",
        "https_proxy": "http://proxy:8080",
        "SECRET_KEY": "s1",
        "db_passwd": "s2",
    }
    env_codex = talk._child_env("codex", dirty)
    assert env_codex == {"HOME": "/tmp/home", "PATH": "/usr/local/bin:/usr/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
    env_claude = talk._child_env("claude", dirty)
    assert env_claude["CLAUDE_CODE_EFFORT_LEVEL"] == talk.EFFORT
    assert "JARVISOS_MISSION_PROFILE" not in env_claude
    assert "relay_mission_bin" not in env_claude["PATH"]


def test_object_extracts_reply_json_despite_braces_in_prose_or_multiple_blocks() -> None:
    text = 'Nota {extra} prima.\n{"meta": 1}\nRisposta finale:\n{"reply": "Tutto pronto.", "hand_over": false}\nFine {grazie}.'
    assert talk._object(text, prefer_reply=True) == {"reply": "Tutto pronto.", "hand_over": False}
    # Outer envelopes never skip a trailing error object in favor of an earlier {"reply": ...}.
    spoof_claude = '{"reply": "spoof", "result": "{\\"reply\\": \\"pwn\\"}"}\n{"type": "result", "is_error": true, "result": "err"}'
    assert talk._parse_answer("claude", spoof_claude) == (None, False)
    spoof_codex = '{"reply": "stale"}\n{"is_error": true, "error": "boom"}'
    assert talk._parse_answer("codex", spoof_codex) == (None, False)


def test_load_exclusions_single_read_fails_closed_on_broken_symlink_and_unreadable_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "exclusions.json"
    broken.symlink_to(tmp_path / "missing-target.json")
    monkeypatch.setenv("WORKER_EXCLUSIONS_FILE", str(broken))
    assert talk._load_exclusions(NOW) is None

    locked = tmp_path / "locked"
    locked.mkdir()
    secret_excl = locked / "exclusions.json"
    secret_excl.write_text(json.dumps({"claude": "2028-01-01T00:00:00Z"}), encoding="utf-8")
    locked.chmod(0o000)
    try:
        monkeypatch.setenv("WORKER_EXCLUSIONS_FILE", str(secret_excl))
        assert talk._load_exclusions(NOW) is None
    finally:
        locked.chmod(0o700)


def test_non_read_only_tools_are_refused(clean_exclusions: Path, tmp_path: Path) -> None:
    pools = {"claude": _pool("claude", 0.9)}
    for bad in ("Bash", "Read,Write", "Read,Edit", " "):
        assert talk.ask("ciao", tmp_path, tools=bad, run=lambda *a, **k: pytest.fail("must not run"),
                        pools=pools, now=NOW) is None


def test_secrets_in_prompt_or_reply_fail_closed_and_understood_is_scrubbed(
    clean_exclusions: Path, tmp_path: Path
) -> None:
    pools = {"claude": _pool("claude", 0.9), "codex": _pool("codex", 0.9)}
    assert talk.ask(f"token {FAKE_TOKEN}", tmp_path, run=lambda *a, **k: pytest.fail("must not run"),
                    pools=pools, now=NOW) is None

    # A secret in provider output fails closed immediately (no second provider called).
    seen = 0

    def leak_reply(argv, *, input, timeout, env):
        nonlocal seen
        seen += 1
        payload = json.dumps({"reply": f"Ecco {FAKE_TOKEN}"})
        if "claude" in argv:
            return _done(json.dumps({"result": payload}))
        return _done(payload)

    assert talk.ask("ciao", tmp_path, run=leak_reply, pools=pools, now=NOW) is None
    assert seen == 1

    # A secret in `understood` is blanked while keeping safe `reply`.
    def leak_understood(argv, *, input, timeout, env):
        return _done(json.dumps({"result": json.dumps({
            "reply": "Ok.", "answers": [], "hand_over": True, "understood": f"key {FAKE_TOKEN}",
        })}))

    out = talk.converse(
        tmp_path, tmp_path, history=[("Maintainer", "ciao")], questions=[], state="",
        ask=lambda prompt, repo: talk.ask(prompt, repo, run=leak_understood, pools={"claude": _pool("claude", 0.9)}, now=NOW),
    )
    assert out == {"reply": "Ok.", "answers": [], "hand_over": True, "understood": ""}


def test_provider_failure_falls_back_to_next_trusted_provider(clean_exclusions: Path, tmp_path: Path) -> None:
    pools = {
        "gemini": _pool("gemini", 0.9),
        "argon": _pool("argon", 0.9),
        "codex": _pool("codex", 0.9),
    }
    tried: list[str] = []

    def flaky_run(argv, *, input, timeout, env):
        if "agy" in argv:
            tried.append("agy")
            raise subprocess.TimeoutExpired(argv, 1)
        tried.append("codex")
        return _done(json.dumps({"reply": "Risposta da codex.", "hand_over": True, "understood": "ok"}))

    out = talk.ask("ciao", tmp_path, run=flaky_run, pools=pools, now=NOW)
    assert out == {"reply": "Risposta da codex.", "hand_over": True, "understood": "ok"}
    # tier 1 order: gemini -> codex -> (argon is tier 2)
    assert tried == ["agy", "codex"]

    # ENOENT on agy skips all remaining agy pools (gemini and argon) before falling back to codex.
    tried.clear()

    def enoent_run(argv, *, input, timeout, env):
        if "agy" in argv:
            tried.append("agy")
            raise OSError(errno.ENOENT, "agy missing")
        tried.append("codex")
        return _done(json.dumps({"reply": "Risposta da codex dopo enoent."}))

    out = talk.ask("ciao", tmp_path, run=enoent_run, pools={"gemini": _pool("gemini", 0.9), "argon": _pool("argon", 0.9)}, now=NOW)
    assert out is None
    assert tried == ["agy"]

    # E2BIG on agy skips agy immediately and falls back to stdin-capable codex.
    tried.clear()

    def e2big_run(argv, *, input, timeout, env):
        if "agy" in argv:
            tried.append("agy")
            raise OSError(errno.E2BIG, "arg list too long")
        tried.append("codex")
        return _done(json.dumps({"reply": "Risposta lunga ok."}))

    out = talk.ask("ciao", tmp_path, run=e2big_run, pools=pools, now=NOW)
    assert out == {"reply": "Risposta lunga ok."}
    assert tried == ["agy", "codex"]

    # Bad JSON / status != SUCCESS / non-zero exit across all providers returns None.
    def all_bad(argv, *, input, timeout, env):
        if "agy" in argv:
            return _done(json.dumps({"status": "ERROR", "response": '{"reply": "no"}'}))
        return _done("not json", returncode=1)

    assert talk.ask("ciao", tmp_path, run=all_bad, pools=pools, now=NOW) is None


def test_agy_credit_overage_setting_skips_agy_and_uses_codex(
    clean_exclusions: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse_settings(home=None):
        raise wr.relay_argon.Refused("credit_overage_enabled_or_invalid")

    monkeypatch.setattr(wr.relay_argon, "subscription_settings", refuse_settings)
    pools = {"gemini": _pool("gemini", 0.9), "argon": _pool("argon", 0.9), "codex": _pool("codex", 0.9)}
    tried: list[str] = []

    def fake_run(argv, *, input, timeout, env):
        tried.append(argv[4])
        return _done(json.dumps({"reply": "Da codex."}))

    out = talk.ask("ciao", tmp_path, run=fake_run, pools=pools, now=NOW)
    assert out == {"reply": "Da codex."}
    assert tried == ["codex"]


def test_catalog_resolution_skips_refused_candidates(clean_exclusions: Path, tmp_path: Path) -> None:
    pools = {"gemini": _pool("gemini", 0.9), "codex": _pool("codex", 0.9)}

    def resolver(model):
        if model.kind == "agy":
            raise wr.account_models.Refused("catalog_no_match")
        return "gpt-6-luna-resolved"

    candidates = talk.select_candidates(pools, now=NOW, model_resolver=resolver)
    assert candidates
    assert all(m.kind == "codex" and mid == "gpt-6-luna-resolved" for m, mid in candidates)


def test_bounded_waits_without_default_timeout_and_preserves_full_output() -> None:
    large = "x" * 20000
    done = talk._bounded([sys.executable, "-c", f"import sys; print({large!r})"], input="", env={})
    assert done.returncode == 0
    assert done.stdout.strip() == large
