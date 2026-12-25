"""Collimated light in a homogeneous absorbing fluid, from the native tracker run along the beam (spec 504).

``G = q exp(-k s)``: ``s`` is the length of the ray traced backwards from the point to the wall. A ray
ending on a window patch is lit; on any other patch it is in shadow and ``G = 0``. A ray that is
missing, or that ends away from the boundary, is an error and never a zero.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree

from app.modules.bluecad.cfd_pipe.boundary_faces import Boundary
from app.modules.bluecad.cfd_pipe.streamline_reading import RawTracks, single_precision_shift

_SAME_WALL_COSINE = 0.9  # faces closer in direction than this are one wall for the inward shift


class LightRayError(ValueError):
    def __init__(self, code: str, count: int, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.count = count


@dataclass(frozen=True)
class RaySeeds:
    seeds: np.ndarray  # (u, 3) distinct single-precision seeds sent to the tool
    inverse: np.ndarray  # seed of each requested point
    shift: np.ndarray  # inward shift applied to each requested point, 0 inside the fluid (m)


def ray_seeds(points: np.ndarray, boundary: Boundary) -> RaySeeds:
    """Move points on the boundary a little inside, along the inward normal of each face they lie on."""
    points = np.array(points, dtype=float).reshape(-1, 3)
    if not np.isfinite(points).all():
        raise LightRayError("RAY_POINT_NOT_FINITE", 0, "non-finite point")
    step = single_precision_shift(points)
    moved = points.copy()
    shift = np.zeros(len(points))
    on_point, triangle = boundary.hits(points)
    order = np.argsort(on_point, kind="stable")
    on_point, triangle = on_point[order], triangle[order]
    for index, start, count in zip(*np.unique(on_point, return_index=True, return_counts=True), strict=True):
        used: list[np.ndarray] = []
        for normal in boundary.inward[triangle[start:start + count]]:
            if all(float(normal @ other) < _SAME_WALL_COSINE for other in used):
                used.append(normal)
        offset = step[index] * np.sum(used, axis=0)
        moved[index] += offset
        shift[index] = float(np.linalg.norm(offset))
    unique, inverse = np.unique(moved.astype(np.float32), axis=0, return_inverse=True)
    return RaySeeds(unique.astype(float), inverse.reshape(-1), shift)


def ray_results(raw: RawTracks, seeds: np.ndarray, boundary: Boundary,
                window: Sequence[str]) -> tuple[np.ndarray, np.ndarray]:
    """Length travelled in the fluid and whether it is lit, for each seed."""
    count = len(seeds)
    if len(raw):
        if count == 0:
            raise LightRayError("RAY_WITHOUT_SEED", len(raw), "a ray starts at no seed")
        first = raw.points[raw.starts]
        distance, index = cKDTree(seeds).query(first)
        if (distance > single_precision_shift(seeds)[np.minimum(index, count - 1)]).any():
            raise LightRayError("RAY_WITHOUT_SEED", 0, "a ray starts at no seed")
    else:
        index = np.empty(0, np.int64)
    answered = np.bincount(index, minlength=count)
    if (answered == 0).any():
        lost = int((answered == 0).sum())
        raise LightRayError("RAY_LOST", lost, f"{lost} of {count} seeds returned no ray")
    if (answered > 1).any():
        raise LightRayError("RAY_WITHOUT_SEED", int((answered > 1).sum()), "a seed returned more than one ray")

    travelled = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(raw.points, axis=0), axis=1))))
    length, lit, reached = np.empty(count), np.zeros(count, dtype=bool), np.zeros(count, dtype=bool)
    length[index] = travelled[raw.stops - 1] - travelled[raw.starts]
    ray, triangle = boundary.hits(raw.points[raw.stops - 1])
    reached[index[ray]] = True
    is_window = np.array([name in set(window) for name in boundary.names])
    lit[index[ray[is_window[boundary.patch[triangle]]]]] = True  # on an edge shared with a window: lit
    if not reached.all():
        away = int((~reached).sum())
        raise LightRayError("RAY_END_NOT_ON_BOUNDARY", away,
                            f"{away} rays end on no boundary face (for example cut by the step limit)")
    return length, lit


def irradiance(flux_w_m2: float, absorption_1_m: float, length_m: np.ndarray, lit: np.ndarray) -> np.ndarray:
    """``q exp(-k s)`` where lit, 0 in shadow."""
    return np.where(lit, float(flux_w_m2) * np.exp(-float(absorption_1_m) * np.asarray(length_m, dtype=float)), 0.0)
