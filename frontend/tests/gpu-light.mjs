import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { gpuLight } from "../src/components/ai/gpuLight.ts";

const base = { paused: false, requested_at: null, reason: null, active_worker: null, checkpointing: false,
  safe_to_use_gpu: false, model_loaded: true, loaded_model_ids: [], supervisor_using_model: false, chat_answering: false };

assert.deepEqual(gpuLight(base), { state: "free", label: "Libero" });
assert.deepEqual(gpuLight({ ...base, chat_answering: true }), { state: "chat", label: "Sta rispondendo in chat" });
const worker = { worker: "w", model: "m", task: "Correggi il test", step: 3, max_steps: 18, state: "running" };
assert.deepEqual(gpuLight({ ...base, supervisor_using_model: true, active_worker: worker }),
  { state: "busy", label: "Il supervisor sta usando il modello locale: Correggi il test, passo 3/18" });
assert.equal(gpuLight({ ...base, supervisor_using_model: true }).label, "Il supervisor sta usando il modello locale");
assert.equal(gpuLight({ ...base, chat_answering: null }).state, "unknown");
assert.deepEqual(gpuLight(null), { state: "unknown", label: "stato non disponibile" });

const read = (name) => readFileSync(new URL(name, import.meta.url), "utf8");
const hud = read("../src/components/ai/ChatHud.tsx");
assert.ok(hud.includes("jarvis-gpu-light") && hud.includes("light.label"), "the button carries the light and its words");
const css = read("../src/components/ai/JarvisSidecar.css");
const rules = css.split("\n").filter((line) => line.startsWith(".jarvis-hud__gpu-light"));
assert.equal(rules.length, 4);
assert.ok(rules.every((line) => !/#[0-9a-f]{3,6}\b|rgba?\(/i.test(line) && line.includes("var(--color-status-")), "status colour variables only");
console.log("GPU light checks: PASS");
