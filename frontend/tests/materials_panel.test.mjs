// Spec 500 (MATERIALS-LIBRARY-1) static frontend checks: Materials stage wiring, DesignMaterialsPanel controls, and API client.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(import.meta.dirname, "..");
const read = (rel) => readFileSync(resolve(root, rel), "utf8");

const designView = read("src/pages/designView.ts");
assert.match(designView, /"Materials"/, "STAGES includes Materials");
assert.match(designView, /Materials:\s*"materials"/, "STAGE_SLUG maps Materials to materials");
assert.match(designView, /Materials:\s*"Materials"/, "STAGE_NODE maps Materials to Materials");

const targets = read("src/app/designTargets.ts");
assert.match(targets, /"design\.stage\.materials":\s*\{\s*role:\s*"button",\s*name:\s*"Materiali",\s*surface:\s*"design",\s*when:\s*"Modello 3D space"\s*\}/);
assert.match(targets, /"design\.panel\.materials":\s*\{\s*role:\s*"region",\s*name:\s*"Materials",\s*surface:\s*"design",\s*when:\s*"Materials stage"\s*\}/);
assert.match(targets, /DesignStageName\s*=.*"Materials"/);
assert.match(targets, /Materials:\s*\[/);

const designProject = read("src/pages/DesignProject.tsx");
assert.match(designProject, /import DesignMaterialsPanel from "\.\/DesignMaterialsPanel"/);
assert.match(designProject, /Materials:\s*"design\.stage\.materials"/);
assert.match(designProject, /<DesignMaterialsPanel\b/);

const api = read("src/api/materials.ts");
assert.match(api, /export const getWorkspaceMaterials\b/);
assert.match(api, /export const createWorkspaceMaterial\b/);
assert.match(api, /export const updateWorkspaceMaterial\b/);
assert.match(api, /export const deleteWorkspaceMaterial\b/);
assert.match(api, /export const undoWorkspaceMaterials\b/);

const panel = read("src/pages/DesignMaterialsPanel.tsx");
assert.match(panel, /designTarget\("design\.panel\.materials"\)/);
assert.match(panel, /manca il dato/);
assert.match(panel, /Nuovo materiale/);
assert.match(panel, /Save property/);
assert.match(panel, /Annulla la modifica di Jarvis/);
assert.match(panel, /activeUndoToken\s*=\s*data\?\.undo_token\s*\?\?\s*null/);
assert.doesNotMatch(panel, /selectedCard\?\.undo_token/);
assert.match(panel, /await load\(selectedId\)/);
