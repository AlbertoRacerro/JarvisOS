"""Spec 506: generic CFD on a single body (no internal solid), with the two-solid identity pinned."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.bluecad.cfd_pipe import case_runs
from app.modules.bluecad.cfd_pipe.generic_flow_execution import generic_flow_coverage, generic_flow_dictionaries
from app.modules.bluecad.cfd_pipe.generic_flow_settings import admit_generic_flow_settings
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, HostReadings
from app.modules.bluecad.cfd_pipe.mesh_location import enclosure_bounds_m, select_location
from app.modules.bluecad.cfd_pipe.mesh_setup import admit_mesh_setup
from app.modules.bluecad.cfd_pipe.region_mapping import (
    NamedPatch,
    RegionMapping,
    face_catalogue,
    native_candidate_solids,
)
from app.modules.bluecad.cfd_pipe.snappy_settings import mesh_dictionaries
from app.modules.bluecad.export import export_native_candidate_region
from app.modules.workspaces import design_mesh
from tests.test_216_component_reduced_models import _add_candidate, _attach, _project
from tests.test_478_mesh_setup import SPEC as TWO_SOLID_SPEC

HOST = HostReadings(64 * GIB, 400 * GIB, 500 * GIB, "2026-01-01T00:00:00+00:00", "test meminfo", "test disk")
TWO_ROLES = ("inlet", "outlet", "enclosure_wall", "solid_wall")


@pytest.fixture(autouse=True)
def host(monkeypatch):
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _dumped(mapping: dict[str, Any]) -> str:
    return json.dumps(mapping, sort_keys=True, separators=(",", ":"), allow_nan=False)


# --- Two-solid identity (Spec 506 criterion 2) -----------------------------------------------------------------

SIGNIFICANT_DIGITS = 9


def _rounded(value: Any) -> Any:
    """Round every float to SIGNIFICANT_DIGITS significant digits (and fold -0.0 into 0.0), recursively.

    Nine digits absorb the ~1e-15 relative noise different geometry-kernel builds produce, yet still catch a relative
    change of 1e-8 or more in any area, volume, deflection, tolerance or transform entry.
    """
    if isinstance(value, float):
        return float(f"{value:.{SIGNIFICANT_DIGITS - 1}e}") + 0.0
    if isinstance(value, dict):
        return {key: _rounded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_rounded(item) for item in value]
    return value


def _flat(value: Any, path: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        return {leaf: item for key, part in value.items() for leaf, item in _flat(part, f"{path}.{key}").items()}
    if isinstance(value, list):
        return {leaf: item for index, part in enumerate(value) for leaf, item in _flat(part, f"{path}[{index}]").items()}
    return {path: value}


def reduced_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """The manifest without tessellation-derived fields, which vary across machines, with floats rounded.

    Dropped: per-patch STL sha256 and triangle count, the triangulation_checks block (triangle and edge counts), and
    the kernel and triangulation-kernel library versions. Every other field, including patch names, sources, face
    areas, deflection and tolerance parameters and the source digests, stays pinned. The manifest's own
    manifest_sha256 is dropped because it covers the dropped fields.
    """
    reduced = json.loads(json.dumps(manifest))
    for entry in reduced["patches"].values():
        del entry["sha256"], entry["triangles"]
    del reduced["triangulation_checks"], reduced["manifest_sha256"]
    del reduced["checks"]["kernel"], reduced["checks"]["triangulation_kernel"]
    return _rounded(reduced)


def two_solid_mapping() -> RegionMapping:
    """The Spec 478 native fixture (enclosure around one body), mapped by face position as the tests do."""
    digest, sources = native_candidate_solids(TWO_SOLID_SPEC)
    outer = face_catalogue(sources["enclosure"])
    inlet = [key for key, face in outer.items() if abs(face.center().X) < 1e-6]
    outlet = [key for key, face in outer.items() if abs(face.center().X - 1000) < 1e-6]
    return RegionMapping(
        candidate_digest=digest, enclosure_id="enclosure", solid_id="body",
        inlet=NamedPatch(name="inlet", faces=tuple(inlet)),
        outlet=NamedPatch(name="outlet", faces=tuple(outlet)),
        enclosure_wall=NamedPatch(name="wall", faces=tuple(sorted(outer.keys() - set(inlet) - set(outlet)))),
        solid_wall=NamedPatch(name="body_wall", faces=tuple(face_catalogue(sources["body"]))))


def _flow_admissions() -> dict[str, Any]:
    thermal = {"solver_mode": "buoyantBoussinesqSimpleFoam", "solid_wall_thermal_mode": "fixed_heat_flux",
               "solid_wall_heat_flux_w_m2": 2000.0, "enclosure_wall_thermal_mode": "fixed_temperature"}
    laminar = {"simulationType": "laminar", "inlet_spec": "volumetric_flow_rate"}
    return {
        "default": admit_generic_flow_settings({}, {}),
        "thermal": admit_generic_flow_settings(thermal, {key: "user" for key in thermal}),
        "laminar": admit_generic_flow_settings(laminar, {key: "user" for key in laminar}),
    }


def two_solid_identity(tmp_path: Path) -> dict[str, Any]:
    """Every identity-bearing output of a two-solid setup, as digests of the exact text."""
    mapping = two_solid_mapping()
    dumped = mapping.model_dump(mode="json")
    admitted = admit_mesh_setup({"mapping": dumped}, TWO_SOLID_SPEC, HOST)
    location = select_location(admitted.region, admitted.settings, None)
    patches = {role: getattr(mapping, role).name for role in TWO_ROLES}
    dictionaries = mesh_dictionaries(admitted.settings, patches, *enclosure_bounds_m(admitted.region), location.point)
    manifest = export_native_candidate_region(mapping, TWO_SOLID_SPEC, tmp_path / "surfaces")
    flows = {}
    for name, admission in _flow_admissions().items():
        files = generic_flow_dictionaries(admission, patches, 0.785)
        coverage = generic_flow_coverage(mesh_run_id="m" * 32, mesh_run_record={"mesh": {"cells": 4200},
                                         "candidate_digest": mapping.candidate_digest},
                                         mesh_setup={"mapping": dumped}, admission=admission, patches=patches)
        flows[name] = {"setup_digest": admission.setup_digest,
                       "files": {path: _sha(text) for path, text in files.items()},
                       "coverage": _sha(_dumped(coverage))}
    return {
        "candidate_digest": mapping.candidate_digest,
        "mapping_json": _sha(_dumped(dumped)),
        "mesh_dictionaries": {name: _sha(text) for name, text in dictionaries.items()},
        "location": list(location.point),
        "manifest_patches": sorted(manifest["patches"]),
        "manifest_checks": sorted(manifest["checks"]),
        "flows": flows,
    }


def two_solid_setup_digest() -> tuple[str, dict[str, Any]]:
    """Save the two-solid setup through the Design route and return its setup digest and stored mapping."""
    initialize_database()
    with TestClient(app) as client:
        project_id, base, component_id = _project(client, "golden-506")
        _add_candidate(project_id, "native-golden", TWO_SOLID_SPEC)
        _attach(client, base, project_id, component_id, "geometry", candidate_id="native-golden")
        revision = next(item for item in client.get(base).json() if item["id"] == component_id)["revision"]
        saved = client.put(f"{base}/{component_id}/cfd-mesh/setup", json={
            "mapping": two_solid_mapping().model_dump(mode="json"),
            "settings": {"values": {"surfaceLevel": [2, 3]}, "sources": {"surfaceLevel": "user"}},
            "expected_revision": revision, "expected_active_version_id": project_id})
        assert saved.status_code == 200, saved.text
        return saved.json()["setup_digest"], saved.json()["mapping"]


# Recorded on the unchanged code at c5ae59fd (before Spec 506); never edit these to make a test pass.
GOLDEN: dict[str, Any] = {'candidate_digest': 'sha256:7a9befe59e34dd1dc4ec1aed0e1c1d51e3acadfc4df8862cbe90ff04954f7d40',
 'flows': {'default': {'coverage': '6a099685532095e864735e907b192acc5f582ffc4cefbbfeaa66ee818e037b1d',
                       'files': {'0/U': '535e5e0b800ef88f9b6bf9cba9fa1baa9880f6768a069a2d2a80d4eaae5c8022',
                                 '0/k': '002d258224ef817a463939104fd0f01aca53035777fe2930936bb82f4be47e2c',
                                 '0/nut': '4d2fb39c78463048bfc084579e7bbb20be57f27097018c32fad6d1a0122c8298',
                                 '0/omega': 'c7dbf5a0edfcb6558be9759cf8a7f3c4803dd5dd899fe71eef81c94f72781845',
                                 '0/p': 'bcdf3f7a3dde09df1b66f118e97a5eb748d8b6895c1d6f6989e71bfcda129cab',
                                 'constant/transportProperties': '62ae305f55e27981e5c9309d9191a71fd8a8c5799bd9fc01a4f6cc25029954a1',
                                 'constant/turbulenceProperties': 'c9c76c037c5c99caf306bb37be2191108898b00217c38a6dbb73badd5d4aed67',
                                 'system/controlDict': 'b72367abefe3151d8cf8e032f27173d95f49cccf41d6de5fa15dec2253730824',
                                 'system/fvSchemes': '2502efe3a95cbd2ee508c6c64a7108f86fcfb75164db59ed42fad886d0f2f139',
                                 'system/fvSolution': 'bcb81f35b8fc7bf670af8f09b781510ce264519ba7c395bfeaab693ef6a8d41e'},
                       'setup_digest': 'sha256:317225d0b2f5794f372223e6940985627397760e8176331bd0e559237a7ba7e2'},
           'laminar': {'coverage': '9d7b61eb6673c42f8fcfa4cd046246b4631bd18f9e3bf5d3147c0a603b5f8e74',
                       'files': {'0/U': '85c871a7918e0e4b8bb1f312b6e5204daeb234d7b28a3ff642352b239feadfd4',
                                 '0/p': 'bcdf3f7a3dde09df1b66f118e97a5eb748d8b6895c1d6f6989e71bfcda129cab',
                                 'constant/transportProperties': '62ae305f55e27981e5c9309d9191a71fd8a8c5799bd9fc01a4f6cc25029954a1',
                                 'constant/turbulenceProperties': 'acf73e0a477bfd15180536bb249e8d5128eaad9a4863ba1c6cfa386120fb377a',
                                 'system/controlDict': 'f4fafec54b6e24bd9c560baf49bbbc0763c843523beb35c1775d2332c7a0e4db',
                                 'system/fvSchemes': '5645530462e5bbad4dcfdde3d6f3f0f9b98a34c23abe47bb4f154d1a4d5325c6',
                                 'system/fvSolution': 'ee0390e00e2974144e73dd0b99f1223fd33f22682b5b022854003b65d51d8e27'},
                       'setup_digest': 'sha256:cca718e666d09e144d47674e70da20b85447a0a67e60f1908adec6327e14f2a6'},
           'thermal': {'coverage': '89362e4f0a7da1b4a9a408e0b72308f0e2c2d8d0482b837bc4072a1111ed0ebd',
                       'files': {'0/T': 'eeeb3cedf1b1d1d2665ec3d57ab3b25b8f5f9f7343463d9e09cfea9453c49578',
                                 '0/U': '535e5e0b800ef88f9b6bf9cba9fa1baa9880f6768a069a2d2a80d4eaae5c8022',
                                 '0/alphat': '803e3795de6ad628f8002a9dd6e0cb6750ed3acfe437352b9e7fdda48fa7cc71',
                                 '0/k': '002d258224ef817a463939104fd0f01aca53035777fe2930936bb82f4be47e2c',
                                 '0/nut': '4d2fb39c78463048bfc084579e7bbb20be57f27097018c32fad6d1a0122c8298',
                                 '0/omega': 'c7dbf5a0edfcb6558be9759cf8a7f3c4803dd5dd899fe71eef81c94f72781845',
                                 '0/p': '5ac4f029cce7ffa6e42e8f38f2b2b6059272f3fb64b8ffafd4f32b2068c95f75',
                                 '0/p_rgh': 'f04de8bc2259a71d8087e81b439ee2acfe4a716443e2d9b600d66cc64c9b670b',
                                 'constant/g': '496242157290aae5033d11c771cd700afb65c5e5294b4b9a1cca095b8d705b80',
                                 'constant/transportProperties': '619614985f98dfdead5dc650141c3b2bd702c634332a6090dc57784815f7249c',
                                 'constant/turbulenceProperties': 'c9c76c037c5c99caf306bb37be2191108898b00217c38a6dbb73badd5d4aed67',
                                 'system/controlDict': 'e05bf12455e140f80b9a7c2c6be3b07fc3d0fd703d85752ff629d77aa18cc6a9',
                                 'system/fvSchemes': '4e96ba91306b911292e7238e02773a253f9dc7ad4c8a16460d097b3745979736',
                                 'system/fvSolution': '0ac80f73db9ff295efbb9b9b0ee3b57b40994c4d799a132a2914525f302901eb'},
                       'setup_digest': 'sha256:e3eeade993524c85d5de91a13b00de92cd789af3346a8f7989740806ca4c0181'}},
 'location': [0.14179307431731478, -0.35400865710335655, -0.22201154280447538],
 'manifest_checks': ['angular_deflection_rad',
                     'clearance_m',
                     'enclosure_solid_triangle_intersection',
                     'enclosure_valid',
                     'fluid_volume_m3',
                     'kernel',
                     'linear_deflection_m',
                     'single_connected_fluid',
                     'solid_valid',
                     'tolerance_m',
                     'triangulation_kernel'],
 'manifest_patches': ['enclosure_wall', 'inlet', 'outlet', 'solid_wall'],
 'mapping_json': '097b95e01dd7c6c157a937afc646ce079b691ec553c81b317153a52cbb9e41ff',
 'mesh_dictionaries': {'blockMeshDict': 'f1d9cab78b8bf61ddb726d823c04ece036d94da7a8235a4d5a7ec4e5d60beee1',
                       'meshQualityDict': '7cd104c288d1782a16c9bd5fec80fad505301b5566679bff993436f8cef18ec7',
                       'snappyHexMeshDict': '847ce68b911dabbc615924e3945c15e0997728965cdb18295cafe98ea7653599',
                       'surfaceFeatureExtractDict': 'eb15da2f4bf6c4e844f3b0eebd60eef2f42b7d9f3d3a23de34afe7d194389c57'}}
# Reduced export manifest (see reduced_manifest), floats rounded to 9 significant digits, one entry per field path.
GOLDEN_MANIFEST_REDUCED: dict[str, Any] = {'.candidate_digest': 'sha256:7a9befe59e34dd1dc4ec1aed0e1c1d51e3acadfc4df8862cbe90ff04954f7d40',
 '.checks.angular_deflection_rad': 0.1,
 '.checks.clearance_m': 0.25,
 '.checks.enclosure_solid_triangle_intersection': 'unverified',
 '.checks.enclosure_valid': True,
 '.checks.fluid_volume_m3': 0.7696902,
 '.checks.linear_deflection_m': 0.001,
 '.checks.single_connected_fluid': True,
 '.checks.solid_valid': True,
 '.checks.tolerance_m': 1.73205081e-06,
 '.patches.enclosure_wall.file': 'wall.stl',
 '.patches.enclosure_wall.kernel_face_area_m2': 3.14159265,
 '.patches.enclosure_wall.name': 'wall',
 '.patches.enclosure_wall.source_faces[0]': 'enclosure:face:3861f62da7070a067de8',
 '.patches.enclosure_wall.source_part_id': 'enclosure',
 '.patches.inlet.file': 'inlet.stl',
 '.patches.inlet.kernel_face_area_m2': 0.785398163,
 '.patches.inlet.name': 'inlet',
 '.patches.inlet.source_faces[0]': 'enclosure:face:16b7186f6b87a8c83c51',
 '.patches.inlet.source_part_id': 'enclosure',
 '.patches.outlet.file': 'outlet.stl',
 '.patches.outlet.kernel_face_area_m2': 0.785398163,
 '.patches.outlet.name': 'outlet',
 '.patches.outlet.source_faces[0]': 'enclosure:face:fe0a05b42f13b35a2a62',
 '.patches.outlet.source_part_id': 'enclosure',
 '.patches.solid_wall.file': 'body_wall.stl',
 '.patches.solid_wall.kernel_face_area_m2': 0.376991118,
 '.patches.solid_wall.name': 'body_wall',
 '.patches.solid_wall.source_faces[0]': 'body:face:46dcd5d3c693bd070151',
 '.patches.solid_wall.source_faces[1]': 'body:face:a339d397d5791cc520f0',
 '.patches.solid_wall.source_faces[2]': 'body:face:a3dc2cbd8777b4803321',
 '.patches.solid_wall.source_part_id': 'body',
 '.source.body.metres_per_unit': 0.001,
 '.source.body.source_sha256': '6e6e7beccf7de5cd3de0f1b8f67b750fc6adb28b7e4021772da070dfed86e985',
 '.source.body.transform[0][0]': 1.0,
 '.source.body.transform[0][1]': 0.0,
 '.source.body.transform[0][2]': 0.0,
 '.source.body.transform[0][3]': 250.0,
 '.source.body.transform[1][0]': 0.0,
 '.source.body.transform[1][1]': 1.0,
 '.source.body.transform[1][2]': 0.0,
 '.source.body.transform[1][3]': 0.0,
 '.source.body.transform[2][0]': 0.0,
 '.source.body.transform[2][1]': 0.0,
 '.source.body.transform[2][2]': 1.0,
 '.source.body.transform[2][3]': 0.0,
 '.source.body.transform[3][0]': 0.0,
 '.source.body.transform[3][1]': 0.0,
 '.source.body.transform[3][2]': 0.0,
 '.source.body.transform[3][3]': 1.0,
 '.source.body.units': 'mm',
 '.source.body.units_provenance': 'bluecad_geometry_spec_v0_1',
 '.source.enclosure.metres_per_unit': 0.001,
 '.source.enclosure.source_sha256': 'ed71ed206dcf13e6068909fa777ccd340100e29bbe5ecf649c08f137870250e0',
 '.source.enclosure.transform[0][0]': 1.0,
 '.source.enclosure.transform[0][1]': 0.0,
 '.source.enclosure.transform[0][2]': 0.0,
 '.source.enclosure.transform[0][3]': 0.0,
 '.source.enclosure.transform[1][0]': 0.0,
 '.source.enclosure.transform[1][1]': 1.0,
 '.source.enclosure.transform[1][2]': 0.0,
 '.source.enclosure.transform[1][3]': 0.0,
 '.source.enclosure.transform[2][0]': 0.0,
 '.source.enclosure.transform[2][1]': 0.0,
 '.source.enclosure.transform[2][2]': 1.0,
 '.source.enclosure.transform[2][3]': 0.0,
 '.source.enclosure.transform[3][0]': 0.0,
 '.source.enclosure.transform[3][1]': 0.0,
 '.source.enclosure.transform[3][2]': 0.0,
 '.source.enclosure.transform[3][3]': 1.0,
 '.source.enclosure.units': 'mm',
 '.source.enclosure.units_provenance': 'bluecad_geometry_spec_v0_1',
 '.version': 'bluecad_cfd_surface_manifest_v1'}
GOLDEN_STORED_MAPPING: dict[str, Any] = {'candidate_digest': 'sha256:7a9befe59e34dd1dc4ec1aed0e1c1d51e3acadfc4df8862cbe90ff04954f7d40',
 'enclosure_id': 'enclosure',
 'enclosure_wall': {'faces': ['enclosure:face:3861f62da7070a067de8'], 'name': 'wall'},
 'inlet': {'faces': ['enclosure:face:16b7186f6b87a8c83c51'], 'name': 'inlet'},
 'outlet': {'faces': ['enclosure:face:fe0a05b42f13b35a2a62'], 'name': 'outlet'},
 'solid_id': 'body',
 'solid_wall': {'faces': ['body:face:46dcd5d3c693bd070151',
                          'body:face:a339d397d5791cc520f0',
                          'body:face:a3dc2cbd8777b4803321'],
                'name': 'body_wall'},
 'version': 'bluecad_cfd_region_mapping_v1'}
GOLDEN_SETUP_DIGEST = "sha256:933481dc57d8fb81101c1727b193a7bbfd64f830ab2abba02f1919a96e18031f"


def test_two_solid_outputs_equal_the_golden_values_recorded_before_spec_506(tmp_path: Path) -> None:
    assert two_solid_identity(tmp_path) == GOLDEN


def test_two_solid_setup_digest_and_stored_mapping_equal_the_golden_values() -> None:
    digest, stored = two_solid_setup_digest()
    assert stored == GOLDEN_STORED_MAPPING
    assert digest == GOLDEN_SETUP_DIGEST
    # An existing stored two-solid record loads and validates unchanged.
    assert RegionMapping.model_validate(GOLDEN_STORED_MAPPING).model_dump(mode="json") == GOLDEN_STORED_MAPPING


def test_two_solid_reduced_manifest_equals_the_golden_fields_recorded_before_spec_506(tmp_path: Path) -> None:
    mapping = two_solid_mapping()
    manifest = export_native_candidate_region(mapping, TWO_SOLID_SPEC, tmp_path / "surfaces")
    actual = _flat(reduced_manifest(manifest))
    assert sorted(actual) == sorted(GOLDEN_MANIFEST_REDUCED), "manifest field set changed"
    for field, expected in GOLDEN_MANIFEST_REDUCED.items():
        assert actual[field] == expected, f"manifest field {field}: {actual[field]!r} != golden {expected!r}"
