"""Deterministic closed-form pre-FEM structural screening engine (Spec 501).

Domain is strictly restricted to stationary, horizontal, fully submerged,
uniform circular straight spans in SI units (m, Pa, kg/m^3, N, N*m, s).
Converts explicitly at the Spec 500 Materials Library and BLUECAD v0 CalculiX
mm-N-s boundaries (mm, N, tonne/mm^3, MPa).
"""
from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.bluecad.models import _AnalysisMaterial
from app.modules.materials.models import MaterialCard
from app.modules.materials.service import (
    ensure_workspace_exists,
    get_material,
    resolve_materials_workspace_id,
    to_calculix_material,
)

STANDARD_GRAVITY_M_S2 = 9.80665  # CGPM / NIST CODATA standard gravity
DEFAULT_WATER_DYNAMIC_VISCOSITY_PA_S = 1.002e-3  # NIST Chemistry WebBook / IAPWS-95 (water, 20 C)
DEFAULT_SN_MIN_CYCLES = 1.0e3  # Shigley HCF Basquin lower bound
DEFAULT_SN_MAX_CYCLES = 1.0e7  # Shigley HCF Basquin upper bound
_MISSING_DATA_LABEL = "manca il dato"
_GEOMETRY_REL_TOL = 1.0e-4
_LOAD_ABS_TOL_PA = 1.0e-3

SubCheckVerdict = Literal["pass", "warning", "fail", "not_evaluated"]
OverallVerdict = Literal["pass", "warning", "fail", "not_evaluated"]
Recommendation = Literal[
    "proceed_to_fem",
    "revise_geometry_first",
    "resolve_unvalidated_assumptions",
]
SupportCondition = Literal["simply_supported", "fixed_fixed", "cantilever"]
PressureEndCondition = Literal["open_end", "closed_end"]


def _require_finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number.")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{name} must be finite.")
    return numeric


class FemComparisonInput(BaseModel):
    """Workspace-scoped FEM run selector; peak stresses and match flags are forbidden."""

    model_config = ConfigDict(extra="forbid")

    run_id: str = Field(min_length=1, max_length=128)
    sample_location: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("run_id", "sample_location")
    @classmethod
    def _strip_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("FEM comparison identifier cannot be empty.")
        return trimmed


class StructuralScreeningInput(BaseModel):
    """Strict SI input contract for closed-form structural screening."""

    model_config = ConfigDict(extra="forbid")

    # Domain restriction
    member_orientation: Literal["horizontal"] = "horizontal"
    submergence_state: Literal["fully_submerged"] = "fully_submerged"
    motion_state: Literal["stationary"] = "stationary"
    cross_section: Literal["circular_uniform"] = "circular_uniform"

    # Geometry & supports (SI)
    outer_diameter_m: float = Field(gt=0.0)
    wall_thickness_m: float = Field(gt=0.0)
    span_length_m: float = Field(gt=0.0)
    support_condition: SupportCondition

    # Fluids & distributed masses (SI)
    fill_fraction: float = Field(ge=0.0, le=1.0)
    internal_fluid_density_kg_m3: float = Field(ge=0.0)
    external_water_density_kg_m3: float = Field(gt=0.0)
    extra_distributed_mass_kg_m: float = Field(default=0.0, ge=0.0)
    water_kinematic_viscosity_m2_s: float | None = Field(default=None, gt=0.0)

    # Material: either Spec 500 library material_id or explicit SI properties
    material_id: str | None = Field(default=None, min_length=1, max_length=80)
    youngs_modulus_pa: float | None = Field(default=None, gt=0.0)
    poisson_ratio: float | None = Field(default=None, ge=0.0, lt=0.5)
    density_kg_m3: float | None = Field(default=None, gt=0.0)
    yield_strength_pa: float | None = Field(default=None, gt=0.0)
    ultimate_tensile_strength_pa: float | None = Field(default=None, gt=0.0)

    # Pressures & static factor (SI)
    internal_pressure_pa: float = Field(ge=0.0)
    external_pressure_pa: float = Field(ge=0.0)
    pressure_end_condition: PressureEndCondition
    safety_factor_static: float = Field(default=1.5, ge=1.0)

    # Optional regular Airy wave normal to member axis (SI)
    wave_height_m: float | None = Field(default=None, gt=0.0)
    wave_period_s: float | None = Field(default=None, gt=0.0)
    water_depth_m: float | None = Field(default=None, gt=0.0)
    submergence_depth_m: float | None = Field(default=None, gt=0.0)
    wave_incidence: Literal["normal"] = "normal"
    drag_coeff_cd: float | None = Field(default=None, gt=0.0)
    inertia_coeff_cm: float | None = Field(default=None, gt=0.0)

    # Optional sourced S-N curve & cyclic load history (SI)
    sn_curve_source: str | None = Field(default=None, max_length=500)
    sn_applicability: str | None = Field(default=None, max_length=500)
    sn_slope_m: float | None = Field(default=None, gt=0.0)
    fatigue_strength_exponent_b: float | None = Field(default=None, lt=0.0)
    sn_reference_stress_pa: float | None = Field(default=None, gt=0.0)
    sn_reference_cycles: float | None = Field(default=None, gt=0.0)
    sn_min_cycles: float | None = Field(default=None, gt=0.0)
    sn_max_cycles: float | None = Field(default=None, gt=0.0)
    cyclic_stress_range_pa: float | None = Field(default=None, ge=0.0)
    cyclic_mean_stress_pa: float | None = Field(default=None)
    design_cycles: float | None = Field(default=None, gt=0.0)

    # Optional workspace-scoped FEM 10x cross-check
    fem_comparison: FemComparisonInput | None = None

    @model_validator(mode="after")
    def _validate_consistency(self) -> StructuralScreeningInput:
        numeric_fields = (
            "outer_diameter_m",
            "wall_thickness_m",
            "span_length_m",
            "fill_fraction",
            "internal_fluid_density_kg_m3",
            "external_water_density_kg_m3",
            "extra_distributed_mass_kg_m",
            "water_kinematic_viscosity_m2_s",
            "youngs_modulus_pa",
            "poisson_ratio",
            "density_kg_m3",
            "yield_strength_pa",
            "ultimate_tensile_strength_pa",
            "internal_pressure_pa",
            "external_pressure_pa",
            "safety_factor_static",
            "wave_height_m",
            "wave_period_s",
            "water_depth_m",
            "submergence_depth_m",
            "drag_coeff_cd",
            "inertia_coeff_cm",
            "sn_slope_m",
            "fatigue_strength_exponent_b",
            "sn_reference_stress_pa",
            "sn_reference_cycles",
            "sn_min_cycles",
            "sn_max_cycles",
            "cyclic_stress_range_pa",
            "cyclic_mean_stress_pa",
            "design_cycles",
        )
        for field_name in numeric_fields:
            val = getattr(self, field_name)
            if val is not None:
                _require_finite(val, field_name)

        if 2.0 * self.wall_thickness_m >= self.outer_diameter_m:
            raise ValueError("2 * wall_thickness_m must be strictly less than outer_diameter_m.")

        explicit_mat = (
            self.youngs_modulus_pa,
            self.poisson_ratio,
            self.density_kg_m3,
            self.yield_strength_pa,
        )
        if self.material_id is not None:
            if any(v is not None for v in explicit_mat):
                raise ValueError(
                    "Do not combine material_id with explicit youngs_modulus_pa, "
                    "poisson_ratio, density_kg_m3, or yield_strength_pa."
                )
        else:
            if any(v is None for v in explicit_mat):
                raise ValueError(
                    "Provide either material_id or all explicit mechanical properties "
                    "(youngs_modulus_pa, poisson_ratio, density_kg_m3, yield_strength_pa)."
                )

        wave_fields = (
            self.wave_height_m,
            self.wave_period_s,
            self.water_depth_m,
            self.submergence_depth_m,
            self.drag_coeff_cd,
            self.inertia_coeff_cm,
        )
        if any(v is not None for v in wave_fields) and any(v is None for v in wave_fields):
            raise ValueError(
                "Partial regular-wave inputs are not permitted; provide all of "
                "wave_height_m, wave_period_s, water_depth_m, submergence_depth_m, "
                "drag_coeff_cd, and inertia_coeff_cm."
            )

        if self.sn_slope_m is not None and self.fatigue_strength_exponent_b is not None:
            expected_m = -1.0 / self.fatigue_strength_exponent_b
            if not math.isclose(self.sn_slope_m, expected_m, rel_tol=1.0e-6, abs_tol=1.0e-9):
                raise ValueError(
                    "sn_slope_m and fatigue_strength_exponent_b must satisfy m = -1/b."
                )

        if (
            self.sn_min_cycles is not None
            and self.sn_max_cycles is not None
            and self.sn_min_cycles >= self.sn_max_cycles
        ):
            raise ValueError("sn_min_cycles must be strictly less than sn_max_cycles.")

        return self


class ValidityGate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate_name: str
    evaluated_operands: dict[str, float | str | None]
    operator: str
    threshold: float | str
    source: str
    passed: bool
    detail: str = ""


class FormulaProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    equation: str
    units: str
    source: str


class MaterialResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["materials_library", "explicit"]
    material_id: str | None = None
    name: str
    youngs_modulus_pa: float
    poisson_ratio: float
    density_kg_m3: float
    yield_strength_pa: float
    ultimate_tensile_strength_pa: float | None = None
    calculix_mm_n_s: dict[str, Any]
    property_sources: dict[str, str] = Field(default_factory=dict)


class RingCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SubCheckVerdict
    sigma_theta_inner_pa: float
    sigma_r_inner_pa: float
    sigma_theta_outer_pa: float
    sigma_r_outer_pa: float
    sigma_z_pressure_pa: float
    pressure_end_condition: PressureEndCondition
    net_external_pressure_pa: float
    roark_critical_collapse_pressure_pa: float | None = None
    collapse_utilisation: float | None = None
    assumption_note: str
    formulas: list[FormulaProvenance]
    gates: list[ValidityGate]
    reason: str | None = None


class WeightBuoyancyResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SubCheckVerdict
    steel_area_m2: float
    bore_area_m2: float
    displaced_area_m2: float
    dry_mass_kg_m: float
    internal_fluid_mass_kg_m: float
    extra_mass_kg_m: float
    dry_weight_n_m: float
    internal_fluid_weight_n_m: float
    extra_weight_n_m: float
    total_weight_n_m: float
    buoyancy_n_m: float
    net_vertical_load_n_m: float
    buoyancy_to_weight_ratio: float
    formulas: list[FormulaProvenance]
    gates: list[ValidityGate]
    reason: str | None = None


class StaticBendingResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SubCheckVerdict
    support_condition: SupportCondition
    second_moment_of_area_m4: float
    section_modulus_m3: float
    distributed_load_n_m: float
    max_bending_moment_n_m: float | None = None
    max_shear_force_n: float | None = None
    max_bending_stress_pa: float | None = None
    max_shear_stress_pa: float | None = None
    max_deflection_m: float | None = None
    deflection_to_span_ratio: float | None = None
    formulas: list[FormulaProvenance]
    gates: list[ValidityGate]
    reason: str | None = None


class WaveBendingResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SubCheckVerdict
    wave_incidence: Literal["normal"]
    conservative_bound_label: str
    wave_number_rad_m: float | None = None
    wavelength_m: float | None = None
    orbital_velocity_max_m_s: float | None = None
    orbital_acceleration_max_m_s2: float | None = None
    keulegan_carpenter: float | None = None
    reynolds_number: float | None = None
    q_drag_max_n_m: float | None = None
    q_inertia_max_n_m: float | None = None
    q_wave_bound_n_m: float | None = None
    max_wave_moment_n_m: float | None = None
    max_wave_shear_n: float | None = None
    cyclic_bending_stress_amplitude_pa: float | None = None
    max_wave_shear_stress_pa: float | None = None
    formulas: list[FormulaProvenance]
    gates: list[ValidityGate]
    reason: str | None = None


class StaticUtilisationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SubCheckVerdict
    allowable_stress_pa: float
    safety_factor_static: float
    max_von_mises_pa: float | None = None
    critical_location: str | None = None
    utilisation_ratio: float | None = None
    locations_von_mises_pa: dict[str, float] = Field(default_factory=dict)
    formulas: list[FormulaProvenance]
    gates: list[ValidityGate]
    reason: str | None = None


class CyclicUtilisationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SubCheckVerdict
    missing_data_label: str = _MISSING_DATA_LABEL
    stress_amplitude_pa: float | None = None
    mean_stress_pa: float | None = None
    goodman_equivalent_stress_pa: float | None = None
    allowable_amplitude_at_design_cycles_pa: float | None = None
    allowable_cycles: float | None = None
    design_cycles: float | None = None
    stress_utilisation_ratio: float | None = None
    miner_damage_ratio: float | None = None
    sn_curve_source: str | None = None
    sn_applicability: str | None = None
    formulas: list[FormulaProvenance]
    gates: list[ValidityGate]
    reason: str | None = None


class FemX10CheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: SubCheckVerdict
    run_id: str
    stress_measure: str | None = None
    sample_location: str | None = None
    screening_estimate_pa: float | None = None
    fem_peak_mpa: float | None = None
    fem_peak_pa: float | None = None
    ratio: float | None = None
    discrepancy_over_10x: bool | None = None
    metadata_checks: dict[str, bool] = Field(default_factory=dict)
    reason: str | None = None


class StructuralScreeningResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["bluecad_structural_screening_v0_1"] = "bluecad_structural_screening_v0_1"
    units: Literal["SI (m, Pa, kg/m^3, N, N*m, s)"] = "SI (m, Pa, kg/m^3, N, N*m, s)"
    domain: dict[str, str]
    material: MaterialResolution
    ring: RingCheckResult
    weight_and_buoyancy: WeightBuoyancyResult
    static_bending: StaticBendingResult
    wave_bending: WaveBendingResult
    static_utilisation: StaticUtilisationResult
    cyclic_utilisation: CyclicUtilisationResult
    fem_x10_check: FemX10CheckResult | None = None
    overall_verdict: OverallVerdict
    recommendation: Recommendation
    blocking_reasons: list[str] = Field(default_factory=list)


def _solve_airy_wave_number(omega: float, depth_m: float) -> float:
    """Solve linear Airy dispersion omega^2 = g * k * tanh(k * d) via Newton-Raphson."""
    target = omega * omega / STANDARD_GRAVITY_M_S2
    k = max(target, 1.0e-6)
    for _ in range(50):
        kd = k * depth_m
        tanh_kd = math.tanh(kd)
        sech2_kd = 1.0 - tanh_kd * tanh_kd
        f = k * tanh_kd - target
        df = tanh_kd + kd * sech2_kd
        step = f / df
        k_next = k - step
        if k_next <= 0.0:
            k_next = 0.5 * k
        if abs(k_next - k) <= 1.0e-13 * max(1.0, k_next):
            return k_next
        k = k_next
    return k


def _beam_maxima(
    q_n_m: float,
    span_m: float,
    ei_n_m2: float,
    support: SupportCondition,
) -> tuple[float, float, float]:
    """Return (M_max [N*m], V_max [N], delta_max [m]) for uniform load q [N/m]."""
    if support == "simply_supported":
        m_max = q_n_m * span_m**2 / 8.0
        v_max = q_n_m * span_m / 2.0
        delta_max = 5.0 * q_n_m * span_m**4 / (384.0 * ei_n_m2)
        return m_max, v_max, delta_max
    if support == "fixed_fixed":
        m_max = q_n_m * span_m**2 / 12.0
        v_max = q_n_m * span_m / 2.0
        delta_max = q_n_m * span_m**4 / (384.0 * ei_n_m2)
        return m_max, v_max, delta_max
    # cantilever
    m_max = q_n_m * span_m**2 / 2.0
    v_max = q_n_m * span_m
    delta_max = q_n_m * span_m**4 / (8.0 * ei_n_m2)
    return m_max, v_max, delta_max


def _von_mises(sigma_theta: float, sigma_r: float, sigma_z: float, tau: float) -> float:
    return math.sqrt(
        0.5
        * (
            (sigma_theta - sigma_r) ** 2
            + (sigma_r - sigma_z) ** 2
            + (sigma_z - sigma_theta) ** 2
        )
        + 3.0 * tau * tau
    )


def _hollow_circle_max_shear(v_max_n: float, r_o: float, r_i: float, steel_area_m2: float) -> float:
    """Exact Jourawski maximum shear stress at neutral axis of a circular tube."""
    return (
        4.0
        * v_max_n
        / (3.0 * steel_area_m2)
        * (r_o**2 + r_o * r_i + r_i**2)
        / (r_o**2 + r_i**2)
    )


def _resolve_material(
    payload: StructuralScreeningInput,
    *,
    workspace_id: str | None,
    connection: sqlite3.Connection | None,
) -> MaterialResolution:
    if payload.material_id is not None:
        if workspace_id is None:
            raise ValueError("workspace_id is required when resolving material_id.")
        if connection is None:
            with open_sqlite_connection() as owned:
                return _resolve_material_from_conn(owned, workspace_id, payload)
        return _resolve_material_from_conn(connection, workspace_id, payload)

    assert payload.youngs_modulus_pa is not None
    assert payload.poisson_ratio is not None
    assert payload.density_kg_m3 is not None
    assert payload.yield_strength_pa is not None

    ccx_mat = _AnalysisMaterial(
        name="custom_screening_material",
        E=payload.youngs_modulus_pa / 1.0e6,
        nu=payload.poisson_ratio,
        rho=payload.density_kg_m3 / 1.0e12,
        yield_strength=payload.yield_strength_pa / 1.0e6,
    ).model_dump(mode="json")

    return MaterialResolution(
        mode="explicit",
        material_id=None,
        name="Explicit material",
        youngs_modulus_pa=payload.youngs_modulus_pa,
        poisson_ratio=payload.poisson_ratio,
        density_kg_m3=payload.density_kg_m3,
        yield_strength_pa=payload.yield_strength_pa,
        ultimate_tensile_strength_pa=payload.ultimate_tensile_strength_pa,
        calculix_mm_n_s=ccx_mat,
        property_sources={
            "youngs_modulus_pa": "explicit",
            "poisson_ratio": "explicit",
            "density_kg_m3": "explicit",
            "yield_strength_pa": "explicit",
            **(
                {"ultimate_tensile_strength_pa": "explicit"}
                if payload.ultimate_tensile_strength_pa is not None
                else {}
            ),
        },
    )


