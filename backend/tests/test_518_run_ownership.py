"""Spec 518: one owner of a data root's CFD runs, the inherited run lock, and recovery, with real processes."""

from __future__ import annotations

import hashlib
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.core.paths import build_paths
from app.modules.bluecad.cfd_pipe import case_runs, run_ownership
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    admit_generic_flow_postprocess_settings,
    admit_generic_flow_settings,
)
from tests.cfd_backend_518 import (
    alive,
    fake_mesh,
    kill,
    run_forking_tool,
    spawn,
    start,
    wait_for,
)

pytestmark = pytest.mark.skipif(not run_ownership.SUPPORTED, reason="needs flock and /proc")


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path):
    case_runs._held.clear()
    yield
    case_runs._held.clear()
    pid_file = tmp_path / "child.pid"
    if pid_file.is_file() and alive(int(pid_file.read_text())):
        os.kill(int(pid_file.read_text()), signal.SIGKILL)


def _state(run_id: str, component_id: str = "part-a") -> dict:
    return case_runs.read_mesh_run("ws-518", component_id, run_id)


def _finished(run_id: str, component_id: str = "part-a") -> dict:
    return wait_for(lambda: (record := _state(run_id, component_id))["state"] not in case_runs.ACTIVE_STATES and record)


def _record(run_id: str, **fields) -> Path:
    path = case_runs._component_dir("ws-518", "part-a") / run_id
    path.mkdir(parents=True)
    case_runs._write(path / "run.json", {"run_id": run_id, "component_id": "part-a", "kind": "mesh",
                                         "state": "running", "queued_at": "2026-12-28T00:00:00Z", **fields})
    return path


def _holder(path: Path) -> subprocess.Popen:
    """A process that inherited the run lock and is all that still holds it."""
    fd = run_ownership.lock_run(path)
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], pass_fds=(fd,))
    os.close(fd)
    return process


