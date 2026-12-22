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
assert.match(api, /\/workspaces\/\$\{encodeURIComponent\(workspaceId\)\}\/bluecad\/freecad-fem/);
assert.doesNotMatch(api, /source\s*[:=]\s*["'](chat|user)/, "the client never sends a source: the server fixes it");
for (const name of ["getFemContract", "putFemSetup", "undoFemSetup", "startFemRun", "confirmFemProposal", "dismissFemProposal"]) {
  assert.match(api, new RegExp(`export const ${name}\\b`), `API must export ${name}`);
}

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
  "Annulla modifica della chat",
  "La chat propone di avviare l&apos;analisi",
  "Conferma e avvia",
  "Spostamento massimo",
  "Von Mises massima",
  "Reazioni vincolari",
  "Controllo di equilibrio",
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
