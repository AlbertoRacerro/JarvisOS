import { API_BASE_URL } from "./client";
import type {
  RunLinkedParameterItem,
  RunInputsManifestRead,
  ValueVersionItem,
  ValueVersionChainRead,
  BoundRunRef,
  BoundRequirementCheckRef,
  ValueComparisonSide,
  ValueComparisonRead
} from "./generated/projectKnowledge";

export type ProjectKnowledgeOperation = {
  operation_id?: string | null;
  owner_kind:
    | "requirement"
    | "decision"
    | "assumption"
    | "parameter"
    | "model_spec"
    | "requirement_applicability"
    | "design_variable"
    | "design_coupling";
  operation_kind: "create" | "update" | "retire" | "set_applicability" | "retire_applicability";
  owner_id?: string | null;
  expected_updated_at?: string | null;
  provisional_ref?: string | null;
  fields: Record<string, unknown>;
  source_refs?: string[];
  proposal_id?: string | null;
  dependency_add?: [string, string, string][];
  dependency_remove?: [string, string, string][];
};

export type HorizonKind = "prototype" | "pilot" | "plant" | "long_term";
export type DesignVariableState = "open" | "bounded" | "decided";
export type CouplingTargetKind = "design_variable" | "requirement" | "kpi";
export type CouplingEffect = "increases" | "decreases" | "changes" | "unknown";
export type CouplingSource = "user" | "literature" | "named_tool" | "assistant_estimate";

export type DesignVariableRead = {
  id: string;
  workspace_id: string;
  name: string;
  unit: string | null;
  state: DesignVariableState;
  value_min: number | null;
  value_max: number | null;
  options: string[] | null;
  horizon: HorizonKind | null;
  decision_id: string | null;
  notes: string | null;
  lifecycle_state: "live" | "retired";
  created_at: string;
  updated_at: string;
};

export type DesignMapRequirementRead = {
  id: string;
  workspace_id: string;
  statement: string;
  rationale: string | null;
  basis_kind: string;
  status: string;
  horizon: HorizonKind | null;
  scope_note: string | null;
  updated_at: string;
};

export type DesignMapDecisionRead = {
  id: string;
  workspace_id: string;
  title: string;
  decision_text: string;
  rationale: string | null;
  status: string;
  basis_lifecycle_state: string;
  horizon: HorizonKind | null;
  scope_note: string | null;
  created_at: string;
  updated_at: string;
};

export type DesignCouplingRead = {
  id: string;
  workspace_id: string;
  from_id: string;
  to_kind: CouplingTargetKind;
  to_id: string;
  effect: CouplingEffect;
  explanation: string;
  source: CouplingSource;
  source_ref: string | null;
  lifecycle_state: "live" | "retired";
  created_at: string;
  updated_at: string;
};

export type DanglingCouplingRead = DesignCouplingRead & {
  dangling_reasons: string[];
};

export type DesignMapRead = {
  workspace_id: string;
  variables: DesignVariableRead[];
  requirements: DesignMapRequirementRead[];
  decisions: DesignMapDecisionRead[];
  couplings: DesignCouplingRead[];
  dangling_couplings: DanglingCouplingRead[];
  known_kpis: string[];
};

export type PropagationHop = {
  coupling_id: string;
  from_id: string;
  from_name: string;
  to_kind: CouplingTargetKind;
  to_id: string;
  to_label: string;
  effect: CouplingEffect;
  explanation: string;
  source: CouplingSource;
  source_ref: string | null;
};

export type PropagationNodeRead = {
  kind: CouplingTargetKind;
  id: string;
  label: string;
  depth: number;
  path: PropagationHop[];
  reaching_couplings: PropagationHop[];
  variable: DesignVariableRead | null;
  requirement: DesignMapRequirementRead | null;
  kpi_not_in_preferences: boolean;
};

export type DesignMapPropagationRead = {
  workspace_id: string;
  variable_id: string;
  variable: DesignVariableRead;
  reached: PropagationNodeRead[];
  linked_decisions: DesignMapDecisionRead[];
  dangling_couplings: DanglingCouplingRead[];
};

export type ProjectKnowledgeDraft = {
  id: string;
  workspace_id: string;
  parent_revision_id: string | null;
  parent_kind: "reconciled" | "working";
  revision_token: string;
  operations: ProjectKnowledgeOperation[];
  preview_digest: string | null;
  created_at: string;
  updated_at: string;
};

