"""Offline native CAD mapping and deterministic surface export calibration."""

import math
import struct
from pathlib import Path

import build123d as bd
import pytest

from app.modules.bluecad.cfd_pipe.region_mapping import (
    NamedPatch,
    NativeCadSolid,
    RegionMapping,
    RegionMappingError,
    check_region,
    face_catalogue,
)
from app.modules.bluecad.export import export_cfd_region, export_native_candidate_region

IDENTITY = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0),
            (0.0, 0.0, 1.0, 0.0), (0.0, 0.0, 0.0, 1.0))


def translation(x: float, y: float, z: float):
    return ((1.0, 0.0, 0.0, x), (0.0, 1.0, 0.0, y),
            (0.0, 0.0, 1.0, z), (0.0, 0.0, 0.0, 1.0))


def geometry(offset: float = 0, gap: float | None = None):
    box = NativeCadSolid("enclosure", bd.Pos(500 + offset, 500, 500) * bd.Box(1000, 1000, 1000),
                         "mm", translation(500 + offset, 500, 500))
    x = 500 + offset if gap is None else 900 - gap
    cylinder = NativeCadSolid("body", bd.Pos(x, 500, 500) * bd.Cylinder(100, 500),
                              "mm", translation(x, 500, 500))
    return box, cylinder


def mapping(box, body):
    faces = face_catalogue(box)
    inlet = [key for key, face in faces.items() if abs(face.center().X - box.shape.bounding_box().min.X) < 1e-6]
    outlet = [key for key, face in faces.items() if abs(face.center().X - box.shape.bounding_box().max.X) < 1e-6]
    wall = sorted(faces.keys() - set(inlet) - set(outlet))
    return RegionMapping(candidate_digest="sha256:" + "a" * 64, enclosure_id=box.part_id, solid_id=body.part_id,
                         inlet=NamedPatch(name="inlet", faces=tuple(inlet)),
                         outlet=NamedPatch(name="outlet", faces=tuple(outlet)),
                         enclosure_wall=NamedPatch(name="walls", faces=tuple(wall)),
                         solid_wall=NamedPatch(name="body_wall", faces=tuple(face_catalogue(body))))


def test_box_calibration_and_cylinder_analytic_export(tmp_path: Path):
    box, body = geometry()
    assert box.shape.volume / 1e9 == pytest.approx(1, rel=1e-12)
    assert len(box.shape.faces()) == 6
    assert all(face.area / 1e6 == pytest.approx(1, rel=1e-12) for face in box.shape.faces())
    assert body.shape.volume / 1e9 == pytest.approx(0.005 * math.pi, rel=1e-12)
    areas = sorted(face.area / 1e6 for face in body.shape.faces())
    assert areas == pytest.approx(sorted([0.01 * math.pi, 0.01 * math.pi, 0.1 * math.pi]), rel=1e-12)
    contract = mapping(box, body)
    checked = check_region(contract, box, body)
    assert checked.fluid_volume_m3 == pytest.approx(1 - 0.005 * math.pi, rel=1e-12)
    first = export_cfd_region(contract, box, body, tmp_path / "first")
    second = export_cfd_region(contract, box, body, tmp_path / "second")
    assert first == second
    for path in (tmp_path / "first").iterdir():
        assert path.read_bytes() == (tmp_path / "second" / path.name).read_bytes()
    assert set(first["patches"]) == {"inlet", "outlet", "enclosure_wall", "solid_wall"}
    assert first["source"]["body"]["metres_per_unit"] == 0.001
    assert first["patches"]["solid_wall"]["kernel_face_area_m2"] == pytest.approx(0.12 * math.pi)
    assert first["patches"]["inlet"]["kernel_face_area_m2"] == pytest.approx(1)


def test_offset_uses_absolute_coordinate_in_tolerance(tmp_path: Path):
    box, body = geometry(offset=100_000)
    checked = check_region(mapping(box, body), box, body)
    assert checked.tolerance_m == pytest.approx(0.000101)
    assert checked.fluid_volume_m3 == pytest.approx(1 - 0.005 * math.pi, rel=1e-12)
    assert export_cfd_region(mapping(box, body), box, body, tmp_path)["checks"]["clearance_m"] > checked.tolerance_m


