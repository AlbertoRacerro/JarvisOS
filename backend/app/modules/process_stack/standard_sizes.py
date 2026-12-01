"""Standard pipe size snapping and pump-system operating point evaluators (spec 404).

Screening fidelity: deterministic reuse of ``fluids`` pipe schedule tables and
Darcy-Weisbach friction, refusing instead of extrapolating outside schedule or
pump-curve data.
"""

from __future__ import annotations

import math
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
    descriptor_version,
    evaluate_card,
    import_availability,
    option,
    quantities,
    required_inputs,
)
from app.modules.process_stack.correlations import (
    CARD_CHECKS,
    MAX_RELATIVE_ROUGHNESS,
    TURBULENT_RE_MIN,
    _pipe_validity,
    _positive,
    darcy_pipe_pressure_drop,
)

STANDARD_PIPE_EVALUATOR_ID: Final = "fluids.standard_pipe_size"
PUMP_EVALUATOR_ID: Final = "pumps.operating_point"
PIPE_SCHEDULES: Final = ("40", "80", "10S", "40S", "PVCD2665", "S40F441SI", "DR21D2241")
GRAVITY: Final = 9.80665
BISECTION_REL_TOL: Final = 1e-9
BISECTION_MAX_ITER: Final = 200


class StandardPipeSizeEvaluator:
    """Snap a requested inner diameter to the nearest standard pipe size and rerun Darcy Δp."""

    def descriptor(self) -> EvaluatorDescriptor:
        return EvaluatorDescriptor(
            evaluator_id=STANDARD_PIPE_EVALUATOR_ID,
            backend_kind="specialist",
            backend_name="fluids",
            backend_version=descriptor_version("fluids"),
            fidelity="screening",
            capabilities=("standard_pipe_size", "darcy_weisbach"),
            required_checks=CARD_CHECKS,
        )

    def availability(self) -> EvaluatorAvailability:
        return import_availability(STANDARD_PIPE_EVALUATOR_ID, "fluids", lambda: descriptor_version("fluids"))

    def evaluate(self, request: EvaluationRequest) -> EvaluationResult:
        return evaluate_card(self, request, lambda: _standard_pipe(request))


class PumpOperatingPointEvaluator:
    """Intersect a 3-point quadratic pump curve with a Darcy-Weisbach system curve."""

    def descriptor(self) -> EvaluatorDescriptor:
        return EvaluatorDescriptor(
            evaluator_id=PUMP_EVALUATOR_ID,
            backend_kind="specialist",
            backend_name="fluids",
            backend_version=descriptor_version("fluids"),
            fidelity="screening",
            capabilities=("pump_operating_point", "darcy_weisbach"),
            required_checks=CARD_CHECKS,
        )

    def availability(self) -> EvaluatorAvailability:
        return import_availability(PUMP_EVALUATOR_ID, "fluids", lambda: descriptor_version("fluids"))

    def evaluate(self, request: EvaluationRequest) -> EvaluationResult:
        return evaluate_card(self, request, lambda: _pump_operating_point(request))


