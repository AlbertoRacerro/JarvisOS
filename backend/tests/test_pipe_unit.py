"""A pipe in the flowsheet: its pressure loss comes from its own dimensions."""

from __future__ import annotations

import math

import pytest

from app.modules.process_stack import draft, mixed, pipe_unit
from app.modules.process_stack.draft_models import UNIT_REGISTRY, AddUnit

WATER = {"temperature_K": 293.15, "pressure_Pa": 3e5, "mass_flow_kg_s": 2.0, "density_kg_m3": 998.3,
         "vapor_fraction": 0.0, "mass_fractions": {"Water": 1.0}, "culture": {}}


def _pipe(**values: float) -> dict:
    spec = UNIT_REGISTRY["Pipe"]
    params = {item.key: item.default for item in spec.params if item.default is not None}
    params.update({"inner_diameter": 0.05, "length": 20.0, **values})
    return {"type": "Pipe", "tag": "TB1", "params": {key: {"si": value} for key, value in params.items()}}


def _reported(result: dict, key: str) -> float:
    return result["reported"][key]["value"]


def test_the_loss_matches_a_hand_calculation() -> None:
    outlet, result = pipe_unit.evaluate(_pipe(k_minor=1.5, elevation_change=2.0), WATER)
    velocity = 2.0 / 998.3 / (math.pi * 0.05**2 / 4)
    reynolds = 998.3 * velocity * 0.05 / 1.0016e-3
    smooth = 0.316 / reynolds**0.25  # Blasius, within a few per cent of Colebrook for a smooth wall
    dynamic = 998.3 * velocity**2 / 2
    assert _reported(result, "reynolds_number") == pytest.approx(reynolds, rel=0.01)
    assert _reported(result, "friction_loss") == pytest.approx(smooth * 20 / 0.05 * dynamic, rel=0.05)
    assert _reported(result, "fittings_loss") == pytest.approx(1.5 * dynamic)
    assert _reported(result, "height_loss") == pytest.approx(998.3 * 9.80665 * 2)
    assert outlet["pressure_Pa"] == pytest.approx(3e5 - _reported(result, "pressure_drop"))
    assert outlet["temperature_K"] == WATER["temperature_K"] and outlet["mass_flow_kg_s"] == 2.0
    assert WATER["pressure_Pa"] == 3e5, "the stream that enters is not changed"


def test_laminar_flow_and_parallel_pipes() -> None:
    _, one = pipe_unit.evaluate(_pipe(), {**WATER, "mass_flow_kg_s": 0.05})
    assert _reported(one, "friction_factor") == pytest.approx(64 / _reported(one, "reynolds_number"))
    _, four = pipe_unit.evaluate(_pipe(parallel_pipes=4), {**WATER, "mass_flow_kg_s": 8.0})
    _, single = pipe_unit.evaluate(_pipe(), WATER)
    assert _reported(four, "pressure_drop") == pytest.approx(_reported(single, "pressure_drop"))


def test_between_laminar_and_turbulent_it_takes_the_larger_loss_and_says_so() -> None:
    flow = 3000 * math.pi * 0.05 * 1.0016e-3 / 4
    _, result = pipe_unit.evaluate(_pipe(), {**WATER, "mass_flow_kg_s": flow})
    assert _reported(result, "friction_factor") > 64 / _reported(result, "reynolds_number")
    assert "between laminar and turbulent" in result["caveats"][-1]


def test_a_downhill_pipe_gives_pressure_back() -> None:
    outlet, _ = pipe_unit.evaluate(_pipe(elevation_change=-5.0, length=5.0), WATER)
    assert outlet["pressure_Pa"] > WATER["pressure_Pa"]


@pytest.mark.parametrize("values,stream,code", [
    ({"length": 5000.0}, {}, "PIPE_PRESSURE_EXHAUSTED"), ({}, {"vapor_fraction": 0.3}, "PIPE_TWO_PHASES"),
    ({}, {"vapor_fraction": 1.0, "density_kg_m3": 1.2}, "PIPE_VISCOSITY_MISSING"),
    ({}, {"pressure_Pa": None}, "PIPE_INLET_UNKNOWN"), ({"roughness": 0.01}, {}, "PIPE_RELATIVE_ROUGHNESS_RANGE")])
def test_what_it_cannot_compute_it_refuses(values: dict, stream: dict, code: str) -> None:
    with pytest.raises(pipe_unit.PipeError) as refused:
        pipe_unit.evaluate(_pipe(**values), {**WATER, **stream})
    assert refused.value.code == code


def test_a_loop_not_computed_yet_uses_water_density() -> None:
    _, known = pipe_unit.evaluate(_pipe(), WATER)
    _, guess = pipe_unit.evaluate(_pipe(), {**WATER, "density_kg_m3": None})
    assert _reported(guess, "pressure_drop") == pytest.approx(_reported(known, "pressure_drop"), rel=0.01)
    assert "Density of pure water" in guess["caveats"][0]


def test_a_draft_asks_for_diameter_and_length_only() -> None:
    document = draft.empty_document("Plant")
    draft.apply_op(document, AddUnit(op="add_unit", type="Pipe", tag="TB1", x=0, y=0))
    unit = next(iter(document["objects"].values()))
    missing = {item.key for item in draft.required_unit_params(unit) if item.key not in unit["params"]}
    assert missing == {"inner_diameter", "length"}
    assert mixed.has_jarvis_unit(document)


def test_a_pressure_that_is_still_a_guess_does_not_stop_a_plant() -> None:
    feed = {**WATER, "pressure_Pa": 1e5}
    with pytest.raises(pipe_unit.PipeError, match="takes"):
        pipe_unit.evaluate(_pipe(elevation_change=15.0), feed)
    outlet, result = pipe_unit.evaluate(_pipe(elevation_change=15.0), feed, guess=True)
    assert outlet["pressure_Pa"] == 1e5 and "still a guess" in result["caveats"][-1]


def test_a_loop_closed_at_the_pipe_uses_water_only_for_water() -> None:
    unflashed = {**WATER, "density_kg_m3": None}
    _, result = pipe_unit.evaluate(_pipe(elevation_change=2.0), unflashed)
    assert _reported(result, "height_loss") == pytest.approx(998.3 * 9.80665 * 2, rel=1e-3)
    ethanol = {**unflashed, "mass_fractions": {"Water": 0.05, "Ethanol": 0.95}}
    with pytest.raises(pipe_unit.PipeError, match="another stream"):
        pipe_unit.evaluate(_pipe(), ethanol)
    pipe_unit.evaluate(_pipe(), ethanol, guess=True)
