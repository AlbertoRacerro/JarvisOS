import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

// Spec 413: the "Confronto profili sito" section in EnvironmentPanel.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");

const panel = read("src/stages/EnvironmentPanel.tsx");
const section = read("src/components/environment/SiteProfileCompare.tsx");
const api = read("src/components/environment/api.ts");

assert.match(
  panel,
  /<SiteProfileCompare workspaceId=\{workspaceId\} profiles=\{profiles\} \/>/,
  "SiteProfileCompare mounted in EnvironmentPanel",
);
assert.match(
  section,
  /<details className="environment-card environment-compare">[\s\S]*?<summary>Confronto profili sito<\/summary>/,
  "collapsed section title",
);
assert.match(section, /aria-label="Profilo base"/, "baseline profile selector");
assert.match(section, /aria-label="Profilo candidato"/, "candidate profile selector");
assert.match(section, /Confronta profili/, "compare button");
for (const label of ["Forzanti", "Processo", "Economia", "CFD", "FEM"]) {
  assert.match(section, new RegExp(label), `chain status badge ${label}`);
}
for (const col of ["Dominio", "Metrica", "Base", "Candidato", "Delta", "Delta %"]) {
  assert.match(section, new RegExp(`<th>${col}</th>`), `ranked deltas column ${col}`);
}
assert.match(section, /seqRef/, "monotonic sequence ref guards against stale responses");
assert.match(api, /\/compare-profiles/, "calls backend compare-profiles route");
assert.doesNotMatch(
  section,
  /\.sort\(/,
  "delta ranking is computed by the backend, not the browser",
);

console.log("site profile compare section: ok");
