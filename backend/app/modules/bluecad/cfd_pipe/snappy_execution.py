"""Bounded generic mesh run: surfaceCheck, blockMesh, surfaceFeatureExtract, snappyHexMesh, checkMesh (spec 478).

The caller supplies a checked region, admitted settings and limits, and a fresh case
directory. Every tool runs under the shared run limits with wall time counted from the
first tool start. The snapped mesh is taken from time ``FINAL_TIME`` only after the
spec's final mesh selection conditions hold, because ``checkMesh`` silently falls back to
the nearest time. A ``meshed`` result also needs the independent reading of the mesh
against the CAD (``mesh_reading``) to agree; it is mesh evidence with its coverage, not a
claim of physical validity.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.modules.bluecad.cfd_pipe.foam_dict import render
from app.modules.bluecad.cfd_pipe.mesh_limits import MeshLimitAdmission, pre_launch_cell_refusals, run_limits
from app.modules.bluecad.cfd_pipe.mesh_location import Point, enclosure_bounds_m, select_location
from app.modules.bluecad.cfd_pipe.mesh_reading import read_mesh_against_cad
from app.modules.bluecad.cfd_pipe.region_mapping import CheckedRegion, RegionMappingError
from app.modules.bluecad.cfd_pipe.snappy_settings import (
    MeshSettingError,
    MeshSettingsAdmission,
    background_cells,
    mesh_dictionaries,
)
from app.modules.bluecad.export import export_cfd_region
from app.modules.bluecad.registry import ToolRegistryError, resolve_tool, run_tool

TOOLS = ("openfoam_surfacecheck", "openfoam_blockmesh", "openfoam_surfacefeatureextract",
         "openfoam_snappyhexmesh", "openfoam_checkmesh")
FINAL_TIME = 2  # castellation and snapping on, layers off, startTime 0 and deltaT 1
POLYMESH_FILES = ("points", "faces", "owner", "neighbour", "boundary")
_CELLS = re.compile(r"^\s*cells:\s+(\d+)\s*$", re.MULTILINE)
_FAILED = re.compile(r"Failed (\d+) mesh checks")
_FAILURE_LINE = re.compile(r"^\s*\*\*\*(.+?)\s*$", re.MULTILINE)
_WRITING = re.compile(r"Writing mesh to time (\S+)")
# -allGeometry diagnostics that are recorded, not refused. Concave cells measured against face
# planes are the split hexes snapping leaves near any curved surface: on the v2412 calibration
# cases every snapped mesh had them while no face exceeded maxConcave and checkMesh without
# -allGeometry reported "Mesh OK.". They are not a meshQualityDict criterion snappy enforces.
FLAGGED_CHECKS = ("Concave cells (using face planes)",)
_PATCH = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]*)\s*\{[^{}]*?\bnFaces\s+(\d+)\s*;", re.MULTILINE)


class SnappyMeshExecution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["meshed", "refused"]
    reasons: tuple[str, ...] = ()
    limit: dict[str, Any] | None = None
    settings: dict[str, Any]
    limits: dict[str, Any]
    location: dict[str, Any] | None = None
    tool_versions: dict[str, str] = {}
    files: dict[str, str] = {}  # case-relative path -> sha256 of every generated input
    tools_run: tuple[str, ...] = ()
    cells: int | None = None
    patch_faces: dict[str, int] = {}
    failed_checks: tuple[str, ...] = ()
    flagged_checks: tuple[str, ...] = ()
    tool_runs: tuple[dict[str, Any], ...] = ()
    polymesh_sha256: dict[str, str] = {}
    coverage: dict[str, Any] = {}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _meshing_only_files() -> dict[str, str]:
    """Run control for the meshing tools only; no field, scheme or solver is used."""
    control = {"application": "snappyHexMesh", "startFrom": "startTime", "startTime": 0, "stopAt": "endTime",
               "endTime": FINAL_TIME, "deltaT": 1, "writeControl": "timeStep", "writeInterval": 1,
               "writeFormat": "ascii", "writePrecision": 12, "timePrecision": 6, "runTimeModifiable": "false"}
    schemes: dict[str, Any] = {key: {} for key in ("ddtSchemes", "gradSchemes", "divSchemes", "laplacianSchemes",
                                   "interpolationSchemes", "snGradSchemes")}
    return {
        "system/controlDict": render("dictionary", "system", "controlDict", control),
        "system/fvSchemes": render("dictionary", "system", "fvSchemes", schemes),
        "system/fvSolution": render("dictionary", "system", "fvSolution", {}),
    }


def final_mesh_refusals(case_dir: Path, snappy_log: str) -> list[str]:
    """The spec's final mesh selection conditions, checked before checkMesh may read the case."""
    refusals = []
    if "Finished meshing without any errors" not in snappy_log:
        refusals.append("snappyHexMesh did not report 'Finished meshing without any errors'")
    writes = _WRITING.findall(snappy_log)
    if not writes or writes[-1] != str(FINAL_TIME):
        refusals.append(f"snappyHexMesh last wrote time {writes[-1] if writes else 'none'}, not {FINAL_TIME}")
    missing = [name for name in POLYMESH_FILES if not (case_dir / str(FINAL_TIME) / "polyMesh" / name).is_file()]
    if missing:
        refusals.append(f"{FINAL_TIME}/polyMesh lacks {', '.join(missing)}")
    times = sorted(entry.name for entry in case_dir.iterdir() if entry.is_dir() and _is_number(entry.name))
    extra = [name for name in times if name not in {"1", str(FINAL_TIME)}]
    if extra:
        refusals.append(f"unexpected time directories {', '.join(extra)}")
    return refusals


