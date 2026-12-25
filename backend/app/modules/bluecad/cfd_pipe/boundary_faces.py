"""The boundary of a checked mesh as the tracker sees it (spec 504).

The tool tracks through tetrahedra: each face is a fan of triangles from its tet base point, the
first face point for which every tetrahedron of the fan with the owner cell centre has positive
volume (``polyMeshTetDecomposition::findBasePoint``; the first point when none has). A warped face
of a snapped mesh is only where the tool ends a track with that split, so end points are matched
to these triangles.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

from app.modules.bluecad.cfd_pipe.light_settings import BOUNDARY_TOLERANCE_M
from app.modules.bluecad.cfd_pipe.mesh_reading import cell_geometry, face_geometry

_CHUNK = 100_000
_MAX_GRID_CELLS = 2**60
_MIN_GRID_REGISTRATIONS = 500_000
_MAX_GRID_REGISTRATIONS = 5_000_000


@dataclass(frozen=True)
class Boundary:
    triangles: np.ndarray  # (t, 3, 3) metres
    patch: np.ndarray  # (t,) index into names
    names: tuple[str, ...]
    inward: np.ndarray  # (t, 3) unit normals into the fluid
    tolerance: float
    cell_size: float
    low: np.ndarray
    shape: np.ndarray
    keys: np.ndarray  # sorted grid cell of each (cell, triangle) registration
    members: np.ndarray  # triangle of each registration

    def hits(self, points: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Every (point, triangle) pair closer than the tolerance."""
        points = np.asarray(points, dtype=float).reshape(-1, 3)
        found_points, found_triangles = [np.empty(0, np.int64)], [np.empty(0, np.int64)]
        for start in range(0, len(points), _CHUNK):
            chunk = points[start:start + _CHUNK]
            cell = np.floor((chunk - self.low) / self.cell_size).astype(np.int64)
            inside = ((cell >= 0) & (cell < self.shape)).all(axis=1)
            ids = np.nonzero(inside)[0]
            key = np.ravel_multi_index(cell[ids].T, tuple(self.shape))
            first = np.searchsorted(self.keys, key, "left")
            count = np.searchsorted(self.keys, key, "right") - first
            point = np.repeat(ids, count)
            offset = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count)
            triangle = self.members[np.repeat(first, count) + offset]
            near = _distance(chunk[point], self.triangles[triangle]) <= self.tolerance
            found_points.append(point[near] + start)
            found_triangles.append(triangle[near])
        return np.concatenate(found_points), np.concatenate(found_triangles)


