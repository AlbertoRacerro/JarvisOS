import { request } from "./studio";

export type CapexCategory =
  | "equipment"
  | "instrumentation"
  | "piping"
  | "civil"
  | "installation"
  | "other";

export type OpexSubcategory =
  | "utilities_energy"
  | "raw_materials"
  | "consumables"
  | "labor"
  | "maintenance"
  | "waste_treatment"
  | "insurance_overhead"
  | "other";

export type DepreciationMethod = "straight_line" | "crf";
export type ProfileRole = "prototype" | "target" | null;
export type QuoteTier = { unit_cost: number; source: string; quote_date: string | null };
export type ProvenancedDriver = { value: number | null; provenance: "assumed" | "literature" | "measured"; source_note: string; sensitivity_pct: number };
export type ProductionDrivers = {
  service_life_years: ProvenancedDriver; maintenance_hours_per_month: ProvenancedDriver;
  areal_productivity_g_m2_day: ProvenancedDriver; specific_energy_kwh_per_kg: ProvenancedDriver;
  maintenance_hourly_rate: number | null; culture_area_m2: number | null;
  operating_days_per_year: number; electricity_price_per_kwh: number | null;
};
export const DEFAULT_DRIVERS: ProductionDrivers = {
  service_life_years: { value: null, provenance: "assumed", source_note: "", sensitivity_pct: 20 },
  maintenance_hours_per_month: { value: null, provenance: "assumed", source_note: "", sensitivity_pct: 20 },
  areal_productivity_g_m2_day: { value: null, provenance: "assumed", source_note: "", sensitivity_pct: 20 },
  specific_energy_kwh_per_kg: { value: null, provenance: "assumed", source_note: "", sensitivity_pct: 20 },
  maintenance_hourly_rate: null, culture_area_m2: null, operating_days_per_year: 300, electricity_price_per_kwh: null,
};

export type EconomicsAssumptions = {
  currency: string;
  default_lifetime_years: number;
  depreciation_method: DepreciationMethod;
  discount_rate: number;
  contingency_pct: number;
  periodic_maintenance_pct: number;
  operating_hours_per_year: number;
};

export type CapexItem = {
  id: string;
  name: string;
  category: CapexCategory;
  quantity: number;
  unit_cost: number | null;
  installation_factor: number;
  lifetime_years: number | null;
  component_id: string | null;
  notes: string;
  sourcing_kind?: "off_the_shelf" | "3d_printed" | "custom_fabricated" | "other" | null;
  quote_1?: QuoteTier | null; quote_1k?: QuoteTier | null; quote_10k?: QuoteTier | null;
  active_volume_tier?: "1" | "1k" | "10k" | null;
  material_density_kg_m3?: number | null; material_price_per_kg?: number | null;
  cad_volume_mm3_override?: number | null;
};

export type OpexItem = {
  id: string;
  name: string;
  subcategory: OpexSubcategory;
  annual_cost: number | null;
  unit_rate: number | null;
  annual_usage: number | null;
  unit_label: string;
  notes: string;
};

export type EconomicsModelInput = {
  assumptions: EconomicsAssumptions;
  capex_items: CapexItem[];
  opex_items: OpexItem[];
  production_drivers?: ProductionDrivers;
};

export type CapexItemBreakdown = {
  id: string;
  name: string;
  category: string;
  quantity: number;
  unit_cost: number | null;
  installation_factor: number;
  lifetime_years: number;
  purchased_cost: number | null;
  installed_cost: number | null;
  annual_depreciation: number | null;
  component_id: string | null;
  missing_cost: boolean;
  sourcing_kind?: string | null;
  active_volume_tier?: string | null;
  volume_mm3?: number | null; volume_source?: "cad_manifest" | "manual_override" | "missing" | null;
  mass_kg_per_unit?: number | null; raw_material_floor_unit?: number | null; raw_material_floor_total?: number | null;
};

export type OpexItemBreakdown = {
  id: string;
  name: string;
  subcategory: string;
  annual_cost: number | null;
  computed_from_rate: boolean;
  missing_cost: boolean;
};

