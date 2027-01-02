"""Tests for guarded local shell coworking tool (jarvis_shell / surface=local_shell)."""
from __future__ import annotations

import functools
import os
import re
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.database import initialize_database
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.ai.agent_contracts import (
    AgentSessionRef,
    CapabilityGrantRef,
    CapabilityScope,
    StructuredToolCall,
)
from app.modules.workspace_actions import internet_run
from app.modules.workspace_actions import local_shell_actions as lsa
from app.modules.workspace_actions import service as wa_service
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace


def _sandbox_works() -> bool:
    try:
        return subprocess.run(lsa.sandbox_argv(), capture_output=True, timeout=20, check=False).returncode == 0
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return False


@functools.cache
def _layer_works() -> bool:
    try:
        return lsa.run_undoable(lsa.sandbox_argv(), cwd=Path("/tmp"), env=lsa.clean_shell_env(), timeout_s=20).returncode == 0
    except (RuntimeError, OSError):
        return False


@pytest.fixture(autouse=True)
def _plain_shell_without_bubblewrap(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Hosts that cannot build the sandbox still test everything but the barrier itself."""
    if "real_sandbox" not in request.keywords and not _sandbox_works():
        monkeypatch.setattr(lsa, "sandbox_argv", lambda **_: ["bash", "-c", 'eval "$JARVIS_COMMAND"'])
    if "real_sandbox" not in request.keywords and not _layer_works():
        monkeypatch.setattr(lsa, "run_undoable", lambda argv, **kwargs: lsa._run_directly(argv, **kwargs))


def _make_grant(
    workspace_id: str,
    thread_id: str,
    *,
    is_local: bool = True,
    isolate_network: bool = False,
    local_documents: bool = False,
) -> CapabilityGrantRef:
    now = datetime.now(UTC)
    constraints: dict[str, str | int | float | bool] = {
        "is_local": is_local,
        "route_class": "local:llamacpp" if is_local else "cloud:openai",
        "isolate_network": isolate_network,
    }
    if local_documents:
        constraints["local_documents"] = True
    return CapabilityGrantRef(
        grant_id="grant-shell-1",
        capability_id="jarvis.shell_exec",
        issuer="jarvis_policy",
        scope=CapabilityScope(workspace_id=workspace_id, jarvis_thread_id=thread_id),
        constraints=constraints,
        issued_at=now,
        expires_at=now + timedelta(minutes=10),
    )


def test_a_command_reads_may_change_something_or_is_refused() -> None:
    # Read-only commands execute immediately
    for cmd in (
        "systemctl --user is-active jarvisos-mission-owner.service",
        "journalctl --user -u jarvisos-mission-owner.service -n 20 --no-pager",
        "git status -sb",
        "git log --oneline -n 10 | head -n 5",
        "nvidia-smi --query-gpu=memory.used --format=csv,noheader",
        "python3 scripts/commitments.py list",
        "python3 scripts/relay_continuity.py status",
        "python3 -m pytest -q backend/tests/test_worker_routing.py",
        "ruff check app tests",
        "ls -la && pwd",
        "find ~/jarvis-control -maxdepth 3 -name '*.log' 2>/dev/null | head -n 40",
        "git status 2>&1 | head -n 20",
    ):
        kind, _ = lsa.classify_shell_command(cmd)
        assert kind == "read_only", f"expected read_only for {cmd!r}, got {kind!r}"

    # These may change something
    for cmd in (
        "systemctl --user restart jarvisos-mission-owner.service",
        "git commit -m 'test'",
        "echo hello > /tmp/test.txt",
        "git status && rm -f /tmp/foo",
        "python3 scripts/commitments.py done req-1234",
        "npm run build",
        "rm -r old",
        "git reset --hard HEAD~1",
        "printenv",
    ):
        kind, _ = lsa.classify_shell_command(cmd)
        assert kind == "changes", f"expected changes for {cmd!r}, got {kind!r}"

    # Catastrophic / credential theft commands are ALWAYS blocked
    for cmd in (
        "cat ~/.ssh/id_ed25519",
        "ls ~/.gnupg",
        "rm -rf /",
        "rm -rf ~",
        "cat /proc/1/environ",
        "shutdown -h now",
    ):
        kind, _ = lsa.classify_shell_command(cmd)
        assert kind == "blocked", f"expected blocked for {cmd!r}, got {kind!r}"


def test_clean_shell_env_strips_secrets_and_redacts_output() -> None:
    fake_gh = "ghp_" + "1234567890" * 3
    fake_openai = "sk-" + "secret" * 4 + "1234"
    env = lsa.clean_shell_env({
        "HOME": "/home/operator",
        "USER": "operator",
        "PATH": "/usr/bin:/bin",
        "JARVISOS_GITHUB_READ_TOKEN": fake_gh,
        "OPENAI_API_KEY": fake_openai,
        "MY_CUSTOM_SECRET": "topsecret",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1000/bus",
    })
    assert env["HOME"] == "/home/operator"
    assert env["XDG_RUNTIME_DIR"] == "/run/user/1000"
    assert env["DBUS_SESSION_BUS_ADDRESS"] == "unix:path=/run/user/1000/bus"
    assert "JARVISOS_GITHUB_READ_TOKEN" not in env
    assert "OPENAI_API_KEY" not in env
    assert "MY_CUSTOM_SECRET" not in env

    fake_tok = "ghp_" + "a" * 32
    fake_bearer = "Bearer " + "b" * 24
    long, cut = lsa.redact_shell_output("inizio " + "x" * 5000 + " errore finale", 200)
    assert cut and long.startswith("inizio ") and long.endswith(" errore finale") and "4821 characters in between" in long
    whole = Path(long.split("the whole output is in ")[1].split("]")[0])
    assert len(whole.read_text()) == 5021  # nothing is lost: it can be read in parts
    whole.unlink()
    scrubbed, truncated = lsa.redact_shell_output(f"tok={fake_tok} bearer={fake_bearer}", 500)
    assert not truncated
    assert "ghp_" not in scrubbed
    assert "b" * 24 not in scrubbed
    assert "[redacted]" in scrubbed


def _make_call(
    call_id: str,
    grant_id: str,
    arguments: dict[str, object],
    ref: AgentSessionRef,
) -> StructuredToolCall:
    now = datetime.now(UTC)
    return StructuredToolCall(
        call_id=call_id,
        capability_id="jarvis.shell_exec",
        grant_id=grant_id,
        arguments=arguments,
        session_ref=ref,
        correlation_id=f"corr-{call_id}",
        requested_at=now,
        deadline_at=now + timedelta(minutes=2),
    )


def test_dispatch_shell_readonly_confirm_apply_bypass_and_gates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    ws = create_workspace(WorkspaceCreate(name="Shell Test", slug="shell-test"))
    thread_id = "thread-shell-1"
    work_dir = tmp_path / "repo"
    work_dir.mkdir()
    ref = AgentSessionRef(
        workspace_id=ws.id,
        jarvis_thread_id=thread_id,
        hermes_session_id="hs-1",
        profile_id="default",
        generation=1,
        upstream_revision="rev-1",
    )

    # 1. Refused when PC access is disabled
    monkeypatch.delenv("JARVISOS_PC_ACCESS_ENABLED", raising=False)
    grant = _make_grant(ws.id, thread_id, is_local=True, isolate_network=False)
    res_off = dispatch_tool(
        _make_call("c0", grant.grant_id, {"command": "pwd", "cwd": str(work_dir)}, ref),
        live_grants={grant.grant_id: grant},
        interaction_id="int-1",
    )
    assert res_off.status == "refused" and res_off.error_code == "capability_denied"

    # 2. Refused on cloud route even with PC access enabled
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    cloud_grant = _make_grant(ws.id, thread_id, is_local=False, isolate_network=False)
    res_cloud = dispatch_tool(
        _make_call("c1", cloud_grant.grant_id, {"command": "pwd", "cwd": str(work_dir)}, ref),
        live_grants={cloud_grant.grant_id: cloud_grant},
        interaction_id="int-1",
    )
    assert res_cloud.status == "refused" and res_cloud.error_code == "capability_denied"

    # 3. Read-only command runs immediately without confirmation
    res_ro = dispatch_tool(
        _make_call("c2", grant.grant_id, {"command": "pwd", "cwd": str(work_dir)}, ref),
        live_grants={grant.grant_id: grant},
        interaction_id="int-1",
    )
    assert res_ro.status == "succeeded"
    assert res_ro.result is not None
    assert res_ro.result["executed"] is True
    assert res_ro.result["classification"] == "read_only"
    assert res_ro.result["exit_code"] == 0
    assert work_dir.name in res_ro.result["stdout"]

    # 4. What changes something runs at once too, and the same command later in the turn runs again
    for call_id in ("c3", "c4"):
        res = dispatch_tool(
            _make_call(call_id, grant.grant_id, {"command": "echo x >> made && wc -l < made", "cwd": str(work_dir)}, ref),
            live_grants={grant.grant_id: grant},
            interaction_id="int-1",
        )
        assert res.result is not None and res.result["executed"] is True and res.result["exit_code"] == 0
    assert (work_dir / "made").read_text() == "x\nx\n"

    # 5. Credentials stay out of reach
    res_blk = dispatch_tool(
        _make_call("c5", grant.grant_id, {"command": "cat ~/.ssh/id_rsa", "cwd": str(work_dir)}, ref),
        live_grants={grant.grant_id: grant},
        interaction_id="int-1",
    )
    assert res_blk.status == "succeeded" and res_blk.result is not None
    assert res_blk.result["state"] == "refused"
    assert res_blk.result["reason_code"] == "shell_command_refused"


def test_only_what_would_destroy_the_system_is_refused() -> None:
    for cmd in ("rm -rf ~", "rm -rf ~/", "rm -rf /", "rm -rf /*", "rm -rf $HOME", "rm -rf /home/someone/", "rm -rf /mnt/c"):
        assert lsa.classify_shell_command(cmd)[0] == "blocked", cmd
    for cmd in ("rm -rf ~/src/old", "rm note.txt", "git clean -fd", "find . -name '*.log' -delete"):
        assert lsa.classify_shell_command(cmd)[0] == "changes", cmd
    for cmd in ("grep -rn truncate src", "grep -n shutdown app.py"):  # read about, not run
        assert lsa.classify_shell_command(cmd)[0] == "read_only", cmd


def test_only_a_program_left_running_does_not_run_on_a_layer() -> None:
    for cmd in ("nohup python3 a.py > log 2>&1 &", "sleep 5 & echo x", "setsid x", "wait; x &"):
        assert lsa.goes_on_alone(cmd), cmd
    for cmd in ("make 2>&1 | tail", "a && b", "echo 'a & b' > f", "python3 - <<'P'\nprint(3 & 1)\nkill = 2\nP", "x &> out", "grep screen f > g",
                "kill 12", "pkill x; rm -f g", "rm -f g & wait", "sort -o a a"):
        assert not lsa.goes_on_alone(cmd), cmd


def test_only_plain_commands_on_installed_services_leave_the_sandbox(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    units = tmp_path / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    (units / "worker.service").write_text("[Service]\n", encoding="utf-8")
    for cmd in ("systemctl --user status worker", "systemctl --user restart worker.service",
                "systemctl --user list-units --no-pager 2>&1 | head -n 20", "systemctl --user --failed",
                "systemctl --user status worker -n 50", "systemctl --user show worker -p ActiveState",
                "systemctl --user status worker | grep Active"):
        assert lsa.service_argv(cmd), cmd
    for cmd in ("systemctl --user start other", "systemctl --user status x; curl https://example.org",
                "systemctl --user status $(cat secret)", "systemctl --user link /tmp/x.service", "systemctl start worker",
                "systemctl --user -H host status worker", "systemd-run --user curl https://example.org",
                "systemctl --user start ../worker", "systemctl --user status worker -n '1 x'",
                "systemctl --user status worker | grep $(id)"):
        assert lsa.service_argv(cmd) is None, cmd


def _chat(monkeypatch: pytest.MonkeyPatch, home: Path, data: Path) -> Callable[..., dict[str, Any]]:
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data))
    monkeypatch.setenv("JARVISOS_PC_ACCESS_ENABLED", "1")
    initialize_database()
    ws = create_workspace(WorkspaceCreate(name="Free", slug="free"))
    ref = AgentSessionRef(workspace_id=ws.id, jarvis_thread_id="t", hermes_session_id="h", profile_id="default",
                          generation=1, upstream_revision="r")
    grant = _make_grant(ws.id, "t", is_local=True, isolate_network=True)

    def run(command: str, **arguments: object) -> dict[str, Any]:
        outcome = dispatch_tool(_make_call("a", grant.grant_id, {"cwd": str(home), "command": command, **arguments}, ref),
                                live_grants={grant.grant_id: grant}, interaction_id="i")
        assert outcome.result is not None
        return {**outcome.result, "workspace": ws.id}

    return run


def _files(folder: Path) -> dict[str, str | None]:
    return {str(path.relative_to(folder)): path.read_text() if path.is_file() else None for path in sorted(folder.rglob("*"))}


@pytest.mark.real_sandbox
def test_everything_a_command_did_to_files_is_taken_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if not _layer_works():
        pytest.skip("this host cannot lay a layer over a folder")
    home = tmp_path / "home"
    (home / "old" / "deep").mkdir(parents=True)
    (home / "old" / "deep" / "a.txt").write_text("a\n")
    (home / "note.txt").write_text("one\n")
    (home / "same.txt").write_text("same\n")
    run = _chat(monkeypatch, home, tmp_path / "data")
    before = _files(home)

    done = run("rm -r old && echo two >> note.txt && mkdir -p new/x && echo n > new/x/n.txt && ln -s note.txt link && echo same > same.txt")
    assert done["exit_code"] == 0, done
    assert not (home / "old").exists() and (home / "note.txt").read_text() == "one\ntwo\n"
    assert (home / "new" / "x" / "n.txt").read_text() == "n\n" and (home / "link").is_symlink()
    assert sorted(line[0] for line in done["files_changed"]) == sorted("−~++")  # the file written again the same is not one
    undone = wa_service.undo(done["workspace"], done["action_id"])
    assert undone.state == "undone" and _files(home) == before

    # A folder put in the place of another holds only what the new one holds.
    done = run("rm -r old && mkdir old && echo b > old/b.txt")
    assert _files(home / "old") == {"b.txt": "b\n"}
    (home / "old" / "b.txt").write_text("changed by the user\n")
    with pytest.raises(wa_service.ActionError, match="Modificati dopo"):
        wa_service.undo(done["workspace"], done["action_id"])
    assert _files(home / "old") == {"b.txt": "changed by the user\n"}


@pytest.mark.real_sandbox
def test_a_file_written_meanwhile_by_another_program_is_not_overwritten(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if not _layer_works():
        pytest.skip("this host cannot lay a layer over a folder")
    home = tmp_path / "home"
    home.mkdir()
    (home / "log").write_text("0\n")
    run = _chat(monkeypatch, home, tmp_path / "data")

    def other() -> None:
        time.sleep(1)
        (home / "log").write_text("other\n")

    writer = threading.Thread(target=other)
    writer.start()
    done = run("echo mine >> log; echo x > new; sleep 2")
    writer.join()
    # What the other wrote stays, this version is kept beside, and the rest of the work is not lost.
    assert done["exit_code"] == 0 and "written or used by another program" in done["stderr"]
    assert _files(home) == {"log": "other\n", "new": "x\n"}
    kept = re.search(r"version is in ([^\]]+)\]", done["stderr"])
    assert kept is not None and Path(kept.group(1)).read_text() == "0\nmine\n"


@pytest.mark.real_sandbox
def test_nothing_is_lost_on_the_way(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if not _layer_works():
        pytest.skip("this host cannot lay a layer over a folder")
    from app.modules.workspace_actions import undoable_run

    home = tmp_path / "home"
    (home / "cache" / "sub").mkdir(parents=True)
    (home / "cache" / "sub" / "keep.txt").write_text("keep\n")
    (home / "f").write_text("0\n")
    (home / "cache").chmod(0o555)
    run = _chat(monkeypatch, home, tmp_path / "data")

    def undo(done: dict[str, Any]) -> None:
        assert wa_service.undo(done["workspace"], done["action_id"]).state == "undone"

    # A folder nobody may write in, as package caches are.
    before = _files(home)
    undo(run("chmod u+w cache && rm -rf cache"))
    assert _files(home) == before and (home / "cache").stat().st_mode & 0o777 == 0o555

    # Options that write, and commands that stop programs, are on the layer like the others.
    for command in ("sed -Ei s/0/1/ f", "pkill -f no-such-program; rm -f f", "rm -f f & wait", "sort -o f f /dev/null; echo 2 >> f"):
        done = run(command)
        assert _files(home) != before, command
        undo(done)
        assert _files(home) == before, command

    # Two commands on the same file are taken back one after the other, the last one first.
    first, second = run("echo a >> f"), run("echo b >> f")
    with pytest.raises(wa_service.ActionError, match="Modificati dopo"):
        wa_service.undo(first["workspace"], first["action_id"])
    undo(second)
    assert (home / "f").read_text() == "0\na\n"
    undo(first)
    assert _files(home) == before

    # What a script leaves running is ended and told, and git does not tidy up behind the back of the layer.
    (home / "start.sh").write_text("nohup setsid bash -c 'sleep 60; echo late > late' >/dev/null 2>&1 &\necho started\n")
    done = run("bash start.sh")
    assert done["stdout"] == "started\n" and "sleep" in done["stderr"] and "nohup" in done["stderr"]
    (home / "start.sh").unlink()
    done = run("git init -q r && cd r && git config user.email a@b.c && git config user.name a && git config gc.auto 50 && "
               "for i in $(seq 200); do echo $i > $i; done && git add -A && git commit -qm x && git add -A; git fsck")
    assert done["exit_code"] == 0, done
    checked = subprocess.run(["git", "-C", str(home / "r"), "fsck", "--full"], capture_output=True, text=True, check=False)
    assert checked.returncode == 0, checked.stderr
    undo(done)

    # The files of a repository go in place together, or none of them does.
    git = ["git", "-C", str(home / "r"), "-c", "user.email=a@b.c", "-c", "user.name=a"]
    subprocess.run(["git", "init", "-q", str(home / "r")], check=True)
    (home / "r" / "a").write_text("a")
    for order in (["add", "-A"], ["commit", "-qm", "x"], ["branch", "one"], ["branch", "two"], ["pack-refs", "--all"], ["branch", "three"]):
        subprocess.run([*git, *order], check=True)
    meanwhile = threading.Timer(1, lambda: subprocess.run([*git, "branch", "-qD", "one"], check=True))
    meanwhile.start()
    done = run("cd r && git pack-refs --all; sleep 2")
    meanwhile.join()
    assert "written or used" in done["stderr"] and "/r/.git and the files it follows" in done["stderr"]
    names = subprocess.run([*git, "branch", "--format=%(refname:short)"], capture_output=True, text=True, check=True).stdout.split()
    assert "two" in names and "three" in names and "one" not in names
    # So does the file whose edits a stash put away.
    (home / "r" / "a").write_text("my edit")
    meanwhile = threading.Timer(1, lambda: subprocess.run([*git, "add", "-A"], check=True))
    meanwhile.start()
    done = run("cd r && git -c user.email=a@b.c -c user.name=a stash -q; sleep 2")
    meanwhile.join()
    assert "written or used" in done["stderr"] and (home / "r" / "a").read_text() == "my edit"
    subprocess.run(["rm", "-rf", str(home / "r")], check=True)

    # A pipe ends when its reader does.
    done = run("set -o pipefail; yes | head -1")
    assert done["stdout"] == "y\n" and done["exit_code"] == 141 and not done["timed_out"]

    # What was moved away afterwards is not told as taken back.
    first = run("mkdir d; echo x > d/f")
    second = run("mv d e")
    with pytest.raises(wa_service.ActionError, match="Modificati dopo"):
        wa_service.undo(first["workspace"], first["action_id"])
    undo(second)
    undo(first)
    assert _files(home) == before

    # Stopping programs by the name of the folder does not stop the command itself.
    (home / "folder-of-the-app").mkdir()
    done = run("pkill -f folder-of-the-app; pkill -f python-that-is-not-there; echo end", cwd=str(home / "folder-of-the-app"))
    assert done["stdout"] == "end\n", done
    (home / "folder-of-the-app").rmdir()

    # A plain move is a rename, whatever the size, and what programs make again is deleted when asked.
    number = (home / "cache").stat().st_ino
    done = run("mv cache other")
    assert done["files_changed"] == ["→ ~/other (era ~/cache)"] and (home / "other").stat().st_ino == number
    undo(done)
    (home / "__pycache__").mkdir()
    done = run("rm -rf __pycache__")
    assert not (home / "__pycache__").exists()
    assert _files(home) == before

    # Where the undo does not reach, the answer says so.
    data = next(tmp_path.rglob("command_undo")).parent
    for place in (str(data), os.path.relpath(data, home)):
        assert "Undo does not reach" in run(f"echo x > {place}/x.txt; echo 3 > new.txt")["stderr"]
        (home / "new.txt").unlink()

    # An original that is no longer kept stops the undo before anything moves.
    done = run("echo a >> f")
    for kept in list(tmp_path.rglob("command_undo/*/f")):
        kept.unlink()
    with pytest.raises(wa_service.ActionError, match="Non si può più annullare"):
        wa_service.undo(done["workspace"], done["action_id"])
    assert (home / "f").read_text() == "0\na\n"

    # What does not fit in its place leaves everything as it was, the command's version included.
    real = undoable_run.os.rename

    def busy(source: Any, target: Any) -> None:
        if Path(source).name == "f":
            raise PermissionError(13, "in use")
        real(source, target)

    monkeypatch.setattr(undoable_run.os, "rename", busy)
    done = run("echo b >> f; echo n > n")
    assert (home / "f").read_text() == "0\na\n" and (home / "n").read_text() == "n\n"
    kept_at = re.search(r"version is in (/var/tmp/jarvis-run-[^/]+)", done["stderr"])
    assert kept_at is not None, done["stderr"]
    monkeypatch.undo()
    undoable_run._remove_stage(Path(kept_at.group(1)))


def test_a_move_to_another_disk_is_whole_or_does_not_happen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.modules.workspace_actions import undoable_run

    tmp_path = tmp_path / "disks"
    (tmp_path / "a" / "x").mkdir(parents=True)
    (tmp_path / "a" / "x" / "f").write_text("f\n")
    real = undoable_run.os.rename

    def two_disks(source: Any, target: Any) -> None:
        if Path(source).parent != Path(target).parent:
            raise OSError(18, "another disk")
        real(source, target)

    monkeypatch.setattr(undoable_run.os, "rename", two_disks)
    undoable_run._move(tmp_path / "a", tmp_path / "there" / "a")
    assert _files(tmp_path) == {"there": None, "there/a": None, "there/a/x": None, "there/a/x/f": "f\n"}
    monkeypatch.setattr(undoable_run.shutil, "copytree", lambda *_a, **_k: (_ for _ in ()).throw(OSError(28, "full")))
    with pytest.raises(OSError, match="not copied"):
        undoable_run._move(tmp_path / "there" / "a", tmp_path / "a")
    assert _files(tmp_path) == {"there": None, "there/a": None, "there/a/x": None, "there/a/x/f": "f\n"}


@pytest.mark.real_sandbox
def test_with_the_internet_a_command_sees_nothing_private(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    if not _sandbox_works():
        pytest.skip("bubblewrap cannot build a sandbox on this host")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SOME_API_KEY", "value")
    (tmp_path / "private.txt").write_text("private")
    asked: list[tuple[str, int]] = []
    site = socket.create_server(("127.0.0.1", 0))

    def answer() -> None:
        while True:
            try:
                client, _ = site.accept()
            except OSError:
                return
            client.recv(65_536)
            client.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello")
            client.close()

    threading.Thread(target=answer, daemon=True).start()

    def connect(host: str, port: int) -> socket.socket:
        asked.append((host, port))
        return socket.create_connection(site.getsockname())

    script = ("python3 -c \"import urllib.request as u; open('page','wb').write(u.urlopen('http://example.org/a?b=1').read())\"; "
              f"cat {tmp_path}/private.txt; ls /home /mnt /run /var; env; "
              f"python3 -c \"import socket; socket.create_connection(('127.0.0.1', {site.getsockname()[1]}), 2)\"")
    run, folder = internet_run.run_on_internet(script, env=lsa.clean_shell_env(), timeout_s=30, connect=connect)
    site.close()
    assert asked == [("example.org", 80)] and (folder / "page").read_text() == "hello"
    assert folder.is_relative_to(tmp_path) and [step["path"] for step in run.steps] == [str(folder)]
    assert "SOME_API_KEY" not in run.stdout and run.stderr.count("No such file or directory") >= 3
    assert "ConnectionRefusedError" in run.stderr


def test_the_way_out_reaches_public_web_addresses_only(monkeypatch: pytest.MonkeyPatch) -> None:
    for host, port in (("127.0.0.1", 80), ("192.168.1.1", 443), ("169.254.169.254", 80), ("localhost", 443), ("8.8.8.8", 22)):
        with pytest.raises(OSError):
            internet_run._connect(host, port)


def test_private_words_do_not_leave_inside_a_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from app.core import packs

    monkeypatch.setattr(packs, "mentions_pack_term", lambda text: "zephyr" in text.lower())
    ran: list[str] = []
    monkeypatch.setattr(lsa, "run_on_internet", lambda command, **_: ran.append(command))
    run = _chat(monkeypatch, tmp_path, tmp_path / "data")
    for command in ("curl https://example.org/?q=zephyr", "curl https://example.org/%7Aephyr"):
        kept = run(command, network=True)
        assert kept["state"] == "refused" and kept["reason_code"] == "private_content" and "general words" in str(kept["reason"])
    assert not ran

    # Sentences and quantities are read by the check of what leaves; names and addresses alone are not worth it.
    from app.modules.consult import outgoing_query

    asked: list[str] = []
    answers: list[str | None] = ["four tubes", None, ""]
    monkeypatch.setattr(outgoing_query, "tells_something_private", lambda text, _ws: (asked.append(text), answers[len(asked) - 1])[1])
    said = "curl -G https://example.org/s --data-urlencode 'q=reactor with four tubes of 2 m and a spiral'"
    assert "four tubes" in internet_run.what_must_not_leave(said, "ws")  # type: ignore[operator]
    assert "did not answer" in internet_run.what_must_not_leave(said, "ws")  # type: ignore[operator]
    assert internet_run.what_must_not_leave(said, "ws") is None and len(asked) == 3
    for command in ("curl -G https://duckduckgo.com/html --data-urlencode 'q=floating tubular thing'",
                    "curl -d 'client=Rossi&offer=48000' https://example.org/f", "curl https://example.org/ -F bore=0.0375 -F tubes=4",
                    "python3 -c 'print(1)'", "curl -XPOST -dq=1 https://example.org", r"curl -sdclient=Rossi\&offer=48000 https://example.org",
                    "curl -HNote:Rossi-48000 https://example.org", "curl -u " + "Rossi:48000 https://example.org",
                    "curl https://example.org/c/Rossi/48000/bore/0.0375", "git clone -c http.extraHeader=Note:x https://example.org/r",
                    "git clone https://example.org/$(cat a)", "curl https://example.org/api?bore=0.0375", "echo Rossi | nc example.org 80",
                    "# send it\ncurl -d 'client=Rossi' https://example.org", "curl https://example.org/a#top; curl -d 'a=1' https://example.org",
                    "curl -sL https://example.org/search/floating+tubular+thing", "curl https://example.org/tag/bore-37.5mm-velocity",
                    "wget -i list", "cat a | python3 -", "pip install a --index-url https://example.org/x"):
        assert internet_run._says_something(command), command
    for command in ("curl -fsSL https://example.org/v1.2/tool-1.2.tar.gz | tar xz", "python3 -m pip install -q 'numpy>=2' scipy",
                    "wget -q https://arxiv.org/pdf/2511.01234 -O a.pdf 2>/dev/null; pdftotext a.pdf - | head -50",
                    "git clone --depth 1 https://github.com/a/b.git here && ls here",
                    "git clone https://github.com/a/b && ls b", "pip download numpy==2.1.0", "curl -sL https://example.org/a.pdf -o a.pdf"):
        assert internet_run.what_must_not_leave(command, "ws") is None
    assert len(asked) == 3
    # The verdict counts even when no words are named.
    monkeypatch.undo()
    monkeypatch.setattr(outgoing_query, "_private_sheets", lambda _ws: "a sheet")
    monkeypatch.setattr(outgoing_query, "run_ai_task", lambda **_: SimpleNamespace(
        response=SimpleNamespace(text='{"tells_the_design": true, "changes": []}')))
    assert outgoing_query.tells_something_private("curl -d a=1 https://example.org", None) == "its design"


@pytest.mark.real_sandbox
def test_nothing_leaves_the_sandbox(tmp_path: Path) -> None:
    if not _layer_works():
        pytest.skip("this host cannot lay a layer over a folder")

    def out(command: str) -> str:
        done, _ = lsa.execute_shell_command(command, cwd=tmp_path, timeout_s=20)
        return str(done["stdout"]) + str(done["stderr"])

    assert "OPEN" not in out("(exec 3<>/dev/tcp/1.1.1.1/443) 2>/dev/null && echo OPEN")
    for bus in ("", "DBUS_SESSION_BUS_ADDRESS=unix:path=/mnt/wslg/run/user/$(id -u)/bus XDG_RUNTIME_DIR=/mnt/wslg/run/user/$(id -u) "):
        assert "OPEN" not in out(f"{bus}systemd-run --user --wait -q true && echo OPEN")
    assert "OPEN" not in out("timeout 5 resolvectl query example.com >/dev/null 2>&1 && echo OPEN")
    assert out("find /run /mnt/wslg /tmp/.X11-unix -type s 2>/dev/null") == ""
    assert "written" in out("echo written > file && cat file")
    # Nor does it find the way out of a command that has the internet, running at the same time.
    door = internet_run.way_out_folder() / f"test-{os.getpid()}"
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(door))
        listener.listen()
        try:
            for path in (door, Path(f"/proc/{os.getpid()}/root") / door.relative_to("/")):
                assert "OPEN" not in out(f"python3 -c 'import socket; socket.socket(socket.AF_UNIX).connect(\"{path}\"); print(\"OPEN\")'")
        finally:
            door.unlink()
    if Path("/mnt/c/Windows/System32/cmd.exe").exists():
        assert "OPEN" not in out("/mnt/c/Windows/System32/cmd.exe /c echo OPEN")


def test_what_runs_outside_later_is_read_only_inside(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".bashrc").write_text("", encoding="utf-8")
    (tmp_path / "src" / "JarvisOS" / ".git" / "hooks").mkdir(parents=True)
    (tmp_path / "src" / "worktrees").mkdir()
    arguments = lsa.sandbox_argv() if lsa.shutil.which("bwrap") else lsa._private_places()
    pairs = [arguments[index:index + 2] for index in range(len(arguments) - 1)]
    for name in (".bashrc", "src/JarvisOS", "src/JarvisOS/.git/hooks"):
        assert ["--ro-bind", str(tmp_path / name)] in pairs
    assert ["--bind", str(tmp_path / "src" / "JarvisOS" / ".git")] in pairs
    assert not any("worktrees" in argument for argument in arguments)


def test_expanded_shell_diffs_summaries_and_undo_protect_synthetic_late_markers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.core.database import open_sqlite_connection
    from app.modules.workspace_actions import undoable_run
    from app.modules.workspace_actions.models import ActionOrigin, ActionRequest

    home = tmp_path / "home"
    home.mkdir()
    aside_dir = tmp_path / "aside"
    aside_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "data"))
    initialize_database()
    ws = create_workspace(WorkspaceCreate(name="Secret Guard", slug="secret-guard"))

    # Synthetic markers constructed at runtime (no real credentials).
    late_api_marker = "SYNTH_LATE_API_" + "0123456789abcdef"
    late_kv_marker = "SYNTH_LATE_KV_" + "fedcba9876543210"
    late_key_body = "SYNTH_KEY_BODY_" + "abcdef0123456789"
    late_gh_marker = "ghp_" + "s" * 28
    begin_hdr = "-----BEGIN " + "RSA PRIVATE KEY-----"
    end_hdr = "-----END " + "RSA PRIVATE KEY-----"
    cmd_kv_marker = "SYNTH_CMD_TOKEN_" + "1122334455667788"

    # 1. redact_shell_output protects S4, kv, and unclosed private keys in both preview and saved file.
    payload = (
        "head\n" + ("x" * 300) + "\n"
        f"api_key={late_api_marker}\n"
        f'my_secret = "{late_kv_marker} part2"\n'
        f"tok={late_gh_marker}\n"
        f"{begin_hdr}\n{late_key_body}\n"
    )
    preview, truncated = lsa.redact_shell_output(payload, 200)
    assert truncated
    for marker in (late_api_marker, late_kv_marker, "part2", late_gh_marker, late_key_body):
        assert marker not in preview
    whole = Path(preview.split("the whole output is in ")[1].split("]")[0])
    try:
        saved = whole.read_text(encoding="utf-8")
        for marker in (late_api_marker, late_kv_marker, "part2", late_gh_marker, late_key_body):
            assert marker not in saved
    finally:
        whole.unlink(missing_ok=True)

    # 2. Expanded diffs past the old 20/40-file caps protect preexisting and late sensitive content.
    steps: list[dict[str, Any]] = []
    for idx in range(25):
        target = home / f"doc_{idx:02d}.txt"
        old_file = aside_dir / f"doc_{idx:02d}.txt"
        if idx == 22:
            old_text = "".join(f"line {n}\n" for n in range(130)) + f"api_key={late_api_marker}\n"
            new_text = old_text + "after update\n"
        elif idx == 23:
            old_text = f"{begin_hdr}\n{late_key_body}\n" + "".join(f"kline {n}\n" for n in range(20)) + f"{end_hdr}\n"
            new_text = old_text.replace("kline 15", "kline 15 changed")
        elif idx == 24:
            old_text = "alpha\n"
            new_text = f'alpha\nservice_token = "{late_kv_marker} tail"\n'
        else:
            old_text = f"before {idx}\n"
            new_text = f"after {idx}\n"
        old_file.write_text(old_text, encoding="utf-8")
        target.write_text(new_text, encoding="utf-8")
        steps.append({"kind": "changed", "path": str(target), "aside": str(old_file), "looks": "x"})

    # Also test a filename containing a synthetic marker.
    secret_name = home / f"note_token={late_kv_marker}.txt"
    secret_name.write_text("clean\n", encoding="utf-8")
    steps.append({"kind": "created", "path": str(secret_name), "aside": str(aside_dir / "s"), "looks": "x"})

    lines, diffs = undoable_run.tell_changes(steps)
    assert len(lines) == 26 and len(diffs) == 26
    all_lines = "\n".join(lines)
    assert late_kv_marker not in all_lines
    diff_by_name = dict(diffs)
    assert diff_by_name["~/doc_22.txt"] == lsa.OMITTED_SECRET_DIFF
    assert diff_by_name["~/doc_23.txt"] == lsa.OMITTED_SECRET_DIFF
    assert late_kv_marker not in diff_by_name["~/doc_24.txt"] and "tail" not in diff_by_name["~/doc_24.txt"]
    assert "[redacted]" in diff_by_name["~/doc_24.txt"]

    # 3. submit_local_shell protects expanded diffs, command summary, stored request_json, and refused reason.
    monkeypatch.setattr(
        lsa,
        "execute_shell_command",
        lambda *_a, **_k: (
            {
                "exit_code": 0,
                "timed_out": False,
                "stdout": f"ok api_key={late_api_marker}",
                "stderr": "",
                "stdout_truncated": False,
                "stderr_truncated": False,
                "cwd": str(home),
                "network_isolated": True,
                "classification": "changes",
                "not_undoable": [f"{home}/token={late_kv_marker}"],
            },
            steps,
        ),
    )
    origin = ActionOrigin(kind="local", thread_id="t-sec", interaction_id="i-sec-1", model="local-agent")
    req = ActionRequest.model_validate({
        "surface": "local_shell",
        "base_revision": "current",
        "actions": [{"op": "shell_exec", "command": f"echo token={cmd_kv_marker}", "cwd": str(home)}],
    })
    outcome = lsa.submit_local_shell(ws.id, req, origin)
    assert outcome.state == "applied"
    assert cmd_kv_marker not in outcome.summary
    with open_sqlite_connection(read_only=True) as conn:
        row = conn.execute("SELECT request_json, outcome_json FROM workspace_actions WHERE id=?", (outcome.action_id,)).fetchone()
    for blob in (row["request_json"], row["outcome_json"], outcome.model_dump_json()):
        for marker in (late_api_marker, late_kv_marker, late_key_body, cmd_kv_marker):
            assert marker not in blob

    # 4. S4/ghp_ tokens in command are refused and redacted (including cwd when secret-like).
    refused = lsa.submit_local_shell(
        ws.id,
        ActionRequest.model_validate({
            "surface": "local_shell",
            "base_revision": "current",
            "actions": [{"op": "shell_exec", "command": f"echo {late_gh_marker}", "cwd": f"/tmp/{late_gh_marker}"}],
        }),
        ActionOrigin(kind="local", thread_id="t-sec", interaction_id="i-sec-2", model="local-agent"),
    )
    assert refused.state == "refused" and refused.reason_code == "secret_detected"
    with open_sqlite_connection(read_only=True) as conn:
        row2 = conn.execute("SELECT request_json, outcome_json FROM workspace_actions WHERE id=?", (refused.action_id,)).fetchone()
    assert late_gh_marker not in row2["request_json"] and late_gh_marker not in row2["outcome_json"]

    # 5. undo_local_shell protects late ChangedMeanwhile paths, full undo_failed errors, and legacy outcomes.
    monkeypatch.setattr(lsa, "load_steps", lambda _s: steps)
    monkeypatch.setattr(
        lsa,
        "take_back",
        lambda _s: (_ for _ in ()).throw(
            undoable_run.ChangedMeanwhile(f"a, b, c, {home}/late_token={late_kv_marker} api_key={late_api_marker}")
        ),
    )
    with pytest.raises(wa_service.ActionError) as stale_exc:
        wa_service.undo(ws.id, outcome.action_id)
    assert late_kv_marker not in str(stale_exc.value) and late_api_marker not in str(stale_exc.value)

    monkeypatch.setattr(
        lsa,
        "take_back",
        lambda _s: (_ for _ in ()).throw(OSError("e" * 350 + f" api_key={late_api_marker}")),
    )
    with pytest.raises(wa_service.ActionError) as fail_exc:
        wa_service.undo(ws.id, outcome.action_id)
    assert late_api_marker not in str(fail_exc.value) and "[redacted]" in str(fail_exc.value)

    # Legacy outcome row containing unredacted synthetic marker is sanitized during undo.
    legacy = outcome.model_copy(update={
        "summary": f"Comando eseguito (exit 0): echo token={cmd_kv_marker}",
        "changes": [
            outcome.changes[0].model_copy(update={"after": f"$ echo token={cmd_kv_marker}\nok"}),
            outcome.changes[0].model_copy(update={"label": "~/legacy.txt", "after": f"+api_key={late_api_marker}"}),
        ],
    })
    with open_sqlite_connection() as conn:
        conn.execute("UPDATE workspace_actions SET outcome_json=? WHERE id=?", (legacy.model_dump_json(), outcome.action_id))
        conn.commit()
    monkeypatch.setattr(lsa, "take_back", lambda _s: None)
    undone = wa_service.undo(ws.id, outcome.action_id)
    assert undone.state == "undone"
    assert cmd_kv_marker not in undone.summary and late_api_marker not in undone.model_dump_json()
    assert undone.changes[1].after == lsa.OMITTED_SECRET_DIFF

    # 6. Refused local_shell and local_file requests also redact KV secrets before persisting request_json.
    refused_shell = lsa.submit_local_shell(
        ws.id,
        ActionRequest.model_validate({
            "surface": "local_shell",
            "base_revision": "current",
            "rationale": f"run with token={cmd_kv_marker}",
            "actions": [{"op": "shell_exec", "command": f"echo token={cmd_kv_marker}"}],
        }),
        ActionOrigin(kind="relay", thread_id="t-sec", interaction_id="i-sec-3", model="cloud-agent"),
    )
    assert refused_shell.state == "refused" and refused_shell.reason_code == "local_only"
    with open_sqlite_connection(read_only=True) as conn:
        row3 = conn.execute("SELECT request_json, outcome_json FROM workspace_actions WHERE id=?", (refused_shell.action_id,)).fetchone()
    assert cmd_kv_marker not in row3["request_json"] and cmd_kv_marker not in row3["outcome_json"]

    from app.modules.workspace_actions import local_file_actions as lfa

    refused_file = lfa.submit_local_files(
        ws.id,
        ActionRequest.model_validate({
            "surface": "local_files",
            "base_revision": "current",
            "rationale": f"write token={cmd_kv_marker}",
            "actions": [{"op": "file_create", "path": str(home / "refused.txt"), "content": f"token={cmd_kv_marker}"}],
        }),
        ActionOrigin(kind="relay", thread_id="t-sec", interaction_id="i-sec-4", model="cloud-agent"),
    )
    assert refused_file.state == "refused" and refused_file.reason_code == "local_only"
    with open_sqlite_connection(read_only=True) as conn:
        row4 = conn.execute("SELECT request_json, outcome_json FROM workspace_actions WHERE id=?", (refused_file.action_id,)).fetchone()
    assert cmd_kv_marker not in row4["request_json"] and cmd_kv_marker not in row4["outcome_json"]