export type ProjectKnowledgeImpact = {
  draft_id: string;
  draft_revision_token: string;
  parent_kind: "reconciled" | "working";
  parent_revision_id: string | null;
  ancestor_revision_ids: string[];
  affected_refs: string[];
  owner_tokens: Record<string, string>;
  applicability_refs: string[];
  recomputation_required: string[];
  dangling_couplings?: string[];
  diagnostics: string[];
  complete: boolean;
  digest: string;
};

export type ProjectKnowledgeRevision = {
  id: string;
  workspace_id: string;
  parent_revision_id: string | null;
  parent_kind: "reconciled" | "working";
  state: "working" | "discarded" | "superseded" | "reconciled";
  change_set_digest: string;
  operations: ProjectKnowledgeOperation[];
  projected_state_digest: string;
  origin: string;
  created_at: string;
  accepted_at: string;
  superseded_by_revision_id: string | null;
  reconciled_snapshot_id: string | null;
};

export type ProjectKnowledgeRevalidation = {
  working_revision_id: string;
  complete: boolean;
  mandatory_requirement_ids: string[];
  current_validation_ids: string[];
  blocking_requirement_ids: string[];
  known_fail_requirement_ids: string[];
  recomputation_required: string[];
  selected_validation_set_digest: string;
  applicability_set_digest: string;
  diagnostics: string[];
};

export type ProjectKnowledgeApproval = {
  request_id: string;
  state: "pending" | "success" | "failed";
  outcome: string | null;
  working_revision_id: string | null;
  failure_code?: string | null;
};

export type ProjectKnowledgeReconcile = {
  request_id: string;
  state: "pending" | "success" | "failed";
  outcome: string | null;
  resulting_snapshot_id: string | null;
  canonical_id_map: Record<string, string>;
  failure_code?: string | null;
};

export type SimulationResultCheckRead = {
  id: string;
  value_id: string;
  check_name: string;
  outcome: "passed" | "failed";
  reason_code: string;
  created_at: string;
};

export type SimulationResultResolutionRead = {
  id: string;
  value_id: string;
  action: "correct" | "confirm";
  reason: string;
  actor: string;
  original_value: string;
  original_unit: string;
  original_conditions: Record<string, unknown>;
  corrected_value: string | null;
  corrected_unit: string | null;
  corrected_conditions: Record<string, unknown> | null;
  created_at: string;
};

export type SimulationResultValueRead = {
  id: string;
  batch_id: string;
  run_id: string;
  workspace_id: string;
  output_name: string;
  source_payload_digest: string;
  extractor_id: string;
  extractor_version: string;
  quantity: string | null;
  value: string;
  unit: string;
  conditions: Record<string, unknown>;
  status: "passed" | "exception" | "corrected" | "confirmed";
  admitted_scalar_id: string | null;
  unvalidated_source: boolean;
  target_href: string;
  checks: SimulationResultCheckRead[];
  resolution: SimulationResultResolutionRead | null;
  created_at: string;
};

export type SimulationResultBatchRead = {
  id: string;
  workspace_id: string;
  run_id: string;
  source_payload_digest: string;
  extractor_version: string;
  notification_state: "none" | "pending" | "read";
  exception_count: number;
  unvalidated_input_value_ids: string[];
  values: SimulationResultValueRead[];
  created_at: string;
};

export type SimulationResultNotificationTarget = {
  value_id: string;
  output_name: string;
  status: "exception" | "confirmed";
  failed_check_codes: string[];
  target_href: string;
};

export type SimulationResultNotificationRead = {
  batch_id: string;
  workspace_id: string;
  run_id: string;
  notification_state: "pending" | "read";
  exception_count: number;
  message: string;
  targets: SimulationResultNotificationTarget[];
  created_at: string;
};

export type SimulationResultResolveRequest = {
  workspace_id: string;
  action: "correct" | "confirm";
  reason: string;
  corrected_value?: string | null;
  corrected_unit?: string | null;
  corrected_conditions?: Record<string, string | number | boolean> | null;
};

