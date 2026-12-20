"""Offline proof that `relay_safe.py run --model` never writes `.agent-relay/permissions.toml`."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RELAY_SAFE = ROOT / "scripts" / "relay_safe.py"

PERMISSIONS_TOML = """[codex.allow]
patterns = []

[codex.deny]
patterns = []

[codex.backend]
approval_policy = "never"
sandbox_mode = "workspace-write"
model = "pinned-default-model"
"""


def _setup_readonly_repo(tmp_path: Path) -> tuple[Path, Path, Path, Path, dict[str, str]]:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".config" / "relay").mkdir(parents=True)

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=10)
    subprocess.run(
        [
            "git", "-C", str(repo),
            "-c", "user.name=Offline Test",
            "-c", "user.email=offline@example.invalid",
            "commit", "--allow-empty", "-qm", "init",
        ],
        check=True,
        timeout=10,
    )

    relay_dir = repo / ".agent-relay"
    (relay_dir / "sessions").mkdir(parents=True)
    (relay_dir / "locks").mkdir(parents=True)
    (relay_dir / "VERSION").write_text("2\n", encoding="utf-8")

    perm_path = relay_dir / "permissions.toml"
    perm_path.write_text(PERMISSIONS_TOML, encoding="utf-8")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    argv_log = tmp_path / "codex_argv.json"
    fake_codex = fake_bin / "codex"
    fake_codex.write_text(
        f"""#!{sys.executable}
import json, pathlib, sys
pathlib.Path({str(argv_log)!r}).write_text(json.dumps(sys.argv), encoding="utf-8")
print(json.dumps({{"type": "item.completed", "item": {{"type": "agent_message", "text": "FAKE_CODEX_OK"}}}}), flush=True)
print(json.dumps({{"type": "turn.completed"}}), flush=True)
""",
        encoding="utf-8",
    )
    fake_codex.chmod(0o755)

    perm_path.chmod(0o444)
    relay_dir.chmod(0o555)

    env = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "PATH": f"{fake_bin}:/usr/bin:/bin",
        "TERM": "xterm-256color",
        "LANG": "C.UTF-8",
    }
    return repo, relay_dir, perm_path, argv_log, env


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses 0444/0555 permissions")
def test_run_with_model_does_not_write_readonly_permissions(tmp_path: Path) -> None:
    repo, relay_dir, perm_path, argv_log, env = _setup_readonly_repo(tmp_path)
    original_bytes = perm_path.read_bytes()
    original_sha = hashlib.sha256(original_bytes).hexdigest()

    try:
        proc = subprocess.run(
            [
                sys.executable, str(RELAY_SAFE),
                "--json", "run", "codex", "-t", "x", "-n", "1", "-y",
                "--repo", str(repo), "--model", "test-model-x",
            ],
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        stderr_lower = proc.stderr.lower()
        assert "permissionerror" not in stderr_lower
        assert "ebusy" not in stderr_lower
        assert "permissions.toml" not in stderr_lower

        assert perm_path.read_bytes() == original_bytes
        assert hashlib.sha256(perm_path.read_bytes()).hexdigest() == original_sha
        assert not (relay_dir / "permissions.toml.tmp").exists()

        assert argv_log.exists(), f"codex was not spawned: stdout={proc.stdout!r} stderr={proc.stderr!r}"
        argv = json.loads(argv_log.read_text(encoding="utf-8"))
        assert "test-model-x" in argv, f"model did not reach codex argv: {argv!r}"
    finally:
        relay_dir.chmod(0o755)
        perm_path.chmod(0o644)


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses 0444/0555 permissions")
def test_run_without_model_leaves_readonly_permissions_unchanged(tmp_path: Path) -> None:
    repo, relay_dir, perm_path, argv_log, env = _setup_readonly_repo(tmp_path)
    original_bytes = perm_path.read_bytes()
    original_sha = hashlib.sha256(original_bytes).hexdigest()

    try:
        proc = subprocess.run(
            [
                sys.executable, str(RELAY_SAFE),
                "--json", "run", "codex", "-t", "x", "-n", "1", "-y",
                "--repo", str(repo),
            ],
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert perm_path.read_bytes() == original_bytes
        assert hashlib.sha256(perm_path.read_bytes()).hexdigest() == original_sha
        assert not (relay_dir / "permissions.toml.tmp").exists()
        assert argv_log.exists()
        argv = json.loads(argv_log.read_text(encoding="utf-8"))
        assert "pinned-default-model" in argv
    finally:
        relay_dir.chmod(0o755)
        perm_path.chmod(0o644)
