"""Spec 478: typed native mesh settings and generated dictionaries, offline."""

from __future__ import annotations

import pytest

from app.modules.bluecad.cfd_pipe.snappy_settings import (
    SETTING_FIELDS,
    MeshSettingError,
    admit_mesh_settings,
    background_cells,
    background_vertices,
    mesh_dictionaries,
)

PATCHES = {"inlet": "inlet", "outlet": "outlet", "enclosure_wall": "pipeWall", "solid_wall": "bodyWall"}


def test_defaults_are_the_spec_values_with_default_source() -> None:
    admission = admit_mesh_settings(None, None)
    assert admission.values["blocks"] == (20, 16, 12)
    assert admission.values["surfaceLevel"] == (2, 2)
    assert admission.values["includedAngle"] == 150.0
    assert admission.values["maxGlobalCells"] == 2_000_000
    assert set(admission.sources.values()) == {"default"}
    # The tutorial values disable these three checks; the result must list them.
    assert admission.disabled_checks == ("minArea", "minTriangleTwist", "minEdgeLength")
    assert background_cells(admission) == 20 * 16 * 12


def test_set_value_needs_its_source_and_keeps_it() -> None:
    with pytest.raises(MeshSettingError) as error:
        admit_mesh_settings({"includedAngle": 120}, None)
    assert error.value.code == "SETTING_SOURCE_INVALID"
    admission = admit_mesh_settings({"includedAngle": 120, "blocks": [10, 10, 10]},
                                    {"includedAngle": "chat", "blocks": "user"})
    assert admission.values["includedAngle"] == 120.0
    assert admission.values["blocks"] == (10, 10, 10)
    assert admission.sources["includedAngle"] == "chat"
    assert admission.sources["blocks"] == "user"
    assert admission.sources["tolerance"] == "default"


@pytest.mark.parametrize(
    ("name", "value", "code"),
    [
        ("includedAngle", 181, "SETTING_OUT_OF_DOMAIN"),
        ("blocks", [10, 0, 10], "SETTING_OUT_OF_DOMAIN"),
        ("blocks", [10, 10], "SETTING_WRONG_TYPE"),
        ("blocks", [10, 10.5, 10], "SETTING_WRONG_TYPE"),
        ("surfaceLevel", [3, 2], "SETTING_OUT_OF_DOMAIN"),
        ("simpleGrading", [1, 0, 1], "SETTING_OUT_OF_DOMAIN"),
        ("tolerance", float("nan"), "SETTING_NOT_FINITE"),
        ("tolerance", 10**400, "SETTING_NOT_FINITE"),
        ("nSolveIter", True, "SETTING_WRONG_TYPE"),
        ("minDeterminant", 0, "SETTING_OUT_OF_DOMAIN"),
        ("padding_fraction", 0.6, "SETTING_OUT_OF_DOMAIN"),
        ("addLayers", True, "SETTING_UNKNOWN"),
        ("relaxed", {}, "SETTING_UNKNOWN"),
        ("blocks", [2**31, 1, 1], "SETTING_OUT_OF_DOMAIN"),
        ("nSolveIter", 2**40, "SETTING_OUT_OF_DOMAIN"),
    ],
)
def test_values_outside_the_native_domain_or_deferred_keys_are_refused(name: str, value: object, code: str) -> None:
    with pytest.raises(MeshSettingError) as error:
        admit_mesh_settings({name: value}, {name: "user"})
    assert error.value.code == code
    assert error.value.field == name


def test_no_application_maximum_on_resolution() -> None:
    # Costly settings are bounded by the run limits, not by a hidden refusal.
    admission = admit_mesh_settings({"surfaceLevel": [9, 12], "nSolveIter": 10**6},
                                    {"surfaceLevel": "local_model", "nSolveIter": "user"})
    assert admission.values["surfaceLevel"] == (9, 12)


@pytest.mark.parametrize(
    ("name", "value"),
    [("minTwist", -1), ("maxNonOrtho", 180), ("maxBoundarySkewness", -1), ("minVol", -1e30), ("minTwist", -2),
     ("minFaceWeight", 0), ("minVolRatio", 0), ("maxConcave", 180), ("minTetQuality", -1e30)],
)
def test_native_disabling_values_are_admitted_and_listed(name: str, value: float) -> None:
    admission = admit_mesh_settings({name: value}, {name: "user"})
    assert name in admission.disabled_checks


def test_enabled_quality_values_are_not_listed_disabled() -> None:
    admission = admit_mesh_settings({"minArea": 1e-12, "minEdgeLength": 1e-6, "minTriangleTwist": -0.5},
                                    {"minArea": "user", "minEdgeLength": "user", "minTriangleTwist": "user"})
    assert admission.disabled_checks == ()


