"""Spec 522 Slice 2: whole-tree pause/resume via dedicated delegated per-job cgroup v2 ONLY."""

from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from app.modules.bluecad import registry
from app.modules.bluecad.cfd_pipe import run_ownership, run_timing

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_script(name: str, filename: str) -> Any:
    path = REPO_ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


cgroup_pause = _load_script("cgroup_pause", "cgroup_pause.py")
relay_jobs = _load_script("relay_jobs_522_s2", "relay_jobs.py")
relay_notify = _load_script("relay_continuity_notify", "relay_continuity_notify.py")


class _FakeCgroupV2:
    """Synthetic cgroup v2 hierarchy simulating kernel ``cgroup.freeze`` -> ``cgroup.events`` transitions."""

    def __init__(self, tmp_path: Path, *, auto_confirm: bool = True, parent_name: str = "jarvis-jobs") -> None:
        self.root = tmp_path / "sys_cgroup"
        self.parent = self.root / "user.slice" / parent_name
        self.parent.mkdir(parents=True)
        self.auto_confirm = auto_confirm
        self._stop = threading.Event()
        self._watched: list[Path] = []
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def attach_leaf_files(self, leaf: Path, *, freeze_mode: int = 0o644) -> None:
        leaf.mkdir(parents=True, exist_ok=True)
        (leaf / "cgroup.procs").write_text("", encoding="ascii")
        (leaf / "cgroup.freeze").write_text("0\n", encoding="ascii")
        (leaf / "cgroup.events").write_text("populated 0\nfrozen 0\n", encoding="ascii")
        os.chmod(leaf / "cgroup.freeze", freeze_mode)
        self._watched.append(leaf)

    def create_leaf_with_files(self, job_id: str, *, controller_pids: tuple[int, ...] = ()) -> Any:
        # Patch os.mkdir so synthetic cgroup control files exist immediately after mkdir.
        real_mkdir = os.mkdir
        parent = self.parent

        def _fake_mkdir(path: Any, mode: int = 0o777, *args: Any, **kwargs: Any) -> None:
            real_mkdir(path, mode, *args, **kwargs)
            p = Path(path)
            if p.parent == parent:
                self.attach_leaf_files(p)

        os.mkdir = _fake_mkdir  # type: ignore[assignment]
        try:
            handle, reason = cgroup_pause.create_delegated_leaf(
                job_id,
                delegated_parent=self.parent,
                cgroup_root=self.root,
                controller_pids=controller_pids,
                require_cgroup2_fs=False,
            )
        finally:
            os.mkdir = real_mkdir  # type: ignore[assignment]
        assert reason is None and handle is not None
        return handle

    def _loop(self) -> None:
        while not self._stop.wait(0.01):
            if not self.auto_confirm:
                continue
            for leaf in list(self._watched):
                try:
                    val = (leaf / "cgroup.freeze").read_text(encoding="ascii").strip()
                    procs = (leaf / "cgroup.procs").read_text(encoding="ascii").strip()
                    populated = "1" if procs else "0"
                    if val in ("0", "1"):
                        desired = f"populated {populated}\nfrozen {val}\n"
                        events = leaf / "cgroup.events"
                        if events.read_text(encoding="ascii") != desired:
                            events.write_text(desired, encoding="ascii")
                except OSError:
                    continue

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="ascii").rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state not in ("Z", "X")


