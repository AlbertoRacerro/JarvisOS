import { API_BASE_URL } from "./client";

export type Effort = "low" | "medium" | "high";
export type ActiveModel = { id: string; label: string; context_window: number | null; reads_images: boolean; default_effort: string | null };
/** Tokens of a whole turn, every step included. `context_tokens` is the longest step. */
export type TurnUsage = { steps: number; input_tokens: number; output_tokens: number; reasoning_tokens: number; context_tokens: number };
export type EngineUsage = {
  state: string; reading_tokens: number; prompt_tokens: number; generated_tokens: number;
  tokens_per_second: number | null; context_window: number | null;
};
export type LiveUsage = { engine: EngineUsage | null; turn: TurnUsage | null };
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

export const getLiveUsage = (interactionId: string | null) =>
  read<LiveUsage>(`/ai/threads/live-usage${interactionId ? `?interaction_id=${encodeURIComponent(interactionId)}` : ""}`);
export const stopThread = (threadId: string) =>
  read<{ accepted: boolean }>(`/ai/threads/${encodeURIComponent(threadId)}/stop`, { method: "POST" });
export const answerNow = (threadId: string) =>
  read<{ accepted: boolean }>(`/ai/threads/${encodeURIComponent(threadId)}/answer-now`, { method: "POST" });
/** Text of a PDF, Word, Excel or text file, read on this computer. */
export const extractFile = (file: File) =>
  read<ExtractedFile>(`/ai/threads/files?name=${encodeURIComponent(file.name || "file")}`, { method: "POST", body: file });

export const getVoiceStatus = () => read<VoiceStatus>("/voice/status");
export const prepareVoice = () => read<VoiceStatus>("/voice/prepare", { method: "POST" });
export const transcribeVoice = (audio: Blob) => read<{ text: string }>("/voice/transcribe", { method: "POST", body: audio });
