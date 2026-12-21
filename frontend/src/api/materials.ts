import { request } from "./studio";

export type MaterialCategory = "mechanical" | "optical" | "permeability" | "cost" | "custom";
export type MaterialFamily = "polymer" | "glass" | "metal" | "composite" | "other";
export type MaterialFilledBy = "seed" | "user" | "assistant";

export type CanonicalPropertyDef = {
  key: string;
  category: MaterialCategory;
  label: string;
  default_unit: string | null;
  value_type: "number" | "text";
};

export type MaterialPropertyEntry = {
  key: string;
  category: MaterialCategory;
  label: string;
  value: number | string | null;
  unit: string | null;
  source: string;
  filled_by: MaterialFilledBy;
  conditions: string;
  updated_at: string;
};

export type MaterialCard = {
  material_id: string;
  name: string;
  family: MaterialFamily;
  notes: string;
  properties: Record<string, MaterialPropertyEntry>;
  provenance_badge: "scritto dall'assistente" | null;
  undo_token: string | null;
  updated_at: string;
};

export type MaterialPropertyWrite = {
  key: string;
  category: MaterialCategory;
  label: string;
  value: number | string;
  unit: string | null;
  source: string;
  conditions?: string;
};

export type MaterialCreateRequest = {
  material_id?: string | null;
  name: string;
  family: MaterialFamily;
  notes?: string;
  properties?: MaterialPropertyWrite[];
};

export type MaterialUpdateRequest = {
  name?: string | null;
  family?: MaterialFamily | null;
  notes?: string | null;
  upsert_properties?: MaterialPropertyWrite[];
  remove_property_keys?: string[];
};

export type WorkspaceMaterialsResponse = {
  workspace_id: string;
  materials: MaterialCard[];
  canonical_properties: CanonicalPropertyDef[];
  missing_label: string;
  updated_at: string | null;
  undo_token: string | null;
};

export const getWorkspaceMaterials = (workspaceId: string) =>
  request<WorkspaceMaterialsResponse>(`/workspaces/${encodeURIComponent(workspaceId)}/materials`);

export const createWorkspaceMaterial = (workspaceId: string, payload: MaterialCreateRequest) =>
  request<MaterialCard>(`/workspaces/${encodeURIComponent(workspaceId)}/materials`, "POST", payload);

export const updateWorkspaceMaterial = (
  workspaceId: string,
  materialId: string,
  payload: MaterialUpdateRequest,
) =>
  request<MaterialCard>(
    `/workspaces/${encodeURIComponent(workspaceId)}/materials/${encodeURIComponent(materialId)}`,
    "PUT",
    payload,
  );

export const deleteWorkspaceMaterial = (workspaceId: string, materialId: string) =>
  request<WorkspaceMaterialsResponse>(
    `/workspaces/${encodeURIComponent(workspaceId)}/materials/${encodeURIComponent(materialId)}`,
    "DELETE",
  );

export const undoWorkspaceMaterials = (workspaceId: string, undoToken: string) =>
  request<WorkspaceMaterialsResponse>(
    `/workspaces/${encodeURIComponent(workspaceId)}/materials/undo/${encodeURIComponent(undoToken)}`,
    "POST",
  );

export const seedWorkspaceMaterials = (workspaceId: string) =>
  request<WorkspaceMaterialsResponse>(
    `/workspaces/${encodeURIComponent(workspaceId)}/materials/seed-defaults`,
    "POST",
  );