def _resolve_material_from_conn(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: StructuralScreeningInput,
) -> MaterialResolution:
    assert payload.material_id is not None
    target_ws = resolve_materials_workspace_id(connection, workspace_id)
    ensure_workspace_exists(connection, target_ws)
    card: MaterialCard = get_material(connection, target_ws, payload.material_id)
    ccx_dict = to_calculix_material(card)
    _AnalysisMaterial.model_validate(ccx_dict)

    # Explicit SI <-> mm-N-s consistency against materials.service.to_calculix_material
    e_pa = float(ccx_dict["E"]) * 1.0e6
    nu = float(ccx_dict["nu"])
    rho_kg_m3 = float(ccx_dict["rho"]) * 1.0e12
    sy_pa = float(ccx_dict["yield_strength"]) * 1.0e6
    raw_e = card.properties["youngs_modulus"].value
    raw_nu = card.properties["poisson_ratio"].value
    raw_rho = card.properties["density"].value
    raw_sy = card.properties["yield_strength"].value
    if not (
        isinstance(raw_e, (int, float))
        and isinstance(raw_nu, (int, float))
        and isinstance(raw_rho, (int, float))
        and isinstance(raw_sy, (int, float))
        and math.isclose(e_pa, float(raw_e), rel_tol=1.0e-12)
        and math.isclose(nu, float(raw_nu), rel_tol=1.0e-12, abs_tol=1.0e-12)
        and math.isclose(rho_kg_m3, float(raw_rho), rel_tol=1.0e-12)
        and math.isclose(sy_pa, float(raw_sy), rel_tol=1.0e-12)
    ):
        raise ValueError("SI to BLUECAD mm-N-s material unit conversion mismatch.")

    if not 0.0 <= nu < 0.5:
        raise ValueError(f"Material '{card.name}' has poisson_ratio={nu} outside [0, 0.5).")

    uts_entry = card.properties.get("ultimate_tensile_strength")
    uts_pa: float | None = payload.ultimate_tensile_strength_pa
    sources = {
        "youngs_modulus_pa": card.properties["youngs_modulus"].source or card.properties["youngs_modulus"].filled_by,
        "poisson_ratio": card.properties["poisson_ratio"].source or card.properties["poisson_ratio"].filled_by,
        "density_kg_m3": card.properties["density"].source or card.properties["density"].filled_by,
        "yield_strength_pa": card.properties["yield_strength"].source or card.properties["yield_strength"].filled_by,
    }
    if uts_pa is None and uts_entry is not None and isinstance(uts_entry.value, (int, float)):
        uts_pa = float(uts_entry.value)
        sources["ultimate_tensile_strength_pa"] = uts_entry.source or uts_entry.filled_by
    elif uts_pa is not None:
        sources["ultimate_tensile_strength_pa"] = "explicit"

    return MaterialResolution(
        mode="materials_library",
        material_id=card.material_id,
        name=card.name,
        youngs_modulus_pa=e_pa,
        poisson_ratio=nu,
        density_kg_m3=rho_kg_m3,
        yield_strength_pa=sy_pa,
        ultimate_tensile_strength_pa=uts_pa,
        calculix_mm_n_s=ccx_dict,
        property_sources=sources,
    )


def _evaluate_ring(
    payload: StructuralScreeningInput,
    mat: MaterialResolution,
    r_o: float,
    r_i: float,
) -> RingCheckResult:
    d_o = payload.outer_diameter_m
    t = payload.wall_thickness_m
    l_m = payload.span_length_m
    p_i = payload.internal_pressure_pa
    p_o = payload.external_pressure_pa
    denom = r_o**2 - r_i**2

    sigma_theta_inner = (p_i * (r_o**2 + r_i**2) - 2.0 * p_o * r_o**2) / denom
    sigma_r_inner = -p_i
    sigma_theta_outer = (2.0 * p_i * r_i**2 - p_o * (r_o**2 + r_i**2)) / denom
    sigma_r_outer = -p_o

    if payload.pressure_end_condition == "open_end":
        sigma_z_p = 0.0
    else:
        sigma_z_p = (p_i * r_i**2 - p_o * r_o**2) / denom

    d_over_t = d_o / t
    l_over_d = l_m / d_o
    max_abs_sigma_theta = max(abs(sigma_theta_inner), abs(sigma_theta_outer))

    gates = [
        ValidityGate(
            gate_name="ring_thin_wall_d_over_t",
            evaluated_operands={"D_over_t": d_over_t, "D_m": d_o, "t_m": t},
            operator=">=",
            threshold=10.0,
            source="Roark's Formulas for Stress and Strain (8th ed., Ch. 13/15); ASME thin-shell R/t >= 5",
            passed=d_over_t >= 10.0,
            detail="Roark elastic external collapse requires thin-wall shell ratio D/t >= 10.",
        ),
        ValidityGate(
            gate_name="ring_long_span_l_over_d",
            evaluated_operands={"L_over_D": l_over_d, "L_m": l_m, "D_m": d_o},
            operator=">=",
            threshold=10.0,
            source="Roark's Formulas for Stress and Strain (8th ed., Table 15.2 Case 19a); Timoshenko & Gere",
            passed=l_over_d >= 10.0,
            detail="Infinite-cylinder Roark buckling neglects end-stiffening for L/D >= 10.",
        ),
        ValidityGate(
            gate_name="ring_elastic_limit",
            evaluated_operands={
                "max_abs_sigma_theta_pa": max_abs_sigma_theta,
                "yield_strength_pa": mat.yield_strength_pa,
            },
            operator="<",
            threshold=mat.yield_strength_pa,
            source="Timoshenko & Gere, Theory of Elastic Stability (2nd ed., Ch. 7); Roark's Ch. 15",
            passed=max_abs_sigma_theta < mat.yield_strength_pa,
            detail="Elastic buckling formula is valid only while circumferential stress remains below yield.",
        ),
    ]

    net_ext = max(0.0, p_o - p_i)
    all_gates_pass = all(g.passed for g in gates)
    p_cr: float | None = None
    collapse_util: float | None = None
    status: SubCheckVerdict
    reason: str | None = None

    if all_gates_pass:
        p_cr = (2.0 * mat.youngs_modulus_pa / (1.0 - mat.poisson_ratio**2)) * (t / d_o) ** 3
        allowable_ext = p_cr / payload.safety_factor_static
        collapse_util = net_ext / allowable_ext if net_ext > 0.0 else 0.0
        if net_ext > allowable_ext:
            status = "fail"
            reason = (
                f"External differential pressure ({net_ext:.3e} Pa) exceeds allowable "
                f"Roark collapse pressure p_cr/SF ({allowable_ext:.3e} Pa)."
            )
        else:
            status = "pass"
    else:
        status = "not_evaluated"
        failed = [g.gate_name for g in gates if not g.passed]
        reason = f"Roark elastic collapse applicability gate(s) failed: {', '.join(failed)}."

    formulas = [
        FormulaProvenance(
            name="Lamé thick-cylinder hoop/radial stress",
            equation="sigma_theta(r) = (p_i*r_i^2 - p_o*r_o^2)/(r_o^2 - r_i^2) + ((p_i - p_o)*r_i^2*r_o^2)/(r^2*(r_o^2 - r_i^2))",
            units="Pa",
            source="Timoshenko & Goodier, Theory of Elasticity; Roark's Table 13.5",
        ),
        FormulaProvenance(
            name="Pressure end-condition axial stress",
            equation="sigma_z = 0 (open_end); sigma_z = (p_i*r_i^2 - p_o*r_o^2)/(r_o^2 - r_i^2) (closed_end)",
            units="Pa",
            source="Roark's Formulas for Stress and Strain (8th ed., Ch. 13)",
        ),
        FormulaProvenance(
            name="Roark elastic critical external collapse pressure",
            equation="p_cr = 2*E/(1 - nu^2) * (t/D)^3",
            units="Pa",
            source="Roark's Formulas for Stress and Strain (8th ed., Table 15.2 Case 19a)",
        ),
    ]

    return RingCheckResult(
        status=status,
        sigma_theta_inner_pa=sigma_theta_inner,
        sigma_r_inner_pa=sigma_r_inner,
        sigma_theta_outer_pa=sigma_theta_outer,
        sigma_r_outer_pa=sigma_r_outer,
        sigma_z_pressure_pa=sigma_z_p,
        pressure_end_condition=payload.pressure_end_condition,
        net_external_pressure_pa=net_ext,
        roark_critical_collapse_pressure_pa=p_cr,
        collapse_utilisation=collapse_util,
        assumption_note="Ideal circular geometry assumed (no initial ovality, eccentricity, or wall imperfection).",
        formulas=formulas,
        gates=gates,
        reason=reason,
    )


def _evaluate_weight_buoyancy(
    payload: StructuralScreeningInput,
    mat: MaterialResolution,
    r_o: float,
    r_i: float,
) -> WeightBuoyancyResult:
    steel_area = math.pi * (r_o**2 - r_i**2)
    bore_area = math.pi * r_i**2
    displaced_area = math.pi * r_o**2

    dry_mass = mat.density_kg_m3 * steel_area
    fluid_mass = payload.fill_fraction * payload.internal_fluid_density_kg_m3 * bore_area
    extra_mass = payload.extra_distributed_mass_kg_m

    dry_weight = dry_mass * STANDARD_GRAVITY_M_S2
    fluid_weight = fluid_mass * STANDARD_GRAVITY_M_S2
    extra_weight = extra_mass * STANDARD_GRAVITY_M_S2
    total_weight = dry_weight + fluid_weight + extra_weight
    buoyancy = payload.external_water_density_kg_m3 * displaced_area * STANDARD_GRAVITY_M_S2
    net_vertical = total_weight - buoyancy
    if abs(net_vertical) <= 1.0e-12 * max(total_weight, buoyancy):
        net_vertical = 0.0
    b_over_w = buoyancy / total_weight

    gates = [
        ValidityGate(
            gate_name="buoyancy_fully_submerged_uniform",
            evaluated_operands={
                "submergence_state": payload.submergence_state,
                "cross_section": payload.cross_section,
            },
            operator="==",
            threshold="fully_submerged & circular_uniform",
            source="Archimedes' principle (hydrostatic displacement of submerged horizontal cylinder)",
            passed=(
                payload.submergence_state == "fully_submerged"
                and payload.cross_section == "circular_uniform"
            ),
            detail="Full-submergence displaced cylinder area pi*r_o^2.",
        )
    ]

    formulas = [
        FormulaProvenance(
            name="Weight & Archimedes buoyancy per unit length",
            equation="w_tot = (rho_m*A_s + f*rho_f*A_i + m_ext)*g; b = rho_w*A_o*g; q_net = w_tot - b",
            units="N/m",
            source="Archimedes' principle; CGPM g_n = 9.80665 m/s^2",
        )
    ]

    return WeightBuoyancyResult(
        status="pass",
        steel_area_m2=steel_area,
        bore_area_m2=bore_area,
        displaced_area_m2=displaced_area,
        dry_mass_kg_m=dry_mass,
        internal_fluid_mass_kg_m=fluid_mass,
        extra_mass_kg_m=extra_mass,
        dry_weight_n_m=dry_weight,
        internal_fluid_weight_n_m=fluid_weight,
        extra_weight_n_m=extra_weight,
        total_weight_n_m=total_weight,
        buoyancy_n_m=buoyancy,
        net_vertical_load_n_m=net_vertical,
        buoyancy_to_weight_ratio=b_over_w,
        formulas=formulas,
        gates=gates,
        reason=None,
    )


