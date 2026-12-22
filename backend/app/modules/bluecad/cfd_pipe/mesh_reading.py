"""Independent reading of a snapped mesh against the CAD it came from (spec 478).

The mesh files are parsed here, not through OpenFOAM, and face areas, cell volumes and
cell centres are computed with OpenFOAM's own decomposition: face triangles around the
average point, cell pyramids around the mean face centre. Every cell centre is classified
by the CAD kernel's solid classifier against the fluid (enclosure less solid, or the enclosure
interior when there is no internal solid) with the region tolerance; a centre it reports on a boundary or outside the fluid refuses the mesh. Its "on"
state is a classifier tolerance, exact on planar faces but ray-dependent on curved faces
within about one tolerance, so it is not a distance measurement. The
fluid volume and the area of every mapped patch are compared with the CAD within declared
bands, and the cells must form one face-connected region. Centre classification cannot
prove that no cell crosses the solid; the result says so and claims nothing stronger.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import numpy as np

from app.modules.bluecad.cfd_pipe.mesh_location import _fluid
from app.modules.bluecad.cfd_pipe.region_mapping import CheckedRegion, metres_per_unit

DEFAULT_BANDS = {"volume_relative": 0.01, "area_relative": 0.02}
LIMITATION = ("Cell centres are classified, not whole cells: a cell crossing the solid with its centre in the "
              "fluid is not detected.")
_HEADER_END = re.compile(r"^\s*(\d+)\s*\n\s*\(", re.MULTILINE)
_PATCH = re.compile(r"^\s*([^\s{}();\"]+)\s*\{([^{}]*)\}", re.MULTILINE)
_ENTRY = re.compile(r"\b(nFaces|startFace)\s+(\d+)\s*;")


class MeshReadingError(ValueError):
    """The mesh files cannot be read as an ASCII polyMesh."""


def _body(path: Path) -> tuple[int, str]:
    text = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
    start = text.find("}", text.find("FoamFile")) + 1 if "FoamFile" in text else 0
    match = _HEADER_END.search(text, start)
    if match is None:
        raise MeshReadingError(f"{path.name}: no ASCII list")
    return int(match.group(1)), text[match.end():text.rindex(")")]


def _labels(path: Path) -> np.ndarray:
    count, body = _body(path)
    values = np.array(body.split(), dtype=np.int64)
    if values.size != count:
        raise MeshReadingError(f"{path.name}: {values.size} entries, header says {count}")
    return values


def read_polymesh(polymesh: Path) -> dict[str, Any]:
    """Parse points, faces, owner, neighbour and boundary of an ASCII polyMesh."""
    count, body = _body(polymesh / "points")
    points = np.array(body.replace("(", " ").replace(")", " ").split(), dtype=float).reshape(-1, 3)
    if len(points) != count:
        raise MeshReadingError(f"points: {len(points)} entries, header says {count}")
    count, body = _body(polymesh / "faces")
    faces = [[int(v) for v in item.split()] for item in re.findall(r"\d+\s*\(([^()]*)\)", body)]
    if len(faces) != count or any(len(face) < 3 for face in faces):
        raise MeshReadingError(f"faces: {len(faces)} readable faces, header says {count}")
    boundary = re.sub(r"/\*.*?\*/|//[^\n]*", "", (polymesh / "boundary").read_text(encoding="utf-8"), flags=re.DOTALL)
    patches = {}
    for name, entries in _PATCH.findall(boundary):
        values = dict(_ENTRY.findall(entries))
        if "nFaces" in values and "startFace" in values:
            patches[name] = (int(values["startFace"]), int(values["nFaces"]))
    mesh = {"points": points, "faces": faces, "owner": _labels(polymesh / "owner"),
            "neighbour": _labels(polymesh / "neighbour"), "patches": patches}
    _check_topology(mesh)
    return mesh


def _check_topology(mesh: dict[str, Any]) -> None:
    """Refuse labels out of range and boundary patches that do not tile the boundary faces in order."""
    faces, owner, neighbour = mesh["faces"], mesh["owner"], mesh["neighbour"]
    if len(owner) != len(faces) or len(neighbour) > len(faces):
        raise MeshReadingError(f"{len(faces)} faces, {len(owner)} owners, {len(neighbour)} neighbours")
    labels = np.fromiter((label for face in faces for label in face), dtype=np.int64)
    if labels.min(initial=0) < 0 or labels.max(initial=0) >= len(mesh["points"]):
        raise MeshReadingError("a face refers to a point that does not exist")
    if (owner < 0).any() or (neighbour < 0).any():
        raise MeshReadingError("negative owner or neighbour label")
    if (neighbour <= owner[: len(neighbour)]).any():
        raise MeshReadingError("an internal face has a neighbour not above its owner")
    expected = len(neighbour)
    for name, (start, count) in sorted(mesh["patches"].items(), key=lambda item: item[1]):
        if start != expected:
            raise MeshReadingError(f"patch {name} starts at face {start}, expected {expected}")
        expected += count
    if expected != len(faces):
        raise MeshReadingError(f"boundary patches end at face {expected}, the mesh has {len(faces)} faces")


def face_geometry(points: np.ndarray, faces: list[list[int]]) -> tuple[np.ndarray, np.ndarray]:
    """Face centres and area vectors, as OpenFOAM's primitiveMesh computes them."""
    centres = np.empty((len(faces), 3))
    areas = np.empty((len(faces), 3))
    by_size: dict[int, list[int]] = {}
    for index, face in enumerate(faces):
        by_size.setdefault(len(face), []).append(index)
    for size, indices in by_size.items():
        rows = np.array(indices)
        vertices = points[np.array([faces[i] for i in indices])]  # (n, size, 3)
        if size == 3:
            centres[rows] = vertices.mean(axis=1)
            areas[rows] = 0.5 * np.cross(vertices[:, 1] - vertices[:, 0], vertices[:, 2] - vertices[:, 0])
            continue
        estimate = vertices.mean(axis=1, keepdims=True)
        following = np.roll(vertices, -1, axis=1)
        normals = np.cross(following - vertices, estimate - vertices)  # twice the triangle area vectors
        triangle_centres = vertices + following + estimate
        total = normals.sum(axis=1)
        unit = total / np.linalg.norm(total, axis=1, keepdims=True)
        magnitudes = np.einsum("ntk,nk->nt", normals, unit)
        centres[rows] = np.einsum("nt,ntk->nk", magnitudes, triangle_centres) / (3 * magnitudes.sum(axis=1))[:, None]
        areas[rows] = 0.5 * total
    return centres, areas


