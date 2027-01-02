import { composerHeaders } from "./composerSession";
import { API_BASE_URL } from "./client";

export type SurfaceRef = {
  route_id: string;
  draft_id?: string | null;
  process_selection?: Array<{ kind: "unit" | "stream"; id?: string | null; tag?: string | null }>;
  candidate_id?: string | null;
  bluecad_part_ids?: string[];
  studio_model_id?: string | null;
  component_id?: string | null;
  stage?: string | null;
};

export type SurfaceBrief = {
  surface: "process" | "bluecad" | "studio" | "versions" | "none";
  route_id: string;
  workspace_id: string;
  base_revision: string | null;
  draft_id: string | null;
  candidate_id: string | null;
  selected: Array<Record<string, unknown>>;
  summary: string;
  text: string;
  actions: string[];
  limits: string[];
  digest: string;
};

export type ActionOrigin = { kind: "local" | "relay"; thread_id: string; interaction_id?: string | null; relay_run_id?: string | null; model?: string | null; ai_job_id?: string | null };
export type ChangeLine = { label: string; before: string | null; after: string | null };
export type CadSketchPartSummary = {
  part_id: string;
  kind: string;
  label?: string | null;
  dimensions: string;
  source: { stored?: { candidate_id: string; part_id: string }; assumed?: string };
};
export type CadSketchOutcome = {
  sketch_id: string;
  mode: "2d" | "3d";
  view?: "top" | "front" | "side" | null;
  preview_url: string;
  stl_url?: string | null;
  promote_url: string;
  draft_note: string;
  parts: CadSketchPartSummary[];
};
export type DirectiveReceiptConflict = {
  id: string;
  status: string;
  lane?: string;
  text: string;
};
export type DirectiveReceipt = {
  schema: "directive-receipt.v1";
  authorizes_operations: boolean;
  grants_permissions: string[];
  idempotency_key: string;
  directive_id?: string | null;
  directive_path?: string | null;
  directive_sha256?: string | null;
  directive_bytes?: number | null;
  interaction_id: string;
  provenance_class?: string | null;
  provenance_status?: string | null;
  maintainer_verbatim?: string | null;
  verbatim_sha256?: string | null;
  verbatim_bytes?: number | null;
  assistant_advisory?: string | null;
  advisory_is_authoritative?: boolean;
  intake_committed?: boolean;
  intake_links?: Array<Record<string, unknown>>;
  supersedes?: string[];
  replaces?: string[];
  affected_targets?: string[];
  conflicts?: DirectiveReceiptConflict[];
  open_questions?: string[];
  warnings?: string[];
  sources_status?: Record<string, string>;
  wake_outcome?: string | null;
  supervisor_state?: string | null;
  undo_status?: string | null;
  exposed_to_running_turn?: boolean;
  retraction_id?: string | null;
  restored_ids?: string[];
  missing_restore_ids?: string[];
};
export type ActionOutcome = {
  action_id: string;
  workspace_id: string;
  surface: "process" | "bluecad" | "studio" | "versions" | "environment" | "development" | "decisions" | "queue" | "memory" | "local_files" | "local_shell";
  state: "applied" | "proposed" | "refused" | "stale" | "dismissed" | "undone";
  tier: "immediate" | "confirm" | "none";
  summary: string;
  changes: ChangeLine[];
  base_revision: string;
  result_revision: string | null;
  draft_id: string | null;
  candidate_id: string | null;
  child_candidate_id: string | null;
  reason_code: string | null;
  reason: string | null;
  origin: ActionOrigin;
  request_digest: string;
  request: Record<string, unknown>;
  undo_available: boolean;
  receipt?: DirectiveReceipt | Record<string, unknown> | null;
  sketch?: CadSketchOutcome | null;
  created_at: string;
  updated_at: string;
};

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) }
  });
  if (!response.ok) {
    let message = `Workspace action request failed (${response.status})`;
    let code: string | null = null;
    try {
      const body = await response.json() as { detail?: unknown };
      if (typeof body.detail === "string") message = body.detail;
      else if (body.detail && typeof body.detail === "object") {
        if ("code" in body.detail && typeof body.detail.code === "string") code = body.detail.code;
        if ("message" in body.detail && typeof body.detail.message === "string") message = body.detail.message;
      }
    } catch { /* Use the status message when the server has no structured detail. */ }
    throw new WorkspaceActionRequestError(response.status, message, code);
  }
  return response.json() as Promise<T>;
}

export class WorkspaceActionRequestError extends Error {
  constructor(readonly status: number, message: string, readonly code: string | null = null) {
    super(message);
    this.name = "WorkspaceActionRequestError";
  }
}

const basePath = (workspaceId: string) => `/workspaces/${encodeURIComponent(workspaceId)}/actions`;

export function getSurfaceBrief(workspaceId: string, surface: SurfaceRef): Promise<SurfaceBrief> {
  return requestJson(`${basePath(workspaceId)}/brief`, { method: "POST", body: JSON.stringify(surface) });
}

export async function listWorkspaceActions(workspaceId: string, filters: { thread_id?: string; interaction_id?: string; relay_run_id?: string } = {}): Promise<ActionOutcome[]> {
  const query = new URLSearchParams(Object.entries(filters).filter((entry): entry is [string, string] => Boolean(entry[1])));
  const result = await requestJson<{ actions: ActionOutcome[] }>(`${basePath(workspaceId)}${query.size ? `?${query}` : ""}`);
  return result.actions;
}

export function getWorkspaceAction(workspaceId: string, actionId: string): Promise<ActionOutcome> {
  return requestJson(`${basePath(workspaceId)}/${encodeURIComponent(actionId)}`);
}

async function operate(workspaceId: string, actionId: string, surface: ActionOutcome["surface"], operation: "apply" | "dismiss" | "undo"): Promise<ActionOutcome> {
  const path = `${basePath(workspaceId)}/${encodeURIComponent(actionId)}/${operation}`;
  if (surface !== "queue") return requestJson(path, { method: "POST" });
  return requestJson(path, {
    method: "POST", headers: await composerHeaders(API_BASE_URL), redirect: "error"
  });
}

export function applyWorkspaceAction(workspaceId: string, actionId: string, surface: ActionOutcome["surface"]): Promise<ActionOutcome> {
  return operate(workspaceId, actionId, surface, "apply");
}

export function dismissWorkspaceAction(workspaceId: string, actionId: string, surface: ActionOutcome["surface"]): Promise<ActionOutcome> {
  return operate(workspaceId, actionId, surface, "dismiss");
}

export function undoWorkspaceAction(workspaceId: string, actionId: string, surface: ActionOutcome["surface"]): Promise<ActionOutcome> {
  return operate(workspaceId, actionId, surface, "undo");
}