@pytest.mark.parametrize("multiple,passes", [(2, True), (0.5, False), (0, False), (-20, False)])
def test_clearance_decision(multiple: float, passes: bool):
    box, _ = geometry()
    # L=sqrt(3)m, so the exact contract tolerance is sqrt(3)*1e-6 m.
    tolerance_mm = math.sqrt(3) * 1e-3
    box, body = geometry(gap=multiple * tolerance_mm)
    contract = mapping(box, body)
    if passes:
        assert check_region(contract, box, body).clearance_m > math.sqrt(3) * 1e-6
    else:
        with pytest.raises(RegionMappingError) as error:
            check_region(contract, box, body)
        assert error.value.code == "containment_unverified"
        assert error.value.identities == ["body", "enclosure"]


def test_missing_and_overlapping_assignments_identify_faces():
    box, body = geometry()
    contract = mapping(box, body)
    missing = contract.model_copy(update={"enclosure_wall": NamedPatch(name="walls", faces=contract.enclosure_wall.faces[:-1])})
    with pytest.raises(RegionMappingError) as error:
        check_region(missing, box, body)
    assert error.value.code == "missing_assignment"
    assert error.value.identities == [contract.enclosure_wall.faces[-1]]
    overlapping = contract.model_copy(update={"enclosure_wall": NamedPatch(name="walls", faces=contract.enclosure_wall.faces + contract.inlet.faces)})
    with pytest.raises(RegionMappingError) as error:
        check_region(overlapping, box, body)
    assert error.value.code == "overlapping_assignment"
    assert error.value.identities == list(contract.inlet.faces)


def test_open_shell_refused():
    box, body = geometry()
    open_body = NativeCadSolid(body.part_id, bd.Shell(body.shape.faces()[:-1]), "mm", IDENTITY)
    with pytest.raises(RegionMappingError) as error:
        check_region(mapping(box, open_body), box, open_body)
    assert error.value.code == "invalid_solid"
    assert error.value.identities == ["body"]


def test_mixed_declared_units_are_converted_independently(tmp_path: Path):
    _, body = geometry()
    enclosure = NativeCadSolid("enclosure", bd.Pos(0.5, 0.5, 0.5) * bd.Box(1, 1, 1),
                               "m", translation(0.5, 0.5, 0.5))
    contract = mapping(enclosure, body)
    checked = check_region(contract, enclosure, body)
    assert checked.fluid_volume_m3 == pytest.approx(1 - 0.005 * math.pi, rel=1e-12)
    manifest = export_cfd_region(contract, enclosure, body, tmp_path)
    assert manifest["source"]["enclosure"]["metres_per_unit"] == 1
    assert manifest["source"]["body"]["metres_per_unit"] == 0.001


def test_unknown_source_unit_is_unverified():
    box, body = geometry()
    bad = NativeCadSolid(box.part_id, box.shape, "cm", box.transform)
    with pytest.raises(RegionMappingError) as error:
        check_region(mapping(bad, body), bad, body)
    assert error.value.code == "units_unverified"


def test_native_candidate_rebuild_and_digest_binding(tmp_path: Path):
    from app.modules.bluecad.cfd_pipe.region_mapping import check_native_candidate, native_candidate_solids

    spec = {"spec_version": "bluecad_geometry_spec_v0_1", "parts": [
        {"part_id": "enclosure", "kind": "float", "params": {
            "outer_d": 1000, "length": 1000, "n_mounts": 1, "pad_d": 20}},
        {"part_id": "body", "kind": "harvest_module", "params": {
            "outer_d": 200, "height": 500, "wall_t": 10, "port_d": 50},
         "frame": {"origin": [250, 0, 0], "direction": [1, 0, 0]}},
    ]}
    digest, sources = native_candidate_solids(spec)
    outer, inner = sources["enclosure"], sources["body"]
    outer_faces = face_catalogue(outer)
    inlet = [key for key, face in outer_faces.items() if abs(face.center().X) < 1e-6]
    outlet = [key for key, face in outer_faces.items() if abs(face.center().X - 1000) < 1e-6]
    contract = RegionMapping(candidate_digest=digest, enclosure_id="enclosure", solid_id="body",
                             inlet=NamedPatch(name="inlet", faces=tuple(inlet)),
                             outlet=NamedPatch(name="outlet", faces=tuple(outlet)),
                             enclosure_wall=NamedPatch(name="wall", faces=tuple(outer_faces.keys() - set(inlet) - set(outlet))),
                             solid_wall=NamedPatch(name="solid", faces=tuple(face_catalogue(inner))))
    assert check_native_candidate(contract, spec).fluid_volume_m3 > 0
    assert export_native_candidate_region(contract, spec, tmp_path)["source"]["body"]["units_provenance"] == "bluecad_geometry_spec_v0_1"
    changed = {**spec, "parts": [spec["parts"][0], {**spec["parts"][1], "params": {
        **spec["parts"][1]["params"], "outer_d": 210}}]}
    with pytest.raises(RegionMappingError) as error:
        check_native_candidate(contract, changed)
    assert error.value.code == "source_mismatch"


