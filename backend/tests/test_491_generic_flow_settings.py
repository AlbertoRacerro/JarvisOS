"""Spec 491 Slice 1: typed native OpenFOAM v2412 generic flow & heat transfer settings, offline."""

from __future__ import annotations

import pytest

from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    DEFERRED_SETTINGS,
    SETTING_FIELDS,
    GenericFlowSettingError,
    admit_generic_flow_settings,
    generic_flow_run_limits,
    generic_flow_schema,
    generic_flow_setup_digest,
)
from app.modules.bluecad.cfd_pipe.mesh_limits import GIB, MIB, HostReadings

HOST = HostReadings(64 * GIB, 500 * GIB, 1000 * GIB, "2026-12-20T00:00:00+00:00", "test meminfo", "test disk")


def test_defaults_sources_schema_and_digest_determinism() -> None:
    admission_a = admit_generic_flow_settings(None, None, host_readings=HOST)
    admission_b = admit_generic_flow_settings({}, {}, host_readings=HOST)
    assert admission_a.values["solver_mode"] == "simpleFoam"
    assert admission_a.values["simulationType"] == "RAS"
    assert admission_a.values["RASModel"] == "kOmegaSST"
    assert admission_a.values["gravity_m_s2"] == (0.0, 0.0, -9.81)
    assert admission_a.values["processors"] == 1
    assert set(admission_a.sources.values()) == {"default"}
    assert admission_a.setup_digest.startswith("sha256:")
    assert admission_a.setup_digest == admission_b.setup_digest
    assert admission_a.ceilings is not None and admission_a.ceilings["memory_bytes"] == 32 * GIB

    schema = generic_flow_schema(HOST)
    assert set(SETTING_FIELDS) <= set(schema["settings"])
    assert schema["patch_roles"] == ["inlet", "outlet", "enclosure_wall", "solid_wall"]
    assert schema["sources"] == ["chat", "default", "local_model", "user"]
    assert schema["deferred_settings"] == DEFERRED_SETTINGS
    assert schema["host_ceilings"]["memory_mb"] == 32 * 1024
    assert schema["settings"]["solver_mode"]["choices"] == ["simpleFoam", "buoyantBoussinesqSimpleFoam", "twoPhaseEulerFoam"]


def test_source_attribution_and_digest_sensitivity() -> None:
    base = admit_generic_flow_settings(
        {"solver_mode": "buoyantBoussinesqSimpleFoam", "solid_wall_thermal_mode": "fixed_heat_flux",
         "solid_wall_heat_flux_w_m2": 20_000.0, "Prt": 0.9},
        {"solver_mode": "user", "solid_wall_thermal_mode": "chat",
         "solid_wall_heat_flux_w_m2": "chat", "Prt": "local_model"},
        host_readings=HOST,
    )
    assert base.sources["solver_mode"] == "user"
    assert base.sources["solid_wall_thermal_mode"] == "chat"
    assert base.sources["Prt"] == "local_model"
    assert base.sources["nu"] == "default"

    # Changing a value changes setup_digest; identical values in different dict order keep digest identical.
    reordered = admit_generic_flow_settings(
        {"Prt": 0.9, "solid_wall_heat_flux_w_m2": 20_000.0,
         "solid_wall_thermal_mode": "fixed_heat_flux", "solver_mode": "buoyantBoussinesqSimpleFoam"},
        {"Prt": "user", "solid_wall_heat_flux_w_m2": "user",
         "solid_wall_thermal_mode": "user", "solver_mode": "user"},
    )
    assert reordered.setup_digest == base.setup_digest
    assert reordered.setup_digest == generic_flow_setup_digest(base.values)

    changed = admit_generic_flow_settings(
        {"solver_mode": "buoyantBoussinesqSimpleFoam", "solid_wall_thermal_mode": "fixed_heat_flux",
         "solid_wall_heat_flux_w_m2": 20_001.0, "Prt": 0.9},
        {"solver_mode": "user", "solid_wall_thermal_mode": "user",
         "solid_wall_heat_flux_w_m2": "user", "Prt": "user"},
    )
    assert changed.setup_digest != base.setup_digest


