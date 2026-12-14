import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(new URL("../", import.meta.url).pathname);
const apiSrc = readFileSync(resolve(root, "src/api/researchJobs.ts"), "utf8");
const panelSrc = readFileSync(resolve(root, "src/components/ai/ResearchJobsPanel.tsx"), "utf8");
const sidecarSrc = readFileSync(resolve(root, "src/components/ai/useJarvisSidecar.tsx"), "utf8");

// API endpoints
assert.match(apiSrc, /\/workspaces\/\$\{encodeURIComponent\(workspaceId\)\}\/research-jobs/);
assert.match(apiSrc, /\/acknowledge/);
assert.match(apiSrc, /export function submitResearchJob/);
assert.match(apiSrc, /export function listResearchJobs/);
assert.match(apiSrc, /export function getResearchJob/);
assert.match(apiSrc, /export function acknowledgeResearchJobNotice/);

// Italian controls, evidence basis labels, completion notice, pagination & acknowledgement
assert.match(panelSrc, /export const RESEARCH_BUTTON_LABEL = "Ricerche"/);
assert.match(panelSrc, /Avvia ricerca in secondo piano/);
assert.match(panelSrc, /research-completion-notice/);
assert.match(panelSrc, /Conferma presa visione/);
assert.match(panelSrc, /Testo completo/);
assert.match(panelSrc, /Solo abstract/);
assert.match(panelSrc, /Affermazione archiviata/);
assert.match(panelSrc, /Solo metadati/);
assert.match(panelSrc, /da verificare/);
assert.match(panelSrc, /item\.uncertainty/);
assert.match(panelSrc, /Pagine PDF lette/);
assert.match(panelSrc, /export function retrievedScopeLabel\(scope: ResearchRetrievedScope\)/);
for (const scope of ["full_text", "page", "metadata_abstract", "stored_claim", "metadata_only"]) {
  assert.match(panelSrc, new RegExp(`scope === "${scope}"`));
}
assert.match(panelSrc, /recuperato: \{retrievedScopeLabel\(item\.retrieved_scope\)\}/);
assert.match(apiSrc, /"partial_text"/);
assert.match(panelSrc, /Object\.entries\(selectedJob\.source_errors\)/);
assert.match(panelSrc, /Limite di copertura: \{lim\}/);
assert.match(panelSrc, /Dichiarazione aziendale/);
assert.match(panelSrc, /Precedenti/);
assert.match(panelSrc, /Successive/);

// Wired inside the Jarvis conversation sidecar
assert.match(sidecarSrc, /ResearchJobsControls/);

console.log("467 background research jobs frontend checks: OK");