def _is_number(name: str) -> bool:
    try:
        float(name)
    except ValueError:
        return False
    return True


def run_snappy_mesh(
    region: CheckedRegion, settings: MeshSettingsAdmission, limits: MeshLimitAdmission, case_dir: Path, *,
    location_point: Point | None = None, registry_path: Path | None = None, cancel: Event | None = None,
    on_log: Callable[[str, str], None] | None = None, bands: dict[str, float] | None = None,
) -> SnappyMeshExecution:
    """Generate the case from the mapped region and run the five pinned tools under the run limits."""
    case_dir = Path(case_dir).resolve()
    record: dict[str, Any] = {
        "settings": {"values": settings.values, "sources": settings.sources,
                     "disabled_checks": list(settings.disabled_checks)},
        "limits": {"values": limits.values, "sources": limits.sources, "ceilings": limits.ceilings,
                   "warnings": list(limits.warnings)},
    }
    coverage: dict[str, Any] = {
        "disabled_checks": list(settings.disabled_checks),
        "cell_limit": "checked before launch and on the final mesh; in flight only through memory, disk and wall",
        "independent_cad_reading": "not_run",  # replaced by the reading record once checkMesh passes
    }

    def refused(*reasons: str, **extra: Any) -> SnappyMeshExecution:
        return SnappyMeshExecution(status="refused", reasons=reasons, coverage=coverage, **record, **extra)

    preflight = pre_launch_cell_refusals(limits, background_cells(settings), settings.values["maxGlobalCells"])
    if preflight:
        return refused(*preflight)
    try:
        tools = {tool_id: resolve_tool(tool_id, registry_path) for tool_id in TOOLS}
    except ToolRegistryError as exc:
        return refused(f"{exc.code}: {exc}")
    record["tool_versions"] = {tool_id: tool["version_pin"] for tool_id, tool in tools.items()}
    if len(set(record["tool_versions"].values())) != 1:
        return refused("mesh tools have different OpenFOAM version pins")
    try:
        location = select_location(region, settings, location_point)
    except MeshSettingError as exc:
        return refused(str(exc))
    record["location"] = {"point": list(location.point), "origin": location.origin, "candidate": location.candidate,
                          "clearance_m": location.clearance_m, "required_clearance_m": location.required_clearance_m}
    patches = {role: getattr(region.mapping, role).name for role in region.mapping.roles}
    surfaces = case_dir / "constant" / "triSurface"
    try:
        export_cfd_region(region.mapping, region.enclosure, region.solid, surfaces)
        dictionaries = mesh_dictionaries(settings, patches, *enclosure_bounds_m(region), location.point)
    except (RegionMappingError, MeshSettingError) as exc:
        return refused(str(exc))
    generated = {**{f"system/{name}": text for name, text in dictionaries.items()}, **_meshing_only_files()}
    for relative, text in generated.items():
        (case_dir / relative).parent.mkdir(parents=True, exist_ok=True)
        (case_dir / relative).write_text(text, encoding="utf-8")
    record["files"] = {path.relative_to(case_dir).as_posix(): _sha(path.read_bytes())
                       for path in sorted(case_dir.rglob("*")) if path.is_file()}

    case = ["-case", str(case_dir)]
    steps = [("openfoam_surfacecheck", ["-checkSelfIntersection", str(surfaces / f"{name}.stl")], f"surfaceCheck.{name}.log")
             for name in patches.values()]
    steps += [("openfoam_blockmesh", case, "blockMesh.log"),
              ("openfoam_surfacefeatureextract", case, "surfaceFeatureExtract.log"),
              ("openfoam_snappyhexmesh", case, "snappyHexMesh.log"),
              ("openfoam_checkmesh", [*case, "-time", str(FINAL_TIME), "-allGeometry", "-allTopology", "-meshQuality"],
               "checkMesh.log")]
    wall = float(limits.values["wall_seconds"])
    started: float | None = None
    wall_warned = False
    ran: list[str] = []
    runs: list[dict[str, Any]] = []
    for tool_id, args, log_name in steps:
        if cancel is not None and cancel.is_set():
            return refused(f"stopped before {tool_id}", tools_run=tuple(ran), tool_runs=tuple(runs))
        if tool_id == "openfoam_checkmesh":
            selection = final_mesh_refusals(case_dir, (case_dir / "snappyHexMesh.log").read_text(encoding="utf-8"))
            if selection:
                return refused(*selection, tools_run=tuple(ran), tool_runs=tuple(runs))
        started = time.monotonic() if started is None else started
        elapsed = time.monotonic() - started
        warn_remaining = wall - elapsed
        if warn_remaining <= 0 and not wall_warned:
            wall_warned = True
            if on_log is not None:
                on_log(tool_id, f"warning: elapsed {elapsed:.1f}s reached {wall:g}s (continuing; no clock-triggered stop)")
        warn_after = warn_remaining if warn_remaining > 0 else wall
        live = (lambda line, tool_id=tool_id: on_log(tool_id, line)) if on_log is not None else None
        warn_cb = (
            (lambda threshold, measured, tool_id=tool_id: on_log(
                tool_id, f"warning: elapsed {measured:.1f}s reached {threshold:g}s (continuing; no clock-triggered stop)"
            ))
            if on_log is not None
            else None
        )
        run_kwargs: dict[str, Any] = {"cancel": cancel, "on_stdout": live, "limits": run_limits(limits, case_dir, warn_after)}
        if warn_cb is not None:
            run_kwargs["on_wall_warning"] = warn_cb
        result = run_tool(tool_id, args, case_dir, warn_after, registry_path, **run_kwargs)
        ran.append(tool_id)
        output = result.stdout + result.stderr
        (case_dir / log_name).write_text(output, encoding="utf-8")
        runs.append({"tool": tool_id, "log": log_name, "log_sha256": _sha(output.encode("utf-8")),
                     "returncode": result.returncode, "code": result.code, "usage": result.usage,
                     "survivors": list(result.survivors)})
        if result.limit is not None or result.code is not None or result.returncode != 0:
            return refused(f"{tool_id}: {result.code or f'exit_{result.returncode}'}", tools_run=tuple(ran),
                           tool_runs=tuple(runs), limit=result.limit)
        if result.survivors:
            return refused(f"{tool_id}: processes {', '.join(map(str, result.survivors))} were left in its session",
                           tools_run=tuple(ran), tool_runs=tuple(runs))
        if tool_id == "openfoam_surfacecheck" and "Surface is not self-intersecting" not in output:
            return refused(f"{log_name.removesuffix('.log')}: self-intersection not excluded", tools_run=tuple(ran),
                           tool_runs=tuple(runs))
    return _judge(case_dir, (case_dir / "checkMesh.log").read_text(encoding="utf-8"), patches, limits,
                  refused, record, coverage, tuple(ran), tuple(runs), lambda: read_mesh_against_cad(
                      region, case_dir / str(FINAL_TIME) / "polyMesh", bands))


