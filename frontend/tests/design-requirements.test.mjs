import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const module = { exports: {} };
new Function("require", "module", "exports", ts.transpileModule(readFileSync(resolve(root, "src/components/design/requirementsLogic.ts"), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText)(() => ({}), module, module.exports);
const { readNumber, judge, barPosition, countLabel, findNumbers, shown, shownBeside, shownLimit } = module.exports;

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
console.log("design requirements: ok");
