import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { shortModelLabel } from "../src/components/ai/modelDisplayName.ts";

assert.equal(shortModelLabel("Qwen4 35B-A3B (Basalt)", "qwen4-35b-a3b-stq"), "Qwen 4 35B");
assert.equal(shortModelLabel("Mistral 5 Nano 95B (NemoChonk)", "nano-siphon"), "Mistral 5 Nano 95B");
assert.equal(shortModelLabel("Muse Glimmer 1.5 30B (llama.cpp b13580)", "muse-glimmer-1.5-30b"), "Muse Glimmer 1.5 30B");
assert.equal(shortModelLabel("Gemma 4 12B (llama.cpp)", "gemma-4-12b-it-qat-q4_0"), "Gemma 4 12B");
assert.equal(shortModelLabel("Inkling 2 Mini SQ-10 (Strata) - superato", "inkling-2-mini-sq10"), "Inkling 2 Mini Sq 10");
assert.equal(shortModelLabel("", "qwen4-35b-a3b-stq"), "Qwen 4 35B");

const hud = readFileSync(new URL("../src/components/ai/ChatHud.tsx", import.meta.url), "utf8");
for (const token of [
  "jarvis-model-switcher",
  "jarvis-model-menu",
  "jarvis-model-info-btn",
  "jarvis-model-info-popover",
  "ModelDetailsList",
  "shortModelLabel",
]) {
  assert.ok(hud.includes(token), `ChatHud missing ${token}`);
}

const sidecar = readFileSync(new URL("../src/components/ai/useJarvisSidecar.tsx", import.meta.url), "utf8");
for (const token of ["activateLocalModel", "readLocalModels", "switchLocalModel", "localModels={localModels}"]) {
  assert.ok(sidecar.includes(token), `useJarvisSidecar missing ${token}`);
}

console.log("Chat model switcher checks: PASS");
