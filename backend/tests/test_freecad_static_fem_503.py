"""Spec 503 PR 1: settings contract, job, execution fail-closed paths, results, run record, routes (fake worker)."""

from __future__ import annotations

import math

import pytest

from app.modules.bluecad.freecad_fem import settings as fem


def _face(index: int = 1) -> dict:
    return {"face": index, "area_mm2": 100.0, "centroid_mm": [0.0, 5.0, 5.0], "normal": [-1.0, 0.0, 0.0]}


def _setup(**patch):
    return fem.apply_patch(None, patch, "user", host_cpus=4)


def test_defaults_carry_default_source_and_contract_lists_match() -> None:
    setup = fem.default_setup()
    assert set(setup["values"]) == set(fem.EDITABLE_FIELDS) == set(setup["sources"])
    assert set(setup["sources"].values()) == {"default"}
    contract = fem.settings_contract(host_cpus=4)
    assert set(contract["editable"]) == set(fem.EDITABLE_FIELDS)
    assert contract["not_yet_editable"] == fem.DEFERRED_SETTINGS
    assert all(reason for reason in contract["not_yet_editable"].values())
    assert contract["editable"]["solver_cpus"]["maximum"] == 4
    assert not set(contract["editable"]) & set(contract["not_yet_editable"])


@pytest.mark.parametrize("source", ["user", "chat", "local_model"])
def test_patch_labels_only_changed_fields(source: str) -> None:
    out = fem.apply_patch(None, {"mesh_max_length_mm": 2.5}, source, host_cpus=4)
    assert out["sources"]["mesh_max_length_mm"] == source
    assert out["sources"]["mesh_element_order"] == "default"
    again = fem.apply_patch(out, {"solver_cpus": 2}, "chat", host_cpus=4)
    assert again["sources"]["mesh_max_length_mm"] == source and again["sources"]["solver_cpus"] == "chat"


@pytest.mark.parametrize("source", ["default", "admin", "", None])
def test_patch_refuses_bad_source(source) -> None:
    with pytest.raises(fem.FemSettingError) as exc:
        fem.apply_patch(None, {"mesh_max_length_mm": 2.0}, source)
    assert exc.value.code == "SETTING_SOURCE_INVALID"


@pytest.mark.parametrize("source", ["user", "chat"])
@pytest.mark.parametrize(
    ("patch", "code"),
    [
        ({"mesh_max_length_mm": 0.0}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_max_length_mm": 1e9}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_max_length_mm": math.nan}, "SETTING_NOT_FINITE"),
        ({"mesh_max_length_mm": math.inf}, "SETTING_NOT_FINITE"),
        ({"mesh_max_length_mm": True}, "SETTING_NOT_FINITE"),
        ({"mesh_min_length_mm": -1.0}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_min_length_mm": 20.0}, "SETTING_INCONSISTENT"),
        ({"mesh_element_order": 3}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_element_order": "2"}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_algorithm_2d": "Bogus"}, "SETTING_OUT_OF_BOUNDS"),
        ({"mesh_algorithm_3d": 1}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_matrix_type": "mumps"}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_cpus": 0}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_cpus": 5}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_cpus": 1.5}, "SETTING_INVALID"),
        ({"solver_timeout_s": 1}, "SETTING_OUT_OF_BOUNDS"),
        ({"solver_timeout_s": 10**9}, "SETTING_OUT_OF_BOUNDS"),
        ({"self_weight_enabled": 1}, "SETTING_INVALID"),
        ({"gravity_m_s2": [0, 0, -101]}, "SETTING_OUT_OF_BOUNDS"),
        ({"gravity_m_s2": [0, 0]}, "SETTING_INVALID"),
        ({"gravity_m_s2": [0, 0, math.nan]}, "SETTING_NOT_FINITE"),
        ({"material_id": ""}, "SETTING_INVALID"),
        ({"material_id": 7}, "SETTING_INVALID"),
        ({"fixed": [{"faces": []}]}, "SETTING_INVALID"),
        ({"fixed": [{"faces": [{"face": 0}]}]}, "FACE_UNKNOWN"),
        ({"fixed": [{"faces": [{"face": 1}, {"face": 1}]}]}, "SETTING_INVALID"),
        ({"fixed": [{"faces": [_face()], "extra": 1}]}, "SETTING_UNKNOWN"),
        ({"forces": [{"faces": [_face()], "magnitude_n": 0.0, "direction": [1, 0, 0]}]}, "SETTING_OUT_OF_BOUNDS"),
        ({"forces": [{"faces": [_face()], "magnitude_n": 5.0, "direction": [0, 0, 0]}]}, "SETTING_OUT_OF_BOUNDS"),
        ({"forces": [{"faces": [_face()], "magnitude_n": math.inf, "direction": [1, 0, 0]}]}, "SETTING_NOT_FINITE"),
        ({"forces": [{"faces": [_face()], "magnitude_n": 5.0, "direction": [1, 0, 0], "reversed": "yes"}]}, "SETTING_INVALID"),
        ({"pressures": [{"faces": [_face()], "magnitude_mpa": -1.0}]}, "SETTING_OUT_OF_BOUNDS"),
        ({"pressures": [{"faces": [_face()], "magnitude_mpa": 1.0, "direction": [1, 0, 0]}]}, "SETTING_UNKNOWN"),
    ],
)
def test_out_of_bounds_and_malformed_values_are_refused(patch: dict, code: str, source: str) -> None:
    with pytest.raises(fem.FemSettingError) as exc:
        fem.apply_patch(None, patch, source, host_cpus=4)
    assert exc.value.code == code


