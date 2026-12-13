"""Pydantic models for deterministic techno-economic analysis (spec 393)."""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

MAX_DRIVER_VALUE = 1e12


class CapexQuoteTier(BaseModel):
    unit_cost: float = Field(ge=0.0, le=MAX_DRIVER_VALUE, allow_inf_nan=False)
    source: str = Field(default="", max_length=200)
    quote_date: str | None = Field(default=None, max_length=32)

    @field_validator("quote_date")
    @classmethod
    def valid_date(cls, value: str | None) -> str | None:
        if value is not None and (len(value) != 10 or date.fromisoformat(value).isoformat() != value):
            raise ValueError("quote_date must be YYYY-MM-DD")
        return value


DriverProvenance = Literal["assumed", "literature", "measured"]


class ProvenancedDriver(BaseModel):
    value: float | None = Field(default=None, ge=0.0, le=MAX_DRIVER_VALUE, allow_inf_nan=False)
    provenance: DriverProvenance = "assumed"
    source_note: str = Field(default="", max_length=300)
    sensitivity_pct: float = Field(default=20.0, gt=0.0, le=90.0, allow_inf_nan=False)


class ProductionDrivers(BaseModel):
    service_life_years: ProvenancedDriver = Field(default_factory=ProvenancedDriver)
    maintenance_hours_per_month: ProvenancedDriver = Field(default_factory=ProvenancedDriver)
    areal_productivity_g_m2_day: ProvenancedDriver = Field(default_factory=ProvenancedDriver)
    specific_energy_kwh_per_kg: ProvenancedDriver = Field(default_factory=ProvenancedDriver)
    maintenance_hourly_rate: float | None = Field(default=None, ge=0.0, le=MAX_DRIVER_VALUE, allow_inf_nan=False)
    culture_area_m2: float | None = Field(default=None, gt=0.0, le=MAX_DRIVER_VALUE, allow_inf_nan=False)
    operating_days_per_year: float = Field(default=300.0, gt=0.0, le=366.0, allow_inf_nan=False)
    electricity_price_per_kwh: float | None = Field(default=None, ge=0.0, le=MAX_DRIVER_VALUE, allow_inf_nan=False)

    @field_validator("service_life_years", "areal_productivity_g_m2_day")
    @classmethod
    def positive_driver(cls, value: ProvenancedDriver) -> ProvenancedDriver:
        if value.value is not None and value.value <= 0:
            raise ValueError("driver value must be positive")
        return value

CapexCategory = Literal[
    "equipment",
    "instrumentation",
    "piping",
    "civil",
    "installation",
    "other",
]

OpexSubcategory = Literal[
    "utilities_energy",
    "raw_materials",
    "consumables",
    "labor",
    "maintenance",
    "waste_treatment",
    "insurance_overhead",
    "other",
]

DepreciationMethod = Literal["straight_line", "crf"]


class EconomicsAssumptions(BaseModel):
    model_config = ConfigDict(extra="ignore")

    currency: str = Field(default="EUR", min_length=1, max_length=16)
    default_lifetime_years: float = Field(default=10.0, gt=0.0, le=200.0)
    depreciation_method: DepreciationMethod = "straight_line"
    discount_rate: float = Field(default=0.0, ge=0.0, le=1.0)
    contingency_pct: float = Field(default=15.0, ge=0.0, le=200.0)
    periodic_maintenance_pct: float = Field(default=3.0, ge=0.0, le=100.0)
    operating_hours_per_year: float = Field(default=8000.0, gt=0.0, le=8784.0)


class CapexItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1, max_length=128)
    name: str = Field(..., min_length=1, max_length=200)
    category: CapexCategory = "equipment"
    quantity: float = Field(default=1.0, gt=0.0)
    unit_cost: float | None = Field(default=None, ge=0.0)
    installation_factor: float = Field(default=1.0, ge=0.0)
    lifetime_years: float | None = Field(default=None, gt=0.0, le=200.0)
    component_id: str | None = Field(default=None, max_length=128)
    notes: str = Field(default="", max_length=500)
    sourcing_kind: Literal["off_the_shelf", "3d_printed", "custom_fabricated", "other"] | None = None
    quote_1: CapexQuoteTier | None = None
    quote_1k: CapexQuoteTier | None = None
    quote_10k: CapexQuoteTier | None = None
    active_volume_tier: Literal["1", "1k", "10k"] | None = None
    material_density_kg_m3: float | None = Field(default=None, gt=0, le=MAX_DRIVER_VALUE, allow_inf_nan=False)
    material_price_per_kg: float | None = Field(default=None, ge=0, le=MAX_DRIVER_VALUE, allow_inf_nan=False)
    cad_volume_mm3_override: float | None = Field(default=None, gt=0, le=MAX_DRIVER_VALUE, allow_inf_nan=False)


class OpexItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str = Field(..., min_length=1, max_length=128)
    name: str = Field(..., min_length=1, max_length=200)
    subcategory: OpexSubcategory = "other"
    annual_cost: float | None = Field(default=None, ge=0.0)
    unit_rate: float | None = Field(default=None, ge=0.0)
    annual_usage: float | None = Field(default=None, ge=0.0)
    unit_label: str = Field(default="", max_length=64)
    notes: str = Field(default="", max_length=500)


class EconomicsModelInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    assumptions: EconomicsAssumptions = Field(default_factory=EconomicsAssumptions)
    capex_items: list[CapexItem] = Field(default_factory=list)
    opex_items: list[OpexItem] = Field(default_factory=list)
    production_drivers: ProductionDrivers = Field(default_factory=ProductionDrivers)


class CapexItemBreakdown(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    category: str
    quantity: float
    unit_cost: float | None
    installation_factor: float
    lifetime_years: float
    purchased_cost: float | None
    installed_cost: float | None
    annual_depreciation: float | None
    component_id: str | None = None
    missing_cost: bool = False
    sourcing_kind: str | None = None
    active_volume_tier: str | None = None
    volume_mm3: float | None = None
    volume_source: Literal["cad_manifest", "manual_override", "missing"] | None = None
    mass_kg_per_unit: float | None = None
    raw_material_floor_unit: float | None = None
    raw_material_floor_total: float | None = None


class OpexItemBreakdown(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    name: str
    subcategory: str
    annual_cost: float | None
    computed_from_rate: bool = False
    missing_cost: bool = False


class CostHotspot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    item_id: str
    name: str
    category: str
    amount: float
    share_pct: float


class MissingCostItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    kind: Literal["missing_capex_unit_cost", "missing_opex_cost", "uncosted_component", "empty_model", "missing_cad_volume", "missing_production_driver"]
    item_id: str | None = None
    name: str
    message: str


class EconomicsEvaluation(BaseModel):
    model_config = ConfigDict(extra="ignore")

    currency: str
    depreciation_method: DepreciationMethod
    discount_rate: float
    default_lifetime_years: float
    total_capex_purchased: float
    total_capex_installed: float
    contingency_amount: float
    total_capex_with_contingency: float
    annualized_capex: float
    periodic_maintenance_annual: float
    opex_by_subcategory: dict[str, float] = Field(default_factory=dict)
    total_annual_opex: float
    total_annualized_cost: float
    capex_breakdown: list[CapexItemBreakdown] = Field(default_factory=list)
    opex_breakdown: list[OpexItemBreakdown] = Field(default_factory=list)
    capex_hotspots: list[CostHotspot] = Field(default_factory=list)
    opex_hotspots: list[CostHotspot] = Field(default_factory=list)
    opex_subcategory_hotspots: list[CostHotspot] = Field(default_factory=list)
    annualized_hotspots: list[CostHotspot] = Field(default_factory=list)
    hotspot_summary: str
    is_complete: bool
    missing_items: list[MissingCostItem] = Field(default_factory=list)
    headline: str
    total_raw_material_floor: float | None = None
    annual_dry_kg: float | None = None
    driver_maintenance_annual: float | None = None
    driver_energy_annual: float | None = None
    effective_annual_cost: float | None = None
    cost_per_kg_dry_weight: float | None = None
    driver_sensitivities: list[DriverSensitivityRow] = Field(default_factory=list)


class DriverSensitivityRow(BaseModel):
    driver: str
    provenance: DriverProvenance
    sensitivity_pct: float
    cost_per_kg_at_minus_pct: float
    cost_per_kg_at_plus_pct: float
    cost_per_kg_min: float
    cost_per_kg_max: float
    delta_cost_per_kg_spread: float


class WorkspaceEconomicsResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    workspace_id: str
    model: EconomicsModelInput
    evaluation: EconomicsEvaluation
    updated_at: str | None = None
    written_by: Literal["user", "assistant"] = "user"
    undo_token: str | None = None
