"""Bounded serial solver step after an accepted, registry-checked pipe mesh.

This is a low-level execution result. A study owner must still persist the run,
stream live events, check probes and fields, and qualify it before publication.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from collections import deque
from collections.abc import Callable
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.core.paths import cfd_archive_root
from app.modules.bluecad.cfd_pipe.casegen import MANIFEST_NAME, MAX_PROCESSORS, control_dict, mesh_plan
from app.modules.bluecad.cfd_pipe.contract import PipeStudyContract, contract_digest
from app.modules.bluecad.cfd_pipe.mesh_execution import MeshExecution
from app.modules.bluecad.cfd_pipe.residuals import (
    IterationResiduals,
    LogParseError,
    ResidualStream,
    converged,
    required_fields,
)
from app.modules.bluecad.registry import RunLimits, ToolRegistryError, resolve_tool, run_tool

_PROCESSOR_RE = re.compile(r"^processor[0-9]+$")

PARALLEL_TOOLS = ("openfoam_decomposepar", "openfoam_mpiexec", "openfoam_reconstructpar")
PARALLEL_STEP_TIMEOUT_S = 600
CONVERGED_WINDOW = 5  # iterations in a row with every residual under the target
# Asked later than the verdict needs: a residual that still swings around the target goes on instead of ending unusable.
STOP_WINDOW = 2 * CONVERGED_WINDOW
# conda-forge openfoam-2412 links its binaries with RPATH .../lib/sys-mpich, which the package does not ship, so they
# fall back to lib/dummy/libPstream.so and abort under MPI. Ranks preload the shipped MPICH Pstream instead.
_MPI_PSTREAM = Path("lib") / "mpich-3.3" / "libPstream.so"


def mpi_solver_args(solver: dict, processors: int, case: Path) -> list[str]:
    """mpiexec arguments running the pinned simpleFoam entrypoint on ``processors`` ranks of ``case``."""
    pstream = Path(solver["entrypoint"]).resolve().parent.parent / _MPI_PSTREAM
    return ["-genv", "LD_PRELOAD", str(pstream), "-genv", "WM_PROJECT_VERSION", solver["version_pin"],
            "-np", str(processors), solver["entrypoint"], "-parallel", "-case", str(case)]


class SolverExecution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["finished", "refused"]
    reason: str | None = None
    iterations: list[IterationResiduals] = []
    residual_converged: bool = False
    user_stopped_kept: bool = False
    solver_version: str | None = None


def _case_input_error(contract: PipeStudyContract, case_dir: Path, mesh: MeshExecution, version: str,
                      processors: int = 1) -> str | None:
    if mesh.status != "accepted" or not mesh.check.accepted or mesh.case_manifest is None:
        return "mesh has no accepted check"
    if mesh.check.plan != mesh_plan(contract):
        return "mesh check belongs to a different case"
    manifest_path = case_dir / MANIFEST_NAME
    try:
        recorded = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "case manifest is missing or invalid"
    if recorded != mesh.case_manifest:
        return "case manifest differs from the checked mesh"
    if recorded.get("contract_digest") != contract_digest(contract):
        return "case contract differs from the checked mesh"
    if recorded.get("tool_versions", {}).get("openfoam") != version:
        return "solver version differs from the checked mesh"
    if recorded.get("processors", 1) != processors:
        return "case was prepared for a different number of processors"
    if (case_dir / "simpleFoam.log").exists():
        return "case already has a solver run; retry requires a fresh case"
    for relative, expected in recorded.get("files", {}).items():
        path = (case_dir / relative).resolve()
        if not path.is_relative_to(case_dir) or not path.is_file():
            return f"case input {relative} is missing or outside the case"
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            return f"case input {relative} changed after mesh preparation"
    return None


def drop_processor_copies(case_dir: Path) -> list[str]:
    """Remove ``processor[0-9]*`` only on non-archival paths after symlink-safe directory checks.

    Refuses symlinked ``case_dir`` roots, symlinked or non-directory ``processor[0-9]*`` entries,
    and symlinked time directories; propagates deletion errors instead of swallowing them.
    """
    raw_case = Path(case_dir)
    if raw_case.is_symlink():
        raise OSError("case directory must not be a symlink")
    case_fd = os.open(raw_case, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    removed: list[str] = []
    try:
        with os.scandir(case_fd) as it:
            parts = sorted(entry.name for entry in it if _PROCESSOR_RE.fullmatch(entry.name))
        if not parts:
            return []
        for part in parts:
            part_st = os.lstat(part, dir_fd=case_fd)
            if stat.S_ISLNK(part_st.st_mode):
                raise OSError(f"{part} must not be a symlink")
            if not stat.S_ISDIR(part_st.st_mode):
                raise OSError(f"{part} is not a directory")
            part_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=case_fd)
            try:
                with os.scandir(part_fd) as sub_it:
                    for time_entry in sub_it:
                        t_st = os.lstat(time_entry.name, dir_fd=part_fd)
                        if stat.S_ISLNK(t_st.st_mode):
                            raise OSError(f"{part}/{time_entry.name} must not be a symlink")
                        try:
                            top_st = os.lstat(time_entry.name, dir_fd=case_fd)
                        except FileNotFoundError:
                            return []
                        if stat.S_ISLNK(top_st.st_mode) or not stat.S_ISDIR(top_st.st_mode):
                            return []
            finally:
                os.close(part_fd)
        for part in parts:
            shutil.rmtree(part, dir_fd=case_fd)
            removed.append(part)
        return removed
    finally:
        os.close(case_fd)


def _parallel_step(case_dir: Path, tool_id: str, args: list[str], registry_path: Path | None, cancel: Event | None,
                   on_log: Callable[[str, str], None] | None, version: str,
                   keep_last: Event | None = None, limits: RunLimits | None = None) -> SolverExecution | None:
    """Run decomposePar or reconstructPar; a refusal when it did not finish cleanly, otherwise None."""
    live: Callable[[str], None] | None = None
    if on_log is not None or keep_last is not None:
        def live(line: str) -> None:
            if keep_last is not None and keep_last.is_set() and cancel is not None:
                cancel.set()
            if on_log is not None:
                on_log(tool_id, line)
    kwargs: dict[str, Any] = {"on_stdout": live} if live is not None else {}
    if limits is not None:
        kwargs["limits"] = limits
    result = run_tool(tool_id, args, case_dir, timeout=PARALLEL_STEP_TIMEOUT_S, registry_path=registry_path,
                      cancel=cancel, **kwargs)
    (case_dir / f"{tool_id.removeprefix('openfoam_')}.log").write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.limit is not None or result.returncode != 0:
        return SolverExecution(status="refused", reason=f"{tool_id}: {result.code or f'exit_{result.returncode}'}",
                               solver_version=version)
    return None


def _ask_safe_stop(contract: PipeStudyContract, case_dir: Path) -> bool:
    """The solver re-reads controlDict between iterations: it writes the fields and ends cleanly.

    OpenFOAM ignores a file whose time is within ``fileModificationSkew`` (10 s) of the one it read,
    so the rewrite is dated later. Returns True if the rewrite succeeded, False otherwise.
    """
    path = case_dir / "system" / "controlDict"
    rewrite = path.with_suffix(".stop")
    try:
        rewrite.write_text(control_dict(contract, stop_now=True), encoding="utf-8")
        later = path.stat().st_mtime + 3600
        os.utime(rewrite, (later, later))
        rewrite.replace(path)
        return True
    except OSError:
        rewrite.unlink(missing_ok=True)
        return False


def execute_serial_solver(
    contract: PipeStudyContract, case_dir: Path, mesh: MeshExecution, *,
    registry_path: Path | None = None, cancel: Event | None = None,
    keep_last: Event | None = None,
    on_residual: Callable[[IterationResiduals], None] | None = None,
    on_log: Callable[[str, str], None] | None = None,
    limits: RunLimits | None = None,
) -> SolverExecution:
    """Run pinned simpleFoam only for the exact case whose mesh was accepted."""
    return execute_solver(contract, case_dir, mesh, 1, registry_path=registry_path, cancel=cancel,
                          keep_last=keep_last, on_residual=on_residual, on_log=on_log, limits=limits)


def execute_solver(
    contract: PipeStudyContract, case_dir: Path, mesh: MeshExecution, processors: int, *,
    registry_path: Path | None = None, cancel: Event | None = None,
    keep_last: Event | None = None,
    on_residual: Callable[[IterationResiduals], None] | None = None,
    on_log: Callable[[str, str], None] | None = None,
    limits: RunLimits | None = None,
) -> SolverExecution:
    """Run pinned simpleFoam (serial, or decomposePar + mpiexec + reconstructPar) on the exact accepted case."""
    case_dir = Path(case_dir).resolve()
    solver = resolve_tool("openfoam_simplefoam", registry_path)
    version = solver["version_pin"]
    if not 1 <= processors <= MAX_PROCESSORS:
        return SolverExecution(status="refused", reason=f"processors must be 1 to {MAX_PROCESSORS}",
                               solver_version=version)
    reason = _case_input_error(contract, case_dir, mesh, version, processors)
    if reason:
        return SolverExecution(status="refused", reason=reason, solver_version=version)
    if (cancel is not None and cancel.is_set()) or (keep_last is not None and keep_last.is_set()):
        return SolverExecution(status="refused", reason="CANCELLED", solver_version=version)
    solver_tool, solver_args = "openfoam_simplefoam", ["-case", str(case_dir)]
    if processors > 1:
        try:
            for tool_id in PARALLEL_TOOLS:
                resolve_tool(tool_id, registry_path)
        except ToolRegistryError as exc:
            return SolverExecution(status="refused", reason=f"parallel tool unavailable: {exc}",
                                   solver_version=version)
        solver_tool, solver_args = "openfoam_mpiexec", mpi_solver_args(solver, processors, case_dir)
        if not Path(solver_args[2]).is_file():
            return SolverExecution(status="refused", reason="MPI Pstream library is missing",
                                   solver_version=version)
        refusal = _parallel_step(case_dir, "openfoam_decomposepar", ["-case", str(case_dir)], registry_path, cancel,
                                 on_log, version, keep_last=keep_last, limits=limits)
        if refusal is not None:
            return refusal
        if keep_last is not None and keep_last.is_set():
            return SolverExecution(status="refused", reason="CANCELLED", solver_version=version)
    live_stream = ResidualStream()
    live_parse_failed = stop_rewritten = auto_stop_attempted = user_stop_attempted = user_stopped_kept = False
    recent: deque[IterationResiduals] = deque(maxlen=STOP_WINDOW)
    fields = required_fields(("k", "omega") if contract.turbulence_model == "kOmegaSST" else
                             ("k", "epsilon") if contract.turbulence_model == "kEpsilon" else ())
    stop_lock = Lock()
    solver_exited = False
    solver_done = Event()

    def _try_keep_last_stop() -> None:
        nonlocal stop_rewritten, user_stop_attempted, user_stopped_kept
        with stop_lock:
            if (
                solver_exited
                or live_stream.solver_reported_end
                or stop_rewritten
                or user_stop_attempted
                or keep_last is None
                or not keep_last.is_set()
            ):
                return
            user_stop_attempted = True
            if _ask_safe_stop(contract, case_dir):
                stop_rewritten = True
                user_stopped_kept = True
            elif on_log is not None:
                on_log(solver_tool, "warning: failed to rewrite controlDict for cooperative stop; continuing to natural end")

    def _try_auto_stop() -> None:
        nonlocal stop_rewritten, auto_stop_attempted
        with stop_lock:
            if solver_exited or live_stream.solver_reported_end or stop_rewritten or auto_stop_attempted:
                return
            auto_stop_attempted = True
            if _ask_safe_stop(contract, case_dir):
                stop_rewritten = True

    def forward(chunk: str) -> None:
        nonlocal live_parse_failed
        _try_keep_last_stop()
        if live_parse_failed:
            return
        try:
            with stop_lock:
                rows = live_stream.feed(chunk)
        except LogParseError:
            # Keep the process log for the final fail-closed parse and diagnosis.
            live_parse_failed = True
            return
        for row in rows:
            if on_residual is not None:
                on_residual(row)
            recent.append(row)
            if not stop_rewritten and not auto_stop_attempted and converged(
                recent, fields, contract.solver.residual_target, window=STOP_WINDOW
            ):
                _try_auto_stop()

    watcher: Thread | None = None
    if keep_last is not None:
        def _watch_keep_last() -> None:
            while not solver_done.is_set():
                if keep_last.wait(timeout=0.02):
                    _try_keep_last_stop()
                    return

        watcher = Thread(target=_watch_keep_last, daemon=True)
        watcher.start()
    try:
        solver_kwargs: dict[str, Any] = {"on_stdout": forward}
        if limits is not None:
            solver_kwargs["limits"] = limits
        result = run_tool(solver_tool, solver_args, case_dir,
                          timeout=contract.solver.wall_time_limit_s, registry_path=registry_path, cancel=cancel,
                          **solver_kwargs)
    finally:
        with stop_lock:
            solver_exited = True
        solver_done.set()
        if watcher is not None:
            watcher.join()
    log = result.stdout + result.stderr
    (case_dir / "simpleFoam.log").write_text(log, encoding="utf-8")
    stream = ResidualStream()
    try:
        rows = stream.feed(log)
        rows.extend(stream.close())
    except LogParseError:
        return SolverExecution(status="refused", reason="solver residual log is invalid", solver_version=version)
    if result.returncode != 0:
        return SolverExecution(status="refused", reason=result.code or f"exit_{result.returncode}",
                               iterations=rows, solver_version=version)
    if stream.fatal:
        return SolverExecution(status="refused", reason="solver reported a fatal error",
                               iterations=rows, solver_version=version)
    if not rows or not stream.solver_reported_end:
        return SolverExecution(status="refused", reason="solver log has no completed end",
                               iterations=rows, solver_version=version)
    if processors > 1:
        refusal = _parallel_step(case_dir, "openfoam_reconstructpar", ["-latestTime", "-case", str(case_dir)],
                                 registry_path, cancel, on_log, version, limits=limits)
        if refusal is not None:
            return refusal.model_copy(update={"iterations": rows})
        # When archival is configured, keep processor[0-9]* until verified archive cleanup runs.
        if cfd_archive_root() is None:
            drop_processor_copies(case_dir)
    kept_stop = user_stopped_kept and max(row.iteration for row in rows) < contract.solver.max_iterations
    passed = False if kept_stop else converged(rows, fields, contract.solver.residual_target, window=CONVERGED_WINDOW)
    return SolverExecution(status="finished", iterations=rows, residual_converged=passed,
                           user_stopped_kept=kept_stop, solver_version=version)
