"""Reading native ``streamLine`` output and turning it into timed tracks (spec 504).

The ``vtk`` writer stores one inline base64 block per array with a UInt64 length header. Its
connectivity block declares four times its real length, so it is read by the number of points.
The tool writes no time: over a segment between two samples ``dt = ds (1/u0 + 1/u1) / 2``.
Timing stops at the last sample above the stagnation floor.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from app.modules.bluecad.cfd_pipe.boundary_faces import Boundary
from app.modules.bluecad.cfd_pipe.light_settings import (
    MIN_SEED_SHIFT_M,
    SEED_SHIFT_SINGLE_STEPS,
    STAGNATION_FLOOR_FRACTION,
)

_PIECE = re.compile(rb"<Piece NumberOfPoints='(\d+)' NumberOfLines='(\d+)'>")
_ARRAY = re.compile(rb"<DataArray [^>]*Name='([^']+)'[^>]*format='binary'>")


class TrackReadingError(ValueError):
    """The tool output cannot be read, or does not answer the seeds that were given."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class RawTracks:
    points: np.ndarray  # (n, 3) m, single precision widened
    starts: np.ndarray  # first point of each track
    stops: np.ndarray  # one past the last point of each track
    velocity: np.ndarray  # (n, 3) m/s

    def __len__(self) -> int:
        return len(self.starts)


def no_tracks() -> RawTracks:
    return RawTracks(np.empty((0, 3)), np.empty(0, np.int64), np.empty(0, np.int64), np.empty((0, 3)))