def test_unresolved_face_identifies_bad_binding():
    box, body = geometry()
    contract = mapping(box, body)
    unresolved = "enclosure:face:unresolved"
    bad = contract.model_copy(update={"inlet": NamedPatch(name="inlet", faces=(unresolved,))})
    with pytest.raises(RegionMappingError) as error:
        check_region(bad, box, body)
    assert error.value.code == "wrong_or_unknown_face"
    assert error.value.identities == [unresolved]


def test_inlet_may_sit_on_the_body_but_walls_stay_on_their_part():
    box, body = geometry()
    base = mapping(box, body)
    body_faces = sorted(face_catalogue(body))
    top = max(body_faces, key=lambda key: face_catalogue(body)[key].center().Z)
    enclosure_inlet = base.inlet.faces
    sparger = base.model_copy(update={
        "inlet": NamedPatch(name="inlet", faces=(top,)),
        "enclosure_wall": NamedPatch(name="walls", faces=tuple(sorted(base.enclosure_wall.faces + enclosure_inlet))),
        "solid_wall": NamedPatch(name="body_wall", faces=tuple(f for f in body_faces if f != top)),
    })
    assert check_region(sparger, box, body).fluid_volume_m3 > 0
    misplaced = sparger.model_copy(update={"solid_wall": NamedPatch(name="body_wall", faces=(body_faces[0], *enclosure_inlet))})
    with pytest.raises(RegionMappingError) as error:
        check_region(misplaced, box, body)
    assert error.value.code == "wrong_or_unknown_face"


def test_body_inlet_exports_with_its_actual_source_and_closed_surfaces(tmp_path: Path):
    box, body = geometry()
    base = mapping(box, body)
    body_faces = face_catalogue(body)
    top = max(body_faces, key=lambda key: body_faces[key].center().Z)
    contract = base.model_copy(update={
        "inlet": NamedPatch(name="inlet", faces=(top,)),
        "enclosure_wall": NamedPatch(name="walls", faces=tuple(sorted(base.enclosure_wall.faces + base.inlet.faces))),
        "solid_wall": NamedPatch(name="body_wall", faces=tuple(key for key in body_faces if key != top)),
    })
    manifest = export_cfd_region(contract, box, body, tmp_path)
    inlet = manifest["patches"]["inlet"]
    assert inlet["source_part_id"] == "body"
    assert inlet["source_part_ids"] == ["body"]
    assert inlet["kernel_face_area_m2"] == pytest.approx(0.01 * math.pi)
    assert manifest["triangulation_checks"]["body"]["closed_oriented"] is True
    assert manifest["triangulation_checks"]["enclosure"]["closed_oriented"] is True
    overlapping = contract.model_copy(update={
        "solid_wall": NamedPatch(name="body_wall", faces=tuple(body_faces)),
    })
    with pytest.raises(RegionMappingError) as error:
        export_cfd_region(overlapping, box, body, tmp_path / "invalid")
    assert error.value.code == "overlapping_assignment"
    assert error.value.identities == [top]


def test_mixed_source_inlet_uses_each_face_units(tmp_path: Path):
    _, body = geometry()
    box = NativeCadSolid("enclosure", bd.Pos(0.5, 0.5, 0.5) * bd.Box(1, 1, 1),
                         "m", translation(0.5, 0.5, 0.5))
    base = mapping(box, body)
    body_faces = face_catalogue(body)
    top = max(body_faces, key=lambda key: body_faces[key].center().Z)
    contract = base.model_copy(update={
        "inlet": NamedPatch(name="inlet", faces=(*base.inlet.faces, top)),
        "solid_wall": NamedPatch(name="body_wall", faces=tuple(key for key in body_faces if key != top)),
    })
    inlet = export_cfd_region(contract, box, body, tmp_path)["patches"]["inlet"]
    assert inlet["source_part_id"] is None
    assert inlet["source_part_ids"] == ["body", "enclosure"]
    assert inlet["kernel_face_area_m2"] == pytest.approx(1 + 0.01 * math.pi)