def _standard_pipe(request: EvaluationRequest) -> tuple[tuple[NamedQuantity, ...], NumericalDiagnostics, ValidityPoint]:
    from fluids.piping import nearest_pipe

    schedule = option(request, "schedule", PIPE_SCHEDULES, "40")
    x = required_inputs(request, {
        "inner_diameter": "m",
        "flow_rate": "m**3/s",
        "density": "kg/m3",
        "dynamic_viscosity": "Pa*s",
        "length": "m",
        "roughness": "m",
    })
    _positive({
        "inner_diameter": x["inner_diameter"],
        "flow_rate": x["flow_rate"],
        "density": x["density"],
        "dynamic_viscosity": x["dynamic_viscosity"],
        "length": x["length"],
    })
    if x["roughness"] < 0.0:
        raise EvaluationRefusal("invalid_input", "input_negative", "roughness must be non-negative")

    try:
        nominal, snapped_id, snapped_od, wall_t = nearest_pipe(Di=x["inner_diameter"], schedule=schedule)
    except ValueError as exc:
        raise EvaluationRefusal(
            "outside_validity_domain",
            "above_largest_standard_size",
            f"inner_diameter={x['inner_diameter']:.6g} m exceeds largest size in schedule {schedule}",
        ) from exc

    req_d = x["inner_diameter"]
    snap_d = float(snapped_id)
    req_v = x["flow_rate"] / (math.pi * req_d * req_d / 4.0)
    snap_v = x["flow_rate"] / (math.pi * snap_d * snap_d / 4.0)

    _req_re, _req_f, req_dp = darcy_pipe_pressure_drop(
        density=x["density"],
        dynamic_viscosity=x["dynamic_viscosity"],
        velocity=req_v,
        diameter=req_d,
        length=x["length"],
        roughness=x["roughness"],
    )
    snap_re, _snap_f, snap_dp = darcy_pipe_pressure_drop(
        density=x["density"],
        dynamic_viscosity=x["dynamic_viscosity"],
        velocity=snap_v,
        diameter=snap_d,
        length=x["length"],
        roughness=x["roughness"],
    )
    return quantities({
        "nominal_size": (float(nominal), "1"),
        "snapped_inner_diameter": (snap_d, "m"),
        "snapped_outer_diameter": (float(snapped_od), "m"),
        "wall_thickness": (float(wall_t), "m"),
        "requested_velocity": (req_v, "m/s"),
        "snapped_velocity": (snap_v, "m/s"),
        "requested_pressure_drop": (req_dp, "Pa"),
        "snapped_pressure_drop": (snap_dp, "Pa"),
        "pressure_drop_ratio": (snap_dp / req_dp, "1"),
    }), NumericalDiagnostics(converged=True), _pipe_validity(snap_re)


def _fit_pump_quadratic(
    q1: float, h1: float, q2: float, h2: float, q3: float, h3: float
) -> tuple[float, float, float]:
    """Fit H(Q) = a*Q^2 + b*Q + c through three points; refuse invalid or rising curves."""
    if not (0.0 <= q1 < q2 < q3):
        raise EvaluationRefusal("invalid_input", "invalid_pump_curve", "pump flows must satisfy 0 <= Q1 < Q2 < Q3")
    if h1 <= 0.0:
        raise EvaluationRefusal("invalid_input", "invalid_pump_curve", "pump head at Q1 must be positive")
    d01 = (h2 - h1) / (q2 - q1)
    d12 = (h3 - h2) / (q3 - q2)
    a = (d12 - d01) / (q3 - q1)
    b = d01 - a * (q1 + q2)
    c = h1 - a * q1 * q1 - b * q1
    if 2.0 * a * q1 + b > 0.0 or 2.0 * a * q3 + b > 0.0:
        raise EvaluationRefusal(
            "invalid_input", "invalid_pump_curve", "fitted pump head must be non-increasing on [Q1, Q3]"
        )
    return a, b, c


