import { request } from "./studio";

export type SupportCondition = "simply_supported" | "fixed_fixed" | "cantilever";
export type PressureEndCondition = "open_end" | "closed_end";
export type SubCheckVerdict = "pass" | "warning" | "fail" | "not_evaluated";
export type OverallVerdict = "pass" | "warning" | "fail" | "not_evaluated";
export type ScreeningRecommendation =
  | "proceed_to_fem"
  | "revise_geometry_first"
  | "resolve_unvalidated_assumptions";

export type FemComparisonInput = {
  run_id: string;
  sample_location?: string | null;
};

export type StructuralScreeningInput = {
  member_orientation?: "horizontal";
  submergence_state?: "fully_submerged";
  motion_state?: "stationary";
  cross_section?: "circular_uniform";
  outer_diameter_m: number;
  wall_thickness_m: number;
  span_length_m: number;
  support_condition: SupportCondition;
  fill_fraction: number;
  internal_fluid_density_kg_m3: number;
  external_water_density_kg_m3: number;
  extra_distributed_mass_kg_m?: number;
  water_kinematic_viscosity_m2_s?: number | null;
  material_id?: string | null;
  youngs_modulus_pa?: number | null;
  poisson_ratio?: number | null;
  density_kg_m3?: number | null;
  yield_strength_pa?: number | null;
  ultimate_tensile_strength_pa?: number | null;
  internal_pressure_pa: number;
  external_pressure_pa: number;
  pressure_end_condition: PressureEndCondition;
  safety_factor_static?: number;
  wave_height_m?: number | null;
  wave_period_s?: number | null;
  water_depth_m?: number | null;
  submergence_depth_m?: number | null;
  wave_incidence?: "normal";
  drag_coeff_cd?: number | null;
  inertia_coeff_cm?: number | null;
  sn_curve_source?: string | null;
  sn_applicability?: string | null;
  sn_slope_m?: number | null;
  fatigue_strength_exponent_b?: number | null;
  sn_reference_stress_pa?: number | null;
  sn_reference_cycles?: number | null;
  sn_min_cycles?: number | null;
  sn_max_cycles?: number | null;
  cyclic_stress_range_pa?: number | null;
  cyclic_mean_stress_pa?: number | null;
  design_cycles?: number | null;
  fem_comparison?: FemComparisonInput | null;
};

export type ValidityGate = {
  gate_name: string;
  evaluated_operands: Record<string, number | string | null>;
  operator: string;
  threshold: number | string;
  source: string;
  passed: boolean;
  detail: string;
};

export type FormulaProvenance = {
  name: string;
  equation: string;
  units: string;
  source: string;
};

export type MaterialResolution = {
  mode: "materials_library" | "explicit";
  material_id: string | null;
  name: string;
  youngs_modulus_pa: number;
  poisson_ratio: number;
  density_kg_m3: number;
  yield_strength_pa: number;
  ultimate_tensile_strength_pa: number | null;
  calculix_mm_n_s: {
    name: string;
    E: number;
    nu: number;
    rho: number;
    yield_strength: number;
  };
  property_sources: Record<string, string>;
};

export type RingCheckResult = {
  status: SubCheckVerdict;
  sigma_theta_inner_pa: number;
  sigma_r_inner_pa: number;
  sigma_theta_outer_pa: number;
  sigma_r_outer_pa: number;
  sigma_z_pressure_pa: number;
  pressure_end_condition: PressureEndCondition;
  net_external_pressure_pa: number;
  roark_critical_collapse_pressure_pa: number | null;
  collapse_utilisation: number | null;
  assumption_note: string;
  formulas: FormulaProvenance[];
  gates: ValidityGate[];
  reason: string | null;
};

export type WeightBuoyancyResult = {
  status: SubCheckVerdict;
  steel_area_m2: number;
  bore_area_m2: number;
  displaced_area_m2: number;
  dry_mass_kg_m: number;
  internal_fluid_mass_kg_m: number;
  extra_mass_kg_m: number;
  dry_weight_n_m: number;
  internal_fluid_weight_n_m: number;
  extra_weight_n_m: number;
  total_weight_n_m: number;
  buoyancy_n_m: number;
  net_vertical_load_n_m: number;
  buoyancy_to_weight_ratio: number;
  formulas: FormulaProvenance[];
  gates: ValidityGate[];
  reason: string | null;
};

