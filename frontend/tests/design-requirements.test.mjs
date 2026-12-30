import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const module = { exports: {} };
new Function("require", "module", "exports", ts.transpileModule(readFileSync(resolve(root, "src/components/design/requirementsLogic.ts"), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText)(() => ({}), module, module.exports);
const { readNumber, judge, barPosition, countLabel, findNumbers, shown, shownBeside, shownLimit, requirementMarks, requirementTag } = module.exports;

for (const [text, value] of [["1,5", 1.5], ["1.5", 1.5], ["1.234,5", 1234.5], ["-3", -3], ["2e-3", 0.002], ["", null], ["12 bar", null], ["1,2,3", null], ["1.050", null], ["0.125", 0.125], ["1.234.567", 1234567], ["1,050.5", null], ["12.3456", 12.3456]])
  assert.equal(readNumber(text), value, text);
for (const [value, operator, limit, margin, verdict] of [[0.8, "<=", 1, 10, "met"], [0.95, "<=", 1, 10, "at_limit"], [1.1, "<=", 1, 0, "violated"], [0.9, "<=", 1, 10, "met"], [3, ">=", 4, 0, "violated"]])
  assert.equal(judge(value, operator, limit, margin), verdict);
assert.equal(barPosition(1, "<=", 1), 75, "the limit sits on the mark");
assert.ok(barPosition(2, ">=", 4) > 75 && barPosition(8, ">=", 4) < 75, "past the mark is past the limit, both ways");
assert.equal(barPosition(1, "<=", 0), null);
assert.equal(barPosition(-12, "<=", -10), null, "no bar for a negative limit");
assert.equal(shownBeside(10.004, "Pa", 10), "10,004 Pa");
assert.equal(shownBeside(12.34567, "Pa", 20), "12,35 Pa");
assert.equal(shownLimit(12345.5, "W"), "12.345,5 W");
const row = (verdict) => ({ verdict });
assert.equal(countLabel([]), null);
assert.deepEqual(countLabel([row("met"), row("violated"), row("at_limit")]), { text: "1 violato", tone: "violated" });
assert.deepEqual(countLabel([row("met"), row("no_result")]), { text: "1 da calcolare", tone: "no_result" });
const numbers = [{ source: "process", where: "P-1", label: "Potenza" }, { source: "costs", where: "Costi", label: "Costo annuo totale" }];
assert.equal(findNumbers(numbers, "p-1 pot").length, 1);
assert.equal(shown(20.5, "degC"), "20,5 °C");

// The state of a unit or stream on the flowsheet: four cases, the worst one wins, no requirement means no mark.
const req = (key, verdict, extra = {}) => ({ key, verdict, label: "Perdita di carico", operator: "<=", limit: 20, unit: "kPa", margin_percent: 10, value: verdict === "no_result" ? null : 15, room_percent: 25, ...extra });
const marks = requirementMarks([req("process/unit/P-1/pressure drop", "met"), req("process/unit/P-2/pressure drop", "at_limit"), req("process/unit/P-3/pressure drop", "violated"),
  req("process/unit/P-4/pressure drop", "no_result"), req("process/unit/P-5/pressure drop", "unit_mismatch"), req("process/stream/S-1/pressure", "met"),
  req("process/stream/S-1/temperature", "violated"), req("process/kpi/water_input", "violated"), req("flow/Tubo/pressure_drop", "violated")]);
assert.deepEqual(["P-1", "P-2", "P-3", "P-4", "P-5"].map((tag) => marks.get(tag).state), ["met", "at_limit", "violated", "pending", "pending"]);
assert.equal(marks.get("S-1").state, "violated", "the worst requirement of a node decides its mark");
assert.equal(marks.size, 6, "plant-wide, flow and a node without requirements get no mark");
assert.equal(marks.get("P-9"), undefined);
assert.match(marks.get("P-2").label, /Perdita di carico: 15 kPa, al massimo 20 kPa, margine 10 %, spazio 25 %\. Poco margine/);
assert.match(marks.get("P-4").label, /Non ancora valutato/);
assert.equal(requirementTag("process/stream/S/1/temperature"), "S/1");
assert.equal(requirementTag("costs/capex"), null);
const editor = readFileSync(resolve(root, "src/stages/ProcessDraftEditor.tsx"), "utf8");
assert.match(editor, /renderRequirementMark\(item, point\.x - width \/ 2/, "units carry the mark");
assert.match(editor, /renderRequirementMark\(item, point\.x \+ STREAM_R/, "streams carry the mark");
assert.match(editor, /if \(!mark\) return null;/, "no requirement, no mark");
assert.match(editor, /<title>\{mark\.label\}<\/title>/, "the mark says what it is");
console.log("design requirements: ok");