def _pump_operating_point(
    request: EvaluationRequest,
) -> tuple[tuple[NamedQuantity, ...], NumericalDiagnostics, ValidityPoint]:
    from fluids.core import Reynolds
    from fluids.friction import LAMINAR_TRANSITION_PIPE, friction_factor

    if request.backend_options:
        unknown = sorted(request.backend_options)
        raise EvaluationRefusal("unsupported_request", "option_unsupported", f"unsupported options {unknown}")

    x = required_inputs(request, {
        "pump_flow_1": "m**3/s",
        "pump_head_1": "m",
        "pump_flow_2": "m**3/s",
        "pump_head_2": "m",
        "pump_flow_3": "m**3/s",
        "pump_head_3": "m",
        "static_head": "m",
        "minor_loss_coefficient": "1",
        "diameter": "m",
        "length": "m",
        "roughness": "m",
        "density": "kg/m3",
        "dynamic_viscosity": "Pa*s",
        "pump_efficiency": "percent",
    })
    _positive({
        "diameter": x["diameter"],
        "length": x["length"],
        "density": x["density"],
        "dynamic_viscosity": x["dynamic_viscosity"],
    })
    if x["minor_loss_coefficient"] < 0.0 or x["roughness"] < 0.0:
        raise EvaluationRefusal(
            "invalid_input", "input_negative", "minor_loss_coefficient and roughness must be non-negative"
        )
    if not (0.0 < x["pump_efficiency"] <= 100.0):
        raise EvaluationRefusal("invalid_input", "invalid_efficiency", "pump_efficiency must be in (0, 100]")

    diameter = x["diameter"]
    relative_roughness = x["roughness"] / diameter
    if relative_roughness > MAX_RELATIVE_ROUGHNESS:
        raise EvaluationRefusal(
            "outside_validity_domain",
            "relative_roughness_range",
            f"e/D={relative_roughness:.6g} > {MAX_RELATIVE_ROUGHNESS}",
        )

    q1, q2, q3 = x["pump_flow_1"], x["pump_flow_2"], x["pump_flow_3"]
    a, b, c = _fit_pump_quadratic(q1, x["pump_head_1"], q2, x["pump_head_2"], q3, x["pump_head_3"])
    area = math.pi * diameter * diameter / 4.0

    def h_pump(flow: float) -> float:
        return a * flow * flow + b * flow + c

    def system_point(flow: float) -> tuple[float, float, float, float]:
        if flow == 0.0:
            return 0.0, 0.0, 0.0, x["static_head"]
        velocity = flow / area
        reynolds = float(Reynolds(V=velocity, D=diameter, rho=x["density"], mu=x["dynamic_viscosity"]))
        darcy = float(friction_factor(Re=reynolds, eD=relative_roughness, Method="Clamond"))
        head = x["static_head"] + (
            darcy * x["length"] / diameter + x["minor_loss_coefficient"]
        ) * velocity * velocity / (2.0 * GRAVITY)
        return velocity, reynolds, darcy, head

    if h_pump(q1) - system_point(q1)[3] <= 0.0:
        raise EvaluationRefusal(
            "outside_validity_domain",
            "no_flow_static_head",
            f"system head at Q1={q1:.6g} m3/s is not below pump head",
        )
    if h_pump(q3) - system_point(q3)[3] > 0.0:
        raise EvaluationRefusal(
            "outside_validity_domain",
            "beyond_pump_curve_data",
            f"pump head exceeds system head at Q3={q3:.6g} m3/s",
        )

    lo, hi = q1, q3
    iterations = 0
    for step in range(1, BISECTION_MAX_ITER + 1):
        iterations = step
        mid = 0.5 * (lo + hi)
        if (mid > 0.0 and (hi - lo) <= BISECTION_REL_TOL * mid) or (hi - lo) <= 1e-15:
            break
        if h_pump(mid) - system_point(mid)[3] > 0.0:
            lo = mid
        else:
            hi = mid

    q_op = 0.5 * (lo + hi)
    v_op, re_op, f_op, h_sys_op = system_point(q_op)
    h_pump_op = h_pump(q_op)

    if LAMINAR_TRANSITION_PIPE <= re_op < TURBULENT_RE_MIN:
        raise EvaluationRefusal(
            "outside_validity_domain",
            "transitional_regime",
            f"Re={re_op:.6g} is between laminar and turbulent correlations",
        )

    h_op = h_pump_op
    hydraulic_power = x["density"] * GRAVITY * q_op * h_op
    shaft_power = hydraulic_power / (x["pump_efficiency"] / 100.0)

    return (
        quantities({
            "operating_flow_rate": (q_op, "m**3/s"),
            "operating_head": (h_op, "m"),
            "velocity": (v_op, "m/s"),
            "reynolds_number": (re_op, "1"),
            "darcy_friction_factor": (f_op, "1"),
            "hydraulic_power": (hydraulic_power, "W"),
            "shaft_power": (shaft_power, "W"),
        }),
        NumericalDiagnostics(
            converged=True,
            iterations=iterations,
            final_residual=abs(h_pump_op - h_sys_op),
        ),
        _pipe_validity(re_op),
    )
