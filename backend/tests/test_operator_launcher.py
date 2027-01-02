"""Safety decisions for the human desktop launcher."""

import contextlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "jarvisos_launcher.py"
SPEC = importlib.util.spec_from_file_location("jarvisos_launcher", SCRIPT)
assert SPEC and SPEC.loader
launcher = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = launcher
SPEC.loader.exec_module(launcher)


def state(**changes):
    base = dict(branch="master", head="a" * 40, dirty=[], fetched=True,
                remote="b" * 40, ahead=0, behind=0)
    base.update(changes)
    return launcher.GitState(**base)


def test_launcher_passes_api_key_file_setting_without_echoing_it(monkeypatch, tmp_path):
    name = "JARVISOS_LLAMACPP_API_KEY_FILE"
    value = str(tmp_path / "key")
    assert launcher.backend_env({name: value}, 8081)[name] == value
    assert launcher.is_secret_key(name)
    monkeypatch.setattr(launcher.Path, "read_bytes", lambda _self: f"{name}={value}\0".encode())
    assert name not in launcher.capture_process_env(123)


def test_composer_bootstrap_token_is_private_and_removed_on_stop(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    victim = tmp_path / "existing"
    victim.write_text("untouched")
    (tmp_path / "composer-bootstrap.token.tmp").symlink_to(victim)
    token = launcher.mint_bootstrap_token()
    assert victim.read_text() == "untouched"
    path = tmp_path / "composer-bootstrap.token"
    assert len(token) >= 32
    assert path.read_text().strip() == token
    assert path.stat().st_mode & 0o777 == 0o600
    env = launcher.backend_env({}, 8081, bootstrap_token=token)
    assert env["JARVISOS_COMPOSER_BOOTSTRAP_TOKEN"] == token
    assert env["JARVISOS_LIVE_DIRECTIVES_ENABLED"] == "1"
    assert "JARVISOS_COMPOSER_BOOTSTRAP_TOKEN" not in launcher.backend_env(
        {"JARVISOS_COMPOSER_BOOTSTRAP_TOKEN": "stale"}, 8081
    )
    monkeypatch.setattr(launcher, "read_owned", lambda: {"pid": os.getpid()})
    monkeypatch.setattr(launcher, "terminate", lambda *_args: None)
    assert launcher.stop_owned("test") is True
    assert not path.exists()
    launcher.mint_bootstrap_token()
    monkeypatch.setattr(launcher, "read_owned", lambda: None)
    assert launcher.stop_owned("stale test") is False
    assert not path.exists()


def test_backend_env_sets_control_dir_only_for_existing_default(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(launcher.Path, "home", lambda: home)
    monkeypatch.delenv("JARVIS_CONTROL_DIR", raising=False)

    env = launcher.backend_env({}, 8081)
    assert "JARVIS_CONTROL_DIR" not in env

    default_control = home / "jarvis-control" / "work"
    default_control.mkdir(parents=True)
    env = launcher.backend_env({}, 8081)
    assert env["JARVIS_CONTROL_DIR"] == str(default_control)

    explicit = tmp_path / "explicit-missing"
    monkeypatch.setenv("JARVIS_CONTROL_DIR", str(explicit))
    env = launcher.backend_env({}, 8081)
    assert env["JARVIS_CONTROL_DIR"] == str(explicit)
    env = launcher.backend_env({"JARVIS_CONTROL_DIR": str(explicit)}, 8081)
    assert env["JARVIS_CONTROL_DIR"] == str(explicit)

    monkeypatch.delenv("JARVIS_CONTROL_DIR")
    env = launcher.backend_env({"JARVIS_CONTROL_DIR": str(explicit)}, 8081)
    assert env["JARVIS_CONTROL_DIR"] == str(explicit)


def test_open_browser_uses_plain_url(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    launcher.mint_bootstrap_token()
    monkeypatch.setattr(launcher, "running_under_wsl", lambda: False)
    monkeypatch.setattr(launcher.shutil, "which", lambda _name: "/usr/bin/xdg-open")
    opened = []
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args, **_kwargs: opened.append(args))
    launcher.open_browser("http://127.0.0.1:8081/")
    assert opened == [["xdg-open", "http://127.0.0.1:8081/"]]


def test_url_command_uses_plain_url(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    monkeypatch.setattr(launcher, "load_config", lambda: {"JARVISOS_PORT": "8081"})
    launcher.mint_bootstrap_token()
    assert launcher.page(None) == 0
    assert capsys.readouterr().out.strip() == "http://127.0.0.1:8081/"


def test_browser_failure_does_not_log_bootstrap_token(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    token = launcher.mint_bootstrap_token()
    monkeypatch.setattr(launcher, "running_under_wsl", lambda: True)
    monkeypatch.setattr(launcher, "windows_tool", lambda _name: "cmd.exe")

    def failed(args, **_kwargs):
        assert args == ["cmd.exe", "/c", "start", "", "http://127.0.0.1:8081/"]
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(launcher.subprocess, "run", failed)
    with pytest.raises(launcher.LaunchError) as error:
        launcher.open_browser("http://127.0.0.1:8081/")
    assert token not in str(error.value)


@pytest.mark.parametrize(
    ("changes", "action"),
    [
        ({}, "none"),
        ({"behind": 1}, "fast-forward"),
        ({"dirty": [" M AGENTS.md"], "behind": 1}, "skip"),
        ({"ahead": 1, "behind": 1}, "skip"),
        ({"branch": "feature", "behind": 1}, "skip"),
        ({"fetched": False, "fetch_error": "network unavailable", "behind": 1}, "skip"),
    ],
)
def test_update_plan_preserves_local_work_and_offline_state(changes, action):
    assert launcher.plan_update(state(**changes)).action == action


def test_manual_jarvisos_port_is_reported_without_termination(monkeypatch):
    info = launcher.ProcInfo(123, ["python", "-m", "uvicorn", "app.main:app"],
                             str(launcher.REPO / "backend"), "/usr/bin/python", 1, 42)
    monkeypatch.setattr(launcher, "listening_pids", lambda port: [123])
    monkeypatch.setattr(launcher, "proc_info", lambda pid: info)
    monkeypatch.setattr(launcher, "terminate", lambda *args: pytest.fail("manual process was terminated"))
    with pytest.raises(launcher.LaunchError, match="manually started JarvisOS"):
        launcher.resolve_port_conflict(8000)


def test_launcher_rejects_noncanonical_worktree(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "REPO", tmp_path)
    with pytest.raises(launcher.LaunchError, match="canonical checkout"):
        launcher.start(SimpleNamespace(no_update=True, no_browser=True))


def test_wsl_distro_without_inherited_environment(monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(launcher, "windows_tool", lambda name: name)
    monkeypatch.setattr(launcher.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout="Ubuntu-24.04\r\n".encode("utf-16-le")))
    assert launcher.wsl_distro({}) == "Ubuntu-24.04"


def test_windows_tools_resolve_without_windows_path(monkeypatch):
    monkeypatch.setattr(launcher.shutil, "which", lambda name: None)
    if not (Path("/mnt/c/Windows/System32/cmd.exe")).is_file():
        pytest.skip("Windows interop tools unavailable outside WSL")
    assert launcher.running_under_wsl()
    assert launcher.windows_tool("cmd.exe") == "/mnt/c/Windows/System32/cmd.exe"


def test_readiness_requires_loaded_local_model(monkeypatch):
    monkeypatch.setattr(launcher, "http_text", lambda *args, **kwargs: (200, '<div id="root"></div>'))
    def response(url, **kwargs):
        if url.endswith("/health"):
            return 200, {"status": "ok"}
        return 200, {"routes": [
            {"route_class": "local:llamacpp", "model_id": "local-model", "availability": {
                "runtime_reachable": True, "model_loaded": False, "reason_code": "LLAMACPP_AUTH_REQUIRED",
                "message": "Local model requires a key."}},
            {"route_class": "hermes:agent", "availability": {"runtime_reachable": True}},
        ]}
    monkeypatch.setattr(launcher, "http_json", response)
    assert launcher.readiness(8000)[0] == "degraded"


@pytest.mark.parametrize("url", ["https://127.0.0.1:8000/health", "http://example.com/health",
                                   "http://127.0.0.1.evil.test:8000/health", "file:///etc/passwd"])
def test_health_transport_rejects_non_loopback_endpoints(url):
    with pytest.raises(launcher.LaunchError, match="127.0.0.1"):
        launcher.http_json(url)


def test_real_git_fast_forward_then_dirty_and_offline_safe_mode(monkeypatch, tmp_path):
    def git(*args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    bare = tmp_path / "origin.git"
    writer = tmp_path / "writer"
    checkout = tmp_path / "canonical"
    git("init", "--bare", str(bare))
    git("init", str(writer))
    git("config", "user.name", "Launcher Test", cwd=writer)
    git("config", "user.email", "launcher@example.invalid", cwd=writer)
    (writer / "operator.txt").write_text("one\n")
    git("add", ".", cwd=writer)
    git("commit", "-m", "one", cwd=writer)
    git("branch", "-M", "master", cwd=writer)
    git("remote", "add", "origin", str(bare), cwd=writer)
    git("push", "-u", "origin", "master", cwd=writer)
    git("clone", "--branch", "master", str(bare), str(checkout))
    monkeypatch.setattr(launcher, "REPO", checkout)
    monkeypatch.setattr(launcher, "say", lambda message: None)

    (writer / "operator.txt").write_text("two\n")
    git("commit", "-am", "two", cwd=writer)
    git("push", cwd=writer)
    state_after_update = launcher.update_checkout(False)
    assert state_after_update.head == git("rev-parse", "HEAD", cwd=writer)
    assert (checkout / "operator.txt").read_text() == "two\n"

    (checkout / "operator.txt").write_text("private work\n")
    (writer / "operator.txt").write_text("three\n")
    git("commit", "-am", "three", cwd=writer)
    git("push", cwd=writer)
    assert launcher.update_checkout(False).head == state_after_update.head
    assert (checkout / "operator.txt").read_text() == "private work\n"

    git("remote", "set-url", "origin", str(tmp_path / "missing-origin"), cwd=checkout)
    assert launcher.update_checkout(False).head == state_after_update.head
    assert (checkout / "operator.txt").read_text() == "private work\n"


def test_self_update_continues_on_the_updated_launcher(monkeypatch, tmp_path):
    heads = iter(["a" * 40])
    monkeypatch.setattr(launcher, "CANONICAL_REPO", launcher.REPO)
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    monkeypatch.setattr(launcher, "say", lambda message: None)
    monkeypatch.setattr(launcher, "load_config", lambda: {})
    monkeypatch.setattr(launcher, "read_git_state", lambda fetch: state(head=next(heads)))
    monkeypatch.setattr(launcher, "update_checkout", lambda no_update: state(head="b" * 40))
    monkeypatch.setattr(launcher.sys, "argv", ["jarvisos_launcher.py", "start", "--pause-on-error"])

    class Relaunched(Exception):
        pass

    def relaunch(argv):
        raise Relaunched(argv)

    monkeypatch.setattr(launcher, "relaunch", relaunch)
    with pytest.raises(Relaunched) as exc:
        launcher.start(SimpleNamespace(no_update=False, no_browser=True, from_windows=False, backend_started=False))
    argv = exc.value.args[0]
    assert argv[1] == str(launcher.REPO / "scripts" / "jarvisos_launcher.py")
    assert argv[2:] == ["start", "--pause-on-error", "--no-update"]


@pytest.mark.parametrize(
    ("ui_response", "can_open"),
    [(200, True), (503, False)],
)
def test_degraded_local_ai_does_not_block_healthy_frontend(monkeypatch, tmp_path, ui_response, can_open):
    """A local llama-server 401 is a feature outage, not a reason to lock out Studio."""
    head = "a" * 40
    opened = []
    logged = []
    monkeypatch.setattr(launcher, "CANONICAL_REPO", launcher.REPO)
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    monkeypatch.setattr(launcher, "say", logged.append)
    monkeypatch.setattr(launcher, "load_config", lambda: {})
    monkeypatch.setattr(launcher, "read_git_state", lambda fetch: state(head=head))
    monkeypatch.setattr(launcher, "update_checkout", lambda no_update: state(head=head))
    monkeypatch.setattr(launcher, "ensure_backend_env", lambda: None)
    monkeypatch.setattr(launcher, "ensure_frontend_deps", lambda config: None)
    monkeypatch.setattr(launcher, "ensure_frontend_build", lambda config: False)
    monkeypatch.setattr(launcher, "read_owned", lambda: {"pid": 123, "head": head})
    monkeypatch.setattr(launcher, "wait_ready", lambda port, timeout: (
        "degraded", "Local model unavailable: llama-server requires an API key."
    ))
    monkeypatch.setattr(launcher, "http_text", lambda url: (
        ui_response, '<div id="root"></div>' if ui_response == 200 else "unavailable"
    ))
    monkeypatch.setattr(launcher, "open_browser", opened.append)

    args = SimpleNamespace(no_update=False, no_browser=False, from_windows=False, backend_started=False)
    if can_open:
        assert launcher.start(args) == 0
        assert opened == ["http://127.0.0.1:8000/"]
        assert any("local AI is degraded" in msg for msg in logged)
    else:
        with pytest.raises(launcher.LaunchError, match="interface is unavailable"):
            launcher.start(args)
        assert not opened


def test_readiness_names_active_model(monkeypatch):
    monkeypatch.setattr(launcher, "http_text", lambda *a, **k: (200, '<div id="root"></div>'))
    def response(url, **kwargs):
        if url.endswith("/health"):
            return 200, {}
        return 200, {"routes": [
            {"route_class": "local:llamacpp", "model_id": "fallback", "availability": {
                "runtime_reachable": True, "model_loaded": True, "active_model_id": "strata"}},
            {"route_class": "hermes:agent", "availability": {"runtime_reachable": True}},
        ]}
    monkeypatch.setattr(launcher, "http_json", response)
    result, message = launcher.readiness(9876)
    assert result == "ready" and "strata" in message and "fallback" not in message


def _ready_to_spawn(monkeypatch, tmp_path):
    head = "a" * 40
    monkeypatch.setattr(launcher, "CANONICAL_REPO", launcher.REPO)
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    monkeypatch.setattr(launcher, "say", lambda message: None)
    monkeypatch.setattr(launcher, "load_config", lambda: {})
    monkeypatch.setattr(launcher, "read_git_state", lambda fetch: state(head=head))
    monkeypatch.setattr(launcher, "update_checkout", lambda no_update: state(head=head))
    for name in ("ensure_backend_env", "ensure_frontend_deps", "ensure_database", "resolve_port_conflict"):
        monkeypatch.setattr(launcher, name, lambda *args: None)
    monkeypatch.setattr(launcher, "ensure_frontend_build", lambda config: False)
    monkeypatch.setattr(launcher, "orphan_llama_servers", lambda config: [])
    monkeypatch.setattr(launcher, "read_owned", lambda: None)
    monkeypatch.setattr(launcher, "wait_ready", lambda port, timeout: ("ready", "ok"))


def test_the_desktop_icon_never_asks_wsl_to_run_a_windows_program(monkeypatch, tmp_path):
    """2026-12-31: the WSL bridge hung (accept4 failed 110) and the icon could not start JarvisOS."""
    _ready_to_spawn(monkeypatch, tmp_path)

    def bridge(*args, **kwargs):
        raise AssertionError("the WSL to Windows bridge was used")

    monkeypatch.setattr(launcher, "spawn_backend", bridge)
    monkeypatch.setattr(launcher, "open_browser", bridge)
    monkeypatch.setattr(launcher, "windows_tool", bridge)
    first = SimpleNamespace(no_update=False, no_browser=False, from_windows=True, backend_started=False)
    assert launcher.start(first) == launcher.WINDOWS_STARTS_BACKEND
    second = SimpleNamespace(no_update=False, no_browser=False, from_windows=True, backend_started=True)
    assert launcher.start(second) == 0


def test_a_hung_bridge_is_reported_in_words(monkeypatch):
    def hung(*args, **kwargs):
        raise launcher.subprocess.CalledProcessError(1, "powershell.exe", stderr=b"accept4 failed 110")

    monkeypatch.setattr(launcher, "running_under_wsl", lambda: True)
    monkeypatch.setattr(launcher, "windows_tool", lambda name: name)
    monkeypatch.setattr(launcher, "backend_wsl_arguments", lambda: "-d Ubuntu -- true")
    monkeypatch.setattr(launcher.subprocess, "run", hung)
    with pytest.raises(launcher.LaunchError, match="desktop icon.*accept4 failed 110"):
        launcher.spawn_backend()


def test_the_icon_starts_the_backend_and_opens_the_page_from_windows():
    script = launcher.windows_desktop_shortcut_script(Path("/home/u/JarvisOS"), "Ubuntu", None)
    icon = script.split("JarvisOS.lnk")[1]
    assert "powershell.exe" in icon and "windows-command" in icon and "--backend-started" in icon
    assert f"-eq {launcher.WINDOWS_STARTS_BACKEND}" in icon
    assert "Threading.Mutex" in icon  # two clicks: the second waits, it does not start a second server
    assert icon.index("if($r){$c}") < icon.index("Start-Process")  # an error is shown, never run as arguments
    assert icon.index("ReleaseMutex") < icon.index("Read-Host")  # an error left on screen does not hold the next click


def test_the_icon_refuses_a_path_that_powershell_would_read_as_code():
    with pytest.raises(launcher.LaunchError, match="plain letters"):
        launcher.windows_desktop_shortcut_script(Path("/home/u/a;b"), "Ubuntu", None)


def _create_answer_db(db_path: Path) -> None:
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE ai_flows (
                id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE ai_threads (
                id TEXT PRIMARY KEY,
                title TEXT
            );
            CREATE TABLE ai_thread_interactions (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                flow_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.commit()


def test_active_chat_answers_filters_running_and_handles_missing_db_or_tables(tmp_path):
    config = {"JARVISOS_DATA_ROOT": str(tmp_path), "JARVISOS_DATABASE_FILENAME": "test.db"}
    db_path = tmp_path / "test.db"
    assert launcher.database_path_of(config, 8000) == db_path
    assert launcher.active_chat_answers(config, 8000) == []

    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("CREATE TABLE unrelated (id TEXT PRIMARY KEY)")
        conn.commit()
    assert launcher.active_chat_answers(config, 8000) == []

    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE ai_flows (
                id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE ai_threads (
                id TEXT PRIMARY KEY,
                title TEXT
            );
            CREATE TABLE ai_thread_interactions (
                id TEXT PRIMARY KEY,
                thread_id TEXT NOT NULL,
                flow_id TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            INSERT INTO ai_threads (id, title) VALUES
                ('t-1', 'First chat'),
                ('t-2', NULL),
                ('t-3', 'Finished chat'),
                ('t-4', 'Cancelled chat'),
                ('t-5', 'Legacy completed chat');
            INSERT INTO ai_flows (id, state, created_at) VALUES
                ('f-1', 'running', '2027-01-02T10:00:00Z'),
                ('f-2', 'running', '2027-01-02T10:01:00Z'),
                ('f-3', 'complete', '2027-01-02T09:58:00Z'),
                ('f-4', 'cancelled_terminal', '2027-01-02T09:59:00Z'),
                ('f-5', 'completed', '2027-01-02T09:57:00Z');
            INSERT INTO ai_thread_interactions (id, thread_id, flow_id, created_at) VALUES
                ('i-2', 't-2', 'f-2', '2027-01-02T10:01:00Z'),
                ('i-1', 't-1', 'f-1', '2027-01-02T10:00:00Z'),
                ('i-3', 't-3', 'f-3', '2027-01-02T09:58:00Z'),
                ('i-4', 't-4', 'f-4', '2027-01-02T09:59:00Z'),
                ('i-5', 't-5', 'f-5', '2027-01-02T09:57:00Z');
            """
        )
        conn.commit()

    assert launcher.active_chat_answers(config, 8000) == [
        {"interaction_id": "i-1", "thread_id": "t-1", "flow_id": "f-1", "title": "First chat"},
        {"interaction_id": "i-2", "thread_id": "t-2", "flow_id": "f-2", "title": ""},
    ]


def test_active_chat_answers_returns_none_when_database_is_locked(monkeypatch, tmp_path):
    db_path = tmp_path / "jarvisos.db"
    db_path.touch()
    config = {"JARVISOS_DATA_ROOT": str(tmp_path)}

    def locked_connect(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(launcher.sqlite3, "connect", locked_connect)
    assert launcher.active_chat_answers(config, 8000) is None


def test_wait_for_active_answers_waits_until_completed_and_logs(monkeypatch, tmp_path):
    db_path = tmp_path / "jarvisos.db"
    _create_answer_db(db_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("INSERT INTO ai_threads (id, title) VALUES ('t-1', 'Thermal study')")
        conn.execute("INSERT INTO ai_flows (id, state, created_at) VALUES ('f-1', 'running', '2027-01-02T10:00:00Z')")
        conn.execute(
            "INSERT INTO ai_thread_interactions (id, thread_id, flow_id, created_at) "
            "VALUES ('i-1', 't-1', 'f-1', '2027-01-02T10:00:00Z')"
        )
        conn.commit()

    logged: list[str] = []
    waiting = threading.Event()
    finished = threading.Event()

    def record(message: str) -> None:
        logged.append(message)
        if "Thermal study" in message:
            waiting.set()

    def complete_answer() -> None:
        assert waiting.wait(timeout=5)
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            conn.execute("UPDATE ai_flows SET state = 'complete' WHERE id = 'f-1'")
            conn.commit()
        finished.set()

    live = launcher.ProcInfo(4242, ["uvicorn", "app.main:app"], str(launcher.REPO / "backend"), "/usr/bin/python", 1, 99)
    monkeypatch.setattr(launcher, "proc_info", lambda pid: live)
    monkeypatch.setattr(launcher, "_is_zombie", lambda pid: False)
    monkeypatch.setattr(launcher, "say", record)

    updater = threading.Thread(target=complete_answer, daemon=True)
    updater.start()
    launcher.wait_for_active_answers({"JARVISOS_DATA_ROOT": str(tmp_path)}, 8000, 4242, poll_interval=0.05)
    updater.join(timeout=5)

    assert finished.is_set()
    assert len(logged) == 1
    assert "1 active chat answer" in logged[0]
    assert "Thermal study" in logged[0]
    assert "Ctrl+C" in logged[0]


def test_wait_for_active_answers_retries_when_database_is_locked(monkeypatch, tmp_path):
    live = launcher.ProcInfo(4242, ["uvicorn", "app.main:app"], str(launcher.REPO / "backend"), "/usr/bin/python", 1, 99)
    responses = iter([
        None,
        None,
        [{"interaction_id": "i-1", "thread_id": "t-1", "flow_id": "f-1", "title": ""}],
        [],
    ])
    logged: list[str] = []
    monkeypatch.setattr(launcher, "proc_info", lambda pid: live)
    monkeypatch.setattr(launcher, "_is_zombie", lambda pid: False)
    monkeypatch.setattr(launcher, "active_chat_answers", lambda config, port: next(responses))
    monkeypatch.setattr(launcher, "say", logged.append)

    launcher.wait_for_active_answers({"JARVISOS_DATA_ROOT": str(tmp_path)}, 8000, 4242, poll_interval=0.0)
    assert len(logged) == 2
    assert "busy" in logged[0]
    assert "t-1" in logged[1]


@pytest.mark.parametrize("exited_kind", ["gone", "zombie"])
def test_wait_for_active_answers_returns_when_owned_backend_exits(monkeypatch, tmp_path, exited_kind):
    db_path = tmp_path / "jarvisos.db"
    _create_answer_db(db_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("INSERT INTO ai_threads (id, title) VALUES ('t-1', 'Long answer')")
        conn.execute("INSERT INTO ai_flows (id, state, created_at) VALUES ('f-1', 'running', '2027-01-02T10:00:00Z')")
        conn.execute(
            "INSERT INTO ai_thread_interactions (id, thread_id, flow_id, created_at) "
            "VALUES ('i-1', 't-1', 'f-1', '2027-01-02T10:00:00Z')"
        )
        conn.commit()

    live = launcher.ProcInfo(4242, ["uvicorn", "app.main:app"], str(launcher.REPO / "backend"), "/usr/bin/python", 1, 99)
    checks = 0

    def fake_proc_info(pid):
        nonlocal checks
        checks += 1
        if exited_kind == "gone" and checks >= 2:
            return None
        return live

    def fake_is_zombie(pid):
        return exited_kind == "zombie" and checks >= 2

    logged: list[str] = []
    monkeypatch.setattr(launcher, "proc_info", fake_proc_info)
    monkeypatch.setattr(launcher, "_is_zombie", fake_is_zombie)
    monkeypatch.setattr(launcher, "say", logged.append)

    launcher.wait_for_active_answers({"JARVISOS_DATA_ROOT": str(tmp_path)}, 8000, 4242, poll_interval=0.0)
    assert checks == 2
    assert any("Long answer" in msg for msg in logged)


@pytest.mark.parametrize(
    ("owned_head", "rebuilt", "should_wait"),
    [
        ("b" * 40, False, True),
        ("a" * 40, True, True),
        ("a" * 40, False, False),
    ],
)
def test_start_waits_for_active_answers_before_stopping_on_update(monkeypatch, tmp_path, owned_head, rebuilt, should_wait):
    head = "a" * 40
    events: list[str] = []
    owned = {"pid": 321, "start_ticks": 99, "head": owned_head}
    monkeypatch.setattr(launcher, "CANONICAL_REPO", launcher.REPO)
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    monkeypatch.setattr(launcher, "say", lambda message: None)
    monkeypatch.setattr(launcher, "load_config", lambda: {})
    monkeypatch.setattr(launcher, "read_git_state", lambda fetch: state(head=head))
    monkeypatch.setattr(launcher, "update_checkout", lambda no_update: state(head=head))
    for name in ("ensure_backend_env", "ensure_frontend_deps", "ensure_database", "resolve_port_conflict", "spawn_backend"):
        monkeypatch.setattr(launcher, name, lambda *args: None)
    monkeypatch.setattr(launcher, "ensure_frontend_build", lambda config: rebuilt)
    monkeypatch.setattr(launcher, "orphan_llama_servers", lambda config: [])
    monkeypatch.setattr(launcher, "read_owned", lambda: owned)
    monkeypatch.setattr(launcher, "wait_ready", lambda port, timeout: ("ready", "ok"))

    def fake_wait(config, port, owned_pid, owned_start_ticks=None):
        assert owned_pid == 321
        assert owned_start_ticks == 99
        events.append("wait")

    def fake_stop(reason):
        assert reason == "update"
        events.append("stop")
        return True

    monkeypatch.setattr(launcher, "wait_for_active_answers", fake_wait)
    monkeypatch.setattr(launcher, "stop_owned", fake_stop)

    args = SimpleNamespace(no_update=False, no_browser=True, from_windows=False, backend_started=False)
    assert launcher.start(args) == 0
    assert events == (["wait", "stop"] if should_wait else [])


def test_status_includes_active_answers(monkeypatch, tmp_path, capsys):
    db_path = tmp_path / "jarvisos.db"
    _create_answer_db(db_path)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        conn.execute("INSERT INTO ai_threads (id, title) VALUES ('t-9', 'Active thread')")
        conn.execute("INSERT INTO ai_flows (id, state, created_at) VALUES ('f-9', 'running', '2027-01-02T12:00:00Z')")
        conn.execute(
            "INSERT INTO ai_thread_interactions (id, thread_id, flow_id, created_at) "
            "VALUES ('i-9', 't-9', 'f-9', '2027-01-02T12:00:00Z')"
        )
        conn.commit()

    monkeypatch.setattr(launcher, "load_config", lambda: {"JARVISOS_DATA_ROOT": str(tmp_path)})
    monkeypatch.setattr(launcher, "read_owned", lambda: None)
    monkeypatch.setattr(launcher, "listening_pids", lambda port: [])
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher, "orphan_llama_servers", lambda config: [])

    assert launcher.status(SimpleNamespace()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["active_answers"] == [
        {"interaction_id": "i-9", "thread_id": "t-9", "flow_id": "f-9", "title": "Active thread"}
    ]


def test_active_chat_answers_wal_mode_special_path_and_directory_guard(tmp_path):
    special_dir = tmp_path / "data with spaces ?#dir"
    special_dir.mkdir()
    db_path = special_dir / "jarvisos.db"
    _create_answer_db(db_path)
    with contextlib.closing(sqlite3.connect(db_path)) as writer:
        writer.execute("PRAGMA journal_mode = WAL")
        writer.execute("INSERT INTO ai_threads (id, title) VALUES ('t-wal', 'WAL active')")
        writer.execute("INSERT INTO ai_flows (id, state, created_at) VALUES ('f-wal', 'running', '2027-01-02T12:00:00Z')")
        writer.execute(
            "INSERT INTO ai_thread_interactions (id, thread_id, flow_id, created_at) "
            "VALUES ('i-wal', 't-wal', 'f-wal', '2027-01-02T12:00:00Z')"
        )
        writer.commit()
        found = launcher.active_chat_answers({"JARVISOS_DATA_ROOT": str(special_dir)}, 8000)
        assert found == [{"interaction_id": "i-wal", "thread_id": "t-wal", "flow_id": "f-wal", "title": "WAL active"}]

    # Empty filename falls back to jarvisos.db; directory at db_path returns [] cleanly.
    empty_name_dir = tmp_path / "empty-filename"
    empty_name_dir.mkdir()
    assert launcher.database_path_of({"JARVISOS_DATA_ROOT": str(empty_name_dir), "JARVISOS_DATABASE_FILENAME": ""}, 8000) == empty_name_dir / "jarvisos.db"
    (empty_name_dir / "jarvisos.db").mkdir()
    assert launcher.active_chat_answers({"JARVISOS_DATA_ROOT": str(empty_name_dir)}, 8000) == []


@pytest.mark.parametrize("reason", ["start_ticks_changed", "non_backend_cmdline"])
def test_wait_for_active_answers_exits_on_pid_reuse(monkeypatch, tmp_path, reason):
    reused = (
        launcher.ProcInfo(4242, ["uvicorn", "app.main:app"], str(launcher.REPO / "backend"), "/usr/bin/python", 1, 777)
        if reason == "start_ticks_changed"
        else launcher.ProcInfo(4242, ["sleep", "999"], "/tmp", "/bin/sleep", 1, 99)
    )
    monkeypatch.setattr(launcher, "proc_info", lambda pid: reused)
    monkeypatch.setattr(launcher, "_is_zombie", lambda pid: False)
    monkeypatch.setattr(launcher, "active_chat_answers", lambda config, port: pytest.fail("should exit before querying DB"))
    launcher.wait_for_active_answers({"JARVISOS_DATA_ROOT": str(tmp_path)}, 8000, 4242, 99, poll_interval=0.0)


def test_status_preserves_busy_none_and_degrades_on_corrupt_db(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(launcher, "load_config", lambda: {"JARVISOS_DATA_ROOT": str(tmp_path)})
    monkeypatch.setattr(launcher, "read_owned", lambda: None)
    monkeypatch.setattr(launcher, "listening_pids", lambda port: [])
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher, "orphan_llama_servers", lambda config: [])

    # Locked/busy returns None (not []).
    monkeypatch.setattr(launcher, "active_chat_answers", lambda config, port: None)
    assert launcher.status(SimpleNamespace()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["active_answers"] is None
    assert "active_answers_error" not in payload

    # Corrupt DB degrades gracefully without traceback.
    corrupt = tmp_path / "jarvisos.db"
    corrupt.write_bytes(b"not a sqlite database at all")
    monkeypatch.undo()
    monkeypatch.setattr(launcher, "load_config", lambda: {"JARVISOS_DATA_ROOT": str(tmp_path)})
    monkeypatch.setattr(launcher, "read_owned", lambda: None)
    monkeypatch.setattr(launcher, "listening_pids", lambda port: [])
    monkeypatch.setattr(launcher, "port_in_use", lambda port: False)
    monkeypatch.setattr(launcher, "orphan_llama_servers", lambda config: [])
    assert launcher.status(SimpleNamespace()) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["active_answers"] is None
    assert "active_answers_error" in payload


def test_update_checkout_waits_before_fast_forward_and_from_windows_restart(monkeypatch, tmp_path):
    events: list[str] = []
    old_head = "b" * 40
    new_head = "a" * 40
    owned = {"pid": 321, "start_ticks": 99, "head": old_head}

    # 1) update_checkout waits before git merge --ff-only when an owned backend is running.
    monkeypatch.setattr(launcher, "say", lambda message: None)
    monkeypatch.setattr(launcher, "load_config", lambda: {})
    monkeypatch.setattr(launcher, "read_owned", lambda: owned)
    git_states = iter([state(head=old_head, remote=new_head, behind=1), state(head=new_head, remote=new_head, behind=0)])
    monkeypatch.setattr(launcher, "read_git_state", lambda fetch: next(git_states))
    monkeypatch.setattr(launcher, "wait_for_active_answers", lambda config, port, pid, ticks=None: events.append(("wait", pid, ticks)))
    monkeypatch.setattr(launcher, "git", lambda *args, **kwargs: (events.append(("git", args[0])), "")[1])

    updated = launcher.update_checkout(no_update=False)
    assert updated.head == new_head
    assert events == [("wait", 321, 99), ("git", "merge")]

    # 2) start(--from-windows) waits before stopping and returning WINDOWS_STARTS_BACKEND.
    events.clear()
    monkeypatch.setattr(launcher, "CANONICAL_REPO", launcher.REPO)
    monkeypatch.setattr(launcher, "STATE_DIR", tmp_path)
    monkeypatch.setattr(launcher, "read_git_state", lambda fetch: state(head=new_head))
    monkeypatch.setattr(launcher, "update_checkout", lambda no_update: state(head=new_head))
    monkeypatch.setattr(launcher, "ensure_backend_env", lambda: None)
    monkeypatch.setattr(launcher, "ensure_frontend_deps", lambda config: None)
    monkeypatch.setattr(launcher, "ensure_frontend_build", lambda config: False)
    monkeypatch.setattr(launcher, "ensure_database", lambda env: None)
    monkeypatch.setattr(launcher, "resolve_port_conflict", lambda port: None)
    monkeypatch.setattr(launcher, "orphan_llama_servers", lambda config: [])
    monkeypatch.setattr(launcher, "stop_owned", lambda reason: (events.append("stop"), True)[1])

    args = SimpleNamespace(no_update=False, no_browser=True, from_windows=True, backend_started=False)
    assert launcher.start(args) == launcher.WINDOWS_STARTS_BACKEND
    assert events == [("wait", 321, 99), "stop"]


def test_wait_for_active_answers_fails_closed_on_corrupt_db_and_main_handles_ctrl_c(monkeypatch, tmp_path):
    corrupt = tmp_path / "jarvisos.db"
    corrupt.write_bytes(b"not a sqlite database at all")
    backend = launcher.ProcInfo(4242, ["uvicorn", "app.main:app"], str(launcher.REPO / "backend"), "/usr/bin/python", 1, 99)
    monkeypatch.setattr(launcher, "proc_info", lambda pid: backend)
    monkeypatch.setattr(launcher, "_is_zombie", lambda pid: False)
    with pytest.raises(launcher.LaunchError):
        launcher.wait_for_active_answers({"JARVISOS_DATA_ROOT": str(tmp_path)}, 8000, 4242, 99, poll_interval=0.0)

    messages: list[str] = []
    monkeypatch.setattr(launcher, "say", messages.append)
    monkeypatch.setattr(launcher, "start", lambda args: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert launcher.main(["start"]) == 130
    assert any("Cancelled" in msg for msg in messages)