export type CostHotspot = {
  item_id: string;
  name: string;
  category: string;
  amount: number;
  share_pct: number;
};

export type MissingCostItem = {
  kind: "missing_capex_unit_cost" | "missing_opex_cost" | "uncosted_component" | "empty_model" | "missing_cad_volume" | "missing_production_driver";
  item_id: string | null;
  name: string;
  message: string;
};

export type EconomicsEvaluation = {
  currency: string;
  depreciation_method: DepreciationMethod;
  discount_rate: number;
  default_lifetime_years: number;
  total_capex_purchased: number;
  total_capex_installed: number;
  contingency_amount: number;
  total_capex_with_contingency: number;
  annualized_capex: number;
  periodic_maintenance_annual: number;
  opex_by_subcategory: Record<string, number>;
  total_annual_opex: number;
  total_annualized_cost: number;
  capex_breakdown: CapexItemBreakdown[];
  opex_breakdown: OpexItemBreakdown[];
  capex_hotspots: CostHotspot[];
  opex_hotspots: CostHotspot[];
  opex_subcategory_hotspots: CostHotspot[];
  annualized_hotspots: CostHotspot[];
  hotspot_summary: string;
  is_complete: boolean;
  missing_items: MissingCostItem[];
  headline: string;
  total_raw_material_floor?: number | null; annual_dry_kg?: number | null;
  driver_maintenance_annual?: number | null; driver_energy_annual?: number | null;
  effective_annual_cost?: number | null; cost_per_kg_dry_weight?: number | null;
  driver_sensitivities?: { driver: string; provenance: string; sensitivity_pct: number;
    cost_per_kg_at_minus_pct: number; cost_per_kg_at_plus_pct: number; cost_per_kg_min: number;
    cost_per_kg_max: number; delta_cost_per_kg_spread: number }[];
};

export type EconomicsDiffSummary = {
  base_profile_role: ProfileRole; target_profile_role: ProfileRole;
  base_total_capex_with_contingency: number; target_total_capex_with_contingency: number; capex_delta: number; capex_delta_pct: number | null;
  base_total_annual_opex: number; target_total_annual_opex: number; opex_delta: number; opex_delta_pct: number | null;
  base_total_annualized_cost: number; target_total_annualized_cost: number; annualized_delta: number; annualized_delta_pct: number | null;
  base_effective_annual_cost: number | null; target_effective_annual_cost: number | null; effective_annual_delta: number | null; effective_annual_delta_pct: number | null;
  base_raw_material_floor: number | null; target_raw_material_floor: number | null;
  base_cost_per_kg: number | null; target_cost_per_kg: number | null; cost_per_kg_delta: number | null; cost_per_kg_delta_pct: number | null;
  base_is_complete: boolean; target_is_complete: boolean;
};

export type WorkspaceEconomicsResponse = {
  workspace_id: string;
  model: EconomicsModelInput;
  evaluation: EconomicsEvaluation;
  updated_at: string | null;
  written_by: "user" | "assistant";
  undo_token: string | null;
};

const base = (workspaceId: string) => `/workspaces/${encodeURIComponent(workspaceId)}/economics`;

export const getWorkspaceEconomics = (workspaceId: string) =>
  request<WorkspaceEconomicsResponse>(base(workspaceId));

export const putWorkspaceEconomics = (workspaceId: string, payload: EconomicsModelInput) =>
  request<WorkspaceEconomicsResponse>(base(workspaceId), "PUT", payload);

export const evaluateWorkspaceEconomics = (workspaceId: string, payload: EconomicsModelInput) =>
  request<EconomicsEvaluation>(`${base(workspaceId)}/evaluate`, "POST", payload);

export const undoWorkspaceEconomics = (workspaceId: string, undoToken: string) =>
  request<WorkspaceEconomicsResponse>(`${base(workspaceId)}/undo/${encodeURIComponent(undoToken)}`, "POST");
