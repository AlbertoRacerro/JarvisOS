"""Spec 447: metamorphic and balance checks for the steady loop unit and its friction entry points.

Reference case: the turbulent loop of ``test_pbr_unit_170_science._unit`` (D 0.05 m, L 100 m, 4 tubes, u 0.5 m/s,
water near 295 K, Re about 2.6e4), so no velocity had to be raised. Scale factor k = 2. Expected values come
from scaling laws and ``P = dP*Q/eta`` stated here, never from a run of the code under test.

Steady-unit checks run on two paths: ``core`` is ``pbr_unit.evaluate_pbr`` (the SI kernel); ``adapter`` is the
headless ``PbrUnitT1Evaluator`` that wraps it. Every adapter check is ``xfail(strict=True)`` because
``PbrUnitT1Evaluator`` returns ``status="failed"`` for every request today (see ``ADAPTER_BROKEN``).
"""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.modules.bluecad.cfd_pipe.references import darcy_blasius, darcy_colebrook_smooth
from app.modules.engineering.evaluator_contracts import EvaluationRequest
from app.modules.engineering.process_basics import PipeSection, section_hydraulics
from app.modules.engineering.refs import DynamicModelRef, EvaluationRequestRef
from app.modules.photobioreactor import pbr_evaluator
from app.modules.process_stack import dynamic_engine, pbr_unit
from app.modules.process_stack._common import EvaluationRefusal, magnitude, quantities
from app.modules.process_stack.correlations import (
    PIPE_EVALUATOR_ID,
    PipePressureDropEvaluator,
    darcy_pipe_pressure_drop,
)
from app.modules.process_stack.mixed_runtime import JarvisUnitContext
from app.modules.process_stack.pbr_adapter import _OUTPUTS, _UNIT_INPUTS, PbrUnitT1Evaluator
from app.modules.process_stack.pbr_unit import PbrFailure

K = 2.0
DENSITY = 1000.0
MU_MAX_H, K_D_H = 0.0625, 0.004166666666666667  # card values below (synthetic 107 fixture, 1/h)
OUTPUT_NAMES = tuple(_OUTPUTS)

ADAPTER_BROKEN = (
    "447: PbrUnitT1Evaluator returns status=failed (scikit-sundae:ValidationError) for every request, so no output "
    "exists to compare (spread undefined): _OUTPUTS declares 'kg/(m3*d)' and 'm3/h', which parse_unit_token "
    "rejects; fix pending"
)


class AdapterFailed(Exception):
    """The adapter produced a failed (not refused) result, i.e. no typed answer at all."""


class Refused(Exception):
    """A typed refusal (``PbrFailure`` in the kernel, ``status=refused`` in the adapter)."""


def adapter_xfail() -> Any:
    return pytest.mark.xfail(strict=True, raises=AdapterFailed, reason=ADAPTER_BROKEN)


PATHS = [pytest.param("core"), pytest.param("adapter", marks=adapter_xfail())]


