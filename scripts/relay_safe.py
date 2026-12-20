#!/usr/bin/env python3
"""Run Relay 0.7.7 with the issue-847 output-parser repair, without editing its installation.

Install the pinned upstream package in a separate virtual environment, then invoke
that environment's Python with this script. All CLI arguments pass through unchanged.
`run --model` is per run and never persisted in this wrapper (`permissions.toml` is
never written by `run`), so the permissions digest pin is unaffected; no credentials,
permissions, launch templates, journals or provider policy change.

While it runs, a coordinator invocation also holds a shared coordinator lease on its repository (spec 201).
Each jarvis-sandbox instance has its own PID namespace, so the mission owner cannot see a REPL in another
instance's process table; it sees this flock instead.
"""
from __future__ import annotations

import dataclasses
import fcntl
import hashlib
import importlib.metadata
import os
import sys
from pathlib import Path
from typing import IO, Any

UPSTREAM_VERSION = "0.7.7"
SESSION_SOURCE_SHA256 = "f104a09fbdd2c1faeeab2cfe1d6fa977f5133d34c3bbbcd989807986e804e493"
SOURCE_SHA256 = "75ed02a50e3815faba2c35def52f92a451a830323a95f1fe9c3d691fc8322601"
RUN_SOURCE_SHA256 = "680d450bc941d0a38f4e6272c0186a0d534137fbeda43fcf2751e857f0a22fad"

RUN_MODEL_OVERRIDES: dict[str, str] = {}


def patched_source(source: bytes) -> str:
    """Fail closed on unfamiliar source; repair both quadratic searches in this detector."""
    if hashlib.sha256(source).hexdigest() != SOURCE_SHA256:
        raise RuntimeError("Relay run_errors.py differs from audited 0.7.7; repair refused")
    text = source.decode("utf-8")
    changes = (
        # Without a token boundary, a failing search retries every suffix of a
        # large token (notably successful tool output containing base64 images).
        ('(?:the\\s+)?', '(?<![^\'"\\s])(?:the\\s+)?'),
        # Repeated sandbox words with no denied suffix have the same retry
        # problem. Keep the fixed phrases in regex; test ordering per line.
        ('|sandbox.*denied', ''),
        ('if _PERMISSION.search(combined):', (
         'if _PERMISSION.search(combined) or any(\n'
         '        (sandbox := re.search("sandbox", line, re.IGNORECASE)) is not None\n'
         '        and re.search("denied", line[sandbox.end():], re.IGNORECASE) is not None\n'
         '        for line in combined.split("\\n")\n'
         '    ):')),
    )
    for old, new in changes:
        if text.count(old) != 1:
            raise RuntimeError("Relay patch precondition failed; repair refused")
        text = text.replace(old, new, 1)
    return text


def patched_session_source(source: bytes) -> str:
    """Keep ownership until the collector publishes output, including after child exit."""
    if hashlib.sha256(source).hexdigest() != SESSION_SOURCE_SHA256:
        raise RuntimeError("Relay agent_session.py differs from audited 0.7.7; repair refused")
    text = source.decode("utf-8")
    old = "return self._proc is not None and self._proc.poll() is None"
    if text.count(old) != 1:
        raise RuntimeError("Relay session patch precondition failed; repair refused")
    return text.replace(old, "return self._proc is not None", 1)


def _apply_run_model_patch() -> None:
    """Keep `run --model` in memory per run so `run` never writes `.agent-relay/permissions.toml`."""
    from agent_relay.commands import run as run_cmd

    run_path = Path(run_cmd.__file__)
    if hashlib.sha256(run_path.read_bytes()).hexdigest() != RUN_SOURCE_SHA256:
        raise RuntimeError("Relay commands/run.py differs from audited 0.7.7; repair refused")

    from agent_relay.repl.permissions import PermissionPolicy

    if not getattr(PermissionPolicy.load, "_relay_safe_wrapped", False):
        orig_load = PermissionPolicy.__dict__["load"].__func__

        def _load_with_overrides(cls: type, repo_root: Path, *, path: Path | None = None) -> Any:
            policy = orig_load(cls, repo_root, path=path)
            for agent, model in RUN_MODEL_OVERRIDES.items():
                policy = policy.set_backend_config(
                    agent,
                    dataclasses.replace(policy.backend_config(agent), model=model),
                )
            return policy

        _load_with_overrides._relay_safe_wrapped = True  # type: ignore[attr-defined]
        PermissionPolicy.load = classmethod(_load_with_overrides)  # type: ignore[method-assign]

    class _RunPolicyShim:
        def __init__(self, policy: Any) -> None:
            self._policy = policy
            self._pending: dict[str, str | None] = {}

        def backend_config(self, agent: str) -> Any:
            return self._policy.backend_config(agent)

        def set_backend_config(self, agent: str, backend: Any) -> _RunPolicyShim:
            self._pending[agent] = getattr(backend, "model", None)
            return self

        def save(self) -> Path:
            for agent, model in self._pending.items():
                if model is not None:
                    RUN_MODEL_OVERRIDES[agent] = model
            return self._policy.path

    class _RunPermissionPolicyShim:
        @classmethod
        def load(cls, repo_root: Path, *, path: Path | None = None) -> _RunPolicyShim:
            return _RunPolicyShim(PermissionPolicy.load(repo_root, path=path))

    run_cmd.PermissionPolicy = _RunPermissionPolicyShim  # type: ignore[assignment]


def apply_repair() -> None:
    if importlib.metadata.version("agent-relay-tool") != UPSTREAM_VERSION:
        raise RuntimeError("relay_safe requires the audited agent-relay-tool==0.7.7")
    from agent_relay import run_errors

    path = Path(run_errors.__file__)
    repaired = patched_source(path.read_bytes())
    # Execute the audited module with only the three substitutions above, before
    # CLI/session consumers import its functions. Upstream files remain untouched.
    exec(compile(repaired, str(path), "exec"), run_errors.__dict__)  # noqa: S102 — SHA-pinned upstream source
    from agent_relay.repl import agent_session

    session_path = Path(agent_session.__file__)
    repaired_session = patched_session_source(session_path.read_bytes())
    # Do this before CLI consumers import the session classes. A completed
    # subprocess can still have a collector parsing and publishing its output.
    exec(compile(repaired_session, str(session_path), "exec"), agent_session.__dict__)  # noqa: S102 — SHA-pinned upstream source
    _apply_run_model_patch()


COORDINATOR_LEASE = Path(".agent-relay/locks/coordinator.lease")


def hold_coordinator_lease(argv: list[str], cwd: Path, env: dict[str, str]) -> IO[str] | None:
    """Hold a shared flock for this process's lifetime, unless this is a daemon or hook, or a run launched by
    the mission owner itself (its profile marker). The kernel releases it when the process dies."""
    if env.get("JARVISOS_MISSION_PROFILE") == "1" or any(a in ("daemon", "hook") for a in argv[1:3]):
        return None
    root = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), None)
    if root is None:
        return None
    path = root / COORDINATOR_LEASE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("a")
        fcntl.flock(handle, fcntl.LOCK_SH)
    except OSError as exc:
        print(f"relay: coordinator lease unavailable ({exc}); the mission owner cannot see this session",
              file=sys.stderr)
        return None
    return handle


def main() -> int:
    apply_repair()
    lease = hold_coordinator_lease(sys.argv, Path.cwd(), dict(os.environ))  # noqa: F841 - held until exit
    from agent_relay.cli import main as relay_main

    return relay_main()


if __name__ == "__main__":
    raise SystemExit(main())