def _files() -> dict[str, tuple[int, str]]:
    root = build_paths().workspaces_dir
    return {str(path.relative_to(root)): (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
            for path in root.glob("*/design_cfd_runs/**/*") if path.is_file()}


def test_a_second_backend_reads_writes_nothing_and_recovers_once_the_first_is_killed(monkeypatch, tmp_path) -> None:
    other, info = spawn("tool", tmp_path)
    run_id, child = info["run_id"], info["child"]
    try:
        fake_mesh(monkeypatch.setattr, lambda *_a: None)
        done = _record("d" * 32, kind="generic_flow", state="finished")
        before = _files()
        assert _state(run_id)["state"] == "running"
        assert case_runs.list_mesh_runs("ws-518", "part-a")[0]["run_id"] == run_id
        assert case_runs.read_events("ws-518", "part-a", run_id)["state"] == "running"
        assert case_runs.recover_interrupted() == 0
        assert "Another Jarvis is running the calculations" in case_runs.owned_elsewhere()
        for refused in (
            lambda: start("part-b"),
            lambda: case_runs.request_stop("ws-518", "part-a", run_id),
            lambda: case_runs.repostprocess_generic_flow_run(
                "ws-518", "part-a", done.name, admit_generic_flow_postprocess_settings(None, None)),
        ):
            with pytest.raises(case_runs.CaseRunError) as error:
                refused()
            assert error.value.code == "cfd_runs_owned_elsewhere"
        assert _files() == before and alive(child)
    finally:
        kill(other)

    # The tool's setsid child outlived its backend and still holds the run lock, not the owner lock.
    assert alive(child) and run_ownership.is_held(case_runs._run_dir("ws-518", "part-a", run_id))
    assert _state(run_id)["state"] == "running"  # a read does not take the ownership it was refused
    new = start("part-a")  # a late owner recovers before it admits anything
    assert not alive(child)
    assert _state(run_id)["state"] == "interrupted"
    assert _finished(new["run_id"])["state"] == "finished"


def test_backend_start_stops_what_outlived_the_killed_backend(monkeypatch, tmp_path) -> None:
    other, info = spawn("tool", tmp_path)
    kill(other)
    assert alive(info["child"])

    assert case_runs.recover_interrupted() == 1

    assert not alive(info["child"])
    record = _state(info["run_id"])
    assert record["state"] == "interrupted" and record["live"] is False and "mesh" not in record
    fake_mesh(monkeypatch.setattr, lambda *_a: None)
    assert _finished(start()["run_id"])["state"] == "finished"


def test_only_a_holder_of_the_lock_is_signalled_and_a_run_without_lock_file_is_interrupted() -> None:
    legacy = _record("1" * 32)
    path = _record("2" * 32)
    (path / run_ownership.RUN_LOCK).touch()
    reader = subprocess.Popen([sys.executable, "-c", "import sys, time; f = open(sys.argv[1]); print(flush=True); "
                               "time.sleep(120)", str(path / run_ownership.RUN_LOCK)], stdout=subprocess.PIPE)
    holder = None
    try:
        reader.stdout.readline()
        holder = _holder(path)
        assert run_ownership.holders(path) == [holder.pid]
        assert case_runs.recover_interrupted() == 2
        assert holder.wait(timeout=10) is not None
        assert reader.poll() is None  # having the file open is not holding it
        assert _state(legacy.name)["state"] == _state(path.name)["state"] == "interrupted"
    finally:
        for process in (reader, holder):
            if process is not None:
                kill(process)


def test_a_holder_that_cannot_be_stopped_keeps_the_slot_until_it_exits(monkeypatch) -> None:
    monkeypatch.setattr(run_ownership, "TERM_GRACE_SECONDS", 0.1)
    monkeypatch.setattr(run_ownership, "KILL_WAIT_SECONDS", 0.2)
    signals: list[int] = []
    monkeypatch.setattr(run_ownership, "_kill", lambda _pid, sig: signals.append(sig))
    fake_mesh(monkeypatch.setattr, lambda *_a: None)
    path = _record("3" * 32)
    holder = _holder(path)
    try:
        assert case_runs.recover_interrupted() == 0
        assert set(signals) == {signal.SIGTERM, signal.SIGKILL}
        record = _state(path.name)
        assert record["state"] == "running" and record["holder_pids"] == [holder.pid]
        assert str(holder.pid) in record["message"]
        for component, code in (("part-a", "cfd_run_active"), ("part-b", "cfd_run_capacity")):
            with pytest.raises(case_runs.CaseRunError) as refused:
                start(component)
            assert refused.value.code == code
        signals.clear()
        assert case_runs.request_stop("ws-518", "part-a", path.name)["holder_pids"] == [holder.pid]
        assert signals  # Stop repeats them
    finally:
        kill(holder)  # it ends by itself as far as the backend knows
    assert _state(path.name)["state"] == "interrupted"
    assert _finished(start("part-b")["run_id"], "part-b")["state"] == "finished"


def test_a_tool_whose_child_outlives_it_ends_only_after_that_child(monkeypatch, tmp_path) -> None:
    fake_mesh(monkeypatch.setattr, lambda case_dir, cancel: run_forking_tool(tmp_path, case_dir, "exit", cancel))
    record = _finished(start()["run_id"])
    assert record["state"] == "finished"
    assert not alive(int((tmp_path / "child.pid").read_text()))


def test_a_live_run_with_a_child_that_survives_is_not_finished(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(run_ownership, "TERM_GRACE_SECONDS", 0.1)
    monkeypatch.setattr(run_ownership, "KILL_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(run_ownership, "_kill", lambda *_a: None)
    fake_mesh(monkeypatch.setattr, lambda case_dir, cancel: run_forking_tool(tmp_path, case_dir, "exit", cancel))
    run_id = start()["run_id"]
    wait_for(lambda: run_id not in case_runs._active)
    record = _state(run_id)
    child = int((tmp_path / "child.pid").read_text())
    assert record["state"] == "running" and record["holder_pids"] == [child]
    os.kill(child, signal.SIGKILL)
    wait_for(lambda: not alive(child))
    time.sleep(0.05)
    assert _state(run_id)["state"] == "interrupted"


def test_resampling_tools_inherit_the_run_lock_and_leftovers_of_it_are_recovered(monkeypatch, tmp_path) -> None:
    record = {"kind": "generic_flow", "state": "finished", "solver_mode": "simpleFoam", "patches": {},
              "settings": {"values": {}, "sources": {}}, "final_time": "1"}
    path = _record("4" * 32, **record)
    seen: list[list[int]] = []

    def resample(_admission, _postprocess, *, case_dir, before_run, **_kwargs):
        before_run()
        run_forking_tool(tmp_path, case_dir.parent, "exit")
        seen.append(run_ownership.holders(path))
        return {"status": "finished", "postprocess_settings": {"values": {}, "sources": {}},
                "postprocess_setup_digest": "sha256:pp"}

    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", resample)
    updated = case_runs.repostprocess_generic_flow_run(
        "ws-518", "part-a", path.name, admit_generic_flow_postprocess_settings(None, None))
    child = int((tmp_path / "child.pid").read_text())
    assert seen == [[child]] and not alive(child) and updated["postprocess_export_valid"] is True

    holder = _holder(path)  # as left by a backend killed while re-sampling
    try:
        with pytest.raises(case_runs.CaseRunError) as refused:
            case_runs.repostprocess_generic_flow_run(
                "ws-518", "part-a", path.name, admit_generic_flow_postprocess_settings(None, None))
        assert refused.value.code == "cfd_run_processes_alive"
        case_runs.recover_interrupted()
        assert holder.wait(timeout=10) is not None
        assert case_runs.read_generic_flow_run("ws-518", "part-a", path.name)["state"] == "finished"
    finally:
        kill(holder)


def _finished_flow(run_id: str, component_id: str = "part-a") -> Path:
    path = case_runs._component_dir("ws-518", component_id) / run_id
    path.mkdir(parents=True, exist_ok=True)
    case_runs._write(path / "run.json", {
        "run_id": run_id,
        "component_id": component_id,
        "kind": "generic_flow",
        "state": "finished",
        "solver_mode": "simpleFoam",
        "patches": {},
        "settings": {"values": {}, "sources": {}},
        "final_time": "1",
        "queued_at": "2026-12-28T00:00:00Z",
    })
    return path


def _flow_admission():
    return admit_generic_flow_settings(None, None)


def test_resampling_occupies_the_global_run_slot(monkeypatch) -> None:
    r1 = _finished_flow("a" * 32, "part-a")
    r2 = _finished_flow("b" * 32, "part-a")
    r3 = _finished_flow("c" * 32, "part-b")
    pp = admit_generic_flow_postprocess_settings(None, None)

    entered, release = threading.Event(), threading.Event()
    mesh_gate = threading.Event()
    mesh_gate.set()

    def _blocked_resample(_admission, _postprocess, **_kwargs):
        entered.set()
        assert release.wait(5)
        return {
            "status": "finished",
            "postprocess_settings": {"values": {}, "sources": {}},
            "postprocess_setup_digest": "sha256:pp",
        }

    fake_mesh(monkeypatch.setattr, lambda *_a: mesh_gate.wait(5))
    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", _blocked_resample)

    errors: list[Exception] = []
    worker = threading.Thread(
        target=lambda: _call(errors, case_runs.repostprocess_generic_flow_run, "ws-518", "part-a", r1.name, pp)
    )
    worker.start()
    assert entered.wait(5)
    try:
        # While resampling r1 on part-a, mesh, flow, and other resamples are all refused.
        for fn, code in (
            (lambda: start("part-a"), "cfd_run_active"),
            (lambda: start("part-b"), "cfd_run_capacity"),
            (lambda: case_runs.start_generic_flow_run(
                "ws-518", "part-a", _flow_admission(), mesh_run_id="0" * 32,
                mesh_run_record={}, mesh_setup={}, candidate_digest="d", mesh_setup_digest="m",
            ), "cfd_run_active"),
            (lambda: case_runs.start_generic_flow_run(
                "ws-518", "part-b", _flow_admission(), mesh_run_id="0" * 32,
                mesh_run_record={}, mesh_setup={}, candidate_digest="d", mesh_setup_digest="m",
            ), "cfd_run_capacity"),
            (lambda: case_runs.repostprocess_generic_flow_run("ws-518", "part-a", r2.name, pp), "cfd_run_active"),
            (lambda: case_runs.repostprocess_generic_flow_run("ws-518", "part-b", r3.name, pp), "cfd_run_capacity"),
        ):
            with pytest.raises(case_runs.CaseRunError) as refused:
                fn()
            assert refused.value.code == code
    finally:
        release.set()
        worker.join(5)
    assert not errors
    assert not case_runs._reserved

    # Once finished, the slot is released and a mesh run on another component proceeds.
    assert _finished(start("part-b")["run_id"], "part-b")["state"] == "finished"

    # Error path also releases the slot cleanly.
    def _failing_resample(*_args, **_kwargs):
        raise ValueError("bad patches")

    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", _failing_resample)
    with pytest.raises(case_runs.CaseRunError) as failed:
        case_runs.repostprocess_generic_flow_run("ws-518", "part-a", r1.name, pp)
    assert failed.value.code == "cfd_postprocess_invalid_patches"
    assert not case_runs._reserved

    # Reverse direction: an active mesh run blocks resampling on both the same and another component.
    mesh_gate.clear()
    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", lambda *_a, **_kw: {
        "status": "finished",
        "postprocess_settings": {"values": {}, "sources": {}},
        "postprocess_setup_digest": "sha256:pp",
    })
    mesh_run = start("part-a")
    try:
        for comp, run_name, code in (("part-a", r1.name, "cfd_run_active"), ("part-b", r3.name, "cfd_run_capacity")):
            with pytest.raises(case_runs.CaseRunError) as refused:
                case_runs.repostprocess_generic_flow_run("ws-518", comp, run_name, pp)
            assert refused.value.code == code
    finally:
        mesh_gate.set()
        _finished(mesh_run["run_id"], "part-a")


def test_submit_failure_marks_run_failed_instead_of_leaving_queued(monkeypatch) -> None:
    def _boom(*_args, **_kwargs):
        raise RuntimeError("executor shut down")

    monkeypatch.setattr(case_runs, "_submit", _boom)
    with pytest.raises(RuntimeError, match="executor shut down"):
        start("part-a")
    runs = case_runs.list_mesh_runs("ws-518", "part-a")
    assert len(runs) == 1
    assert runs[0]["state"] == "failed"
    assert "Failed to submit run worker" in runs[0]["message"]
    assert not case_runs._active

    with pytest.raises(RuntimeError, match="executor shut down"):
        case_runs.start_generic_flow_run(
            "ws-518", "part-a", _flow_admission(), mesh_run_id="0" * 32,
            mesh_run_record={}, mesh_setup={}, candidate_digest="d", mesh_setup_digest="m",
        )
    flows = case_runs.list_generic_flow_runs("ws-518", "part-a")
    assert len(flows) == 1
    assert flows[0]["state"] == "failed"
    assert "Failed to submit run worker" in flows[0]["message"]
    assert not case_runs._active and not case_runs._keep_last


def test_invalidate_export_rereads_fresh_run_json(monkeypatch) -> None:
    path = _finished_flow("e" * 32, "part-a")
    pp = admit_generic_flow_postprocess_settings(None, None)

    def _mutate_then_invalidate(_admission, _postprocess, *, before_run, **_kwargs):
        current = case_runs._read(path)
        case_runs._write(path / "run.json", {**current, "concurrent_marker": "kept"})
        before_run()
        after_invalidate = case_runs._read(path)
        assert after_invalidate["postprocess_export_valid"] is False
        assert after_invalidate["concurrent_marker"] == "kept"
        return {
            "status": "finished",
            "postprocess_settings": {"values": {}, "sources": {}},
            "postprocess_setup_digest": "sha256:pp",
        }

    monkeypatch.setattr(case_runs, "repostprocess_generic_flow", _mutate_then_invalidate)
    updated = case_runs.repostprocess_generic_flow_run("ws-518", "part-a", path.name, pp)
    assert updated["concurrent_marker"] == "kept"
    assert updated["postprocess_export_valid"] is True


def _call(errors: list[Exception], fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        errors.append(exc)