def _evaluate_static_bending(
    payload: StructuralScreeningInput,
    mat: MaterialResolution,
    r_o: float,
    r_i: float,
    wb: WeightBuoyancyResult,
) -> StaticBendingResult:
    d_o = payload.outer_diameter_m
    l_m = payload.span_length_m
    i_m4 = math.pi * (r_o**4 - r_i**4) / 4.0
    z_m3 = i_m4 / r_o
    q_static = abs(wb.net_vertical_load_n_m)

    m_max, v_max, delta_max = _beam_maxima(
        q_static, l_m, mat.youngs_modulus_pa * i_m4, payload.support_condition
    )
    sigma_b = m_max / z_m3
    tau_max = _hollow_circle_max_shear(v_max, r_o, r_i, wb.steel_area_m2)
    delta_over_l = delta_max / l_m
    l_over_d = l_m / d_o

    gates = [
        ValidityGate(
            gate_name="beam_slenderness_l_over_d",
            evaluated_operands={"L_over_D": l_over_d, "L_m": l_m, "D_m": d_o},
            operator=">=",
            threshold=10.0,
            source="Timoshenko & Gere, Mechanics of Materials; Roark's Ch. 8 (Euler-Bernoulli slenderness L/D >= 10)",
            passed=l_over_d >= 10.0,
            detail="Euler-Bernoulli beam bending neglects transverse shear deformation for L/D >= 10.",
        ),
        ValidityGate(
            gate_name="beam_small_deflection_delta_over_l",
            evaluated_operands={"delta_over_L": delta_over_l, "delta_max_m": delta_max, "L_m": l_m},
            operator="<=",
            threshold=0.02,
            source="Roark's Formulas for Stress and Strain (8th ed., Ch. 8 — linear small-deflection theory)",
            passed=delta_over_l <= 0.02,
            detail="Linear small-deflection beam equation requires delta/L <= 0.02.",
        ),
    ]

    all_pass = all(g.passed for g in gates)
    status: SubCheckVerdict = "pass" if all_pass else "not_evaluated"
    reason = (
        None
        if all_pass
        else f"Euler-Bernoulli beam applicability gate(s) failed: {', '.join(g.gate_name for g in gates if not g.passed)}."
    )

    formulas = [
        FormulaProvenance(
            name="Euler-Bernoulli uniform-load beam bending",
            equation="M_max = q*L^2/{8,12,2}; sigma_b = M_max/Z; delta_max = {5/384,1/384,1/8}*q*L^4/(E*I)",
            units="N*m, Pa, m",
            source="Roark's Formulas for Stress and Strain (8th ed., Table 8.1)",
        ),
        FormulaProvenance(
            name="Hollow circular transverse shear stress",
            equation="tau_max = 4*V_max/(3*A_s) * (r_o^2 + r_o*r_i + r_i^2)/(r_o^2 + r_i^2)",
            units="Pa",
            source="Gere & Timoshenko, Mechanics of Materials (Jourawski shear formula)",
        ),
    ]

    return StaticBendingResult(
        status=status,
        support_condition=payload.support_condition,
        second_moment_of_area_m4=i_m4,
        section_modulus_m3=z_m3,
        distributed_load_n_m=q_static,
        max_bending_moment_n_m=m_max if all_pass else None,
        max_shear_force_n=v_max if all_pass else None,
        max_bending_stress_pa=sigma_b if all_pass else None,
        max_shear_stress_pa=tau_max if all_pass else None,
        max_deflection_m=delta_max if all_pass else None,
        deflection_to_span_ratio=delta_over_l if all_pass else None,
        formulas=formulas,
        gates=gates,
        reason=reason,
    )


