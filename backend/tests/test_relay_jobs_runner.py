"""The job service: calculations outlive the supervisor, and a silent job in another sandbox is found out."""
from __future__ import annotations

import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import relay_jobs as jobs  # noqa: E402


def until(condition, seconds: float = 20.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(jobs, "allowed_roots", lambda: (tmp_path,))
    monkeypatch.setattr(jobs, "ledger", lambda *a, **k: None)
    done = threading.Event()
    thread = threading.Thread(target=jobs.serve, args=(root,), kwargs={"poll": 0.05, "stop": done.is_set})
    thread.start()
    assert until(lambda: jobs.runner_alive(root))
    yield root, work
    done.set()
    thread.join(10)


def launch(root: Path, work: Path, code: str) -> dict:
    return jobs.start([sys.executable, "-c", code], label="calc", authority="test", cwd=work, wall_hours=0.1,
                      cores=1, gpus=0, job_type="compute", root=root)


def test_the_service_runs_a_registered_job_to_its_outcome(runner) -> None:
    root, work = runner
    job = launch(root, work, "print('fatto')")
    assert job["runner"] is True
    assert until(lambda: jobs.load(job["id"], root)["status"] == "succeeded")
    assert "fatto" in Path(job["log"]).read_text()
    assert until(lambda: not jobs.beat_path(job).exists())


def test_a_killed_wrapper_is_settled_and_its_command_stopped(runner) -> None:
    root, work = runner
    job = launch(root, work, "import time; time.sleep(60)")
    assert until(lambda: jobs.load(job["id"], root).get("child"))
    live = jobs.load(job["id"], root)
    os.kill(live["pid"], signal.SIGKILL)
    assert until(lambda: jobs.load(job["id"], root)["status"] == "interrupted")
    assert until(lambda: not jobs._alive(live["child"]["pid"], Path("/proc")))


def test_without_a_service_the_job_is_launched_as_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(jobs, "allowed_roots", lambda: (tmp_path,))
    job = launch(root, work, "pass")
    assert job["runner"] is False
    assert until(lambda: jobs.load(job["id"], root)["status"] == "succeeded")


def test_dead_jobs_of_an_earlier_boot_free_their_slots_and_wake_whoever_waits(tmp_path: Path, monkeypatch) -> None:
    from relay_continuity_probes import job_record_status
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(jobs, "allowed_roots", lambda: (tmp_path,))
    monkeypatch.setattr(jobs, "ledger", lambda *a, **k: None)
    for i in range(jobs.MAX_RUNNING):
        job_id = f"j-20261221T22000{i}Z-aaaaa{i}"
        jobs.write_json_atomic(jobs.job_path(job_id, root), {
            "schema": jobs.SCHEMA, "id": job_id, "status": "running", "argv": [str(i)], "job_type": "compute",
            "cores": jobs.MAX_CORES, "gpus": 0, "pid": 4_000_000, "pid_start": 1, "pid_namespace": "pid:[77]",
            "boot_id": "previous-boot", "deadline": jobs.iso(jobs.now_utc() + jobs.timedelta(hours=9))})
        assert job_record_status(jobs.load(job_id, root)) == "lost"
    assert jobs.start(["true"], label="calc", authority="test", cwd=work, wall_hours=1, cores=jobs.MAX_CORES, gpus=0,
                      job_type="compute", root=root, spawn=lambda cmd: None, wait=0)["status"] == "starting"


@pytest.mark.parametrize("silent_for,expected", [(1.0, "running"), (jobs.BEAT_LIMIT + 1, "lost"), (None, "unknown")])
def test_a_job_in_another_sandbox_is_judged_by_its_sign_of_life(tmp_path: Path, silent_for, expected: str) -> None:
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    job = {"schema": jobs.SCHEMA, "id": "j-20261222T080000Z-abcdef", "status": "running", "pid": 4_000_000, "pid_start": 1,
           "pid_namespace": "pid:[77]", "boot_id": boot, "log": str(tmp_path / "j-20261222T080000Z-abcdef.log")}
    jobs._VISIBLE_NAMESPACES.clear()
    if silent_for is not None:
        jobs.beat_path(job).write_text(str(time.monotonic() - silent_for))
    assert jobs.effective_status(job) == expected