def _judge(case_dir: Path, log: str, patches: dict[str, str], limits: MeshLimitAdmission,
           refused: Callable[..., SnappyMeshExecution], record: dict[str, Any], coverage: dict[str, Any],
           ran: tuple[str, ...], runs: tuple[dict[str, Any], ...],
           read_against_cad: Callable[[], dict[str, Any]]) -> SnappyMeshExecution:
    polymesh = case_dir / str(FINAL_TIME) / "polyMesh"
    if f"Create mesh for time = {FINAL_TIME}" not in log:
        return refused(f"checkMesh did not read time {FINAL_TIME}", tools_run=ran, tool_runs=runs)
    cells, failed = _CELLS.search(log), _FAILED.search(log)
    if cells is None or ("Mesh OK." not in log and failed is None):
        return refused("checkMesh output has no cell count or verdict", tools_run=ran, tool_runs=runs)
    lines = _FAILURE_LINE.findall(log) if "Mesh OK." not in log else []
    flagged = tuple(line for line in lines if line.startswith(FLAGGED_CHECKS))
    failing = tuple(line for line in lines if not line.startswith(FLAGGED_CHECKS))
    faces = {name: int(count) for name, count in _PATCH.findall((polymesh / "boundary").read_text(encoding="utf-8"))}
    extra: dict[str, Any] = {
        "cells": int(cells.group(1)),
        "patch_faces": faces,
        "failed_checks": failing,
        "flagged_checks": flagged,
        "polymesh_sha256": {name: _sha((polymesh / name).read_bytes()) for name in POLYMESH_FILES},
        "tools_run": ran,
        "tool_runs": runs,
    }
    coverage["checkMesh"] = "-allGeometry -allTopology -meshQuality"
    coverage["flagged_not_refused"] = list(FLAGGED_CHECKS)
    reasons = []
    if "Mesh OK." not in log and failed is not None and (failing or int(failed.group(1)) != len(flagged)):
        reasons.append(f"checkMesh failed {failed.group(1)} checks")
    if extra["cells"] > limits.values["cell_limit"]:
        reasons.append(f"The mesh has {extra['cells']} cells, above the cell limit of {limits.values['cell_limit']}.")
    if faces.get("background", 0) != 0:
        reasons.append(f"background patch has {faces['background']} faces: a leak or a surface touching the box")
    reasons += [f"patch {name} has no faces" for name in patches.values() if faces.get(name, 0) == 0]
    if reasons:
        return refused(*reasons, **extra)
    reading = read_against_cad()
    coverage["independent_cad_reading"] = reading
    if reading["status"] != "agrees":
        return refused(*(f"independent reading: {reason}" for reason in reading["reasons"]), **extra)
    return SnappyMeshExecution(status="meshed", coverage=coverage, **record, **extra)
