import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
function load(rel, imports = {}) {
  const mod = { exports: {} };
  const code = ts.transpileModule(fs.readFileSync(resolve(root, rel), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  new Function("require", "module", "exports", code)((name) => imports[name] ?? require(name), mod, mod.exports);
  return mod.exports;
}
const mesh = load("src/pages/cfdMeshSetup.ts");
const { observableRows } = load("src/pages/cfdGenericFlowSetup.ts", { "./cfdMeshSetup": mesh });

const rows = observableRows({
  max_courant_number: 0.5,
  temperature_limit: { min_k: 283.15, max_k: 303.15, phases: {
    air: { clamp_events: 2, max_limited_cells: 7, unlimited_tmin_k: 250, unlimited_tmax_k: 295 },
  } },
}, "twoPhaseEulerFoam");
const bounds = rows.find((row) => row.key === "temperature_limit_bounds");
assert.equal(bounds.value, "283.15 to 303.15");
const air = rows.find((row) => row.key === "temperature_limit_air");
assert.equal(air.value, "2 (7; 250 / 295)");
const water = rows.find((row) => row.key === "temperature_limit_water");
assert.equal(water.value, "no telemetry");
assert(!observableRows({ max_courant_number: 0.5 }, "twoPhaseEulerFoam").some((row) => row.key.startsWith("temperature_limit")));
