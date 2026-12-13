import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// Spec 472: Primary-KPI version comparison with Spec 484 cost alongside, and secondary Pareto disclosure.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");

const section = read("src/components/design/VersionPareto.tsx");
const api = read("src/api/designProject.ts");
const page = read("src/pages/DesignProject.tsx");

assert.match(page, /<VersionPareto projectId=\{projectId\} \/>/, "mounted in DesignProject");
assert.match(api, /\/primary-kpi`/, "API client calls /primary-kpi route");
assert.match(api, /compareVersionsByPrimaryKpi/, "typed primary KPI comparison function exported");

assert.match(section, /aria-label="KPI principale"/, "explicit primary KPI selector");
assert.match(section, /<option value="">— Seleziona KPI principale —<\/option>/, "no silent default primary KPI");
assert.match(section, /aria-label="Senso KPI principale"/, "explicit sense selector");
assert.match(section, /aria-label="Unità di riferimento"/, "explicit reference unit selector when multiple units exist");
assert.match(section, /design-project__primary-kpi-col/, "primary KPI column is visually distinct");
assert.match(section, /Costo \/ kg secco \(Spec 484\)/, "Spec 484 cost per kg column");
assert.match(section, /Dettaglio costi/, "expanded annualized cost detail");
assert.match(section, /aria-label="Versioni non confrontabili"/, "non-comparable versions table below comparable rows");
assert.match(section, /<details className="design-project__pareto-secondary">[\s\S]*?<summary>Analisi Pareto e pesi \(secondaria\)<\/summary>/, "Pareto/weighted analysis behind secondary disclosure");
assert.doesNotMatch(section, /Math\.(min|max)|\.sort\(/, "ordering is computed by the backend, not the browser");

console.log("version primary kpi comparison: ok");
