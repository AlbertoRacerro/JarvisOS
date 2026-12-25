import assert from "node:assert/strict";
import fs from "node:fs";

const editor = fs.readFileSync(new URL("../src/stages/ProcessDraftEditor.tsx", import.meta.url), "utf8");
const contract = fs.readFileSync(new URL("../src/api/processDraft.ts", import.meta.url), "utf8");
const css = fs.readFileSync(new URL("../src/stages/ProcessDraftEditor.css", import.meta.url), "utf8");

for (const text of [
  "Terreno di coltura", "Questo alimento contiene una coltura", "Biomassa X", "Azoto disciolto (come N)",
  "Fosforo disciolto (come P)", "O₂ disciolto", "DIC", "Salinità", "set_stream_culture",
  "Coltura · Jarvis", "draft-owner-badge", "Regola coltura",
]) assert.ok(editor.includes(text), `missing Process culture UI contract: ${text}`);
assert.match(editor, /mass_concentration/);
assert.match(editor, /molar_concentration/);
assert.match(contract, /culture_rule: string/);
assert.match(contract, /culture\?: Record<string, StoredQuantity>/);
assert.match(contract, /culture\?: Record<string, CultureResult>/);
assert.match(editor, /aria-label="Risultati coltura \(sola lettura\)"/);
assert.match(editor, /aria-label="Questo alimento contiene una coltura"/);
assert.match(editor, /aria-label="Segnalazioni bozza"/);
assert.match(editor, /maximumSignificantDigits: 5/);
assert.match(css, /is-culture-stream/);
assert.match(css, /draft-owner-badge/);
assert.doesNotMatch(editor, /JSON\.stringify\(cultureResult/);

console.log("167 Process culture frontend contract passed");
