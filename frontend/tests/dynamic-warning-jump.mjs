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
  { id: "unit-pbr-b", kind: "unit", tag: "PBR_B" },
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

// Real event_log type="actions" records emitted by dynamic_engine.py (lines 2484, 2591).
const singleTankAction = {
  order: 0, declared_order: 0, repeat_k: 0, time_s: 86400,
  type: "actions", semantics: "conservative_inventory_actions",
  actions: [
    { type: "draw", tank: "PBR_A", loop: "L1", volume_m3: 0.2 },
    { type: "separate", tank: null, loop: null, concentrate_volume_m3: 0.04, concentrate_biomass_kg: 0.1, clarified_to: "none" },
  ],
  balance: { closed: true },
};
assert.deepEqual(logic.dynamicWarningJump(singleTankAction, units), { equipmentId: "unit-pbr-a", timeS: 86400 });
assert.deepEqual(logic.dynamicEventJumps(singleTankAction, units, 0), [{
  key: "event-0-unit-pbr-a",
  label: "draw · PBR_A",
  ariaLabel: "Go to actions (draw) event on PBR_A at 86400 seconds",
  equipmentId: "unit-pbr-a",
  equipmentTag: "PBR_A",
  actionType: "draw",
  timeS: 86400,
}]);

const sameTankMultiAction = {
  order: 1, declared_order: 1, repeat_k: 0, time_s: 172800,
  type: "actions", semantics: "conservative_inventory_actions",
  actions: [
    { type: "draw", tank: "PBR_A", loop: "L1", volume_m3: 0.2 },
    { type: "refill", tank: "PBR_A", loop: "L1", volume_m3: 0.2 },
  ],
  balance: { closed: true },
};
assert.deepEqual(logic.dynamicWarningJump(sameTankMultiAction, units), { equipmentId: "unit-pbr-a", timeS: 172800 });
assert.deepEqual(logic.dynamicEventJumps(sameTankMultiAction, units, 1), [{
  key: "event-1-unit-pbr-a",
  label: "draw, refill · PBR_A",
  ariaLabel: "Go to actions (draw, refill) event on PBR_A at 172800 seconds",
  equipmentId: "unit-pbr-a",
  equipmentTag: "PBR_A",
  actionType: "draw, refill",
  timeS: 172800,
}]);

const multiTankAction = {
  order: 2, declared_order: 2, repeat_k: 0, time_s: 259200,
  type: "actions", semantics: "conservative_inventory_actions",
  actions: [
    { type: "draw", tank: "PBR_A", loop: "L1", volume_m3: 0.2 },
    { type: "refill", tank: "PBR_B", loop: "L2", volume_m3: 0.2 },
  ],
  balance: { closed: true },
};
assert.deepEqual(logic.dynamicWarningJump(multiTankAction, units), { equipmentId: null, timeS: 259200 });
assert.deepEqual(logic.dynamicEventJumps(multiTankAction, units, 2), [
  {
    key: "event-2-unit-pbr-a",
    label: "draw · PBR_A",
    ariaLabel: "Go to actions (draw) event on PBR_A at 259200 seconds",
    equipmentId: "unit-pbr-a",
    equipmentTag: "PBR_A",
    actionType: "draw",
    timeS: 259200,
  },
  {
    key: "event-2-unit-pbr-b",
    label: "refill · PBR_B",
    ariaLabel: "Go to actions (refill) event on PBR_B at 259200 seconds",
    equipmentId: "unit-pbr-b",
    equipmentTag: "PBR_B",
    actionType: "refill",
    timeS: 259200,
  },
]);

const noTankAction = {
  order: 3, declared_order: 3, repeat_k: 0, time_s: 3600,
  type: "actions", semantics: "conservative_inventory_actions",
  actions: [{ type: "separate", tank: null, loop: null, clarified_to: "none" }],
  balance: { closed: true },
};
assert.deepEqual(logic.dynamicWarningJump(noTankAction, units), { equipmentId: null, timeS: 3600 });
assert.deepEqual(logic.dynamicEventJumps(noTankAction, units, 3), [{
  key: "event-3",
  label: "actions",
  ariaLabel: "Go to actions event at 3600 seconds",
  equipmentId: null,
  equipmentTag: null,
  actionType: "actions",
  timeS: 3600,
}]);

// Non-actions event-log entries emitted by dynamic_engine.py (lines 2785, 2866).
const harvestEvent = { order: 4, declared_order: 4, repeat_k: 0, time_s: 1800, type: "harvest", target: "PBR_A" };
assert.deepEqual(logic.dynamicWarningJump(harvestEvent, units), { equipmentId: "unit-pbr-a", timeS: 1800 });
assert.deepEqual(logic.dynamicEventJumps(harvestEvent, units, 4), [{
  key: "event-4",
  label: "harvest · PBR_A",
  ariaLabel: "Go to harvest event on PBR_A at 1800 seconds",
  equipmentId: "unit-pbr-a",
  equipmentTag: "PBR_A",
  actionType: "harvest",
  timeS: 1800,
}]);
const conditionalEvent = { order: 5, declared_order: 5, repeat_k: 0, time_s: 7200, type: "harvest", conditional: true, observed: "PBR_A.X" };
assert.deepEqual(logic.dynamicEventJumps(conditionalEvent, units, 5)[0].ariaLabel, "Go to harvest event on PBR_A.X at 7200 seconds");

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
assert.match(results, /onTimeCursorChange\?\.\(run\.job_id, timeS\);[\s\S]*onWarningJump\?\.\(target, key, run\.job_id\);/);
assert.match(results, /dynamicEventJumps\(entry, objects, index\)/);
assert.match(results, /dynamicWarningJump\(\{ unit: unit\.tag \}, objects\)/);
assert.match(results, /data-o2-supersaturated[\s\S]*<button type="button" className="dyn-warning-jump"/);
const panel = read("src/components/dynamic/DynamicPanel.tsx");
assert.match(panel, /setTab\("plant"\)/);
assert.match(panel, /selectedRunId/);
assert.match(panel, /onEquipmentJumpHandled=\{handleEquipmentJumpHandled\}/);
const plantView = read("src/components/dynamic/PlantView.tsx");
assert.match(plantView, /appliedJumpSerial\.current === equipmentJump\.serial/);
assert.match(plantView, /setChoices\(\(old\) => old\.equipmentId === id \? old : \{ \.\.\.old, equipmentId: id \}\)/);
assert.match(plantView, /onEquipmentJumpHandled\?\.\(equipmentJump\.serial\)/);
const runsPanel = read("src/components/dynamic/RunsPanel.tsx");
assert.match(runsPanel, /selectedRunId\?: string \| null/);
assert.match(runsPanel, /onSelectRun\?: \(runId: string\) => void/);
assert.match(read("src/components/dynamic/TimeBar.tsx"), /sampleAt\(shown\.times, cursorTimeS\)/);
assert.match(read("src/pages/DesignDynamicPanel.tsx"), /sharedTimeCursor=\{sharedTimeCursor\}/);

console.log("Dynamic warning and event jumps: passed");
