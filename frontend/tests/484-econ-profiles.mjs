// Spec 484 (ECON-PROFILES-1) static frontend checks: version profile_role, quotes/raw-material floor, drivers, and version diff.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");

const designProjectApi = read("src/api/designProject.ts");
assert.match(designProjectApi, /profile_role:\s*"prototype"\s*\|\s*"target"\s*\|\s*null/);
assert.match(designProjectApi, /updateDesignVersion\s*=/);
assert.match(designProjectApi, /"PATCH"/);
assert.match(designProjectApi, /diffDesignVersions\s*=/);
assert.match(designProjectApi, /\/diff\?/);

const economicsApi = read("src/api/economics.ts");
assert.match(economicsApi, /export type ProfileRole\s*=\s*"prototype"\s*\|\s*"target"\s*\|\s*null/);
assert.match(economicsApi, /export type QuoteTier\s*=/);
assert.match(economicsApi, /export type ProvenancedDriver\s*=/);
assert.match(economicsApi, /export type ProductionDrivers\s*=/);
assert.match(economicsApi, /export type EconomicsDiffSummary\s*=/);
assert.match(economicsApi, /"missing_cad_volume"/);
assert.match(economicsApi, /"missing_production_driver"/);
assert.match(economicsApi, /cost_per_kg_dry_weight/);
assert.match(economicsApi, /driver_sensitivities/);

const designProject = read("src/pages/DesignProject.tsx");
assert.match(designProject, /design-new-version-role/);
assert.match(designProject, /item\.profile_role/);
assert.match(designProject, /updateDesignVersion\(/);
assert.match(designProject, /onRoleChange=/);

const panel = read("src/pages/DesignEconomicsPanel.tsx");
assert.match(panel, /econ-profile-role/);
assert.match(panel, /V0 · prototype/);
assert.match(panel, /V1 · target/);
assert.match(panel, /CAPEX approvvigionamento/);
assert.match(panel, /Quotazione \{tier\}/);
assert.match(panel, /CAPEX livello volume/);
assert.match(panel, /CAPEX densità/);
assert.match(panel, /CAPEX prezzo materia prima/);
assert.match(panel, /CAPEX volume manuale/);
assert.match(panel, /Volume CAD mancante/);
assert.match(panel, /Raw-material floor:/);
assert.match(panel, /Driver di produzione e €\/kg/);
assert.match(panel, /Sensibilità \(ordine tornado\)/);
assert.match(panel, /Confronta versioni \(V0 \/ V1\)/);
assert.match(panel, /diffDesignVersions\(/);
assert.match(panel, /Delta %/);

const pkg = read("package.json");
assert.match(pkg, /"test:484": "node tests\/484-econ-profiles\.mjs"/);
assert.match(pkg, /npm run test:484/);

console.log("484 econ profiles: ok");
