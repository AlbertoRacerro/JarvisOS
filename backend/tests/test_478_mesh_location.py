"""Checked locationInMesh selection on analytic native CAD (spec 478)."""

import build123d as bd
import pytest

from app.modules.bluecad.cfd_pipe.mesh_location import OFFSET_FRACTION, select_location
from app.modules.bluecad.cfd_pipe.region_mapping import NativeCadSolid, check_region
from app.modules.bluecad.cfd_pipe.snappy_settings import MeshSettingError, admit_mesh_settings
from tests.test_478_cfd_region_mapping import geometry, mapping, translation


def region(body_radius: float = 100):
    box, _ = geometry()
    body = NativeCadSolid("body", bd.Pos(500, 500, 500) * bd.Cylinder(body_radius, 500), "mm",
                          translation(500, 500, 500))
    return check_region(mapping(box, body), box, body)


def test_centroid_inside_the_solid_falls_back_to_the_first_lattice_point() -> None:
    checked = region()
    admission = admit_mesh_settings(None, None)
    location = select_location(checked, admission)
    # The fluid centroid is the cylinder axis; the first lattice point is at 1/8 of the box.
    assert location.origin == "lattice" and location.candidate == 1
    cell_x = 1.0 * (1 + 2 * 0.02 * 3**0.5) / 20
    assert location.point[0] == pytest.approx(0.125 + OFFSET_FRACTION * cell_x)
    assert location.clearance_m > location.required_clearance_m >= checked.tolerance_m
    assert select_location(checked, admission) == location


def test_centroid_is_taken_when_it_is_fluid() -> None:
    box, _ = geometry()
    body = NativeCadSolid("body", bd.Pos(800, 500, 500) * bd.Sphere(50), "mm", translation(800, 500, 500))
    location = select_location(check_region(mapping(box, body), box, body), admit_mesh_settings(None, None))
    assert location.origin == "centroid" and location.candidate == 0


def test_user_point_passes_the_same_checks() -> None:
    checked = region()
    admission = admit_mesh_settings(None, None)
    assert select_location(checked, admission, (0.2, 0.2, 0.2)).origin == "user"
    for bad in ((0.5, 0.5, 0.5), (1.5, 0.5, 0.5), (0.0001, 0.5, 0.5), (float("nan"), 0, 0), (0.2, 0.2)):
        with pytest.raises(MeshSettingError) as error:
            select_location(checked, admission, bad)
        assert error.value.code == "LOCATION_INVALID"


def test_refuses_when_no_candidate_has_a_finest_cell_of_clearance() -> None:
    checked = region()
    coarse = admit_mesh_settings({"blocks": [1, 1, 1], "surfaceLevel": [0, 0]}, {"blocks": "user", "surfaceLevel": "user"})
    with pytest.raises(MeshSettingError) as error:
        select_location(checked, coarse)
    assert error.value.code == "LOCATION_NOT_FOUND"
