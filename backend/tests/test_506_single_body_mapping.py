"""Spec 506: an enclosure with no internal body, from the mapping through export, mesh dictionaries and mesh reading.

Offline. The one-part candidate is an empty pipe: one cylinder ``draft_body`` whose end caps are the inlet and
outlet. The two-solid identity is pinned in ``test_506_single_body.py``.
"""

from __future__ import annotations

import math
import time
from pathlib import Path
from typing import Any

import build123d as bd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.database import initialize_database
from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs, mesh_reading
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.mesh_location import _fluid, enclosure_bounds_m, select_location
from app.modules.bluecad.cfd_pipe.mesh_setup import admit_mesh_setup
from app.modules.bluecad.cfd_pipe.region_mapping import (
    NamedPatch,
    NativeCadSolid,
    RegionMapping,
    RegionMappingError,
    check_native_candidate,
    check_region,
    face_catalogue,
    mapped_native_sources,
    native_candidate_solids,
)
from app.modules.bluecad.cfd_pipe.snappy_execution import SnappyMeshExecution
from app.modules.bluecad.cfd_pipe.snappy_settings import (
    ENCLOSURE_ONLY_ROLES,
    PATCH_ROLES,
    MeshSettingError,
    admit_mesh_settings,
    mesh_dictionaries,
)
from app.modules.bluecad.export import export_cfd_region, export_native_candidate_region
from app.modules.workspaces import design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_cfd_region_mapping import IDENTITY, geometry, translation
from tests.test_478_cfd_region_mapping import mapping as two_solid_box_mapping
from tests.test_478_mesh_reading import two_cubes
from tests.test_478_mesh_setup import SPEC as TWO_SOLID_SPEC

HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-01-01T00:00:00+00:00", "test meminfo", "test disk")

PIPE_D_MM = 10.0
PIPE_L_MM = 300.0


def pipe_spec(diameter: float = PIPE_D_MM, length: float = PIPE_L_MM) -> dict[str, Any]:
    """One cylinder draft body along x, centred on the origin: a straight empty pipe."""
    return {"spec_version": "bluecad_geometry_spec_v0_1", "parts": [
        {"part_id": "pipe", "kind": "draft_body", "label": "pipe",
         "params": {"shape": "cylinder", "diameter": diameter, "length": length}}]}


@pytest.fixture(autouse=True)
def host(monkeypatch):
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def enclosure_only(enclosure: NativeCadSolid, digest: str = "sha256:" + "a" * 64, *,
                   inlet_name: str = "inlet") -> RegionMapping:
    """Map the minimum-x faces to the inlet, the maximum-x faces to the outlet and the rest to the wall."""
    faces = face_catalogue(enclosure)
    box = enclosure.shape.bounding_box()
    inlet = [key for key, face in faces.items() if abs(face.center().X - box.min.X) < 1e-6]
    outlet = [key for key, face in faces.items() if abs(face.center().X - box.max.X) < 1e-6]
    return RegionMapping(candidate_digest=digest, enclosure_id=enclosure.part_id, solid_id=None,
                         inlet=NamedPatch(name=inlet_name, faces=tuple(inlet)),
                         outlet=NamedPatch(name="outlet", faces=tuple(outlet)),
                         enclosure_wall=NamedPatch(name="walls", faces=tuple(sorted(faces.keys() - {*inlet, *outlet}))),
                         solid_wall=None)


def pipe_mapping(spec: dict[str, Any] | None = None) -> RegionMapping:
    digest, sources = native_candidate_solids(spec or pipe_spec())
    return enclosure_only(sources["pipe"], digest)


def unit_box() -> NativeCadSolid:
    return geometry()[0]  # 1 m cube in mm, at (0..1000)^3


# --- Mapping shape ----------------------------------------------------------------------------------------------

def test_the_null_pair_is_valid_and_is_dumped_explicitly() -> None:
    contract = enclosure_only(unit_box())
    dumped = contract.model_dump(mode="json")
    assert dumped["solid_id"] is None and dumped["solid_wall"] is None
    assert set(dumped) == {"version", "candidate_digest", "enclosure_id", "solid_id", "inlet", "outlet",
                           "enclosure_wall", "solid_wall"}  # no new key on the model
    assert RegionMapping.model_validate(dumped) == contract
    assert contract.roles == ENCLOSURE_ONLY_ROLES and contract.part_ids == ["enclosure"]
    box, body = geometry()
    assert two_solid_box_mapping(box, body).roles == PATCH_ROLES