def test_sphere_enclosed_in_box_passes_and_exports(tmp_path: Path):
    box = NativeCadSolid("enclosure", bd.Pos(500, 500, 500) * bd.Box(1000, 1000, 1000),
                         "mm", translation(500, 500, 500))
    ball = NativeCadSolid("body", bd.Pos(500, 500, 500) * bd.Sphere(100), "mm", translation(500, 500, 500))
    contract = mapping(box, ball)
    assert check_region(contract, box, ball).fluid_volume_m3 == pytest.approx(1 - 4 / 3 * math.pi * 1e-3, rel=1e-9)
    manifest = export_cfd_region(contract, box, ball, tmp_path)
    assert manifest["checks"]["enclosure_solid_triangle_intersection"] == "unverified"
    assert manifest["checks"]["linear_deflection_m"] == min(1e-3, manifest["checks"]["clearance_m"] / 4)


def test_face_identity_stable_across_negative_zero():
    exact = NativeCadSolid("p", bd.Box(10, 10, 10), "mm", IDENTITY)
    nudged = NativeCadSolid("p", bd.Pos(-1e-12, -1e-12, -1e-12) * bd.Box(10, 10, 10), "mm", IDENTITY)
    assert sorted(face_catalogue(exact)) == sorted(face_catalogue(nudged))


def test_inverted_triangles_have_negative_signed_volume():
    from app.modules.bluecad.export import _signed_volume

    def record(points):
        return (struct.pack("<12fH", 0, 0, 0, *(v for p in points for v in p), 0), "f")

    tetra = [((0, 0, 0), (0, 1, 0), (1, 0, 0)), ((0, 0, 0), (1, 0, 0), (0, 0, 1)),
             ((0, 0, 0), (0, 0, 1), (0, 1, 0)), ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    outward = _signed_volume([record(t) for t in tetra])
    assert outward == pytest.approx(1 / 6)
    assert _signed_volume([record(t[::-1]) for t in tetra]) == pytest.approx(-1 / 6)


def test_inverted_export_is_refused(monkeypatch, tmp_path: Path):
    box, body = geometry()
    original = bd.Face.tessellate

    def flipped(self, *args, **kwargs):
        vertices, indices = original(self, *args, **kwargs)
        return vertices, [(a, c, b) for a, b, c in indices]

    monkeypatch.setattr(bd.Face, "tessellate", flipped)
    with pytest.raises(RegionMappingError) as error:
        export_cfd_region(mapping(box, body), box, body, tmp_path)
    assert error.value.code == "triangulation_unverified"


def test_degenerate_triangle_refused(monkeypatch, tmp_path: Path):
    box, body = geometry()
    monkeypatch.setattr(bd.Face, "tessellate", lambda self, *a, **k: ([(0, 0, 0), (1, 0, 0), (2, 0, 0)], [(0, 1, 2)]))
    with pytest.raises(RegionMappingError) as error:
        export_cfd_region(mapping(box, body), box, body, tmp_path)
    assert error.value.code == "degenerate_triangle"


def test_tessellation_failure_refused(monkeypatch, tmp_path: Path):
    box, body = geometry()

    def boom(self, *a, **k):
        raise RuntimeError("no mesh")

    monkeypatch.setattr(bd.Face, "tessellate", boom)
    with pytest.raises(RegionMappingError) as error:
        export_cfd_region(mapping(box, body), box, body, tmp_path)
    assert error.value.code == "triangulation_unverified"


def test_source_digest_binds_units_and_transform(tmp_path: Path):
    box, body = geometry()
    moved = NativeCadSolid(body.part_id, body.shape, body.units, translation(1, 2, 3))
    first = export_cfd_region(mapping(box, body), box, body, tmp_path / "a")
    second = export_cfd_region(mapping(box, moved), box, moved, tmp_path / "b")
    assert first["source"]["body"]["source_sha256"] != second["source"]["body"]["source_sha256"]
