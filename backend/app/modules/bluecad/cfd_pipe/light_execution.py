"""Tracks and light on a checked mesh with the pinned ``postProcess`` (spec 504).

The caller passes the checked mesh as ``verify_checked_mesh`` returns it (mapped patches, parsed
mesh, verified bytes) and the recorded digest of the flow's ``U``. Every tool runs under the shared
run limits with wall time counted from the first tool start, with the same cancellation,
process-group and log handling as the other checked runs. The run record, its ownership and the
route that starts it belong to the caller.
"""

from __future__ import annotations

import hashlib
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from typing import Any

import numpy as np

from app.modules.bluecad.cfd_pipe import light_settings
from app.modules.bluecad.cfd_pipe.boundary_faces import boundary_of
from app.modules.bluecad.cfd_pipe.light_rays import LightRayError, irradiance, ray_results, ray_seeds
from app.modules.bluecad.cfd_pipe.mesh_limits import MeshLimitAdmission, run_limits
from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry
from app.modules.bluecad.cfd_pipe.streamline_case import (
    FUNCTION_NAME,
    VelocityError,
    read_velocity,
    streamline_dictionaries,
    uniform_velocity,
    write_streamline_case,
)
from app.modules.bluecad.cfd_pipe.streamline_reading import (
    RawTracks,
    TrackReadingError,
    assemble_tracks,
    no_tracks,
    read_track_vtp,
)
from app.modules.bluecad.registry import ToolRegistryError, resolve_tool, run_tool

TOOL_ID = "openfoam_postprocess"
LOG_NAME = "postProcess.log"
_RAY_TIME = "1"


@dataclass
class TrackExecution:
    status: str  # "finished" or "refused"
    settings: dict[str, Any]
    sources: dict[str, str]
    settings_digest: str
    reasons: tuple[str, ...] = ()
    limit: dict[str, Any] | None = None
    algorithm: str = light_settings.ALGORITHM
    velocity: dict[str, str] = field(default_factory=dict)
    polymesh_sha256: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    tool_versions: dict[str, str] = field(default_factory=dict)
    tool_runs: tuple[dict[str, Any], ...] = ()
    tracks: list[dict[str, Any]] = field(default_factory=list)
    dropped_seeds: list[dict[str, Any]] = field(default_factory=list)
    stagnation_floor_m_s: float | None = None
    notes: tuple[str, ...] = (light_settings.TURBULENCE_NOTE,)


@dataclass
class LightExecution:
    status: str
    settings: dict[str, Any]
    sources: dict[str, str]
    settings_digest: str
    reasons: tuple[str, ...] = ()
    limit: dict[str, Any] | None = None
    algorithm: str = light_settings.ALGORITHM
    polymesh_sha256: dict[str, str] = field(default_factory=dict)
    files: dict[str, str] = field(default_factory=dict)
    tool_versions: dict[str, str] = field(default_factory=dict)
    tool_runs: tuple[dict[str, Any], ...] = ()
    track_g_w_m2: list[np.ndarray] = field(default_factory=list)  # one per track, at every sample
    track_shift_m: list[np.ndarray] = field(default_factory=list)  # inward shift of each sample's ray
    field_g_w_m2: np.ndarray | None = None  # at the cell centres; None when refused
    field_refusal: str | None = None
    field_rays: int = 0
    not_included: tuple[str, ...] = light_settings.NOT_INCLUDED


class _Refused(Exception):
    def __init__(self, reason: str, limit: dict[str, Any] | None = None) -> None:
        super().__init__(reason)
        self.limit = limit


