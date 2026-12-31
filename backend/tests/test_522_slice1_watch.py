"""Spec 522 Slice 1: non-destructive deadlines, 518 lock reuse, orphan preservation, race-resistant Stop, and timing."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.modules.bluecad.cfd_pipe import (
    case_runs,
    light_execution,
    light_settings,
    run_ownership,
    run_timing,
    snappy_execution,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, MIB, MeshLimitAdmission
from app.modules.bluecad.registry import TOOL_FD, RunLimits, ToolRunResult, run_tool

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "relay_jobs.py"
SPEC = importlib.util.spec_from_file_location("relay_jobs_522", SCRIPT)
assert SPEC and SPEC.loader
relay_jobs = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay_jobs)


def _fake_tool_registry(tmp_path: Path, body: str) -> Path:
    exe = tmp_path / "fake_tool.py"
    exe.write_text(f"#!{sys.executable}\nimport os, sys, time\n{body}\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    registry = tmp_path / "registry.yaml"
    registry.write_text(
        json.dumps(
            {
                "registry_version": "bluecad_tool_registry_v0_1",
                "tools": [
                    {
                        "id": "fake",
                        "kind": "mesher",
                        "integration_mode": "subprocess",
                        "version_pin": "1.0",
                        "license": {"spdx": "MIT", "boundary": "B", "verified_date": "2026-12-09"},
                        "enabled": True,
                        "entrypoint": str(exe),
                        "binary_sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
                        "provenance_url": "https://example.invalid/fake",
                        "capabilities": ["mesh"],
                        "health_check": f"{exe} health",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state not in ("Z", "X")


def _wait_until(predicate, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _reset_case_runs(monkeypatch: pytest.MonkeyPatch, data_root: Path) -> None:
    monkeypatch.setenv("JARVISOS_DATA_ROOT", str(data_root))
    case_runs._active.clear()
    case_runs._keep_last.clear()
    case_runs._held.clear()
    case_runs._reserved.clear()
    case_runs._run_fds.clear()
    case_runs._start_mono.clear()
    case_runs._refused_roots.clear()
    case_runs._recovered_root = None
    run_ownership._owner = None


def test_registry_wall_seconds_and_timeout_never_kill_and_report_elapsed(tmp_path: Path) -> None:
    registry = _fake_tool_registry(tmp_path, "time.sleep(0.35)\nprint('completed')")
    warnings: list[tuple[float, float]] = []
    limits = RunLimits(
        wall_seconds=0.1,
        memory_bytes=2 * GIB,
        disk_bytes=64 * MIB,
        output_bytes=MIB,
        disk_path=tmp_path,
        memory_poll_seconds=0.05,
        disk_poll_seconds=0.05,
    )
    res_limited = run_tool(
        "fake", [], tmp_path, timeout=0.05, registry_path=registry, limits=limits,
        on_wall_warning=lambda t, e: warnings.append((t, e)),
    )
    assert res_limited.returncode == 0
    assert res_limited.code is None
    assert res_limited.timed_out is False
    assert "completed" in res_limited.stdout
    assert len(warnings) == 1 and warnings[0][0] == 0.05 and warnings[0][1] >= 0.05
    assert res_limited.usage is not None and res_limited.usage["elapsed_seconds"] >= 0.3
    assert res_limited.usage["wall_warning_emitted"] is True

    # Unlimited / limits=None paths all report elapsed_seconds and warn without killing
    for use_stdout, use_cancel in ((False, False), (True, False), (False, True)):
        w: list[tuple[float, float]] = []
        cancel = threading.Event() if use_cancel else None
        lines: list[str] = []
        res = run_tool(
            "fake", [], tmp_path, timeout=0.05, registry_path=registry,
            cancel=cancel, on_stdout=lines.append if use_stdout else None,
            on_wall_warning=lambda t, e, w=w: w.append((t, e)),
        )
        assert res.returncode == 0 and res.timed_out is False and res.code is None
        assert res.usage is not None and res.usage["elapsed_seconds"] >= 0.3
        assert len(w) == 1 and w[0][0] == 0.05


def test_registry_none_timeout_and_resource_safety_limits_remain_enforced(tmp_path: Path) -> None:
    registry = _fake_tool_registry(tmp_path, "print('ok')")
    res = run_tool("fake", [], tmp_path, timeout=None, registry_path=registry)
    assert res.returncode == 0 and res.usage is not None and res.usage["elapsed_seconds"] >= 0.0

    # Explicit cancel remains enforced
    slow_reg = _fake_tool_registry(tmp_path, "time.sleep(30)")
    cancel = threading.Event()
    threading.Timer(0.15, cancel.set).start()
    cancelled = run_tool("fake", [], tmp_path, timeout=None, registry_path=slow_reg, cancel=cancel)
    assert cancelled.code == "CANCELLED" and cancelled.returncode == 130

    # output_bytes remains enforced
    loud_reg = _fake_tool_registry(tmp_path, "print('x' * (2 * 1024 * 1024))")
    limits = RunLimits(memory_bytes=2 * GIB, disk_bytes=64 * MIB, output_bytes=1024, disk_path=tmp_path)
    capped = run_tool("fake", [], tmp_path, timeout=None, registry_path=loud_reg, limits=limits)
    assert capped.code == "LIMIT" and capped.limit is not None and capped.limit["name"] == "output_bytes"


def test_relay_jobs_warn_only_no_kill_and_timing_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(relay_jobs, "allowed_roots", lambda: (tmp_path,))
    monkeypatch.setattr(relay_jobs, "ledger", lambda *a, **k: None)

    job = relay_jobs.start(
        [sys.executable, "-c", "import time; time.sleep(0.4); print('finished-ok')"],
        label="no-kill",
        authority="spec 522",
        cwd=work,
        warn_after_s=0.1,
        cores=1,
        gpus=0,
        job_type="compute",
        root=root,
        spawn=lambda cmd: None,
        wait=0,
    )
    assert job["deadline"] is None and job["warn_after_s"] == 0.1
    assert relay_jobs.run_wrapper(job["id"], root=root, poll=0.05) == 0
    done = relay_jobs.load(job["id"], root)
    assert done is not None and done["status"] == "succeeded"
    assert done.get("wall_warning_emitted") is True
    assert "no clock-triggered stop" in Path(done["log"]).read_text(encoding="utf-8")

    timing = relay_jobs.read_timing(job["id"], root)
    assert timing["timing_source"] == "monotonic_sidecar"
    assert timing["clock_basis"] == "CLOCK_MONOTONIC"
    assert timing["active_elapsed_s"] is not None and timing["active_elapsed_s"] >= 0.35
    assert timing["paused_elapsed_s"] == 0.0
    assert timing["ended_at"] is not None

    # _is_stale_unknown never presumes an unknown job dead on expired legacy deadline
    stale = {**done, "status": "unknown", "deadline": "2020-01-01T00:00:00Z"}
    assert relay_jobs._is_stale_unknown(stale, "unknown", relay_jobs.now_utc()) is False

    # Missing timing sidecar renders legacy_wall_clock_estimate with active_elapsed_s=None
    legacy_id = "j-20260101T000000Z-aaaaaa"
    relay_jobs.write_json_atomic(
        relay_jobs.job_path(legacy_id, root),
        {"schema": relay_jobs.SCHEMA, "id": legacy_id, "status": "succeeded", "created_at": "2026-01-01T00:00:00Z"},
    )
    legacy_timing = relay_jobs.read_timing(legacy_id, root)
    assert legacy_timing["timing_source"] == "legacy_wall_clock_estimate"
    assert legacy_timing["active_elapsed_s"] is None


def test_relay_jobs_settle_dead_wrapper_preserves_survivor_as_orphaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(relay_jobs, "allowed_roots", lambda: (tmp_path,))
    monkeypatch.setattr(relay_jobs, "ledger", lambda *a, **k: None)

    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
    )
    try:
        job_id = "j-20261231T080000Z-bbbbbb"
        log = relay_jobs.jobs_dir(root) / f"{job_id}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.touch()
        relay_jobs.write_json_atomic(
            relay_jobs.job_path(job_id, root),
            {
                "schema": relay_jobs.SCHEMA,
                "id": job_id,
                "label": "survivor",
                "status": "running",
                "cwd": str(work),
                "log": str(log),
                "child": relay_jobs.process_identity(child.pid),
            },
        )
        relay_jobs.write_timing(
            job_id,
            {
                "active_elapsed_s": 12.5,
                "paused_elapsed_s": 0.0,
                "unobserved_gap_s": 0.0,
                "started_at": "2026-12-31T07:59:00Z",
                "last_observed_at": "2026-12-31T07:59:12Z",
                "ended_at": None,
            },
            root,
        )
        relay_jobs._settle_dead_wrapper(job_id, root)
        updated = relay_jobs.load(job_id, root)
        assert updated is not None and updated["status"] == "orphaned"
        assert _alive(child.pid), "settle_dead_wrapper must never SIGKILL a surviving child"
        timing = relay_jobs.read_timing(job_id, root)
        assert timing["active_elapsed_s"] == 12.5
        assert timing["unobserved_gap_s"] > 0.0
        assert timing["ended_at"] is None
    finally:
        child.kill()
        child.wait()


def test_case_runs_orphan_preserved_slot_held_and_race_resistant_stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    _reset_case_runs(monkeypatch, data_root)
    ws, comp, run_id = "ws1", "comp1", "a" * 32
    run_dir = case_runs._component_dir(ws, comp) / run_id
    run_dir.mkdir(parents=True)
    case_runs._write(
        run_dir / "run.json",
        {"run_id": run_id, "component_id": comp, "state": "running", "queued_at": "2026-12-31T08:00:00Z"},
    )
    run_timing.write_timing(
        run_dir,
        run_id,
        {
            "active_elapsed_s": 42.0,
            "paused_elapsed_s": 0.0,
            "unobserved_gap_s": 0.0,
            "started_at": "2026-12-31T07:59:00Z",
            "last_observed_at": "2026-12-31T07:59:42Z",
            "ended_at": None,
        },
    )

    # Launch a setsid child holding inherited run.lock via TOOL_FD pass_fds (same mechanism as registry.py)
    fd = run_ownership.lock_run(run_dir)
    assert fd is not None
    token = TOOL_FD.set(fd)
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
        pass_fds=(fd,),
    )
    TOOL_FD.reset(token)
    os.close(fd)  # parent closes without LOCK_UN; child still holds FLOCK!
    try:
        assert run_ownership.lock_state(run_dir) == "held"
        assert child.pid in run_ownership.holders(run_dir)

        # Recover must preserve survivor as orphaned, never kill it, and hold slot!
        assert case_runs.recover_interrupted() == 1
        assert _alive(child.pid)
        rec = case_runs._read(run_dir)
        assert rec["state"] == "orphaned"
        assert rec["ownership_status"] == "orphaned"
        assert rec["liveness_certainty"] == "live_lock_held"
        assert str(run_dir) in case_runs._held

        # Timing frozen with unobserved_gap_s accumulated
        timing = case_runs.read_run_timing(ws, comp, run_id)
        assert timing["active_elapsed_s"] == 42.0
        assert timing["unobserved_gap_s"] > 0.0
        assert timing["ended_at"] is None

        # Second start refused (blocks component & global capacity)
        with pytest.raises(case_runs.CaseRunError) as exc:
            case_runs._admit_start(ws, comp)
        assert exc.value.code == "cfd_run_active"

        # _close_run must NEVER kill survivor
        assert case_runs._close_run(run_dir, run_id) is False
        assert _alive(child.pid)

        # Explicit user Stop via verified owner succeeds with race-resistant pidfd identity
        stop_res = case_runs.request_stop(ws, comp, run_id)
        assert stop_res["stop"] == "stopped"
        assert stop_res["stop_verification"]["stopped"] is True
        assert child.pid in stop_res["stop_verification"]["signalled_pids"]
        assert _wait_until(lambda: not _alive(child.pid))
        assert run_ownership.lock_state(run_dir) == "free"
        assert str(run_dir) not in case_runs._held
    finally:
        if _alive(child.pid):
            child.kill()
        child.wait()


def test_case_runs_legacy_missing_unreadable_unsupported_stay_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    _reset_case_runs(monkeypatch, data_root)
    ws, comp = "ws1", "comp1"

    # 1. Missing run.lock -> legacy_unverified, never silently interrupted, admission held
    missing_id = "1" * 32
    missing_dir = case_runs._component_dir(ws, comp) / missing_id
    missing_dir.mkdir(parents=True)
    case_runs._write(missing_dir / "run.json", {"run_id": missing_id, "state": "running", "queued_at": "2026-12-31T08:00:00Z"})
    case_runs.recover_interrupted()
    rec = case_runs._read(missing_dir)
    assert rec["state"] == "orphaned"
    assert rec["ownership_status"] == "legacy_unverified"
    assert rec["liveness_certainty"] == "uncertain"
    assert rec["lock_state"] == "missing"
    assert str(missing_dir) in case_runs._held

    # Stop refuses uncertain target without signalling
    stop_res = case_runs.request_stop(ws, comp, missing_id)
    assert stop_res["stop"] == "refused" and stop_res["reason"] == "run_lock_missing"
    assert str(missing_dir) in case_runs._held

    # Admission stays held until explicit operator verification/resolution
    with pytest.raises(case_runs.CaseRunError) as exc:
        case_runs._admit_start(ws, comp)
    assert exc.value.code == "cfd_run_active"

    # Legacy timing without sidecar never fabricates active_elapsed_s
    t = case_runs.read_run_timing(ws, comp, missing_id)
    assert t["timing_source"] == "legacy_wall_clock_estimate" and t["active_elapsed_s"] is None

    # Explicit operator resolution clears slot without signalling
    resolved = case_runs.resolve_legacy_run(ws, comp, missing_id, verified_not_running=True, operator_note="ps checked")
    assert resolved["state"] == "interrupted"
    assert resolved["ownership_status"] == "operator_resolved"
    assert str(missing_dir) not in case_runs._held

    # 2. Demonstrably free run.lock -> transitions to interrupted
    free_id = "2" * 32
    free_dir = case_runs._component_dir(ws, comp) / free_id
    free_dir.mkdir(parents=True)
    (free_dir / run_ownership.RUN_LOCK).touch()
    case_runs._write(free_dir / "run.json", {"run_id": free_id, "state": "running", "queued_at": "2026-12-31T08:00:00Z"})
    case_runs.recover_interrupted()
    assert case_runs._read(free_dir)["state"] == "interrupted"

    # 3. Unreadable run.lock (broken symlink) -> legacy_unverified
    bad_id = "3" * 32
    bad_dir = case_runs._component_dir(ws, comp) / bad_id
    bad_dir.mkdir(parents=True)
    (bad_dir / run_ownership.RUN_LOCK).symlink_to(bad_dir / "nonexistent")
    case_runs._write(bad_dir / "run.json", {"run_id": bad_id, "state": "running", "queued_at": "2026-12-31T08:00:00Z"})
    assert run_ownership.lock_state(bad_dir) == "unreadable"
    assert run_ownership.stop_verified(bad_dir)["status"] == "refused"


def test_stop_verified_refuses_open_without_flock_and_foreign_cgroup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    lock_file = run_dir / run_ownership.RUN_LOCK
    lock_file.touch()

    # Process holding file OPEN without FLOCK is not recognized as a holder
    opener = subprocess.Popen(
        [sys.executable, "-c", f"f=open({str(lock_file)!r}, 'r+'); import time; time.sleep(60)"],
        start_new_session=True,
    )
    try:
        time.sleep(0.15)
        assert opener.pid not in run_ownership.holders(run_dir)
        assert _alive(opener.pid)
    finally:
        opener.kill()
        opener.wait()

    # Foreign member in delegated cgroup v2 refuses cleanly without killing
    fake_cg = tmp_path / "cg"
    fake_cg.mkdir()
    (fake_cg / "cgroup.procs").write_text(f"{os.getpid()}\n", encoding="ascii")
    (fake_cg / "cgroup.kill").write_text("0", encoding="ascii")
    fd = run_ownership.lock_run(run_dir)
    assert fd is not None
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True, pass_fds=(fd,))
    os.close(fd)
    try:
        res = run_ownership.stop_verified(run_dir, cgroup_path=fake_cg)
        assert res["stopped"] is False and res["status"] == "refused"
        assert res["reason"] == "cgroup_foreign_member"
        assert _alive(child.pid)
        assert (fake_cg / "cgroup.kill").read_text(encoding="ascii") == "0"
    finally:
        child.kill()
        child.wait()


def test_stop_verified_refuses_identity_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    fd = run_ownership.lock_run(run_dir)
    assert fd is not None
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True, pass_fds=(fd,))
    os.close(fd)
    try:
        calls = {"n": 0}
        real_ident = run_ownership._proc_identity

        def changing_ident(pid: int, proc_root: Path = Path("/proc")):
            calls["n"] += 1
            ident = real_ident(pid, proc_root)
            if calls["n"] >= 2 and ident is not None:
                return (ident[0] + 999, ident[1], ident[2])
            return ident

        monkeypatch.setattr(run_ownership, "_proc_identity", changing_ident)
        res = run_ownership.stop_verified(run_dir)
        assert res["stopped"] is False and res["status"] == "refused"
        assert res["reason"] == "identity_unverified"
        assert _alive(child.pid)
    finally:
        child.kill()
        child.wait()


def test_non_owner_stop_refused_and_unsupported_platform_stays_uncertain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_root = tmp_path / "data"
    _reset_case_runs(monkeypatch, data_root)
    ws, comp, run_id = "ws1", "comp1", "c" * 32
    run_dir = case_runs._component_dir(ws, comp) / run_id
    run_dir.mkdir(parents=True)
    (run_dir / run_ownership.RUN_LOCK).touch()
    case_runs._write(run_dir / "run.json", {"run_id": run_id, "state": "running", "queued_at": "2026-12-31T08:00:00Z"})

    # Simulate another backend holding cfd-runs.lock
    with monkeypatch.context() as mp:
        mp.setattr(run_ownership, "acquire_owner", lambda root: False)
        with pytest.raises(case_runs.CaseRunError) as exc:
            case_runs.request_stop(ws, comp, run_id)
        assert exc.value.code == "cfd_runs_owned_elsewhere"

    # Simulate unsupported platform -> lock_state="unsupported" -> legacy_unverified, never interrupted
    _reset_case_runs(monkeypatch, data_root)
    monkeypatch.setattr(run_ownership, "SUPPORTED", False)
    assert run_ownership.lock_state(run_dir) == "unsupported"
    case_runs.recover_interrupted()
    rec = case_runs._read(run_dir)
    assert rec["state"] == "orphaned"
    assert rec["ownership_status"] == "legacy_unverified"
    assert rec["liveness_certainty"] == "uncertain"
    assert rec["lock_state"] == "unsupported"


def test_cfd_callers_warn_instead_of_killing_between_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # light_execution._Runner.trace must warn and continue when elapsed >= wall_seconds
    limits = MeshLimitAdmission(
        values={"cell_limit": 1000, "wall_seconds": 0.05, "memory_bytes": GIB, "disk_bytes": 64 * MIB, "output_bytes": MIB},
        sources={k: "default" for k in ("cell_limit", "wall_seconds", "memory_bytes", "disk_bytes", "output_bytes")},
        ceilings={},
        warnings=(),
    )
    logs: list[tuple[str, str]] = []
    monkeypatch.setattr(light_execution, "resolve_tool", lambda tool_id, reg: {"version_pin": "v2412"})
    monkeypatch.setattr(
        light_execution,
        "run_tool",
        lambda *a, **k: ToolRunResult(0, "    Tracks:0\n", ""),
    )
    runner = light_execution._Runner(limits, None, None, lambda tool, line: logs.append((tool, line)))
    runner.started = time.monotonic() - 10.0  # long past wall_seconds=0.05
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    raw = runner.trace(case_dir, "0")
    assert raw is not None
    assert any("no clock-triggered stop" in line for _, line in logs)

    # Confirm wall_seconds field stays readable in generic_flow_settings for legacy digests
    from app.modules.bluecad.cfd_pipe.generic_flow_settings import SETTING_FIELDS

    assert "wall_seconds" in SETTING_FIELDS
    assert SETTING_FIELDS["wall_seconds"].domain is not None
    assert snappy_execution is not None and light_settings is not None


def test_repostprocess_post_close_does_not_kill_orphan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_postprocess_settings

    data_root = tmp_path / "data"
    _reset_case_runs(monkeypatch, data_root)
    ws, comp, run_id = "ws1", "comp1", "d" * 32
    run_dir = case_runs._component_dir(ws, comp) / run_id
    (run_dir / "case").mkdir(parents=True)
    case_runs._write(
        run_dir / "run.json",
        {
            "run_id": run_id,
            "kind": "generic_flow",
            "state": "finished",
            "solver_mode": "simpleFoam",
            "patches": {"inlet": "inlet", "outlet": "outlet", "wall": "wall"},
            "settings": {"values": {}, "sources": {}},
            "setup_digest": "sha256:0",
            "final_time": "10",
        },
    )
    orphan_holder: dict[str, subprocess.Popen[bytes]] = {}

    def fake_repostprocess(*args, **kwargs):
        fd = TOOL_FD.get()
        assert fd is not None
        orphan_holder["proc"] = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            start_new_session=True,
            pass_fds=(fd,),
        )
        return {"status": "finished", "postprocess_settings": {}, "postprocess_setup_digest": "sha256:1"}

    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", fake_repostprocess)
    post = admit_generic_flow_postprocess_settings({}, {})
    try:
        with pytest.raises(case_runs.CaseRunError) as exc:
            case_runs.repostprocess_generic_flow_run(ws, comp, run_id, post)
        assert exc.value.code == "cfd_postprocess_failed"
        child = orphan_holder["proc"]
        assert _alive(child.pid), "repostprocess post-close must never kill an orphaned tool"
        rec = case_runs._read(run_dir)
        assert rec["state"] == "finished", "finished solve state must be preserved"
        assert rec["ownership_status"] == "orphaned"
        assert rec["postprocess_export_valid"] is False
        assert str(run_dir) in case_runs._held
    finally:
        if "proc" in orphan_holder:
            orphan_holder["proc"].kill()
            orphan_holder["proc"].wait()