def read_track_vtp(path: Path) -> RawTracks:
    data = Path(path).read_bytes()
    piece = _PIECE.search(data)
    if piece is None or b"header_type='UInt64'" not in data or b"byte_order='LittleEndian'" not in data:
        raise TrackReadingError("TRACK_FILE_INVALID", "not a little-endian vtk PolyData file with UInt64 headers")
    count, lines = int(piece.group(1)), int(piece.group(2))
    blocks = {}
    for match in _ARRAY.finditer(data):
        end = data.find(b"<", match.end())
        blocks[match.group(1).decode()] = (match.end(), end)

    def array(name: str, dtype: str, size: int) -> np.ndarray:
        if name not in blocks:
            raise TrackReadingError("TRACK_FILE_INVALID", f"no {name} array")
        start, end = blocks[name]
        try:
            raw = base64.b64decode(data[start:end].strip(), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise TrackReadingError("TRACK_FILE_INVALID", f"{name} is not base64") from exc
        needed = size * np.dtype(dtype).itemsize
        if len(raw) - 8 < needed:
            raise TrackReadingError("TRACK_FILE_INVALID", f"{name} is shorter than {size} values")
        return np.frombuffer(raw, dtype, size, offset=8)

    points = array("Points", "<f4", 3 * count).reshape(count, 3).astype(float)
    velocity = array("U", "<f4", 3 * count).reshape(count, 3).astype(float)
    stops = array("offsets", "<i4", lines).astype(np.int64)
    connectivity = array("connectivity", "<i4", count)
    starts = np.concatenate(([0], stops[:-1])) if lines else stops
    if (count > 0 and lines == 0) or (
        lines > 0 and (stops[-1] != count or (np.diff(np.concatenate(([0], stops))) < 1).any())
    ):
        raise TrackReadingError("TRACK_FILE_INVALID", "line offsets do not cover the points")
    if not np.array_equal(connectivity, np.arange(count)):
        raise TrackReadingError("TRACK_FILE_INVALID", "lines do not list their points in order")
    if not (np.isfinite(points).all() and np.isfinite(velocity).all()):
        raise TrackReadingError("TRACK_NOT_FINITE", "non-finite position or velocity")
    return RawTracks(points, starts, stops, velocity)


def single_precision_shift(points: np.ndarray) -> np.ndarray:
    """``max(1e-7 m, 4 single-precision steps of the largest coordinate)`` for each point."""
    largest = np.abs(np.asarray(points, dtype=float).reshape(-1, 3)).max(axis=1).astype(np.float32)
    return np.maximum(MIN_SEED_SHIFT_M, SEED_SHIFT_SINGLE_STEPS * np.spacing(largest).astype(float))


def match_seeds(first_points: np.ndarray, seeds: np.ndarray) -> list[int]:
    """The seed of each track, by its first point. A seed with no track was dropped by the tool."""
    seeds = np.asarray(seeds, dtype=float).reshape(-1, 3)
    free = np.ones(len(seeds), dtype=bool)
    tolerance = single_precision_shift(seeds)
    matched = []
    for point in np.asarray(first_points, dtype=float).reshape(-1, 3):
        distance = np.where(free, np.linalg.norm(seeds - point, axis=1), np.inf)
        index = int(np.argmin(distance))
        if not distance[index] <= tolerance[index]:
            raise TrackReadingError("TRACK_WITHOUT_SEED", f"a track starts at {point.tolist()}, at no seed")
        free[index] = False
        matched.append(index)
    return matched


def segment_times(points: np.ndarray, speeds: np.ndarray, floor: float) -> np.ndarray:
    """Times of the leading samples whose speed is at least the floor."""
    slow = np.nonzero(speeds < floor)[0]
    timed = int(slow[0]) if len(slow) else len(speeds)
    if timed == 0:
        return np.empty(0)
    length = np.linalg.norm(np.diff(points[:timed], axis=0), axis=1)
    steps = length * 0.5 * (1.0 / speeds[:timed - 1] + 1.0 / speeds[1:timed])
    return np.concatenate(([0.0], np.cumsum(steps)))


def assemble_tracks(raw: RawTracks, seeds: Sequence[Sequence[float]], boundary: Boundary, *, outlet: str,
                    life_time: int, mean_inlet_speed: float) -> dict[str, Any]:
    """Tracks in seed order with their times and how each ended, the dropped seeds and the speed floor.

    ``end`` is ``outlet``, ``patch`` (a wall or another patch), ``step_limit``, ``stagnation`` or
    ``unexplained``. Only ``complete`` tracks (on the outlet with every sample timed) enter a
    distribution.
    """
    if not (np.isfinite(mean_inlet_speed) and mean_inlet_speed > 0):
        raise TrackReadingError("INLET_SPEED_INVALID", "the mean inlet speed must be positive")
    floor = STAGNATION_FLOOR_FRACTION * float(mean_inlet_speed)
    matched = match_seeds(raw.points[raw.starts], np.asarray(seeds, dtype=float))
    tracks = []
    for track, seed_index in enumerate(matched):
        raw_points = raw.points[raw.starts[track]:raw.stops[track]]
        raw_speeds = np.linalg.norm(raw.velocity[raw.starts[track]:raw.stops[track]], axis=1)
        samples = len(raw_points)
        # Check slow/zero-speed samples before collapsing coincident single-precision points so a slow sample
        # at a duplicate coordinate is never erased and misclassified as complete.
        raw_slow = np.nonzero(raw_speeds < floor)[0]
        on_boundary = set(boundary.hits(raw_points[raw_slow])[0].tolist()) if len(raw_slow) else set()
        stagnated = len(on_boundary) < len(raw_slow)

        # Two samples that coincide in single precision carry no length; keep the lowest speed at each point.
        keep = np.concatenate(([True], (np.diff(raw_points, axis=0) != 0).any(axis=1)))
        points = raw_points[keep]
        speeds = np.minimum.reduceat(raw_speeds, np.nonzero(keep)[0])
        times = segment_times(points, speeds, floor)
        if len(times) > 1 and not (np.diff(times) > 0).all():
            raise TrackReadingError("TIMES_NOT_INCREASING", f"track of seed {seed_index} has non-increasing times")

        _, triangles = boundary.hits(points[-1:])
        names = sorted({boundary.names[index] for index in boundary.patch[triangles]})
        end_patch = None
        if outlet in names:
            end, end_patch = "stagnation" if stagnated else "outlet", outlet
        elif names:
            end, end_patch = "patch", names[0]
        elif stagnated:
            end = "stagnation"
        elif samples >= life_time:
            end = "step_limit"
        else:
            end = "unexplained"
        complete = end == "outlet" and len(times) == len(points)
        tracks.append({
            "seed_index": seed_index, "seed": [float(v) for v in seeds[seed_index]],
            "end": end, "end_patch": end_patch, "complete": complete, "samples": samples,
            "points": points, "speeds": speeds, "times": times,
        })
    tracks.sort(key=lambda item: int(item["seed_index"]))  # type: ignore[call-overload]
    dropped = sorted(set(range(len(seeds))) - set(matched))
    return {"tracks": tracks, "dropped_seeds": [{"seed_index": i, "seed": [float(v) for v in seeds[i]]}
                                                for i in dropped],
            "stagnation_floor_m_s": floor}
