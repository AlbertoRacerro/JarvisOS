"""Side-stream CO2 contactor hydraulics and reactor-wide carbon balance (screening card).

Combines main-loop/side-stream turnover hydraulics, Weiss (1974) Henry CO2 solubility
via ``carbonate.co2_saturation_mol_m3``, contactor volumetric CO2 transfer, and reactor-wide
algal carbon uptake rate. Carbon-limited operation (``carbon_safety_factor < 1.0``, i.e.
``carbon_demand_to_supply_ratio > 1.0``) is a design outcome reported by the validity point,
not a refusal.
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
from app.modules.process_stack.carbonate import co2_saturation_mol_m3

EVALUATOR_ID: Final = "bioprocess.sidestream_co2_balance"
MODEL_VERSION: Final = "1.0"
CARD_CHECKS: Final = ("VALIDITY_RANGE", "FINITE_OUTPUTS")
ASSUMPTIONS_HINT: Final = (
    "Well-mixed contactor and loop, constant kLa_CO2 and f_bulk, Weiss 1974 Henry CO2 solubility, "
    "steady-state daytime carbon uptake over active solar hours."
)

M_C_G_MOL: Final = 12.011
P_ATM_PA: Final = 101325.0

STRICTLY_POSITIVE_INPUTS: Final = (
    "reactor_volume",
    "contactor_volume",
    "tube_inner_diameter",
    "main_loop_flow",
    "sidestream_flow",
    "illuminated_area",
    "target_areal_productivity",
    "contactor_kla",
    "contactor_pressure",
)


class SidestreamCO2BalanceEvaluator:
    """Side-stream CO2 contactor hydraulics and reactor-wide carbon supply-to-demand balance."""

    def descriptor(self) -> EvaluatorDescriptor:
        return EvaluatorDescriptor(
            evaluator_id=EVALUATOR_ID,
            backend_kind="specialist",
            backend_name="sidestream_co2",
            backend_version=MODEL_VERSION,
            fidelity="screening",
            capabilities=("sidestream_co2_balance", "contactor_mass_transfer"),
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
        return evaluate_card(self, request, lambda: _sidestream_co2(request))


def _sidestream_co2(
    request: EvaluationRequest,
) -> tuple[tuple[NamedQuantity, ...], NumericalDiagnostics, ValidityPoint]:
    x = required_inputs(
        request,
        {
            "reactor_volume": "m**3",
            "contactor_volume": "m**3",
            "tube_inner_diameter": "m",
            "main_loop_flow": "m**3/s",
            "sidestream_flow": "m**3/s",
            "illuminated_area": "m**2",
            "target_areal_productivity": "g/(m**2*d)",
            "biomass_carbon_fraction": "1",
            "solar_day_hours": "h",
            "contactor_kla": "1/s",
            "co2_gas_mole_fraction": "1",
            "contactor_pressure": "Pa",
            "temperature": "K",
            "salinity": "g/kg",
            "bulk_co2_saturation_fraction": "1",
        },
    )
    bad_pos = sorted(name for name in STRICTLY_POSITIVE_INPUTS if x[name] <= 0.0)
    if bad_pos:
        raise EvaluationRefusal("invalid_input", "input_non_positive", f"must be positive: {bad_pos}")

    f_c = x["biomass_carbon_fraction"]
    if f_c <= 0.0 or f_c > 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "biomass_carbon_fraction_invalid",
            "biomass_carbon_fraction must be in (0, 1]",
        )
    d_solar = x["solar_day_hours"]
    if d_solar <= 0.0 or d_solar > 24.0:
        raise EvaluationRefusal(
            "invalid_input",
            "solar_day_hours_invalid",
            "solar_day_hours must be in (0, 24]",
        )
    y_co2 = x["co2_gas_mole_fraction"]
    if y_co2 <= 0.0 or y_co2 > 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "co2_gas_mole_fraction_invalid",
            "co2_gas_mole_fraction must be in (0, 1]",
        )
    temperature = x["temperature"]
    if temperature <= 273.15:
        raise EvaluationRefusal(
            "invalid_input",
            "temperature_invalid",
            "temperature must be greater than 273.15 K",
        )
    salinity = x["salinity"]
    if salinity < 0.0:
        raise EvaluationRefusal(
            "invalid_input",
            "salinity_invalid",
            "salinity must be non-negative",
        )
    f_bulk = x["bulk_co2_saturation_fraction"]
    if f_bulk < 0.0 or f_bulk >= 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "bulk_co2_saturation_fraction_invalid",
            "bulk_co2_saturation_fraction must be in [0, 1)",
        )

    v_total = x["reactor_volume"]
    v_contactor = x["contactor_volume"]
    d_tube = x["tube_inner_diameter"]
    q_main = x["main_loop_flow"]
    q_side = x["sidestream_flow"]
    a_illum = x["illuminated_area"]
    p_algae = x["target_areal_productivity"]
    k_la = x["contactor_kla"]
    p_gas = x["contactor_pressure"]

    main_loop_velocity = q_main / (math.pi * (d_tube**2) / 4.0)
    main_loop_turnover_time = v_total / q_main
    sidestream_turnover_time = v_total / q_side
    contactor_residence_time = v_contactor / q_side
    sidestream_volume_fraction_per_min = (q_side * 60.0) / v_total

    p_co2_atm = y_co2 * p_gas / P_ATM_PA
    c_sat = co2_saturation_mol_m3(p_co2_atm, temperature, salinity)
    driving_force = c_sat * (1.0 - f_bulk)
    co2_transfer_rate = k_la * driving_force
    carbon_uptake_rate = (p_algae * f_c * a_illum) / (M_C_G_MOL * v_total * d_solar * 3600.0)

    detention_time_ratio = co2_transfer_rate / carbon_uptake_rate
    carbon_safety_factor = (co2_transfer_rate * v_contactor) / (carbon_uptake_rate * v_total)
    carbon_demand_to_supply_ratio = 1.0 / carbon_safety_factor

    return (
        quantities(
            {
                "main_loop_velocity": (main_loop_velocity, "m/s"),
                "main_loop_turnover_time": (main_loop_turnover_time, "s"),
                "sidestream_turnover_time": (sidestream_turnover_time, "s"),
                "contactor_residence_time": (contactor_residence_time, "s"),
                "sidestream_volume_fraction_per_min": (sidestream_volume_fraction_per_min, "1/min"),
                "co2_saturation_concentration": (c_sat, "mol/m**3"),
                "co2_driving_force": (driving_force, "mol/m**3"),
                "co2_transfer_rate": (co2_transfer_rate, "mol/(m**3*s)"),
                "carbon_uptake_rate": (carbon_uptake_rate, "mol/(m**3*s)"),
                "detention_time_ratio": (detention_time_ratio, "1"),
                "carbon_safety_factor": (carbon_safety_factor, "1"),
                "carbon_demand_to_supply_ratio": (carbon_demand_to_supply_ratio, "1"),
            }
        ),
        NumericalDiagnostics(converged=True),
        ValidityPoint(carbon_demand_to_supply_ratio, 1.0, "1", ASSUMPTIONS_HINT),
    )