def _evaluate_wave_bending(
    payload: StructuralScreeningInput,
    mat: MaterialResolution,
    r_o: float,
    r_i: float,
    wb: WeightBuoyancyResult,
    static_b: StaticBendingResult,
) -> WaveBendingResult:
    bound_label = (
        "Conservative absolute bound |q_drag,max| + |q_inertia,max| (drag and inertia are 90 deg out of phase; "
        "not a simultaneous physical peak or measured site history)."
    )
    formulas = [
        FormulaProvenance(
            name="Linear Airy dispersion & Morison normal-incidence wave bound",
            equation="omega^2 = g*k*tanh(k*d); u_max = pi*H/T * cosh(k*(d-z))/sinh(k*d); q_wave,bound = 0.5*rho*Cd*D*u_max^2 + rho*Cm*(pi*D^2/4)*omega*u_max",
            units="rad/m, m/s, N/m, Pa",
            source="Dean & Dalrymple, Water Wave Mechanics; DNV-RP-C205 §3 & §6 (Morison et al., 1950)",
        )
    ]

    if payload.wave_height_m is None:
        gate = ValidityGate(
            gate_name="wave_inputs_present",
            evaluated_operands={
                "wave_height_m": None,
                "wave_period_s": None,
                "water_depth_m": None,
                "submergence_depth_m": None,
                "drag_coeff_cd": None,
                "inertia_coeff_cm": None,
            },
            operator="present",
            threshold="all regular-wave & Morison parameters required",
            source="DNV-RP-C205 §3 & §6 (no generic wave or Cd/Cm defaults permitted)",
            passed=False,
            detail=f"{_MISSING_DATA_LABEL}: regular-wave parameters were not supplied.",
        )
        return WaveBendingResult(
            status="not_evaluated",
            wave_incidence=payload.wave_incidence,
            conservative_bound_label=bound_label,
            formulas=formulas,
            gates=[gate],
            reason=f"{_MISSING_DATA_LABEL}: regular-wave loading parameters not supplied.",
        )

    assert payload.wave_period_s is not None
    assert payload.water_depth_m is not None
    assert payload.submergence_depth_m is not None
    assert payload.drag_coeff_cd is not None
    assert payload.inertia_coeff_cm is not None

    d_o = payload.outer_diameter_m
    h_w = payload.wave_height_m
    t_w = payload.wave_period_s
    depth = payload.water_depth_m
    z_sub = payload.submergence_depth_m
    cd = payload.drag_coeff_cd
    cm = payload.inertia_coeff_cm
    nu_w = (
        payload.water_kinematic_viscosity_m2_s
        if payload.water_kinematic_viscosity_m2_s is not None
        else DEFAULT_WATER_DYNAMIC_VISCOSITY_PA_S / payload.external_water_density_kg_m3
    )

    omega = 2.0 * math.pi / t_w
    k = _solve_airy_wave_number(omega, depth)
    wavelength = 2.0 * math.pi / k

    # Member centerline distance above seabed = depth - z_sub
    elev_above_bed = depth - z_sub
    if elev_above_bed >= 0.0:
        # Overflow-safe equivalent of cosh(k * (d - z)) / sinh(k * d) for all k*d > 0
        kd = k * depth
        cosh_over_sinh = (
            math.exp(-k * z_sub)
            * (1.0 + math.exp(-2.0 * k * elev_above_bed))
            / (-math.expm1(-2.0 * kd))
        )
        u_max = (math.pi * h_w / t_w) * cosh_over_sinh
    else:
        u_max = 0.0
    a_max = omega * u_max

    kc = u_max * t_w / d_o
    re = u_max * d_o / nu_w

    steepness = h_w / wavelength
    rel_depth = depth / wavelength
    h_over_d = h_w / depth
    d_over_lambda = d_o / wavelength

    gates = [
        ValidityGate(
            gate_name="wave_incidence_normal",
            evaluated_operands={"wave_incidence": payload.wave_incidence},
            operator="==",
            threshold="normal",
            source="Spec 501 / DNV-RP-C205 (normal-incidence Morison screening domain)",
            passed=payload.wave_incidence == "normal",
            detail="Only regular waves propagating normal to member axis are supported.",
        ),
        ValidityGate(
            gate_name="wave_submergence_below_swl",
            evaluated_operands={"submergence_depth_m": z_sub, "outer_radius_m": r_o, "wave_crest_elevation_m": h_w / 2.0},
            operator=">=",
            threshold=r_o + h_w / 2.0,
            source="Archimedes / Airy submerged domain (cylinder top below the linear wave crest, eta_max = H/2)",
            passed=z_sub >= r_o + h_w / 2.0,
            detail="Cylinder top must stay below the wave crest (z_sub >= D/2 + H/2).",
        ),
        ValidityGate(
            gate_name="wave_seabed_clearance",
            evaluated_operands={"submergence_depth_m": z_sub, "max_submergence_m": depth - r_o},
            operator="<=",
            threshold=depth - r_o,
            source="Airy water-column domain -d <= z <= 0",
            passed=z_sub <= depth - r_o,
            detail="Cylinder must remain above seabed (z_sub <= water_depth - D/2).",
        ),
        ValidityGate(
            gate_name="airy_wave_steepness",
            evaluated_operands={"H_over_lambda": steepness, "H_m": h_w, "lambda_m": wavelength},
            operator="<=",
            threshold=0.05,
            source="Dean & Dalrymple, Water Wave Mechanics; Le Mehaute linear Airy wave domain",
            passed=steepness <= 0.05,
            detail="Linear Airy theory requires low wave steepness H/lambda <= 0.05.",
        ),
        ValidityGate(
            gate_name="airy_relative_depth",
            evaluated_operands={"d_over_lambda": rel_depth, "d_m": depth, "lambda_m": wavelength},
            operator=">=",
            threshold=0.05,
            source="Dean & Dalrymple / DNV-RP-C205 §3.2 (non-cnoidal linear wave d/lambda >= 0.05)",
            passed=rel_depth >= 0.05,
            detail="Shallow-water waves with d/lambda < 0.05 fall outside linear Airy regime.",
        ),
        ValidityGate(
            gate_name="airy_non_breaking_depth",
            evaluated_operands={"H_over_d": h_over_d, "H_m": h_w, "d_m": depth},
            operator="<=",
            threshold=0.55,
            source="Shore Protection Manual / McCowan depth-limited breaking criterion (H/d <= 0.55)",
            passed=h_over_d <= 0.55,
            detail="Non-breaking linear wave requires H/d <= 0.55.",
        ),
        ValidityGate(
            gate_name="morison_slenderness_d_over_lambda",
            evaluated_operands={"D_over_lambda": d_over_lambda, "D_m": d_o, "lambda_m": wavelength},
            operator="<=",
            threshold=0.2,
            source="DNV-RP-C205 §6.1 / Morison et al. (1950) hydrodynamic compactness D/lambda <= 0.2",
            passed=d_over_lambda <= 0.2,
            detail="Diffraction dominates beyond D/lambda > 0.2.",
        ),
        ValidityGate(
            gate_name="morison_keulegan_carpenter",
            evaluated_operands={"KC": kc, "u_max_m_s": u_max, "T_s": t_w, "D_m": d_o},
            operator=">=",
            threshold=2.0,
            source="Sarpkaya & Isaacson, Mechanics of Wave Forces on Offshore Structures; DNV-RP-C205 §6.7",
            passed=kc >= 2.0,
            detail="Empirical oscillatory Morison drag-inertia calibration requires KC >= 2.0.",
        ),
        ValidityGate(
            gate_name="morison_reynolds",
            evaluated_operands={"Re": re, "u_max_m_s": u_max, "D_m": d_o, "nu_m2_s": nu_w},
            operator=">=",
            threshold=1.0e4,
            source="DNV-RP-C205 §6.7 / Sarpkaya & Isaacson (high-Re Morison coefficient regime)",
            passed=re >= 1.0e4,
            detail="Constant high-Re Morison coefficients require Re >= 1.0e4.",
        ),
        ValidityGate(
            gate_name="wave_beam_euler_bernoulli_valid",
            evaluated_operands={"static_bending_status": static_b.status},
            operator="==",
            threshold="pass",
            source="Roark's Ch. 8 / Timoshenko & Gere (wave bending reuses slender Euler-Bernoulli beam model)",
            passed=static_b.status == "pass",
            detail="Wave bending stress requires Euler-Bernoulli beam slenderness & small-deflection gates.",
        ),
    ]

    all_pass = all(g.passed for g in gates)
    q_drag = 0.5 * payload.external_water_density_kg_m3 * cd * d_o * u_max**2
    q_inertia = payload.external_water_density_kg_m3 * cm * (math.pi * d_o**2 / 4.0) * a_max
    q_bound = abs(q_drag) + abs(q_inertia)

    if not all_pass:
        failed = [g.gate_name for g in gates if not g.passed]
        return WaveBendingResult(
            status="not_evaluated",
            wave_incidence=payload.wave_incidence,
            conservative_bound_label=bound_label,
            wave_number_rad_m=k,
            wavelength_m=wavelength,
            orbital_velocity_max_m_s=u_max,
            orbital_acceleration_max_m_s2=a_max,
            keulegan_carpenter=kc,
            reynolds_number=re,
            q_drag_max_n_m=q_drag,
            q_inertia_max_n_m=q_inertia,
            q_wave_bound_n_m=q_bound,
            formulas=formulas,
            gates=gates,
            reason=f"Airy/Morison wave applicability gate(s) failed: {', '.join(failed)}.",
        )

    m_wave, v_wave, delta_wave = _beam_maxima(
        q_bound, payload.span_length_m, mat.youngs_modulus_pa * static_b.second_moment_of_area_m4, payload.support_condition
    )
    # Also enforce small deflection under combined static + wave bound
    total_delta_over_l = ((static_b.max_deflection_m or 0.0) + delta_wave) / payload.span_length_m
    combined_defl_gate = ValidityGate(
        gate_name="wave_combined_small_deflection",
        evaluated_operands={"total_delta_over_L": total_delta_over_l},
        operator="<=",
        threshold=0.02,
        source="Roark's Formulas for Stress and Strain (8th ed., Ch. 8 — linear small-deflection theory)",
        passed=total_delta_over_l <= 0.02,
        detail="Combined static + wave deflection must remain within linear small-deflection limit <= 0.02.",
    )
    gates.append(combined_defl_gate)
    if not combined_defl_gate.passed:
        return WaveBendingResult(
            status="not_evaluated",
            wave_incidence=payload.wave_incidence,
            conservative_bound_label=bound_label,
            wave_number_rad_m=k,
            wavelength_m=wavelength,
            orbital_velocity_max_m_s=u_max,
            orbital_acceleration_max_m_s2=a_max,
            keulegan_carpenter=kc,
            reynolds_number=re,
            q_drag_max_n_m=q_drag,
            q_inertia_max_n_m=q_inertia,
            q_wave_bound_n_m=q_bound,
            formulas=formulas,
            gates=gates,
            reason="Combined static + wave deflection exceeds linear small-deflection limit delta/L <= 0.02.",
        )

    sigma_wave = m_wave / static_b.section_modulus_m3
    tau_wave = _hollow_circle_max_shear(v_wave, r_o, r_i, wb.steel_area_m2)

    return WaveBendingResult(
        status="pass",
        wave_incidence=payload.wave_incidence,
        conservative_bound_label=bound_label,
        wave_number_rad_m=k,
        wavelength_m=wavelength,
        orbital_velocity_max_m_s=u_max,
        orbital_acceleration_max_m_s2=a_max,
        keulegan_carpenter=kc,
        reynolds_number=re,
        q_drag_max_n_m=q_drag,
        q_inertia_max_n_m=q_inertia,
        q_wave_bound_n_m=q_bound,
        max_wave_moment_n_m=m_wave,
        max_wave_shear_n=v_wave,
        cyclic_bending_stress_amplitude_pa=sigma_wave,
        max_wave_shear_stress_pa=tau_wave,
        formulas=formulas,
        gates=gates,
        reason=None,
    )


def _evaluate_static_utilisation(
    payload: StructuralScreeningInput,
    mat: MaterialResolution,
    r_o: float,
    r_i: float,
    ring: RingCheckResult,
    static_b: StaticBendingResult,
    wave_b: WaveBendingResult,
) -> StaticUtilisationResult:
    allowable = mat.yield_strength_pa / payload.safety_factor_static
    formulas = [
        FormulaProvenance(
            name="Combined von Mises static utilisation",
            equation="sigma_vM = sqrt(0.5*((sigma_theta-sigma_r)^2 + (sigma_r-sigma_z)^2 + (sigma_z-sigma_theta)^2) + 3*tau^2); eta = sigma_vM / (sigma_y / SF)",
            units="Pa, 1",
            source="Shigley's Mechanical Engineering Design (11th ed., Ch. 5 — distortion-energy theory)",
        )
    ]

    wave_requested = payload.wave_height_m is not None
    gates = [
        ValidityGate(
            gate_name="static_bending_valid",
            evaluated_operands={"static_bending_status": static_b.status},
            operator="==",
            threshold="pass",
            source="Euler-Bernoulli beam validity gates",
            passed=static_b.status == "pass",
            detail="Combined bending axial stress requires static_bending gates to pass.",
        ),
        ValidityGate(
            gate_name="wave_load_valid_if_requested",
            evaluated_operands={
                "wave_requested": str(wave_requested),
                "wave_bending_status": wave_b.status,
            },
            operator="==",
            threshold="pass (when wave requested)",
            source="Airy/Morison wave validity gates",
            passed=(not wave_requested) or wave_b.status == "pass",
            detail="If wave inputs are supplied, wave load combination requires valid Airy/Morison gates.",
        ),
    ]

    if not all(g.passed for g in gates):
        failed = [g.gate_name for g in gates if not g.passed]
        return StaticUtilisationResult(
            status="not_evaluated",
            allowable_stress_pa=allowable,
            safety_factor_static=payload.safety_factor_static,
            formulas=formulas,
            gates=gates,
            reason=f"Cannot combine unvalidated stress components: {', '.join(failed)}.",
        )

    assert static_b.max_bending_stress_pa is not None
    assert static_b.max_shear_stress_pa is not None
    sigma_b_total = static_b.max_bending_stress_pa + (
        wave_b.cyclic_bending_stress_amplitude_pa or 0.0
    )
    tau_total = static_b.max_shear_stress_pa + (wave_b.max_wave_shear_stress_pa or 0.0)
    inner_scale = r_i / r_o

    locations = {
        "inner_top": _von_mises(
            ring.sigma_theta_inner_pa,
            ring.sigma_r_inner_pa,
            ring.sigma_z_pressure_pa + sigma_b_total * inner_scale,
            0.0,
        ),
        "inner_bottom": _von_mises(
            ring.sigma_theta_inner_pa,
            ring.sigma_r_inner_pa,
            ring.sigma_z_pressure_pa - sigma_b_total * inner_scale,
            0.0,
        ),
        "inner_neutral": _von_mises(
            ring.sigma_theta_inner_pa,
            ring.sigma_r_inner_pa,
            ring.sigma_z_pressure_pa,
            tau_total,
        ),
        "outer_top": _von_mises(
            ring.sigma_theta_outer_pa,
            ring.sigma_r_outer_pa,
            ring.sigma_z_pressure_pa + sigma_b_total,
            0.0,
        ),
        "outer_bottom": _von_mises(
            ring.sigma_theta_outer_pa,
            ring.sigma_r_outer_pa,
            ring.sigma_z_pressure_pa - sigma_b_total,
            0.0,
        ),
        "outer_neutral": _von_mises(
            ring.sigma_theta_outer_pa,
            ring.sigma_r_outer_pa,
            ring.sigma_z_pressure_pa,
            tau_total,
        ),
    }
    crit_loc, max_vm = max(locations.items(), key=lambda item: item[1])
    eta = max_vm / allowable
    status: SubCheckVerdict = "fail" if eta > 1.0 else "pass"
    reason = (
        f"Combined von Mises stress ({max_vm:.3e} Pa at {crit_loc}) exceeds allowable yield/SF ({allowable:.3e} Pa)."
        if status == "fail"
        else None
    )

    return StaticUtilisationResult(
        status=status,
        allowable_stress_pa=allowable,
        safety_factor_static=payload.safety_factor_static,
        max_von_mises_pa=max_vm,
        critical_location=crit_loc,
        utilisation_ratio=eta,
        locations_von_mises_pa=locations,
        formulas=formulas,
        gates=gates,
        reason=reason,
    )


