import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const panel = await readFile(new URL("../src/components/bluecad/FreecadPanel.tsx", import.meta.url), "utf8");
const client = await readFile(new URL("../src/api/client.ts", import.meta.url), "utf8");

// Typed API client methods for all five Spec 492 spreadsheet endpoints
for (const fnName of [
  "listFreecadSpreadsheets",
  "getFreecadSpreadsheetParams",
  "previewFreecadSpreadsheetParams",
  "applyFreecadSpreadsheetParams",
  "listFreecadSpreadsheetHistory",
]) {
  assert.match(client, new RegExp(`export function ${fnName}\\b`), `missing ${fnName} in client.ts`);
}
assert.match(client, /\/bluecad\/freecad\/documents\/\$\{encodeURIComponent\(document\)\}\/spreadsheets`/);
assert.match(
  client,
  /\/bluecad\/freecad\/documents\/\$\{encodeURIComponent\(document\)\}\/spreadsheets\/\$\{encodeURIComponent\(sheet\)\}\/parameters`/
);
assert.match(client, /\/bluecad\/freecad\/spreadsheets\/preview`/);
assert.match(client, /\/bluecad\/freecad\/spreadsheets\/apply`/);
assert.match(client, /\/bluecad\/freecad\/spreadsheets\/history`/);

// FreecadPanel UI: spreadsheet selector, parameter table, preview diff, apply & recompute, rollback/error, history + source badge
assert.match(panel, /Parametri nominati \(Spreadsheet\)/);
assert.match(panel, /Foglio parametri \(Spreadsheet\)/);
assert.match(panel, /listFreecadSpreadsheets/);
assert.match(panel, /getFreecadSpreadsheetParams/);
assert.match(panel, /previewFreecadSpreadsheetParams/);
assert.match(panel, /applyFreecadSpreadsheetParams/);
assert.match(panel, /listFreecadSpreadsheetHistory/);

for (const col of ["Alias", "Cella", "Espressione", "Valore calcolato", "Nuova espressione"]) {
  assert.match(panel, new RegExp(col));
}
assert.match(panel, /Nuova espressione per \$\{param\.alias\}/);
assert.match(panel, /Anteprima modifiche/);
assert.match(panel, /Anteprima prima\/dopo/);
assert.match(panel, /Applica e ricalcola/);
assert.match(panel, /snapshot_digest/);
assert.match(panel, /expected_expression/);

for (const code of [
  "FREECAD_DOCUMENT_NOT_FOUND",
  "FREECAD_SHEET_NOT_FOUND",
  "FREECAD_ALIAS_NOT_FOUND",
  "FREECAD_INVALID_EXPRESSION",
  "FREECAD_CROSS_DOCUMENT_REFUSED",
  "FREECAD_PROPERTY_UNIT_MISMATCH",
  "FREECAD_CELL_EVAL_ERROR",
  "FREECAD_RECOMPUTE_FAILED",
  "FREECAD_STALE_PREVIEW",
  "FREECAD_ROLLBACK_FAILED",
]) {
  assert.match(panel, new RegExp(code), `missing error mapping for ${code}`);
}

assert.match(panel, /invalid_objects/);
assert.match(panel, /failed_aliases/);
assert.match(panel, /Storico modifiche parametri/);
assert.match(panel, /bluecad-freecad__source-badge--\$\{entry\.source\}/);
assert.match(panel, /list_spreadsheets, get_spreadsheet_params, set_spreadsheet_params/);
assert.doesNotMatch(panel, /execute_code|delete_object/);
assert.doesNotMatch(panel, /applyFreecadSpreadsheetParams[\s\S]*?source:\s*["']/);

console.log("freecad params UI static assertions passed");
