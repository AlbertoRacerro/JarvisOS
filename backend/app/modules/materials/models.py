"""Strict Pydantic models and canonical property definitions for the Materials Library (spec 500)."""
from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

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