def _evaluate_cyclic_utilisation(
    payload: StructuralScreeningInput,
    mat: MaterialResolution,
    ring: RingCheckResult,
    static_b: StaticBendingResult,
    wave_b: WaveBendingResult,
) -> CyclicUtilisationResult:
    formulas = [
        FormulaProvenance(
            name="Modified Goodman mean-stress correction & Basquin S-N fatigue",
            equation="sigma_ar = sigma_a / (1 - max(0, sigma_m)/S_ut); S_a,allow(N) = S_ref*(N_ref/N)^(1/m); D = N/N_allow",
            units="Pa, cycles, 1",
            source="Shigley's Mechanical Engineering Design (11th ed., Ch. 6); ASTM E739",
        )
    ]

    missing: list[str] = []
    if mat.ultimate_tensile_strength_pa is None:
        missing.append("ultimate_tensile_strength_pa")
    sn_source = payload.sn_curve_source.strip() if payload.sn_curve_source else ""
    sn_app = payload.sn_applicability.strip() if payload.sn_applicability else ""
    if not sn_source:
        missing.append("sn_curve_source")
    if not sn_app:
        missing.append("sn_applicability")

    slope_m: float | None = payload.sn_slope_m
    if slope_m is None and payload.fatigue_strength_exponent_b is not None:
        slope_m = -1.0 / payload.fatigue_strength_exponent_b
    if slope_m is None:
        missing.append("sn_slope_m_or_fatigue_strength_exponent_b")
    if payload.sn_reference_stress_pa is None:
        missing.append("sn_reference_stress_pa")
    if payload.sn_reference_cycles is None:
        missing.append("sn_reference_cycles")
    if payload.design_cycles is None:
        missing.append("design_cycles")

    supplied_amplitude = (
        0.5 * payload.cyclic_stress_range_pa
        if payload.cyclic_stress_range_pa is not None else None
    )
    wave_amplitude = (
        wave_b.cyclic_bending_stress_amplitude_pa
        if wave_b.status == "pass" else None
    )
    sigma_a = max(value for value in (supplied_amplitude, wave_amplitude) if value is not None) if (
        supplied_amplitude is not None or wave_amplitude is not None
    ) else None
    if sigma_a is None:
        missing.append("cyclic_stress_range_pa_or_valid_wave_bending")

    data_gate = ValidityGate(
        gate_name="fatigue_data_complete",
        evaluated_operands={
            "missing": ", ".join(missing) if missing else "none",
            "sn_curve_source": sn_source or None,
            "sn_applicability": sn_app or None,
        },
        operator="==",
        threshold="all sourced S-N, UTS, and cyclic history fields present",
        source="Shigley's Mechanical Engineering Design (11th ed., Ch. 6) — no generic fatigue defaults",
        passed=len(missing) == 0,
        detail=(
            f"{_MISSING_DATA_LABEL}: {', '.join(missing)}"
            if missing
            else "All required sourced S-N curve, UTS, and cyclic history fields provided."
        ),
    )
    if not data_gate.passed:
        return CyclicUtilisationResult(
            status="not_evaluated",
            sn_curve_source=sn_source or None,
            sn_applicability=sn_app or None,
            design_cycles=payload.design_cycles,
            formulas=formulas,
            gates=[data_gate],
            reason=f"{_MISSING_DATA_LABEL}: missing {', '.join(missing)}.",
        )

    assert mat.ultimate_tensile_strength_pa is not None
    assert slope_m is not None
    assert payload.sn_reference_stress_pa is not None
    assert payload.sn_reference_cycles is not None
    assert payload.design_cycles is not None
    assert sigma_a is not None

    if payload.cyclic_mean_stress_pa is not None:
        sigma_m = payload.cyclic_mean_stress_pa
    else:
        sigma_m = ring.sigma_z_pressure_pa + (static_b.max_bending_stress_pa or 0.0)
    sigma_m_eff = max(0.0, sigma_m)

    n_min = payload.sn_min_cycles if payload.sn_min_cycles is not None else DEFAULT_SN_MIN_CYCLES
    n_max = payload.sn_max_cycles if payload.sn_max_cycles is not None else DEFAULT_SN_MAX_CYCLES
    n_design = payload.design_cycles

    gates = [
        data_gate,
        ValidityGate(
            gate_name="sn_cycle_lower_bound",
            evaluated_operands={"design_cycles": n_design, "sn_min_cycles": n_min},
            operator=">=",
            threshold=n_min,
            source="Shigley's Mechanical Engineering Design (11th ed., Ch. 6) / ASTM E739 (Basquin HCF N >= N_min)",
            passed=n_design >= n_min,
            detail="Basquin high-cycle S-N regime does not cover low-cycle plasticity below N_min.",
        ),
        ValidityGate(
            gate_name="sn_cycle_upper_bound",
            evaluated_operands={"design_cycles": n_design, "sn_max_cycles": n_max},
            operator="<=",
            threshold=n_max,
            source="Shigley's Mechanical Engineering Design (11th ed., Ch. 6) / ASTM E739 (S-N curve upper limit)",
            passed=n_design <= n_max,
            detail="S-N curve extrapolation beyond N_max is unvalidated.",
        ),
        ValidityGate(
            gate_name="goodman_mean_stress_bound",
            evaluated_operands={
                "effective_mean_stress_pa": sigma_m_eff,
                "ultimate_tensile_strength_pa": mat.ultimate_tensile_strength_pa,
            },
            operator="<",
            threshold=mat.ultimate_tensile_strength_pa,
            source="Modified Goodman relation (Shigley's Mechanical Engineering Design, Ch. 6: sigma_m < S_ut)",
            passed=sigma_m_eff < mat.ultimate_tensile_strength_pa,
            detail="Goodman correction requires mean tensile stress strictly below UTS.",
        ),
    ]

    if not all(g.passed for g in gates):
        failed = [g.gate_name for g in gates if not g.passed]
        return CyclicUtilisationResult(
            status="not_evaluated",
            stress_amplitude_pa=sigma_a,
            mean_stress_pa=sigma_m,
            design_cycles=n_design,
            sn_curve_source=sn_source,
            sn_applicability=sn_app,
            formulas=formulas,
            gates=gates,
            reason=f"S-N / Goodman applicability gate(s) failed: {', '.join(failed)}.",
        )

    sigma_ar = sigma_a / (1.0 - sigma_m_eff / mat.ultimate_tensile_strength_pa)
    s_allow = payload.sn_reference_stress_pa * (payload.sn_reference_cycles / n_design) ** (1.0 / slope_m)
    stress_util = sigma_ar / s_allow
    if sigma_ar > 0.0:
        n_allow = payload.sn_reference_cycles * (payload.sn_reference_stress_pa / sigma_ar) ** slope_m
        miner_damage = n_design / n_allow
    else:
        n_allow = None
        miner_damage = 0.0

    status: SubCheckVerdict = "fail" if stress_util > 1.0 else "pass"
    reason = (
        f"Goodman equivalent cyclic stress ({sigma_ar:.3e} Pa) exceeds S-N allowable ({s_allow:.3e} Pa) at {n_design:.3e} cycles."
        if status == "fail"
        else None
    )

    return CyclicUtilisationResult(
        status=status,
        stress_amplitude_pa=sigma_a,
        mean_stress_pa=sigma_m,
        goodman_equivalent_stress_pa=sigma_ar,
        allowable_amplitude_at_design_cycles_pa=s_allow,
        allowable_cycles=n_allow,
        design_cycles=n_design,
        stress_utilisation_ratio=stress_util,
        miner_damage_ratio=miner_damage,
        sn_curve_source=sn_source,
        sn_applicability=sn_app,
        formulas=formulas,
        gates=gates,
        reason=reason,
    )


