"""Spec 478: bounded tool runs (wall, memory, disk, output, cancellation) and mesh limit admission."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path
from threading import Event, Timer

import pytest

from app.modules.bluecad.cfd_pipe.mesh_limits import (
    GIB,
    MIB,
    HostReadings,
    MeshLimitError,
    admit_mesh_limits,
    pre_launch_cell_refusals,
    read_host,
    run_limits,
)
from app.modules.bluecad.registry import RunLimits, _shared_once_bytes, run_tool

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="bounded runs need /proc")

# A descendant that ignores SIGTERM and records its pid, so the SIGKILL escalation and the sweep are observable.
_STUBBORN_CHILD = (
    "import subprocess, sys\n"
    "subprocess.Popen([sys.executable, '-c', \"import os, signal, sys, time; "
    "signal.signal(signal.SIGTERM, signal.SIG_IGN); open(sys.argv[1], 'w').write(str(os.getpid())); "
    "time.sleep(120)\", sys.argv[1]])\n"
    # The limit must fire only once the child ignores SIGTERM, or the escalation would pass vacuously.
    "while not (os.path.exists(sys.argv[1]) and open(sys.argv[1]).read()):\n"
    "    time.sleep(0.01)\n"
)


def _tool(tmp_path: Path, body: str) -> Path:
    exe = tmp_path / "tool.py"
    exe.write_text(f"#!{sys.executable}\nimport os, sys, time\n{body}\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    registry = tmp_path / "registry.yaml"
    registry.write_text(json.dumps({"registry_version": "bluecad_tool_registry_v0_1", "tools": [{
        "id": "fake", "kind": "mesher", "integration_mode": "subprocess", "version_pin": "1.0",
        "license": {"spdx": "MIT", "boundary": "B", "verified_date": "2026-12-09"}, "enabled": True,
        "entrypoint": str(exe), "binary_sha256": hashlib.sha256(exe.read_bytes()).hexdigest(),
        "provenance_url": "https://example.invalid/fake", "capabilities": ["mesh"], "health_check": f"{exe} health",
    }]}), encoding="utf-8")
    return registry


def _limits(case: Path, **overrides) -> RunLimits:
    values = {"wall_seconds": 30.0, "memory_bytes": 2 * GIB, "disk_bytes": 64 * MIB, "output_bytes": MIB,
              "disk_path": case, "memory_poll_seconds": 0.05, "disk_poll_seconds": 0.05, "term_grace_seconds": 0.5}
    return RunLimits(**(values | overrides))


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def _wait_pid(pidfile: Path) -> int:
    deadline = time.monotonic() + 10
    while not pidfile.exists() or not pidfile.read_text():
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return int(pidfile.read_text())


def test_normal_run_reports_usage_and_no_limit(tmp_path: Path) -> None:
    case = tmp_path / "case"
    case.mkdir()
    registry = _tool(tmp_path, "open('case/out', 'w').write('x' * 1000)\nprint('done')\nprint('err', file=sys.stderr)\nprint('last', end='')")
    lines: list[str] = []
    result = run_tool("fake", [], tmp_path, 30, registry, limits=_limits(case), on_stdout=lines.append)
    assert (result.returncode, result.code, result.limit, result.survivors) == (0, None, None, ())
    assert result.usage["output_open"] is False
    assert result.stdout == "done\nlast" and result.stderr == "err\n" and lines == ["done\n", "last"]
    assert result.usage["peak_disk_bytes"] == 1000 and result.usage["output_bytes"] == len("done\nerr\nlast")


def test_cancel_escalates_to_sigkill_and_leaves_no_descendant(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    registry = _tool(tmp_path, _STUBBORN_CHILD + "time.sleep(120)")
    cancel = Event()
    timer = Timer(0.5, cancel.set)
    timer.start()
    try:
        result = run_tool("fake", [str(pidfile)], tmp_path, 30, registry, cancel=cancel, limits=_limits(tmp_path, wall_seconds=3.0))
    finally:
        timer.cancel()
    assert (result.returncode, result.code, result.timed_out) == (130, "CANCELLED", False)
    assert result.survivors == () and not _alive(_wait_pid(pidfile))


def test_a_session_member_that_left_the_group_is_stopped_on_cancel(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    body = (
        "import subprocess\n"
        "subprocess.Popen([sys.executable, '-c', \"import os, sys, time; os.setpgid(0, 0); "
        "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(120)\", sys.argv[1]])\n"
        "while not (os.path.exists(sys.argv[1]) and open(sys.argv[1]).read()):\n"
        "    time.sleep(0.01)\n"
        "time.sleep(120)"
    )
    registry = _tool(tmp_path, body)
    cancel = Event()
    timer = Timer(0.5, cancel.set)
    timer.start()
    started = time.monotonic()
    try:
        result = run_tool("fake", [str(pidfile)], tmp_path, 30, registry, cancel=cancel, limits=_limits(tmp_path, wall_seconds=3.0))
    finally:
        timer.cancel()
    assert result.code == "CANCELLED" and result.survivors == () and not _alive(_wait_pid(pidfile))
    assert result.usage["output_open"] is False and time.monotonic() - started < 10


def test_timeout_argument_warns_without_killing(tmp_path: Path) -> None:
    registry = _tool(tmp_path, "time.sleep(0.6)\nprint('alive')")
    warnings: list[tuple[float, float]] = []
    result = run_tool(
        "fake", [], tmp_path, 0.2, registry, limits=_limits(tmp_path),
        on_wall_warning=lambda threshold, elapsed: warnings.append((threshold, elapsed)),
    )
    assert result.returncode == 0 and result.timed_out is False and result.limit is None
    assert "alive" in result.stdout
    assert len(warnings) == 1 and warnings[0][0] == 0.2 and warnings[0][1] >= 0.2
    assert result.usage["wall_warning_emitted"] is True


def test_memory_limit_sums_the_whole_session(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    # The leader stays small; a descendant allocates and touches 200 MiB.
    body = (
        "import subprocess\n"
        "subprocess.Popen([sys.executable, '-c', \"import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); "
        "b = b'x' * (200 * 1024 * 1024); time.sleep(120)\", sys.argv[1]])\n"
        "time.sleep(120)"
    )
    registry = _tool(tmp_path, body)
    result = run_tool("fake", [str(pidfile)], tmp_path, 30, registry, limits=_limits(tmp_path, memory_bytes=100 * MIB))
    assert (result.returncode, result.code) == (137, "LIMIT")
    assert result.limit["name"] == "memory_bytes" and result.limit["measured"] > 100 * MIB
    assert result.usage["peak_memory_bytes"] == result.limit["measured"]
    assert result.survivors == () and not _alive(_wait_pid(pidfile))


def test_a_rank_in_a_session_of_its_own_is_measured_and_stopped(tmp_path: Path) -> None:
    pidfile = tmp_path / "rank.pid"
    # Like an MPI launcher: launcher -> proxy in a new session -> rank in another new session.
    rank = ("import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); "
            "b = b'x' * (200 * 1024 * 1024); time.sleep(120)")
    proxy = ("import subprocess, sys, time; "
             "subprocess.Popen([sys.executable, '-c', sys.argv[2], sys.argv[1]], start_new_session=True); time.sleep(120)")
    body = (f"import subprocess\nsubprocess.Popen([sys.executable, '-c', {proxy!r}, sys.argv[1], {rank!r}], "
            "start_new_session=True)\ntime.sleep(120)")
    registry = _tool(tmp_path, body)
    result = run_tool("fake", [str(pidfile)], tmp_path, 30, registry, limits=_limits(tmp_path, memory_bytes=100 * MIB))
    assert result.code == "LIMIT" and result.limit["name"] == "memory_bytes" and result.limit["measured"] > 100 * MIB
    assert result.usage["peak_memory_bytes"] == result.limit["measured"]
    assert result.survivors == () and result.usage["output_open"] is False and not _alive(_wait_pid(pidfile))


def test_memory_shared_between_ranks_counts_once(tmp_path: Path) -> None:
    # Four forked children read the same 100 MiB: about 500 MiB by resident size, about 100 MiB in fact.
    body = ("b = b'x' * (100 * 1024 * 1024)\nfor _ in range(4):\n    if os.fork() == 0:\n"
            "        b.count(b'y')\n        time.sleep(2)\n        os._exit(0)\ntime.sleep(2.5)")
    registry = _tool(tmp_path, body)
    result = run_tool("fake", [], tmp_path, 30, registry, limits=_limits(tmp_path, memory_bytes=250 * MIB))
    assert (result.returncode, result.code) == (0, None)
    assert 100 * MIB < result.usage["peak_memory_bytes"] <= 250 * MIB


def test_a_process_that_ended_since_the_read_uses_no_memory() -> None:
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    assert _shared_once_bytes({child.pid: ("R", 500 * MIB)}) == 0
    assert 0 < _shared_once_bytes({os.getpid(): ("R", 0)})


def test_disk_limit_on_case_directory_growth(tmp_path: Path) -> None:
    case = tmp_path / "case"
    case.mkdir()
    # Many small files: the per-file backstop never fires, the polled directory size does.
    registry = _tool(tmp_path, "for i in range(400):\n    open(f'case/f{i}', 'wb').write(b'x' * 65536)\n    time.sleep(0.005)\ntime.sleep(120)")
    result = run_tool("fake", [], tmp_path, 30, registry, limits=_limits(case, disk_bytes=2 * MIB))
    assert result.code == "LIMIT" and result.limit["name"] == "disk_bytes" and result.limit["measured"] >= 2 * MIB


def test_disk_limit_per_file_backstop(tmp_path: Path) -> None:
    case = tmp_path / "case"
    case.mkdir()
    registry = _tool(tmp_path, "open('case/big', 'wb').write(b'x' * (8 * 1024 * 1024))\ntime.sleep(120)")
    result = run_tool("fake", [], tmp_path, 30, registry,
                      limits=_limits(case, disk_bytes=2 * MIB, disk_poll_seconds=60.0))
    assert result.code == "LIMIT" and result.limit["name"] == "disk_bytes"
    assert (case / "big").stat().st_size <= 2 * MIB


def test_output_limit_stops_capture_and_the_run(tmp_path: Path) -> None:
    registry = _tool(tmp_path, "while True:\n    print('y' * 1000, flush=True)")
    result = run_tool("fake", [], tmp_path, 30, registry, limits=_limits(tmp_path, output_bytes=MIB))
    assert result.code == "LIMIT" and result.limit["name"] == "output_bytes" and result.limit["measured"] > MIB
    assert len(result.stdout.encode()) + len(result.stderr.encode()) <= MIB


def test_cancellation_stops_the_session(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    registry = _tool(tmp_path, _STUBBORN_CHILD + "time.sleep(120)")
    cancel = Event()
    Timer(1.5, cancel.set).start()
    result = run_tool("fake", [str(pidfile)], tmp_path, 30, registry, cancel=cancel, limits=_limits(tmp_path))
    assert (result.returncode, result.code, result.limit) == (130, "CANCELLED", None)
    assert result.survivors == () and not _alive(_wait_pid(pidfile))


def _readings(memory: int = 32 * GIB, free: int = 100 * GIB, total: int = 200 * GIB) -> HostReadings:
    return HostReadings(memory, free, total, "2026-12-09T00:00:00+00:00", "test meminfo", "test disk")


def test_admission_defaults_sources_and_ceilings() -> None:
    admission = admit_mesh_limits(None, None, _readings())
    assert admission.values == {"cell_limit": 2_000_000, "wall_seconds": 3600.0, "memory_bytes": 6 * GIB,
                                "disk_bytes": 2 * GIB, "output_bytes": 8 * MIB}
    assert set(admission.sources.values()) == {"default"}
    assert admission.ceilings["memory_bytes"] == 16 * GIB and admission.ceilings["disk_bytes"] == 80 * GIB
    assert admission.warnings == ()
    edited = admit_mesh_limits({"wall_seconds": 60}, {"wall_seconds": "chat"}, _readings())
    assert edited.values["wall_seconds"] == 60.0 and edited.sources["wall_seconds"] == "chat"


@pytest.mark.parametrize(("values", "sources", "code"), [
    ({"wall_seconds": 60}, None, "LIMIT_SOURCE_INVALID"),
    (None, {"wall_seconds": "user"}, "LIMIT_SOURCE_INVALID"),
    ({"cell_limit": True}, {"cell_limit": "user"}, "LIMIT_NOT_INTEGER"),
    ({"cell_limit": 10.0}, {"cell_limit": "user"}, "LIMIT_NOT_INTEGER"),
    ({"wall_seconds": float("nan")}, {"wall_seconds": "user"}, "LIMIT_NOT_FINITE"),
    ({"wall_seconds": 10**400}, {"wall_seconds": "user"}, "LIMIT_NOT_FINITE"),
    ({"wall_seconds": 9}, {"wall_seconds": "user"}, "LIMIT_OUT_OF_BOUNDS"),
    ({"output_bytes": 257 * MIB}, {"output_bytes": "user"}, "LIMIT_OUT_OF_BOUNDS"),
    ({"memory_bytes": 17 * GIB}, {"memory_bytes": "local_model"}, "LIMIT_ABOVE_HOST_CEILING"),
    ({"shell": "rm"}, {"shell": "user"}, "LIMIT_UNKNOWN"),
])
def test_admission_refuses_invalid_values(values, sources, code) -> None:
    with pytest.raises(MeshLimitError) as raised:
        admit_mesh_limits(values, sources, _readings())
    assert raised.value.code == code


def test_default_above_a_small_host_ceiling_refuses_instead_of_lowering() -> None:
    with pytest.raises(MeshLimitError) as raised:
        admit_mesh_limits(None, None, _readings(memory=8 * GIB), admitted_memory_bytes=GIB)
    assert raised.value.code == "LIMIT_ABOVE_HOST_CEILING" and raised.value.field == "memory_bytes"


def test_estimate_warning_and_pre_launch_cell_refusals(tmp_path: Path) -> None:
    admission = admit_mesh_limits({"cell_limit": 3_000_000}, {"cell_limit": "user"}, _readings())
    assert len(admission.warnings) == 1 and "memory limit" in admission.warnings[0]
    assert pre_launch_cell_refusals(admission, 3840, 2_000_000) == []
    assert len(pre_launch_cell_refusals(admission, 3_000_001, 4_000_000)) == 2
    limits = run_limits(admission, tmp_path, remaining_wall_seconds=100.0)
    assert (limits.wall_seconds, limits.memory_bytes, limits.disk_path) == (100.0, 6 * GIB, tmp_path)


def test_read_host_reads_meminfo_and_disk(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 100 kB\nMemAvailable:    2048 kB\n", encoding="utf-8")
    readings = read_host(tmp_path, meminfo)
    assert readings.available_memory_bytes == 2048 * 1024 and readings.disk_total_bytes > 0
    meminfo.write_text("MemTotal: 100 kB\n", encoding="utf-8")
    with pytest.raises(MeshLimitError):
        read_host(tmp_path, meminfo)
