"""Fail-closed execution of the FreeCAD FEM worker (spec 503).

The worker runs under the one hash-pinned FreeCAD runtime of Spec 327/492 (`_configured_runtime`), in its own
Linux process session under `RunLimits`, so a timeout kills the worker and the solver and mesher it started;
the worker does the same itself when the backend dies (its stdin pipe closes).
`ccx` and `gmsh` come from the existing hash-pinned registry entries. Nothing here accepts free text for
the worker: the job is data built from validated settings.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from typing import Any

from app.core.paths import build_paths
from app.modules.bluecad import freecad_bridge
from app.modules.bluecad.cfd_pipe.mesh_limits import MIB, MeshLimitError, host_ceilings, read_host
from app.modules.bluecad.freecad_fem import settings as fem
from app.modules.bluecad.registry import RunLimits, ToolRegistryError, _run_limited, resolve_tool

WORKER_SCRIPT = Path(__file__).resolve().parents[4] / "workers" / "freecad_fem_worker.py"
PART_FILE = "part.FCStd"
ANALYSIS_NAME = "analysis.FCStd"
JOB_FILE = "job.json"
RESULT_FILE = "result.json"
LOG_FILE = "worker.log"
TMP_DIR = "tmp"
MAX_RESULT_BYTES = 16 * MIB
MAX_MEMORY_BYTES = 16 * 1024 * MIB
MAX_DISK_BYTES = 8 * 1024 * MIB
OUTPUT_BYTES = 8 * MIB
TOOLS = {"ccx": "calculix", "gmsh": "gmsh"}
# FreeCAD copies the material name into the CalculiX deck, so the user's text never reaches the job.
JOB_MATERIAL_NAME = "JarvisMaterial"
JOB_MATERIAL_VALUES = ("youngs_modulus_mpa", "poisson_ratio", "density_tonne_mm3")

_RUNTIME_CODES = {
    "FREECAD_BRIDGE_UNAVAILABLE": "FREECAD_FEM_RUNTIME_UNAVAILABLE",
    "FREECAD_BRIDGE_DIGEST_UNCONFIGURED": "FREECAD_FEM_RUNTIME_UNAVAILABLE",
    "FREECAD_BRIDGE_DIGEST_MISMATCH": "FREECAD_FEM_RUNTIME_HASH_MISMATCH",
}


class FemExecutionError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 409, detail: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status_code = status_code
        self.detail = detail or {}


def worker_sha256() -> str:
    return hashlib.sha256(WORKER_SCRIPT.read_bytes()).hexdigest()


def resolve_runtime() -> tuple[Path, str]:
    """The configured FreeCAD runtime, or a typed refusal: absent, hash-mismatched, or a Windows runtime."""
    path, digest, reason = freecad_bridge._configured_runtime()
    if reason or path is None:
        code = _RUNTIME_CODES.get(reason or "", "FREECAD_FEM_RUNTIME_UNAVAILABLE")
        raise FemExecutionError(code, "Il collegamento a FreeCAD non è configurato o non è valido.", 409, {"reason": reason})
    if path.suffix.lower() == ".exe":
        raise FemExecutionError(
            "FREECAD_FEM_RUNTIME_UNSUPPORTED",
            "Questa analisi richiede un FreeCAD Linux: il runtime Windows non può essere vincolato per hash né limitato da WSL.",
        )
    return path, digest


def resolve_tools() -> dict[str, dict[str, Any]]:
    """ccx and gmsh through the registry; absent, disabled or hash-mismatched fails the run before it starts."""
    tools: dict[str, dict[str, Any]] = {}
    for name, tool_id in TOOLS.items():
        try:
            entry = resolve_tool(tool_id)
        except ToolRegistryError as exc:
            code = "FREECAD_FEM_TOOL_HASH_MISMATCH" if exc.code == "TOOL_HASH_MISMATCH" else "FREECAD_FEM_TOOL_UNAVAILABLE"
            raise FemExecutionError(code, f"{name} non è disponibile nel registro degli strumenti.", 409,
                                    {"tool": name, "registry_code": exc.code}) from exc
        tools[name] = {"path": entry["entrypoint"], "version": entry["version_pin"], "sha256": str(entry["binary_sha256"]).lower()}
    return tools


def build_job(
    operation: str,
    *,
    object_name: str | None,
    overrides: list[dict[str, str]],
    setup_values: dict[str, Any] | None = None,
    material: dict[str, Any] | None = None,
    tools: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Data-only job in FreeCAD units (mm, N, MPa, tonne/mm^3, gravity in mm/s^2). No free text, no host path but the tools'."""
    job: dict[str, Any] = {
        "operation": operation,
        "part": PART_FILE,
        "object_name": object_name,
        "parameter_overrides": [{"alias": o["alias"], "expression": o["expression"], "source": o.get("source", "user")} for o in overrides],
        "contract_properties": {kind: list(props) for kind, props in fem.CONTRACT_PROPERTIES.items()},
    }
    if operation == "run":
        values = setup_values or {}
        settings = {name: values[name] for name in values if name not in ("material_id", "solver_timeout_s")}
        settings["gravity_m_s2"] = [fem.m_s2_to_mm_s2(c) for c in values["gravity_m_s2"]]
        job["settings"] = settings
        job["material"] = None if material is None else {"name": JOB_MATERIAL_NAME, **{k: material[k] for k in JOB_MATERIAL_VALUES}}
        job["tools"] = {name: {"path": tool["path"]} for name, tool in (tools or {}).items()}
    return job