def test_source_errors_are_refused() -> None:
    with pytest.raises(GenericFlowSettingError) as exc:
        admit_generic_flow_settings({"nu": 1e-6}, None)
    assert exc.value.code == "SETTING_SOURCE_INVALID" and exc.value.field == "nu"

    with pytest.raises(GenericFlowSettingError) as exc:
        admit_generic_flow_settings({"nu": 1e-6}, {"nu": "default"})
    assert exc.value.code == "SETTING_SOURCE_INVALID"

    with pytest.raises(GenericFlowSettingError) as exc:
        admit_generic_flow_settings(None, {"nu": "user"})
    assert exc.value.code == "SETTING_SOURCE_INVALID"


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("solver_mode", "interFoam", "SETTING_DEFERRED"),
        ("solver_mode", 123, "SETTING_WRONG_TYPE"),
        ("simulationType", "inviscid", "SETTING_OUT_OF_DOMAIN"),
        ("RASModel", "SpalartAllmaras", "SETTING_OUT_OF_DOMAIN"),
        ("inlet_turbulence_intensity", 0.0005, "SETTING_OUT_OF_DOMAIN"),
        ("inlet_turbulence_intensity", 0.51, "SETTING_OUT_OF_DOMAIN"),
        ("inlet_mixing_length_m", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("nu", -1e-6, "SETTING_OUT_OF_DOMAIN"),
        ("rho_ref", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("cp_j_kg_k", float("nan"), "SETTING_NOT_FINITE"),
        ("beta", -1e-4, "SETTING_OUT_OF_DOMAIN"),
        ("TRef", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("Pr", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("Prt", -0.85, "SETTING_OUT_OF_DOMAIN"),
        ("gravity_m_s2", [0.0, -9.81], "SETTING_WRONG_TYPE"),
        ("gravity_m_s2", [0.0, float("inf"), -9.81], "SETTING_NOT_FINITE"),
        ("gravity_m_s2", [0.0, True, -9.81], "SETTING_WRONG_TYPE"),
        ("volumetric_flow_rate_m3_s", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("inlet_velocity_m_s", -1.0, "SETTING_OUT_OF_DOMAIN"),
        ("inlet_temperature_k", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("outlet_pressure_pa", float("inf"), "SETTING_NOT_FINITE"),
        ("enclosure_wall_temperature_k", -10.0, "SETTING_OUT_OF_DOMAIN"),
        ("solid_wall_temperature_k", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("endTime", 0, "SETTING_OUT_OF_DOMAIN"),
        ("endTime", 10.5, "SETTING_WRONG_TYPE"),
        ("endTime", True, "SETTING_WRONG_TYPE"),
        ("endTime", 2**31, "SETTING_OUT_OF_DOMAIN"),
        ("writeInterval", 0, "SETTING_OUT_OF_DOMAIN"),
        ("nNonOrthogonalCorrectors", -1, "SETTING_OUT_OF_DOMAIN"),
        ("convection_scheme", "Gauss linear", "SETTING_OUT_OF_DOMAIN"),
        ("relax_p", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("relax_p", 1.1, "SETTING_OUT_OF_DOMAIN"),
        ("relax_U", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("relax_T", 1.01, "SETTING_OUT_OF_DOMAIN"),
        ("relax_turb", 0.0, "SETTING_OUT_OF_DOMAIN"),
        ("residual_target", 1e-11, "SETTING_OUT_OF_DOMAIN"),
        ("residual_target", 0.2, "SETTING_OUT_OF_DOMAIN"),
        ("wall_seconds", 5.0, "SETTING_OUT_OF_DOMAIN"),
        ("wall_seconds", 50_000.0, "SETTING_OUT_OF_DOMAIN"),
        ("memory_mb", 128, "SETTING_OUT_OF_DOMAIN"),
        ("disk_mb", 32, "SETTING_OUT_OF_DOMAIN"),
        ("processors", 0, "SETTING_OUT_OF_DOMAIN"),
        ("processors", 65, "SETTING_OUT_OF_DOMAIN"),
        ("unknown_key", 1, "SETTING_UNKNOWN"),
    ],
)
def test_bounds_and_type_refusals(field: str, value: object, code: str) -> None:
    with pytest.raises(GenericFlowSettingError) as exc:
        admit_generic_flow_settings({field: value}, {field: "user"}, host_readings=HOST)
    assert exc.value.code == code and exc.value.field == field


def test_boundary_valid_edge_values() -> None:
    admitted = admit_generic_flow_settings(
        {
            "beta": 0.0,
            "outlet_pressure_pa": -500.0,
            "relax_p": 1.0,
            "relax_U": 1.0,
            "relax_T": 1.0,
            "relax_turb": 1.0,
            "nNonOrthogonalCorrectors": 0,
            "inlet_turbulence_intensity": 0.001,
            "residual_target": 1e-10,
            "processors": 64,
        },
        {key: "user" for key in (
            "beta", "outlet_pressure_pa", "relax_p", "relax_U", "relax_T", "relax_turb",
            "nNonOrthogonalCorrectors", "inlet_turbulence_intensity", "residual_target", "processors",
        )},
        host_readings=HOST,
    )
    assert admitted.values["beta"] == 0.0
    assert admitted.values["processors"] == 64


@pytest.mark.parametrize(
    ("patch", "sources"),
    [
        ({"solver_mode": "simpleFoam", "enclosure_wall_thermal_mode": "fixed_temperature"},
         {"solver_mode": "user", "enclosure_wall_thermal_mode": "user"}),
        ({"solver_mode": "simpleFoam", "solid_wall_thermal_mode": "fixed_heat_flux"},
         {"solver_mode": "user", "solid_wall_thermal_mode": "chat"}),
    ],
)
def test_thermal_isothermal_cross_validation_refuses_thermal_walls_on_simplefoam(
    patch: dict[str, object], sources: dict[str, str]
) -> None:
    with pytest.raises(GenericFlowSettingError) as exc:
        admit_generic_flow_settings(patch, sources)
    assert exc.value.code == "SETTING_INCONSISTENT"


@pytest.mark.parametrize("deferred_key", sorted(DEFERRED_SETTINGS))
def test_deferred_settings_keys_and_values_are_explicitly_refused(deferred_key: str) -> None:
    with pytest.raises(GenericFlowSettingError) as exc:
        admit_generic_flow_settings({deferred_key: True}, {deferred_key: "user"})
    assert exc.value.code == "SETTING_DEFERRED" and exc.value.field == deferred_key

    with pytest.raises(GenericFlowSettingError) as exc_src:
        admit_generic_flow_settings(None, {deferred_key: "chat"})
    assert exc_src.value.code == "SETTING_DEFERRED" and exc_src.value.field == deferred_key


@pytest.mark.parametrize(
    ("field", "value"),
    [("solver_mode", "pimpleFoam"), ("solver_mode", "buoyantSimpleFoam"),
     ("solver_mode", "chtMultiRegionSimpleFoam"), ("simulationType", "LES")],
)
def test_deferred_enum_values_are_explicitly_refused(field: str, value: str) -> None:
    with pytest.raises(GenericFlowSettingError) as exc:
        admit_generic_flow_settings({field: value}, {field: "chat"})
    assert exc.value.code == "SETTING_DEFERRED" and exc.value.field == field


def test_host_ceilings_refuse_above_ceiling_and_build_run_limits(tmp_path) -> None:
    small_host = HostReadings(8 * GIB, 2 * GIB, 10 * GIB, "2026-12-20T00:00:00+00:00", "test", "test")
    # Default memory_mb is 6144 MiB (> 4096 MiB ceiling on 8 GiB host).
    with pytest.raises(GenericFlowSettingError) as exc_mem:
        admit_generic_flow_settings(None, None, host_readings=small_host)
    assert exc_mem.value.code == "LIMIT_ABOVE_HOST_CEILING" and exc_mem.value.field == "memory_mb"

    # Disk ceiling is 2 GiB - 10% of 10 GiB = 1 GiB = 1024 MiB (< default 2048 MiB).
    with pytest.raises(GenericFlowSettingError) as exc_disk:
        admit_generic_flow_settings({"memory_mb": 1024}, {"memory_mb": "user"}, host_readings=small_host)
    assert exc_disk.value.code == "LIMIT_ABOVE_HOST_CEILING" and exc_disk.value.field == "disk_mb"

    admitted = admit_generic_flow_settings(
        {"memory_mb": 1024, "disk_mb": 512, "wall_seconds": 120.0},
        {"memory_mb": "user", "disk_mb": "user", "wall_seconds": "chat"},
        host_readings=small_host,
    )
    limits = generic_flow_run_limits(admitted, tmp_path, remaining_wall_seconds=90.0)
    assert limits.wall_seconds == 90.0
    assert limits.memory_bytes == 1024 * MIB
    assert limits.disk_bytes == 512 * MIB
    assert limits.disk_path == tmp_path
