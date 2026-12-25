import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const read = (relative) => readFileSync(path.join(root, relative), "utf8");

const api = read("src/api/processDraft.ts");
const panel = read("src/components/process/LimitingScanPanel.tsx");
const editor = read("src/stages/ProcessDraftEditor.tsx");
const pkg = JSON.parse(read("package.json"));

for (const pattern of ["export type LimitingScan", "getDraftLimitingScan", "/limiting-scan", "SetScanSettingsOp", '"set_scan_settings"']) {
  assert.ok(api.includes(pattern), `processDraft.ts missing: ${pattern}`);
}

for (const pattern of [
  "Vincoli",
  "vincolante",
  "rispettato",
  "superato",
  "manca: ",
  "lunghezza consentita dalla prevalenza",
  'draft: "bozza"',
  'model_card: "scheda modello"',
  'assumption: "ipotesi"',
  "inlet_oxygen_fraction",
  "oxygen_limit_fraction",
  "peak_volumetric_productivity",
  "available_head",
  '"kg/(m3*d)", "kg/(m**3*h)", "g/(L*d)", "g/(L*h)"',
  '"Pa", "kPa", "bar", "psi"',
  "set_scan_settings",
  "Salva",
  "Azzera",
  "scheda Biology fissata",
  "getDraftLimitingScan(workspaceId, draftId)",
  "[workspaceId, draftId, revision]",
]) {
  assert.ok(panel.includes(pattern), `LimitingScanPanel.tsx missing: ${pattern}`);
}

// A missing check never shows a bar or a passed label.
assert.ok(panel.includes('check.verdict !== "missing"'), "bar and values only for computed checks");
assert.ok(!panel.includes('missing: "rispettato"'), "missing must never read as passed");

// The panel patches only through the editor's callback.
for (const method of ["POST", "PATCH", "PUT", "DELETE", "patchDraft"]) {
  assert.ok(!panel.includes(`"${method}"`) && !panel.includes(method === "patchDraft" ? method : `'${method}'`), `panel must not call ${method} itself`);
}

assert.ok(editor.includes("<LimitingScanPanel"), "editor must render <LimitingScanPanel");
assert.ok(editor.includes("onApply={apply}"), "editor must pass its apply path");
assert.ok(editor.includes("Vincoli"), "editor must include the Vincoli toggle");

assert.equal(pkg.scripts?.["test:473"], "node tests/473-limiting-scan-panel.mjs");
assert.ok(pkg.scripts?.build?.includes("npm run test:473"), "npm run build must include test:473");

console.log("473 limiting scan panel frontend conformance: PASS");
