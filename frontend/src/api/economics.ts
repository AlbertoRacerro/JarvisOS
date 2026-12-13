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
  kind: "missing_capex_unit_cost" | "missing_opex_cost" | "uncosted_component" | "empty_model";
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
