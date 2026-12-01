"""Pure read-only deterministic one-at-a-time parameter elasticity sweep over bench cards."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.engineering import bench_cards
from app.modules.engineering.evaluator_contracts import (
    EngineeringEvaluator,
    EvaluationRequest,
    NamedQuantity,
    OptionValue,
    Verdict,
    result_verdict,
    validate_evaluation_result,
)
from app.modules.engineering.operator_service import evaluator_registry
from app.modules.engineering.refs import EvaluationRequestRef, MaterialStateRef, Quantity

ElasticityMethod = Literal["log_log", "normalized_slope", "unavailable"]
MonotonicKind = Literal["increasing", "decreasing", "constant", "non_monotonic", "insufficient"]


class ElasticitySweepRequest(BaseModel):
    """Input contract for a deterministic one-at-a-time bench card elasticity sweep."""

    model_config = ConfigDict(extra="forbid")

    card_id: str = Field(min_length=1, max_length=128)
    sweep_parameter: str = Field(min_length=1, max_length=128)
    base_inputs: dict[str, float] = Field(default_factory=dict)
    options: dict[str, str] = Field(default_factory=dict)
    min_factor: float = 0.5
    max_factor: float = 2.0
    num_points: int = 5

    @field_validator("base_inputs", mode="before")
    @classmethod
    def _validate_base_inputs(cls, value: Any) -> dict[str, float]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("invalid_inputs: base_inputs must be an object")
        out: dict[str, float] = {}
        for name, item in value.items():
            if not isinstance(name, str) or not name:
                raise ValueError("invalid_inputs: input names must be non-empty strings")
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError(f"invalid_input: {name} must be a finite number")
            num = float(item)
            if not math.isfinite(num):
                raise ValueError(f"invalid_input: {name} must be a finite number")
            out[name] = num
        return out

    @field_validator("options", mode="before")
    @classmethod
    def _validate_options(cls, value: Any) -> dict[str, str]:
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ValueError("unknown_option: options must be an object")
        for name, item in value.items():
            if not isinstance(name, str) or not isinstance(item, str):
                raise ValueError("unknown_option: option names and values must be strings")
        return value

    @field_validator("min_factor", "max_factor", mode="before")
    @classmethod
    def _validate_factor(cls, value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("invalid_factor_bounds: factor must be a finite number")
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("invalid_factor_bounds: factor must be a finite number")
        return num

    @field_validator("num_points", mode="before")
    @classmethod
    def _validate_num_points(cls, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("invalid_num_points: num_points must be an integer")
        if value < 3 or value > 25:
            raise ValueError("invalid_num_points: num_points must be between 3 and 25")
        return value

    @model_validator(mode="after")
    def _validate_bounds(self) -> ElasticitySweepRequest:
        if not (0.05 <= self.min_factor < 1.0):
            raise ValueError("invalid_factor_bounds: min_factor must satisfy 0.05 <= min_factor < 1.0")
        if not (1.0 < self.max_factor <= 20.0):
            raise ValueError("invalid_factor_bounds: max_factor must satisfy 1.0 < max_factor <= 20.0")
        return self


class ScalingSummary(BaseModel):
    """Scaled output value relative to baseline at a target factor."""

    value: float | None = None
    ratio: float | None = None
    scaling_label: str = "n/d"


class OutputElasticity(BaseModel):
    """Elasticity and scaling summary for one numeric output."""

    output_name: str
    unit: str
    baseline_value: float
    local_elasticity: float | None = None
    method: ElasticityMethod
    at_min_factor: ScalingSummary
    at_max_factor: ScalingSummary
    monotonic: MonotonicKind


class SweepPointResult(BaseModel):
    """Single evaluated point in the elasticity sweep grid."""

    factor: float
    parameter_value: float
    is_baseline: bool
    status: str
    verdict: Verdict
    usable: bool
    outputs: dict[str, float] = Field(default_factory=dict)
    output_units: dict[str, str] = Field(default_factory=dict)
    error: str | None = None


class ElasticitySweepResponse(BaseModel):
    """Full read-only response for a parameter elasticity sweep."""

    card_id: str
    card_title: str
    evaluator_id: str
    sweep_parameter: str
    sweep_parameter_label: str
    sweep_parameter_unit: str
    baseline_value: float
    min_factor: float
    max_factor: float
    point_count: int
    usable_point_count: int
    failed_point_count: int
    min_factor_headline: str
    max_factor_headline: str
    elasticities: list[OutputElasticity]
    points: list[SweepPointResult]


def list_sweepable_cards() -> list[dict[str, Any]]:
    """Return all registered bench cards and their sweepable numeric fields and options."""
    items: list[dict[str, Any]] = []
    for card in bench_cards.CARDS:
        items.append(
            {
                "card_id": card.card_id,
                "evaluator_id": card.evaluator_id,
                "title": card.title,
                "fields": [
                    {
                        "name": f.name,
                        "label": f.label,
                        "unit": f.unit,
                        "default": f.default,
                    }
                    for f in card.fields
                ],
                "options": [
                    {
                        "name": o.name,
                        "label": o.label,
                        "choices": list(o.choices),
                        "default": o.default,
                    }
                    for o in card.options
                ],
            }
        )
    return items


def _build_factor_grid(min_factor: float, max_factor: float, num_points: int) -> list[float]:
    """Build a deterministic ascending factor grid always containing min_factor, 1.0, and max_factor."""
    if num_points <= 3:
        return [min_factor, 1.0, max_factor]

    interior_budget = num_points - 3
    lower_span = math.log(1.0 / min_factor)
    upper_span = math.log(max_factor / 1.0)
    total_span = lower_span + upper_span
    if interior_budget >= 2:
        n_lower = round(interior_budget * lower_span / total_span)
        n_lower = max(1, min(interior_budget - 1, n_lower))
    else:
        n_lower = 1 if lower_span >= upper_span else 0
    n_upper = interior_budget - n_lower

    raw_factors: list[float] = [min_factor]
    for i in range(1, n_lower + 1):
        raw_factors.append(min_factor * ((1.0 / min_factor) ** (i / (n_lower + 1))))
    raw_factors.append(1.0)
    for i in range(1, n_upper + 1):
        raw_factors.append(1.0 * ((max_factor / 1.0) ** (i / (n_upper + 1))))
    raw_factors.append(max_factor)

    deduped: list[float] = []
    for factor in sorted(raw_factors):
        if not deduped or abs(factor - deduped[-1]) > 1e-12:
            deduped.append(factor)
    return deduped


def _format_scaling_label(ratio: float | None) -> str:
    """Format a human-readable scaling label from an output ratio relative to baseline."""
    if ratio is None or not math.isfinite(ratio):
        return "n/d"
    if abs(ratio - 1.0) < 0.005:
        return "≈ invariato"
    if ratio >= 1.05:
        return f"×{ratio:.2f}"
    if 0.0 < ratio <= 0.95:
        return f"÷{(1.0 / ratio):.2f}"
    if ratio < 0.0:
        return f"×{ratio:.2f}"
    pct = (ratio - 1.0) * 100.0
    return f"{pct:+.1f}%"


def _compute_monotonic(values: list[float], baseline_value: float) -> MonotonicKind:
    """Classify monotonicity across valid ordered output values."""
    if len(values) < 2:
        return "insufficient"
    scale = max(1.0, abs(baseline_value), max(abs(v) for v in values))
    tol = 1e-12 * scale
    diffs = [values[i + 1] - values[i] for i in range(len(values) - 1)]
    if all(abs(d) <= tol for d in diffs):
        return "constant"
    if all(d >= -tol for d in diffs):
        return "increasing"
    if all(d <= tol for d in diffs):
        return "decreasing"
    return "non_monotonic"


def _evaluate_point(
    *,
    card: bench_cards.BenchCard,
    evaluator: EngineeringEvaluator,
    workspace_id: str,
    factor: float,
    param_value: float,
    inputs_map: dict[str, float],
    options_map: dict[str, OptionValue],
) -> SweepPointResult:
    """Evaluate one sweep point strictly in-memory."""
    now = datetime.now(UTC)
    point_id = uuid4().hex
    fields_by_name = {f.name: f for f in card.fields}
    named_inputs = tuple(
        NamedQuantity(
            name=name,
            value=Quantity(value=float(inputs_map[name]), unit=fields_by_name[name].unit),
        )
        for name in sorted(fields_by_name)
    )
    subject = MaterialStateRef(
        authority_owner="correlation_cards",
        object_type="material_state",
        object_id="elasticity-sweep",
        workspace_id=workspace_id,
        revision="1",
    )
    eval_req = EvaluationRequest(
        request_ref=EvaluationRequestRef(
            authority_owner="correlation_cards",
            object_type="evaluation_request",
            object_id=f"sweep-{point_id}",
            workspace_id=workspace_id,
            revision="1",
        ),
        evaluator_id=card.evaluator_id,
        subject_ref=subject,
        inputs=named_inputs,
        backend_options=dict(options_map),
        requested_at=now,
        deadline_at=now + timedelta(minutes=5),
    )

    try:
        desc = evaluator.descriptor()
        result = evaluator.evaluate(eval_req)
        validate_evaluation_result(eval_req, result)
        verdict = result_verdict(desc, result)
    except Exception as exc:  # noqa: BLE001 - honest recording of evaluator failure
        return SweepPointResult(
            factor=factor,
            parameter_value=param_value,
            is_baseline=abs(factor - 1.0) < 1e-12,
            status="failed",
            verdict="not_usable",
            usable=False,
            error=str(exc),
        )

    usable = result.status == "succeeded" and verdict != "not_usable"
    outputs: dict[str, float] = {}
    output_units: dict[str, str] = {}
    if usable:
        for item in result.outputs:
            val = float(item.value.value)
            if math.isfinite(val):
                outputs[item.name] = val
                output_units[item.name] = item.value.unit

    err_msg: str | None = None
    if result.failure is not None:
        err_msg = result.failure.message or result.failure.backend_code
    elif not usable:
        err_msg = f"verdict={verdict}"

    return SweepPointResult(
        factor=factor,
        parameter_value=param_value,
        is_baseline=abs(factor - 1.0) < 1e-12,
        status=result.status,
        verdict=verdict,
        usable=usable,
        outputs=outputs,
        output_units=output_units,
        error=err_msg,
    )


def _compute_output_elasticity(
    *,
    output_name: str,
    unit: str,
    baseline_value: float,
    baseline_point: SweepPointResult,
    points: list[SweepPointResult],
    min_factor: float,
    max_factor: float,
) -> OutputElasticity:
    """Compute local elasticity, min/max factor scaling, and monotonicity for one output."""
    valid_points = [
        p for p in points if p.usable and output_name in p.outputs and math.isfinite(p.outputs[output_name])
    ]
    lower_pts = [p for p in valid_points if p.factor < 1.0 - 1e-12]
    upper_pts = [p for p in valid_points if p.factor > 1.0 + 1e-12]
    nearest_lower = lower_pts[-1] if lower_pts else None
    nearest_upper = upper_pts[0] if upper_pts else None

    lo_pt: SweepPointResult | None = None
    hi_pt: SweepPointResult | None = None
    if nearest_lower is not None and nearest_upper is not None:
        lo_pt = nearest_lower
        hi_pt = nearest_upper
    elif nearest_lower is not None:
        lo_pt = nearest_lower
        hi_pt = baseline_point
    elif nearest_upper is not None:
        lo_pt = baseline_point
        hi_pt = nearest_upper

    local_elasticity: float | None = None
    method: ElasticityMethod = "unavailable"
    if lo_pt is not None and hi_pt is not None and hi_pt.factor > lo_pt.factor:
        y_lo = lo_pt.outputs[output_name]
        y_hi = hi_pt.outputs[output_name]
        if y_lo != 0.0 and y_hi != 0.0 and (y_lo > 0.0) == (y_hi > 0.0):
            method = "log_log"
            local_elasticity = math.log(y_hi / y_lo) / math.log(hi_pt.factor / lo_pt.factor)
        elif baseline_value != 0.0:
            method = "normalized_slope"
            local_elasticity = ((y_hi - y_lo) / baseline_value) / (hi_pt.factor - lo_pt.factor)

    def _scaling_at(target_factor: float) -> ScalingSummary:
        match = next((p for p in points if abs(p.factor - target_factor) < 1e-12), None)
        if match is None or not match.usable or output_name not in match.outputs:
            return ScalingSummary()
        val = match.outputs[output_name]
        ratio = (val / baseline_value) if baseline_value != 0.0 else None
        return ScalingSummary(
            value=val,
            ratio=ratio,
            scaling_label=_format_scaling_label(ratio),
        )

    monotonic = _compute_monotonic([p.outputs[output_name] for p in valid_points], baseline_value)
    return OutputElasticity(
        output_name=output_name,
        unit=unit,
        baseline_value=baseline_value,
        local_elasticity=local_elasticity,
        method=method,
        at_min_factor=_scaling_at(min_factor),
        at_max_factor=_scaling_at(max_factor),
        monotonic=monotonic,
    )


def _build_headline(
    sweep_parameter: str,
    factor: float,
    elasticities: list[OutputElasticity],
    *,
    is_min: bool,
) -> str:
    """Build a concise plain-Italian summary line for up to top 3 affected outputs."""
    parts: list[str] = []
    for item in elasticities:
        summary = item.at_min_factor if is_min else item.at_max_factor
        if summary.scaling_label != "n/d":
            parts.append(f"{item.output_name} {summary.scaling_label}")
        if len(parts) >= 3:
            break
    if not parts:
        return f"Con {sweep_parameter} ×{factor:.2f}: nessun punto valido disponibile"
    return f"Con {sweep_parameter} ×{factor:.2f}: {', '.join(parts)}"


def run_elasticity_sweep(
    workspace_id: str,
    request: ElasticitySweepRequest,
    *,
    registry: dict[str, EngineeringEvaluator] | None = None,
) -> ElasticitySweepResponse:
    """Execute a deterministic one-at-a-time elasticity sweep in-memory."""
    resolved_id = bench_cards.CARD_ALIASES.get(request.card_id, request.card_id)
    card = bench_cards.CARD_BY_ID.get(resolved_id)
    if card is None:
        raise ValueError(f"unknown_card: {request.card_id}")

    fields_by_name = {f.name: f for f in card.fields}
    if request.sweep_parameter not in fields_by_name:
        raise ValueError(f"unknown_parameter: {request.sweep_parameter}")

    unknown_inputs = sorted(set(request.base_inputs) - set(fields_by_name))
    if unknown_inputs:
        raise ValueError(f"invalid_inputs: unknown inputs {unknown_inputs}")

    option_by_name = {o.name: o for o in card.options}
    unknown_options = sorted(set(request.options) - set(option_by_name))
    if unknown_options:
        raise ValueError(f"unknown_option: unknown options {unknown_options}")

    merged_inputs: dict[str, float] = {f.name: float(f.default) for f in card.fields}
    merged_inputs.update(request.base_inputs)

    merged_options: dict[str, OptionValue] = {}
    for opt in card.options:
        chosen = request.options.get(opt.name, opt.default)
        if chosen not in opt.choices:
            raise ValueError(f"unknown_option: invalid choice '{chosen}' for option '{opt.name}'")
        merged_options[opt.name] = chosen

    baseline_value = merged_inputs[request.sweep_parameter]
    if baseline_value == 0.0:
        raise ValueError(f"zero_baseline_for_sweep: {request.sweep_parameter} baseline cannot be zero")

    eval_map = registry if registry is not None else evaluator_registry()
    evaluator = eval_map.get(card.evaluator_id)
    if evaluator is None:
        raise ValueError(f"evaluator_not_found: {card.evaluator_id}")

    factors = _build_factor_grid(request.min_factor, request.max_factor, request.num_points)
    points: list[SweepPointResult] = []
    for factor in factors:
        point_inputs = dict(merged_inputs)
        param_value = baseline_value * factor
        point_inputs[request.sweep_parameter] = param_value
        points.append(
            _evaluate_point(
                card=card,
                evaluator=evaluator,
                workspace_id=workspace_id,
                factor=factor,
                param_value=param_value,
                inputs_map=point_inputs,
                options_map=merged_options,
            )
        )

    baseline_point = next((p for p in points if p.is_baseline), None)
    elasticities: list[OutputElasticity] = []
    if baseline_point is not None and baseline_point.usable:
        for out_name, out_val in baseline_point.outputs.items():
            unit = baseline_point.output_units.get(out_name, "")
            elasticities.append(
                _compute_output_elasticity(
                    output_name=out_name,
                    unit=unit,
                    baseline_value=out_val,
                    baseline_point=baseline_point,
                    points=points,
                    min_factor=request.min_factor,
                    max_factor=request.max_factor,
                )
            )
        elasticities.sort(
            key=lambda item: (
                item.local_elasticity is None,
                -(abs(item.local_elasticity) if item.local_elasticity is not None else 0.0),
                item.output_name,
            )
        )

    usable_count = sum(1 for p in points if p.usable)
    failed_count = len(points) - usable_count
    sweep_field = fields_by_name[request.sweep_parameter]

    return ElasticitySweepResponse(
        card_id=card.card_id,
        card_title=card.title,
        evaluator_id=card.evaluator_id,
        sweep_parameter=request.sweep_parameter,
        sweep_parameter_label=sweep_field.label,
        sweep_parameter_unit=sweep_field.unit,
        baseline_value=baseline_value,
        min_factor=request.min_factor,
        max_factor=request.max_factor,
        point_count=len(points),
        usable_point_count=usable_count,
        failed_point_count=failed_count,
        min_factor_headline=_build_headline(
            request.sweep_parameter, request.min_factor, elasticities, is_min=True
        ),
        max_factor_headline=_build_headline(
            request.sweep_parameter, request.max_factor, elasticities, is_min=False
        ),
        elasticities=elasticities,
        points=points,
    )
