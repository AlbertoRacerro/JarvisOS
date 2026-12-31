import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");
const js = ts.transpileModule(read("src/components/dynamic/dynamicLogic.ts"), { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText;
const logic = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);
const units = [
  { id: "unit-pbr-a", kind: "unit", tag: "PBR_A" },
  { id: "stream-feed-a", kind: "stream", tag: "FEED_A" },
];

// Shapes emitted by process_stack.dynamic_engine._flow_hydraulics and
// process_stack.quantity_limits.evaluate_quantity_limit.
const finding = {
  code: "PBR_CIRCULATION_VELOCITY_MISMATCH", severity: "warning", unit: "PBR_A",
  declared_velocity_m_s: 0.1, solved_velocity_m_s: 0.2,
};
assert.deepEqual(logic.dynamicWarningJump(finding, units), { equipmentId: "unit-pbr-a", timeS: null });
const exceeded = {
  scope: "unit", object_id: "unit-pbr-a", object_tag: "PBR_A", quantity: "temperature",
  verdict: "exceeded", ui_tone: "warning", message: "temperature exceeded limit on PBR_A",
  limit: { min: 290, max: 310, inclusive_min: true, inclusive_max: true, unit: "K", canonical_min: 290, canonical_max: 310, canonical_unit: "K", source: null, basis_ref: null, conditions: "" },
  observed_min: 289, observed_max: 312, observed_unit: "K", peak_time_s: 3600, fraction_outside: 0.2, reason: null,
};
assert.deepEqual(logic.dynamicWarningJump(exceeded, units), { equipmentId: "unit-pbr-a", timeS: 3600 });
const timeOnly = { ...exceeded, scope: "stream", object_id: "stream-feed-a", object_tag: "FEED_A" };
assert.deepEqual(logic.dynamicWarningJump(timeOnly, units), { equipmentId: null, timeS: 3600 });
const equipmentOnly = { ...exceeded, verdict: "within", ui_tone: "ok", peak_time_s: null };
assert.deepEqual(logic.dynamicWarningJump(equipmentOnly, units), { equipmentId: "unit-pbr-a", timeS: null });
const noTarget = { ...finding, unit: undefined };
assert.deepEqual(logic.dynamicWarningJump(noTarget, units), { equipmentId: null, timeS: null });

// Event-log entries carry time_s and the unit tag in target.
assert.deepEqual(logic.dynamicWarningJump({ time_s: 1800, type: "harvest", target: "PBR_A" }, units), { equipmentId: "unit-pbr-a", timeS: 1800 });
assert.deepEqual(logic.rangeContainingTime([10, 20], [0, 100], 25), [15, 25]);
assert.deepEqual(logic.rangeContainingTime([10, 20], [0, 100], 5), [5, 15]);
assert.deepEqual(logic.rangeContainingTime([10, 20], [0, 100], 15), [10, 20]);
assert.equal(logic.rangeContainingTime(null, [0, 100], 50), null);
assert.deepEqual(logic.rangeContainingTime(null, [0, 100], 150), [100, 200]);

const limitsPanel = read("src/components/process/QuantityLimitsPanel.tsx");
assert.match(limitsPanel, /<button type="button" className="dyn-warning-jump"/);
assert.match(limitsPanel, /aria-pressed=\{selectedWarningKey === key\}/);
const results = read("src/components/dynamic/RunResultsView.tsx");
assert.match(results, /overview \? rangeContainingTime\(current, bounds, timeS\)/);
assert.match(results, /cursorTimeS=\{sharedTimeCursor\?\.runId === run\.job_id \? sharedTimeCursor\.timeS : null\}/);
assert.match(results, /onClick=\{\(\) => jumpTo\(target, key\)\}/);
assert.match(results, /dynamicWarningJump\(\{ unit: unit\.tag \}, objects\)/);
assert.match(results, /data-o2-supersaturated[\s\S]*<button type="button" className="dyn-warning-jump"/);
assert.match(read("src/components/dynamic/PlantView.tsx"), /setChoices\(\(old\) => old\.equipmentId === id \? old : \{ \.\.\.old, equipmentId: id \}\)/);
assert.match(read("src/components/dynamic/TimeBar.tsx"), /sampleAt\(shown\.times, cursorTimeS\)/);
assert.match(read("src/pages/DesignDynamicPanel.tsx"), /sharedTimeCursor=\{sharedTimeCursor\}/);

console.log("Dynamic warning and event jumps: passed");