def test_background_box_is_padded_by_the_diagonal_fraction() -> None:
    vertices = background_vertices((0.0, 0.0, 0.0), (3.0, 4.0, 0.0 + 12.0), 0.1)
    assert vertices[0] == pytest.approx((-1.3, -1.3, -1.3))
    assert vertices[6] == pytest.approx((4.3, 5.3, 13.3))
    with pytest.raises(MeshSettingError):
        background_vertices((0.0, 0.0, 0.0), (1.0, 0.0, 1.0), 0.02)


def test_dictionaries_carry_every_setting_and_the_fixed_values() -> None:
    admission = admit_mesh_settings({"includedAngle": 120, "nFeatureSnapIter": 7},
                                    {"includedAngle": "user", "nFeatureSnapIter": "chat"})
    files = mesh_dictionaries(admission, PATCHES, (0.0, 0.0, 0.0), (1.0, 0.2, 0.2), (0.1, 0.1, 0.05))
    assert set(files) == {"blockMeshDict", "surfaceFeatureExtractDict", "snappyHexMeshDict", "meshQualityDict"}
    block = files["blockMeshDict"]
    assert "hex (0 1 2 3 4 5 6 7) (20 16 12) simpleGrading (1 1 1)" in block
    assert "background" in block and "scale 1;" in block
    features = files["surfaceFeatureExtractDict"]
    for name in PATCHES.values():
        assert f"{name}.stl" in features
    assert features.count("includedAngle 120;") == 4
    snappy = files["snappyHexMeshDict"]
    for fixed in ("castellatedMesh true;", "snap true;", "addLayers false;", "implicitFeatureSnap false;",
                  "explicitFeatureSnap true;", "multiRegionFeatureSnap true;", "allowFreeStandingZoneFaces true;",
                  "mergeTolerance 1e-06;", "nSmoothScale 4;", "errorReduction 0.75;", "nFeatureSnapIter 7;",
                  "locationInMesh (0.1 0.1 0.05);", 'file "bodyWall.extendedFeatureEdgeMesh";'):
        assert fixed in snappy
    # Each features entry is an unnamed block, as OpenFOAM requires (found by a real v2412 run).
    assert '        {\n            file "inlet.extendedFeatureEdgeMesh";\n            level 0;\n        }' in snappy
    assert "pipeWall\n" in snappy and "type wall;" in snappy and "type patch;" in snappy
    quality = files["meshQualityDict"]
    for name, spec in SETTING_FIELDS.items():
        if spec.dictionary == "meshQualityDict":
            assert f"{name} " in quality and f"{name} " in snappy
    assert "#" not in "".join(files.values()).replace("// Generated", "")


def test_dictionaries_refuse_bad_patch_names_and_points() -> None:
    admission = admit_mesh_settings(None, None)
    bounds = ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0))
    with pytest.raises(MeshSettingError):
        mesh_dictionaries(admission, {**PATCHES, "outlet": "inlet"}, *bounds, (0.5, 0.5, 0.5))
    with pytest.raises(MeshSettingError):
        mesh_dictionaries(admission, {**PATCHES, "outlet": "background"}, *bounds, (0.5, 0.5, 0.5))
    with pytest.raises(MeshSettingError):
        mesh_dictionaries(admission, PATCHES, *bounds, (0.5, float("inf"), 0.5))
    for bad in ("a b", "a(b)", ".*", "a*", '"x"', "..", "(", "1inlet", ""):
        with pytest.raises(MeshSettingError) as error:
            mesh_dictionaries(admission, {**PATCHES, "inlet": bad}, *bounds, (0.5, 0.5, 0.5))
        assert error.value.code == "PATCHES_INVALID"


def test_a_source_for_an_unknown_setting_is_refused() -> None:
    with pytest.raises(MeshSettingError) as error:
        admit_mesh_settings(None, {"relaxed": "user"})
    assert error.value.code == "SETTING_UNKNOWN"


@pytest.mark.parametrize(
    ("low", "high"),
    [((0.0, 0.0), (1.0, 1.0)), ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0, 1.0)), ((-1e308, -1e308, -1e308), (1e308, 1e308, 1e308))],
)
def test_bad_bounds_are_typed_refusals(low: tuple, high: tuple) -> None:
    with pytest.raises(MeshSettingError) as error:
        background_vertices(low, high, 0.02)
    assert error.value.code == "BOUNDS_INVALID"