@pytest.mark.parametrize("change", [
    {"solid_id": "body"},  # solid_id without solid_wall
    {"solid_wall": {"name": "body_wall", "faces": ["body:face:1"]}},  # solid_wall without solid_id
])
def test_a_half_set_pair_is_refused(change: dict[str, Any]) -> None:
    dumped = {**enclosure_only(unit_box()).model_dump(mode="json"), **change}
    with pytest.raises(ValidationError, match="both be set or both be null"):
        RegionMapping.model_validate(dumped)


@pytest.mark.parametrize("key", ["solid_id", "solid_wall"])
def test_a_missing_key_is_refused_nullable_but_required(key: str) -> None:
    dumped = enclosure_only(unit_box()).model_dump(mode="json")
    del dumped[key]
    with pytest.raises(ValidationError) as error:
        RegionMapping.model_validate(dumped)
    assert any(item["type"] == "missing" and item["loc"] == (key,) for item in error.value.errors())


def test_an_empty_solid_id_is_still_refused() -> None:
    box, body = geometry()
    dumped = two_solid_box_mapping(box, body).model_dump(mode="json")
    with pytest.raises(ValidationError):
        RegionMapping.model_validate({**dumped, "solid_id": ""})


# --- Geometry check ---------------------------------------------------------------------------------------------

def test_enclosure_only_region_is_the_enclosure_interior_with_one_shell() -> None:
    box = unit_box()
    checked = check_region(enclosure_only(box), box, None)
    assert checked.solid is None and checked.clearance_m is None
    assert checked.fluid_volume_m3 == pytest.approx(1.0, rel=1e-12)
    assert set(checked.faces) == set(face_catalogue(box))
    assert checked.tolerance_m == pytest.approx(math.sqrt(3) * 1e-6)  # the same tolerance rule as two solids
    fluid = _fluid(checked)
    assert len(fluid.solids()) == 1 and len(fluid.shells()) == 1


def test_enclosure_only_mapping_and_sources_must_agree() -> None:
    box, body = geometry()
    with pytest.raises(RegionMappingError) as error:
        check_region(enclosure_only(box), box, body)  # a body is given but the mapping has none
    assert error.value.code == "source_mismatch"
    with pytest.raises(RegionMappingError) as error:
        check_region(two_solid_box_mapping(box, body), box, None)  # the mapping names a body that is not given
    assert error.value.code == "source_mismatch"
    other = NativeCadSolid("other", box.shape, box.units, box.transform)
    with pytest.raises(RegionMappingError) as error:
        check_region(enclosure_only(box), other, None)
    assert error.value.code == "source_mismatch"


def test_face_assignment_checks_are_unchanged_without_a_body() -> None:
    box = unit_box()
    contract = enclosure_only(box)
    missing = contract.model_copy(update={"enclosure_wall": NamedPatch(name="walls", faces=contract.enclosure_wall.faces[:-1])})
    with pytest.raises(RegionMappingError) as error:
        check_region(missing, box, None)
    assert error.value.code == "missing_assignment"
    assert error.value.identities == [contract.enclosure_wall.faces[-1]]
    overlapping = contract.model_copy(update={
        "enclosure_wall": NamedPatch(name="walls", faces=contract.enclosure_wall.faces + contract.inlet.faces)})
    with pytest.raises(RegionMappingError) as error:
        check_region(overlapping, box, None)
    assert error.value.code == "overlapping_assignment"
    unknown = contract.model_copy(update={"inlet": NamedPatch(name="inlet", faces=("enclosure:face:unresolved",))})
    with pytest.raises(RegionMappingError) as error:
        check_region(unknown, box, None)
    assert error.value.code == "wrong_or_unknown_face"
    _, body = geometry()
    foreign = contract.model_copy(update={"outlet": NamedPatch(name="outlet", faces=tuple(face_catalogue(body))[:1])})
    with pytest.raises(RegionMappingError) as error:
        check_region(foreign, box, None)
    assert error.value.code == "wrong_or_unknown_face"
    duplicate = contract.model_copy(update={"outlet": NamedPatch(name="inlet", faces=contract.outlet.faces)})
    with pytest.raises(RegionMappingError) as error:
        check_region(duplicate, box, None)
    assert error.value.code == "duplicate_patch_name"


