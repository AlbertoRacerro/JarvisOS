import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const read = (relative) => fs.readFileSync(path.join(root, relative), "utf8");
const assert = (condition, message) => {
  if (!condition) throw new Error(`479 frontend conformance failure: ${message}`);
};

const api = read("src/api/projectKnowledge.ts");
const mapView = read("src/components/fusion/DesignMapView.tsx");
const panel = read("src/components/fusion/BlockerCoveragePanel.tsx");
const pkg = JSON.parse(read("package.json"));

// 1. API routes in projectKnowledge.ts
for (const pathPart of [
  "/design-map/blocker-coverage",
  "/design-map/blockers",
  "/coverage-links",
  "/measurements",
  "/measurements/suggest-from-dynamic",
  "/design-map/blocker-coverage/undo/",
]) {
  assert(api.includes(pathPart), `projectKnowledge.ts missing endpoint pattern: ${pathPart}`);
}

// 2. DesignMapView sub-tab switch
for (const pattern of [
  'role="tablist"',
  'role="tab"',
  "Mappa variabili",
  "Copertura blocchi",
  "BlockerCoveragePanel",
]) {
  assert(mapView.includes(pattern), `DesignMapView.tsx missing pattern: ${pattern}`);
}

// 3. BlockerCoveragePanel labels, KPI ordering, missing-data honesty, assistant badge/undo, dynamic suggestion
for (const pattern of [
  "Filtro articolo di prova",
  "Tutti",
  "prototype",
  "pilot",
  "plant",
  "component",
  "Non coperto",
  "Dati mancanti",
  "Parziale",
  "Coperto",
  "Chiuso da prova",
  "manca",
  "scritto dall'assistente",
  "Annulla",
  "Produttività",
  "Resistenza / durabilità",
  "Costo",
  "Aggiungi blocco",
  "Collega evidenza",
  "Aggiungi misura",
  "Suggerisci da run dinamici",
  "Ritira",
]) {
  assert(panel.includes(pattern), `BlockerCoveragePanel.tsx missing required label/pattern: ${pattern}`);
}

const prodIdx = panel.indexOf('"productivity"');
const resIdx = panel.indexOf('"resistance_durability"');
const costIdx = panel.indexOf('"cost"');
assert(prodIdx >= 0 && resIdx > prodIdx && costIdx > resIdx, "KPI categories must be ordered productivity -> resistance_durability -> cost");

// 4. Build chain registration
assert(
  pkg.scripts?.["test:479"] === "node tests/479-blocker-coverage.mjs",
  "package.json must expose test:479"
);
assert(
  pkg.scripts?.build?.includes("npm run test:479"),
  "npm run build must run test:479"
);

console.log("479 Blocker Coverage frontend conformance: PASS");
