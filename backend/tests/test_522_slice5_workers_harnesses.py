"""Offline regression checks for calculation watch Slice 5."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

from app.modules.bluecad import registry
from app.modules.bluecad.freecad_fem import execution

ROOT = Path(__file__).resolve().parents[2]


def source(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ("agy", "copilot", "local", "opencode"))
def test_worker_timeout_is_warning_without_clock_kill(name: str) -> None:
    code = source(f"scripts/{name}_worker.py")
    tree = ast.parse(code)
    assert "--timeout" in code
    assert "elapsed_s" in code and "warning" in code
    assert "SIGKILL" not in code
    signals = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
               and isinstance(node.func, ast.Attribute) and node.func.attr in {"killpg", "terminate", "kill"}]
    handlers = [node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler)
                and isinstance(node.type, ast.Name) and node.type.id == "KeyboardInterrupt"]
    assert len(signals) == (0 if name == "local" else 2)
    assert all(any(call in ast.walk(handler) for handler in handlers) for call in signals)
    if signals:
        assert "signal.SIGINT" in code
    if name in {"agy", "copilot", "opencode"}:
        assert "proc.communicate()" in code
        assert "except subprocess.TimeoutExpired:" in code
    if name == "agy":
        assert "--print-timeout" not in code
        assert "QUOTA_TIMEOUT" in code
    if name == "copilot":
        assert "QUOTA_TIMEOUT" in code
    if name == "local":
        assert "timeout=timeout" in code  # short health observations remain
        assert "operator_paused" in code


def test_registry_usage_survives_without_limits_and_warns_without_stopping(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(registry, "resolve_tool", lambda *_: {
        "integration_mode": "subprocess", "entrypoint": sys.executable,
    })
    # The tool sleeps past the warning threshold, then exits normally with its output intact.
    warnings: list[tuple[float, float]] = []
    run = registry.run_tool("fake", ["-c", "import time; time.sleep(.08); print('done')"], tmp_path,
                            .01, on_wall_warning=lambda threshold, elapsed: warnings.append((threshold, elapsed)))
    assert run.returncode == 0 and run.stdout.strip() == "done" and not run.timed_out
    assert run.usage is not None and run.usage["elapsed_seconds"] >= .01
    assert warnings and warnings[0][0] == .01
    assert run.usage["wall_warning_emitted"] is True


@pytest.mark.parametrize("wall_seconds", (.01, None))
def test_registry_resource_limits_keep_usage_and_warning(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wall_seconds: float | None) -> None:
    monkeypatch.setattr(registry, "resolve_tool", lambda *_: {
        "integration_mode": "subprocess", "entrypoint": sys.executable,
    })
    limits = registry.RunLimits(memory_bytes=1024**3, disk_bytes=1024**2,
                                output_bytes=1024**2, disk_path=tmp_path, wall_seconds=wall_seconds)
    run = registry.run_tool("fake", ["-c", "import time; time.sleep(.08); print('done')"], tmp_path,
                            limits=limits)
    assert run.returncode == 0 and run.usage is not None
    assert run.usage["elapsed_seconds"] >= .01
    assert run.usage["wall_warning_emitted"] is (wall_seconds is not None)
    assert {"peak_memory_bytes", "peak_disk_bytes", "output_bytes"} <= run.usage.keys()


def test_fem_limits_keep_memory_disk_output_and_usage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(execution, "read_host", lambda *_: object())
    monkeypatch.setattr(execution, "host_ceilings", lambda *_: {
        "memory_bytes": 1024**3, "disk_bytes": 1024**3,
    })
    limits = execution.make_limits(tmp_path, 1)
    assert limits.wall_seconds == 1
    assert limits.memory_bytes == limits.disk_bytes == 1024**3
    assert limits.output_bytes == execution.OUTPUT_BYTES
    assert 'result["_usage"] = done.usage' in source("backend/app/modules/bluecad/freecad_fem/execution.py")
    assert 'record["usage"] = result.pop("_usage", None)' in source("backend/app/modules/bluecad/freecad_fem/service.py")


@pytest.mark.parametrize("name", ("fem_adapter", "mesh_adapter", "cfd_adapter"))
def test_adapters_preserve_usage_without_deadline_stop(name: str) -> None:
    code = source(f"backend/app/modules/bluecad/{name}.py")
    assert "usage" in code and "elapsed_seconds" in code
    assert "time.monotonic()" in code
    assert "deadline_exceeded" not in code


@pytest.mark.parametrize("name", ("euler_deen_validation", "generic_cfd_single_pipe_validation"))
def test_harness_polls_report_monotonic_elapsed_without_deadline(name: str) -> None:
    code = source(f"e2e/{name}.py")
    assert "time.monotonic()" in code and "elapsed_s=" in code
    assert "deadline = time.time()" not in code
    assert "timed out" not in code
