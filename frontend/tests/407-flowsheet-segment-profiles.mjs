import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");

const api = read("src/api/processDraft.ts");
const runResults = read("src/components/process/RunResults.tsx");

// Spec 407/454: API types; profiles arrive inside the run results view, no separate helper or route
assert.ok(api.includes("export type FlowsheetSegmentProfiles"), "FlowsheetSegmentProfiles type exported");
assert.ok(api.includes("export type FlowsheetProfileSegment"), "FlowsheetProfileSegment type exported");
assert.ok(!api.includes("getRunProfiles"), "getRunProfiles removed");
assert.doesNotMatch(api, /\/profiles`/, "no /profiles route call");
assert.match(api, /profiles: FlowsheetSegmentProfiles;/, "ResultsView carries profiles");
assert.ok(!runResults.includes("buildClientSegmentProfiles"), "client profile calculation removed");
assert.ok(!runResults.includes("pickWorst"), "client worst-point selection removed");
assert.ok(runResults.includes("view?.profiles"), "section renders the backend profiles");
assert.ok(runResults.includes("by_basis"), "gas worst points rendered per basis");
assert.ok(runResults.includes("w.reason"), "unavailable worst-point reason rendered");

// Spec 407: existing TABS literal strings remain untouched
assert.ok(
  runResults.includes('const TABS = ["Summary", "Boundary", "Streams", "Balances & findings"] as const;'),
  "ResultsWorkspace TABS array unchanged",
);

// Spec 407: collapsed details section in RunResults.tsx
assert.match(runResults, /<details className="results-profiles"[^>]*>/, "results-profiles details element present");
assert.doesNotMatch(runResults, /<details className="results-profiles"[^>]*\bopen\b/, "results-profiles starts collapsed");
assert.ok(runResults.includes("<summary>Profili lungo il flowsheet</summary>"), "Italian summary title present");
assert.ok(runResults.includes("Segmento {w.segment_index} del flowsheet"), "Worst-point Segmento N del flowsheet label present");
assert.ok(runResults.includes("Segmento {seg.segment_index} del flowsheet"), "Row Segmento N del flowsheet label present");
assert.ok(runResults.includes("non calcolato"), "Honest unavailable label present");
assert.ok(/q\.value === null && q\.reason/.test(runResults), "a missing cell value shows its reason as visible text, not only as a tooltip");
for (const heading of ["Segmento", "Corrente", "Da → A", "Gas / O2", "pH", "T", "P"]) {
  assert.ok(runResults.includes(`<th>${heading}</th>`), `Column header ${heading} present`);
}
assert.ok(runResults.includes("onSelectTag(seg.stream_tag)"), "Clickable stream tag wired to onSelectTag");

console.log("407 flowsheet segment profiles checks passed");