def _spawn_tree() -> tuple[subprocess.Popen[bytes], int]:
    """Spawn a root child that forks a grandchild and prints the grandchild PID."""
    code = (
        "import subprocess, sys, time\n"
        "gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(gc.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, start_new_session=True)
    assert proc.stdout is not None
    gc_pid = int(proc.stdout.readline().decode("ascii").strip())
    return proc, gc_pid


def _kill_procs(*procs_or_pids: subprocess.Popen[bytes] | int) -> None:
    for item in procs_or_pids:
        if isinstance(item, subprocess.Popen):
            try:
                item.kill()
                item.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
        else:
            try:
                os.kill(item, 9)
            except OSError:
                pass


def _make_notifier(sent: list[str]) -> Any:
    state: dict[str, Any] = {"notify": {"sent": {}, "window": []}}
    return relay_notify.Notifier(
        state,
        sender=lambda text: (sent.append(text) or None),
        log=lambda _msg: None,
    )


def _seed_job_with_handle(
    root: Path,
    work: Path,
    job_id: str,
    handle: Any,
    child_pid: int,
    *,
    label: str = "cfd-steady",
    start_mono: float | None = None,
) -> dict[str, Any]:
    log = relay_jobs.jobs_dir(root) / f"{job_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.touch()
    child_ident = relay_jobs.process_identity(child_pid)
    handle.owner_root_pid = child_pid
    handle.owner_root_identity = dict(child_ident)
    job = {
        "schema": relay_jobs.SCHEMA,
        "id": job_id,
        "label": label,
        "status": "running",
        "cwd": str(work),
        "log": str(log),
        "pid": os.getpid(),
        "pid_start": relay_jobs.pid_start(os.getpid()),
        "child": child_ident,
        "paused": False,
        "pause_state": "running",
        "pause_unsupported_reason": None,
        **handle.to_dict(),
    }
    relay_jobs.write_json_atomic(relay_jobs.job_path(job_id, root), job)
    t_start = start_mono if start_mono is not None else time.monotonic() - 1.0
    relay_jobs.write_timing(
        job_id,
        {
            "active_elapsed_s": 1.0,
            "paused_elapsed_s": 0.0,
            "unobserved_gap_s": 0.0,
            "started_at": "2026-12-31T09:00:00Z",
            "last_observed_at": "2026-12-31T09:00:01Z",
            "ended_at": None,
            "run_started_mono": t_start,
            "run_boot_id": cgroup_pause.current_boot_id(),
        },
        root,
    )
    return job


def test_delegated_cgroup_freeze_resume_cycles_and_timing_accounting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(relay_jobs, "is_wrapper", lambda job, proc_root=Path("/proc"): True)

    fake_cg = _FakeCgroupV2(tmp_path)
    child, gc_pid = _spawn_tree()
    try:
        job_id = "j-20261231T100000Z-aabb01"
        handle = fake_cg.create_leaf_with_files(job_id, controller_pids=(os.getpid(),))
        (handle.leaf_path / "cgroup.procs").write_text(f"{child.pid}\n{gc_pid}\n", encoding="ascii")
        start_mono = time.monotonic() - 2.0
        _seed_job_with_handle(root, work, job_id, handle, child.pid, start_mono=start_mono)

        sent: list[str] = []
        notifier = _make_notifier(sent)

        # Cycle 1: pause confirms frozen 1
        paused1 = relay_jobs.pause_whole_job(
            job_id, root, notifier=notifier, confirm_timeout_s=0.5, check_proc_cgroup=False
        )
        assert paused1["paused"] is True
        assert paused1["frozen"] == 1
        assert paused1["frozen_confirmed"] is True
        assert paused1["pause_method"] == "cgroup_v2"
        assert paused1["pause_unsupported_reason"] is None
        assert paused1["alert_sent"] is False
        assert sent == []
        assert (handle.leaf_path / "cgroup.freeze").read_text(encoding="ascii").strip() == "1"
        assert relay_jobs.load(job_id, root)["paused"] is True
        assert "[paused]" in relay_jobs.summary(relay_jobs.load(job_id, root), root)

        t_after_pause1 = relay_jobs.read_timing(job_id, root)
        frozen_active1 = t_after_pause1["active_elapsed_s"]
        assert frozen_active1 >= 1.9

        # While paused, _compute_active_elapsed MUST keep active_elapsed_s frozen!
        time.sleep(0.25)
        raw1 = relay_jobs._read_timing_raw(job_id, root)
        active_during, paused_during, is_paused = relay_jobs._compute_active_elapsed(
            raw1, time.monotonic(), start_mono, cgroup_pause.current_boot_id()
        )
        assert is_paused is True
        assert active_during == frozen_active1
        assert paused_during >= 0.2

        # Resume confirms frozen 0 and updates paused_elapsed_s
        resumed1 = relay_jobs.resume_whole_job(job_id, root, confirm_timeout_s=0.5, check_proc_cgroup=False)
        assert resumed1["resumed"] is True
        assert resumed1["frozen"] == 0
        assert resumed1["frozen_confirmed"] is True
        assert resumed1["paused_elapsed_s"] >= 0.2
        assert (handle.leaf_path / "cgroup.freeze").read_text(encoding="ascii").strip() == "0"

        t_after_resume1 = relay_jobs.read_timing(job_id, root)
        assert t_after_resume1["paused_elapsed_s"] >= 0.2
        assert t_after_resume1.get("pause_started_mono") is None

        # Cycle 2: accumulate across verified cycles without leaking paused time into active_elapsed_s
        time.sleep(0.15)
        paused2 = relay_jobs.pause_whole_job(
            job_id, root, notifier=notifier, confirm_timeout_s=0.5, check_proc_cgroup=False
        )
        assert paused2["paused"] is True
        time.sleep(0.2)
        resumed2 = relay_jobs.resume_whole_job(job_id, root, confirm_timeout_s=0.5, check_proc_cgroup=False)
        assert resumed2["resumed"] is True
        assert resumed2["paused_elapsed_s"] >= t_after_resume1["paused_elapsed_s"] + 0.15

        t_final = relay_jobs.read_timing(job_id, root)
        total_mono = time.monotonic() - start_mono
        assert t_final["active_elapsed_s"] <= total_mono - t_final["paused_elapsed_s"] + 0.2
        assert t_final["paused_elapsed_s"] >= 0.35
        assert _alive(child.pid) and _alive(gc_pid)
    finally:
        fake_cg.close()
        _kill_procs(gc_pid, child)


def test_foreign_member_controller_not_leaf_and_escape_refused_with_italian_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(relay_jobs, "is_wrapper", lambda job, proc_root=Path("/proc"): True)

    fake_cg = _FakeCgroupV2(tmp_path)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    foreign = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        job_id = "j-20261231T100000Z-aabb02"
        handle = fake_cg.create_leaf_with_files(job_id, controller_pids=(os.getpid(),))
        _seed_job_with_handle(root, work, job_id, handle, child.pid, label="solver-foreign")

        # 1. Foreign sibling process inside cgroup.procs
        (handle.leaf_path / "cgroup.procs").write_text(f"{child.pid}\n{foreign.pid}\n", encoding="ascii")
        sent: list[str] = []
        res = relay_jobs.pause_whole_job(
            job_id, root, notifier=_make_notifier(sent), confirm_timeout_s=0.2, check_proc_cgroup=False
        )
        assert res["paused"] is False
        assert res["pause_unsupported_reason"] == "cgroup_foreign_member"
        assert res["alert_sent"] is True
        assert (handle.leaf_path / "cgroup.freeze").read_text(encoding="ascii").strip() == "0"
        assert _alive(child.pid) and _alive(foreign.pid)
        assert "pausa dell'intero albero non supportata" in sent[0]
        assert "prosegue in sicurezza" in sent[0]
        assert "checkpoint" in sent[0] and "osservazione" in sent[0] and "Stop" in sent[0]
        assert "cgroup_foreign_member" in sent[0]

        # 2. Controller PID inside cgroup.procs
        (handle.leaf_path / "cgroup.procs").write_text(f"{child.pid}\n{os.getpid()}\n", encoding="ascii")
        sent2: list[str] = []
        res2 = relay_jobs.pause_whole_job(
            job_id, root, notifier=_make_notifier(sent2), confirm_timeout_s=0.2, check_proc_cgroup=False
        )
        assert res2["paused"] is False and res2["pause_unsupported_reason"] == "cgroup_contains_controller"
        assert res2["alert_sent"] is True and _alive(child.pid)

        # 3. Not a leaf (child subdirectory exists)
        (handle.leaf_path / "cgroup.procs").write_text(f"{child.pid}\n", encoding="ascii")
        sub = handle.leaf_path / "escaped"
        sub.mkdir()
        sent3: list[str] = []
        res3 = relay_jobs.pause_whole_job(
            job_id, root, notifier=_make_notifier(sent3), confirm_timeout_s=0.2, check_proc_cgroup=False
        )
        assert res3["paused"] is False and res3["pause_unsupported_reason"] == "cgroup_not_leaf"
        assert res3["alert_sent"] is True
        sub.rmdir()

        # 4. Escape to sibling cgroup detected via /proc/<pid>/cgroup
        fake_proc = tmp_path / "proc_escape"
        pdir = fake_proc / str(child.pid)
        pdir.mkdir(parents=True)
        (pdir / "stat").write_text(Path(f"/proc/{child.pid}/stat").read_text(encoding="ascii"), encoding="ascii")
        (pdir / "cgroup").write_text("0::/user.slice/other-sibling\n", encoding="ascii")
        res4 = cgroup_pause.freeze_job_cgroup(
            handle, confirm_timeout_s=0.2, proc_root=fake_proc, check_proc_cgroup=True
        )
        assert res4["paused"] is False and res4["pause_unsupported_reason"] == "cgroup_escape_detected"
        assert (handle.leaf_path / "cgroup.freeze").read_text(encoding="ascii").strip() == "0"
    finally:
        fake_cg.close()
        _kill_procs(child, foreign)


def test_unconfirmed_frozen_1_and_unconfirmed_resume_refuse_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.setattr(relay_jobs, "is_wrapper", lambda job, proc_root=Path("/proc"): True)

    fake_cg = _FakeCgroupV2(tmp_path, auto_confirm=False)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        job_id = "j-20261231T100000Z-aabb03"
        handle = fake_cg.create_leaf_with_files(job_id, controller_pids=(os.getpid(),))
        (handle.leaf_path / "cgroup.procs").write_text(f"{child.pid}\n", encoding="ascii")
        _seed_job_with_handle(root, work, job_id, handle, child.pid)

        sent: list[str] = []
        res = relay_jobs.pause_whole_job(
            job_id,
            root,
            notifier=_make_notifier(sent),
            confirm_timeout_s=0.1,
            poll_s=0.02,
            check_proc_cgroup=False,
        )
        assert res["paused"] is False
        assert res["frozen_confirmed"] is False
        assert res["pause_unsupported_reason"] == "cgroup_freeze_unconfirmed"
        assert res["alert_sent"] is True
        # Best-effort rollback must have written "0" back so the job is never left wedged.
        assert (handle.leaf_path / "cgroup.freeze").read_text(encoding="ascii").strip() == "0"
        assert relay_jobs.load(job_id, root)["status"] == "running"
        assert relay_jobs.load(job_id, root)["paused"] is False
        assert _alive(child.pid)
        assert "frozen 1" in sent[0]
        assert "prosegue in sicurezza" in sent[0]

        # Also verify unconfirmed frozen 0 on resume keeps pause_started_mono intact!
        (handle.leaf_path / "cgroup.events").write_text("populated 1\nfrozen 1\n", encoding="ascii")
        relay_jobs._update_timing(
            job_id,
            root,
            pause_started_mono=time.monotonic() - 1.0,
            pause_started_at="2026-12-31T10:00:00Z",
            pause_boot_id=cgroup_pause.current_boot_id(),
        )
        resume_res = relay_jobs.resume_whole_job(
            job_id, root, confirm_timeout_s=0.1, poll_s=0.02, check_proc_cgroup=False
        )
        assert resume_res["resumed"] is False
        assert resume_res["frozen_confirmed"] is False
        assert resume_res["reason"] == "cgroup_resume_unconfirmed"
        assert relay_jobs._read_timing_raw(job_id, root).get("pause_started_mono") is not None
    finally:
        fake_cg.close()
        _kill_procs(child)


def test_unavailable_non_delegated_unwritable_refusals_and_sanitized_italian_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, work = tmp_path / "control", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("RELAY_CONTINUITY_DIR", str(root))
    monkeypatch.delenv("JARVISOS_DELEGATED_CGROUP_V2", raising=False)

    # 1. Missing delegation env var -> cgroup_v2_not_delegated
    handle, reason = cgroup_pause.create_delegated_leaf("j-20261231T100000Z-aabb04", cgroup_root=tmp_path)
    assert handle is None and reason == "cgroup_v2_not_delegated"

    # 2. Root cgroup itself refused as delegated parent
    handle2, reason2 = cgroup_pause.create_delegated_leaf(
        "j-20261231T100000Z-aabb05", delegated_parent=tmp_path, cgroup_root=tmp_path, require_cgroup2_fs=False
    )
    assert handle2 is None and reason2 == "cgroup_v2_not_delegated"

    # 3. Non-writable parent refused without privilege escalation (simulate os.access returning False)
    parent = tmp_path / "ro_parent"
    parent.mkdir()
    with monkeypatch.context() as mp:
        mp.setattr(os, "access", lambda p, mode: False if Path(p) == parent else True)
        h3, r3 = cgroup_pause.create_delegated_leaf(
            "j-20261231T100000Z-aabb06", delegated_parent=parent, cgroup_root=tmp_path, require_cgroup2_fs=False
        )
        assert h3 is None and r3 == "cgroup_v2_not_writable"

    # 4. Missing cgroup2 mount in proc_mounts refused
    mounts = tmp_path / "mounts"
    mounts.write_text("tmpfs /sys/fs/cgroup tmpfs rw 0 0\n", encoding="ascii")
    h4, r4 = cgroup_pause.create_delegated_leaf(
        "j-20261231T100000Z-aabb07",
        delegated_parent=parent,
        cgroup_root=tmp_path,
        require_cgroup2_fs=True,
        proc_mounts=mounts,
    )
    assert h4 is None and r4 == "cgroup_v2_unavailable"

    # 5. Missing cgroup.freeze/cgroup.events aborts and cleans up empty leaf
    real_mkdir = os.mkdir
    empty_parent = tmp_path / "no_freeze_parent"
    empty_parent.mkdir()
    h5, r5 = cgroup_pause.create_delegated_leaf(
        "j-20261231T100000Z-aabb08",
        delegated_parent=empty_parent,
        cgroup_root=tmp_path,
        require_cgroup2_fs=False,
    )
    assert h5 is None and r5 == "cgroup_freeze_unavailable"
    assert not (empty_parent / "job-j-20261231T100000Z-aabb08").exists()
    assert os.mkdir is real_mkdir

    # 6. End-to-end run_wrapper without delegated cgroup v2: runs untouched and pause refuses + alerts
    monkeypatch.setattr(relay_jobs, "allowed_roots", lambda: (tmp_path,))
    monkeypatch.setattr(relay_jobs, "ledger", lambda *a, **k: None)
    job = relay_jobs.start(
        [sys.executable, "-c", "import time; time.sleep(0.8); print('alive-and-done')"],
        label="no-delegation-run",
        authority="spec 522 s2",
        cwd=work,
        cores=1,
        gpus=0,
        job_type="compute",
        root=root,
        spawn=lambda cmd: None,
        wait=0,
    )
    wrapper_env = {**os.environ, "RELAY_CONTINUITY_DIR": str(root)}
    wrapper_env.pop("JARVISOS_DELEGATED_CGROUP_V2", None)
    wrapper = subprocess.Popen(
        [sys.executable, "-I", str(REPO_ROOT / "scripts" / "relay_jobs.py"), "_run", job["id"]],
        env=wrapper_env,
        cwd=str(work),
    )
    try:
        end = time.monotonic() + 5.0
        while time.monotonic() < end:
            cur = relay_jobs.load(job["id"], root)
            if cur and cur.get("status") == "running" and cur.get("child"):
                break
            time.sleep(0.02)

        sent: list[str] = []
        refused = relay_jobs.pause_whole_job(job["id"], root, notifier=_make_notifier(sent))
        assert refused["paused"] is False
        assert refused["pause_unsupported_reason"] == "cgroup_v2_not_delegated"
        assert refused["alert_sent"] is True
        assert len(sent) == 1
        assert "nessun cgroup v2 dedicato" in sent[0]
        assert "prosegue in sicurezza" in sent[0]
        assert "flock non dimostra il congelamento" in sent[0]
        assert "1. Pausa cooperativa" in sent[0]
        assert "2. Continuare l'osservazione" in sent[0]
        assert "3. Arresto esplicito" in sent[0]

        assert wrapper.wait(timeout=5.0) == 0
    finally:
        if wrapper.poll() is None:
            wrapper.kill()
            wrapper.wait()
    done = relay_jobs.load(job["id"], root)
    assert done is not None and done["status"] == "succeeded"
    assert "alive-and-done" in Path(done["log"]).read_text(encoding="utf-8")

    # 7. Sanitization strips secrets, absolute paths, private IPs, and Slack markup
    alert = cgroup_pause.format_pause_unsupported_alert_it(
        "job-1",
        "cgroup_v2_not_delegated",
        label="Bearer supersecret /home/alice/secret 192.168.1.42 <@U123> password=hunter2",
        timing={"active_elapsed_s": 12.5, "paused_elapsed_s": 3.0, "unobserved_gap_s": 0.0},
    )
    assert "supersecret" not in alert
    assert "/home/alice" not in alert
    assert "192.168.1.42" not in alert
    assert "hunter2" not in alert
    assert "<@U123>" not in alert
    assert "attivo 12.5s, in pausa 3s, non osservato 0s" in alert


def test_registry_pause_resume_and_run_lock_membership_mode(tmp_path: Path) -> None:
    fake_cg = _FakeCgroupV2(tmp_path)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    run_id = "e" * 32
    fd = run_ownership.lock_run(run_dir)
    assert fd is not None
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True, pass_fds=(fd,))
    foreign = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    os.close(fd)
    try:
        st = os.stat(run_dir / run_ownership.RUN_LOCK)
        lock_target = (st.st_dev, st.st_ino)
        handle = fake_cg.create_leaf_with_files(run_id, controller_pids=(os.getpid(),))
        ok, err = registry.enroll_tool_cgroup(handle, child.pid)
        assert ok is True and err is None
        run_timing.write_timing(
            run_dir,
            run_id,
            {
                "active_elapsed_s": 5.0,
                "paused_elapsed_s": 0.0,
                "unobserved_gap_s": 0.0,
                "started_at": "2026-12-31T09:00:00Z",
                "last_observed_at": "2026-12-31T09:00:05Z",
                "ended_at": None,
                "run_started_mono": time.monotonic() - 5.0,
                "run_boot_id": cgroup_pause.current_boot_id(),
            },
        )

        # Foreign process without FLOCK refused even though child holds FLOCK
        (handle.leaf_path / "cgroup.procs").write_text(f"{child.pid}\n{foreign.pid}\n", encoding="ascii")
        sent: list[str] = []
        refused = registry.pause_whole_job(
            handle,
            timing_dir=run_dir,
            timing_id=run_id,
            run_lock_target=lock_target,
            notify_sender=lambda text: (sent.append(text) or None),
            confirm_timeout_s=0.2,
            check_proc_cgroup=False,
        )
        assert refused["paused"] is False and refused["pause_unsupported_reason"] == "cgroup_foreign_member"
        assert refused["alert_sent"] is True and len(sent) == 1

        # Only FLOCK-holding child in leaf -> pause and resume succeed and update run_timing sidecar
        (handle.leaf_path / "cgroup.procs").write_text(f"{child.pid}\n", encoding="ascii")
        paused = registry.pause_whole_job(
            handle,
            timing_dir=run_dir,
            timing_id=run_id,
            run_lock_target=lock_target,
            confirm_timeout_s=0.5,
            check_proc_cgroup=False,
        )
        assert paused["paused"] is True and paused["frozen"] == 1 and paused["frozen_confirmed"] is True
        time.sleep(0.2)
        resumed = registry.resume_whole_job(
            handle,
            timing_dir=run_dir,
            timing_id=run_id,
            confirm_timeout_s=0.5,
            check_proc_cgroup=False,
        )
        assert resumed["resumed"] is True and resumed["frozen"] == 0 and resumed["frozen_confirmed"] is True
        assert resumed["paused_elapsed_s"] >= 0.15
        timing = run_timing.read_timing(run_dir, run_id)
        assert timing["paused_elapsed_s"] >= 0.15
        assert timing.get("pause_started_mono") is None

        # handle=None refuses cleanly and emits Italian alert via Notifier
        sent_none: list[str] = []
        res_none = registry.pause_whole_job(
            None,
            job_id="tool-run-1",
            notify_sender=lambda text: (sent_none.append(text) or None),
        )
        assert res_none["paused"] is False
        assert res_none["pause_unsupported_reason"] == "cgroup_v2_not_delegated"
        assert res_none["alert_sent"] is True and "prosegue in sicurezza" in sent_none[0]
    finally:
        fake_cg.close()
        _kill_procs(child, foreign)


def test_static_no_forbidden_fallbacks_or_privilege_escalation() -> None:
    source = (REPO_ROOT / "scripts" / "cgroup_pause.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    called_attrs: set[str] = set()
    called_names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                called_attrs.add(node.func.attr)
            elif isinstance(node.func, ast.Name):
                called_names.add(node.func.id)
    forbidden = {"kill", "killpg", "pidfd_open", "pidfd_send_signal", "Popen", "run", "setuid", "seteuid"}
    assert called_attrs.isdisjoint(forbidden), f"forbidden calls in cgroup_pause.py: {called_attrs & forbidden}"
    assert called_names.isdisjoint(forbidden)
    # Check non-docstring string constants and identifiers for privilege escalation tokens.
    docstring_nodes = {
        node.body[0].value
        for node in ast.walk(tree)
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    code_strings = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in docstring_nodes
    ]
    code_names = [node.id for node in ast.walk(tree) if isinstance(node, ast.Name)]
    for token in ("CAP_SYS_ADMIN", "pkexec", "sudo"):
        assert all(token not in s for s in code_strings)
        assert all(token not in n for n in code_names)
