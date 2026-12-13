from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

from pint import DimensionalityError, UndefinedUnitError
from pydantic import BaseModel, ConfigDict, Field

from app.modules.process_kernel.errors import ProcessKernelError
from app.modules.process_kernel.units import parse_unit_token, unit_registry

EXPECTED_ORGANISM_LIMITS: tuple[str, ...] = (
    "dissolved_oxygen",
    "wall_shear_stress",
    "ph",
    "salinity",
)

ORGANISM_LIMIT_MISSING_MESSAGE = "limit not entered: tolerance not checked"

PH_ALLOWED_UNITS: frozenset[str] = frozenset({"pH", "1", "dimensionless"})

SALINITY_UNIT_FACTORS: dict[str, float] = {
    "g/kg": 1.0,
    "kg/m^3": 1.0,
    "g/L": 1.0,
    "psu": 1.0,
    "permille": 1.0,
    "‰": 1.0,
    "mg/L": 1e-3,
    "%": 10.0,
}

CATALOGUE_CANONICAL_UNITS: dict[str, str] = {
    "temperature": "K",
    "ph": "pH",
    "salinity": "g/kg",
    "pressure": "Pa",
    "mass_flow": "kg/s",
    "vapor_fraction": "1",
    "dissolved_oxygen": "kg/m^3",
    "wall_shear_stress": "Pa",
}


