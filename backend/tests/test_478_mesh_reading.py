"""Independent mesh reading against the CAD (spec 478) on a hand-written two-cell polyMesh."""

from pathlib import Path

import build123d as bd
import numpy as np
import pytest

from app.modules.bluecad.cfd_pipe import mesh_reading
from app.modules.bluecad.cfd_pipe.region_mapping import NamedPatch, NativeCadSolid, check_region, face_catalogue
from tests.test_478_cfd_region_mapping import geometry, mapping, translation
from tests.test_478_mesh_location import region

HEADER = "FoamFile\n{{\n    format ascii;\n    class {cls};\n    object {obj};\n}}\n// * * //\n"


def p(i: int, j: int, k: int) -> int:
    return i + 3 * (j + 2 * k)


def two_cubes(polymesh: Path, scale: float = 1.0) -> None:
    """Cells 0 and 1 are unit cubes side by side along x; faces are ordered as OpenFOAM requires."""
    points = [(i * scale, j * scale, k * scale) for k in (0, 1) for j in (0, 1) for i in (0, 1, 2)]
    x_face = lambda i: [p(i, 0, 0), p(i, 1, 0), p(i, 1, 1), p(i, 0, 1)]  # noqa: E731  normal +x
    y_face = lambda i, j: [p(i, j, 0), p(i, j, 1), p(i + 1, j, 1), p(i + 1, j, 0)]  # noqa: E731  normal +y
    z_face = lambda i, k: [p(i, 0, k), p(i + 1, 0, k), p(i + 1, 1, k), p(i, 1, k)]  # noqa: E731  normal +z
    faces = [x_face(1)]
    owner = [0]
    faces += [x_face(0)[::-1]]
    owner += [0]
    faces += [x_face(2)]
    owner += [1]
    for cell in (0, 1):
        faces += [y_face(cell, 0)[::-1], y_face(cell, 1), z_face(cell, 0)[::-1], z_face(cell, 1)]
        owner += [cell] * 4
    polymesh.mkdir(parents=True)

    def write(name: str, cls: str, items: list[str]) -> None:
        body = "\n".join(items)
        (polymesh / name).write_text(HEADER.format(cls=cls, obj=name) + f"{len(items)}\n(\n{body}\n)\n")

    write("points", "vectorField", [f"({x} {y} {z})" for x, y, z in points])
    write("faces", "faceList", [f"{len(f)}({' '.join(map(str, f))})" for f in faces])
    write("owner", "labelList", [str(o) for o in owner])
    write("neighbour", "labelList", ["1"])
    patches = (("inlet", 1, 1), ("outlet", 1, 2), ("walls", 8, 3))
    body = "".join(f"    {n}\n    {{\n        type patch;\n        nFaces {c};\n        startFace {s};\n    }}\n"
                   for n, c, s in patches)
    (polymesh / "boundary").write_text(HEADER.format(cls="polyBoundaryMesh", obj="boundary") + f"3\n(\n{body})\n")


def test_two_cubes_measure_exactly(tmp_path: Path) -> None:
    two_cubes(tmp_path / "polyMesh", scale=0.5)
    mesh = mesh_reading.read_polymesh(tmp_path / "polyMesh")
    assert mesh["patches"] == {"inlet": (1, 1), "outlet": (2, 1), "walls": (3, 8)}
    face_centres, face_areas = mesh_reading.face_geometry(mesh["points"], mesh["faces"])
    np.testing.assert_allclose(face_areas[0], [0.25, 0, 0])
    np.testing.assert_allclose(face_centres[0], [0.5, 0.25, 0.25])
    centres, volumes = mesh_reading.cell_geometry(mesh, face_centres, face_areas)
    np.testing.assert_allclose(volumes, [0.125, 0.125])
    np.testing.assert_allclose(centres, [[0.25, 0.25, 0.25], [0.75, 0.25, 0.25]])
    assert mesh_reading._components(2, mesh["owner"], mesh["neighbour"]) == 1
    assert mesh_reading._components(2, mesh["owner"], np.array([], dtype=np.int64)) == 2