export type ProjectKnowledgeValidationRead = {
  id: string;
  working_revision_id: string;
  requirement_id: string;
  outcome: "pass" | "fail" | "not_evaluable" | "no_material_effect" | "recomputation_required";
  reason_code: string;
  source_run_id: string | null;
  source_scalar_id: string | null;
  supersedes_validation_id: string | null;
  unvalidated_source: boolean;
  unvalidated_value_ids: string[];
  created_at: string;
};

export type ProjectKnowledgeValidationRequest = {
  workspace_id: string;
  working_revision_id: string;
  requirement_id: string;
  expected_requirement_updated_at: string;
  validated_basis_digest: string;
  applicability_set_digest: string;
  source_run_id?: string | null;
  source_output_name?: string | null;
  required_conditions?: Record<string, string | number | boolean> | null;
  expected_predecessor_validation_id?: string | null;
};

type ApiErrorBody = { detail?: { code?: string; message?: string } | string };

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init);
  if (!response.ok) {
    let detail = `Request failed with ${response.status}`;
    try {
      const body = (await response.json()) as ApiErrorBody;
      if (typeof body.detail === "string") detail = body.detail;
      else if (body.detail?.message) detail = `${body.detail.code ? `${body.detail.code}: ` : ""}${body.detail.message}`;
    } catch {
      // Preserve the bounded status-only fallback when the backend did not return JSON.
    }
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

function jsonInit(method: "POST" | "PUT", payload: unknown): RequestInit {
  return {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  };
}

export function listProjectKnowledgeRevisions(workspaceId: string): Promise<ProjectKnowledgeRevision[]> {
  return requestJson<ProjectKnowledgeRevision[]>(`/project-knowledge/workspaces/${workspaceId}/revisions`);
}

export function createProjectKnowledgeDraft(payload: {
  workspace_id: string;
  parent_kind: "reconciled" | "working";
  parent_revision_id: string | null;
  operations: ProjectKnowledgeOperation[];
}): Promise<ProjectKnowledgeDraft> {
  return requestJson<ProjectKnowledgeDraft>("/project-knowledge/drafts", jsonInit("POST", payload));
}

export function updateProjectKnowledgeDraft(
  draftId: string,
  payload: {
    workspace_id: string;
    expected_revision_token: string;
    operations: ProjectKnowledgeOperation[];
  }
): Promise<ProjectKnowledgeDraft> {
  return requestJson<ProjectKnowledgeDraft>(
    `/project-knowledge/drafts/${encodeURIComponent(draftId)}`,
    jsonInit("PUT", payload)
  );
}

export function previewProjectKnowledgeImpact(workspaceId: string, draftId: string): Promise<ProjectKnowledgeImpact> {
  return requestJson<ProjectKnowledgeImpact>(`/project-knowledge/workspaces/${workspaceId}/drafts/${draftId}/impact`);
}

export function approveProjectKnowledgeDraft(payload: {
  workspace_id: string;
  approval_request_key: string;
  draft_id: string;
  expected_draft_revision_token: string;
  expected_preview_digest: string;
  origin: string;
}): Promise<ProjectKnowledgeApproval> {
  return requestJson<ProjectKnowledgeApproval>("/project-knowledge/approvals", jsonInit("POST", payload));
}

export function getProjectKnowledgeRevalidation(workspaceId: string, revisionId: string): Promise<ProjectKnowledgeRevalidation> {
  return requestJson<ProjectKnowledgeRevalidation>(`/project-knowledge/workspaces/${workspaceId}/revisions/${revisionId}/revalidation`);
}

export function changeProjectKnowledgeRevisionState(
  revisionId: string,
  payload: { workspace_id: string; action: "discard" | "supersede"; superseded_by_revision_id?: string | null }
): Promise<ProjectKnowledgeRevision> {
  return requestJson<ProjectKnowledgeRevision>(`/project-knowledge/revisions/${revisionId}/state`, jsonInit("POST", payload));
}

export function reconcileProjectKnowledge(payload: {
  workspace_id: string;
  idempotency_key: string;
  working_revision_id: string;
  expected_target_snapshot_id: string | null;
  expected_target_digest: string;
  expected_selected_validation_set_digest: string;
  known_fail_acknowledgement?: string | null;
  policy_identity?: string | null;
}): Promise<ProjectKnowledgeReconcile> {
  return requestJson<ProjectKnowledgeReconcile>("/project-knowledge/reconcile", jsonInit("POST", payload));
}

export function listSimulationResultBatches(workspaceId: string): Promise<SimulationResultBatchRead[]> {
  return requestJson<SimulationResultBatchRead[]>(`/project-knowledge/workspaces/${workspaceId}/result-batches`);
}

export function listSimulationResultNotifications(workspaceId: string): Promise<SimulationResultNotificationRead[]> {
  return requestJson<SimulationResultNotificationRead[]>(`/project-knowledge/workspaces/${workspaceId}/result-notifications`);
}

export function resolveSimulationResultException(
  valueId: string,
  payload: SimulationResultResolveRequest
): Promise<SimulationResultValueRead> {
  return requestJson<SimulationResultValueRead>(`/project-knowledge/result-values/${valueId}/resolve`, jsonInit("POST", payload));
}

export function listProjectKnowledgeValidations(
  workspaceId: string,
  revisionId: string
): Promise<ProjectKnowledgeValidationRead[]> {
  return requestJson<ProjectKnowledgeValidationRead[]>(
    `/project-knowledge/workspaces/${workspaceId}/revisions/${revisionId}/validations`
  );
}

export function evaluateProjectKnowledgeRequirement(
  payload: ProjectKnowledgeValidationRequest
): Promise<ProjectKnowledgeValidationRead> {
  return requestJson<ProjectKnowledgeValidationRead>("/project-knowledge/validation", jsonInit("POST", payload));
}

export type {
  RunLinkedParameterItem,
  RunInputsManifestRead,
  ValueVersionItem,
  ValueVersionChainRead,
  BoundRunRef,
  BoundRequirementCheckRef,
  ValueComparisonSide,
  ValueComparisonRead
} from "./generated/projectKnowledge";

export function getRunInputsManifest(
  workspaceId: string,
  simulationRunId: string
): Promise<RunInputsManifestRead> {
  return requestJson<RunInputsManifestRead>(
    `/project-knowledge/workspaces/${encodeURIComponent(workspaceId)}/simulation-runs/${encodeURIComponent(simulationRunId)}/values-used`
  );
}

export function getParameterHistory(
  workspaceId: string,
  parameterId: string
): Promise<ValueVersionChainRead> {
  return requestJson<ValueVersionChainRead>(
    `/project-knowledge/workspaces/${encodeURIComponent(workspaceId)}/parameters/${encodeURIComponent(parameterId)}/history`
  );
}

export function getResultValueHistory(
  workspaceId: string,
  valueId: string
): Promise<ValueVersionChainRead> {
  return requestJson<ValueVersionChainRead>(
    `/project-knowledge/workspaces/${encodeURIComponent(workspaceId)}/result-values/${encodeURIComponent(valueId)}/history`
  );
}

export function compareValues(
  workspaceId: string,
  params: {
    value_kind?: string;
    value_id?: string;
    version_a?: string | number;
    version_b?: string | number;
    parameter_a_id?: string;
    parameter_b_id?: string;
  }
): Promise<ValueComparisonRead> {
  const query = new URLSearchParams();
  if (params.value_kind) query.set("value_kind", params.value_kind);
  if (params.value_id) query.set("value_id", params.value_id);
  if (params.version_a !== undefined) query.set("version_a", String(params.version_a));
  if (params.version_b !== undefined) query.set("version_b", String(params.version_b));
  if (params.parameter_a_id) query.set("parameter_a_id", params.parameter_a_id);
  if (params.parameter_b_id) query.set("parameter_b_id", params.parameter_b_id);
  return requestJson<ValueComparisonRead>(
    `/project-knowledge/workspaces/${encodeURIComponent(workspaceId)}/values/compare?${query.toString()}`
  );
}

export function getDesignMap(workspaceId: string): Promise<DesignMapRead> {
  return requestJson<DesignMapRead>(
    `/project-knowledge/workspaces/${encodeURIComponent(workspaceId)}/design-map`
  );
}

export function getDesignMapPropagation(
  workspaceId: string,
  variableId: string
): Promise<DesignMapPropagationRead> {
  return requestJson<DesignMapPropagationRead>(
    `/project-knowledge/workspaces/${encodeURIComponent(workspaceId)}/design-map/propagation/${encodeURIComponent(variableId)}`
  );
}
