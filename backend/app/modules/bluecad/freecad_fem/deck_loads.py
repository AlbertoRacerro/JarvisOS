"""External load on given nodes, rebuilt from the mesh and load cards of the written CalculiX deck (spec 503).

CalculiX's RF at a supported node is the internal nodal force, so a load applied to that node is not in it: the
reaction is RF minus that load. Distributed loads are lumped with CalculiX 2.21's own quadrature (4 Gauss points per
10-node tetrahedron for gravity, 3 per 6-node face for pressure, curved elements included) and repeated cards add,
as the solver does. A keyword or load label this module does not know is refused, never ignored.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from pathlib import Path

# Keywords of a FreeCAD static deck; only *CLOAD and *DLOAD among them apply a load.
_KNOWN = frozenset({"NODE", "ELEMENT", "NSET", "ELSET", "MATERIAL", "ELASTIC", "DENSITY", "EXPANSION", "PHYSICAL CONSTANTS",
                    "SOLID SECTION", "STEP", "STATIC", "BOUNDARY", "CLOAD", "DLOAD", "NODE FILE", "EL FILE", "NODE PRINT",
                    "EL PRINT", "OUTPUT", "END STEP"})
_NODES_PER_ELEMENT = {"C3D4": 4, "C3D10": 10}
# CalculiX face numbering P1..P4: corner nodes, then mid-side nodes; the tangent cross product points into the element.
_FACES = {1: (0, 1, 2, 4, 5, 6), 2: (0, 3, 1, 7, 8, 4), 3: (1, 3, 2, 8, 9, 5), 4: (2, 3, 0, 9, 7, 6)}
_EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
_A, _B = 0.585410196624969, 0.138196601125011
_TET_POINTS = ((_B, _B, _B), (_A, _B, _B), (_B, _A, _B), (_B, _B, _A))  # weight 1/24 each
_TRI_POINTS = ((1 / 6, 1 / 6), (2 / 3, 1 / 6), (1 / 6, 2 / 3))  # weight 1/6 each


class UncorrectableLoad(ValueError):
    """The deck holds something whose load on the supports cannot be computed."""


Vector = list[float]


def _tet10(point: tuple[float, float, float]) -> tuple[Vector, list[Vector]]:
    bary = (1.0 - sum(point), *point)
    slope = ((-1.0, -1.0, -1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    shape = [v * (2 * v - 1) for v in bary] + [4 * bary[a] * bary[b] for a, b in _EDGES]
    derivative = [[(4 * bary[i] - 1) * slope[i][k] for k in range(3)] for i in range(4)]
    derivative += [[4 * (bary[a] * slope[b][k] + bary[b] * slope[a][k]) for k in range(3)] for a, b in _EDGES]
    return shape, derivative


def _tri6(point: tuple[float, float]) -> tuple[Vector, list[Vector]]:
    r, s = point
    bary = (1.0 - r - s, r, s)
    slope = ((-1.0, -1.0), (1.0, 0.0), (0.0, 1.0))
    edges = _EDGES[:3]
    shape = [v * (2 * v - 1) for v in bary] + [4 * bary[a] * bary[b] for a, b in edges]
    derivative = [[(4 * bary[i] - 1) * slope[i][k] for k in range(2)] for i in range(3)]
    derivative += [[4 * (bary[a] * slope[b][k] + bary[b] * slope[a][k]) for k in range(2)] for a, b in edges]
    return shape, derivative


_TET_RULE = tuple(_tet10(p) for p in _TET_POINTS)
_TRI_RULE = tuple(_tri6(p) for p in _TRI_POINTS)


def _minus(a: Vector, b: Vector) -> Vector:
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _cross(a: Vector, b: Vector) -> Vector:
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _volume_weights(points: list[Vector]) -> Vector:
    """Integral of each shape function over the element."""
    if len(points) == 4:
        a, b, c = (_minus(points[i], points[0]) for i in (1, 2, 3))
        return [sum(x * y for x, y in zip(a, _cross(b, c), strict=True)) / 24.0] * 4
    out = [0.0] * 10
    for shape, derivative in _TET_RULE:
        columns = [[sum(points[n][i] * derivative[n][k] for n in range(10)) for i in range(3)] for k in range(3)]
        det = sum(x * y for x, y in zip(columns[0], _cross(columns[1], columns[2]), strict=True))
        out = [w + det * n / 24.0 for w, n in zip(out, shape, strict=True)]
    return out


def _face_vectors(points: list[Vector]) -> list[Vector]:
    """Integral of each face shape function times the inward area vector."""
    if len(points) == 3:
        normal = _cross(_minus(points[1], points[0]), _minus(points[2], points[0]))
        return [[c / 6.0 for c in normal]] * 3
    out = [[0.0, 0.0, 0.0] for _ in range(6)]
    for shape, derivative in _TRI_RULE:
        tangents = [[sum(points[n][i] * derivative[n][k] for n in range(6)) for i in range(3)] for k in range(2)]
        normal = _cross(tangents[0], tangents[1])
        for n in range(6):
            out[n] = [v + shape[n] * c / 6.0 for v, c in zip(out[n], normal, strict=True)]
    return out


def _cards(lines: Iterable[str]) -> Iterator[tuple[str, dict[str, str], list[str]]]:
    keyword = ""
    params: dict[str, str] = {}
    data: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("**"):
            continue
        if line.startswith("*"):
            if keyword:
                yield keyword, params, data
            head, *rest = line[1:].split(",")
            keyword = " ".join(head.upper().split())
            params = {k.strip().upper(): v.strip() for k, _, v in (item.partition("=") for item in rest) if k.strip()}
            data = []
        else:
            data.append(line)
    if keyword:
        yield keyword, params, data


def external_loads(inp_path: Path, nodes: set[int]) -> dict[int, Vector]:
    """Total external force the deck applies to each of ``nodes``."""
    try:
        return _external_loads(inp_path, nodes)
    except UncorrectableLoad:
        raise
    except (OSError, ValueError, KeyError, IndexError) as exc:
        raise UncorrectableLoad(f"il file di input di CalculiX non è leggibile ({type(exc).__name__})") from exc


def _external_loads(inp_path: Path, nodes: set[int]) -> dict[int, Vector]:
    coordinates: dict[int, Vector] = {}
    elements: dict[int, list[int]] = {}
    sets: dict[str, list[str]] = {}
    densities: list[float] = []
    concentrated: list[str] = []
    distributed: list[str] = []
    with inp_path.open(encoding="utf-8", errors="replace") as handle:
        for keyword, params, data in _cards(handle):
            if keyword not in _KNOWN:
                raise UncorrectableLoad(f"carico non calcolabile sui nodi vincolati: il file contiene *{keyword}")
            if keyword in ("CLOAD", "DLOAD"):
                if params:
                    raise UncorrectableLoad(f"carico non calcolabile sui nodi vincolati: *{keyword} con parametri {sorted(params)}")
                (concentrated if keyword == "CLOAD" else distributed).extend(data)
            elif keyword == "NODE":
                for line in data:
                    number, x, y, z = line.split(",")[:4]
                    coordinates[int(number)] = [float(x), float(y), float(z)]
            elif keyword == "ELEMENT":
                size = _NODES_PER_ELEMENT.get(params.get("TYPE", "").upper())
                if size is None:
                    raise UncorrectableLoad(f"carico non calcolabile: elementi {params.get('TYPE')} non gestiti")
                pending: list[int] = []
                members = sets.setdefault(params.get("ELSET", "").upper(), [])
                for line in data:
                    pending += [int(token) for token in line.split(",") if token.strip()]
                    if len(pending) >= size + 1:
                        elements[pending[0]] = pending[1:size + 1]
                        members.append(str(pending[0]))
                        pending = []
            elif keyword == "ELSET":
                if "GENERATE" in params:
                    raise UncorrectableLoad("carico non calcolabile: *ELSET GENERATE non gestito")
                sets.setdefault(params["ELSET"].upper(), []).extend(
                    token.strip().upper() for line in data for token in line.split(",") if token.strip())
            elif keyword == "DENSITY":
                densities += [float(line.split(",")[0]) for line in data]

    def expand(target: str, seen: tuple[str, ...] = ()) -> Iterator[int]:
        if target.isdigit():
            yield int(target)
            return
        if target in seen:
            raise UncorrectableLoad("carico non calcolabile: insiemi di elementi ricorsivi")
        for member in sets[target]:
            yield from expand(member, (*seen, target))

    loads: dict[int, Vector] = {node: [0.0, 0.0, 0.0] for node in nodes}

    def add(node: int, force: Iterable[float]) -> None:
        if node in loads:
            loads[node] = [a + b for a, b in zip(loads[node], force, strict=True)]

    for line in concentrated:
        number, dof, value = (token.strip() for token in line.split(",")[:3])
        if not number.isdigit() or dof not in ("1", "2", "3"):
            raise UncorrectableLoad("carico non calcolabile: *CLOAD su un insieme o su un grado di libertà non traslazionale")
        add(int(number), [float(value) if axis == int(dof) - 1 else 0.0 for axis in range(3)])
    for line in distributed:
        target, label, *values = (token.strip() for token in line.split(",") if token.strip())
        label = label.upper()
        for element in expand(target.upper()):
            ids = elements[element]
            if label in ("P1", "P2", "P3", "P4"):
                face = _FACES[int(label[1])]
                face_ids = [ids[i] for i in (face if len(ids) == 10 else face[:3])]
                if nodes.isdisjoint(face_ids):
                    continue
                for node, vector in zip(face_ids, _face_vectors([coordinates[n] for n in face_ids]), strict=True):
                    add(node, [float(values[0]) * c for c in vector])
            elif label == "GRAV":
                if nodes.isdisjoint(ids):
                    continue
                if len(densities) != 1:
                    raise UncorrectableLoad("carico non calcolabile: il peso proprio richiede una sola densità")
                magnitude, *direction = (float(v) for v in values[:4])
                for node, weight in zip(ids, _volume_weights([coordinates[n] for n in ids]), strict=True):
                    add(node, [densities[0] * magnitude * d * weight for d in direction])
            else:
                raise UncorrectableLoad(f"carico non calcolabile sui nodi vincolati: *DLOAD {label}")
    return loads