class _Runner:
    """Successive ``postProcess`` runs sharing one wall budget."""

    def __init__(self, limits: MeshLimitAdmission, registry_path: Path | None, cancel: Event | None,
                 on_log: Callable[[str, str], None] | None, *, disk_root: Path | None = None) -> None:
        self.limits, self.registry_path, self.cancel, self.on_log = limits, registry_path, cancel, on_log
        self.disk_root = disk_root
        self.started: float | None = None
        self.runs: list[dict[str, Any]] = []
        self.versions: dict[str, str] = {}

    def check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise _Refused("CANCELLED")

    def trace(self, case_dir: Path, at_time: str) -> RawTracks:
        self.check_cancel()
        try:
            self.versions[TOOL_ID] = resolve_tool(TOOL_ID, self.registry_path)["version_pin"]
        except ToolRegistryError as exc:
            raise _Refused(f"{exc.code}: {exc}") from exc
        wall = float(self.limits.values["wall_seconds"])
        self.started = time.monotonic() if self.started is None else self.started
        remaining = wall - (time.monotonic() - self.started)
        if remaining <= 0:
            raise _Refused("wall_seconds: the run limit was reached between tools",
                           {"name": "wall_seconds", "value": wall,
                            "measured": round(time.monotonic() - self.started, 3)})
        on_log = self.on_log
        live = (lambda line: on_log(TOOL_ID, line)) if on_log is not None else None
        disk_target = self.disk_root if self.disk_root is not None else case_dir
        result = run_tool(TOOL_ID, ["-case", str(case_dir), "-latestTime", "-fields", "(U)"], case_dir, remaining,
                          self.registry_path, cancel=self.cancel, on_stdout=live,
                          limits=run_limits(self.limits, disk_target, remaining))
        output = result.stdout + result.stderr
        (case_dir / LOG_NAME).write_text(output, encoding="utf-8")
        self.runs.append({"tool": TOOL_ID, "log": f"{case_dir.name}/{LOG_NAME}",
                          "log_sha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
                          "returncode": result.returncode, "code": result.code, "usage": result.usage,
                          "survivors": list(result.survivors)})
        if result.limit is not None or result.code is not None or result.returncode != 0:
            raise _Refused(f"{TOOL_ID}: {result.code or f'exit_{result.returncode}'}", result.limit)
        if result.survivors:
            raise _Refused(f"{TOOL_ID}: processes {', '.join(map(str, result.survivors))} were left in its session")
        output_file = case_dir / "postProcessing" / "sets" / FUNCTION_NAME / at_time / "track0.vtp"
        if not output_file.is_file():
            if "Tracks:0" in output:  # the tool writes no file when every seed was dropped
                return no_tracks()
            raise _Refused(f"{TOOL_ID} wrote no track file")
        return read_track_vtp(output_file)


def mean_inlet_speed(flow_values: Mapping[str, Any], mesh: Mapping[str, Any], inlet_patch: str) -> float:
    """The mean inlet speed of the flow settings, over the meshed inlet area for a flow-rate inlet."""
    if flow_values["inlet_spec"] == "mean_velocity":
        return abs(float(flow_values["inlet_velocity_m_s"]))
    start, count = mesh["patches"][inlet_patch]
    _, areas = face_geometry(mesh["points"], mesh["faces"][start:start + count])
    return abs(float(flow_values["volumetric_flow_rate_m3_s"])) / float(np.linalg.norm(areas, axis=1).sum())