def make_limits(run_dir: Path, timeout_s: int) -> RunLimits:
    try:
        ceilings = host_ceilings(read_host(build_paths().data_root))
    except (MeshLimitError, OSError) as exc:
        raise FemExecutionError("FREECAD_FEM_HOST_UNREADABLE", "Memoria e disco dell'host non sono leggibili: nessuna analisi.", 503) from exc
    memory, disk = min(int(ceilings["memory_bytes"]), MAX_MEMORY_BYTES), min(int(ceilings["disk_bytes"]), MAX_DISK_BYTES)
    if memory < 512 * MIB or disk < 256 * MIB:
        raise FemExecutionError("FREECAD_FEM_HOST_RESOURCES", "Memoria o disco liberi insufficienti per l'analisi.", 503,
                                {"memory_bytes": memory, "disk_bytes": disk})
    return RunLimits(wall_seconds=float(timeout_s), memory_bytes=memory, disk_bytes=disk, output_bytes=OUTPUT_BYTES, disk_path=run_dir)


def _env(run_dir: Path, runtime: Path) -> dict[str, str]:
    profile = run_dir / "profile"
    for name in ("home", "config", "data", "cache"):
        (profile / name).mkdir(parents=True, exist_ok=True)
    # FreeCAD and its tools put scratch files in TMPDIR: inside the run they count against its disk limit.
    (run_dir / TMP_DIR).mkdir(exist_ok=True)
    # The official Linux bundle's Python does not find FreeCAD by itself: its modules sit in ../lib.
    lib = runtime.resolve().parent.parent / "lib"
    return {
        **({"PYTHONPATH": str(lib)} if (lib / "FreeCAD.so").is_file() else {}),
        "PATH": os.environ.get("PATH", ""),
        "TMPDIR": str(run_dir / TMP_DIR),
        "HOME": str(profile / "home"),
        "XDG_CONFIG_HOME": str(profile / "config"),
        "XDG_DATA_HOME": str(profile / "data"),
        "XDG_CACHE_HOME": str(profile / "cache"),
        "QT_QPA_PLATFORM": "offscreen",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONIOENCODING": "utf-8",
        "OMP_NUM_THREADS": "1",
        "JARVIS_FEM_LIFELINE": "stdin",
    }


def run_worker(operation: str, run_dir: Path, job: dict[str, Any], limits: RunLimits, runtime: Path) -> dict[str, Any]:
    """One worker call: write job.json, run the fixed script in its own session, return the parsed result.json."""
    (run_dir / JOB_FILE).write_text(json.dumps(job, sort_keys=True), encoding="utf-8")
    result_path = run_dir / RESULT_FILE
    result_path.unlink(missing_ok=True)
    command = [str(runtime), str(WORKER_SCRIPT), operation, JOB_FILE, RESULT_FILE]
    try:
        done = _run_limited(command, run_dir, _env(run_dir, runtime), limits, None, None, lifeline=True)
    except (OSError, ToolRegistryError) as exc:
        raise FemExecutionError("FREECAD_FEM_RUNTIME_UNAVAILABLE", "FreeCAD non è partito.", 502) from exc
    finally:
        shutil.rmtree(run_dir / TMP_DIR, ignore_errors=True)
    log = (done.stdout or "") + (("\n" + done.stderr) if done.stderr else "")
    with (run_dir / LOG_FILE).open("a", encoding="utf-8") as handle:
        handle.write(f"--- {operation} ---\n{log}\n")
    detail = {"limit": done.limit, "usage": done.usage, "survivors": list(done.survivors)}
    if done.timed_out:
        raise FemExecutionError("FREECAD_FEM_TIMEOUT", "L'analisi ha superato il tempo massimo ed è stata interrotta.", 504, detail)
    if done.code == "LIMIT":
        raise FemExecutionError("FREECAD_FEM_LIMIT", "L'analisi ha superato un limite di risorse ed è stata interrotta.", 507, detail)
    result = _read_result(result_path)
    if result is None or (result["ok"] and done.returncode != 0):
        raise FemExecutionError("FREECAD_FEM_WORKER_PROTOCOL_ERROR", "Il worker non ha prodotto un risultato valido.", 502,
                                {**detail, "returncode": done.returncode})
    result["_log"] = log
    result["_usage"] = done.usage
    return result


def _read_result(path: Path) -> dict[str, Any] | None:
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > MAX_RESULT_BYTES:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict) or not isinstance(value.get("ok"), bool):
        return None
    if not value["ok"]:
        error = value.get("error")
        if not isinstance(error, dict) or not isinstance(error.get("code"), str):
            return None
    return value
