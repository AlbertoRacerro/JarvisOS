import { API_BASE_URL } from "./client";

export type LlamaStatus = {
  configured: boolean; runtime_reachable: boolean; model_loaded: boolean;
  reason_code: string | null; message: string; model_file: string | null;
  ctx_size: number | null; n_gpu_layers: number | null; vram_bytes: number | null;
  ram_bytes: number | null; spawned_by_jarvis: boolean; crash_count: number;
  last_crash_at: string | null;
};
export type LlamaAction = "start" | "stop" | "restart";
const path = "/local-ai/runtime/llama-cpp";
async function request(action?: LlamaAction): Promise<LlamaStatus> {
  const response = await fetch(`${API_BASE_URL}${path}${action ? `/${action}` : ""}`, action ? { method: "POST" } : undefined);
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try {
      const body: unknown = await response.json();
      if (body && typeof body === "object" && "detail" in body && typeof body.detail === "string") message = body.detail;
    } catch { /* Keep the HTTP status. */ }
    throw new Error(message);
  }
  return response.json() as Promise<LlamaStatus>;
}
export const readLlamaStatus = () => request();
export const controlLlama = (action: LlamaAction) => request(action);

export type LocalModelEntry = {
  id: string; label: string; runtime: "llama_cpp" | "strata";
  engine?: string | null;
  qualification: "default" | "qualified" | "under_qualification";
  model_file: string;
  served_model?: string | null;
  ctx_size?: number | null;
  vision?: boolean | null;
  thinking?: string | null;
  native_tools?: boolean | null;
  port?: number | null;
  unit?: string | null;
  installed: boolean;
  digest_state: "missing" | "hashing" | "not_verified" | "verified" | "mismatch";
  state?: "loading" | "ready" | "stopped" | "failed" | "requires host start" | string;
  state_reason?: string | null;
  elapsed_seconds?: number | null;
};
export type LocalModels = {
  registry_present: boolean;
  models: LocalModelEntry[];
  active_id: string | null;
  fallback_active?: boolean;
  fallback_from_id?: string | null;
  fallback_reason?: string | null;
};
export type LocalWorkerActive = {
  worker: string;
  model: string;
  task?: string;
  step: number;
  max_steps: number;
  state: string;
  started_at?: string | null;
  updated_at?: string | null;
};
export type LocalWorkerPauseStatus = {
  paused: boolean;
  requested_at: string | null;
  reason: string | null;
  active_worker: LocalWorkerActive | null;
  checkpointing: boolean;
  supervisor_using_model?: boolean;
  chat_answering?: boolean | null;
  safe_to_use_gpu: boolean;
  model_loaded: boolean;
  loaded_model_ids: string[];
  unloaded?: boolean;
  auto_resume_after_s?: number;
  gpu_idle_since?: string | null;
  auto_resume_in_s?: number | null;
  auto_resumed_at?: string | null;
};
async function modelRequest(path: string, method?: "POST"): Promise<LocalModels | LlamaStatus> {
  const response = await fetch(`${API_BASE_URL}/local-ai/models${path}`, method ? { method } : undefined);
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try { const parsed: { detail?: string } = await response.json(); if (typeof parsed.detail === "string") message = parsed.detail; } catch { /* Keep status. */ }
    throw new Error(message);
  }
  return response.json();
}
async function workerRequest(path: string, method?: "POST", body?: unknown): Promise<unknown> {
  const init: RequestInit | undefined = method
    ? {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    }
    : undefined;
  const response = await fetch(`${API_BASE_URL}/local-ai/workers${path}`, init);
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try { const parsed: { detail?: string } = await response.json(); if (typeof parsed.detail === "string") message = parsed.detail; } catch { /* Keep status. */ }
    throw new Error(message);
  }
  return response.json();
}
export const readLocalModels = () => modelRequest("") as Promise<LocalModels>;
export const activateLocalModel = (id: string) => modelRequest(`/${encodeURIComponent(id)}/activate`, "POST") as Promise<LlamaStatus>;
export const restoreDefaultLocalModel = () => modelRequest("/restore-default", "POST") as Promise<LlamaStatus>;
export const unloadLocalModel = () => workerRequest("/unload-vram", "POST") as Promise<{ unloaded: boolean; stopped_models: string[] }>;
export const readLocalWorkerPause = () => workerRequest("/pause") as Promise<LocalWorkerPauseStatus>;
export const setLocalWorkerPause = (paused: boolean, unloadModel = false) =>
  workerRequest("/pause", "POST", { paused, unload_model: unloadModel }) as Promise<LocalWorkerPauseStatus>;