class QuantityLimitValidationError(ValueError):
    """Raised when a quantity limit definition fails validation."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class QuantityLimitInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: float | None = None
    max: float | None = None
    inclusive_min: bool = True
    inclusive_max: bool = True
    unit: str = Field(min_length=1, max_length=128)
    source: str | None = Field(default=None, max_length=500)
    basis_ref: dict[str, Any] | None = None
    conditions: str = Field(default="", max_length=1000)


class QuantityLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: float | None = None
    max: float | None = None
    inclusive_min: bool = True
    inclusive_max: bool = True
    unit: str
    canonical_min: float | None = None
    canonical_max: float | None = None
    canonical_unit: str
    source: str | None = None
    basis_ref: dict[str, Any] | None = None
    conditions: str = ""


class LimitCheckRead(BaseModel):
    scope: Literal["unit", "stream", "organism_card"]
    object_id: str
    object_tag: str
    quantity: str
    verdict: Literal["within", "exceeded", "missing", "not_evaluated"]
    ui_tone: Literal["ok", "warning", "danger", "neutral"]
    message: str
    limit: dict[str, Any] | None = None
    observed_min: float | None = None
    observed_max: float | None = None
    observed_unit: str | None = None
    peak_time_s: float | None = None
    fraction_outside: float | None = None
    reason: str | None = None


def _require_finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise QuantityLimitValidationError("quantity_limit_invalid", f"{label} must be a finite number.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise QuantityLimitValidationError("quantity_limit_invalid", f"{label} must be finite.")
    return numeric


def _convert_bound(quantity: str, value: float, unit: str) -> tuple[float, str]:
    registry = unit_registry()
    if quantity == "temperature":
        try:
            converted = registry.Quantity(value, unit).to("K")
        except (UndefinedUnitError, DimensionalityError, ValueError, TypeError) as exc:
            raise QuantityLimitValidationError(
                "quantity_limit_unit_invalid",
                f"Invalid temperature unit '{unit}': {exc}",
            ) from exc
        return float(converted.magnitude), "K"

    if quantity == "ph":
        if unit not in PH_ALLOWED_UNITS:
            raise QuantityLimitValidationError(
                "quantity_limit_unit_invalid",
                f"Invalid pH unit '{unit}'; allowed: {sorted(PH_ALLOWED_UNITS)}.",
            )
        return float(value), "pH"

    if quantity == "salinity":
        factor = SALINITY_UNIT_FACTORS.get(unit)
        if factor is None:
            raise QuantityLimitValidationError(
                "quantity_limit_unit_invalid",
                f"Invalid salinity unit '{unit}'; allowed: {sorted(SALINITY_UNIT_FACTORS)}.",
            )
        return float(value) * factor, "g/kg"

    if quantity in CATALOGUE_CANONICAL_UNITS:
        canonical_unit = CATALOGUE_CANONICAL_UNITS[quantity]
        try:
            src_token = parse_unit_token(unit)
            dst_token = parse_unit_token(canonical_unit)
            converted = registry.Quantity(value, src_token).to(dst_token)
        except (ProcessKernelError, UndefinedUnitError, DimensionalityError, ValueError, TypeError) as exc:
            raise QuantityLimitValidationError(
                "quantity_limit_unit_invalid",
                f"Unit '{unit}' is incompatible with {quantity} ({canonical_unit}): {exc}",
            ) from exc
        return float(converted.magnitude), canonical_unit

    try:
        src_token = parse_unit_token(unit)
        base_q = registry.Quantity(value, src_token).to_base_units()
    except (ProcessKernelError, UndefinedUnitError, ValueError, TypeError) as exc:
        raise QuantityLimitValidationError(
            "quantity_limit_unit_invalid",
            f"Unknown unit '{unit}' for quantity '{quantity}': {exc}",
        ) from exc
    return float(base_q.magnitude), str(base_q.units)


def validate_quantity_limit(quantity: str, raw: QuantityLimitInput | QuantityLimit | dict[str, Any]) -> QuantityLimit:
    """Validate and canonicalize a quantity limit definition."""
    if not isinstance(quantity, str) or not quantity.strip() or quantity != quantity.strip():
        raise QuantityLimitValidationError("quantity_limit_invalid", "Quantity key must be a non-empty trimmed string.")

    if isinstance(raw, QuantityLimit):
        data = raw.model_dump(exclude={"canonical_min", "canonical_max", "canonical_unit"})
    elif isinstance(raw, QuantityLimitInput):
        data = raw.model_dump()
    elif isinstance(raw, dict):
        allowed_keys = set(QuantityLimitInput.model_fields) | {"canonical_min", "canonical_max", "canonical_unit"}
        unknown = set(raw) - allowed_keys
        if unknown:
            raise QuantityLimitValidationError(
                "quantity_limit_invalid",
                f"Unexpected fields in quantity limit: {sorted(unknown)}.",
            )
        data = {k: v for k, v in raw.items() if k in QuantityLimitInput.model_fields}
    else:
        raise QuantityLimitValidationError("quantity_limit_invalid", "Quantity limit must be an object.")

    raw_min = data.get("min")
    raw_max = data.get("max")
    if raw_min is None and raw_max is None:
        raise QuantityLimitValidationError(
            "quantity_limit_invalid",
            "At least one of min or max must be provided.",
        )

    min_val = _require_finite_number(raw_min, "min") if raw_min is not None else None
    max_val = _require_finite_number(raw_max, "max") if raw_max is not None else None

    inclusive_min = bool(data.get("inclusive_min", True))
    inclusive_max = bool(data.get("inclusive_max", True))

    if min_val is not None and max_val is not None:
        if min_val > max_val:
            raise QuantityLimitValidationError(
                "quantity_limit_invalid",
                "Minimum bound must not exceed maximum bound.",
            )
        if min_val == max_val and (not inclusive_min or not inclusive_max):
            raise QuantityLimitValidationError(
                "quantity_limit_invalid",
                "When min equals max, both inclusive_min and inclusive_max must be True.",
            )

    raw_unit = data.get("unit")
    if not isinstance(raw_unit, str) or not raw_unit.strip() or raw_unit != raw_unit.strip():
        raise QuantityLimitValidationError("quantity_limit_unit_invalid", "Unit must be a non-empty trimmed string.")
    unit = raw_unit

    canonical_min: float | None = None
    canonical_max: float | None = None
    canonical_unit = ""
    if min_val is not None:
        canonical_min, canonical_unit = _convert_bound(quantity, min_val, unit)
        if not math.isfinite(canonical_min):
            raise QuantityLimitValidationError("quantity_limit_invalid", "Canonical min bound must be finite.")
    if max_val is not None:
        canonical_max, canonical_unit = _convert_bound(quantity, max_val, unit)
        if not math.isfinite(canonical_max):
            raise QuantityLimitValidationError("quantity_limit_invalid", "Canonical max bound must be finite.")

    source = data.get("source")
    if source is not None and not isinstance(source, str):
        raise QuantityLimitValidationError("quantity_limit_invalid", "source must be a string or null.")
    basis_ref = data.get("basis_ref")
    if basis_ref is not None and not isinstance(basis_ref, dict):
        raise QuantityLimitValidationError("quantity_limit_invalid", "basis_ref must be an object or null.")
    conditions = data.get("conditions", "")
    if conditions is None:
        conditions = ""
    if not isinstance(conditions, str):
        raise QuantityLimitValidationError("quantity_limit_invalid", "conditions must be a string.")

    return QuantityLimit(
        min=min_val,
        max=max_val,
        inclusive_min=inclusive_min,
        inclusive_max=inclusive_max,
        unit=unit,
        canonical_min=canonical_min,
        canonical_max=canonical_max,
        canonical_unit=canonical_unit,
        source=source,
        basis_ref=basis_ref,
        conditions=conditions,
    )


def _check_point(
    value: float,
    cmin: float | None,
    cmax: float | None,
    inc_min: bool,
    inc_max: bool,
) -> tuple[bool, float]:
    """Return (is_outside, violation_magnitude)."""
    if cmin is not None:
        if inc_min and value < cmin:
            return True, cmin - value
        if not inc_min and value <= cmin:
            return True, max(0.0, cmin - value)
    if cmax is not None:
        if inc_max and value > cmax:
            return True, value - cmax
        if not inc_max and value >= cmax:
            return True, max(0.0, value - cmax)
    return False, 0.0


def evaluate_quantity_limit(
    quantity: str,
    limit: QuantityLimit | dict[str, Any] | None,
    values: float | Sequence[float] | None,
    *,
    times_s: Sequence[float] | None = None,
    scope: Literal["unit", "stream", "organism_card"],
    object_id: str,
    object_tag: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """Evaluate a quantity limit against a scalar value or time series."""
    if limit is None:
        if scope == "organism_card" and quantity in EXPECTED_ORGANISM_LIMITS:
            return LimitCheckRead(
                scope=scope,
                object_id=object_id,
                object_tag=object_tag,
                quantity=quantity,
                verdict="missing",
                ui_tone="danger",
                message=ORGANISM_LIMIT_MISSING_MESSAGE,
                limit=None,
                reason=reason or "Organism tolerance limit not entered",
            ).model_dump()
        return LimitCheckRead(
            scope=scope,
            object_id=object_id,
            object_tag=object_tag,
            quantity=quantity,
            verdict="not_evaluated",
            ui_tone="neutral",
            message=reason or "Not evaluated",
            limit=None,
            reason=reason or "No limit configured",
        ).model_dump()

    validated = limit if isinstance(limit, QuantityLimit) else validate_quantity_limit(quantity, limit)
    limit_dict = validated.model_dump()
    canonical_unit = validated.canonical_unit

    if reason is not None:
        return LimitCheckRead(
            scope=scope,
            object_id=object_id,
            object_tag=object_tag,
            quantity=quantity,
            verdict="not_evaluated",
            ui_tone="neutral",
            message=f"Not evaluated: {reason}",
            limit=limit_dict,
            observed_unit=canonical_unit,
            reason=reason,
        ).model_dump()

    if values is None:
        msg_reason = "No computed values available"
        return LimitCheckRead(
            scope=scope,
            object_id=object_id,
            object_tag=object_tag,
            quantity=quantity,
            verdict="not_evaluated",
            ui_tone="neutral",
            message=f"Not evaluated: {msg_reason}",
            limit=limit_dict,
            observed_unit=canonical_unit,
            reason=msg_reason,
        ).model_dump()

    if isinstance(values, (int, float)) and not isinstance(values, bool):
        series = [float(values)]
    else:
        series = [float(v) for v in values]  # type: ignore[union-attr]

    if not series or any(not math.isfinite(v) for v in series):
        msg_reason = "No finite computed values available"
        return LimitCheckRead(
            scope=scope,
            object_id=object_id,
            object_tag=object_tag,
            quantity=quantity,
            verdict="not_evaluated",
            ui_tone="neutral",
            message=f"Not evaluated: {msg_reason}",
            limit=limit_dict,
            observed_unit=canonical_unit,
            reason=msg_reason,
        ).model_dump()

    obs_min = min(series)
    obs_max = max(series)

    cmin = validated.canonical_min
    cmax = validated.canonical_max
    inc_min = validated.inclusive_min
    inc_max = validated.inclusive_max

    point_checks = [_check_point(v, cmin, cmax, inc_min, inc_max) for v in series]
    any_outside = any(flag for flag, _ in point_checks)

    peak_time_s: float | None = None
    fraction_outside: float | None = None

    if times_s is not None:
        if len(times_s) != len(series):
            raise ValueError("times_s must have the same length as values")
        t_list = [float(t) for t in times_s]
        if any(not math.isfinite(t) for t in t_list) or any(b < a for a, b in zip(t_list, t_list[1:], strict=False)):
            raise ValueError("times_s must be finite and monotonically nondecreasing")
        if any_outside:
            worst_idx = max(
                (i for i, (flag, _) in enumerate(point_checks) if flag),
                key=lambda i: (point_checks[i][1], -i),
            )
            peak_time_s = t_list[worst_idx]
        if len(series) == 1:
            fraction_outside = 1.0 if any_outside else 0.0
        else:
            total_dt = 0.0
            outside_dt = 0.0
            for idx in range(len(t_list) - 1):
                dt = t_list[idx + 1] - t_list[idx]
                if dt <= 0.0:
                    continue
                total_dt += dt
                a, b = series[idx:idx + 2]
                # Split the linear segment at each bound; endpoints have zero duration.
                cuts = [0.0, 1.0]
                if a != b:
                    for bound in (cmin, cmax):
                        if bound is not None:
                            crossing = (bound - a) / (b - a)
                            if 0.0 < crossing < 1.0:
                                cuts.append(crossing)
                cuts.sort()
                for left, right in zip(cuts, cuts[1:], strict=False):
                    middle = a + (b - a) * (left + right) / 2.0
                    if _check_point(middle, cmin, cmax, inc_min, inc_max)[0]:
                        outside_dt += dt * (right - left)
            if total_dt > 0.0:
                fraction_outside = outside_dt / total_dt
            else:
                fraction_outside = 1.0 if any_outside else 0.0

    if any_outside:
        return LimitCheckRead(
            scope=scope,
            object_id=object_id,
            object_tag=object_tag,
            quantity=quantity,
            verdict="exceeded",
            ui_tone="warning",
            message=f"{quantity} exceeded limit on {object_tag}",
            limit=limit_dict,
            observed_min=obs_min,
            observed_max=obs_max,
            observed_unit=canonical_unit,
            peak_time_s=peak_time_s,
            fraction_outside=fraction_outside,
        ).model_dump()

    return LimitCheckRead(
        scope=scope,
        object_id=object_id,
        object_tag=object_tag,
        quantity=quantity,
        verdict="within",
        ui_tone="ok",
        message=f"{quantity} within limit on {object_tag}",
        limit=limit_dict,
        observed_min=obs_min,
        observed_max=obs_max,
        observed_unit=canonical_unit,
        peak_time_s=None,
        fraction_outside=0.0 if times_s is not None and len(times_s) == len(series) else None,
    ).model_dump()


def summarize_limit_checks(checks: Sequence[dict[str, Any]]) -> dict[str, int]:
    summary = {"within": 0, "exceeded": 0, "missing": 0, "not_evaluated": 0}
    for check in checks:
        verdict = check.get("verdict")
        if verdict in summary:
            summary[verdict] += 1
    return summary
