// Spec 501 (STRUCTURAL-SCREENING-1) static frontend checks.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(import.meta.dirname, "..");
const read = (rel) => readFileSync(resolve(root, rel), "utf8");

const api = read("src/api/structuralScreening.ts");
assert.match(api, /export const runStructuralScreening\b/, "API must export runStructuralScreening");
assert.match(
  api,
  /\/workspaces\/\$\{encodeURIComponent\(workspaceId\)\}\/bluecad\/structural-screening/,
  "API must call POST /workspaces/{workspace_id}/bluecad/structural-screening",
);

const motionPanel = read("src/pages/DesignMotionPanel.tsx");
assert.match(motionPanel, /import StructuralScreeningSection from "\.\.\/components\/design\/StructuralScreeningSection"/);
assert.match(motionPanel, /<StructuralScreeningSection workspaceId=\{workspaceId\} \/>/);

const section = read("src/components/design/StructuralScreeningSection.tsx");
assert.match(section, /Structural screening \(pre-FEM\)/);
assert.match(section, /getWorkspaceMaterials/);
assert.match(section, /listSimulationRuns/);
assert.match(section, /runStructuralScreening/);
assert.match(section, /manca il dato/);
assert.match(section, /Validity gates/);
assert.match(section, /Equations &amp; provenance/);
assert.match(section, /10x FEM Cross-Check/);
assert.match(section, /Persisted FEM run_id/);
assert.match(section, /open_end/);
assert.match(section, /closed_end/);
assert.doesNotMatch(section, /geometry_match|load_case_match|support_match|peak_stress_mpa/, "Must not expose forged FEM match flags or free peak stress inputs");
for (const field of ["water_kinematic_viscosity_m2_s", "fatigue_strength_exponent_b", "sn_min_cycles", "sn_max_cycles"]) {
  assert.match(section, new RegExp(`${field}:`), `Form must let users edit engine input ${field}`);
}

console.log("501 structural_screening: PASS");