export type StaticBendingResult = {
  status: SubCheckVerdict;
  support_condition: SupportCondition;
  second_moment_of_area_m4: number;
  section_modulus_m3: number;
  distributed_load_n_m: number;
  max_bending_moment_n_m: number | null;
  max_shear_force_n: number | null;
  max_bending_stress_pa: number | null;
  max_shear_stress_pa: number | null;
  max_deflection_m: number | null;
  deflection_to_span_ratio: number | null;
  formulas: FormulaProvenance[];
  gates: ValidityGate[];
  reason: string | null;
};

export type WaveBendingResult = {
  status: SubCheckVerdict;
  wave_incidence: "normal";
  conservative_bound_label: string;
  wave_number_rad_m: number | null;
  wavelength_m: number | null;
  orbital_velocity_max_m_s: number | null;
  orbital_acceleration_max_m_s2: number | null;
  keulegan_carpenter: number | null;
  reynolds_number: number | null;
  q_drag_max_n_m: number | null;
  q_inertia_max_n_m: number | null;
  q_wave_bound_n_m: number | null;
  max_wave_moment_n_m: number | null;
  max_wave_shear_n: number | null;
  cyclic_bending_stress_amplitude_pa: number | null;
  max_wave_shear_stress_pa: number | null;
  formulas: FormulaProvenance[];
  gates: ValidityGate[];
  reason: string | null;
};

export type StaticUtilisationResult = {
  status: SubCheckVerdict;
  allowable_stress_pa: number;
  safety_factor_static: number;
  max_von_mises_pa: number | null;
  critical_location: string | null;
  utilisation_ratio: number | null;
  locations_von_mises_pa: Record<string, number>;
  formulas: FormulaProvenance[];
  gates: ValidityGate[];
  reason: string | null;
};

export type CyclicUtilisationResult = {
  status: SubCheckVerdict;
  missing_data_label: string;
  stress_amplitude_pa: number | null;
  mean_stress_pa: number | null;
  goodman_equivalent_stress_pa: number | null;
  allowable_amplitude_at_design_cycles_pa: number | null;
  allowable_cycles: number | null;
  design_cycles: number | null;
  stress_utilisation_ratio: number | null;
  miner_damage_ratio: number | null;
  sn_curve_source: string | null;
  sn_applicability: string | null;
  formulas: FormulaProvenance[];
  gates: ValidityGate[];
  reason: string | null;
};

export type FemX10CheckResult = {
  status: SubCheckVerdict;
  run_id: string;
  stress_measure: string | null;
  sample_location: string | null;
  screening_estimate_pa: number | null;
  fem_peak_mpa: number | null;
  fem_peak_pa: number | null;
  ratio: number | null;
  discrepancy_over_10x: boolean | null;
  metadata_checks: Record<string, boolean>;
  reason: string | null;
};

export type StructuralScreeningResult = {
  schema_version: "bluecad_structural_screening_v0_1";
  units: "SI (m, Pa, kg/m^3, N, N*m, s)";
  domain: Record<string, string>;
  material: MaterialResolution;
  ring: RingCheckResult;
  weight_and_buoyancy: WeightBuoyancyResult;
  static_bending: StaticBendingResult;
  wave_bending: WaveBendingResult;
  static_utilisation: StaticUtilisationResult;
  cyclic_utilisation: CyclicUtilisationResult;
  fem_x10_check: FemX10CheckResult | null;
  overall_verdict: OverallVerdict;
  recommendation: ScreeningRecommendation;
  blocking_reasons: string[];
};

export const runStructuralScreening = (
  workspaceId: string,
  payload: StructuralScreeningInput,
) =>
  request<StructuralScreeningResult>(
    `/workspaces/${encodeURIComponent(workspaceId)}/bluecad/structural-screening`,
    "POST",
    payload,
  );
