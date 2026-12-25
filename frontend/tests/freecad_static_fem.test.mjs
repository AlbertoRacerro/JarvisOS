// Spec 503 (FREECAD-STATIC-FEM-1) static frontend checks: section, Italian labels, source tags, contract-driven controls.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const root = resolve(import.meta.dirname, "..");
const read = (rel) => readFileSync(resolve(root, rel), "utf8");

const api = read("src/api/freecadFem.ts");
for (const route of ["/status", "/settings-contract", "/files", "/setup?", "/setup`", "/setup/undo", "/setup/inspect`", "/setup/inspection?", "/runs`", "/run-proposal`", "/run-proposal/confirm", "/run-proposal/dismiss"]) {
  assert.ok(api.includes("${base(workspaceId)}" + route), `API must call ${route}`);
}
assert.ok(api.includes("${base(workspaceId)}/runs/${encodeURIComponent(runId)}/analysis.FCStd"), "API must build analysis.FCStd download URL");
assert.match(api, /\/workspaces\/\$\{encodeURIComponent\(workspaceId\)\}\/bluecad\/freecad-fem/);
assert.doesNotMatch(api, /source\s*[:=]\s*["'](chat|user)/, "the client never sends a source: the server fixes it");
for (const name of ["getFemContract", "putFemSetup", "undoFemSetup", "startFemRun", "confirmFemProposal", "dismissFemProposal", "femRunAnalysisUrl"]) {
  assert.match(api, new RegExp(`export const ${name}\\b`), `API must export ${name}`);
}
assert.match(api, /object_name:\s*string \| null/, "FemProposal exposes object_name");
assert.match(api, /inspectFemPart = .*objectName\?: string \| null/);
assert.match(api, /startFemRun = .*objectName\?: string \| null/);

const motion = read("src/pages/DesignMotionPanel.tsx");
assert.match(motion, /import FreecadStaticFemPanel from "\.\.\/components\/design\/FreecadStaticFemPanel"/);
assert.ok(
  motion.indexOf("<StructuralScreeningSection") < motion.indexOf("<FreecadStaticFemPanel workspaceId={workspaceId} />"),
  "the FEM section sits below the structural screening section",
);

const panel = read("src/components/design/FreecadStaticFemPanel.tsx");
for (const text of [
  "Analisi statica (FreeCAD)",
  "FreeCAD pronto",
  "FreeCAD non disponibile",
  "Analisi non disponibile",
  "Documento FreeCAD",
  "Solido della parte",
  "Parametri nominati della parte",
  "Materiale (libreria Materiali)",
  "Vincoli fissi",
  "Forze",
  "Pressioni",
  "Peso proprio",
  "Dimensione massima mesh",
  "Solutore matriciale",
  "Avvia analisi",
  "Salva impostazioni",
  "Annulla modifiche",
  "Annulla modifica della chat",
  "Ripristina impostazioni predefinite",
  "La chat propone di avviare l&apos;analisi",
  "Conferma e avvia",
  "Scarica analysis.FCStd",
  "Spostamento massimo",
  "Von Mises massima",
  "Reazioni vincolari",
  "Controllo di equilibrio",
  "Impostazioni native fissate",
  "Versioni e hash degli strumenti",
  "Log del solutore",
  "Impostazioni non ancora modificabili",
  "Impostazioni di questa analisi",
  "manca il dato",
]) {
  assert.ok(panel.includes(text), `section must show: ${text}`);
}
for (const [source, label] of [["default", "predefinito"], ["local_model", "assistente"], ["user", "utente"], ["chat", "chat"]]) {
  assert.match(panel, new RegExp(`${source}: "${label}"`), `source ${source} is labelled ${label}`);
}
assert.match(panel, /data-fem-source=\{value\}/, "each setting carries a source badge");
assert.match(panel, /disabled=\{!canRun\}/, "run is disabled when FreeCAD is unavailable, the setup is unsaved or a run is busy");
assert.match(panel, /const canRun = ready &&/);
assert.match(panel, /Object\.entries\(contract\.editable\)/, "controls come from the contract endpoint, the single list the chat tool also reads");
assert.match(panel, /contract\.not_yet_editable/, "the not-yet-editable list with reasons is shown");
// Every field of the settings contract has a label and a section title (the backend list is checked by the pytest contract test).
const contractFields = readFileSync(resolve(root, "../backend/app/modules/bluecad/freecad_fem/settings.py"), "utf8");
const names = [...contractFields.matchAll(/^    "([a-z0-9_]+)": \{"section": "/gm)].map((m) => m[1]);
assert.ok(names.length >= 14, "the contract fields were found");
for (const name of names) assert.match(panel, new RegExp(`\\b${name}: "`), `field ${name} needs an Italian label`);
for (const section of ["material", "constraints", "mesh", "solver"]) assert.match(panel, new RegExp(`${section}: "`));

console.log("freecad_static_fem: ok");

// Review r1: the proposal card shows the setup that will run and confirming is blocked while the screen differs from the stored setup.
assert.match(panel, /data-fem-proposal-setup/, "the proposal card shows the setup summary");
for (const text of ["Solido: ${proposal.object_name", "Materiale: ${proposal.material.name}", "vincoli fissi:", "forze:", "pressioni:", "mesh max", "solutore"]) {
  assert.ok(panel.includes(text), `proposal summary must show: ${text}`);
}
assert.match(panel, /const canConfirm = ready && busy === null && confirmBlock === null/, "confirm is gated on readiness, busy and no block");
assert.match(panel, /proposal\.file_sha256 !== fileSha/, "confirm is blocked when the proposal's file is not the selected one");
assert.match(panel, /dirtyFields\.length > 0\s*\?\s*"Hai modifiche non salvate/, "confirm is blocked by unsaved edits and says why");
assert.match(panel, /disabled=\{!canConfirm\}/, "the confirm button uses canConfirm");
assert.match(panel, /data-fem-proposal-block/, "the reason is shown next to the button");
assert.ok(panel.includes("Si può annullare solo l&apos;ultima modifica della chat."), "the UI says only the last chat change can be undone");

// Review r2 (P1/P2/P3): solid selector, corrupt setup recovery, race guards, verdict badge gating, interrupted state, completeness, and P3 cleanups.
assert.match(panel, /inspection\.solids\.map/, "inspection.solids renders as selector options");
assert.match(panel, /FREECAD_FEM_SETUP_CORRUPT/, "handles corrupt setup 409 explicitly");
assert.match(panel, /contextSeq\.current/, "guards loadContext against out-of-order workspace responses");
assert.match(panel, /runSeq\.current/, "guards selectRun against out-of-order run responses");
assert.match(panel, /if \(status === "completed"\)\s*\{\s*if \(verdict === "pass"\) return "pass";/s, "only completed+pass uses check-badge--pass");
assert.match(panel, /status === "interrupted".*"interrotta"/s, "interrupted runs render as interrotta");
assert.match(panel, /open=\{activeRun\.status === "failed" \|\| activeRun\.status === "interrupted"\}/, "auto-opens solver log for failed and interrupted runs");
assert.match(panel, /results\.reactions\.per_constraint/, "displays per-constraint reactions");
assert.match(panel, /activeRun\.fixed_native_settings/, "displays fixed_native_settings even on failed runs");
assert.match(panel, /results\.mesh\.nodes/, "displays mesh node count");
assert.match(panel, /results\.mesh\.volumes/, "displays mesh element count");
assert.match(panel, /meshElementTypeLabel/, "displays mesh element type");
assert.match(panel, /inspectFemPart\(targetWorkspace, targetSha, cleanOverrides, selectedObject\)/, "inspectPart uses cleanOverrides");
assert.match(panel, /key=\{`\$\{file\.file_sha256\}:\$\{file\.file_name\}`\}/, "file option key is unique across duplicate hashes");
