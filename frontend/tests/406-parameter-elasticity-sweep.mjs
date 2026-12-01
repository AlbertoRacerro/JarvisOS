import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
const panel = read("src/components/BenchRunsPanel.tsx");
const api = read("src/api/benchRuns.ts");

assert.ok(panel.includes('<details className="bench-elasticity">'), "collapsed elasticity details section");
assert.ok(!/<details[^>]*className="bench-elasticity"[^>]*\sopen[\s>=]/.test(panel), "elasticity section starts collapsed");
assert.ok(panel.includes("<summary>Analisi di elasticità</summary>"), "Italian summary title");
assert.ok(panel.includes("Parametro da variare"), "parameter selector label");
assert.ok(panel.includes("Fattore min"), "min factor input label");
assert.ok(panel.includes("Fattore max"), "max factor input label");
assert.ok(panel.includes("Punti"), "points input label");
assert.ok(panel.includes("Calcola elasticità"), "run sweep button label");
for (const col of ["Output", "Base", "Elasticità", "A ×min", "A ×max", "Andamento"]) {
  assert.ok(panel.includes(col), `table column ${col}`);
}
assert.ok(panel.includes("failed_point_count > 0"), "renders warning when points fail");
assert.ok(api.includes("runElasticitySweep"), "API helper runElasticitySweep");
assert.ok(api.includes("/elasticity-sweep"), "API helper hits /elasticity-sweep");
assert.ok(api.includes("ElasticitySweepResponse"), "exports ElasticitySweepResponse type");

console.log("406 parameter elasticity sweep checks passed");
