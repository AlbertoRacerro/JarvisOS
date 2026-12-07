"""Spec 449: pump efficiency is a fraction inside the steady unit; percent is converted once in ``_parameters``."""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from app.modules.process_stack import pbr_unit
from app.modules.process_stack.pbr_unit import PbrFailure, _parameters, hydraulics
from tests.test_physics_metamorphic_447 import pinned_card, reference, solve_adapter  # noqa: F401 (autouse fixture)


def _draft_unit(**changes: float) -> dict:
    values = {name: reference()[name] for name in pbr_unit.PARAMETERS}
    values.update(changes)
    return {"params": {name: {"si": value} for name, value in values.items()}}


def test_stored_percent_gives_pumping_power_dp_q_over_eta() -> None:
    params = _parameters(_draft_unit(pump_efficiency=60.0))
    result = hydraulics(params)
    flow = params["liquid_velocity"] * params["tube_count"] * math.pi * params["tube_inner_diameter"] ** 2 / 4.0
    assert result["pumping_power"] == pytest.approx(result["pressure_drop"] * flow / 0.60, rel=1e-12)


def test_parameters_returns_fraction() -> None:
    assert _parameters(_draft_unit(pump_efficiency=60.0))["pump_efficiency"] == pytest.approx(0.6, rel=1e-12)
    assert _parameters(_draft_unit(pump_efficiency=100.0))["pump_efficiency"] == pytest.approx(1.0, rel=1e-12)


@pytest.mark.parametrize("percent", [0.0, 120.0, -5.0])
def test_out_of_domain_percent_still_refused(percent: float) -> None:
    with pytest.raises(PbrFailure) as caught:
        _parameters(_draft_unit(pump_efficiency=percent))
    assert caught.value.code == "PBR_PARAMETER_INVALID"
    assert "pump_efficiency" in caught.value.detail["fields"]


def test_adapter_fraction_and_percent_agree() -> None:
    as_fraction = solve_adapter(reference(pump_efficiency=0.35), {"pump_efficiency": "1"})
    as_percent = solve_adapter(reference(pump_efficiency=35.0), {"pump_efficiency": "percent"})
    assert as_fraction["pumping_power"] == pytest.approx(as_percent["pumping_power"], rel=1e-12)


def test_no_percent_or_time_literals_in_pbr_unit() -> None:
    source = (Path(pbr_unit.__file__)).read_text(encoding="utf-8")
    code = "\n".join(line.split("#", 1)[0] for line in source.splitlines())
    assert not re.search(r"/ 100\.0|\* 3600|/ 3600|273\.15", code)
