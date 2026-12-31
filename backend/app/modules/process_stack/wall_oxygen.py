"""Gas-permeable wall oxygen transfer and lumped steady-state balance (in-house screening card).

Lumped steady-state dissolved oxygen balance d[O2]/dt = R_O2 - kLa_wall * ([O2] - C*) = 0,
reusing ``axial_oxygen.steady_state_concentration`` for the steady-state asymptote C* + R_O2 / kLa_wall.
Exceeding ``max_saturation_fraction`` is a design outcome reported by the validity point, not a refusal.
"""

from __future__ import annotations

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
from app.modules.photobioreactor.axial_oxygen import steady_state_concentration
from app.modules.process_stack._common import (
    EvaluationRefusal,
    ValidityPoint,
    evaluate_card,
    quantities,
    required_inputs,
)

EVALUATOR_ID: Final = "bioprocess.wall_oxygen_transfer"
MODEL_VERSION: Final = "1.0"
CARD_CHECKS: Final = ("VALIDITY_RANGE", "FINITE_OUTPUTS")
ASSUMPTIONS_HINT: Final = (
    "Well-mixed liquid phase, steady-state O2 balance, constant K_L and R_O2, uniform C*."
)

STRICTLY_POSITIVE_INPUTS: Final = (
    "wall_mass_transfer_coeff",
    "wall_area",
    "reactor_volume",
    "control_kla",
    "oxygen_production_rate",
    "saturation_concentration",
)


class WallOxygenTransferEvaluator:
    """Lumped steady-state oxygen balance and wall-area sizing for a gas-permeable reactor wall."""

    def descriptor(self) -> EvaluatorDescriptor:
        return EvaluatorDescriptor(
            evaluator_id=EVALUATOR_ID,
            backend_kind="specialist",
            backend_name="wall_oxygen",
            backend_version=MODEL_VERSION,
            fidelity="screening",
            capabilities=("wall_oxygen_transfer", "lumped_oxygen_balance"),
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
        return evaluate_card(self, request, lambda: _wall_oxygen(request))


def _wall_oxygen(
    request: EvaluationRequest,
) -> tuple[tuple[NamedQuantity, ...], NumericalDiagnostics, ValidityPoint]:
    x = required_inputs(
        request,
        {
            "wall_mass_transfer_coeff": "m/s",
            "wall_area": "m**2",
            "reactor_volume": "m**3",
            "control_kla": "1/s",
            "oxygen_production_rate": "mol/(m**3*s)",
            "saturation_concentration": "mol/m**3",
            "max_saturation_fraction": "1",
        },
    )
    bad_pos = sorted(name for name in STRICTLY_POSITIVE_INPUTS if x[name] <= 0.0)
    if bad_pos:
        raise EvaluationRefusal("invalid_input", "input_non_positive", f"must be positive: {bad_pos}")
    f_max = x["max_saturation_fraction"]
    if f_max <= 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "max_saturation_fraction_invalid",
            "max_saturation_fraction must be greater than 1",
        )

    k_l = x["wall_mass_transfer_coeff"]
    a_wall = x["wall_area"]
    volume = x["reactor_volume"]
    k_la_ctrl = x["control_kla"]
    r_o2 = x["oxygen_production_rate"]
    c_sat = x["saturation_concentration"]

    specific_area = a_wall / volume
    wall_kla = k_l * specific_area
    wall_kla_per_min = wall_kla * 60.0
    kla_ratio = wall_kla / k_la_ctrl

    c_ss = steady_state_concentration(r_o2_mol_m3_s=r_o2, k_la_wall_s=wall_kla, c_sat_mol_m3=c_sat)
    f_ss = c_ss / c_sat
    c_ctrl = steady_state_concentration(r_o2_mol_m3_s=r_o2, k_la_wall_s=k_la_ctrl, c_sat_mol_m3=c_sat)
    f_ctrl = c_ctrl / c_sat
    c_ratio = c_ss / c_ctrl
    excess_ratio = k_la_ctrl / wall_kla
    # cap: physics formula for maximum allowable oxygen production rate (not a cap; test_no_new_caps matches 'max' in r_max/f_max)
    r_max = wall_kla * (f_max - 1.0) * c_sat
    a_req = r_o2 / (k_l * (f_max - 1.0) * c_sat)

    return (
        quantities(
            {
                "specific_interfacial_area": (specific_area, "1/m"),
                "wall_kla": (wall_kla, "1/s"),
                "wall_kla_per_min": (wall_kla_per_min, "1/min"),
                "kla_ratio": (kla_ratio, "1"),
                "steady_state_oxygen_concentration": (c_ss, "mol/m**3"),
                "steady_state_saturation_fraction": (f_ss, "1"),
                "control_steady_state_concentration": (c_ctrl, "mol/m**3"),
                "control_steady_state_saturation_fraction": (f_ctrl, "1"),
                "steady_state_oxygen_ratio": (c_ratio, "1"),
                "excess_oxygen_ratio": (excess_ratio, "1"),
                "max_allowable_oxygen_production": (r_max, "mol/(m**3*s)"),
                "required_specific_area": (a_req, "1/m"),
            }
        ),
        NumericalDiagnostics(converged=True),
        ValidityPoint(f_ss, f_max, "1", ASSUMPTIONS_HINT),
    )
