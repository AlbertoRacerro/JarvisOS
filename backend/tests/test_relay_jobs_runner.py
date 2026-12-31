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


def test_a_killed_wrapper_preserves_its_command_as_orphaned(runner) -> None:
    root, work = runner
    job = launch(root, work, "import time; time.sleep(60)")
    assert until(lambda: jobs.load(job["id"], root).get("child"))
    live = jobs.load(job["id"], root)
    try:
        os.kill(live["pid"], signal.SIGKILL)
        assert until(lambda: jobs.load(job["id"], root)["status"] == "orphaned")
        assert jobs._alive(live["child"]["pid"], Path("/proc"))
    finally:
        if jobs._alive(live["child"]["pid"], Path("/proc")):
            os.kill(live["child"]["pid"], signal.SIGKILL)


def test_trouble_with_one_job_never_ends_the_service_or_another_job(runner, monkeypatch) -> None:
    root, work = runner
    healthy = launch(root, work, "import time; time.sleep(60)")
    gone = work / "gone"
    gone.mkdir()
    monkeypatch.setattr(jobs, "SETTLE_RETRY_S", 0.1)
    real_load, real_settle, failures = jobs.load, jobs._settle_dead_wrapper, []
    monkeypatch.setattr(jobs, "_git_state", lambda cwd: gone.rmdir() or {"head": None, "dirty": None})
    bad = jobs.start(["true"], label="calc", authority="test", cwd=gone, wall_hours=0.1, cores=1, gpus=0,
                     job_type="compute", root=root)
    assert until(lambda: real_load(bad["id"], root)["status"] == "failed")
    monkeypatch.setattr(jobs, "_git_state", lambda cwd: {"head": None, "dirty": None})

    def full_disk_once(job_id, where):
        if not failures:
            failures.append(job_id)
            raise OSError(28, "No space left on device")
        real_settle(job_id, where)
    monkeypatch.setattr(jobs, "_settle_dead_wrapper", full_disk_once)
    killed = launch(root, work, "import time; time.sleep(61)")
    assert until(lambda: real_load(killed["id"], root).get("child"))
    killed_live = real_load(killed["id"], root)
    try:
        os.kill(killed_live["pid"], signal.SIGKILL)
        assert until(lambda: real_load(killed["id"], root)["status"] == "orphaned") and failures == [killed["id"]]
        assert jobs.runner_alive(root) and jobs.effective_status(real_load(healthy["id"], root)) == "running"
        jobs.cancel(healthy["id"], root)
        assert until(lambda: real_load(healthy["id"], root)["status"] == "cancelled")
    finally:
        if jobs._alive(killed_live["child"]["pid"], Path("/proc")):
            os.kill(killed_live["child"]["pid"], signal.SIGKILL)


def test_a_full_disk_never_makes_a_live_job_look_lost(tmp_path: Path, monkeypatch) -> None:
    folder = tmp_path / "jobs"
    folder.mkdir()
    beat = folder / "j.alive"
    jobs._write_beat(beat)
    assert jobs._beat_age(beat) is not None

    def full(self, text, *args, **kwargs):
        self.touch()
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as patched:
        patched.setattr(Path, "write_text", full)
        jobs._write_beat(beat)
    assert jobs._beat_age(beat) is None and list(folder.iterdir()) == []
    jobs._write_beat(beat)
    assert jobs._beat_age(beat) is not None
    monkeypatch.setattr(jobs.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(OSError):
        jobs.write_json_atomic(folder / "record.json", {})
    assert [p.name for p in folder.iterdir()] == ["j.alive"]


def test_a_second_service_is_refused(runner) -> None:
    assert jobs.serve(runner[0], stop=lambda: True) == 3


def test_a_new_service_settles_what_the_previous_one_left(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(jobs, "ledger", lambda *a, **k: None)
    root, job_id = tmp_path / "control", "j-20261222T080000Z-abcdef"
    old = {"schema": jobs.SCHEMA, "id": job_id, "status": "running", "runner": True, "label": "calc", "cwd": str(tmp_path),
           "pid": 4_000_000, "pid_start": 1, "pid_namespace": "pid:[77]", "log": str(tmp_path / "x.log")}
    jobs.write_json_atomic(jobs.job_path(job_id, root), old)
    assert jobs.serve(root, stop=lambda: True) == 0
    assert jobs.load(job_id, root)["status"] == "interrupted"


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