def test_units_transform_and_validity_checks_are_unchanged_without_a_body() -> None:
    box = unit_box()
    bad_units = NativeCadSolid(box.part_id, box.shape, "cm", box.transform)
    with pytest.raises(RegionMappingError) as error:
        check_region(enclosure_only(box), bad_units, None)
    assert error.value.code == "units_unverified"
    bad_transform = NativeCadSolid(box.part_id, box.shape, box.units, IDENTITY[:3])
    with pytest.raises(RegionMappingError) as error:
        check_region(enclosure_only(box), bad_transform, None)
    assert error.value.code == "transform_unverified"
    open_box = NativeCadSolid(box.part_id, bd.Shell(box.shape.faces()[:-1]), "mm", box.transform)
    with pytest.raises(RegionMappingError) as error:
        check_region(enclosure_only(box), open_box, None)
    assert error.value.code == "invalid_solid"
    metres = NativeCadSolid("enclosure", bd.Pos(0.5, 0.5, 0.5) * bd.Box(1, 1, 1), "m", translation(0.5, 0.5, 0.5))
    assert check_region(enclosure_only(metres), metres, None).fluid_volume_m3 == pytest.approx(1.0, rel=1e-12)


# --- Native candidate -------------------------------------------------------------------------------------------

def test_a_one_part_candidate_is_admitted_as_an_enclosure_only_candidate() -> None:
    digest, sources = native_candidate_solids(pipe_spec())
    assert list(sources) == ["pipe"]
    contract = enclosure_only(sources["pipe"], digest)
    assert len(contract.inlet.faces) == len(contract.outlet.faces) == len(contract.enclosure_wall.faces) == 1
    checked = check_native_candidate(contract, pipe_spec())
    assert checked.solid is None and checked.clearance_m is None
    expected = math.pi * (PIPE_D_MM / 2000) ** 2 * PIPE_L_MM / 1000
    assert checked.fluid_volume_m3 == pytest.approx(expected, rel=1e-9)


HOLLOW_SPECS = {
    "tube_run": {"part_id": "t", "kind": "tube_run", "params": {"outer_d": 20.0, "wall_t": 2.0, "length": 300.0}},
    "bend": {"part_id": "t", "kind": "bend",
             "params": {"outer_d": 20.0, "wall_t": 2.0, "bend_radius": 50.0, "angle": 90.0}},
}


def hollow_spec(kind: str) -> dict[str, Any]:
    return {"spec_version": "bluecad_geometry_spec_v0_1", "parts": [HOLLOW_SPECS[kind]]}


@pytest.mark.parametrize("kind", sorted(HOLLOW_SPECS))
def test_a_one_part_hollow_candidate_is_never_the_fluid(kind: str) -> None:
    with pytest.raises(RegionMappingError) as error:
        native_candidate_solids(hollow_spec(kind))
    assert error.value.code == "hollow_part_not_fluid" and error.value.identities == ["t"]
    with pytest.raises(RegionMappingError) as error:
        check_native_candidate(pipe_mapping(), hollow_spec(kind))
    assert error.value.code == "hollow_part_not_fluid"


def test_design_mesh_faces_refuse_a_one_part_hollow_candidate() -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "single-body-hollow")
        _add_candidate(project_id, "hollow-a", hollow_spec("tube_run"))
        _attach(client, base, project_id, component_id, "geometry", candidate_id="hollow-a")
        response = client.get(f"{base}/{component_id}/cfd-mesh/faces")
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "hollow_part_not_fluid"


def test_a_one_part_candidate_with_a_solid_id_is_refused() -> None:
    contract = pipe_mapping()
    named = RegionMapping.model_validate({**contract.model_dump(mode="json"), "solid_id": "ghost",
                                          "solid_wall": {"name": "ghost_wall", "faces": ["ghost:face:1"]}})
    with pytest.raises(RegionMappingError) as error:
        check_native_candidate(named, pipe_spec())
    assert error.value.code == "source_mismatch"


def test_a_two_part_candidate_with_a_null_pair_is_refused_as_internal_body_unmapped() -> None:
    digest, sources = native_candidate_solids(TWO_SOLID_SPEC)
    contract = enclosure_only(sources["enclosure"], digest)
    with pytest.raises(RegionMappingError) as error:
        mapped_native_sources(contract, TWO_SOLID_SPEC)
    assert error.value.code == "internal_body_unmapped"
    assert error.value.identities == ["body"]


