"""Spec 504 criteria 1 to 5 with the real OpenFOAM tracker, through the product calculation core.

Inputs are a copy of the Spec 506 pipe runs (Re 100, three meshes; nothing is written there) and two
cubes meshed here with the product mesh path. The bands are the spec's and are not options. A miss is
reported with its numbers.

The 506 flow runs predate the recorded velocity digest, so the product refuses them as sources; this
harness records the digest of the field it copied and says so in the result.

    PYTHONPATH=backend backend/.venv/bin/python e2e/light_history_validation.py <evidence-dir> \
        --registry <operator registry yaml> --pipe-runs <506 data root> [--only 1,2,3,4,5]

Each criterion is written to ``criterion_N.json``; ``summary.json`` gathers those present.
Exit status: 0 all five pass, 1 a band is missed, 2 a criterion is missing or a step failed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.modules.bluecad.cfd_pipe import archive as cfd_archive
from app.modules.bluecad.cfd_pipe import light_exposure, light_settings, streamline_case
from app.modules.bluecad.cfd_pipe.generic_flow_execution import (
    execute_generic_flow,
    verify_checked_mesh,
)
from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_settings
from app.modules.bluecad.cfd_pipe.light_execution import execute_light, execute_tracks, mean_inlet_speed
from app.modules.bluecad.cfd_pipe.mesh_limits import admit_mesh_limits, read_host
from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry
from app.modules.bluecad.cfd_pipe.region_mapping import (
    NamedPatch,
    NativeCadSolid,
    RegionMapping,
    check_region,
    face_catalogue,
)
from app.modules.bluecad.cfd_pipe.snappy_execution import run_snappy_mesh
from app.modules.bluecad.cfd_pipe.snappy_settings import admit_mesh_settings

# --- cases and bands of Spec 504 (never options) ---------------------------------------------------------------------
PIPE_RADIUS = 0.005
PIPE_DIAMETER = 2 * PIPE_RADIUS
PIPE_CELLS = {"coarse": 105_344, "medium": 222_152, "fine": 545_521}
MIN_SEED_DIAMETERS = 6.0  # from the inlet
SEED_DIAMETERS = 15.0  # where the seeds are placed, from the inlet
DECIDING_RADII = (0.0, 0.5)
SHOWN_RADII = (0.9,)
TRAVEL_BAND = 0.05
FLUX = 100.0
ABSORPTIONS = (0.0, 100.0, 300.0)
G_BAND = 0.01 * FLUX
UNIFORM_SPEED = 0.1
CUBE_MM, BODY_MM, BLOCKS = 100.0, 20.0, 20
SHADOW_ABSORPTION = 20.0
CROSSED_CELLS_CAP = 0.05
SEED_X0 = 0.02
EXPOSURE_BAND = 0.01
NSUBCYCLE_CHANGE_BAND = 0.005
GEOMETRY_TOLERANCE = 1e-6
BODY_FLOW_SPEED, BODY_FLOW_NU = 0.001, 1e-6  # Re 100 on the cube side


class HarnessError(RuntimeError):
    pass


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _jsonable(value: Any) -> Any:
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"not JSON serialisable: {type(value).__name__}")


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, default=_jsonable, allow_nan=False) + "\n", encoding="utf-8")


def _fresh(path: Path) -> Path:
    """Create a fresh run directory without blind recursive deletion or symlink traversal."""
    if path.is_symlink():
        raise HarnessError(f"refusing symlinked working directory: {path.name}")
    if path.exists():
        if not path.is_dir():
            raise HarnessError(f"expected directory at working path: {path.name}")
        if any(path.iterdir()):
            raise HarnessError(
                f"working directory {path.name} is not empty; refusing blind recursive cleanup"
            )
        return path
    path.mkdir(parents=True)
    return path


def _archive_completed_run(
    run_dir: Path,
    label: str,
    data_root: Path,
    *,
    kind: str,
    case_subdir: str = "case",
    cleanup_local: bool = True,
) -> dict[str, Any]:
    """Call ``archive.py::archive_run_dir`` directly after each completed harness run."""
    if not cfd_archive.is_archive_configured():
        return {"archive_status": "disabled", "archive_enabled": False}
    return cfd_archive.archive_run_dir(
        run_dir,
        run_id=label,
        data_root=data_root,
        namespace=f"e2e/light_history/{label}",
        case_subdir=case_subdir,
        cleanup_local=cleanup_local,
        solver_record={"run_id": label, "kind": kind, "state": "finished"},
    )


class Context:
    def __init__(self, evidence: Path, registry: Path, pipe_runs: Path, data_root: Path) -> None:
        self.evidence, self.registry, self.pipe_runs, self.data_root = evidence, registry, pipe_runs, data_root
        self.work = evidence / "work"
        self.work.mkdir(parents=True, exist_ok=True)
        readings = read_host(data_root)
        memory = min(6 << 30, readings.available_memory_bytes // 2 - (1 << 28))
        self.limits = admit_mesh_limits({"wall_seconds": 600.0, "memory_bytes": int(memory)},
                                        {"wall_seconds": "user", "memory_bytes": "user"}, readings)
        self.tool_runs: list[dict[str, Any]] = []
        self.tool_versions: dict[str, str] = {}
        self.archive_results: list[dict[str, Any]] = []
        self._pipes: dict[str, dict[str, Any]] | None = None

    def note_runs(self, execution: Any, label: str) -> None:
        self.tool_versions.update(execution.tool_versions)
        self.tool_runs += [{"step": label, **{key: run[key] for key in ("tool", "log", "log_sha256", "returncode",
                                                                       "usage")}} for run in execution.tool_runs]

    # --- the Spec 506 pipes -------------------------------------------------------------------------------------------
    def pipes(self) -> dict[str, dict[str, Any]]:
        if self._pipes is None:
            self._pipes = self._load_pipes()
        return self._pipes

    def _load_pipes(self) -> dict[str, dict[str, Any]]:
        records = [(path.parent, json.loads(path.read_text(encoding="utf-8")))
                   for path in sorted(self.pipe_runs.glob("workspaces/*/design_cfd_runs/*/*/run.json"))]
        pipes = {}
        for label, cells in PIPE_CELLS.items():
            meshes = [(d, r) for d, r in records if r.get("kind") == "mesh" and r.get("mesh", {}).get("cells") == cells]
            if len(meshes) != 1:
                raise HarnessError(f"expected one {label} mesh of {cells} cells in {self.pipe_runs}")
            mesh_dir, record = meshes[0]
            flows = [(d, r) for d, r in records if r.get("kind") == "generic_flow" and r.get("state") == "finished"
                     and r.get("mesh_run_id") == record["run_id"]]
            if not flows:
                raise HarnessError(f"no finished flow on the {label} mesh")
            flow_dir, flow = max(flows, key=lambda item: float(item[1]["final_time"]))
            copy = _fresh(self.work / "pipes" / label)
            shutil.copytree(mesh_dir / "case" / "2" / "polyMesh", copy / "mesh" / "2" / "polyMesh")
            (copy / "flow" / flow["final_time"]).mkdir(parents=True)
            shutil.copyfile(flow_dir / "case" / flow["final_time"] / "U", copy / "flow" / flow["final_time"] / "U")
            setup = json.loads((mesh_dir / "setup.json").read_text(encoding="utf-8"))
            patches, mesh, _, _, polymesh = verify_checked_mesh(
                record, setup, copy / "mesh", current_candidate_digest=record["candidate_digest"],
                current_mesh_setup_digest=record["setup_digest"])
            try:
                streamline_case.read_source_velocity(flow, copy / "flow", record)
                legacy = "accepted"
            except streamline_case.VelocityError as exc:
                legacy = exc.code
            velocity = streamline_case.velocity_record(copy / "flow", flow["final_time"],
                                                       record["mesh"]["polymesh_sha256"])
            _, velocity = streamline_case.read_source_velocity({**flow, "velocity": velocity}, copy / "flow", record)
            values = flow["settings"]["values"]
            pipes[label] = {
                "patches": patches, "mesh": mesh, "polymesh": polymesh, "flow_dir": copy / "flow",
                "velocity": velocity, "q": float(values["volumetric_flow_rate_m3_s"]),
                "inlet_speed": mean_inlet_speed(values, mesh, patches["inlet"]),
                "source": {"mesh_run_id": record["run_id"], "flow_run_id": flow["run_id"], "cells": cells,
                           "final_time": flow["final_time"], "velocity_sha256": velocity["sha256"],
                           "legacy_record_refused_as": legacy,
                           "velocity_digest_taken_by": "this harness, from the field it copied"},
            }
        return pipes

    # --- cubes meshed with the product mesh path ----------------------------------------------------------------------
    def cube(self, body: bool) -> dict[str, Any]:
        import build123d as bd

        name = "cube_with_body" if body else "cube"
        root = _fresh(self.work / name)
        half = CUBE_MM / 2
        identity = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0))
        outer = NativeCadSolid("enclosure", bd.Pos(half, half, half) * bd.Box(CUBE_MM, CUBE_MM, CUBE_MM), "mm",
                               identity)
        inner = NativeCadSolid("body", bd.Pos(half, half, half) * bd.Box(BODY_MM, BODY_MM, BODY_MM), "mm",
                               identity) if body else None
        faces = face_catalogue(outer)
        inlet = tuple(k for k, face in faces.items() if abs(face.center().X) < 1e-6)
        outlet = tuple(k for k, face in faces.items() if abs(face.center().X - CUBE_MM) < 1e-6)
        mapping = RegionMapping(
            candidate_digest="sha256:" + hashlib.sha256(name.encode()).hexdigest(), enclosure_id="enclosure",
            solid_id="body" if body else None, inlet=NamedPatch(name="inlet", faces=inlet),
            outlet=NamedPatch(name="outlet", faces=outlet),
            enclosure_wall=NamedPatch(name="walls", faces=tuple(sorted(set(faces) - set(inlet) - set(outlet)))),
            solid_wall=NamedPatch(name="body_wall", faces=tuple(face_catalogue(inner))) if inner else None)
        chosen = {"blocks": [BLOCKS] * 3, "surfaceLevel": [0, 0], "featureLevel": 0, "padding_fraction": 0.001}
        execution = run_snappy_mesh(check_region(mapping, outer, inner),
                                    admit_mesh_settings(chosen, dict.fromkeys(chosen, "user")), self.limits,
                                    _fresh(root / "mesh"), registry_path=self.registry)
        self.note_runs(execution, f"{name} mesh")
        if execution.status != "meshed":
            raise HarnessError(f"{name} did not mesh: {execution.reasons}")
        setup = {"mapping": mapping.model_dump(mode="json")}
        record = {"run_id": f"{name}-mesh", "component_id": name, "kind": "mesh", "state": "finished",
                  "candidate_digest": mapping.candidate_digest, "setup_digest": f"{name}-setup",
                  "setup_file_digest": "sha256:" + hashlib.sha256(
                      json.dumps(setup, sort_keys=True, separators=(",", ":")).encode()).hexdigest(),
                  "mesh": execution.model_dump(mode="json")}
        patches, mesh, _, _, polymesh = verify_checked_mesh(
            record, setup, root / "mesh", current_candidate_digest=mapping.candidate_digest,
            current_mesh_setup_digest=record["setup_digest"])
        arch = _archive_completed_run(
            root, f"{name}_mesh", self.data_root, kind="mesh", case_subdir="mesh", cleanup_local=False
        )
        self.archive_results.append({"label": f"{name}_mesh", "archive_status": arch.get("archive_status")})
        return {"root": root, "patches": patches, "mesh": mesh, "polymesh": polymesh, "record": record,
                "setup": setup, "cells": execution.cells, "settings": chosen}

    # --- product runs --------------------------------------------------------------------------------------------------
    def tracks(self, case: dict[str, Any], seeds: list[list[float]], flow_dir: Path, velocity: dict[str, Any],
               inlet_speed: float, label: str, n_sub_cycle: int | None = None) -> Any:
        values: dict[str, Any] = {"seeds": seeds}
        if n_sub_cycle is not None:
            values["nSubCycle"] = n_sub_cycle
        run_dir = _fresh(self.work / "runs" / label)
        execution = execute_tracks(
            light_settings.admit_track_settings(values, dict.fromkeys(values, "user")), patches=case["patches"],
            mesh=case["mesh"], polymesh=case["polymesh"], flow_case_dir=flow_dir, velocity_time=velocity["time"],
            velocity_sha256=velocity["sha256"], inlet_speed_m_s=inlet_speed,
            case_dir=run_dir, limits=self.limits, registry_path=self.registry, disk_root=run_dir)
        self.note_runs(execution, label)
        if execution.status != "finished":
            raise HarnessError(f"{label}: {execution.reasons}")
        arch = _archive_completed_run(run_dir, label, self.data_root, kind="light_history")
        self.archive_results.append({"label": label, "archive_status": arch.get("archive_status")})
        return execution

    def light(self, case: dict[str, Any], track_points: list[np.ndarray], window: str, direction: tuple, k: float,
              label: str) -> Any:
        values = {"window_patches": [window], "beams": [{"direction": list(direction), "flux_w_m2": FLUX}],
                  "absorption_coefficient_1_m": k}
        run_dir = _fresh(self.work / "runs" / label)
        execution = execute_light(
            light_settings.admit_light_settings(values, dict.fromkeys(values, "user"), case["patches"]),
            track_points=track_points, mesh=case["mesh"], polymesh=case["polymesh"], case_dir=run_dir,
            limits=self.limits, registry_path=self.registry, disk_root=run_dir)
        self.note_runs(execution, label)
        if execution.status != "finished":
            raise HarnessError(f"{label}: {execution.reasons}")
        # Archive full beam*/postProcessing payloads BEFORE any cleanup; when unconfigured, preserve unarchived outputs.
        if cfd_archive.is_archive_configured():
            arch = _archive_completed_run(run_dir, label, self.data_root, kind="light_history")
            self.archive_results.append({"label": label, "archive_status": arch.get("archive_status")})
            if arch.get("archive_status") == "verified":
                for output in run_dir.glob("beam*/postProcessing"):
                    if output.is_symlink() or not output.is_dir():
                        raise HarnessError(f"refusing unsafe beam postProcessing path: {output.name}")
                    shutil.rmtree(output)
        return execution


def uniform_flow(case: dict[str, Any], root: Path) -> tuple[Path, dict[str, str]]:
    """A uniform 0.1 m/s field along +x written on a checked mesh."""
    directory = _fresh(root / "uniform")
    (directory / "1").mkdir()
    data = streamline_case.uniform_velocity((UNIFORM_SPEED, 0.0, 0.0), sorted(case["mesh"]["patches"]))
    (directory / "1" / "U").write_bytes(data)
    return directory, {"time": "1", "sha256": hashlib.sha256(data).hexdigest()}


def pipe_ends(pipe: dict[str, Any]) -> tuple[float, float]:
    mesh = pipe["mesh"]
    centres, _ = face_geometry(mesh["points"], mesh["faces"])
    ends = []
    for role in ("inlet", "outlet"):
        start, count = mesh["patches"][pipe["patches"][role]]
        ends.append(float(centres[start:start + count, 0].mean()))
    return ends[0], ends[1]


def pipe_seeds(pipe: dict[str, Any], x: float) -> list[list[float]]:
    """One seed per radius on +y, a hair off the mesh planes as in the preflight."""
    return [[x + 1e-13, r * PIPE_RADIUS + 1e-7, 1.3e-7] for r in (*DECIDING_RADII, *SHOWN_RADII)]


def analytic_speed(q: float, r_over_r: float) -> float:
    return 2.0 * q / (math.pi * PIPE_RADIUS**2) * (1.0 - r_over_r**2)


def track_of(execution: Any, seed_index: int) -> dict[str, Any]:
    for track in execution.tracks:
        if track["seed_index"] == seed_index:
            return track
    raise HarnessError(f"seed {seed_index} has no track")


def travel_time(track: dict[str, Any], distance: float) -> float:
    """Time from the first sample to ``distance`` further along the pipe."""
    xs = track["points"][: len(track["times"]), 0]
    if not (len(xs) > 1 and (np.diff(xs) > 0).all() and xs[-1] - xs[0] >= distance):
        raise HarnessError(f"the timed track does not advance monotonically over {distance} m")
    return float(np.interp(xs[0] + distance, xs, track["times"]))


def pipe_tracks(ctx: Context, label: str) -> tuple[Any, float]:
    pipe = ctx.pipes()[label]
    x_in, x_out = pipe_ends(pipe)
    x0 = x_in + SEED_DIAMETERS * PIPE_DIAMETER
    if (x0 - x_in) / PIPE_DIAMETER < MIN_SEED_DIAMETERS:
        raise HarnessError("seeds are closer than 6 D to the inlet")
    execution = ctx.tracks(pipe, pipe_seeds(pipe, x0), pipe["flow_dir"], pipe["velocity"], pipe["inlet_speed"],
                           f"tracks_{label}")
    return execution, x_out


# --- criteria ---------------------------------------------------------------------------------------------------------
def criterion_1(ctx: Context) -> dict[str, Any]:
    pipe = ctx.pipes()["coarse"]
    _, x_out = pipe_ends(pipe)
    flow_dir, velocity = uniform_flow(pipe, ctx.work / "pipes" / "coarse")
    execution = ctx.tracks(pipe, pipe_seeds(pipe, x_out - 0.1), flow_dir, velocity, UNIFORM_SPEED, "tracks_uniform")
    rows, checks = [], []
    for index, radius in enumerate((*DECIDING_RADII, *SHOWN_RADII)):
        track = track_of(execution, index)
        drift = float(np.linalg.norm(track["points"][:, 1:] - track["points"][0, 1:], axis=1).max())
        seconds = float(track["times"][-1])
        rows.append({"r_over_R": radius, "end": track["end"], "complete": track["complete"], "time_s": seconds,
                     "time_error": seconds - 1.0, "sideways_drift_m": drift})
        checks += [(f"time r/R {radius} (s)", seconds if track["complete"] else None, 1.0, 0.01),
                   (f"drift r/R {radius} (m)", drift, 0.0, 0.001 * (1 - 1e-12))]
    return light_exposure.benchmark_verdict({"tracks": rows, "mesh_cells": PIPE_CELLS["coarse"]}, checks)


def _segments_in_box(points: np.ndarray, low: float, high: float) -> int:
    """Segments that pass through the open cube (low, high)^3, by the slab test."""
    start, delta = points[:-1], np.diff(points, axis=0)
    with np.errstate(divide="ignore", invalid="ignore"):
        a, b = (low - start) / delta, (high - start) / delta
    parallel, within = delta == 0, (start > low) & (start < high)
    enter = np.where(parallel, np.where(within, -np.inf, np.inf), np.minimum(a, b)).max(axis=1)
    leave = np.where(parallel, np.where(within, np.inf, -np.inf), np.maximum(a, b)).min(axis=1)
    return int((np.maximum(enter, 0.0) < np.minimum(leave, 1.0)).sum())


def internal_body_tracks(ctx: Context) -> dict[str, Any]:
    case = ctx.cube(body=True)
    chosen = {"solver_mode": "simpleFoam", "simulationType": "laminar", "inlet_spec": "mean_velocity",
              "inlet_velocity_m_s": BODY_FLOW_SPEED, "nu": BODY_FLOW_NU, "endTime": 2000, "writeInterval": 100,
              "residual_target": 1e-5, "processors": 1}
    admission = admit_generic_flow_settings(chosen, dict.fromkeys(chosen, "user"), internal_body=True)
    flow = execute_generic_flow(
        admission, mesh_run_id=case["record"]["run_id"], mesh_run_record=case["record"], mesh_setup=case["setup"],
        mesh_case_dir=case["root"] / "mesh", case_dir=_fresh(case["root"] / "flow"),
        current_candidate_digest=case["record"]["candidate_digest"],
        current_mesh_setup_digest=case["record"]["setup_digest"], registry_path=ctx.registry)
    ctx.note_runs(flow, "flow past the body")
    if flow.status != "finished" or not flow.residual_converged:
        raise HarnessError(f"flow past the body: {flow.status} converged={flow.residual_converged} {flow.reasons}")
    record = {**flow.model_dump(mode="json"), "kind": "generic_flow", "state": "finished",
              "run_id": "body-flow", "component_id": case["record"]["component_id"]}
    record["velocity"] = streamline_case.velocity_record(case["root"] / "flow", flow.final_time,
                                                         case["record"]["mesh"]["polymesh_sha256"])
    _, velocity = streamline_case.read_source_velocity(record, case["root"] / "flow", case["record"])
    grid = np.linspace(0.032, 0.068, 7)
    seeds = [[0.01, float(y) + 1.7e-6, float(z) + 2.3e-6] for y in grid for z in grid]
    execution = ctx.tracks(case, seeds, case["root"] / "flow", velocity, BODY_FLOW_SPEED, "tracks_body")
    flow_arch = _archive_completed_run(
        case["root"] / "flow", "body_flow", ctx.data_root, kind="generic_flow"
    )
    ctx.archive_results.append({"label": "body_flow", "archive_status": flow_arch.get("archive_status")})
    low, high = (CUBE_MM - BODY_MM) / 2000, (CUBE_MM + BODY_MM) / 2000
    crossing = sum(_segments_in_box(t["points"], low + GEOMETRY_TOLERANCE, high - GEOMETRY_TOLERANCE)
                   for t in execution.tracks)
    ends: dict[str, int] = {}
    for track in execution.tracks:
        ends[track["end"]] = ends.get(track["end"], 0) + 1
    return {"cells": case["cells"], "seeds": len(seeds), "tracks": len(execution.tracks),
            "dropped": len(execution.dropped_seeds), "ends": ends,
            "segments": int(sum(len(t["points"]) - 1 for t in execution.tracks)),
            "segments_through_body": crossing,
            "tracks_past_the_body": sum(1 for t in execution.tracks if t["points"][:, 0].max() > high)}


def criterion_2(ctx: Context) -> dict[str, Any]:
    errors: dict[float, dict[str, float]] = {r: {} for r in (*DECIDING_RADII, *SHOWN_RADII)}
    rows = []
    for label in PIPE_CELLS:
        execution, _ = pipe_tracks(ctx, label)
        q = ctx.pipes()[label]["q"]
        for index, radius in enumerate((*DECIDING_RADII, *SHOWN_RADII)):
            track = track_of(execution, index)
            seconds = travel_time(track, 2 * PIPE_DIAMETER)
            reference = 4 * PIPE_RADIUS / analytic_speed(q, radius)
            errors[radius][label] = seconds / reference - 1.0
            rows.append({"mesh": label, "r_over_R": radius, "travel_time_s": seconds, "analytic_s": reference,
                         "error": errors[radius][label], "end": track["end"], "samples": track["samples"]})
    body = internal_body_tracks(ctx)
    checks: list[tuple[str, float | None, float, float]] = []
    for radius in DECIDING_RADII:
        row = errors[radius]
        checks.append((f"fine-mesh travel time error r/R {radius}", row["fine"], 0.0, TRAVEL_BAND))
        falls = abs(row["coarse"]) > abs(row["medium"]) > abs(row["fine"])
        checks.append((f"error falls at every refinement r/R {radius} (1 = yes)", float(falls), 1.0, 0.0))
    checks.append(("segments through the internal body", float(body["segments_through_body"]), 0.0, 0.0))
    return light_exposure.benchmark_verdict(
        {"travel": rows, "pipes": {label: ctx.pipes()[label]["source"] for label in PIPE_CELLS},
         "internal_body": body}, checks)


def chord_irradiance(centres: np.ndarray, k: float) -> np.ndarray:
    """Beam along -z into the round pipe: s is the distance back to the circle."""
    s = np.sqrt(np.clip(PIPE_RADIUS**2 - centres[:, 1] ** 2, 0, None)) - centres[:, 2]
    return FLUX * np.exp(-k * s)


def _cell_boxes(mesh: dict[str, Any]) -> tuple[np.ndarray, np.ndarray, int]:
    cells = int(max(mesh["owner"].max(), mesh["neighbour"].max(initial=0))) + 1
    low, high = np.full((cells, 3), np.inf), np.full((cells, 3), -np.inf)
    face_low = np.array([mesh["points"][face].min(axis=0) for face in mesh["faces"]])
    face_high = np.array([mesh["points"][face].max(axis=0) for face in mesh["faces"]])
    for ids, count in ((mesh["owner"], len(mesh["faces"])), (mesh["neighbour"], len(mesh["neighbour"]))):
        np.minimum.at(low, ids, face_low[:count])
        np.maximum.at(high, ids, face_high[:count])
    return low, high, cells


def shadow_case(ctx: Context) -> tuple[dict[str, Any], list[tuple[str, float | None, float, float]]]:
    case = ctx.cube(body=True)
    execution = ctx.light(case, [], "inlet", (1.0, 0.0, 0.0), SHADOW_ABSORPTION, "light_shadow")
    mesh = case["mesh"]
    face_centres, face_areas = face_geometry(mesh["points"], mesh["faces"])
    centres, _ = cell_geometry(mesh, face_centres, face_areas)
    g = execution.field_g_w_m2
    low, high, cells = _cell_boxes(mesh)
    edge0, edge1 = (CUBE_MM - BODY_MM) / 2000, (CUBE_MM + BODY_MM) / 2000
    tol = GEOMETRY_TOLERANCE
    inside = ((low[:, 1:] >= edge0 - tol) & (high[:, 1:] <= edge1 + tol)).all(axis=1)
    outside = ((high[:, 1:] <= edge0 + tol) | (low[:, 1:] >= edge1 - tol)).any(axis=1)
    front = high[:, 0] <= edge0 + tol
    shadow = inside & (low[:, 0] >= edge1 - tol)
    lit = outside | front
    crossed = ~lit & ~shadow & (low[:, 0] >= edge1 - tol) & ~inside
    unclassified = int((~lit & ~shadow & ~crossed).sum())
    error = np.abs(g - FLUX * np.exp(-SHADOW_ABSORPTION * centres[:, 0]))
    result = {
        "cells": cells, "cell_size_m": float(np.median(high[:, 0] - low[:, 0])), "mesh_settings": case["settings"],
        "shadow_cells": int(shadow.sum()), "shadow_max_g_w_m2": float(g[shadow].max()) if shadow.any() else None,
        "lit_law_cells": int(lit.sum()), "lit_max_error_w_m2": float(error[lit].max()),
        "lit_rms_error_w_m2": float(np.sqrt((error[lit] ** 2).mean())),
        "crossed_cells_left_out": int(crossed.sum()), "crossed_fraction": float(crossed.sum() / cells),
        "unclassified_cells": unclassified,
    }
    checks = [
        ("largest G wholly behind the body (W/m2)", result["shadow_max_g_w_m2"], 0.0, 0.0),
        ("largest error of the lit cells (W/m2)", result["lit_max_error_w_m2"], 0.0, G_BAND),
        ("fraction of cells left out", result["crossed_fraction"], 0.0, CROSSED_CELLS_CAP),
        ("cells in no class", float(unclassified), 0.0, 0.0),
    ]
    return result, checks


def criterion_3(ctx: Context) -> dict[str, Any]:
    rows, checks = [], []
    for label in PIPE_CELLS:
        pipe = ctx.pipes()[label]
        mesh = pipe["mesh"]
        face_centres, face_areas = face_geometry(mesh["points"], mesh["faces"])
        centres, _ = cell_geometry(mesh, face_centres, face_areas)
        for k in ABSORPTIONS:
            started = time.monotonic()
            execution = ctx.light(pipe, [], pipe["patches"]["enclosure_wall"], (0.0, 0.0, -1.0), k,
                                  f"light_{label}_{k:g}")
            error = np.abs(execution.field_g_w_m2 - chord_irradiance(centres, k))
            rows.append({"mesh": label, "k_1_m": k, "cells": len(centres), "max_error_w_m2": float(error.max()),
                         "rms_error_w_m2": float(np.sqrt((error**2).mean())),
                         "seconds": round(time.monotonic() - started, 1)})
            checks.append((f"{label} k={k:g} largest error (W/m2)", float(error.max()), 0.0, G_BAND))
            print(rows[-1], flush=True)
    shadow, shadow_checks = shadow_case(ctx)
    return light_exposure.benchmark_verdict({"side_lit_pipe": rows, "shadow_cube": shadow},
                                            checks + shadow_checks)


def criterion_4(ctx: Context) -> dict[str, Any]:
    case = ctx.cube(body=False)
    flow_dir, velocity = uniform_flow(case, case["root"])
    seeds = [[SEED_X0, y, z] for y, z in ((0.05, 0.05), (0.0237001, 0.0762002), (0.0913003, 0.0111004))]
    runs = {}
    for n in (5, 10):
        tracks = ctx.tracks(case, seeds, flow_dir, velocity, UNIFORM_SPEED, f"tracks_cube_{n}", n_sub_cycle=n)
        for k in (SHADOW_ABSORPTION, 0.0):
            light = ctx.light(case, [t["points"] for t in tracks.tracks], "inlet", (1.0, 0.0, 0.0), k,
                              f"light_cube_{n}_{k:g}")
            exposed = light_exposure.expose_tracks(tracks.tracks, light.track_g_w_m2, 0.0)
            runs[(n, k)] = [(row["complete"], row["exposure"]["dose_j_m2"]) for row in exposed["tracks"]]
    length = CUBE_MM / 1000
    rows, checks = [], []
    for k in (SHADOW_ABSORPTION, 0.0):
        reference = (FLUX * (length - SEED_X0) / UNIFORM_SPEED if k == 0 else
                     FLUX * (math.exp(-k * SEED_X0) - math.exp(-k * length)) / (k * UNIFORM_SPEED))
        for index, seed in enumerate(seeds):
            complete, dose = runs[(5, k)][index]
            doubled = runs[(10, k)][index][1]
            change = abs(doubled - dose) / dose
            rows.append({"k_1_m": k, "seed": seed, "complete": complete, "dose_j_m2": dose, "analytic_j_m2": reference,
                         "error": dose / reference - 1, "dose_nSubCycle_10_j_m2": doubled, "relative_change": change})
            checks += [(f"k={k:g} seed {index} dose (J/m2)", dose if complete else None, reference,
                        EXPOSURE_BAND * reference),
                       (f"k={k:g} seed {index} change on doubling nSubCycle", change, 0.0,
                        NSUBCYCLE_CHANGE_BAND * (1 - 1e-12))]
    return light_exposure.benchmark_verdict({"cells": case["cells"], "exposure": rows}, checks)


def criterion_5(ctx: Context) -> dict[str, Any]:
    pipe = ctx.pipes()["fine"]
    execution, x_out = pipe_tracks(ctx, "fine")
    tracks = [track_of(execution, index) for index in range(len(DECIDING_RADII))]
    light = ctx.light(pipe, [t["points"] for t in tracks], pipe["patches"]["enclosure_wall"], (0.0, 0.0, -1.0), 0.0,
                      "light_fine_tracks")
    rows, checks = [], []
    for radius, track, g in zip(DECIDING_RADII, tracks, light.track_g_w_m2, strict=True):
        speed = analytic_speed(pipe["q"], radius)
        timed = g[: len(track["times"])]
        end_time = travel_time(track, 2 * PIPE_DIAMETER)
        before = track["times"] < end_time
        window = light_exposure.exposure(
            np.append(track["times"][before], end_time),
            np.append(timed[before], np.interp(end_time, track["times"], timed)), 0.0)
        whole = light_exposure.exposure(track["times"], timed, 0.0)
        for name, result, reference in (
            ("two diameters", window, FLUX * 2 * PIPE_DIAMETER / speed),
            ("seed to outlet", whole, FLUX * (x_out - track["points"][0, 0]) / speed),
        ):
            error = result["dose_j_m2"] / reference - 1
            rows.append({"r_over_R": radius, "span": name, "dose_j_m2": result["dose_j_m2"],
                         "analytic_j_m2": reference, "error": error, "complete": track["complete"]})
            checks.append((f"r/R {radius} {name} dose (J/m2)", result["dose_j_m2"] if track["complete"] else None,
                           reference, TRAVEL_BAND * reference))
    return light_exposure.benchmark_verdict({"exposure": rows}, checks)


CRITERIA = {1: criterion_1, 2: criterion_2, 3: criterion_3, 4: criterion_4, 5: criterion_5}


def summarise(evidence: Path) -> dict[str, Any]:
    present = {}
    for number in CRITERIA:
        path = evidence / f"criterion_{number}.json"
        if path.is_file():
            present[number] = json.loads(path.read_text(encoding="utf-8"))
    verdicts = {str(n): ("missing" if n not in present else present[n]["verdict"]) for n in CRITERIA}
    overall = ("ERROR" if any(v in ("missing", "ERROR") for v in verdicts.values())
               else "MISS" if "MISS" in verdicts.values() else "PASS")
    return {"spec": "504", "algorithm": light_settings.ALGORITHM, "overall": overall, "verdicts": verdicts,
            "criteria": {str(n): present[n] for n in present}}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("evidence", type=Path)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--pipe-runs", type=Path, required=True, help="data root holding the Spec 506 pipe runs")
    parser.add_argument("--only", default="1,2,3,4,5")
    args = parser.parse_args()
    evidence = args.evidence.resolve()
    pipe_runs = args.pipe_runs.resolve()
    if evidence == pipe_runs or evidence.is_relative_to(pipe_runs):
        raise SystemExit("the evidence directory must be outside the source runs")
    evidence.mkdir(parents=True, exist_ok=True)
    data_root = Path(os.environ.get("JARVISOS_DATA_ROOT") or tempfile.mkdtemp(prefix="jarvisos-504-data-"))
    os.environ["JARVISOS_DATA_ROOT"] = str(data_root)
    ctx = Context(evidence, args.registry.resolve(), pipe_runs, data_root)
    commit = subprocess.run(["git", "-C", str(Path(__file__).resolve().parent), "describe", "--always", "--dirty"],
                            capture_output=True, text=True, check=False).stdout.strip()
    try:
        for number in (int(item) for item in args.only.split(",")):
            started, first_run = time.monotonic(), len(ctx.tool_runs)
            try:
                outcome = CRITERIA[number](ctx)
                result = {"verdict": "PASS" if outcome["validated"] else "MISS", "checks": outcome["benchmark"],
                          "numbers": outcome["requested"]}
            except Exception as exc:  # noqa: BLE001 - recorded as an error, never as a result
                result = {"verdict": "ERROR", "error": f"{type(exc).__name__}: {exc}"}
            result.update({"commit": commit, "seconds": round(time.monotonic() - started, 1),
                           "registry_sha256": _sha(args.registry), "tool_versions": ctx.tool_versions,
                           "tool_runs": ctx.tool_runs[first_run:]})
            _write(evidence / f"criterion_{number}.json", result)
            print(f"criterion {number}: {result['verdict']} in {result['seconds']} s {result.get('error', '')}", flush=True)
            for check in result.get("checks", []):
                print(f"  {'ok  ' if check['passed'] else 'MISS'} {check['name']}: {check['value']} "
                      f"(reference {check['reference']:g}, band {check['band']:g})", flush=True)
    finally:
        summary = summarise(evidence)
        summary["data_root_preserved"] = True
        summary["data_root_kept"] = "<temporary JARVISOS_DATA_ROOT preserved for recovery>"
        summary["archives"] = ctx.archive_results
        _write(evidence / "summary.json", summary)
    print("summary:", summary["overall"], summary["verdicts"])
    return {"PASS": 0, "MISS": 1, "ERROR": 2}[summary["overall"]]


if __name__ == "__main__":
    raise SystemExit(main())
