import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const read = (relative) => readFileSync(path.join(root, relative), "utf8");

const bioApi = read("src/api/bioModels.ts");
const bioLib = read("src/components/process/BiologyModelLibrary.tsx");
const draftApi = read("src/api/processDraft.ts");
const layout = read("src/components/process/resultsLayout.ts");
const editor = read("src/stages/ProcessDraftEditor.tsx");
const inspector = read("src/components/process/ShearExposureInspector.tsx");
const resultsPanel = read("src/components/process/ShearExposureResultsPanel.tsx");
const steadyResults = read("src/components/process/RunResults.tsx");
const dynApi = read("src/components/dynamic/dynamicApi.ts");
const dynResults = read("src/components/dynamic/RunResultsView.tsx");
const pkg = JSON.parse(read("package.json"));

assert.ok(bioApi.includes("shear_damage_fraction_per_passage"), "bioModels.ts missing shear_damage_fraction_per_passage");
assert.ok(bioLib.includes("shear_damage_fraction_per_passage"), "BiologyModelLibrary.tsx must expose phi field");

for (const pattern of ["listCfdPipeRuns", "ShearExposureResultRead", "CfdPipeRunSummary", "shear_exposure", "setting_sources"]) {
  assert.ok(draftApi.includes(pattern), `processDraft.ts missing: ${pattern}`);
}
assert.ok(layout.includes("shearUnits"), "resultsLayout.ts must expose shearUnits");

for (const pattern of ["ShearExposureInspector", 'ShearExposure: "SE"', 'unit.type === "ShearExposure"']) {
  assert.ok(editor.includes(pattern), `ProcessDraftEditor.tsx missing: ${pattern}`);
}

for (const pattern of [
  "shear-exposure-inspector",
  "source_kind",
  "geometry_family",
  "has_inserts",
  "returns_to_culture",
  "cfd_pipe_run",
  "cfd_summary",
  "screening_smooth_pipe",
  "screening_bare_impeller",
  "set_unit_model",
  "shear-insert-refusal",
  "shear-cfd-geometry-mismatch-banner",
  "SHEAR_CFD_GEOMETRY_MISMATCH",
  "setting_sources",
  "CFD",
]) {
  assert.ok(inspector.includes(pattern), `ShearExposureInspector.tsx missing: ${pattern}`);
}

for (const pattern of [
  "questo dato manca, non posso calcolarlo",
  "item.refusal_code",
  "item.status === \"missing_data\"",
  "Percorso raccolta — nessuna penalità sulla coltura",
  "culture_viability_penalty_applied=false",
  "Provenienza impostazioni e fonte",
  "limit_check",
  "verdetto di idoneità sospeso",
  "not_reported",
]) {
  assert.ok(resultsPanel.includes(pattern), `ShearExposureResultsPanel.tsx missing: ${pattern}`);
}

assert.ok(steadyResults.includes("ShearExposureResultsPanel"), "RunResults.tsx must render ShearExposureResultsPanel");
assert.ok(dynApi.includes("getDynamicShearExposure"), "dynamicApi.ts must expose getDynamicShearExposure");
assert.ok(dynResults.includes("getDynamicShearExposure"), "RunResultsView.tsx must call getDynamicShearExposure");
assert.ok(dynResults.includes("ShearExposureResultsPanel"), "RunResultsView.tsx must render ShearExposureResultsPanel");
assert.ok(dynResults.includes("dynamic-shear-exposure-error"), "RunResultsView.tsx must report unavailable dynamic shear exposure");

assert.ok(pkg.scripts["test:469"], "package.json missing test:469 script");
assert.ok(pkg.scripts.build.includes("npm run test:469"), "package.json build script must run test:469");

console.log("469 shear exposure frontend conformance: PASS");
