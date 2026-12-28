"""Spec 518: real harmless tools for the CFD run store, and a second backend process that uses them.

Run as ``python -m tests.cfd_backend_518 <mode> <workdir>`` it is another backend on the data root of the
environment: it starts a run, prints one JSON line and then waits to be killed. In mode ``contend`` it instead
sends one start when told to, over its standard input, and ends.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.bluecad.registry import run_tool

BACKEND = Path(__file__).resolve().parents[1]

# The tool starts a child in a session of its own, which keeps the descriptors it inherited, then stays or exits.
TOOL = """
import os, sys, time
if os.fork() == 0:
    os.setsid()
    null = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1, 2):
        os.dup2(null, stream)
    with open(sys.argv[1] + ".tmp", "w") as out:
        out.write(str(os.getpid()))
    os.replace(sys.argv[1] + ".tmp", sys.argv[1])
    time.sleep(120)
    os._exit(0)
while not os.path.exists(sys.argv[1]):
    time.sleep(0.01)
if sys.argv[2] == "stay":
    time.sleep(120)
"""


def registry(workdir: Path) -> Path:
    path = workdir / "registry.json"
    path.write_text(json.dumps({"registry_version": "bluecad_tool_registry_v0_1", "tools": [{
        "id": "fake", "kind": "mesher", "integration_mode": "subprocess", "version_pin": "1",
        "license": {"spdx": "MIT", "boundary": "B", "verified_date": "2026-07-03"}, "enabled": True,
        "entrypoint": sys.executable, "binary_sha256": hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest(),
        "provenance_url": "https://example.invalid/fake", "capabilities": ["echo"], "health_check": None,
    }]}), encoding="utf-8")
    return path


def run_forking_tool(workdir: Path, cwd: Path, mode: str, cancel=None):
    return run_tool("fake", ["-c", TOOL, str(workdir / "child.pid"), mode], cwd, 90, registry(workdir), cancel=cancel)


def meshed() -> SnappyMeshExecution:
    return SnappyMeshExecution(status="meshed", settings={"values": {}}, limits={"values": {}}, cells=1)


def fake_mesh(set_attribute, run) -> None:
    """Replace admission and meshing of the run store; ``run(case_dir, cancel)`` is the meshing."""
    set_attribute(case_runs, "read_host", lambda _root: None)
    set_attribute(case_runs, "admit_mesh_setup", lambda *_a: SimpleNamespace(
        region=None, settings=None, limits=None, location_point=None, bands=None))

    def execute(_region, _settings, _limits, case_dir, *, cancel=None, **_kwargs):
        run(case_dir, cancel)
        return meshed()

    set_attribute(case_runs, "run_snappy_mesh", execute)


def start(component_id: str = "part-a") -> dict:
    return case_runs.start_mesh_run("ws-518", component_id, {}, "sha256:setup", "sha256:candidate", {})


def alive(pid: int) -> bool:
    try:
        raw = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return False
    return raw[raw.rfind(b")") + 2:].split()[0] != b"Z"


def wait_for(condition, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while not (value := condition()):
        if time.monotonic() > deadline:
            raise AssertionError("condition was not met in time")
        time.sleep(0.02)
    return value


def spawn(mode: str, workdir: Path) -> tuple[subprocess.Popen, dict]:
    process = subprocess.Popen([sys.executable, "-m", "tests.cfd_backend_518", mode, str(workdir)], cwd=BACKEND,
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, env=os.environ.copy())
    assert process.stdout is not None
    line = process.stdout.readline()
    assert line, f"the other backend ended with {process.wait()}"
    return process, json.loads(line)


def kill(process: subprocess.Popen) -> None:
    process.kill()
    process.wait()
    if process.stdout is not None:
        process.stdout.close()


def _tool_backend(workdir: Path) -> dict:
    fake_mesh(setattr, lambda case_dir, cancel: run_forking_tool(workdir, case_dir, "stay", cancel))
    record = start()
    wait_for((workdir / "child.pid").is_file)
    return {"run_id": record["run_id"], "child": int((workdir / "child.pid").read_text())}


if __name__ == "__main__":
    mode, work = sys.argv[1], Path(sys.argv[2])
    if mode == "contend":
        from tests.test_518_fluid_start import fluid_contender

        fluid_contender()
        sys.exit(0)
    if mode == "tool":
        print(json.dumps(_tool_backend(work)), flush=True)
    else:
        from tests.test_518_fluid_start import fluid_backend

        fluid_backend()
    time.sleep(120)