def test_the_candidate_digest_still_binds_an_enclosure_only_mapping() -> None:
    contract = pipe_mapping()
    with pytest.raises(RegionMappingError) as error:
        check_native_candidate(contract, pipe_spec(diameter=12.0))
    assert error.value.code == "source_mismatch"


def test_three_parts_remain_unsupported() -> None:
    spec = pipe_spec()
    spec["parts"] += [{**spec["parts"][0], "part_id": f"extra{index}"} for index in (1, 2)]
    with pytest.raises(RegionMappingError) as error:
        native_candidate_solids(spec)
    assert error.value.code == "source_unsupported"


# --- Surface export ---------------------------------------------------------------------------------------------

def test_export_writes_three_patches_and_a_manifest_with_one_source(tmp_path: Path) -> None:
    contract = pipe_mapping()
    first = export_native_candidate_region(contract, pipe_spec(), tmp_path / "first")
    second = export_native_candidate_region(contract, pipe_spec(), tmp_path / "second")
    assert first == second
    assert sorted(path.name for path in (tmp_path / "first").iterdir()) == [
        "cfd_surface_manifest.json", "inlet.stl", "outlet.stl", "walls.stl"]
    for path in (tmp_path / "first").iterdir():
        assert path.read_bytes() == (tmp_path / "second" / path.name).read_bytes()
    assert set(first["patches"]) == set(ENCLOSURE_ONLY_ROLES)
    assert list(first["source"]) == ["pipe"] and list(first["triangulation_checks"]) == ["pipe"]
    assert first["internal_body"] is False
    checks = first["checks"]
    assert "solid_valid" not in checks and checks["enclosure_valid"] is True
    assert checks["clearance_m"] is None and checks["enclosure_solid_triangle_intersection"] is None
    # min(1e-3 m, smallest bounding-box edge / 40): the 10 mm bore gives 0.25 mm.
    assert checks["linear_deflection_m"] == pytest.approx(PIPE_D_MM / 1000 / 40)
    assert checks["linear_deflection_rule"] == "min(1e-3 m, smallest enclosure bounding-box edge / 40)"
    cap = math.pi * (PIPE_D_MM / 2000) ** 2
    assert first["patches"]["inlet"]["kernel_face_area_m2"] == pytest.approx(cap)
    assert first["patches"]["enclosure_wall"]["kernel_face_area_m2"] == pytest.approx(
        math.pi * PIPE_D_MM / 1000 * PIPE_L_MM / 1000)


def test_export_deflection_is_capped_at_one_millimetre(tmp_path: Path) -> None:
    box = unit_box()
    manifest = export_cfd_region(enclosure_only(box), box, None, tmp_path)
    assert manifest["checks"]["linear_deflection_m"] == 1e-3
    assert manifest["checks"]["fluid_volume_m3"] == pytest.approx(1.0, rel=1e-12)


# --- Mesh dictionaries ------------------------------------------------------------------------------------------

THREE = {"inlet": "inlet", "outlet": "outlet", "enclosure_wall": "pipeWall"}
FOUR = {**THREE, "solid_wall": "bodyWall"}


def test_three_patch_dictionaries_have_no_solid_wall_surface_feature_or_refinement() -> None:
    admission = admit_mesh_settings({"includedAngle": 120}, {"includedAngle": "user"})
    bounds = ((0.0, 0.0, 0.0), (1.0, 0.2, 0.2))
    three = mesh_dictionaries(admission, THREE, *bounds, (0.1, 0.1, 0.05))
    four = mesh_dictionaries(admission, FOUR, *bounds, (0.1, 0.1, 0.05))
    assert set(three) == set(four)
    assert "bodyWall" not in "".join(three.values())
    assert three["surfaceFeatureExtractDict"].count("includedAngle 120;") == 3
    assert four["surfaceFeatureExtractDict"].count("includedAngle 120;") == 4
    snappy = three["snappyHexMeshDict"]
    assert snappy.count(".stl") == 3 and snappy.count(".extendedFeatureEdgeMesh") == 3
    assert "pipeWall\n" in snappy and "type wall;" in snappy and "type patch;" in snappy
    assert three["blockMeshDict"] == four["blockMeshDict"]
    assert three["meshQualityDict"] == four["meshQualityDict"]


