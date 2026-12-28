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
export type PaperDimension = {
  key: string; label: string; value: number | null; unit: string | null;
  provenance: "read_from_sketch" | "assumed" | "unreadable" | "user_corrected";
  basis?: string | null; original?: { provenance?: string; value?: number | null; unit?: string | null; basis?: string | null } | null;
  required_for: Array<"cad" | "process">;
};
export type PaperSketch = {
  workspace_id: string; thread_id: string; revision: string; sketch_id: string;
  name: string; draft_note: string; view: "top" | "front" | "side";
  preview_url: string; process_preview_url: string | null; dimensions: PaperDimension[]; missing_cad: string[]; missing_process: string[];
  parts: { part_id: string; kind: string; label: string | null; dimensions: Record<string, string>; fixed: Record<string, string> }[];
  cad_connections: { source: string; target: string }[];
  units: { type: string; tag: string }[];
  connections: { source: string; source_port: string; target: string; target_port: string }[];
  endpoints: { kind: "feed" | "product"; unit: string; port: string; tag: string | null }[];
  confirmed_destination: "cad" | "process" | null;
  handoff_state: "idle" | "reserved" | "done" | "dismissed" | "failed";
  handoff_error?: string | null;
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
const paperPath = (workspaceId: string, threadId: string) =>
  `/ai/threads/${encodeURIComponent(threadId)}/paper-sketch?workspace_id=${encodeURIComponent(workspaceId)}`;
const paperOperationPath = (workspaceId: string, threadId: string, operation: string) =>
  `/ai/threads/${encodeURIComponent(threadId)}/paper-sketch/${operation}?workspace_id=${encodeURIComponent(workspaceId)}`;

export function getPaperSketch(workspaceId: string, threadId: string): Promise<PaperSketch> {
  return requestJson(paperPath(workspaceId, threadId));
}

export function correctPaperSketch(sketch: PaperSketch, key: string, value: number, unit: string): Promise<PaperSketch> {
  return requestJson(paperOperationPath(sketch.workspace_id, sketch.thread_id, "correct"), {
    method: "POST", body: JSON.stringify({ revision: sketch.revision, key, value, unit })
  });
}

export function confirmPaperSketch(sketch: PaperSketch, destination: "cad" | "process",
                                   baseRevision?: string | null, draftId?: string | null): Promise<PaperSketch> {
  return requestJson(paperOperationPath(sketch.workspace_id, sketch.thread_id, "confirm"), {
    method: "POST", body: JSON.stringify({ revision: sketch.revision, destination,
      base_revision: baseRevision ?? null, draft_id: draftId ?? null })
  });
}

export function handoffPaperSketch(sketch: PaperSketch, destination: "cad" | "process",
                                   baseRevision?: string | null, draftId?: string | null): Promise<{ destination: string; candidate_id?: string; draft_id?: string; result_revision?: string }> {
  return requestJson(paperOperationPath(sketch.workspace_id, sketch.thread_id, "handoff"), {
    method: "POST", body: JSON.stringify({ revision: sketch.revision, destination,
      base_revision: baseRevision ?? null, draft_id: draftId ?? null, run: false })
  });
}

export function dismissPaperSketch(sketch: PaperSketch): Promise<PaperSketch> {
  return requestJson(paperOperationPath(sketch.workspace_id, sketch.thread_id, "dismiss"), {
    method: "POST", body: JSON.stringify({ revision: sketch.revision })
  });
}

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

export function applyWorkspaceAction(workspaceId: string, actionId: string): Promise<ActionOutcome> {
  return requestJson(`${basePath(workspaceId)}/${encodeURIComponent(actionId)}/apply`, { method: "POST" });
}

export function dismissWorkspaceAction(workspaceId: string, actionId: string): Promise<ActionOutcome> {
  return requestJson(`${basePath(workspaceId)}/${encodeURIComponent(actionId)}/dismiss`, { method: "POST" });
}

export function undoWorkspaceAction(workspaceId: string, actionId: string): Promise<ActionOutcome> {
  return requestJson(`${basePath(workspaceId)}/${encodeURIComponent(actionId)}/undo`, { method: "POST" });
}
