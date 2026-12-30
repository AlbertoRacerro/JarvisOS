import fs from "node:fs";
import assert from "node:assert/strict";

const sidecar = fs.readFileSync(new URL("../src/components/ai/useJarvisSidecar.tsx", import.meta.url), "utf8");
const api = fs.readFileSync(new URL("../src/api/threads.ts", import.meta.url), "utf8");
const css = fs.readFileSync(new URL("../src/components/ai/JarvisSidecar.css", import.meta.url), "utf8");

// Requirement 4: sidecar live steps & plan UI presence
assert.match(sidecar, /<RunningAnswer [\s\S]*steps=\{interaction\.live_steps\}/);
assert.match(sidecar, /jarvis-turn-progress/);
assert.match(sidecar, /jarvis-plan-box/);
assert.match(sidecar, /jarvis-tool-steps-box/);
assert.match(sidecar, />Piano</);
assert.match(sidecar, /Risultati annotati/);
assert.match(sidecar, />Passi</);
assert.match(sidecar, /interaction\.turn_plan/);
assert.match(sidecar, /interaction\.live_steps/);

// Type definitions in threads.ts
assert.match(api, /export type TurnPlanStep =/);
assert.match(api, /export type TurnPlanFinding =/);
assert.match(api, /export type TurnPlan =/);
assert.match(api, /export type LiveStep =/);
assert.match(api, /turn_plan\?: TurnPlan \| null/);
assert.match(api, /live_steps\?: LiveStep\[\]/);

// CSS styles
assert.match(css, /\.jarvis-running__steps/);
assert.match(css, /\.jarvis-turn-progress/);
assert.match(css, /\.jarvis-plan-box/);
assert.match(css, /\.jarvis-live-step/);

console.log("362 Hermes saved plan and live steps source checks passed");