def _digests(polymesh: Mapping[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(data).hexdigest() for name, data in polymesh.items()}


def execute_tracks(
    admission: light_settings.LightAdmission, *, patches: Mapping[str, str], mesh: dict[str, Any],
    polymesh: Mapping[str, bytes], flow_case_dir: Path, velocity_time: str, velocity_sha256: str,
    inlet_speed_m_s: float, case_dir: Path, limits: MeshLimitAdmission, registry_path: Path | None = None,
    cancel: Event | None = None, on_log: Callable[[str, str], None] | None = None,
    disk_root: Path | None = None, velocity_bytes: bytes | None = None,
) -> TrackExecution:
    """Forward tracks on the exact recorded ``U``, timed and classified."""
    case_dir = Path(case_dir).resolve()
    shared_disk = Path(disk_root).resolve() if disk_root is not None else case_dir
    values = admission.values
    result = TrackExecution(status="refused", settings=values, sources=admission.sources,
                            settings_digest=admission.digest, polymesh_sha256=_digests(polymesh),
                            velocity={"time": velocity_time, "sha256": velocity_sha256})
    runner = _Runner(limits, registry_path, cancel, on_log, disk_root=shared_disk)
    try:
        runner.check_cancel()
        if velocity_bytes is not None:
            if hashlib.sha256(velocity_bytes).hexdigest() != velocity_sha256:
                raise VelocityError("VELOCITY_MODIFIED", "the velocity field changed after the flow run; rerun the flow")
            velocity = velocity_bytes
        else:
            velocity = read_velocity(flow_case_dir, velocity_time, velocity_sha256)
        dictionaries = streamline_dictionaries(
            velocity_time, values["seeds"], direction="forward", n_sub_cycle=values["nSubCycle"],
            life_time=values["lifeTime"], scheme=values["interpolationScheme"])
        result.files = write_streamline_case(case_dir, polymesh, velocity, velocity_time, dictionaries)
        raw = runner.trace(case_dir, velocity_time)
        tracked = assemble_tracks(raw, values["seeds"], boundary_of(mesh), outlet=patches["outlet"],
                                  life_time=values["lifeTime"], mean_inlet_speed=inlet_speed_m_s)
        runner.check_cancel()
        result.tracks = tracked["tracks"]
        result.dropped_seeds = tracked["dropped_seeds"]
        result.stagnation_floor_m_s = tracked["stagnation_floor_m_s"]
        result.status = "finished"
    except _Refused as exc:
        result.reasons, result.limit = (str(exc),), exc.limit
    except (VelocityError, TrackReadingError) as exc:
        result.reasons = (str(exc),)
    result.tool_runs, result.tool_versions = tuple(runner.runs), runner.versions
    return result


def execute_light(
    admission: light_settings.LightAdmission, *, track_points: list[np.ndarray], mesh: dict[str, Any],
    polymesh: Mapping[str, bytes], case_dir: Path, limits: MeshLimitAdmission, registry_path: Path | None = None,
    cancel: Event | None = None, on_log: Callable[[str, str], None] | None = None,
    disk_root: Path | None = None,
) -> LightExecution:
    """``G`` at every track sample and at every cell centre, one backward run per beam."""
    case_dir = Path(case_dir).resolve()
    shared_disk = Path(disk_root).resolve() if disk_root is not None else case_dir
    values = admission.values
    beams = values["beams"]
    result = LightExecution(status="refused", settings=values, sources=admission.sources,
                            settings_digest=admission.digest, polymesh_sha256=_digests(polymesh))
    runner = _Runner(limits, registry_path, cancel, on_log, disk_root=shared_disk)
    try:
        runner.check_cancel()
        face_centres, face_areas = face_geometry(mesh["points"], mesh["faces"])
        cell_centres, _ = cell_geometry(mesh, face_centres, face_areas)
        result.field_rays = len(cell_centres) * len(beams)
        with_field = result.field_rays <= light_settings.MAX_FIELD_RAYS
        if not with_field:
            result.field_refusal = (f"the field needs {result.field_rays} rays, above the cap of "
                                    f"{light_settings.MAX_FIELD_RAYS}; light along the tracks is computed")
        samples = [np.asarray(points, dtype=float).reshape(-1, 3) for points in track_points]
        requested = np.concatenate([*samples, *([cell_centres] if with_field else []), np.empty((0, 3))])
        total = np.zeros(len(requested))
        boundary = boundary_of(mesh)
        seeds = ray_seeds(requested, boundary)
        for index, beam in enumerate(beams if len(requested) else []):
            beam_dir = case_dir / f"beam{index}"
            direction = np.asarray(beam["direction"], dtype=float)
            direction = direction / math.hypot(*beam["direction"])
            dictionaries = streamline_dictionaries(
                _RAY_TIME, seeds.seeds.tolist(), direction=light_settings.RAY_SETTINGS["direction"],
                n_sub_cycle=light_settings.RAY_SETTINGS["nSubCycle"], life_time=light_settings.RAY_SETTINGS["lifeTime"],
                scheme=light_settings.RAY_SETTINGS["interpolationScheme"])
            velocity = uniform_velocity(direction.tolist(), sorted(mesh["patches"]))
            written = write_streamline_case(beam_dir, polymesh, velocity, _RAY_TIME, dictionaries)
            result.files.update({f"{beam_dir.name}/{name}": digest for name, digest in written.items()})
            raw = runner.trace(beam_dir, _RAY_TIME)
            length, lit = ray_results(raw, seeds.seeds, boundary, values["window_patches"])
            total += irradiance(beam["flux_w_m2"], values["absorption_coefficient_1_m"],
                                length, lit)[seeds.inverse]
        runner.check_cancel()
        ends = np.cumsum([0, *[len(points) for points in samples]])
        result.track_g_w_m2 = [total[a:b] for a, b in zip(ends[:-1], ends[1:], strict=True)]
        result.track_shift_m = [seeds.shift[a:b] for a, b in zip(ends[:-1], ends[1:], strict=True)]
        result.field_g_w_m2 = total[ends[-1]:] if with_field else None
        result.status = "finished"
    except _Refused as exc:
        result.reasons, result.limit = (str(exc),), exc.limit
    except (VelocityError, TrackReadingError, LightRayError) as exc:
        result.reasons = (str(exc),)
    result.tool_runs, result.tool_versions = tuple(runner.runs), runner.versions
    return result
