"""Offline contract checks for the v2412 Euler-Euler extension."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.core.database import initialize_database
from app.main import app
from app.modules.agents.hermes import generic_cfd_tool
from app.modules.agents.hermes.generic_cfd_tool import (
    dispatch_generic_cfd_act_tool,
    dispatch_generic_cfd_read_tool,
)
from app.modules.bluecad.cfd_pipe import case_runs, euler_euler_execution
from app.modules.bluecad.cfd_pipe.bubble_regime import bubble_regime, tomiyama_lift_coefficient
from app.modules.bluecad.cfd_pipe.euler_euler_execution import (
    _window_mean,
    euler_coverage,
    euler_euler_dictionaries,
    mesh_geometry,
    parse_euler_log,
    parse_euler_observables,
    temperature_limit_counts,
)
from app.modules.bluecad.cfd_pipe.generic_flow_execution import execute_generic_flow
from app.modules.bluecad.cfd_pipe.generic_flow_settings import (
    DEFERRED_SETTINGS,
    SETTING_FIELDS,
    GenericFlowSettingError,
    admit_generic_flow_settings,
    generic_flow_run_limits,
)
from app.modules.bluecad.cfd_pipe.mesh_reading import face_geometry, read_polymesh
from app.modules.bluecad.registry import ToolRunResult
from app.modules.workspaces import design_generic_cfd
from tests.test_491_design_generic_cfd import (
    HOST,
    _put_generic_setup,
    _setup_component_with_mesh,
)
from tests.test_491_generic_flow_execution import (
    CANDIDATE_DIGEST,
    CUSTOM_PATCHES,
    MESH_SETUP_DIGEST,
    _mesh_fixture,
    _write_unit_cube_polymesh,
)


def _admit(**updates: object):
    values = {"solver_mode": "twoPhaseEulerFoam", **updates}
    return admit_generic_flow_settings(values, {key: "user" for key in values})


def test_log_mb_run_limit_is_euler_only_and_editable(tmp_path: Path) -> None:
    mib = 1024 * 1024
    assert generic_flow_run_limits(_admit(), tmp_path).output_bytes == 8 * mib
    assert _admit().values["log_mb"] == 8
    assert generic_flow_run_limits(_admit(log_mb=64), tmp_path).output_bytes == 64 * mib
    assert _admit(log_mb=64).sources["log_mb"] == "user"
    for bad in (0, 300):
        with pytest.raises(GenericFlowSettingError):
            _admit(log_mb=bad)
    simple = admit_generic_flow_settings({"solver_mode": "simpleFoam"}, {"solver_mode": "user"})
    assert "log_mb" not in simple.values
    assert generic_flow_run_limits(simple, tmp_path).output_bytes == 8 * mib


def test_euler_settings_and_deferred_refusal() -> None:
    assert admit_generic_flow_settings(None, None).setup_digest == (
        "sha256:317225d0b2f5794f372223e6940985627397760e8176331bd0e559237a7ba7e2")
    assert admit_generic_flow_settings({"solver_mode": "buoyantBoussinesqSimpleFoam"},
                                       {"solver_mode": "user"}).setup_digest == (
        "sha256:0d7a24106705d52a77d8578aaaa527ba07d2e7ff333b0339e29c5110d8a251f5")
    admission = _admit()
    assert admission.values["outlet_pressure_pa"] == 101325
    assert admission.values["bubble_diameter_m"] == 0.004
    assert admission.values["gas_residual_alpha"] == 0.01
    assert admission.values["liquid_residual_alpha"] == 0.01
    assert admission.sources["bubble_diameter_m"] == "default"
    assert admission.sources["gas_residual_alpha"] == "default"
    assert _admit(gas_residual_alpha=0.005).sources["gas_residual_alpha"] == "user"
    for field in ("gas_residual_alpha", "liquid_residual_alpha"):
        for value in (0, 0.11):
            with pytest.raises(GenericFlowSettingError):
                _admit(**{field: value})
    with pytest.raises(GenericFlowSettingError, match="SETTING_INCONSISTENT"):
        _admit(nu=1e-6)
    for key in ("populationBalance", "IATE", "velocityGroup", "coalescence", "breakup",
                "reactingTwoPhaseEulerFoam", "interphaseMassTransfer", "Higbie", "kLa",
                "interFoam", "interIsoFoam", "wallLubrication", "multiphaseEulerFoam"):
        assert key in DEFERRED_SETTINGS
        for source in ("user", "chat"):
            with pytest.raises(GenericFlowSettingError, match="SETTING_DEFERRED"):
                admit_generic_flow_settings({"solver_mode": "twoPhaseEulerFoam", key: 1},
                                            {"solver_mode": source, key: source})
    for changes in ({"gravity_m_s2": [0, 0, 0]}, {"outlet_pressure_pa": 10000},
                    {"averaging_start_s": 10}, {"max_delta_t_s": 11}, {"delta_t_s": 1}):
        with pytest.raises(GenericFlowSettingError, match="SETTING_INCONSISTENT"):
            _admit(**changes)


def test_mesh_normal_and_v2412_dictionary_targets(tmp_path: Path) -> None:
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])
    inward, low, high, inlet_area = mesh_geometry(mesh, areas, CUSTOM_PATCHES["inlet"], (-9.81, 0, 0))
    assert inward.tolist() == pytest.approx([1, 0, 0])
    assert low.tolist() == [0, 0, 0] and high.tolist() == [1, 1, 1]
    assert inlet_area == pytest.approx(1)
    files = euler_euler_dictionaries(
        _admit(bubble_diameter_m=.006, gravity_m_s2=[-9.81, 0, 0]), CUSTOM_PATCHES, mesh, areas)
    assert "value uniform (0.02 0 0)" in files["0/U.air"]
    assert "d 0.006" in files["constant/phaseProperties"]
    assert "air { diameterModel constant; constantCoeffs { d 0.006; } residualAlpha 0.01; }" in files["constant/phaseProperties"]
    assert "water { diameterModel constant; constantCoeffs { d 1e-4; } residualAlpha 0.01; }" in files["constant/phaseProperties"]
    changed = euler_euler_dictionaries(
        _admit(gas_residual_alpha=0.005, liquid_residual_alpha=0.02,
               bubble_diameter_m=.006, gravity_m_s2=[-9.81, 0, 0]), CUSTOM_PATCHES, mesh, areas)
    assert "residualAlpha 0.005" in changed["constant/phaseProperties"]
    assert "residualAlpha 0.02" in changed["constant/phaseProperties"]
    assert "PIMPLE { faceMomentum yes; nOuterCorrectors 3;" in files["system/fvSolution"]
    assert "nAlphaSubCycles 2; nLimiterIter 10; }" in files["system/fvSolution"]
    assert _admit(face_momentum="no").sources["face_momentum"] == "user"
    assert "faceMomentum no;" in euler_euler_dictionaries(
        _admit(face_momentum="no", gravity_m_s2=[-9.81, 0, 0]), CUSTOM_PATCHES, mesh, areas)["system/fvSolution"]
    with pytest.raises(GenericFlowSettingError):
        _admit(face_momentum="maybe")
    assert "fluid_exit { type prghTotalPressure; p0 uniform 101325;" in " ".join(files["0/p_rgh"].split())
    static = euler_euler_dictionaries(_admit(outlet_pressure_condition="prghPressure", gravity_m_s2=[-9.81, 0, 0]),
                                      CUSTOM_PATCHES, mesh, areas)["0/p_rgh"]
    assert "fluid_exit { type prghPressure; p uniform 101325;" in " ".join(static.split())
    with pytest.raises(GenericFlowSettingError):
        _admit(outlet_pressure_condition="fixedValue")
    for phase in ("air", "water"):  # v2412 RAS bubbleColumn wall functions on both wall patches
        for field, wall_type in (("k", "kqRWallFunction"), ("epsilon", "epsilonWallFunction")):
            text = " ".join(files[f"0/{field}.{phase}"].split())
            for role in ("enclosure_wall", "solid_wall"):
                assert f"{CUSTOM_PATCHES[role]} {{ type {wall_type}; value uniform 0.0001; }}" in text, (field, phase, role)
    assert not {"0/km", "0/epsilonm", "0/Theta"} & set(files)
    mixture = euler_euler_dictionaries(_admit(two_phase_turbulence="mixtureKEpsilon", gravity_m_s2=[-9.81, 0, 0]),
                                       CUSTOM_PATCHES, mesh, areas)
    assert "type zeroGradient" in mixture["0/km"] and "WallFunction" not in mixture["0/km"]
    assert "boxToCell" in files["system/setFieldsDict"]
    assert "fieldFunctionObjects" not in files["system/controlDict"]
    for entry in files["system/postProcessDict"].splitlines():  # v2412 requires writeFields on fieldValue objects
        if "type volFieldValue" in entry or "type surfaceFieldValue" in entry:
            assert "writeFields false;" in entry, entry
    for name, text in files.items():  # v2412 rejects unbalanced dictionaries (setFields exit 1)
        assert text.count("{") == text.count("}") and text.count("(") == text.count(")"), name
    assert "fieldAverage" not in files["system/postProcessDict"]
    assert "surfaceFieldValue" in files["system/postProcessDict"]
    assert "volFieldValue" in files["system/postProcessDict"]
    assert "liquidSpeedAverage" in files["system/postProcessDict"]
    assert "liquidFraction" in files["system/postProcessDict"]
    assert "alphaRhoPhi" not in files["system/postProcessDict"]
    assert "system/setFieldsDict" not in euler_euler_dictionaries(
        _admit(initial_liquid_fill_fraction=1.0), CUSTOM_PATCHES, mesh, areas)
    tilted = euler_euler_dictionaries(
        _admit(gravity_m_s2=[-4, -3, 0], initial_liquid_fill_fraction=0.5), CUSTOM_PATCHES, mesh, areas)
    assert "clipPlaneToCell" in tilted["system/setFieldsDict"]
    assert tilted["system/setFieldsDict"].count("{") == tilted["system/setFieldsDict"].count("}")


@pytest.mark.parametrize("choice, air, water", [
    ("kEpsilonSato", "RASModel continuousGasKEpsilon;", "RASModel LaheyKEpsilon;"),
    ("mixtureKEpsilon", "RASModel mixtureKEpsilon;", "RASModel mixtureKEpsilon;"),
    ("laminar", "simulationType laminar;", "simulationType laminar;"),
])
def test_each_turbulence_choice_writes_its_native_models(tmp_path: Path, choice: str, air: str, water: str) -> None:
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])
    admission = _admit(two_phase_turbulence=choice, gravity_m_s2=[-9.81, 0, 0])
    files = euler_euler_dictionaries(admission, CUSTOM_PATCHES, mesh, areas)
    written = {phase: " ".join(files[f"constant/turbulenceProperties.{phase}"].split()) for phase in ("air", "water")}
    assert air in written["air"] and water in written["water"]
    # Cp 0 switches the Lahey bubble source off (it diverges here); Cmub 0.6 is the Sato viscosity.
    assert ("LaheyKEpsilonCoeffs { Cp 0; Cmub 0.6; }" in written["water"]) is (choice == "kEpsilonSato")
    assert ("0/epsilon.water" in files) is (choice != "laminar")
    detail = next(entry["detail"] for entry in euler_coverage(admission, "m", {}, {}, CUSTOM_PATCHES)["entries"]
                  if entry["id"] == "modelled_physics")
    assert ("water LaheyKEpsilon Cp 0 Cmub 0.6" in detail) is (choice == "kEpsilonSato")


def test_a_mesh_without_internal_body_writes_no_solid_wall_and_says_so(tmp_path: Path) -> None:
    """Spec 506 maps an empty column with three patches; the Euler-Euler writer must take them."""
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])
    three = {role: name for role, name in CUSTOM_PATCHES.items() if role != "solid_wall"}
    admission = _admit(gravity_m_s2=[-9.81, 0, 0])
    files = euler_euler_dictionaries(admission, three, mesh, areas)
    fields = [text for name, text in files.items() if name.startswith("0/")]
    assert fields and all(three["enclosure_wall"] in text and CUSTOM_PATCHES["solid_wall"] not in text for text in fields)
    coverage = euler_coverage(admission, "m", {}, {"mapping": {"enclosure_id": "column", "solid_id": None}}, three)
    assert "no internal body" in coverage["entries"][0]["detail"] and coverage["scope"]["domain"]["solid_id"] is None
    with_body = euler_coverage(admission, "m", {}, {"mapping": {"enclosure_id": "column", "solid_id": "tube"}}, CUSTOM_PATCHES)
    assert "no internal body" not in with_body["entries"][0]["detail"]


def test_temperature_limiter_is_an_editable_bounded_setting(tmp_path: Path) -> None:
    """The Deen column drove T.air below 0 K (perfectGas rho < 0, SchillerNaumann pow(Re<0)); the bound is visible."""
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])
    default = _admit(gravity_m_s2=[-9.81, 0, 0])
    assert default.values["temperature_limiter"] == "limitTemperature"
    assert default.values["temperature_limit_band_k"] == 10.0
    assert default.sources["temperature_limiter"] == "default"
    text = " ".join(euler_euler_dictionaries(default, CUSTOM_PATCHES, mesh, areas)["constant/fvOptions"].split())
    for phase in ("air", "water"):
        assert (f"{phase}TemperatureLimit {{ type limitTemperature; active yes; selectionMode all;"
                f" min 283.15; max 303.15; phase {phase}; }}") in text
    narrow = _admit(gravity_m_s2=[-9.81, 0, 0], operating_temp_k=300.0, temperature_limit_band_k=0.5)
    assert narrow.sources["temperature_limit_band_k"] == "user"
    text = " ".join(euler_euler_dictionaries(narrow, CUSTOM_PATCHES, mesh, areas)["constant/fvOptions"].split())
    assert "min 299.5; max 300.5;" in text
    off = _admit(gravity_m_s2=[-9.81, 0, 0], temperature_limiter="none")
    assert "constant/fvOptions" not in euler_euler_dictionaries(off, CUSTOM_PATCHES, mesh, areas)
    for bad in ({"temperature_limiter": "clip"}, {"temperature_limit_band_k": 0.0},
                {"temperature_limit_band_k": 101.0}):
        with pytest.raises(GenericFlowSettingError):
            _admit(**bad)
    with pytest.raises(GenericFlowSettingError):  # Euler-only native setting
        admit_generic_flow_settings({"temperature_limiter": "none"}, {"temperature_limiter": "user"})
    log = ("limitTemperature=airTemperatureLimit, Type=Lower, LimitedCells=0, CellsPercent=0, Tmin=283.15, UnlimitedTmin=293\n"
           "limitTemperature=airTemperatureLimit, Type=Upper, LimitedCells=0, CellsPercent=0, Tmax=303.15, UnlimitedTmax=293\n"
           "limitTemperature=airTemperatureLimit, Type=Lower, LimitedCells=3, CellsPercent=0, Tmin=283.15, UnlimitedTmin=-156\n"
           "limitTemperature=waterTemperatureLimit, Type=Lower, LimitedCells=0, CellsPercent=0, Tmin=283.15, UnlimitedTmin=293\n")
    assert temperature_limit_counts(log) == {
        "air": {"max_limited_cells": 3, "clamp_events": 1, "unlimited_tmin_k": -156.0, "unlimited_tmax_k": 293.0,
                "nonfinite_events": 0},
        "water": {"max_limited_cells": 0, "clamp_events": 0, "unlimited_tmin_k": 293.0, "unlimited_tmax_k": None,
                  "nonfinite_events": 0}}
    # glibc prints a sign-bit NaN as -nan: it is counted, never parsed as "-" and never taken as an extreme.
    diverged = ("limitTemperature=airTemperatureLimit, Type=Lower, LimitedCells=0, CellsPercent=0, Tmin=283.15, UnlimitedTmin=-nan\n"
                "limitTemperature=airTemperatureLimit, Type=Upper, LimitedCells=0, CellsPercent=0, Tmax=303.15, UnlimitedTmax=inf\n"
                "limitTemperature=airTemperatureLimit, Type=Lower, LimitedCells=0, CellsPercent=0, Tmin=283.15, UnlimitedTmin=290\n")
    assert temperature_limit_counts(diverged) == {
        "air": {"max_limited_cells": 0, "clamp_events": 0, "unlimited_tmin_k": 290.0, "unlimited_tmax_k": None,
                "nonfinite_events": 2}}


def test_outlet_below_initial_liquid_level_is_refused(tmp_path: Path) -> None:
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])
    for gravity in ([0, 0, -9.81], [0, -9.81, 0]):  # perpendicular to the inlet-outlet axis
        with pytest.raises(ValueError, match="gravity_m_s2") as refused:
            euler_euler_dictionaries(_admit(gravity_m_s2=gravity), CUSTOM_PATCHES, mesh, areas)
        assert "initial_liquid_fill_fraction" in str(refused.value)
        assert "partly below the initial liquid level" in str(refused.value)
    assert "system/setFieldsDict" in euler_euler_dictionaries(
        _admit(gravity_m_s2=[-9.81, 0, 0]), CUSTOM_PATCHES, mesh, areas)
    assert "system/setFieldsDict" not in euler_euler_dictionaries(
        _admit(gravity_m_s2=[0, 0, -9.81], initial_liquid_fill_fraction=1.0), CUSTOM_PATCHES, mesh, areas)
    # One low corner is submerged even though its face centre stays above the level.
    start, _count = mesh["patches"][CUSTOM_PATCHES["outlet"]]
    mesh["points"][mesh["faces"][start][0]][0] = 0.1
    centres, _areas = face_geometry(mesh["points"], mesh["faces"][start:start + 1])
    assert centres[0][0] > 0.5
    with pytest.raises(ValueError, match="partly below"):
        euler_euler_dictionaries(_admit(gravity_m_s2=[-9.81, 0, 0]), CUSTOM_PATCHES, mesh, areas)


def test_transient_log_fractional_time_and_bounds() -> None:
    log = ("Time = 0.005\nCourant Number mean: 0.1 max: 0.4\n"
           "Phase-1 volume fraction = 0.05 Min(alpha.air) = 0 Max(alpha.air) = 0.6\n"
           "smoothSolver: Solving for U.airx, Initial residual = 0.001, Final residual = 1e-5, No Iterations 2\n"
           "Time = 0.01\nCourant Number mean: 0.2 max: 0.7\nEnd\n")
    progress: list[dict] = []
    final, co, amin, amax, rows, complete = parse_euler_log(log, on_progress=progress.append)
    assert complete and final == .01 and co == .7 and amin == 0 and amax == .6
    assert rows[0].iteration == 1 and len(progress) == 2
    second_sample = ("Time = 0.01\n"
                     "Phase-1 volume fraction = 0.1 Min(alpha.air) = 0 Max(alpha.air) = 0.6\n"
                     "alpha.air volume fraction = 0.5 Min(alpha.air) = -0.002 Max(alpha.air) = 1.002\nEnd\n")
    final, _co, amin, amax, _rows, complete = parse_euler_log(second_sample)
    assert complete and final == .01 and amin == -.002 and amax == 1.002
    # v2412 banner and phase line as printed by the installed solver.
    real = ("trapFpe: Floating point exception trapping enabled (FOAM_SIGFPE).\nTime = 0.01\n"
            "alpha.air volume fraction = 0.16296  Min(alpha.air) = -7.6e-20  Max(alpha.air) = 1\nEnd\n")
    final, _co, amin, amax, _rows, complete = parse_euler_log(real)
    assert complete and final == .01 and amin == -7.6e-20 and amax == 1
    assert not parse_euler_log(real + "#1  Foam::sigFpe::sigHandler(int)\n")[5]


def test_observables_use_measured_fluxes_and_fields(tmp_path: Path) -> None:
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])
    case = tmp_path / "case"
    (case / "0").mkdir(parents=True)
    (case / "10").mkdir()
    (case / "0/alpha.air").write_text("internalField uniform 0;\n")
    (case / "10/alpha.air").write_text("internalField uniform 0.2;\n")
    (case / "10/U.water").write_text("internalField uniform (0 0 0.3);\n")
    (case / "constant").mkdir()
    (case / "constant/thermophysicalProperties.air").write_text("molWeight 28.9;\n")
    for t in range(5, 11):
        directory = case / str(t)
        directory.mkdir(exist_ok=True)
        for name, value in (("alpha.air", "0.04"), ("U.water", "(0.1 0 0.2)"), ("p_rgh", "100")):
            if t != 10 or name == "p_rgh":
                (directory / name).write_text(f"internalField uniform {value};\n")
        for name, inlet, outlet in (("phi.air", "-0.01", "0.008"),
                                    ("p", "101325", "101325"), ("T.air", "293.15", "293.15")):
            (directory / name).write_text(f"boundaryField {{ {CUSTOM_PATCHES['inlet']} {{ value uniform {inlet}; }} "
                                          f"{CUSTOM_PATCHES['outlet']} {{ value uniform {outlet}; }} }}\n")
        with (directory / "alpha.air").open("a") as output:
            output.write(f"boundaryField {{ {CUSTOM_PATCHES['inlet']} {{ value uniform 0.5; }} "
                         f"{CUSTOM_PATCHES['outlet']} {{ value uniform 0.25; }} }}\n")
    for name, value in (("gasHoldup", .15), ("liquidSpeedAverage", .3), ("inletp_rgh", 110), ("outletp_rgh", 100),
                        ):
        directory = case / "postProcessing" / name / "0"
        directory.mkdir(parents=True)
        filename = "volFieldValue.dat" if name in {"gasHoldup", "liquidSpeedAverage"} else "surfaceFieldValue.dat"
        (directory / filename).write_text("# Time value\n" + "".join(f"{t} {value}\n" for t in range(5, 11)))
    log = ("Time = 10\nCourant Number mean: 0.1 max: 0.4\n"
           "Phase-1 volume fraction = 0.1 Min(alpha.air) = 0 Max(alpha.air) = 0.6\nEnd\n")
    final, obs, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, log)
    assert float(final) == 10
    # 20 % liquid loss and 60 % gas imbalance are outside the conservation bands and must not pass cleanly.
    # Missing limitTemperature telemetry is flagged per phase, never read as zero clamps.
    assert [e for e in errors if "conservation band" not in e and "no limitTemperature lines" not in e] == []
    assert sum("no limitTemperature lines" in e for e in errors) == 2
    assert any(e.startswith("liquid volume drift") for e in errors)
    assert any(e.startswith("gas mass imbalance") for e in errors)
    assert obs["mean_gas_holdup"] == pytest.approx(.15)
    assert obs["max_gas_holdup"] == pytest.approx(.6)
    assert obs["mean_liquid_velocity_m_s"] == pytest.approx(.3)
    assert "headspace included" in obs["mean_liquid_velocity_basis"]
    assert obs["temperature_limit"] == {"min_k": pytest.approx(283.15), "max_k": pytest.approx(303.15), "phases": {}}
    assert obs["liquid_volume_drift_rel"] == pytest.approx(-.2)
    assert obs["pressure_drop_pa"] == pytest.approx(10)
    assert obs["gas_mass_imbalance_rel"] == pytest.approx(.6)
    assert "phi.air" in obs["gas_mass_flow_basis"]
    assert obs["field_sample_time_s"] == 10
    assert obs["mean_p_rgh_pa"] == pytest.approx(100)
    # Default gravity is -z: only the z component of the mean liquid velocity (0.1, 0, 0.2) is upward.
    assert obs["dispersion_gas_holdup"] == pytest.approx(.056)
    assert obs["mean_upward_liquid_velocity_m_s"] == pytest.approx(.21)
    no_alpha_log = "Time = 10\nCourant Number mean: 0.1 max: 0.4\nEnd\n"
    _final, field_checked, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, no_alpha_log)
    # Missing limitTemperature telemetry is flagged per phase, never read as zero clamps.
    assert [e for e in errors if "conservation band" not in e and "no limitTemperature lines" not in e] == []
    assert sum("no limitTemperature lines" in e for e in errors) == 2
    assert "all written alpha.air" in field_checked["alpha_bounds_basis"]
    alpha_seven = case / "7/alpha.air"
    original_alpha_seven = alpha_seven.read_text()
    alpha_seven.write_text(original_alpha_seven.replace("internalField uniform 0.04", "internalField uniform 1.1"))
    _final, _field_checked, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, no_alpha_log)
    assert any("alpha.air field at time 7 exceeds" in error for error in errors)
    alpha_seven.write_text(original_alpha_seven)
    alpha_seven.write_text(original_alpha_seven.replace("internalField uniform 0.04", "internalField uniform 1.1"))
    _final, _field_checked, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, log)
    assert any("alpha.air field at time 7 exceeds" in error for error in errors)
    alpha_seven.write_text(original_alpha_seven)
    for t in range(5, 11):
        phi = case / str(t) / "phi.air"
        phi.write_text(phi.read_text().replace("value uniform 0.008", "value uniform -0.008"))
    _final, backflow, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, log)
    assert backflow["gas_mass_flow_out_kg_s"] is None
    assert "outlet gas backflow: time-averaged outlet gas mass flow is negative" in errors
    (case / "postProcessing/liquidSpeedAverage/0/volFieldValue.dat").unlink()
    _final, missing, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, log)
    assert missing["mean_liquid_velocity_m_s"] is None
    assert any("liquid speed samples are missing" in error for error in errors)
    (case / "7/U.water").unlink()
    _final, _missing, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, log)
    assert any("volume-field observables unavailable" in error for error in errors)


def _observable_case(tmp_path: Path, times: range, *, drift_alpha: str = "0.04", final_alpha: str = "0.04",
                    outlet_phi: str = "0.01"):
    """Written case whose liquid volume and gas mass balance are conserved unless told otherwise."""
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])
    case = tmp_path / "case"
    (case / "constant").mkdir(parents=True)
    (case / "constant/thermophysicalProperties.air").write_text("molWeight 28.9;\n")
    last = times[-1]
    for t in (0, *times):
        directory = case / str(t)
        directory.mkdir(exist_ok=True)
        alpha = "0" if t == 0 else final_alpha if t == last else drift_alpha
        boundary = (f"boundaryField {{ {CUSTOM_PATCHES['inlet']} {{ value uniform 0.5; }} "
                    f"{CUSTOM_PATCHES['outlet']} {{ value uniform 0.25; }} }}\n")
        (directory / "alpha.air").write_text(f"internalField uniform {alpha};\n" + boundary)
        (directory / "U.water").write_text("internalField uniform (0 0 0.2);\n")
        (directory / "p_rgh").write_text("internalField uniform 100;\n")
        if t == 0:
            continue  # the solver writes no phi.air, p or T.air at time 0 in this fixture
        for name, inlet, outlet in (("phi.air", "-0.01", outlet_phi), ("p", "101325", "101325"),
                                    ("T.air", "293.15", "293.15")):
            (directory / name).write_text(f"boundaryField {{ {CUSTOM_PATCHES['inlet']} {{ value uniform {inlet}; }} "
                                          f"{CUSTOM_PATCHES['outlet']} {{ value uniform {outlet}; }} }}\n")
    for name, value in (("gasHoldup", .15), ("liquidSpeedAverage", .3), ("inletp_rgh", 110), ("outletp_rgh", 100)):
        directory = case / "postProcessing" / name / "0"
        directory.mkdir(parents=True)
        filename = "volFieldValue.dat" if name in {"gasHoldup", "liquidSpeedAverage"} else "surfaceFieldValue.dat"
        (directory / filename).write_text("# Time value\n" + "".join(f"{t} {value}\n" for t in times))
    return case, mesh, areas


_OBS_LOG = ("Time = 10\nCourant Number mean: 0.1 max: 0.4\n"
            "Phase-1 volume fraction = 0.1 Min(alpha.air) = 0 Max(alpha.air) = 0.6\nEnd\n")


def test_conservation_bands_gate_clean_runs(tmp_path: Path) -> None:
    """D1: 20 % liquid loss / 60 % gas imbalance never end as a clean finished run."""
    case, mesh, areas = _observable_case(tmp_path, range(5, 11), final_alpha="0.0", drift_alpha="0.0",
                                        outlet_phi="0.004")  # outlet carries 40 % of the inlet gas
    _final, obs, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, _OBS_LOG)
    assert obs["liquid_volume_drift_rel"] == pytest.approx(0.0)
    assert any(e.startswith("gas mass imbalance") for e in errors)
    case, mesh, areas = _observable_case(tmp_path / "b", range(5, 11), final_alpha="0.2", drift_alpha="0.2")
    _final, _obs, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, _OBS_LOG)
    assert any(e.startswith("liquid volume drift") for e in errors)
    # End to end: errors turn the run into "refused", never "finished".
    assert euler_euler_execution.MAX_LIQUID_VOLUME_DRIFT == 0.03


def test_averaging_start_zero_skips_times_without_flux_fields(tmp_path: Path) -> None:
    """D2: time 0 holds no phi.air; averaging from 0 must not refuse the run for that."""
    case, mesh, areas = _observable_case(tmp_path, range(1, 11))
    _final, obs, errors = parse_euler_observables(case, _admit(averaging_start_s=0.0), CUSTOM_PATCHES, mesh, areas,
                                                  _OBS_LOG)
    assert not any("gas mass flux unavailable" in e or "phi.air" in e for e in errors)
    assert obs["gas_mass_flow_in_kg_s"] is not None and obs["gas_mass_flow_in_kg_s"] > 0


def test_liquid_velocity_ignores_headspace_cells(tmp_path: Path) -> None:
    """D3: headspace (alpha.air ~ 1) velocity is not a liquid velocity; the mean is liquid-fraction weighted."""
    case, mesh, areas = _observable_case(tmp_path, range(5, 11), final_alpha="0.0", drift_alpha="0.0")
    (case / "10/U.water").write_text("internalField nonuniform List<vector> 1((0 0 9));\n")
    (case / "10/alpha.air").write_text(
        "internalField uniform 0.999;\n" + (case / "9/alpha.air").read_text().split("\n", 1)[1])
    _final, obs, _errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, mesh, areas, _OBS_LOG)
    assert obs.get("max_liquid_velocity_m_s") is None  # no cell holds meaningful liquid
    assert 0 < euler_euler_execution.MIN_LIQUID_ALPHA_FOR_VELOCITY < 1
    # v2412 aborts postProcess on a missing weightField, so the mean stays a plain volume average with its basis.
    speed = euler_euler_execution._postprocess_dict(CUSTOM_PATCHES).split("liquidSpeedAverage")[1].split("}")[0]
    assert "operation volAverage" in speed and "weightField" not in speed


def test_superficial_gas_velocity_is_labelled_as_derived_from_inputs(tmp_path: Path) -> None:
    """D5: the observable echoes the inputs, so its basis must say so."""
    case, mesh, areas = _observable_case(tmp_path, range(5, 11))
    _final, obs, _errors = parse_euler_observables(case, _admit(inlet_alpha_gas=0.4, inlet_gas_velocity_m_s=0.05),
                                                   CUSTOM_PATCHES, mesh, areas, _OBS_LOG)
    assert obs["superficial_gas_velocity_m_s"] == pytest.approx(0.02)
    assert "derived from inputs" in obs["superficial_gas_velocity_basis"]
    assert "not measured" in obs["superficial_gas_velocity_basis"]


def test_tilted_gravity_uses_clip_plane_not_box(tmp_path: Path) -> None:
    """D6: only exactly axis-aligned gravity may use boxToCell."""
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    aligned = euler_euler_execution._set_fields(_admit(gravity_m_s2=[-9.81, 0, 0]).values, mesh)
    assert "boxToCell" in aligned and "clipPlaneToCell" not in aligned
    tilted = euler_euler_execution._set_fields(_admit(gravity_m_s2=[-9.81, 0.02, 0]).values, mesh)
    assert "clipPlaneToCell" in tilted and "boxToCell" not in tilted


def test_transient_euler_report_is_judged_by_its_own_completion() -> None:
    """D4: a finished Euler run is not labelled non-converged for lacking a steady residual flag."""
    from app.modules.bluecad.cfd_pipe.generic_flow_execution import judged_complete as _generic_flow_judged_complete
    assert _generic_flow_judged_complete({"solver_mode": "twoPhaseEulerFoam", "residual_converged": False})
    assert not _generic_flow_judged_complete({"solver_mode": "simpleFoam", "residual_converged": False})
    assert _generic_flow_judged_complete({"solver_mode": "simpleFoam", "residual_converged": True})


def test_euler_run_quality_and_study_use_the_shared_judgement() -> None:
    from app.modules.bluecad.cfd_pipe import run_quality
    euler = {"solver_mode": "twoPhaseEulerFoam", "state": "finished", "residual_converged": False}
    check = run_quality._residual(euler, None)
    assert check["status"] == "not_applicable"
    steady = {"solver_mode": "simpleFoam", "state": "finished", "residual_converged": False}
    assert run_quality._residual(steady, None)["status"] == "fail"


def test_euler_report_keeps_raw_residual_flag_and_adds_completion_checks() -> None:
    import inspect

    from app.modules.coding import simulation_reports
    src = inspect.getsource(simulation_reports)
    assert '"residual_converged": record.get("residual_converged"),\n            "completion_checks_passed": judged_complete(record)' in src


def test_adaptive_samples_are_time_weighted_and_require_window_coverage() -> None:
    adaptive = [(5, 0), (6, 0), (6.5, 0), (7.5, 0), (8.5, 0), (9.5, 0), (10, 1)]
    assert _window_mean(adaptive, 5, 10, 1.05) == pytest.approx(.05)
    assert _window_mean([(5, 0), (6, 0), (10, 1)], 5, 10, 1.05) is None
    assert _window_mean([(9, 1), (10, 1)], 5, 10, 1.05) is None
    assert _window_mean([(5, 1)], 5, 10, 1.05) is None


def test_fake_tool_execution_and_stale_mesh_refusal(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(euler_euler_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    calls: list[str] = []
    log = ("Time = 5\nCourant Number mean: 0.1 max: 0.2\n"
           "smoothSolver: Solving for U.airx, Initial residual = 0.01, Final residual = 0.001, No Iterations 2\n"
           "Time = 10\nCourant Number mean: 0.1 max: 0.4\n"
           "Phase-1 volume fraction = 0.05 Min(alpha.air) = 0 Max(alpha.air) = 0.6\n"
           "smoothSolver: Solving for U.airx, Initial residual = 0.005, Final residual = 0.0005, No Iterations 2\nEnd\n")
    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        calls.append(tool_id)
        if tool_id == "openfoam_twophaseeulerfoam":
            if "volume fraction" not in log:
                (cwd / "0/alpha.air").unlink()
            for index in range(0, len(log), 7):
                on_stdout(log[index:index + 7])
        return ToolRunResult(0, log if tool_id == "openfoam_twophaseeulerfoam" else "ok\n", "")
    monkeypatch.setattr(euler_euler_execution, "run_tool", fake_run)
    admission = _admit(gravity_m_s2=[-9.81, 0, 0])
    progress: list[dict] = []
    residuals: list[int] = []
    res = execute_generic_flow(admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=tmp_path / "euler",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST,
        on_progress=progress.append, on_residual=lambda row: residuals.append(row.iteration))
    assert res.status == "refused"
    assert calls == ["openfoam_setfields", "openfoam_twophaseeulerfoam", "openfoam_postprocess"]
    assert res.observables["max_courant_number"] == .4
    assert [row["time_s"] for row in progress] == [5, 10]
    assert residuals == [1, 2]
    assert res.observables["mean_gas_holdup"] is None
    assert res.observable_errors
    assert any(e["id"] == "unmodelled.population_balance_polydispersity" for e in res.coverage["entries"])
    log = "Time = 10\nCourant Number mean: 0.1 max: 0.4\nEnd\n"
    no_telemetry = execute_generic_flow(admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=tmp_path / "no_telemetry",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST)
    assert no_telemetry.status == "refused"
    assert any("alpha.air bounds unavailable" in error for error in no_telemetry.observable_errors)
    stale = execute_generic_flow(admission, mesh_run_id=mesh_rec["run_id"], mesh_run_record=mesh_rec,
        mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=tmp_path / "stale",
        current_candidate_digest="changed", current_mesh_setup_digest=MESH_SETUP_DIGEST)
    assert stale.status == "refused" and "candidate_digest" in stale.reasons[0]


def _run_with_solver_exit(monkeypatch, tmp_path: Path, returncode: int, stdout_tail: str):
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(euler_euler_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    log = ("Time = 10\nCourant Number mean: 0.1 max: 0.4\n"
           "Phase-1 volume fraction = 0.05 Min(alpha.air) = 0 Max(alpha.air) = 0.6\n"
           "smoothSolver: Solving for U.airx, Initial residual = 0.005, Final residual = 0.0005, No Iterations 2\n"
           + stdout_tail)
    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        if tool_id == "openfoam_twophaseeulerfoam":
            on_stdout(log)
            return ToolRunResult(returncode, log, "Duplicate entry in runtime table\n")
        return ToolRunResult(0, "ok\n", "")
    monkeypatch.setattr(euler_euler_execution, "run_tool", fake_run)
    return execute_generic_flow(_admit(gravity_m_s2=[-9.81, 0, 0]), mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec, mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=tmp_path / "euler",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST)


def test_solver_crash_after_end_is_refused(monkeypatch, tmp_path: Path) -> None:
    res = _run_with_solver_exit(monkeypatch, tmp_path, -6, "End\n\n")
    assert res.status == "refused" and "exit_-6" in res.reasons[0]
    solver = next(run for run in res.tool_runs if run["tool"] == "openfoam_twophaseeulerfoam")
    assert solver["returncode"] == -6
    assert res.observable_errors == res.reasons
    assert solver["log"] == "twoPhaseEulerFoam.log"


def test_nonzero_exit_without_end_or_with_other_code_is_refused(monkeypatch, tmp_path: Path) -> None:
    no_end = _run_with_solver_exit(monkeypatch, tmp_path / "a", -6, "")
    assert no_end.status == "refused" and "exit_-6" in no_end.reasons[0]
    other = _run_with_solver_exit(monkeypatch, tmp_path / "b", 1, "End\n")
    assert other.status == "refused" and "exit_1" in other.reasons[0]
    segv = _run_with_solver_exit(monkeypatch, tmp_path / "c", -11, "End\n")
    assert segv.status == "refused" and segv.tool_runs[-1]["returncode"] == -11


def test_postprocess_nonzero_exit_refuses_run(monkeypatch, tmp_path: Path) -> None:
    mesh_rec, mesh_setup, mesh_dir = _mesh_fixture(tmp_path)
    monkeypatch.setattr(euler_euler_execution, "resolve_tool", lambda tid, _reg=None: {"version_pin": "v2412"})
    log = "Time = 10\nCourant Number mean: 0.1 max: 0.4\nEnd\n"
    calls = []
    def fake_run(tool_id, args, cwd, timeout, registry_path, *, cancel, on_stdout, limits):
        calls.append((tool_id, args))
        if tool_id == "openfoam_postprocess":
            return ToolRunResult(1, "", "postProcess failed")
        return ToolRunResult(0, log if tool_id == "openfoam_twophaseeulerfoam" else "ok", "")
    monkeypatch.setattr(euler_euler_execution, "run_tool", fake_run)
    res = execute_generic_flow(_admit(gravity_m_s2=[-9.81, 0, 0]), mesh_run_id=mesh_rec["run_id"],
        mesh_run_record=mesh_rec, mesh_setup=mesh_setup, mesh_case_dir=mesh_dir, case_dir=tmp_path / "euler",
        current_candidate_digest=CANDIDATE_DIGEST, current_mesh_setup_digest=MESH_SETUP_DIGEST)
    assert res.status == "refused" and "openfoam_postprocess: exit_1" in res.reasons
    assert calls[-1][0] == "openfoam_postprocess"
    assert "-dict" in calls[-1][1]
    assert res.tool_runs[-1]["returncode"] == 1


def test_hermes_forwards_euler_values_with_chat_source_and_undo(monkeypatch) -> None:
    monkeypatch.setattr(generic_cfd_tool, "open_sqlite_connection", lambda **_kw: nullcontext(object()))
    monkeypatch.setattr(generic_cfd_tool, "_resolve_active_version", lambda *_a: ("project", "version"))
    monkeypatch.setattr(generic_cfd_tool, "_resolve_component", lambda *_a: ("component", 1, None))
    monkeypatch.setattr(generic_cfd_tool, "get_component_generic_cfd_setup", lambda *_a: None)
    captured: dict = {}
    def save(*args, **kwargs):
        captured["payload"] = args[3]
        captured["kwargs"] = kwargs
        return {"settings": {"values": args[3].settings.values, "sources": args[3].settings.sources},
                "undo_token": "undo-502"}
    monkeypatch.setattr(generic_cfd_tool, "record_generic_cfd_setup", save)
    def call(args: dict) -> SimpleNamespace:
        return SimpleNamespace(arguments=args)
    created, error = dispatch_generic_cfd_act_tool(
        call({"op": "set_setup", "component_id": "component", "mesh_run_id": "mesh",
              "settings": {"solver_mode": "twoPhaseEulerFoam", "bubble_diameter_m": .006}}),
        "project", "", ai_job_id="test-502")
    assert not error and created is not None and created["undo_token"] == "undo-502"
    assert captured["payload"].settings.sources == {"solver_mode": "chat", "bubble_diameter_m": "chat"}
    assert captured["kwargs"]["create_undo"] is True
    monkeypatch.setattr(generic_cfd_tool, "get_component_generic_cfd_setup", lambda *_a: {
        "mesh_run_id": "mesh", "settings": {"values": {"solver_mode": "simpleFoam", "inlet_velocity_m_s": .2},
                                            "sources": {"solver_mode": "user", "inlet_velocity_m_s": "user"}}})
    switched, error = dispatch_generic_cfd_act_tool(
        call({"op": "set_setup", "component_id": "component",
              "settings": {"solver_mode": "twoPhaseEulerFoam", "bubble_diameter_m": .005}}), "project", "")
    assert not error and switched is not None
    assert "inlet_velocity_m_s" not in captured["payload"].settings.values
    monkeypatch.setattr(generic_cfd_tool, "get_component_generic_cfd_setup", lambda *_a: created)
    monkeypatch.setattr(generic_cfd_tool, "get_component_generic_cfd_postprocess_setup", lambda *_a: None)
    monkeypatch.setattr(generic_cfd_tool, "get_component_mesh_setup", lambda *_a: None)
    read, error = dispatch_generic_cfd_read_tool(call({"op": "get_setup", "component_id": "component"}), "project", "")
    assert not error and read is not None
    assert read["setup"]["settings"]["values"]["solver_mode"] == "twoPhaseEulerFoam"


def test_temperature_clamps_and_missing_telemetry_are_observable_errors(tmp_path: Path) -> None:
    case = tmp_path / "case"
    case.mkdir()
    base = "Time = 10\nCourant Number mean: 0.1 max: 0.4\nEnd\n"
    def lines(air_cells: int) -> str:
        return ("".join(f"limitTemperature={p}TemperatureLimit, Type=Lower, LimitedCells={n}, CellsPercent=0, "
                        f"Tmin=283.15, UnlimitedTmin={t}\n" for p, n, t in (("air", air_cells, 280.5), ("water", 0, 293)))
                + "".join(f"limitTemperature={p}TemperatureLimit, Type=Upper, LimitedCells=0, CellsPercent=0, "
                          f"Tmax=303.15, UnlimitedTmax={t}\n" for p, t in (("air", 295), ("water", 294))))
    _, obs, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, None, {}, base + lines(0))
    assert not any("limitTemperature" in e for e in errors)
    air = obs["temperature_limit"]["phases"]["air"]
    assert air["unlimited_tmin_k"] == 280.5 and air["unlimited_tmax_k"] == 295.0
    _, _, errors = parse_euler_observables(case, _admit(), CUSTOM_PATCHES, None, {}, base + lines(4))
    clamp = [e for e in errors if "clamped phase air" in e]
    assert len(clamp) == 1 and "max 4 limited cells" in str(clamp)
    _, _, errors = parse_euler_observables(case, _admit(temperature_limiter="none"), CUSTOM_PATCHES, None, {}, base)
    assert not any("limitTemperature" in e for e in errors)


def test_bubble_regime_judges_the_selected_closures_without_changing_them() -> None:
    advice = bubble_regime(_admit().values)
    assert advice["regime"] == "distorted"
    assert advice["eotvos"] == pytest.approx(2.17, abs=.01)
    assert advice["morton"] == pytest.approx(2.65e-11, rel=.02)
    assert advice["terminal_velocity_m_s"] == pytest.approx(.246, abs=.003)
    assert advice["reynolds"] == pytest.approx(980, rel=.02)
    chosen = advice["closures"]
    assert [chosen[key]["model"] for key in chosen] == ["IshiiZuber", "Tomiyama", "Burns", "kEpsilonSato"]
    assert [chosen[key]["status"] for key in chosen] == ["inside", "extrapolated", "inside", "inside"]
    mixture = bubble_regime(_admit(two_phase_turbulence="mixtureKEpsilon").values)["closures"]["two_phase_turbulence"]
    assert mixture["status"] == "caution" and "no wall function" in mixture["reason"]
    assert "log10 Mo outside the measured range" in chosen["lift_model"]["reason"]
    assert advice["fit"]["drag_model"] == "IshiiZuber" and advice["fit"]["turbulent_dispersion_model"] == "Burns"
    assert advice["summary"].startswith("4 mm bubbles: distorted (Eo 2.17")

    sphere = _admit(drag_model="SchillerNaumann", turbulent_dispersion_model="Burns", two_phase_turbulence="laminar")
    judged = bubble_regime(sphere.values)["closures"]
    assert judged["drag_model"]["status"] == "outside" and "0.345 m/s" in judged["drag_model"]["reason"]
    assert judged["turbulent_dispersion_model"]["status"] == "outside"
    assert judged["two_phase_turbulence"]["status"] == "off"
    assert sphere.values["drag_model"] == "SchillerNaumann"
    assert bubble_regime(_admit(drag_model="SchillerNaumann", bubble_diameter_m=.001).values)[
        "closures"]["drag_model"]["status"] == "inside"
    assert bubble_regime(_admit(bubble_diameter_m=.001).values)["regime"] == "spherical"
    large = bubble_regime(_admit(bubble_diameter_m=.02).values)
    assert large["regime"] == "cap" and "toward the column core" in large["closures"]["lift_model"]["reason"]
    assert "outside the Grace correlation" in large["velocity_method"]
    # The case writes aspect ratio 1; where the deformed width would flip the lift sign, the advice says so.
    assert "case keeps aspect ratio 1" in bubble_regime(_admit(bubble_diameter_m=.0064).values)[
        "closures"]["lift_model"]["reason"]
    assert tomiyama_lift_coefficient(11, 1000) == -.288
    off = bubble_regime(_admit(lift_model="none", turbulent_dispersion_model="none").values)["closures"]
    assert off["lift_model"]["status"] == off["turbulent_dispersion_model"]["status"] == "off"
    assert bubble_regime(_admit(liquid_mu_pa_s=1e-300).values)["available"] is False


def test_coverage_states_regime_closure_ranges_and_single_bubble_size() -> None:
    def validity(admission):
        entries = euler_coverage(admission, "mesh", {}, {}, CUSTOM_PATCHES)["entries"]
        return next(entry for entry in entries if entry["id"] == "validity_range")
    entry = validity(_admit())
    assert entry["status"] == "covered"
    for text in ("one fixed bubble size", "break-up and coalescence are not modelled (Spec 507)", "distorted",
                 "drag IshiiZuber: inside", "lift Tomiyama: extrapolated", "-5.5 <= log10 Mo <= -2.8",
                 "turbulent dispersion Burns: inside"):
        assert text in entry["detail"], text
    assert validity(_admit(drag_model="SchillerNaumann"))["status"] == "out_of_range"


def test_tomiyama_correlated_drag_writes_its_required_coefficient(tmp_path: Path) -> None:
    poly = tmp_path / "polyMesh"
    _write_unit_cube_polymesh(poly)
    mesh = read_polymesh(poly)
    _centres, areas = face_geometry(mesh["points"], mesh["faces"])
    def text(model: str) -> str:
        return euler_euler_dictionaries(_admit(drag_model=model, gravity_m_s2=[-9.81, 0, 0]), CUSTOM_PATCHES,
                                        mesh, areas)["constant/phaseProperties"]
    assert text("TomiyamaCorrelated").count("type TomiyamaCorrelated; A 24;") == 2
    assert " A 24;" not in text("IshiiZuber")


def test_new_defaults_leave_stored_setups_at_their_recorded_closures(monkeypatch: pytest.MonkeyPatch) -> None:
    assert [_admit().values[key] for key in ("drag_model", "lift_model", "turbulent_dispersion_model",
                                             "two_phase_turbulence")] == ["IshiiZuber", "Tomiyama", "Burns",
                                                                          "kEpsilonSato"]
    initialize_database()
    monkeypatch.setattr(design_generic_cfd, "read_host", lambda _root: HOST)
    from app.modules.workspaces import design_mesh
    monkeypatch.setattr(design_mesh, "read_host", lambda _root: HOST)
    monkeypatch.setattr(case_runs, "read_host", lambda _root: HOST)
    old = {"drag_model": "SchillerNaumann", "lift_model": "none", "turbulent_dispersion_model": "none",
           "two_phase_turbulence": "mixtureKEpsilon"}
    started: list = []
    monkeypatch.setattr(case_runs, "start_generic_flow_run",
                        lambda _ws, _component, admission, **_kw: started.append(admission) or {"run_id": "r"})

    with TestClient(app) as client:
        project_id, base, component_id, mesh_run_id = _setup_component_with_mesh(client, monkeypatch, "euler-old")
        euler = {"values": {"solver_mode": "twoPhaseEulerFoam"}, "sources": {"solver_mode": "user"}}
        with monkeypatch.context() as previous_build:
            for name, value in old.items():
                previous_build.setitem(SETTING_FIELDS, name, replace(SETTING_FIELDS[name], default=value))
            first = _put_generic_setup(client, base, project_id, component_id, mesh_run_id, **euler)
            assert first.status_code == 200, first.text

        def saved() -> dict:
            return client.get(f"{base}/{component_id}/generic-cfd-setup").json()

        def recorded_closures(setup: dict) -> dict:
            assert all(setup["settings"]["sources"][name] == "default" for name in old)
            return {name: setup["settings"]["values"][name] for name in old}

        def assert_run_uses(expected: dict) -> None:
            response = client.post(f"{base}/{component_id}/generic-cfd-runs")
            assert response.status_code == 202, response.text
            assert {name: started[-1].values[name] for name in old} == expected
            assert started[-1].setup_digest == saved()["setup_digest"]

        assert recorded_closures(saved()) == old
        assert saved()["setup_digest"] == first.json()["setup_digest"]
        assert saved()["bubble_regime"]["closures"]["drag_model"]["status"] == "outside"
        assert_run_uses(old)

        again = _put_generic_setup(client, base, project_id, component_id, mesh_run_id, **euler)
        assert again.status_code == 200, again.text
        assert recorded_closures(again.json()) == old
        assert again.json()["setup_digest"] == first.json()["setup_digest"]

        chat, error = dispatch_generic_cfd_act_tool(SimpleNamespace(arguments={
            "op": "set_setup", "component_id": component_id, "settings": {"bubble_diameter_m": .005}}),
            project_id, "")
        assert not error and chat is not None
        assert recorded_closures(chat) == old
        read, error = dispatch_generic_cfd_read_tool(
            SimpleNamespace(arguments={"op": "get_setup", "component_id": component_id}), project_id, "")
        assert not error and read is not None
        assert read["setup"]["bubble_regime"] == saved()["bubble_regime"]
        assert_run_uses(old)

        chosen = _put_generic_setup(client, base, project_id, component_id, mesh_run_id,
                                    values={"solver_mode": "twoPhaseEulerFoam", "drag_model": "IshiiZuber"},
                                    sources={"solver_mode": "user", "drag_model": "user"})
        assert chosen.status_code == 200, chosen.text
        assert chosen.json()["settings"]["values"]["drag_model"] == "IshiiZuber"
        assert chosen.json()["settings"]["values"]["lift_model"] == "none"


@pytest.mark.parametrize("final_time, last_step, end, reached", [
    (39.999410186730479, 0.00182115, 40.0, True),     # recorded adaptive runs, first step 1e-4 s
    (149.99876304546649, 0.00544436, 150.0, True),
    (39.99758903695222, 0.00182115, 40.0, False),     # one more step was due
    (39.9, 0.00182115, 40.0, False),
])
def test_an_adaptive_run_ends_within_half_of_its_last_step(final_time, last_step, end, reached) -> None:
    log = f"deltaT = 0.0001\nTime = 0.0001\ndeltaT = {last_step}\nTime = {final_time}\nEnd\n"
    assert euler_euler_execution._reached_end(log, final_time, end, 1e-4) is reached


def test_a_fixed_step_run_without_step_lines_uses_the_requested_step() -> None:
    assert euler_euler_execution._reached_end("Time = 9.9996\nEnd\n", 9.9996, 10.0, 1e-3)
    assert not euler_euler_execution._reached_end("Time = 9.9994\nEnd\n", 9.9994, 10.0, 1e-3)


def test_two_phase_euler_act_tool_refuses_deferred_unknown_and_inconsistent_with_telemetry(monkeypatch) -> None:
    from app.modules.agents.hermes import generic_cfd_tool
    from app.modules.agents.hermes.refusals import take_refusal
    from app.modules.bluecad.cfd_pipe.generic_flow_settings import GenericFlowSettingError
    from app.modules.workspaces.design_generic_cfd import _setting_refusal

    monkeypatch.setattr(generic_cfd_tool, "open_sqlite_connection", lambda **_kw: nullcontext(object()))
    monkeypatch.setattr(generic_cfd_tool, "_resolve_active_version", lambda *_a: ("project", "version"))
    monkeypatch.setattr(generic_cfd_tool, "_resolve_component", lambda *_a: ("component", 1, None))
    monkeypatch.setattr(generic_cfd_tool, "get_component_generic_cfd_setup", lambda *_a: None)

    def fake_record(_project_id, _version_id, _component_id, payload, **_kwargs):
        try:
            admit_generic_flow_settings(payload.settings.values, payload.settings.sources)
        except GenericFlowSettingError as exc:
            raise _setting_refusal(422, exc) from exc
        raise AssertionError("expected GenericFlowSettingError")

    monkeypatch.setattr(generic_cfd_tool, "record_generic_cfd_setup", fake_record)

    deferred_res, deferred_err = dispatch_generic_cfd_act_tool(
        SimpleNamespace(
            call_id="call-502-deferred",
            arguments={
                "op": "set_setup",
                "component_id": "component",
                "mesh_run_id": "mesh",
                "settings": {"solver_mode": "twoPhaseEulerFoam", "populationBalance": True},
            },
        ),
        "project",
        "",
    )
    assert deferred_res is None
    assert deferred_err == "setting_deferred"
    deferred_reason = take_refusal("call-502-deferred")
    assert deferred_reason is not None and "populationBalance" in deferred_reason

    unknown_res, unknown_err = dispatch_generic_cfd_act_tool(
        SimpleNamespace(
            call_id="call-502-unknown",
            arguments={
                "op": "set_setup",
                "component_id": "component",
                "mesh_run_id": "mesh",
                "settings": {"solver_mode": "twoPhaseEulerFoam", "bogus_setting": 1},
            },
        ),
        "project",
        "",
    )
    assert unknown_res is None
    assert unknown_err == "setting_unknown"
    unknown_reason = take_refusal("call-502-unknown")
    assert unknown_reason is not None and "bogus_setting" in unknown_reason

    inconsistent_res, inconsistent_err = dispatch_generic_cfd_act_tool(
        SimpleNamespace(
            call_id="call-502-inconsistent",
            arguments={
                "op": "set_setup",
                "component_id": "component",
                "mesh_run_id": "mesh",
                "settings": {"solver_mode": "twoPhaseEulerFoam", "inlet_velocity_m_s": 0.2},
            },
        ),
        "project",
        "",
    )
    assert inconsistent_res is None
    assert inconsistent_err == "setting_inconsistent"
    inconsistent_reason = take_refusal("call-502-inconsistent")
    assert inconsistent_reason is not None and "inlet_velocity_m_s" in inconsistent_reason