@pytest.mark.parametrize("patches", [
    {"inlet": "inlet", "outlet": "outlet"},
    {"inlet": "inlet", "outlet": "outlet", "solid_wall": "bodyWall"},
    {**FOUR, "extra": "extra"},
    {**THREE, "background": "x"},
    {},
])
def test_a_patch_map_of_neither_exact_shape_is_refused(patches: dict[str, str]) -> None:
    with pytest.raises(MeshSettingError) as error:
        mesh_dictionaries(admit_mesh_settings(None, None), patches, (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), (0.5, 0.5, 0.5))
    assert error.value.code == "PATCHES_INVALID"


def test_admit_mesh_setup_admits_a_three_patch_setup() -> None:
    contract = pipe_mapping()
    admitted = admit_mesh_setup({"mapping": contract.model_dump(mode="json")}, pipe_spec(), HOST)
    assert admitted.region.solid is None and admitted.region.mapping == contract
    location = select_location(admitted.region, admitted.settings, None)
    assert location.clearance_m > location.required_clearance_m
    low, high = enclosure_bounds_m(admitted.region)
    assert low == pytest.approx((-0.15, -0.005, -0.005)) and high == pytest.approx((0.15, 0.005, 0.005))


# --- Mesh reading against the CAD -------------------------------------------------------------------------------

def half_metre_duct(scale: float = 1.0) -> NativeCadSolid:
    """The 1 x 0.5 x 0.5 m box that ``two_cubes(scale=0.5)`` fills exactly, in metres, times ``scale``."""
    return NativeCadSolid("duct", bd.Pos(0.5 * scale, 0.25, 0.25) * bd.Box(1.0 * scale, 0.5, 0.5), "m",
                          translation(0.5 * scale, 0.25, 0.25))


def test_mesh_reading_checks_a_three_patch_mesh_against_the_enclosure_volume(tmp_path: Path) -> None:
    two_cubes(tmp_path / "polyMesh", scale=0.5)
    duct = half_metre_duct()
    region = check_region(enclosure_only(duct), duct, None)
    assert region.fluid_volume_m3 == pytest.approx(0.25)
    result = mesh_reading.read_mesh_against_cad(region, tmp_path / "polyMesh")
    assert result["status"] == "agrees", result["reasons"]
    assert result["volume"]["mesh_m3"] == pytest.approx(0.25) and result["volume"]["cad_m3"] == pytest.approx(0.25)
    assert set(result["patches"]) == {"inlet", "outlet", "walls"}
    assert result["patches"]["walls"]["cad_m2"] == pytest.approx(2.0)
    assert result["patches"]["walls"]["mesh_m2"] == pytest.approx(2.0)
    assert result["centres"] == {"inside": 2, "on_boundary": 0, "outside": 0} and result["regions"] == 1


def test_mesh_reading_refuses_a_mesh_that_does_not_fill_the_enclosure(tmp_path: Path) -> None:
    two_cubes(tmp_path / "polyMesh", scale=0.5)
    longer = half_metre_duct(scale=2.0)  # the mesh fills only half of it
    region = check_region(enclosure_only(longer), longer, None)
    result = mesh_reading.read_mesh_against_cad(region, tmp_path / "polyMesh")
    assert result["status"] == "refused"
    assert any(reason.startswith("fluid volume differs from the CAD") for reason in result["reasons"])
    assert any(reason.startswith("patch walls area differs") for reason in result["reasons"])


def test_mesh_reading_refuses_cells_outside_the_fluid_and_unmapped_faces(tmp_path: Path) -> None:
    two_cubes(tmp_path / "polyMesh", scale=0.5)
    shorter = NativeCadSolid("duct", bd.Pos(0.25, 0.25, 0.25) * bd.Box(0.5, 0.5, 0.5), "m",
                             translation(0.25, 0.25, 0.25))
    region = check_region(enclosure_only(shorter, inlet_name="entry"), shorter, None)
    result = mesh_reading.read_mesh_against_cad(region, tmp_path / "polyMesh")
    assert result["status"] == "refused"
    assert "1 cell centres are outside the fluid (inside the solid or outside the enclosure)" in result["reasons"]
    assert "patch entry has no faces" in result["reasons"]
    assert "faces on unmapped patches: {'inlet': 1}" in result["reasons"]


# --- Design routes: faces, setup save and staleness, mesh run ---------------------------------------------------

