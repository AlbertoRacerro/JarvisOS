"""Strict Pydantic models and canonical property definitions for the Materials Library (spec 500)."""
from __future__ import annotations

import math
from typing import Literal

from pint.errors import PintError
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.process_kernel.units import ProcessKernelError, parse_unit_token, unit_registry

MaterialCategory = Literal["mechanical", "optical", "permeability", "cost", "custom"]
MaterialFamily = Literal["polymer", "glass", "metal", "composite", "other"]
MaterialFilledBy = Literal["seed", "user", "assistant"]

MISSING_DATA_LABEL = "manca il dato"
ASSISTANT_PROVENANCE_BADGE: Literal["scritto dall'assistente"] = "scritto dall'assistente"


class CanonicalPropertyDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    category: MaterialCategory
    label: str
    default_unit: str | None = None
    value_type: Literal["number", "text"] = "number"


CANONICAL_PROPERTIES: tuple[CanonicalPropertyDef, ...] = (
    CanonicalPropertyDef(key="density", category="mechanical", label="Density", default_unit="kg/m3"),
    CanonicalPropertyDef(key="youngs_modulus", category="mechanical", label="Young's modulus", default_unit="Pa"),
    CanonicalPropertyDef(key="poisson_ratio", category="mechanical", label="Poisson's ratio", default_unit="1"),
    CanonicalPropertyDef(key="yield_strength", category="mechanical", label="Yield strength", default_unit="Pa"),
    CanonicalPropertyDef(
        key="ultimate_tensile_strength",
        category="mechanical",
        label="Ultimate tensile strength",
        default_unit="Pa",
    ),
    CanonicalPropertyDef(key="par_transmittance", category="optical", label="PAR transmittance", default_unit="1"),
    CanonicalPropertyDef(key="refractive_index", category="optical", label="Refractive index", default_unit="1"),
    CanonicalPropertyDef(
        key="uv_resistance",
        category="optical",
        label="UV resistance",
        default_unit=None,
        value_type="text",
    ),
    CanonicalPropertyDef(
        key="o2_permeability",
        category="permeability",
        label="O2 permeability",
        default_unit="cm^3*mm/(m^2*day*atm)",
    ),
    CanonicalPropertyDef(
        key="co2_permeability",
        category="permeability",
        label="CO2 permeability",
        default_unit="cm^3*mm/(m^2*day*atm)",
    ),
    CanonicalPropertyDef(key="unit_price_kg", category="cost", label="Unit price", default_unit="EUR/kg"),
)

CANONICAL_PROPERTY_BY_KEY: dict[str, CanonicalPropertyDef] = {
    item.key: item for item in CANONICAL_PROPERTIES
}


def _validate_property_value(value: float | str | None) -> float | str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Property value cannot be a boolean.")
    if isinstance(value, (int, float)):
        numeric = float(value)
        if not math.isfinite(numeric):
            raise ValueError("Property numeric value must be finite.")
        return numeric
    if isinstance(value, str):
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Property text value cannot be empty.")
        return trimmed
    raise ValueError("Property value must be a finite number or non-empty string.")


def validate_unit_token(unit: str, *, property_key: str) -> None:
    """Validate that a unit token is supported by the shared Pint registry."""
    try:
        token = parse_unit_token(unit)
        unit_registry().Unit(token)
    except (ProcessKernelError, PintError, ValueError, TypeError) as exc:
        raise ValueError(f"Unsupported unit '{unit}' for property '{property_key}': {exc}") from exc


