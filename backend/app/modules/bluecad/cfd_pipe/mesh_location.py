"""Checked ``locationInMesh`` for the generic snappy path (spec 478, typed contract).

The point must lie strictly inside the fluid, outside the internal solid (when there is one)
and off every mesh face, including after refinement. Candidates are the fluid volume centroid, then a
7 x 7 x 7 lattice inside the enclosure bounds in lexicographic order; each is offset by
``0.3141`` of a background cell size on every axis, so it stays off background faces and
off their refinement halvings. The first candidate the kernel classifies as fluid, with
clearance above both the distance tolerance and one finest-level cell size, is taken. A
user-edited point passes the same checks without the offset.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import product
from typing import Any

from app.modules.bluecad.cfd_pipe.region_mapping import CheckedRegion, _metre_shape, metres_per_unit
from app.modules.bluecad.cfd_pipe.snappy_settings import MeshSettingError, MeshSettingsAdmission, background_vertices

OFFSET_FRACTION = 0.3141
LATTICE = 7
Point = tuple[float, float, float]


def _point(values: Any) -> Point:
    x, y, z = (float(v) for v in values)
    return (x, y, z)


@dataclass(frozen=True)
class MeshLocation:
    point: Point
    origin: str  # "centroid", "lattice" or "user"
    candidate: int  # 0 for the centroid, 1.. for lattice points in order, -1 for a user point
    clearance_m: float
    required_clearance_m: float


def enclosure_bounds_m(region: CheckedRegion) -> tuple[Point, Point]:
    """Mapped enclosure bounding box in metres, the input of the background block."""
    scale = metres_per_unit(region.enclosure.units)
    box = region.enclosure.shape.bounding_box()
    return _point(v * scale for v in box.min), _point(v * scale for v in box.max)


def _cell_sizes(region: CheckedRegion, admission: MeshSettingsAdmission) -> tuple[tuple[float, ...], float]:
    vertices = background_vertices(*enclosure_bounds_m(region), admission.values["padding_fraction"])
    low, high = vertices[0], vertices[6]
    cells = tuple((high[i] - low[i]) / admission.values["blocks"][i] for i in range(3))
    level = max(admission.values["surfaceLevel"][1], admission.values["featureLevel"])
    return cells, max(cells) / 2**level


def _fluid(region: CheckedRegion) -> Any:
    import build123d as bd

    outer = _metre_shape(region.enclosure.shape, metres_per_unit(region.enclosure.units), bd)
    if region.solid is None:  # no internal body: the fluid is the enclosure interior
        return outer
    inner = _metre_shape(region.solid.shape, metres_per_unit(region.solid.units), bd)
    return outer - inner


def _clearance(fluid: Any, point: Point, tolerance: float) -> float | None:
    """Distance to the nearest fluid boundary, or None when the kernel does not classify the point as fluid."""
    import build123d as bd

    vector = bd.Vector(*point)
    if not fluid.is_inside(vector, tolerance):
        return None
    return min(float(shell.distance_to(vector)) for shell in fluid.shells())


def select_location(region: CheckedRegion, admission: MeshSettingsAdmission,
                    user_point: Point | None = None) -> MeshLocation:
    """Return the first qualifying point, or check the user's point; refuse when none qualifies."""
    cells, finest = _cell_sizes(region, admission)
    required = max(region.tolerance_m, finest)
    try:
        fluid = _fluid(region)
    except Exception as exc:
        raise MeshSettingError("LOCATION_UNVERIFIED", "locationInMesh", "fluid region cannot be rebuilt") from exc
    if user_point is not None:
        if len(user_point) != 3 or not all(
            isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) for v in user_point
        ):
            raise MeshSettingError("LOCATION_INVALID", "locationInMesh", "must be a finite point in metres")
        point = _point(user_point)
        clearance = _clearance(fluid, point, region.tolerance_m)
        if clearance is None or clearance <= required:
            raise MeshSettingError("LOCATION_INVALID", "locationInMesh",
                                   "must be inside the fluid with clearance above the tolerance and one finest cell",
                                   {"point": point, "clearance_m": clearance, "required_clearance_m": required})
        return MeshLocation(point, "user", -1, clearance, required)
    low, high = enclosure_bounds_m(region)
    centroid = fluid.center()
    candidates: list[tuple[str, Point]] = [("centroid", _point((centroid.X, centroid.Y, centroid.Z)))]
    fractions = [(i + 1) / (LATTICE + 1) for i in range(LATTICE)]
    candidates += [("lattice", _point(low[a] + f[a] * (high[a] - low[a]) for a in range(3)))
                   for f in product(fractions, repeat=3)]
    for index, (origin, base) in enumerate(candidates):
        point = _point(base[a] + OFFSET_FRACTION * cells[a] for a in range(3))
        clearance = _clearance(fluid, point, region.tolerance_m)
        if clearance is not None and clearance > required:
            return MeshLocation(point, origin, index, clearance, required)
    raise MeshSettingError("LOCATION_NOT_FOUND", "locationInMesh",
                           "no centroid or lattice point is inside the fluid with enough clearance; "
                           "edit the point or the background and refinement settings",
                           {"required_clearance_m": required, "candidates": len(candidates)})