def _wait(client: TestClient, url: str, states: set[str]) -> dict:
    deadline = time.time() + 10
    record: dict = {}
    while time.time() < deadline:
        record = client.get(url).json()
        if record["state"] in states:
            return record
        time.sleep(0.02)
    raise AssertionError(f"run never reached {states}: {record}")


def face_mapping(faces: dict[str, Any]) -> dict[str, Any]:
    """The route-level enclosure-only mapping built from the faces read, as a client would."""
    (solid,) = faces["solids"]
    xs = [face["center"][0] for face in solid["faces"]]
    inlet = [face["id"] for face in solid["faces"] if face["center"][0] == min(xs)]
    outlet = [face["id"] for face in solid["faces"] if face["center"][0] == max(xs)]
    return {"candidate_digest": faces["candidate_digest"], "enclosure_id": solid["part_id"], "solid_id": None,
            "inlet": {"name": "inlet", "faces": inlet}, "outlet": {"name": "outlet", "faces": outlet},
            "enclosure_wall": {"name": "wall", "faces": [face["id"] for face in solid["faces"]
                                                         if face["id"] not in inlet + outlet]},
            "solid_wall": None}


def _put(client: TestClient, base: str, project_id: str, component_id: str, body: dict):
    revision = next(item for item in client.get(base).json() if item["id"] == component_id)["revision"]
    return client.put(f"{base}/{component_id}/cfd-mesh/setup", json={
        **body, "expected_revision": revision, "expected_active_version_id": project_id})


def test_design_mesh_faces_save_staleness_and_run_accept_a_one_part_candidate(monkeypatch) -> None:
    initialize_database()
    regions: list = []

    def fake_mesh(region, settings, limits, case_dir: Path, *, location_point, cancel, on_log, bands):
        regions.append(region)
        return SnappyMeshExecution(status="meshed", settings={"values": {}}, limits={"values": {}}, cells=321)

    monkeypatch.setattr(case_runs, "run_snappy_mesh", fake_mesh)
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "single-body-mesh")
        _add_candidate(project_id, "pipe-a", pipe_spec())
        _attach(client, base, project_id, component_id, "geometry", candidate_id="pipe-a")

        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces")  # path 1: the faces read
        assert faces.status_code == 200, faces.text
        assert [solid["part_id"] for solid in faces.json()["solids"]] == ["pipe"]
        mapping = face_mapping(faces.json())

        named = _put(client, base, project_id, component_id, {"mapping": {
            **mapping, "solid_id": "ghost", "solid_wall": {"name": "ghost_wall", "faces": ["ghost:face:1"]}}})
        assert named.status_code == 422 and named.json()["detail"]["code"] == "source_mismatch"
        for key in ("solid_id", "solid_wall"):
            partial = {name: value for name, value in mapping.items() if name != key}
            assert _put(client, base, project_id, component_id, {"mapping": partial}).status_code == 422

        saved = _put(client, base, project_id, component_id, {"mapping": mapping})
        assert saved.status_code == 200, saved.text
        setup = saved.json()
        assert setup["region"]["clearance_m"] is None
        assert setup["region"]["fluid_volume_m3"] == pytest.approx(math.pi * 0.005**2 * 0.3, rel=1e-9)
        assert setup["mapping"]["solid_id"] is None and setup["mapping"]["solid_wall"] is None
        assert setup["stale"] is False
        read = client.get(f"{base}/{component_id}/cfd-mesh/setup").json()  # path 2: the staleness check
        assert read["stale"] is False and read["setup_digest"] == setup["setup_digest"]

        started = client.post(f"{base}/{component_id}/cfd-mesh-runs")  # path 3: the mesh run start
        assert started.status_code == 202, started.text
        run_id = started.json()["run_id"]
        record = _wait(client, f"{base}/{component_id}/cfd-mesh-runs/{run_id}", {"finished", "failed"})
        assert record["state"] == "finished" and record["mesh"]["cells"] == 321, record
        assert record["setup"]["mapping"]["solid_id"] is None
        (region,) = regions
        assert region.solid is None and region.clearance_m is None and region.mapping.roles == ENCLOSURE_ONLY_ROLES

        _add_candidate(project_id, "pipe-b", pipe_spec(diameter=12.0))
        _attach(client, base, project_id, component_id, "geometry", candidate_id="pipe-b")
        stale = client.get(f"{base}/{component_id}/cfd-mesh/setup").json()
        assert stale["stale"] is True and "changed" in stale["stale_reason"]
        refused = client.post(f"{base}/{component_id}/cfd-mesh-runs")
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "mesh_setup_stale"
        assert client.get(f"{base}/{component_id}/cfd-mesh-runs/{run_id}").json()["stale_reasons"] == [
            "geometry_changed"]