def _load_artifact_json_within_data_root(stored_path_raw: Any) -> dict[str, Any] | None:
    try:
        raw_path = Path(str(stored_path_raw))
        data_root = build_paths().data_root.resolve()
        resolved = (data_root / raw_path if not raw_path.is_absolute() else raw_path).resolve()
        resolved.relative_to(data_root)
        if not resolved.is_file():
            return None
        parsed = json.loads(resolved.read_text(encoding="utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _compare_loads_against_screening(
    payload: StructuralScreeningInput,
    analysis_spec: dict[str, Any],
    input_payload: dict[str, Any],
    part_id: str,
    static_b: StaticBendingResult,
    wave_b: WaveBendingResult,
) -> bool:
    # BLUECAD v0 can prove a pressure-only open-end case. Descriptive screening_case
    # fields are consistency evidence, never a substitute for solver inputs.
    loads = analysis_spec.get("loads")
    if not isinstance(loads, list) or not loads:
        return False
    if payload.wave_height_m is not None or payload.external_pressure_pa > 0.0:
        return False
    if payload.pressure_end_condition != "open_end" or abs(static_b.distributed_load_n_m) > 1.0e-3:
        return False
    for meta in (analysis_spec.get("screening_case"), input_payload.get("screening_case"), analysis_spec.get("load_case")):
        if meta is None:
            continue
        if not isinstance(meta, dict):
            return False
        for field, expected in (("internal_pressure_pa", payload.internal_pressure_pa), ("external_pressure_pa", 0.0)):
            if field in meta:
                try:
                    value = float(meta[field])
                except (TypeError, ValueError):
                    return False
                if not math.isfinite(value) or not math.isclose(value, expected, rel_tol=_GEOMETRY_REL_TOL, abs_tol=_LOAD_ABS_TOL_PA):
                    return False
        if meta.get("pressure_end_condition", "open_end") != "open_end" or meta.get("wave_included", False) is not False:
            return False
        if "distributed_load_n_m" in meta:
            try:
                q_meta = float(meta["distributed_load_n_m"])
            except (TypeError, ValueError):
                return False
            if not math.isfinite(q_meta) or not math.isclose(q_meta, 0.0, abs_tol=1.0e-3):
                return False
    if len(loads) != 1 or not isinstance(loads[0], dict):
        return False
    load = loads[0]
    if load.get("type") != "pressure" or load.get("pressure") is None:
        return False
    if str(load.get("port_label", "")) not in {f"{part_id}.bore", f"{part_id}.inner", "bore", "inner"}:
        return False
    try:
        pressure = float(load["pressure"]) * 1.0e6
    except (TypeError, ValueError):
        return False
    return math.isfinite(pressure) and math.isclose(
        pressure, payload.internal_pressure_pa, rel_tol=_GEOMETRY_REL_TOL, abs_tol=_LOAD_ABS_TOL_PA,
    )


def _evaluate_fem_x10_check(
    connection: sqlite3.Connection,
    workspace_id: str,
    payload: StructuralScreeningInput,
    mat: MaterialResolution,
    ring: RingCheckResult,
    static_b: StaticBendingResult,
    wave_b: WaveBendingResult,
    static_u: StaticUtilisationResult,
) -> FemX10CheckResult:
    assert payload.fem_comparison is not None
    run_id = payload.fem_comparison.run_id
    req_loc = payload.fem_comparison.sample_location
    checks: dict[str, bool] = {
        "workspace_run_found": False,
        "units_verified": False,
        "geometry_matched": False,
        "support_matched": False,
        "material_matched": False,
        "load_case_matched": False,
        "stress_measure_von_mises": False,
        "sample_location_matched": False,
    }

    def _not_eval(reason: str) -> FemX10CheckResult:
        return FemX10CheckResult(
            status="not_evaluated",
            run_id=run_id,
            sample_location=req_loc,
            metadata_checks=checks,
            reason=reason,
        )

    run_row = connection.execute(
        """
        SELECT id, workspace_id, status, input_payload, parameter_payload
        FROM simulation_runs
        WHERE id = ? AND workspace_id = ?
        """,
        (run_id, workspace_id),
    ).fetchone()
    if run_row is None:
        return _not_eval("Persisted FEM run not found in this workspace.")
    checks["workspace_run_found"] = True

    ev_row = connection.execute(
        """
        SELECT report_artifact_id
        FROM evidence_records
        WHERE workspace_id = ? AND source_run_id = ? AND kind = 'fem_static_v0'
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (workspace_id, run_id),
    ).fetchone()
    if ev_row is None or not ev_row["report_artifact_id"]:
        return _not_eval("Persisted FEM evidence record (fem_static_v0) is missing.")

    art_row = connection.execute(
        "SELECT stored_path FROM artifacts WHERE id = ? AND workspace_id = ?",
        (str(ev_row["report_artifact_id"]), workspace_id),
    ).fetchone()
    if art_row is None:
        return _not_eval("Persisted FEM report artifact not found in workspace.")
    fem_payload = _load_artifact_json_within_data_root(art_row["stored_path"])
    if fem_payload is None:
        return _not_eval("Persisted FEM report artifact is missing or unreadable.")

    raw_summary = fem_payload.get("result_summary")
    summary: dict[str, Any] = raw_summary if isinstance(raw_summary, dict) else fem_payload
    if summary.get("verdict") != "pass" or summary.get("analysis_type") != "static":
        return _not_eval("FEM run did not succeed as a static CalculiX analysis.")

    try:
        input_payload = json.loads(str(run_row["input_payload"] or "{}"))
        analysis_spec = json.loads(str(run_row["parameter_payload"] or "{}"))
    except (ValueError, TypeError):
        return _not_eval("FEM run metadata JSON is malformed.")
    if not isinstance(input_payload, dict) or not isinstance(analysis_spec, dict):
        return _not_eval("FEM run metadata must be JSON objects.")

    # Units check (BLUECAD v0 mm/N/kg/MPa -> SI)
    if (
        analysis_spec.get("schema_version") != "bluecad_analysis_spec_v0_1"
        or summary.get("schema_version") != "bluecad_result_summary_v0_1"
    ):
        return _not_eval("FEM run lacks BLUECAD v0 unit-contract schema identifiers.")
    explicit_units = summary.get("units") or analysis_spec.get("units")
    if isinstance(explicit_units, dict):
        if explicit_units.get("stress") not in (None, "MPa") or explicit_units.get("length") not in (None, "mm"):
            return _not_eval("FEM run units do not match BLUECAD v0 (mm, MPa).")
    checks["units_verified"] = True

    # Geometry check from candidate spec artifact or explicit geometry summary
    geom_meta = analysis_spec.get("screening_geometry") or input_payload.get("screening_geometry")
    part_id = "tube"
    fem_d_m: float | None = None
    fem_t_m: float | None = None
    fem_l_m: float | None = None

    cand_id = input_payload.get("candidate_id")
    attempt_id = input_payload.get("attempt_id")
    spec_doc: dict[str, Any] | None = None
    if isinstance(attempt_id, str) and attempt_id:
        att = connection.execute(
            """
            SELECT a.spec_artifact_id
            FROM bluecad_attempts a
            JOIN bluecad_candidates c ON c.id = a.candidate_id
            WHERE a.id = ? AND c.workspace_id = ?
            """,
            (attempt_id, workspace_id),
        ).fetchone()
        if att and att["spec_artifact_id"]:
            s_art = connection.execute(
                "SELECT stored_path FROM artifacts WHERE id = ? AND workspace_id = ?",
                (str(att["spec_artifact_id"]), workspace_id),
            ).fetchone()
            if s_art:
                spec_doc = _load_artifact_json_within_data_root(s_art["stored_path"])
    if spec_doc is None and isinstance(cand_id, str) and cand_id:
        cand = connection.execute(
            "SELECT spec_artifact_id FROM bluecad_candidates WHERE id = ? AND workspace_id = ?",
            (cand_id, workspace_id),
        ).fetchone()
        if cand and cand["spec_artifact_id"]:
            s_art = connection.execute(
                "SELECT stored_path FROM artifacts WHERE id = ? AND workspace_id = ?",
                (str(cand["spec_artifact_id"]), workspace_id),
            ).fetchone()
            if s_art:
                spec_doc = _load_artifact_json_within_data_root(s_art["stored_path"])

    if isinstance(spec_doc, dict):
        parts = spec_doc.get("parts")
        if not isinstance(parts, list) or len(parts) != 1 or not isinstance(parts[0], dict):
            return _not_eval("FEM GeometrySpec is not a single uniform circular span.")
        part = parts[0]
        if part.get("kind") != "tube_run" or not isinstance(part.get("params"), dict):
            return _not_eval("FEM GeometrySpec part is not a circular tube_run.")
        part_id = str(part.get("part_id") or part_id)
        p = part["params"]
        if all(isinstance(p.get(k), (int, float)) for k in ("outer_d", "wall_t", "length")):
            fem_d_m = float(p["outer_d"]) / 1000.0
            fem_t_m = float(p["wall_t"]) / 1000.0
            fem_l_m = float(p["length"]) / 1000.0
    elif isinstance(geom_meta, dict):
        if geom_meta.get("cross_section") not in (None, "circular_uniform"):
            return _not_eval("FEM geometry cross_section is not circular_uniform.")
        if all(isinstance(geom_meta.get(k), (int, float)) for k in ("outer_diameter_m", "wall_thickness_m", "span_length_m")):
            fem_d_m = float(geom_meta["outer_diameter_m"])
            fem_t_m = float(geom_meta["wall_thickness_m"])
            fem_l_m = float(geom_meta["span_length_m"])
        elif all(isinstance(geom_meta.get(k), (int, float)) for k in ("outer_d_mm", "wall_t_mm", "length_mm")):
            fem_d_m = float(geom_meta["outer_d_mm"]) / 1000.0
            fem_t_m = float(geom_meta["wall_t_mm"]) / 1000.0
            fem_l_m = float(geom_meta["length_mm"]) / 1000.0

    if fem_d_m is None or fem_t_m is None or fem_l_m is None:
        return _not_eval("FEM run lacks input geometry dimensions.")

    if not (
        math.isclose(fem_d_m, payload.outer_diameter_m, rel_tol=_GEOMETRY_REL_TOL)
        and math.isclose(fem_t_m, payload.wall_thickness_m, rel_tol=_GEOMETRY_REL_TOL)
        and math.isclose(fem_l_m, payload.span_length_m, rel_tol=_GEOMETRY_REL_TOL)
    ):
        return _not_eval("FEM input geometry differs from screening dimensions.")
    checks["geometry_matched"] = True

    # Support condition check
    bcs = analysis_spec.get("bcs")
    if isinstance(bcs, list) and bcs and all(isinstance(bc, dict) and bc.get("kind") == "fixed" for bc in bcs):
        fixed_ports = {
            str(bc.get("port_label"))
            for bc in bcs
            if isinstance(bc, dict) and bc.get("kind") == "fixed"
        }
        inferred_support: SupportCondition | None = None
        if fixed_ports == {f"{part_id}.port_a", f"{part_id}.port_b"}:
            inferred_support = "fixed_fixed"
        elif fixed_ports in ({f"{part_id}.port_a"}, {f"{part_id}.port_b"}):
            inferred_support = "cantilever"
        if inferred_support != payload.support_condition:
            return _not_eval("FEM boundary conditions do not match screening support_condition.")
        screening_case = analysis_spec.get("screening_case")
        if screening_case is not None and not isinstance(screening_case, dict):
            return _not_eval("FEM screening_case metadata must be a JSON object.")
        for declared in ((screening_case or {}).get("support_condition"), input_payload.get("support_condition")):
            if declared is not None and declared != inferred_support:
                return _not_eval("FEM support metadata conflicts with actual boundary conditions.")
        checks["support_matched"] = True
    else:
        return _not_eval("FEM run lacks supported actual boundary conditions.")

    # Material check (MPa -> Pa, tonne/mm^3 -> kg/m^3)
    fem_mat = analysis_spec.get("material")
    if not isinstance(fem_mat, dict):
        return _not_eval("FEM run lacks material metadata.")
    try:
        fem_e_pa = float(fem_mat["E"]) * 1.0e6
        fem_nu = float(fem_mat["nu"])
        fem_rho = float(fem_mat["rho"]) * 1.0e12
        fem_sy_pa = float(fem_mat["yield_strength"]) * 1.0e6
    except (KeyError, TypeError, ValueError):
        return _not_eval("FEM material metadata is incomplete.")
    if not (
        math.isclose(fem_e_pa, mat.youngs_modulus_pa, rel_tol=1.0e-3)
        and math.isclose(fem_nu, mat.poisson_ratio, rel_tol=1.0e-3, abs_tol=1.0e-4)
        and math.isclose(fem_rho, mat.density_kg_m3, rel_tol=1.0e-3)
        and math.isclose(fem_sy_pa, mat.yield_strength_pa, rel_tol=1.0e-3)
    ):
        return _not_eval("FEM material properties differ from screening material.")
    checks["material_matched"] = True

    # Load case check
    if not _compare_loads_against_screening(payload, analysis_spec, input_payload, part_id, static_b, wave_b):
        return _not_eval("FEM load case metadata is missing or does not match screening load case.")
    checks["load_case_matched"] = True

    # Stress measure & sample location check (reject global-only peaks without sample_location)
    comparable_locations = dict(static_u.locations_von_mises_pa)
    if comparable_locations:
        comparable_locations["inner_bore"] = max(
            comparable_locations["inner_top"],
            comparable_locations["inner_bottom"],
            comparable_locations["inner_neutral"],
        )
        comparable_locations["outer_wall"] = max(
            comparable_locations["outer_top"],
            comparable_locations["outer_bottom"],
            comparable_locations["outer_neutral"],
        )
    else:
        return _not_eval("Screening static_utilisation is not evaluated; cannot compare FEM stress.")

    sampled_entries = summary.get("sampled_locations")
    chosen_location: str | None = None
    fem_mpa: float | None = None
    stress_measure: str | None = None

    if isinstance(sampled_entries, list) and sampled_entries:
        matched_entries: list[dict[str, Any]] = []
        for entry in sampled_entries:
            if not isinstance(entry, dict):
                continue
            loc = entry.get("location") or entry.get("sample_location")
            if req_loc is not None and loc != req_loc:
                continue
            matched_entries.append(entry)
        if len(matched_entries) != 1:
            return _not_eval(
                "FEM run has zero or ambiguous sampled locations; specify a matching sample_location."
            )
        selected = matched_entries[0]
        chosen_location = str(selected.get("location") or selected.get("sample_location") or "")
        stress_measure = str(selected.get("stress_measure") or "von_mises")
        raw_val = selected.get("value_mpa", selected.get("value"))
        if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
            fem_mpa = float(raw_val)
    else:
        max_vm = summary.get("max_von_mises")
        if not isinstance(max_vm, dict):
            return _not_eval("FEM summary lacks max_von_mises data.")
        loc = max_vm.get("sample_location") or summary.get("sample_location")
        if not isinstance(loc, str) or not loc.strip():
            return _not_eval(
                "Global-only FEM peak lacks sample_location metadata; cannot verify spatial correspondence."
            )
        chosen_location = loc.strip()
        if req_loc is not None and chosen_location != req_loc:
            return _not_eval(f"Requested sample_location '{req_loc}' does not match FEM run '{chosen_location}'.")
        stress_measure = str(max_vm.get("stress_measure") or summary.get("stress_measure") or "von_mises")
        raw_val = max_vm.get("value")
        if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
            fem_mpa = float(raw_val)

    if stress_measure != "von_mises":
        return _not_eval(f"FEM stress measure '{stress_measure}' is not 'von_mises'.")
    checks["stress_measure_von_mises"] = True

    if not chosen_location or chosen_location not in comparable_locations:
        return _not_eval(
            f"FEM sample_location '{chosen_location}' is missing or has no matching screening location."
        )
    if fem_mpa is None or not math.isfinite(fem_mpa) or fem_mpa < 0.0:
        return _not_eval("FEM sampled von Mises stress value is missing or invalid.")
    checks["sample_location_matched"] = True

    fem_pa = fem_mpa * 1.0e6
    est_pa = comparable_locations[chosen_location]

    if est_pa == 0.0 and fem_pa == 0.0:
        ratio: float | None = 1.0
        over_10x = False
    elif est_pa == 0.0 or fem_pa == 0.0:
        ratio = None
        over_10x = True
    else:
        ratio = max(fem_pa / est_pa, est_pa / fem_pa)
        over_10x = ratio > 10.0

    status: SubCheckVerdict = "warning" if over_10x else "pass"
    reason = (
        f"FEM von Mises at '{chosen_location}' ({fem_pa:.3e} Pa) differs by >10x from screening ({est_pa:.3e} Pa)."
        if over_10x
        else None
    )

    return FemX10CheckResult(
        status=status,
        run_id=run_id,
        stress_measure=stress_measure,
        sample_location=chosen_location,
        screening_estimate_pa=est_pa,
        fem_peak_mpa=fem_mpa,
        fem_peak_pa=fem_pa,
        ratio=ratio,
        discrepancy_over_10x=over_10x,
        metadata_checks=checks,
        reason=reason,
    )


def evaluate_structural_screening(
    payload: StructuralScreeningInput,
    *,
    workspace_id: str | None = None,
    connection: sqlite3.Connection | None = None,
) -> StructuralScreeningResult:
    """Evaluate all deterministic closed-form structural screening sub-checks."""
    if payload.fem_comparison is not None and workspace_id is None:
        raise ValueError("workspace_id is required for workspace-scoped fem_comparison.")

    mat = _resolve_material(payload, workspace_id=workspace_id, connection=connection)
    r_o = payload.outer_diameter_m / 2.0
    r_i = r_o - payload.wall_thickness_m

    ring = _evaluate_ring(payload, mat, r_o, r_i)
    wb = _evaluate_weight_buoyancy(payload, mat, r_o, r_i)
    static_b = _evaluate_static_bending(payload, mat, r_o, r_i, wb)
    wave_b = _evaluate_wave_bending(payload, mat, r_o, r_i, wb, static_b)
    static_u = _evaluate_static_utilisation(payload, mat, r_o, r_i, ring, static_b, wave_b)
    cyclic_u = _evaluate_cyclic_utilisation(payload, mat, ring, static_b, wave_b)

    fem_check: FemX10CheckResult | None = None
    if payload.fem_comparison is not None:
        assert workspace_id is not None
        if connection is None:
            with open_sqlite_connection() as owned:
                fem_check = _evaluate_fem_x10_check(
                    owned, workspace_id, payload, mat, ring, static_b, wave_b, static_u
                )
        else:
            fem_check = _evaluate_fem_x10_check(
                connection, workspace_id, payload, mat, ring, static_b, wave_b, static_u
            )

    sub_checks: list[tuple[str, SubCheckVerdict, str | None]] = [
        ("ring", ring.status, ring.reason),
        ("weight_and_buoyancy", wb.status, wb.reason),
        ("static_bending", static_b.status, static_b.reason),
        ("wave_bending", wave_b.status, wave_b.reason),
        ("static_utilisation", static_u.status, static_u.reason),
        ("cyclic_utilisation", cyclic_u.status, cyclic_u.reason),
    ]
    if fem_check is not None:
        sub_checks.append(("fem_x10_check", fem_check.status, fem_check.reason))

    statuses = {s for _, s, _ in sub_checks}
    blocking_reasons = [
        f"{name}: {reason or status}"
        for name, status, reason in sub_checks
        if status != "pass"
    ]

    if "fail" in statuses:
        overall_verdict: OverallVerdict = "fail"
        recommendation: Recommendation = "revise_geometry_first"
    elif "not_evaluated" in statuses:
        overall_verdict = "not_evaluated"
        recommendation = "resolve_unvalidated_assumptions"
    elif "warning" in statuses:
        overall_verdict = "warning"
        recommendation = "resolve_unvalidated_assumptions"
    else:
        overall_verdict = "pass"
        recommendation = "proceed_to_fem"

    return StructuralScreeningResult(
        domain={
            "member_orientation": payload.member_orientation,
            "submergence_state": payload.submergence_state,
            "motion_state": payload.motion_state,
            "cross_section": payload.cross_section,
        },
        material=mat,
        ring=ring,
        weight_and_buoyancy=wb,
        static_bending=static_b,
        wave_bending=wave_b,
        static_utilisation=static_u,
        cyclic_utilisation=cyclic_u,
        fem_x10_check=fem_check,
        overall_verdict=overall_verdict,
        recommendation=recommendation,
        blocking_reasons=blocking_reasons,
    )


def run_workspace_structural_screening(
    workspace_id: str,
    payload: StructuralScreeningInput,
) -> StructuralScreeningResult:
    """Resolve workspace, verify existence, and run structural screening."""
    with open_sqlite_connection() as connection:
        ensure_workspace_exists(connection, workspace_id)
        try:
            return evaluate_structural_screening(
                payload, workspace_id=workspace_id, connection=connection
            )
        except HTTPException:
            raise
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
