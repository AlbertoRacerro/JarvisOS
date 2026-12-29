import type { LocalWorkerPauseStatus } from "../../api/llamaRuntime";

export type GpuLight = { state: "busy" | "chat" | "free" | "unknown"; label: string };

/** Who is using the local model right now, from what the backend knows; colour is never the only signal. */
export function gpuLight(pause: LocalWorkerPauseStatus | null | undefined): GpuLight {
  if (!pause) return { state: "unknown", label: "stato non disponibile" };
  if (pause.chat_answering) return { state: "chat", label: "Sta rispondendo in chat" };
  if (pause.supervisor_using_model) {
    const worker = pause.active_worker;
    const steps = worker && worker.max_steps ? `, passo ${worker.step}/${worker.max_steps}` : "";
    return { state: "busy", label: `Il supervisor sta usando il modello locale${worker?.task ? `: ${worker.task}` : ""}${steps}` };
  }
  if (pause.chat_answering == null) return { state: "unknown", label: "stato non disponibile" };
  return { state: "free", label: "Libero" };
}