def convert_unit_value(
    value: float,
    *,
    source_unit: str,
    target_unit: str,
    property_key: str,
) -> float:
    """Convert a finite numeric value between compatible units via the shared registry."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"Property '{property_key}' numeric value must be finite.")
    numeric = float(value)
    registry = unit_registry()
    try:
        src_unit = registry.Unit(parse_unit_token(source_unit))
        dst_unit = registry.Unit(parse_unit_token(target_unit))
        if src_unit == dst_unit:
            return numeric
        converted = registry.Quantity(numeric, src_unit).to(dst_unit)
    except (ProcessKernelError, PintError, ValueError, TypeError) as exc:
        raise ValueError(
            f"Unit '{source_unit}' is unsupported or incompatible with '{property_key}' ({target_unit}): {exc}"
        ) from exc
    magnitude = float(converted.magnitude)
    if not math.isfinite(magnitude):
        raise ValueError(f"Converted value for '{property_key}' is not finite.")
    return magnitude


def normalize_property_value_and_unit(
    key: str,
    value: float | str | None,
    unit: str | None,
) -> tuple[float | str | None, str | None]:
    """Validate and normalize canonical property units to SI defaults while preserving valid custom units."""
    cleaned_unit = unit.strip() or None if isinstance(unit, str) else None
    canonical = CANONICAL_PROPERTY_BY_KEY.get(key)
    if canonical is None:
        if cleaned_unit is not None:
            validate_unit_token(cleaned_unit, property_key=key)
        return value, cleaned_unit

    if canonical.value_type == "text":
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Canonical property '{key}' requires a text value.")
        if cleaned_unit is not None:
            raise ValueError(f"Canonical text property '{key}' cannot specify a unit.")
        return value, None

    target_unit = canonical.default_unit
    if target_unit is None:  # pragma: no cover - defensive guard for numeric canonical entries
        raise ValueError(f"Canonical numeric property '{key}' has no default unit.")

    if value is None:
        if cleaned_unit is not None:
            convert_unit_value(1.0, source_unit=cleaned_unit, target_unit=target_unit, property_key=key)
            return None, target_unit
        return None, None

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"Canonical property '{key}' requires a finite numeric value.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"Property '{key}' numeric value must be finite.")
    if cleaned_unit is None:
        return numeric, target_unit
    normalized = convert_unit_value(
        numeric,
        source_unit=cleaned_unit,
        target_unit=target_unit,
        property_key=key,
    )
    return normalized, target_unit


class MaterialPropertyEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=80)
    category: MaterialCategory
    label: str = Field(min_length=1, max_length=120)
    value: float | str | None = None
    unit: str | None = Field(default=None, max_length=64)
    source: str = Field(default="", max_length=500)
    filled_by: MaterialFilledBy
    conditions: str = Field(default="", max_length=300)
    updated_at: str = Field(min_length=1)

    @field_validator("key", "label")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Field cannot be empty.")
        return trimmed

    @field_validator("value")
    @classmethod
    def _validate_value(cls, value: float | str | None) -> float | str | None:
        return _validate_property_value(value)

    @field_validator("unit")
    @classmethod
    def _normalize_unit(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None

    @field_validator("source", "conditions")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _normalize_and_validate_unit(self) -> MaterialPropertyEntry:
        normalized_value, normalized_unit = normalize_property_value_and_unit(
            self.key, self.value, self.unit
        )
        self.value = normalized_value
        self.unit = normalized_unit
        return self


class MaterialPropertyWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=80)
    category: MaterialCategory = "custom"
    label: str = Field(min_length=1, max_length=120)
    value: float | str
    unit: str | None = Field(default=None, max_length=64)
    source: str = Field(default="", max_length=500)
    conditions: str = Field(default="", max_length=300)

    @field_validator("key", "label")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Field cannot be empty.")
        return trimmed

    @field_validator("value")
    @classmethod
    def _validate_value(cls, value: float | str) -> float | str:
        validated = _validate_property_value(value)
        if validated is None:
            raise ValueError("Property value is required.")
        return validated

    @field_validator("unit")
    @classmethod
    def _normalize_unit(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        return trimmed or None

    @field_validator("source", "conditions")
    @classmethod
    def _strip_text(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def _normalize_and_validate_unit(self) -> MaterialPropertyWrite:
        normalized_value, normalized_unit = normalize_property_value_and_unit(
            self.key, self.value, self.unit
        )
        if normalized_value is None:
            raise ValueError("Property value is required.")
        self.value = normalized_value
        self.unit = normalized_unit
        return self


class MaterialCard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    material_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    family: MaterialFamily = "other"
    notes: str = Field(default="", max_length=1000)
    properties: dict[str, MaterialPropertyEntry] = Field(default_factory=dict)
    provenance_badge: Literal["scritto dall'assistente"] | None = None
    undo_token: str | None = None
    updated_at: str = Field(min_length=1)

    @field_validator("material_id", "name")
    @classmethod
    def _strip_required(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Field cannot be empty.")
        return trimmed

    @field_validator("notes")
    @classmethod
    def _strip_notes(cls, value: str) -> str:
        return value.strip()


class MaterialCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    material_id: str | None = Field(default=None, min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=120)
    family: MaterialFamily = "other"
    notes: str = Field(default="", max_length=1000)
    properties: list[MaterialPropertyWrite] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Material name cannot be empty.")
        return trimmed


class MaterialUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    family: MaterialFamily | None = None
    notes: str | None = Field(default=None, max_length=1000)
    upsert_properties: list[MaterialPropertyWrite] = Field(default_factory=list)
    remove_property_keys: list[str] = Field(default_factory=list)


class WorkspaceMaterialsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str
    materials: list[MaterialCard]
    canonical_properties: list[CanonicalPropertyDef] = Field(
        default_factory=lambda: list(CANONICAL_PROPERTIES)
    )
    missing_label: str = MISSING_DATA_LABEL
    updated_at: str | None = None
    undo_token: str | None = None
