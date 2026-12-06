"""Cross-flow ultrafiltration mass and energy balance (in-house screening card).

Batch concentration cycle with specified mean permeate flux, concentration factor,
Darcy-Weisbach recirculation loop hydraulics, and backflush energy. Constant mean
permeate flux and no dynamic membrane fouling.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Final

from app.modules.engineering.evaluator_contracts import (
    EvaluationRequest,
    EvaluationResult,
    EvaluatorAvailability,
    EvaluatorDescriptor,
    NamedQuantity,
    NumericalDiagnostics,
)
from app.modules.process_stack._common import (
    EvaluationRefusal,
    ValidityPoint,
    evaluate_card,
    quantities,
    required_inputs,
)
from app.modules.process_stack.correlations import _pipe_validity, darcy_pipe_pressure_drop

EVALUATOR_ID: Final = "separation.crossflow_ultrafiltration"
MODEL_VERSION: Final = "1.0"
CARD_CHECKS: Final = ("VALIDITY_RANGE", "FINITE_OUTPUTS")
GRAVITY: Final = 9.80665
ASSUMPTIONS_SUFFIX: Final = "Constant mean permeate flux J; no fouling dynamics."

STRICTLY_POSITIVE_INPUTS: Final = (
    "feed_volume",
    "feed_concentration",
    "concentration_factor",
    "biomass_recovery",
    "membrane_area",
    "permeate_flux",
    "crossflow_velocity",
    "crossflow_area",
    "loop_pipe_diameter",
    "loop_equivalent_length",
    "fluid_density",
    "fluid_viscosity",
    "pump_efficiency",
)
NON_NEGATIVE_INPUTS: Final = (
    "pipe_roughness",
    "elevation_head",
    "backflush_volume",
    "backflush_pressure",
)


class CrossflowUltrafiltrationEvaluator:
    """Batch cross-flow ultrafiltration mass-and-energy balance with Darcy-Weisbach loop hydraulics."""

    def descriptor(self) -> EvaluatorDescriptor:
        return EvaluatorDescriptor(
            evaluator_id=EVALUATOR_ID,
            backend_kind="specialist",
            backend_name="crossflow_uf",
            backend_version=MODEL_VERSION,
            fidelity="screening",
            capabilities=("crossflow_ultrafiltration", "mass_energy_balance"),
            required_checks=CARD_CHECKS,
        )

    def availability(self) -> EvaluatorAvailability:
        return EvaluatorAvailability(
            evaluator_id=EVALUATOR_ID,
            state="available",
            checked_at=datetime.now(UTC),
            backend_version=MODEL_VERSION,
        )

    def evaluate(self, request: EvaluationRequest) -> EvaluationResult:
        return evaluate_card(self, request, lambda: _crossflow_uf(request))


def _crossflow_uf(
    request: EvaluationRequest,
) -> tuple[tuple[NamedQuantity, ...], NumericalDiagnostics, ValidityPoint]:
    x = required_inputs(
        request,
        {
            "feed_volume": "m**3",
            "feed_concentration": "kg/m**3",
            "concentration_factor": "1",
            "biomass_recovery": "1",
            "membrane_area": "m**2",
            "permeate_flux": "L/(m**2*h)",
            "crossflow_velocity": "m/s",
            "crossflow_area": "m**2",
            "loop_pipe_diameter": "m",
            "loop_equivalent_length": "m",
            "pipe_roughness": "m",
            "elevation_head": "m",
            "fluid_density": "kg/m**3",
            "fluid_viscosity": "Pa*s",
            "pump_efficiency": "1",
            "backflush_volume": "m**3",
            "backflush_pressure": "Pa",
        },
    )
    bad_pos = sorted(name for name in STRICTLY_POSITIVE_INPUTS if x[name] <= 0.0)
    if bad_pos:
        raise EvaluationRefusal("invalid_input", "input_non_positive", f"must be positive: {bad_pos}")
    bad_neg = sorted(name for name in NON_NEGATIVE_INPUTS if x[name] < 0.0)
    if bad_neg:
        raise EvaluationRefusal("invalid_input", "input_negative", f"must be non-negative: {bad_neg}")
    if x["concentration_factor"] <= 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "concentration_factor_invalid",
            "concentration_factor must be greater than 1",
        )
    if x["biomass_recovery"] > 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "biomass_recovery_invalid",
            "biomass_recovery must be in (0, 1]",
        )
    if x["pump_efficiency"] > 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "pump_efficiency_invalid",
            "pump_efficiency must be in (0, 1]",
        )

    v_i = x["feed_volume"]
    c_i = x["feed_concentration"]
    r_conc = x["concentration_factor"]
    r_rec = x["biomass_recovery"]
    a_f = x["membrane_area"]
    j_flux = x["permeate_flux"]
    v_cf = x["crossflow_velocity"]
    a_cf = x["crossflow_area"]
    d_pipe = x["loop_pipe_diameter"]
    l_eq = x["loop_equivalent_length"]
    eps = x["pipe_roughness"]
    dz = x["elevation_head"]
    rho = x["fluid_density"]
    mu = x["fluid_viscosity"]
    eta = x["pump_efficiency"]
    v_bf = x["backflush_volume"]
    tmp_bf = x["backflush_pressure"]

    retentate_volume = v_i * r_rec / r_conc
    permeate_volume = v_i - retentate_volume
    final_concentration = c_i * r_conc
    harvested_biomass = v_i * c_i * r_rec
    cycle_duration = (permeate_volume * 1000.0) / (j_flux * a_f)
    harvesting_rate = (harvested_biomass * 1000.0) / (a_f * cycle_duration)

    crossflow_rate = v_cf * a_cf
    loop_velocity = crossflow_rate / (math.pi * d_pipe**2 / 4.0)
    loop_reynolds, loop_friction_factor, loop_pressure_drop = darcy_pipe_pressure_drop(
        density=rho,
        dynamic_viscosity=mu,
        velocity=loop_velocity,
        diameter=d_pipe,
        length=l_eq,
        roughness=eps,
    )
    loop_head_loss = loop_pressure_drop / (rho * GRAVITY)
    recirculation_power = crossflow_rate * (loop_pressure_drop + rho * GRAVITY * dz) / eta
    backflush_energy = (v_bf * tmp_bf / eta) / 3.6e6
    cycle_energy = (recirculation_power / 1000.0) * cycle_duration + backflush_energy
    energy_per_volume = cycle_energy / v_i
    energy_per_mass = cycle_energy / harvested_biomass

    pipe_validity = _pipe_validity(loop_reynolds)
    validity = ValidityPoint(
        pipe_validity.actual,
        pipe_validity.limit,
        pipe_validity.unit,
        f"{pipe_validity.hint} {ASSUMPTIONS_SUFFIX}",
    )
    return quantities(
        {
            "retentate_volume": (retentate_volume, "m**3"),
            "permeate_volume": (permeate_volume, "m**3"),
            "final_concentration": (final_concentration, "kg/m**3"),
            "harvested_biomass": (harvested_biomass, "kg"),
            "cycle_duration": (cycle_duration, "h"),
            "harvesting_rate": (harvesting_rate, "g/(m**2*h)"),
            "crossflow_rate": (crossflow_rate, "m**3/s"),
            "loop_velocity": (loop_velocity, "m/s"),
            "loop_reynolds_number": (loop_reynolds, "1"),
            "loop_friction_factor": (loop_friction_factor, "1"),
            "loop_pressure_drop": (loop_pressure_drop, "Pa"),
            "loop_head_loss": (loop_head_loss, "m"),
            "recirculation_power": (recirculation_power, "W"),
            "backflush_energy": (backflush_energy, "kWh"),
            "cycle_energy": (cycle_energy, "kWh"),
            "energy_per_volume": (energy_per_volume, "kWh/m**3"),
            "energy_per_mass": (energy_per_mass, "kWh/kg"),
        }
    ), NumericalDiagnostics(converged=True), validity