def test_a_mesh_that_does_not_match_the_cad_is_refused(tmp_path: Path) -> None:
    two_cubes(tmp_path / "polyMesh", scale=0.5)
    result = mesh_reading.read_mesh_against_cad(region(), tmp_path / "polyMesh")
    assert result["status"] == "refused"
    assert result["limitation"] == mesh_reading.LIMITATION
    assert any(reason.startswith("fluid volume differs from the CAD") for reason in result["reasons"])
    assert "patch body_wall has no faces" in result["reasons"]
    assert result["regions"] == 1 and result["centres"]["inside"] + result["centres"]["outside"] == 2


def test_body_inlet_area_uses_body_units_and_mismatch_still_refuses(tmp_path: Path) -> None:
    _, body = geometry()
    box = NativeCadSolid("enclosure", bd.Pos(0.5, 0.5, 0.5) * bd.Box(1, 1, 1),
                         "m", translation(0.5, 0.5, 0.5))
    base = mapping(box, body)
    body_faces = face_catalogue(body)
    top = max(body_faces, key=lambda key: body_faces[key].center().Z)
    contract = base.model_copy(update={
        "inlet": NamedPatch(name="inlet", faces=(top,)),
        "enclosure_wall": NamedPatch(name="walls", faces=tuple(sorted(base.enclosure_wall.faces + base.inlet.faces))),
        "solid_wall": NamedPatch(name="body_wall", faces=tuple(key for key in body_faces if key != top)),
    })
    two_cubes(tmp_path / "polyMesh", scale=0.5)
    result = mesh_reading.read_mesh_against_cad(check_region(contract, box, body), tmp_path / "polyMesh")
    assert result["status"] == "refused"
    assert result["patches"]["inlet"]["cad_m2"] == pytest.approx(0.01 * np.pi)
    assert any(reason.startswith("patch inlet area differs") for reason in result["reasons"])


def test_unreadable_mesh_files_refuse(tmp_path: Path) -> None:
    (tmp_path / "polyMesh").mkdir()
    for name in ("points", "faces", "owner", "neighbour", "boundary"):
        (tmp_path / "polyMesh" / name).write_text(name)
    result = mesh_reading.read_mesh_against_cad(region(), tmp_path / "polyMesh")
    assert result["status"] == "refused" and result["reasons"][0].startswith("mesh files unreadable")


@pytest.mark.parametrize(("name", "old", "new", "message"), [
    ("owner", "\n0\n0\n1", "\n0\n-1\n1", "negative owner or neighbour label"),
    ("faces", "4(1 4 10 7)", "4(1 4 99 7)", "a face refers to a point that does not exist"),
    ("boundary", "nFaces 1;\n        startFace 2;", "nFaces 1;\n        startFace 3;", "patch outlet starts at face 3"),
])
def test_corrupt_topology_refuses(tmp_path: Path, name: str, old: str, new: str, message: str) -> None:
    two_cubes(tmp_path / "polyMesh", scale=0.5)
    path = tmp_path / "polyMesh" / name
    assert old in path.read_text()
    path.write_text(path.read_text().replace(old, new, 1))
    result = mesh_reading.read_mesh_against_cad(region(), tmp_path / "polyMesh")
    assert result["status"] == "refused" and message in result["reasons"][0]


def test_patch_names_outside_the_identifier_pattern_are_read(tmp_path: Path) -> None:
    two_cubes(tmp_path / "polyMesh")
    path = tmp_path / "polyMesh" / "boundary"
    path.write_text(path.read_text().replace("    walls\n", "    side-walls.1\n"))
    assert "side-walls.1" in mesh_reading.read_polymesh(tmp_path / "polyMesh")["patches"]
