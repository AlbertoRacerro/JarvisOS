import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");

const api = read("src/api/processDraft.ts");
const runResults = read("src/components/process/RunResults.tsx");

// Spec 407: API types and getRunProfiles helper
assert.ok(api.includes("export type FlowsheetSegmentProfiles"), "FlowsheetSegmentProfiles type exported");
assert.ok(api.includes("export type FlowsheetProfileSegment"), "FlowsheetProfileSegment type exported");
assert.ok(api.includes("export const getRunProfiles"), "getRunProfiles helper exported");
assert.match(api, /\/runs\/\$\{encodeURIComponent\(runId\)\}\/profiles/, "getRunProfiles hits /runs/{runId}/profiles");

// Spec 407: existing TABS literal strings remain untouched
assert.ok(
  runResults.includes('const TABS = ["Summary", "Boundary", "Streams", "Balances & findings"] as const;'),
  "ResultsWorkspace TABS array unchanged",
);

// Spec 407: collapsed details section in RunResults.tsx
assert.match(runResults, /<details className="results-profiles"[^>]*>/, "results-profiles details element present");
assert.doesNotMatch(runResults, /<details className="results-profiles"[^>]*\bopen\b/, "results-profiles starts collapsed");
assert.ok(runResults.includes("<summary>Profili lungo il flowsheet</summary>"), "Italian summary title present");
assert.ok(runResults.includes("Segmento {worst.seg.segmentIndex} del flowsheet"), "Worst-point Segmento N del flowsheet label present");
assert.ok(runResults.includes("Segmento {seg.segmentIndex} del flowsheet"), "Row Segmento N del flowsheet label present");
assert.ok(runResults.includes("non calcolato"), "Honest unavailable label present");
for (const heading of ["Segmento", "Corrente", "Da → A", "Gas / O2", "pH", "T", "P"]) {
  assert.ok(runResults.includes(`<th>${heading}</th>`), `Column header ${heading} present`);
}
assert.ok(runResults.includes("onSelectTag(seg.streamTag)"), "Clickable stream tag wired to onSelectTag");

console.log("407 flowsheet segment profiles checks passed");
