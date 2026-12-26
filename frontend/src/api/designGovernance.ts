import { request } from "./studio";

export type HoldCategory = "geometry" | "process" | "material" | "solver" | "prototype";
export type HoldStatus = "open" | "resolved";
export type AutoHoldSeverity = "violated" | "missing" | "stale";
export type ImpactSummary = "clean" | "changed" | "regressed";
export type ValidationLevelId = "L0_concept" | "L1_screening" | "L2_field_checked" | "L3_frozen_clean";

export type HoldItem = {
  id: string;
  title: string;
  category: HoldCategory;
  owner: string;
  impact: string;
  status: HoldStatus;
  resolution_note: string;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
};

export type HoldCreate = {
  title: string;
  category: HoldCategory;
  owner?: string;
  impact?: string;
};

export type HoldUpdate = {
  title?: string;
  category?: HoldCategory;
  owner?: string;
  impact?: string;
  status?: HoldStatus;
  resolution_note?: string;
};

export type AutoHoldItem = {
  key: string;
  title: string;
  reason: string;
  source: "requirement";
  severity: AutoHoldSeverity;
};

export type FreezeRequest = {
  label?: string;
  note?: string;
};

export type FreezeSnapshot = {
  version_id: string;
  label: string;
  note: string;
  frozen_at: string;
  snapshot_digest: string;
  numbers: Array<Record<string, unknown>>;
  requirement_verdicts: Record<string, string>;
  open_hold_count: number;
};

export type FreezeHistoryEntry = {
  event: "frozen" | "unfrozen";
  version_id: string;
  at: string;
  label: string;
  note: string;
  snapshot_digest: string | null;
};

export type ChangedNumber = {
  key: string;
  label: string;
  where: string;
  unit: string;
  frozen_value: number;
  current_value: number | null;
  rel_delta: number | null;
  status: "changed" | "removed" | "stale";
};

export type NewNumber = {
  key: string;
  label: string;
  where: string;
  unit: string;
  current_value: number;
};

export type RequirementRegression = {
  id: string;
  key: string;
  label: string;
  frozen_verdict: string;
  current_verdict: string;
};

export type ChangeImpact = {
  impact_summary: ImpactSummary;
  changed_numbers: ChangedNumber[];
  new_numbers: NewNumber[];
  requirement_regressions: RequirementRegression[];
};

export type ValidationLevelRead = {
  level: ValidationLevelId;
  label: string;
  reasons: string[];
  blockers: string[];
};

export type DesignGovernanceRead = {
  project_id: string;
  version_id: string;
  holds: HoldItem[];
  auto_holds: AutoHoldItem[];
  freeze: FreezeSnapshot | null;
  change_impact: ChangeImpact | null;
  freeze_history: FreezeHistoryEntry[];
  validation_level: ValidationLevelRead;
  unreadable: string[];
};

const root = (projectId: string, versionId: string) =>
  `/workspaces/${encodeURIComponent(projectId)}/design-versions/${encodeURIComponent(versionId)}/governance`;

export const readDesignGovernance = (projectId: string, versionId: string) =>
  request<DesignGovernanceRead>(root(projectId, versionId));

export const createDesignHold = (projectId: string, versionId: string, body: HoldCreate) =>
  request<DesignGovernanceRead>(`${root(projectId, versionId)}/holds`, "POST", body);

export const updateDesignHold = (projectId: string, versionId: string, holdId: string, body: HoldUpdate) =>
  request<DesignGovernanceRead>(`${root(projectId, versionId)}/holds/${encodeURIComponent(holdId)}`, "PATCH", body);

export const deleteDesignHold = (projectId: string, versionId: string, holdId: string) =>
  request<DesignGovernanceRead>(`${root(projectId, versionId)}/holds/${encodeURIComponent(holdId)}`, "DELETE");

export const freezeDesignVersion = (projectId: string, versionId: string, body?: FreezeRequest) =>
  request<DesignGovernanceRead>(`${root(projectId, versionId)}/freeze`, "POST", body ?? {});

export const unfreezeDesignVersion = (projectId: string, versionId: string) =>
  request<DesignGovernanceRead>(`${root(projectId, versionId)}/freeze`, "DELETE");
