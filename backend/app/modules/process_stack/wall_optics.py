"""Transparent wall PAR transmittance, exponential fouling loss, and cleaning recovery (screening card).

Reuses ``bio_models.slab.wall_transmission_factor`` for the exponential fouling curve
``T_fouled = T_0 * (f_min + (1 - f_min) * exp(-k_f * t))`` and computes post-cleaning recovery
``T_clean = T_fouled + r_clean * (T_0 - T_fouled)``, permanent transmission loss, and delivered PAR
fluxes. Post-cleaning transmittance below ``min_acceptable_transmittance`` is a design outcome
reported by the validity point, not a refusal.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

from app.modules.bio_models.slab import wall_transmission_factor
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

EVALUATOR_ID: Final = "optics.wall_transmittance_fouling"
MODEL_VERSION: Final = "1.0"
CARD_CHECKS: Final = ("VALIDITY_RANGE", "FINITE_OUTPUTS")
SECONDS_PER_DAY: Final = 86400.0
ASSUMPTIONS_HINT: Final = (
    "Uniform normal-incidence PAR, single-exponential wall fouling toward asymptotic floor f_min, "
    "constant cleaning recovery fraction r_clean, no wavelength-band dispersion."
)


class WallOpticsFoulingEvaluator:
    """Transparent wall transmittance, fouling attenuation, cleaning recovery, and delivered PAR."""

    def descriptor(self) -> EvaluatorDescriptor:
        return EvaluatorDescriptor(
            evaluator_id=EVALUATOR_ID,
            backend_kind="specialist",
            backend_name="wall_optics",
            backend_version=MODEL_VERSION,
            fidelity="screening",
            capabilities=("wall_transmittance_fouling", "par_wall_attenuation"),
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
        return evaluate_card(self, request, lambda: _wall_optics(request))


def _wall_optics(
    request: EvaluationRequest,
) -> tuple[tuple[NamedQuantity, ...], NumericalDiagnostics, ValidityPoint]:
    x = required_inputs(
        request,
        {
            "incident_par": "umol/(m**2*s)",
            "virgin_transmittance": "1",
            "exposure_days": "d",
            "fouling_rate": "1/d",
            "fouling_floor": "1",
            "cleaning_recovery_fraction": "1",
            "min_acceptable_transmittance": "1",
        },
    )

    i_0 = x["incident_par"]
    if i_0 <= 0.0:
        raise EvaluationRefusal("invalid_input", "incident_par_invalid", "incident_par must be positive")

    t_0 = x["virgin_transmittance"]
    if t_0 <= 0.0 or t_0 > 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "virgin_transmittance_invalid",
            "virgin_transmittance must be in (0, 1]",
        )

    exposure_days = x["exposure_days"]
    if exposure_days < 0.0:
        raise EvaluationRefusal("invalid_input", "exposure_days_invalid", "exposure_days must be non-negative")

    fouling_rate = x["fouling_rate"]
    if fouling_rate < 0.0:
        raise EvaluationRefusal("invalid_input", "fouling_rate_invalid", "fouling_rate must be non-negative")

    f_min = x["fouling_floor"]
    if f_min < 0.0 or f_min > 1.0:
        raise EvaluationRefusal("invalid_input", "fouling_floor_invalid", "fouling_floor must be in [0, 1]")

    r_clean = x["cleaning_recovery_fraction"]
    if r_clean < 0.0 or r_clean > 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "cleaning_recovery_fraction_invalid",
            "cleaning_recovery_fraction must be in [0, 1]",
        )

    t_min = x["min_acceptable_transmittance"]
    if t_min <= 0.0 or t_min > 1.0:
        raise EvaluationRefusal(
            "invalid_input",
            "min_acceptable_transmittance_invalid",
            "min_acceptable_transmittance must be in (0, 1]",
        )

    elapsed_s = exposure_days * SECONDS_PER_DAY
    fouling_rate_1_s = fouling_rate / SECONDS_PER_DAY
    fouled_transmittance = wall_transmission_factor(
        elapsed_s=elapsed_s,
        base_transmittance=t_0,
        fouling_rate_1_s=fouling_rate_1_s,
        fouling_floor=f_min,
    )
    fouled_transmission_loss = t_0 - fouled_transmittance
    fouled_relative_loss = fouled_transmission_loss / t_0
    post_cleaning_transmittance = fouled_transmittance + r_clean * fouled_transmission_loss
    permanent_transmission_loss = t_0 - post_cleaning_transmittance
    permanent_relative_loss = permanent_transmission_loss / t_0

    virgin_delivered_par = i_0 * t_0
    fouled_delivered_par = i_0 * fouled_transmittance
    post_cleaning_delivered_par = i_0 * post_cleaning_transmittance
    cleaning_par_recovery = i_0 * (post_cleaning_transmittance - fouled_transmittance)
    permanent_par_loss = i_0 * permanent_transmission_loss

    transmittance_deficit_ratio = (
        t_min / post_cleaning_transmittance if post_cleaning_transmittance > 0.0 else 1e9
    )

    return (
        quantities(
            {
                "fouled_transmittance": (fouled_transmittance, "1"),
                "fouled_transmission_loss": (fouled_transmission_loss, "1"),
                "fouled_relative_loss": (fouled_relative_loss, "1"),
                "post_cleaning_transmittance": (post_cleaning_transmittance, "1"),
                "permanent_transmission_loss": (permanent_transmission_loss, "1"),
                "permanent_relative_loss": (permanent_relative_loss, "1"),
                "virgin_delivered_par": (virgin_delivered_par, "umol/(m**2*s)"),
                "fouled_delivered_par": (fouled_delivered_par, "umol/(m**2*s)"),
                "post_cleaning_delivered_par": (post_cleaning_delivered_par, "umol/(m**2*s)"),
                "cleaning_par_recovery": (cleaning_par_recovery, "umol/(m**2*s)"),
                "permanent_par_loss": (permanent_par_loss, "umol/(m**2*s)"),
            }
        ),
        NumericalDiagnostics(converged=True),
        ValidityPoint(transmittance_deficit_ratio, 1.0, "1", ASSUMPTIONS_HINT),
    )