def test_design_mesh_refuses_a_null_pair_on_a_two_part_candidate() -> None:
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "single-body-two-parts")
        _add_candidate(project_id, "two-a", TWO_SOLID_SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="two-a")
        faces = client.get(f"{base}/{component_id}/cfd-mesh/faces").json()
        enclosure = next(solid for solid in faces["solids"] if solid["part_id"] == "enclosure")
        mapping = face_mapping({"candidate_digest": faces["candidate_digest"], "solids": [enclosure]})
        response = _put(client, base, project_id, component_id, {"mapping": mapping})
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "internal_body_unmapped"
        assert response.json()["detail"]["identities"] == ["body"]
        assert client.get(f"{base}/{component_id}/cfd-mesh/setup").json() is None


# --- Mesh run with fake pinned tools: the same checks on three patches (criterion 3) ------------------------------

THREE_FACES = {"background": 0, "inlet": 40, "outlet": 40, "walls": 160}


def _snappy(monkeypatch, tmp_path: Path, tools, settings=None, limits=None):
    from app.modules.bluecad.cfd_pipe import snappy_execution
    from app.modules.bluecad.cfd_pipe.mesh_limits import admit_mesh_limits

    box = unit_box()
    monkeypatch.setattr(snappy_execution, "resolve_tool", tools.resolve)
    monkeypatch.setattr(snappy_execution, "run_tool", tools.run)
    monkeypatch.setattr(snappy_execution, "read_mesh_against_cad", tools.read)
    return snappy_execution.run_snappy_mesh(
        check_region(enclosure_only(box), box, None), settings or admit_mesh_settings(None, None),
        limits or admit_mesh_limits(None, None, HOST), tmp_path / "case")


def test_mesh_run_without_a_body_checks_three_surfaces_and_meshes(monkeypatch, tmp_path: Path) -> None:
    from tests.test_478_snappy_execution import FakeTools

    tools = FakeTools(faces=THREE_FACES)
    result = _snappy(monkeypatch, tmp_path, tools)
    assert result.status == "meshed", result.reasons
    order = [call[0] for call in tools.calls]
    assert order == ["openfoam_surfacecheck"] * 3 + ["openfoam_blockmesh", "openfoam_surfacefeatureextract",
                                                     "openfoam_snappyhexmesh", "openfoam_checkmesh"]
    assert result.patch_faces == THREE_FACES
    stls = sorted(name for name in result.files if name.endswith(".stl"))
    assert stls == ["constant/triSurface/inlet.stl", "constant/triSurface/outlet.stl", "constant/triSurface/walls.stl"]
    manifest = (tmp_path / "case" / "constant" / "triSurface" / "cfd_surface_manifest.json").read_text()
    assert '"internal_body": false' in manifest


@pytest.mark.parametrize(("faces", "check", "reading", "reason"), [
    ({**THREE_FACES, "walls": 0}, None, None, "patch walls has no faces"),
    ({**THREE_FACES, "background": 12}, None, None, "background patch has 12 faces"),
    (THREE_FACES, "Create mesh for time = 2\n    cells:            5000\n ***Zero or negative cell volume detected.\n"
                  "Failed 1 mesh checks.\n", None, "checkMesh failed 1 checks"),
    (THREE_FACES, None, ["1 cell centres are outside the fluid (inside the solid or outside the enclosure)"],
     "independent reading: 1 cell centres are outside the fluid"),
    (THREE_FACES, None, ["the cells form 2 disconnected regions, not one"],
     "independent reading: the cells form 2 disconnected regions"),
])
def test_mesh_run_without_a_body_refuses_a_bad_mesh_like_two_solids(monkeypatch, tmp_path: Path, faces, check,
                                                                    reading, reason) -> None:
    from tests.test_478_snappy_execution import OK_CHECK, FakeTools

    tools = FakeTools(faces=faces, check=check or OK_CHECK)
    if reading is not None:
        tools.reading = {"status": "refused", "reasons": reading}
    result = _snappy(monkeypatch, tmp_path, tools)
    assert result.status == "refused"
    assert any(item.startswith(reason) for item in result.reasons), result.reasons
