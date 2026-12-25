import { request } from "./studio";

export type RequirementSource = "process" | "flow" | "structure" | "costs";
/** One number a calculation produced; `key` finds the same quantity again after the next calculation. */
export type DesignNumber = {
  key: string; source: RequirementSource; where: string; label: string; value: number; unit: string;
  component_id: string | null; calculated_at: string | null; stale: boolean; caution: string | null;
};
export type RequirementVerdict = "met" | "at_limit" | "violated" | "no_result" | "unit_mismatch";
export type RequirementOperator = "<=" | ">=";
export type RequirementCheck = {
  id: string; key: string; source: RequirementSource; where: string; label: string; operator: RequirementOperator;
  limit: number; unit: string; margin_percent: number; reason: string; verdict: RequirementVerdict;
  value: number | null; room_percent: number | null; stale: boolean; caution: string | null; calculated_at: string | null;
  component_id: string | null; set_from: { value?: number; unit?: string; calculated_at?: string | null } | null; updated_at: string;
};
export type DesignRequirementsRead = { numbers: DesignNumber[]; requirements: RequirementCheck[]; unreadable: string[] };
export type RequirementWrite = { key: string; operator: RequirementOperator; limit: number; unit: string; margin_percent: number; reason: string };

const root = (projectId: string, versionId: string) =>
  `/workspaces/${encodeURIComponent(projectId)}/design-versions/${encodeURIComponent(versionId)}/requirements`;
export const readDesignRequirements = (projectId: string, versionId: string) => request<DesignRequirementsRead>(root(projectId, versionId));
export const saveDesignRequirement = (projectId: string, versionId: string, body: RequirementWrite, id?: string) =>
  request<DesignRequirementsRead>(`${root(projectId, versionId)}${id ? `/${encodeURIComponent(id)}` : ""}`, id ? "PUT" : "POST", body);
export const setDesignRequirementActive = (projectId: string, versionId: string, id: string, active: boolean) =>
  request<DesignRequirementsRead>(`${root(projectId, versionId)}/${encodeURIComponent(id)}/active/${active}`, "PUT");