@pytest.mark.parametrize("key", sorted(fem.DEFERRED_SETTINGS))
def test_every_deferred_setting_is_refused_with_its_reason(key: str) -> None:
    with pytest.raises(fem.FemSettingError) as exc:
        fem.apply_patch(None, {key: 1}, "chat")
    assert exc.value.code == "SETTING_DEFERRED"
    assert exc.value.detail["reason"] == fem.DEFERRED_SETTINGS[key]


def test_unknown_field_is_refused() -> None:
    with pytest.raises(fem.FemSettingError) as exc:
        fem.apply_patch(None, {"run_this_script": "import os"}, "user")
    assert exc.value.code == "SETTING_UNKNOWN"


def test_unknown_and_stale_faces_are_refused_against_the_inspected_part() -> None:
    known = {1: {"area_mm2": 100.0, "centroid_mm": [0.0, 5.0, 5.0]}}
    ok = fem.apply_patch(None, {"fixed": [{"faces": [_face(1)]}]}, "user", known_faces=known)
    assert ok["values"]["fixed"][0]["faces"][0]["face"] == 1
    with pytest.raises(fem.FemSettingError) as unknown:
        fem.apply_patch(None, {"fixed": [{"faces": [_face(2)]}]}, "user", known_faces=known)
    assert unknown.value.code == "FACE_UNKNOWN"
    moved = {1: {"area_mm2": 100.0, "centroid_mm": [0.0, 5.0, 9.0]}}
    with pytest.raises(fem.FemSettingError) as stale:
        fem.admit_setup(ok["values"], ok["sources"], known_faces=moved)
    assert stale.value.code == "FACE_STALE"
    resized = {1: {"area_mm2": 120.0, "centroid_mm": [0.0, 5.0, 5.0]}}
    assert fem.face_is_stale(_face(1), resized[1])


def test_complete_setup_round_trips() -> None:
    setup = _setup(
        material_id="steel",
        fixed=[{"faces": [_face(1)]}],
        forces=[{"faces": [_face(2)], "magnitude_n": 100.0, "direction": [0, 0, -1]}],
        pressures=[{"faces": [_face(3)], "magnitude_mpa": 2.0, "reversed": True}],
        self_weight_enabled=True,
    )
    again = fem.admit_setup(setup["values"], setup["sources"], host_cpus=4)
    assert again == setup
    assert again["values"]["forces"][0]["reversed"] is False


def test_unit_conversions() -> None:
    assert fem.pa_to_mpa(200e9) == pytest.approx(200000.0)
    assert fem.kg_m3_to_tonne_mm3(7850.0) == pytest.approx(7.85e-9)
    assert fem.m_s2_to_mm_s2(9.81) == pytest.approx(9810.0)
