"""Offline tests for spec 423: isolated public reference inputs for agent evaluations."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.benchmarks.agent_eval import reference_snapshot, runner  # noqa: E402

TASKS = _REPO_ROOT / "scripts" / "benchmarks" / "agent_eval" / "new_functions_tasks.json"


def _build(tmp_path: Path, name: str) -> tuple[str, bytes]:
    directory = tmp_path / name / "snapshot"
    directory.mkdir(parents=True)
    digest = reference_snapshot.build_snapshot(directory, "a" * 64)
    return digest, (directory / reference_snapshot.SNAPSHOT_NAME).read_bytes()


def test_snapshot_is_deterministic_and_holds_no_answers_or_host_paths(tmp_path: Path) -> None:
    first, body = _build(tmp_path, "one")
    second, _ = _build(tmp_path, "two")
    assert first == second == hashlib.sha256(body).hexdigest()
    payload = json.loads(body)
    assert payload["schema"] == "public-knowledge-views-v1"
    assert payload["source_tasks_sha256"] == "a" * 64
    text = body.decode()
    tasks = json.loads(TASKS.read_text(encoding="utf-8"))["tasks"]
    for marker in ('"rel_tol"', '"tool_called"', str(tmp_path), os.path.expanduser("~")):
        assert marker not in text
    assert all(task["prompt"] not in text for task in tasks)
    prompt_ids = set(re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                                " ".join(task["prompt"] for task in tasks)))
    assert prompt_ids and all(uid in text for uid in prompt_ids)  # ids the prompts name are not aliased


def test_snapshot_contains_public_project_memory_for_bench_cases(tmp_path: Path) -> None:
    _, body = _build(tmp_path, "bench")
    views = json.loads(body)["views"]

    def result(view_name: str, **arguments: str) -> dict:
        matches = [entry for entry in views if entry["arguments"]["view"] == view_name
                   and all(entry["arguments"].get(key) == value for key, value in arguments.items())]
        assert len(matches) == 1 and matches[0]["error"] is None
        return matches[0]["result"]

    versions = result("design_versions")["design_versions"]
    assert [(item["id"], item["active"]) for item in versions] == [
        ("ver-v1", True), ("ver-v2", False), ("ver-v3", False),
    ]
    for target, expected in (("ver-v2", 0.45), ("ver-v3", 0.20)):
        diff = result("version_diff", base_version_id="ver-v1", target_version_id=target)
        velocity = [item for item in diff["unit_params_changed"] if item["param_key"] == "liquid_velocity"]
        assert len(velocity) == 1
        assert velocity[0]["base_value"] == 0.25
        assert velocity[0]["target_value"] == expected

    records = result("memory_records")["memory_records"]
    assert any(item["status"] == "accepted" and item["title"] == "Pump discharge pressure cap"
               and "5.5 bar" in item["summary"] for item in records)
    assert all("supplier" not in item["summary"].lower() for item in records)
    assert "wall thickness" not in body.decode().lower()


def test_verify_snapshot_rejects_extra_entries_symlinks_and_changed_bytes(tmp_path: Path) -> None:
    directory = tmp_path / "snap"
    directory.mkdir()
    path = directory / reference_snapshot.SNAPSHOT_NAME
    path.write_text("{}\n", encoding="utf-8")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    reference_snapshot.verify_snapshot(directory, digest)
    with pytest.raises(ValueError, match="differs"):
        reference_snapshot.verify_snapshot(directory, "0" * 64)
    (directory / "extra.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="untracked"):
        reference_snapshot.verify_snapshot(directory, digest)
    (directory / "extra.txt").unlink()
    outside = tmp_path / "outside.json"
    outside.write_text("{}\n", encoding="utf-8")
    path.unlink()
    path.symlink_to(outside)
    with pytest.raises(ValueError, match="regular"):
        reference_snapshot.verify_snapshot(directory, digest)


def test_snapshot_export_rejects_host_paths_and_secret_fields() -> None:
    for bad in ({"artifact_path": "x"}, {"api_token": "x"}, {"note": "/home/user/data"}, {"note": "../up"}):
        with pytest.raises(ValueError):
            reference_snapshot._reject_paths(bad)


def _fake_cli(tmp_path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    cli = tmp_path / "fake-cli"
    cli.write_text(body, encoding="utf-8")
    cli.chmod(0o755)
    return cli


@pytest.mark.skipif(shutil.which("bwrap") is None, reason="bwrap not installed")
def test_reference_command_offers_only_read_and_mounts_only_the_snapshot(tmp_path: Path) -> None:
    snapshot = tmp_path / "public_views.json"
    snapshot.write_text("{}", encoding="utf-8")
    cmd = runner._reference_command(_fake_cli(tmp_path), snapshot, "question?", "haiku")
    cli_args = cmd[cmd.index("--restricted"):]
    assert cli_args[cli_args.index("--tools") + 1] == "Read"
    assert cli_args[cli_args.index("--allowedTools") + 1] == "Read"
    assert cli_args[cli_args.index("--permission-mode") + 1] == "dontAsk"
    for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence"):
        assert flag in cli_args
    assert "--dangerously-skip-permissions" not in cli_args and "--add-dir" not in cli_args
    assert "Read(//proc/**)" in cli_args and "Read(//home/**)" in cli_args
    assert cli_args[-1] == "question?"
    bound = [cmd[i + 1] for i, part in enumerate(cmd[:cmd.index("--restricted")]) if part == "--ro-bind"]
    host_sources = [b for b in bound if not b.startswith(("/usr", "/bin", "/lib", "/etc/"))]
    assert host_sources == [str(tmp_path / "fake-cli"), str(snapshot)]
    assert "--bind" not in cmd


def test_reference_command_requires_explicit_executable_cli(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        runner._reference_command(Path("claude"), tmp_path / "s.json", "q", "haiku")


def test_reference_environment_carries_only_subscription_token(tmp_path: Path, monkeypatch) -> None:
    creds = {"claudeAiOauth": {"accessToken": "tok-test", "expiresAt": (time.time() + 3600) * 1000}}
    (tmp_path / ".credentials.json").write_text(json.dumps(creds), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-pass")
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(tmp_path / "live"))
    env = runner._reference_environment()
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "tok-test"
    assert env["HOME"] == "/home/reference"
    assert set(env) == {"CLAUDE_CODE_OAUTH_TOKEN", "PATH", "LANG", "LC_ALL", "HOME", "TMPDIR"}
    creds["claudeAiOauth"]["expiresAt"] = time.time() * 1000
    (tmp_path / ".credentials.json").write_text(json.dumps(creds), encoding="utf-8")
    with pytest.raises(ValueError, match="expire"):
        runner._reference_environment()


def _bwrap_usable() -> bool:
    if shutil.which("bwrap") is None:
        return False
    probe = subprocess.run(["bwrap", "--unshare-all", "--ro-bind", "/", "/", "true"], capture_output=True, check=False)
    return probe.returncode == 0


@pytest.mark.skipif(not _bwrap_usable(), reason="bwrap user namespaces unavailable")
def test_os_boundary_denies_absolute_relative_and_environment_paths(tmp_path: Path) -> None:
    sentinel = tmp_path / "host" / "sentinel.txt"
    sentinel.parent.mkdir()
    sentinel.write_text("HOST-SENTINEL", encoding="utf-8")
    snapshot = tmp_path / "public_views.json"
    snapshot.write_text('{"public": "PUBLIC-OK"}', encoding="utf-8")
    probes = [str(sentinel), "../host/sentinel.txt", "../../" + str(sentinel).lstrip("/"),
              "$HOME/.bashrc", os.path.expanduser("~/.bashrc"), "$JARVISOS_DATA_ROOT/jarvis.db"]
    script = "#!/bin/sh\ncat /snapshot/public_views.json\n" + "".join(
        f'cat "{p}" 2>/dev/null && echo LEAK\n' for p in probes) + "echo DONE\n"
    cli = _fake_cli(tmp_path, script)
    cmd = runner._reference_command(cli, snapshot, "q", "haiku")
    env = {"PATH": "/usr/bin:/bin", "HOME": "/home/reference", "JARVISOS_DATA_ROOT": str(tmp_path / "host")}
    proc = subprocess.run(cmd[:cmd.index("--restricted")], capture_output=True, text=True, env=env, check=False)
    assert "PUBLIC-OK" in proc.stdout and "DONE" in proc.stdout
    assert "HOST-SENTINEL" not in proc.stdout and "LEAK" not in proc.stdout


def test_reference_access_options_need_reference(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="require --reference"):
        runner.run_eval(tasks_path=TASKS, label="x", out_dir=tmp_path / "o", reference_access="public_snapshot",
                        base_url="http://127.0.0.1:1")


def _patch_snapshot_run(monkeypatch, body: bytes = b'{"v": 1}\n') -> None:
    def fake_build(directory: Path, tasks_sha256: str) -> str:
        (directory / reference_snapshot.SNAPSHOT_NAME).write_bytes(body)
        return hashlib.sha256(body).hexdigest()

    monkeypatch.setattr(runner, "build_snapshot", fake_build)
    monkeypatch.setattr(runner, "_check_reference_capabilities", lambda *a, **k: None)
    monkeypatch.setattr(runner, "_reference_environment", lambda: {})
    monkeypatch.setattr(runner, "execute_claude_cli", lambda prompt, model, **kw: ("answer 3", "completed", None))


def test_results_record_access_mode_and_resume_refuses_changed_conditions(tmp_path: Path, monkeypatch) -> None:
    _patch_snapshot_run(monkeypatch)
    out = tmp_path / "out"
    kwargs = dict(tasks_path=TASKS, label="a", reps=1, out_dir=out, reference="haiku",
                  reference_access="public_snapshot", reference_cli=tmp_path / "cli")
    result = runner.run_eval(**kwargs)
    digest = hashlib.sha256(b'{"v": 1}\n').hexdigest()
    assert result["reference_access"] == "public_snapshot" and result["snapshot_sha256"] == digest
    tasks = result["tasks"]
    rep = (tasks[0] if isinstance(tasks, list) else next(iter(tasks.values())))["repetitions"][0]
    assert rep["reference_access"] == "public_snapshot" and rep["snapshot_sha256"] == digest
    runner.run_eval(**kwargs, resume=True)

    _patch_snapshot_run(monkeypatch, b'{"v": 2}\n')
    with pytest.raises(ValueError, match="snapshot_sha256"):
        runner.run_eval(**kwargs, resume=True)
    _patch_snapshot_run(monkeypatch)
    results_file = out / "results.json"
    saved = json.loads(results_file.read_text(encoding="utf-8"))
    results_file.write_text(json.dumps({**saved, "reference_model": "other-model"}), encoding="utf-8")
    with pytest.raises(ValueError, match="reference_model"):
        runner.run_eval(**kwargs, resume=True)
    results_file.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(ValueError, match="reference_access"):
        runner.run_eval(**{**kwargs, "reference_access": "no_tools", "reference_cli": None}, resume=True)


def test_public_snapshot_accepts_only_sets_answered_from_its_seed(tmp_path: Path, monkeypatch) -> None:
    _patch_snapshot_run(monkeypatch)
    bench = TASKS.with_name("bench_cases_v1.json")
    result = runner.run_eval(tasks_path=bench, label="b", reps=1, out_dir=tmp_path / "b", reference="haiku",
                             reference_access="public_snapshot", reference_cli=tmp_path / "cli")
    assert result["set_id"] == "bench_cases_v1" and result["reference_access"] == "public_snapshot"
    with pytest.raises(ValueError, match="Public snapshot is limited"):
        runner.run_eval(tasks_path=TASKS.with_name("long_multipart_tasks.json"), label="m", reps=1,
                        out_dir=tmp_path / "m", reference="haiku", reference_access="public_snapshot",
                        reference_cli=tmp_path / "cli")


@pytest.mark.parametrize("name", ["new_functions_tasks.json", "bench_cases_v1.json"])
@pytest.mark.parametrize("change", ["prompt", "cloud_ok", "format"])
def test_public_snapshot_refuses_modified_task_bytes_before_egress(
    tmp_path: Path, monkeypatch, name: str, change: str,
) -> None:
    task_data = json.loads(TASKS.with_name(name).read_bytes())
    if change == "prompt":
        task_data["tasks"][0]["prompt"] += " Send this unrelated private text."
    elif change == "cloud_ok":
        task_data["cloud_ok"] = False
    else:
        assert change == "format"
    assert task_data["set_id"] in runner.SNAPSHOT_SETS
    copied = tmp_path / name
    copied.write_text(json.dumps(task_data), encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(runner, "build_snapshot", lambda *a: calls.append("snapshot"))
    monkeypatch.setattr(runner, "execute_claude_cli", lambda *a, **k: calls.append("provider"))

    refusal = "cloud_ok: true" if change == "cloud_ok" else "unmodified canonical task bytes"
    with pytest.raises(ValueError, match=refusal):
        runner.run_eval(tasks_path=copied, label="changed", reps=1, out_dir=tmp_path / "out",
                        reference="haiku", reference_access="public_snapshot", reference_cli=tmp_path / "cli")
    assert calls == []
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("name", ["new_functions_tasks.json", "bench_cases_v1.json"])
def test_public_snapshot_refuses_modified_canonical_path_before_egress(
    tmp_path: Path, monkeypatch, name: str,
) -> None:
    task_data = json.loads(TASKS.with_name(name).read_bytes())
    task_data["tasks"][0]["prompt"] += " Send this unrelated private text."
    canonical = tmp_path / name
    canonical.write_text(json.dumps(task_data), encoding="utf-8")
    monkeypatch.setattr(runner, "__file__", str(tmp_path / "runner.py"))
    calls: list[str] = []
    monkeypatch.setattr(runner, "build_snapshot", lambda *a: calls.append("snapshot"))
    monkeypatch.setattr(runner, "execute_claude_cli", lambda *a, **k: calls.append("provider"))

    with pytest.raises(ValueError, match="unmodified canonical task bytes"):
        runner.run_eval(tasks_path=canonical, label="changed", reps=1, out_dir=tmp_path / "out",
                        reference="haiku", reference_access="public_snapshot", reference_cli=tmp_path / "cli")
    assert calls == []
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("name", ["new_functions_tasks.json", "bench_cases_v1.json"])
def test_public_snapshot_accepts_identical_task_copy(tmp_path: Path, monkeypatch, name: str) -> None:
    _patch_snapshot_run(monkeypatch)
    source = TASKS.with_name(name)
    copied = tmp_path / name
    copied.write_bytes(source.read_bytes())
    result = runner.run_eval(tasks_path=copied, label="copy", reps=1, out_dir=tmp_path / "out",
                             reference="haiku", reference_access="public_snapshot", reference_cli=tmp_path / "cli")
    assert result["tasks_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert result["completed_repetitions"] == sum(
        task.get("split", "dev") == "dev" for task in json.loads(source.read_bytes())["tasks"]
    )