def cell_geometry(mesh: dict[str, Any], face_centres: np.ndarray,
                  face_areas: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Cell centres and volumes from face pyramids around the mean face centre."""
    owner, neighbour = mesh["owner"], mesh["neighbour"]
    cells = int(max(owner.max(), neighbour.max(initial=0))) + 1
    internal = len(neighbour)
    sums, counts = np.zeros((cells, 3)), np.zeros(cells)
    np.add.at(sums, owner, face_centres)
    np.add.at(counts, owner, 1)
    np.add.at(sums, neighbour, face_centres[:internal])
    np.add.at(counts, neighbour, 1)
    estimate = sums / counts[:, None]
    volumes, moments = np.zeros(cells), np.zeros((cells, 3))
    for side, cell_ids, sign in ((slice(None), owner, 1.0), (slice(0, internal), neighbour, -1.0)):
        fc, sf = face_centres[side], face_areas[side]
        pyramid = sign * np.einsum("nk,nk->n", sf, fc - estimate[cell_ids])
        np.add.at(volumes, cell_ids, pyramid)
        np.add.at(moments, cell_ids, pyramid[:, None] * (0.75 * fc + 0.25 * estimate[cell_ids]))
    return moments / volumes[:, None], volumes / 3.0


def _components(cells: int, owner: np.ndarray, neighbour: np.ndarray) -> int:
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components

    internal = owner[: len(neighbour)]
    graph = coo_matrix((np.ones(len(neighbour)), (internal, neighbour)), shape=(cells, cells))
    return int(connected_components(graph, directed=False)[0])


def _classify(region: CheckedRegion, centres: np.ndarray) -> dict[str, int]:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_ON

    classifier = BRepClass3d_SolidClassifier(_fluid(region).wrapped)
    counts = {"inside": 0, "on_boundary": 0, "outside": 0}
    for x, y, z in centres:
        classifier.Perform(gp_Pnt(float(x), float(y), float(z)), region.tolerance_m)
        state = classifier.State()
        counts["inside" if state == TopAbs_IN else "on_boundary" if state == TopAbs_ON else "outside"] += 1
    return counts


def read_mesh_against_cad(region: CheckedRegion, polymesh: Path,
                          bands: dict[str, float] | None = None) -> dict[str, Any]:
    """Measure the mesh and return a record with ``status`` ``agrees`` or ``refused`` and its reasons."""
    bands = {**DEFAULT_BANDS, **(bands or {})}
    record: dict[str, Any] = {"bands": bands, "limitation": LIMITATION, "reasons": []}
    reasons: list[str] = record["reasons"]
    try:
        mesh = read_polymesh(polymesh)
    except (MeshReadingError, OSError, ValueError) as exc:
        reasons.append(f"mesh files unreadable: {exc}")
        return {**record, "status": "refused"}
    with np.errstate(divide="ignore", invalid="ignore"):
        face_centres, face_areas = face_geometry(mesh["points"], mesh["faces"])
        centres, volumes = cell_geometry(mesh, face_centres, face_areas)
    if not (np.isfinite(centres).all() and np.isfinite(volumes).all() and np.isfinite(face_areas).all()):
        reasons.append("non-finite face area, cell volume or cell centre")
        return {**record, "status": "refused"}
    cells = len(volumes)
    record["cells"] = cells
    if (volumes <= 0).any():
        reasons.append(f"{int((volumes <= 0).sum())} cells have no positive volume")

    fluid_volume = float(volumes.sum())
    cad_volume = region.fluid_volume_m3
    record["volume"] = {"mesh_m3": fluid_volume, "cad_m3": cad_volume,
                        "relative_error": abs(fluid_volume - cad_volume) / cad_volume if cad_volume > 0 else math.inf}
    if not record["volume"]["relative_error"] <= bands["volume_relative"]:
        reasons.append(f"fluid volume differs from the CAD by {record['volume']['relative_error']:.3%}, "
                       f"above the band of {bands['volume_relative']:.3%}")

    magnitudes = np.linalg.norm(face_areas, axis=1)
    mapping = region.mapping
    record["patches"] = {}
    for role in mapping.roles:
        patch = getattr(mapping, role)
        source = region.solid if role == "solid_wall" and region.solid is not None else region.enclosure
        cad_area = sum(float(region.faces[identity].area) for identity in patch.faces) * metres_per_unit(source.units) ** 2
        start, count = mesh["patches"].get(patch.name, (0, 0))
        area = float(magnitudes[start:start + count].sum())
        error = abs(area - cad_area) / cad_area if cad_area > 0 else math.inf
        record["patches"][patch.name] = {"faces": count, "mesh_m2": area, "cad_m2": cad_area, "relative_error": error}
        if count == 0:
            reasons.append(f"patch {patch.name} has no faces")
        elif not error <= bands["area_relative"]:
            reasons.append(f"patch {patch.name} area differs from the CAD by {error:.3%}, "
                           f"above the band of {bands['area_relative']:.3%}")
    mapped = {getattr(mapping, role).name for role in mapping.roles}
    unmapped = {name: count for name, (_, count) in mesh["patches"].items() if name not in mapped and count}
    if unmapped:
        reasons.append(f"faces on unmapped patches: {unmapped}")

    record["regions"] = _components(cells, mesh["owner"], mesh["neighbour"])
    if record["regions"] != 1:
        reasons.append(f"the cells form {record['regions']} disconnected regions, not one")
    record["centres"] = _classify(region, centres)
    if record["centres"]["outside"]:
        reasons.append(f"{record['centres']['outside']} cell centres are outside the fluid (inside the solid or "
                       "outside the enclosure)")
    if record["centres"]["on_boundary"]:
        reasons.append(f"{record['centres']['on_boundary']} cell centres the classifier puts on a boundary at the tolerance")
    return {**record, "status": "refused" if reasons else "agrees"}
