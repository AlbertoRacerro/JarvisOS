import { API_BASE_URL } from "./client";

export type Effort = "low" | "medium" | "high";
export type ActiveModel = { id: string; label: string; context_window: number | null; reads_images: boolean; default_effort: string | null };
/** Tokens of a whole turn, every step included. `context_tokens` is the longest step. */
export type TurnUsage = { steps: number; input_tokens: number; output_tokens: number; reasoning_tokens: number; context_tokens: number };
export type EngineUsage = {
  state: string; reading_tokens: number; prompt_tokens: number; generated_tokens: number;
  tokens_per_second: number | null; context_window: number | null;
};
/** The model's reasoning in this turn. The server sends the part from `start` on; `end` is where to ask from next. */
export type Thinking = { start: number; end: number; text: string; repeating: boolean };
export type LiveUsage = { engine: EngineUsage | null; turn: TurnUsage | null; thinking: Thinking | null; effort: Effort | null };
export type ExtractedFile = { name: string; text: string; pages: number | null; truncated: boolean };
export type VoiceStatus = { state: "unavailable" | "idle" | "loading" | "ready" };

async function read<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init);
  if (!response.ok) {
    const detail = await response.json().then((body: { detail?: unknown }) => body.detail).catch(() => null);
    throw new Error(typeof detail === "string" ? detail : "The JarvisOS server did not answer.");
  }
  return response.json() as Promise<T>;
}

export const getLiveUsage = (interactionId: string | null, thinkingFrom = 0) =>
  read<LiveUsage>(`/ai/threads/live-usage${interactionId ? `?interaction_id=${encodeURIComponent(interactionId)}&thinking_from=${thinkingFrom}` : ""}`);
export const stopThread = (threadId: string) =>
  read<{ accepted: boolean }>(`/ai/threads/${encodeURIComponent(threadId)}/stop`, { method: "POST" });
/** Words for the answer being written; `accepted` is false when none is running to hear them. */
export const sendNote = (threadId: string, text: string) =>
  read<{ accepted: boolean }>(`/ai/threads/${encodeURIComponent(threadId)}/note`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) });
export const answerNow = (threadId: string) =>
  read<{ accepted: boolean }>(`/ai/threads/${encodeURIComponent(threadId)}/answer-now`, { method: "POST" });
/** Text of a PDF, Word, Excel or text file, read on this computer. */
export const extractFile = (file: File) =>
  read<ExtractedFile>(`/ai/threads/files?name=${encodeURIComponent(file.name || "file")}`, { method: "POST", body: file });

export const getVoiceStatus = () => read<VoiceStatus>("/voice/status");
export const prepareVoice = () => read<VoiceStatus>("/voice/prepare", { method: "POST" });
export const transcribeVoice = (audio: Blob, signal: AbortSignal) =>
  read<{ text: string }>("/voice/transcribe", { method: "POST", body: audio, signal });

/** An answer the user kept: a decision of the project, with the conversation it came from. */
export type KeptAnswer = { id: string; interaction_id: string; title: string; text: string; source: string; created_at: string };
/** What a message carried besides its own text. */
export type TurnInputs = { page: string | null; files: string[]; kept: string[]; records: boolean; images: number; project?: boolean };
export const listKept = (workspaceId: string) => read<KeptAnswer[]>(`/ai/threads/kept?workspace_id=${encodeURIComponent(workspaceId)}`);
export const keepAnswer = (workspaceId: string, threadId: string, interactionId: string, title: string, text: string) =>
  read<KeptAnswer>(`/ai/threads/${encodeURIComponent(threadId)}/interactions/${encodeURIComponent(interactionId)}/keep?workspace_id=${encodeURIComponent(workspaceId)}`,
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title, text }) });
export async function dropKept(workspaceId: string, id: string): Promise<void> {
  const response = await fetch(`${API_BASE_URL}/ai/threads/kept/${encodeURIComponent(id)}?workspace_id=${encodeURIComponent(workspaceId)}`, { method: "DELETE" });
  if (!response.ok && response.status !== 404) throw new Error("The JarvisOS server did not answer.");
}