@pytest.fixture(autouse=True)
def pinned_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake 169 resolver output (the synthetic 107 Monod card), as in test_pbr_unit_170_science."""
    card = {
        "card": {"name": "Synthetic 107 Monod", "factors": {
            "light": "light.monod", "optics": "optics.slab_response_average", "temperature": "temperature.ctmi",
            "nutrients": ["nutrient.monod"], "combination": "combine.multiplicative", "loss": "loss.first_order",
            "stoichiometry": "stoich.photoautotrophic"}, "form_versions": {"light.monod": "1.0.0"},
            "n_source": "HNO3"},
        "set": {"id": "set-1", "name": "Synthetic", "revision": "r-" + "1" * 16, "digest": "2" * 64},
        "parameters": {"K_I": 150.0, "K_j_0": 0.001, "k_X": 150.0, "k_d": K_D_H,
                       "T_min": 278.15, "T_opt": 298.15, "T_max": 308.15},
        "mu_max_h": MU_MAX_H, "nitrogen_quota": 0.07, "oxygen_yield": 1.4, "candidate_symbols": [],
    }
    monkeypatch.setattr(pbr_unit, "_resolve", lambda workspace_id, pin: card)


# ------------------------------------------------------------------------------------------------ helpers


def reference(**changes: float) -> dict[str, float]:
    """SI inputs of the 170 reference loop at HRT 3 d (mass flow follows tube count and length)."""
    values = {
        "tube_inner_diameter": 0.05, "tube_length": 100.0, "tube_count": 4.0, "liquid_velocity": 0.5,
        "pump_efficiency": 60.0, "baffle_friction_multiplier": 1.0, "oxygen_kla": 5.0 / 3600.0,
        "oxygen_saturation": 0.0075, "peak_par": 1500.0, "photoperiod": 14.0 * 3600.0, "diffuse_fraction": 0.0,
        "temperature_mean": 295.15, "temperature_amplitude": 3.0, "inlet_density": DENSITY,
        "inlet_temperature": 295.15, "biomass_in": 0.0, "nitrogen_in": 0.05, "oxygen_in": 0.0075,
    }
    values.update({key: value for key, value in changes.items() if key != "hrt_d"})
    volume = values["tube_count"] * math.pi * values["tube_inner_diameter"] ** 2 * values["tube_length"] / 4.0
    values["mass_flow"] = DENSITY * volume / (changes.get("hrt_d", 3.0) * 86400.0)
    values.update({key: value for key, value in changes.items() if key == "mass_flow"})
    return values


def tube_area(values: dict[str, float]) -> float:
    return math.pi * values["tube_inner_diameter"] ** 2 / 4.0


def solve_core(values: dict[str, float]) -> dict[str, float]:
    unit = {"type": "PhotobioreactorT1", "tag": "PBR-447",
            "model": {"card_id": "card-1", "card_revision": "r-" + "a" * 16, "card_digest": "b" * 64},
            "params": {name: {"si": values[name]} for name in pbr_unit.PARAMETERS}}
    density = values["inlet_density"]
    inlet = {"mass_flow_kg_s": values["mass_flow"], "density_kg_m3": density,
             "temperature_K": values["inlet_temperature"], "vapor_fraction": 0.0,
             "culture": {name: values[f"{name}_in"] / density for name in ("biomass", "nitrogen", "oxygen")}}
    context = JarvisUnitContext(inlet_density_kg_m3=density, deadline=time.monotonic() + 30.0, cache={},
                                workspace_id="ws")
    try:
        reported = pbr_unit.evaluate_pbr(unit, inlet, context).result["reported"]
    except PbrFailure as exc:
        raise Refused(exc.code) from exc
    return {name: reported[name]["value"] for name in OUTPUT_NAMES if reported[name]["value"] is not None}


def adapter_request(values: dict[str, float], units: dict[str, str] | None = None) -> EvaluationRequest:
    units = {**_UNIT_INPUTS, **(units or {})}
    now = datetime.now(UTC)
    return EvaluationRequest.model_validate({
        "request_ref": {"authority_owner": "test", "object_type": "evaluation_request", "object_id": "r447",
                        "workspace_id": "ws", "revision": "1"},
        "evaluator_id": pbr_unit.EVALUATOR_ID,
        "subject_ref": {"authority_owner": "test", "object_type": "dynamic_model", "object_id": "m447",
                        "workspace_id": "ws", "revision": "1"},
        "inputs": [{"name": name, "value": {"value": values[name], "unit": units[name]}} for name in _UNIT_INPUTS],
        "backend_options": {"card_id": "card-1", "card_revision": "r-" + "a" * 16, "card_digest": "b" * 64},
        "requested_at": now - timedelta(seconds=1), "deadline_at": now + timedelta(seconds=60)})


def solve_adapter(values: dict[str, float], units: dict[str, str] | None = None) -> dict[str, float]:
    result = PbrUnitT1Evaluator().evaluate(adapter_request(values, units))
    if result.status == "refused":
        raise Refused(result.failure.backend_code if result.failure else "refused")
    if result.status != "succeeded":
        detail = result.failure.message if result.failure else ""
        raise AdapterFailed(f"{result.status}: {detail}")
    return {item.name: item.value.value for item in result.outputs}


def solve(path: str, values: dict[str, float]) -> dict[str, float]:
    return solve_core(values) if path == "core" else solve_adapter(values)


def relative(actual: float, expected: float) -> float:
    return abs(actual - expected) / abs(expected)


# ------------------------------------------------------------------------------------------- MET-01 units

# (input, alternative unit, alt_value = si * scale + offset). Same dimension as the declared unit.
ALTERNATIVES = [
    ("tube_inner_diameter", "mm", 1e3, 0.0), ("tube_length", "km", 1e-3, 0.0),
    ("liquid_velocity", "km/h", 3.6, 0.0), ("pump_efficiency", "1", 0.01, 0.0),
    ("oxygen_kla", "1/h", 3600.0, 0.0), ("oxygen_saturation", "g/L", 1.0, 0.0),
    ("peak_par", "mol/(m**2*s)", 1e-6, 0.0), ("photoperiod", "h", 1.0 / 3600.0, 0.0),
    ("diffuse_fraction", "percent", 100.0, 0.0), ("baffle_friction_multiplier", "percent", 100.0, 0.0),
    ("tube_count", "percent", 100.0, 0.0), ("temperature_mean", "degC", 1.0, -273.15),
    ("temperature_amplitude", "delta_degC", 1.0, 0.0), ("inlet_temperature", "degC", 1.0, -273.15),
    ("mass_flow", "g/s", 1e3, 0.0), ("inlet_density", "g/L", 1.0, 0.0), ("biomass_in", "mg/L", 1e3, 0.0),
    ("nitrogen_in", "g/L", 1.0, 0.0), ("oxygen_in", "mg/L", 1e3, 0.0),
]
ALTERNATIVE_IDS = [f"{name}-{unit}" for name, unit, _, _ in ALTERNATIVES]


def test_met01_every_declared_input_has_an_alternative_case() -> None:
    assert {name for name, *_ in ALTERNATIVES} == set(_UNIT_INPUTS)


@pytest.mark.parametrize(("name", "unit", "scale", "offset"), ALTERNATIVES, ids=ALTERNATIVE_IDS)
def test_met01_conversion_layer_returns_the_si_value_or_refuses(name, unit, scale, offset) -> None:
    """The shared Pint conversion that precedes the solver: same physical amount in, same SI number out."""
    from app.modules.engineering.refs import Quantity

    si = reference()[name]
    try:
        converted = magnitude(Quantity(value=si * scale + offset, unit=unit), _UNIT_INPUTS[name])
    except EvaluationRefusal:
        return  # a typed refusal is an allowed outcome
    assert converted == pytest.approx(si, rel=1e-12, abs=1e-300)


CONVERTED_INPUT_XFAIL = {
    "oxygen_in-mg/L": "447: converting oxygen_in through mg/L changes the input by one ulp and the periodic solver "
                      "amplifies it to a 1.4e-12 relative output spread (biomass_mean), above the 1e-12 tolerance; "
                      "fix pending",
}
CONVERTED_CASES = [
    pytest.param(*case, id=case_id, marks=(pytest.mark.xfail(strict=True, reason=CONVERTED_INPUT_XFAIL[case_id]),)
                 if case_id in CONVERTED_INPUT_XFAIL else ())
    for case, case_id in zip(ALTERNATIVES, ALTERNATIVE_IDS, strict=True)
]


@pytest.mark.parametrize(("name", "unit", "scale", "offset"), CONVERTED_CASES)
def test_met01_solver_outputs_are_unchanged_by_converted_inputs(name, unit, scale, offset) -> None:
    """Kernel fed with the converted value: a silently different number would show as a different output."""
    from app.modules.engineering.refs import Quantity

    values = reference()
    expected = solve_core(values)
    try:
        converted = magnitude(Quantity(value=values[name] * scale + offset, unit=unit), _UNIT_INPUTS[name])
    except EvaluationRefusal:
        return
    actual = solve_core({**values, name: converted})
    spread = max(relative(actual[key], expected[key]) for key in expected if expected[key] != 0.0)
    print(f"MET-01 {name} [{unit}] max relative spread {spread:.3e}")
    for key, value in expected.items():
        assert actual[key] == pytest.approx(value, rel=1e-12, abs=1e-300), key


@pytest.mark.xfail(strict=True, raises=AdapterFailed, reason=ADAPTER_BROKEN)
@pytest.mark.parametrize(("name", "unit", "scale", "offset"), ALTERNATIVES, ids=ALTERNATIVE_IDS)
def test_met01_adapter_request_in_second_unit_matches_or_is_refused(name, unit, scale, offset) -> None:
    values = reference()
    expected = solve_adapter(values)  # precondition: the declared-unit request must itself succeed
    try:
        actual = solve_adapter({**values, name: values[name] * scale + offset}, {name: unit})
    except Refused:
        return
    for key, value in expected.items():
        assert actual[key] == pytest.approx(value, rel=1e-12, abs=1e-300), (name, unit, key)


# ------------------------------------------------------------------------------- MET-02 / MET-03 scaling


@pytest.mark.parametrize("path", PATHS)
def test_met02_tube_count_scales_flow_and_power_not_pressure_drop_or_biomass(path) -> None:
    base = reference()
    scaled = reference(tube_count=K * base["tube_count"])  # mass flow follows the volume: dilution unchanged
    assert scaled["mass_flow"] == pytest.approx(K * base["mass_flow"], rel=1e-15)
    before, after = solve(path, base), solve(path, scaled)
    assert after["circulation_flow_m3_h"] == pytest.approx(K * before["circulation_flow_m3_h"], rel=1e-9)
    assert after["pumping_power"] == pytest.approx(K * before["pumping_power"], rel=1e-9)
    assert after["pressure_drop"] == pytest.approx(before["pressure_drop"], rel=1e-9)
    assert after["biomass_mean"] == pytest.approx(before["biomass_mean"], rel=1e-9)


@pytest.mark.parametrize("path", PATHS)
def test_met03_tube_length_scales_friction_pressure_drop(path) -> None:
    base = reference()
    longer = reference(tube_length=K * base["tube_length"])
    # Darcy-Weisbach at fixed velocity, diameter and properties: dP = f(Re) L/D rho u^2/2, linear in L.
    assert solve(path, longer)["pressure_drop"] == pytest.approx(K * solve(path, base)["pressure_drop"], rel=1e-9)


# ------------------------------------------------------------------------------- MET-04 / 05 / 08 limits


@pytest.mark.parametrize("biomass_in", [0.0, 0.1])
@pytest.mark.parametrize("path", PATHS)
def test_met04_dark_unit_never_reports_positive_growth(path, biomass_in) -> None:
    try:
        outputs = solve(path, reference(peak_par=0.0, biomass_in=biomass_in))
    except Refused:
        return  # typed refusal is allowed
    assert outputs["volumetric_productivity"] <= 0.0
    assert outputs["biomass_mean"] <= biomass_in  # no light: biomass can only be diluted or decay


@pytest.mark.parametrize("path", PATHS)
def test_met05_no_inlet_biomass_and_no_nutrient_gives_zero_biomass(path) -> None:
    """Zero biomass in and nothing to grow on: X = 0 is the only state.

    The steady unit has no initial state. With nutrient present, X = 0 is only an unstable fixed point and the
    periodic solver rightly reports the productive branch, so the zero-biomass reading is tested with
    ``nitrogen_in = 0`` (the card's growth is then identically zero).
    """
    outputs = solve(path, reference(biomass_in=0.0, nitrogen_in=0.0))
    assert outputs["biomass_mean"] == 0.0
    assert outputs["volumetric_productivity"] == 0.0


@pytest.mark.parametrize("biomass_in", [0.0, 0.1])
@pytest.mark.parametrize("path", PATHS)
def test_met08_dilution_above_max_growth_rate_is_washout_not_error(path, biomass_in) -> None:
    hrt_d = 0.1
    dilution_h = 1.0 / (24.0 * hrt_d)
    assert dilution_h > MU_MAX_H  # D = 0.417 1/h against mu_max = 0.0625 1/h
    outputs = solve(path, reference(hrt_d=hrt_d, biomass_in=biomass_in))
    assert outputs["hrt_d"] == pytest.approx(hrt_d, rel=1e-12)
    # CSTR with dilution above any achievable growth: X stays near the inlet value. Net growth cannot exceed the
    # thin-culture rate lambda (reported), decay alone gives the lower bound.
    lower = biomass_in * dilution_h / (dilution_h + K_D_H)
    upper = biomass_in * dilution_h / (dilution_h - outputs["lambda_h"])
    assert lower - 1e-12 <= outputs["biomass_mean"] <= upper + 1e-12


# ------------------------------------------------------------------------------- MET-11 friction entries

TEMPERATURE = 295.15
DIAMETER, LENGTH, VELOCITY = 0.05, 100.0, 0.5


def water() -> dict[str, float]:
    """CoolProp water at the mean temperature, 1 atm: the properties every hydraulics path derives itself."""
    return pbr_unit.water_properties({"temperature_mean": TEMPERATURE})


def friction_reference() -> float:
    props = water()
    return darcy_pipe_pressure_drop(density=props["density"], dynamic_viscosity=props["dynamic_viscosity"],
                                    velocity=VELOCITY, diameter=DIAMETER, length=LENGTH, roughness=0.0)[2]


def dp_pipe_evaluator() -> float:
    props = water()
    request = pbr_unit._evaluation_request(PIPE_EVALUATOR_ID, "447", {
        "density": (props["density"], "kg/m3"), "dynamic_viscosity": (props["dynamic_viscosity"], "Pa*s"),
        "velocity": (VELOCITY, "m/s"), "diameter": (DIAMETER, "m"), "length": (LENGTH, "m"),
        "roughness": (0.0, "m")}, 30.0)
    return {item.name: item.value.value for item in PipePressureDropEvaluator().evaluate(request).outputs}[
        "pressure_drop"]


def dp_section_hydraulics() -> float:
    props = water()
    section = PipeSection(length_m=LENGTH, inner_diameter_m=DIAMETER)  # zero roughness, no minor loss
    return section_hydraulics(section, VELOCITY * math.pi * DIAMETER**2 / 4.0, props["density"],
                              props["dynamic_viscosity"]).pressure_drop_pa


def loop_params() -> dict[str, float]:
    return {**{name: reference()[name] for name in pbr_unit.PARAMETERS}, "tube_count": 1.0}


def dp_pbr_unit_hydraulics() -> float:
    return pbr_unit.hydraulics(loop_params())["pressure_drop"]  # multiplier 1, one tube


def dp_pbr_evaluator_hydraulics() -> float:
    now = datetime.now(UTC)
    request = EvaluationRequest(
        request_ref=EvaluationRequestRef(authority_owner="test", object_id="r447", workspace_id="ws", revision="1"),
        evaluator_id="photobioreactor.day_night",
        subject_ref=DynamicModelRef(authority_owner="test", object_id="m447", workspace_id="ws", revision="1"),
        inputs=quantities({}), requested_at=now, deadline_at=now + timedelta(seconds=60))
    x = {"temperature_mean": TEMPERATURE, "liquid_velocity": VELOCITY, "tube_inner_diameter": DIAMETER,
         "loop_length": LENGTH, "pump_efficiency": 0.6}
    return pbr_evaluator._hydraulics(request, x)["pressure_drop"]


def dp_dynamic_engine_flow_hydraulics() -> float:
    item = {"unit": {"id": "u447"}, "tag": "PBR-447", "volume_m3": 1.0, "params": loop_params()}
    result, _ = dynamic_engine._flow_hydraulics({"streams": [], "culture_loops": []}, [item], {})
    return result["PBR-447"]["pressure_drop"]


ENTRY_POINTS = {
    "PipePressureDropEvaluator": dp_pipe_evaluator,
    "section_hydraulics": dp_section_hydraulics,
    "pbr_unit.hydraulics": dp_pbr_unit_hydraulics,
    "pbr_evaluator._hydraulics": dp_pbr_evaluator_hydraulics,
    "dynamic_engine._flow_hydraulics": dp_dynamic_engine_flow_hydraulics,
}


@pytest.mark.parametrize("entry", sorted(ENTRY_POINTS))
def test_met11_friction_entry_points_agree_with_darcy_pipe_pressure_drop(entry) -> None:
    """Zero roughness, same d, L, u. Paths that take properties get the CoolProp water state; the three that
    compute their own call the same CoolProp evaluator at the same T and 1 atm, so no rho/mu normalisation
    is needed (the inputs are identical, not merely comparable)."""
    expected = friction_reference()
    actual = ENTRY_POINTS[entry]()
    print(f"MET-11 {entry}: dP {actual:.12g} Pa vs {expected:.12g} Pa, relative spread {relative(actual, expected):.3e}")
    assert actual == pytest.approx(expected, rel=1e-9)


# ------------------------------------------------------------------------------- MET-12 Blasius scaling


def test_met12_velocity_up_ten_percent_follows_blasius_exponents() -> None:
    props = water()

    def dp(velocity: float) -> tuple[float, float]:
        reynolds, _, drop = darcy_pipe_pressure_drop(
            density=props["density"], dynamic_viscosity=props["dynamic_viscosity"], velocity=velocity,
            diameter=DIAMETER, length=LENGTH, roughness=0.0)
        return reynolds, drop

    re_low, drop_low = dp(VELOCITY)
    re_high, drop_high = dp(1.1 * VELOCITY)
    assert 4000.0 <= re_low and re_high <= 1e5  # Blasius range
    # f = 0.316 Re^-1/4 so dP ~ f u^2 ~ u^1.75 and hydraulic power dP*u*A ~ u^2.75.
    ratio, power_ratio = drop_high / drop_low, drop_high * 1.1 / drop_low
    print(f"MET-12 dP ratio {ratio:.6f} vs {1.1**1.75:.6f}; power ratio {power_ratio:.6f} vs {1.1**2.75:.6f}")
    assert ratio == pytest.approx(1.1**1.75, rel=0.01)
    assert power_ratio == pytest.approx(1.1**2.75, rel=0.01)


def test_met12_blasius_colebrook_smooth_and_clamond_spread_within_three_percent() -> None:
    props = water()
    worst = 0.0
    for reynolds in (4100.0, 1e4, 2.6e4, 5e4, 1e5):
        velocity = reynolds * props["dynamic_viscosity"] / (props["density"] * DIAMETER)
        _, clamond, _ = darcy_pipe_pressure_drop(
            density=props["density"], dynamic_viscosity=props["dynamic_viscosity"], velocity=velocity,
            diameter=DIAMETER, length=LENGTH, roughness=0.0)
        factors = [darcy_blasius(reynolds), darcy_colebrook_smooth(reynolds), clamond]
        spread = max(factors) / min(factors) - 1.0
        worst = max(worst, spread)
        print(f"MET-12 Re {reynolds:g}: Blasius {factors[0]:.6f} Colebrook {factors[1]:.6f} "
              f"Clamond {factors[2]:.6f} spread {spread:.3%}")
    assert worst <= 0.03


# ------------------------------------------------------------------------------- BAL-11 pump power


@pytest.mark.parametrize("path", PATHS)
def test_bal11_steady_unit_pumping_power_is_dp_times_q_over_eta(path) -> None:
    values = reference(pump_efficiency=55.0, baffle_friction_multiplier=1.5)
    outputs = solve(path, values)
    flow_m3_s = outputs["circulation_flow_m3_h"] / 3600.0
    assert flow_m3_s == pytest.approx(values["liquid_velocity"] * values["tube_count"] * tube_area(values), rel=1e-9)
    eta = values["pump_efficiency"] / 100.0
    hydraulic = outputs["pressure_drop"] * flow_m3_s
    assert outputs["pumping_power"] >= hydraulic
    assert outputs["pumping_power"] == pytest.approx(hydraulic / eta, rel=1e-9)


def test_bal11_pbr_unit_hydraulics_pumping_power_is_dp_times_q_over_eta() -> None:
    params = {**loop_params(), "tube_count": 4.0, "pump_efficiency": 55.0, "baffle_friction_multiplier": 1.5}
    result = pbr_unit.hydraulics(params)
    flow_m3_s = params["liquid_velocity"] * params["tube_count"] * math.pi * params["tube_inner_diameter"] ** 2 / 4.0
    assert result["pumping_power"] >= result["pressure_drop"] * flow_m3_s
    assert result["pumping_power"] == pytest.approx(result["pressure_drop"] * flow_m3_s / 0.55, rel=1e-9)


# ------------------------------------------------------------------------------- MET-15 determinism


@pytest.mark.parametrize("path", PATHS)
def test_met15_identical_requests_give_bitwise_equal_outputs(path) -> None:
    values = reference()
    first, second = solve(path, values), solve(path, values)
    assert first.keys() == second.keys()
    for name in first:
        assert first[name] == second[name], name  # exact float equality
