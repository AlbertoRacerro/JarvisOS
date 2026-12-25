import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const read = (relative) => readFileSync(path.join(root, relative), "utf8");

const bioApi = read("src/api/bioModels.ts");
const bioLib = read("src/components/process/BiologyModelLibrary.tsx");
const editor = read("src/stages/ProcessDraftEditor.tsx");
const limitsEditor = read("src/components/process/QuantityLimitsEditor.tsx");
const limitsPanel = read("src/components/process/QuantityLimitsPanel.tsx");
const steadyResults = read("src/components/process/RunResults.tsx");
const dynApi = read("src/components/dynamic/dynamicApi.ts");
const dynResults = read("src/components/dynamic/RunResultsView.tsx");
const pkg = JSON.parse(read("package.json"));

for (const pattern of ["setBioQuantityLimit", "deleteBioQuantityLimit", "repinBioCard", "QuantityLimit", "LimitCheckRead"]) {
  assert.ok(bioApi.includes(pattern), `bioModels.ts missing: ${pattern}`);
}

for (const pattern of [
  "Quantity limits",
  "dissolved_oxygen",
  "wall_shear_stress",
  "ph",
  "salinity",
  "limite non inserito: tolleranza non verificata",
  "Update card to latest set",
  "repinBioCard",
]) {
  assert.ok(bioLib.includes(pattern), `BiologyModelLibrary.tsx missing: ${pattern}`);
}

assert.ok(editor.includes("QuantityLimitsEditor"), "ProcessDraftEditor.tsx must render QuantityLimitsEditor");
assert.ok(editor.includes("key={selected.id}"), "ProcessDraftEditor.tsx must key QuantityLimitsEditor by selected.id");
assert.ok(editor.includes("rethrow: true"), "ProcessDraftEditor.tsx must rethrow apply errors for QuantityLimitsEditor");
assert.ok(editor.includes("set_quantity_limits"), "ProcessDraftEditor.tsx must dispatch set_quantity_limits");
assert.ok(bioLib.includes("Number.isFinite"), "BiologyModelLibrary.tsx must reject non-finite limit inputs");
assert.ok(limitsEditor.includes("process-limits-section"), "QuantityLimitsEditor.tsx must expose process-limits-section");
assert.ok(limitsEditor.includes("NumericInput"), "QuantityLimitsEditor.tsx must use NumericInput");
for (const [source, label, incMin, incMax] of [
  [limitsEditor, "Process", "Includi minimo", "Includi massimo"],
  [bioLib, "Biology", "Include minimum", "Include maximum"],
]) {
  assert.ok(source.includes(incMin) && source.includes(incMax), `${label} editor must expose both boundary flags`);
  assert.match(source, /inclusive_min:\s*(inclusiveMin|limitInclusiveMin)/, `${label} editor must save minimum inclusion`);
  assert.match(source, /inclusive_max:\s*(inclusiveMax|limitInclusiveMax)/, `${label} editor must save maximum inclusion`);
}

for (const pattern of [
  "Entro i limiti",
  "Superato",
  "Limite non inserito: tolleranza non verificata",
  "Non valutato",
]) {
  assert.ok(limitsPanel.includes(pattern), `QuantityLimitsPanel.tsx missing badge: ${pattern}`);
}

assert.ok(steadyResults.includes("QuantityLimitsPanel"), "RunResults.tsx must render QuantityLimitsPanel");
assert.ok(dynApi.includes("getDynamicLimitChecks"), "dynamicApi.ts must expose getDynamicLimitChecks");
assert.ok(dynResults.includes("getDynamicLimitChecks"), "RunResultsView.tsx must call getDynamicLimitChecks");
assert.ok(dynResults.includes("QuantityLimitsPanel"), "RunResultsView.tsx must render QuantityLimitsPanel");
assert.ok(dynResults.includes("dynamic-limit-checks-error"), "RunResultsView.tsx must report unavailable limit checks");

assert.ok(pkg.scripts["test:471"], "package.json missing test:471 script");
assert.ok(pkg.scripts.build.includes("npm run test:471"), "package.json build script must run test:471");

console.log("471 quantity limits frontend conformance: PASS");
