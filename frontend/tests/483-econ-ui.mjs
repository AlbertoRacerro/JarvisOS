// Spec 483 (ECON-UI-1) static frontend checks: Costi stage wiring, DesignEconomicsPanel controls, and typed API client.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");

const designView = read("src/pages/designView.ts");
assert.match(designView, /"Costi"/, "STAGES includes Costi");
assert.match(designView, /Costi:\s*"costs"/, "STAGE_SLUG maps Costi to costs");
assert.match(designView, /Costi:\s*"Parameters"/, "STAGE_NODE maps Costi to Parameters");

const targets = read("src/app/designTargets.ts");
assert.match(targets, /"design\.stage\.costs":\s*\{\s*role:\s*"button",\s*name:\s*"Costi",\s*surface:\s*"design"\s*\}/);
assert.match(targets, /"design\.panel\.costs":\s*\{\s*role:\s*"region",\s*name:\s*"Costi",\s*surface:\s*"design",\s*when:\s*"Costi stage"\s*\}/);
assert.match(targets, /DesignStageName\s*=.*"Costi"/);
assert.match(targets, /Costi:\s*\[/);

const designProject = read("src/pages/DesignProject.tsx");
assert.match(designProject, /import DesignEconomicsPanel from "\.\/DesignEconomicsPanel"/);
assert.match(designProject, /costs:\s*"design\.stage\.costs"/);
assert.match(designProject, /<DesignEconomicsPanel\s+key=\{active\.id\}\s+workspaceId=\{active\.data_workspace_id\}\s+components=\{components\}/);

const economicsApi = read("src/api/economics.ts");
assert.match(economicsApi, /getWorkspaceEconomics/);
assert.match(economicsApi, /putWorkspaceEconomics/);
assert.match(economicsApi, /evaluateWorkspaceEconomics/);
assert.match(economicsApi, /undoWorkspaceEconomics/);
assert.match(economicsApi, /\/workspaces\/\$\{encodeURIComponent\(workspaceId\)\}\/economics/);
assert.match(economicsApi, /\/evaluate/);
assert.match(economicsApi, /\/undo\/\$\{encodeURIComponent\(undoToken\)\}/);

const panel = read("src/pages/DesignEconomicsPanel.tsx");
assert.match(panel, /designTarget\("design\.panel\.costs"\)/);
assert.match(panel, /Simula senza salvare/);
assert.match(panel, /Anteprima non salvata/);
assert.match(panel, /Salva/);
assert.match(panel, /scritto dall&apos;assistente|scritto dall'assistente/);
assert.match(panel, /Annulla/);
// The overview (what weighs most, what is missing) moved out of the panel into its own file.
const overview = read("src/pages/DesignCostsOverview.tsx");
assert.match(overview, /evaluation\?*\.missing_items/);
assert.match(overview, /evaluation\.annualized_hotspots/);
assert.match(overview, /evaluation\.capex_hotspots/);
assert.match(overview, /evaluation\.opex_hotspots/);
assert.match(panel, /<DesignCostsOverview /);

const pkg = read("package.json");
assert.match(pkg, /"test:483": "node tests\/483-econ-ui\.mjs"/);
assert.match(pkg, /npm run test:483/);

console.log("483 econ ui: ok");