def _segment_distance(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    ab = b - a
    squared = np.einsum("nk,nk->n", ab, ab)
    along = np.einsum("nk,nk->n", p - a, ab) / np.where(squared > 0, squared, 1.0)
    return np.linalg.norm(p - a - np.clip(along, 0.0, 1.0)[:, None] * ab, axis=1)


def _distance(p: np.ndarray, triangles: np.ndarray) -> np.ndarray:
    """Point to triangle distance, row by row."""
    a, b, c = triangles[:, 0], triangles[:, 1], triangles[:, 2]
    normal = np.cross(b - a, c - a)
    length = np.linalg.norm(normal, axis=1)
    unit = normal / np.where(length > 0, length, 1.0)[:, None]
    height = np.einsum("nk,nk->n", p - a, unit)
    foot = p - height[:, None] * unit
    inside = length > 0
    for start, end in ((a, b), (b, c), (c, a)):
        inside &= np.einsum("nk,nk->n", np.cross(end - start, foot - start), unit) >= 0
    edges = np.minimum(np.minimum(_segment_distance(p, a, b), _segment_distance(p, b, c)),
                       _segment_distance(p, c, a))
    return np.where(inside, np.abs(height), edges)


def _base_points(vertices: np.ndarray, centres: np.ndarray) -> np.ndarray:
    """Tet base point of faces of one size: ``vertices`` (n, size, 3), ``centres`` of the owner cells."""
    size = vertices.shape[1]
    chosen = np.full(len(vertices), -1)
    for base in range(size):
        ring = np.roll(vertices, -base, axis=1) - centres[:, None, :]
        volumes = np.einsum("nk,ntk->nt", ring[:, 0], np.cross(ring[:, 1:-1], ring[:, 2:]))
        good = (volumes > 0).all(axis=1) & (chosen < 0)
        chosen[good] = base
    return np.maximum(chosen, 0)


def boundary_of(mesh: dict[str, Any], tolerance: float = BOUNDARY_TOLERANCE_M) -> Boundary:
    """``mesh`` as ``mesh_reading.read_polymesh`` returns it."""
    face_centres, face_areas = face_geometry(mesh["points"], mesh["faces"])
    cell_centres, _ = cell_geometry(mesh, face_centres, face_areas)
    names = tuple(sorted(name for name, (_, count) in mesh["patches"].items() if count))
    points, owner, faces = mesh["points"], mesh["owner"], mesh["faces"]
    by_size: dict[int, list[tuple[int, int]]] = {}
    for index, name in enumerate(names):
        start, count = mesh["patches"][name]
        for face in range(start, start + count):
            by_size.setdefault(len(faces[face]), []).append((face, index))
    triangles, patch = [], []
    for size, rows in by_size.items():
        ids = np.array([face for face, _ in rows])
        labels = np.array([faces[face] for face in ids])
        bases = _base_points(points[labels], cell_centres[owner[ids]])
        ring = np.take_along_axis(labels, (bases[:, None] + np.arange(size)) % size, axis=1)
        for k in range(1, size - 1):
            triangles.append(points[ring[:, [0, k, k + 1]]])
            patch.append(np.array([index for _, index in rows]))
    tris = np.concatenate(triangles)
    patches = np.concatenate(patch)
    normal = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    length = np.linalg.norm(normal, axis=1)
    inward = -normal / np.where(length > 0, length, 1.0)[:, None]  # boundary faces point out of the mesh

    low_corner, high_corner = tris.min(axis=1) - tolerance, tris.max(axis=1) + tolerance
    extent = (high_corner - low_corner).max(axis=1)
    cell_size = float(max(2.0 * np.median(extent), 4.0 * tolerance))
    low = low_corner.min(axis=0)
    high = high_corner.max(axis=0)
    max_registrations = max(len(tris), min(_MAX_GRID_REGISTRATIONS, max(_MIN_GRID_REGISTRATIONS, 32 * len(tris))))
    for _ in range(64):
        shape_f = np.floor((high - low) / cell_size) + 1.0
        first_f = np.floor((low_corner - low) / cell_size)
        span_f = np.floor((high_corner - low) / cell_size) - first_f + 1.0
        total_count = float(np.prod(span_f, axis=1).sum())
        if float(np.prod(shape_f)) <= _MAX_GRID_CELLS and total_count <= max_registrations:
            break
        cell_size *= 2.0
    else:
        cell_size = float(max(np.max(high - low) * 2.0, 4.0 * tolerance))
    shape = np.floor((high - low) / cell_size).astype(np.int64) + 1
    first = np.floor((low_corner - low) / cell_size).astype(np.int64)
    span = np.floor((high_corner - low) / cell_size).astype(np.int64) - first + 1
    count = span.prod(axis=1)
    member = np.repeat(np.arange(len(tris)), count)
    offset = np.arange(count.sum()) - np.repeat(np.cumsum(count) - count, count)
    spans = span[member]
    steps = np.stack((offset // (spans[:, 1] * spans[:, 2]), (offset // spans[:, 2]) % spans[:, 1],
                      offset % spans[:, 2]), axis=1)
    key = np.ravel_multi_index((first[member] + steps).T, tuple(shape))
    order = np.argsort(key, kind="stable")
    return Boundary(tris, patches, names, inward, tolerance, cell_size, low, shape, key[order], member[order])
