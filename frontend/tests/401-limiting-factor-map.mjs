import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");

const api = read("src/components/dynamic/dynamicApi.ts");
const results = read("src/components/dynamic/RunResultsView.tsx");

// Spec 401: limiting-factor map API helper & types
assert.ok(api.includes("export type LimitingFactorResult"), "LimitingFactorResult type exported");
assert.ok(api.includes("getLimitingFactors"), "getLimitingFactors helper exported");
assert.match(api, /\/limiting-factors\?/, "getLimitingFactors hits /limiting-factors");

// Spec 401: collapsed section in RunResultsView mounted after DiscriminatingSection
assert.ok(results.includes('className="dyn-limiting"'), "dyn-limiting class present");
assert.ok(results.includes("data-limiting-factors"), "data-limiting-factors present");
assert.ok(results.includes("<summary>Fattori limitanti della crescita</summary>"), "Italian summary title");
assert.match(results, /<details className="dyn-limiting"[^>]*data-limiting-factors>/, "details element collapsed by default");
assert.doesNotMatch(results, /<details className="dyn-limiting"[^>]*\bopen\b/, "section starts collapsed");
assert.ok(results.includes("Calcola mappa"), "Calcola mappa button present");
assert.ok(results.includes("data-limiting-headline"), "headline marker present");
assert.ok(results.includes("non modellato"), "inactive factor label present");
for (const label of ["Luce", "Temperatura", "Azoto", "CO2", "Nessuno"]) {
  assert.ok(results.includes(label), `share label ${label} present`);
}
assert.ok(results.includes("o2_diagnostic.supersaturated"), "O2 supersaturation notice guarded");
assert.ok(
  results.indexOf("<LimitingFactorsSection ") > results.indexOf("<DiscriminatingSection "),
  "LimitingFactorsSection mounted right after DiscriminatingSection"
);

// Ensure LimitingFactorsSection only fetches on click (no useEffect inside LimitingFactorsSection)
const fnStart = results.indexOf("function LimitingFactorsSection(");
const fnEnd = results.indexOf("export default function RunResultsView(");
assert.ok(fnStart >= 0 && fnEnd > fnStart, "LimitingFactorsSection definition found");
const sectionBody = results.slice(fnStart, fnEnd);
assert.doesNotMatch(sectionBody, /useEffect/, "LimitingFactorsSection must fetch only on click, never on mount");

console.log("401 limiting factor map checks passed");
