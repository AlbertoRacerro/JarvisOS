import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");
const js = ts.transpileModule(read("src/components/dynamic/dynamicLogic.ts"), { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText;
const L = await import(`data:text/javascript;base64,${Buffer.from(js).toString("base64")}`);

// A difference is better/worse only when the user stated a goal; zero and missing are always neutral.
assert.equal(L.kpiVerdict(0.5, "higher"), "better", "plus with higher is better");
assert.equal(L.kpiVerdict(0.5, "lower"), "worse", "plus with lower is worse");
assert.equal(L.kpiVerdict(0.5, "none"), "neutral", "plus with no goal is neutral");
assert.equal(L.kpiVerdict(-0.5, "higher"), "worse", "minus with higher is worse");
assert.equal(L.kpiVerdict(-0.5, "lower"), "better", "minus with lower is better");
assert.equal(L.kpiVerdict(-0.5, "none"), "neutral", "minus with no goal is neutral");
for (const goal of L.KPI_GOALS) {
  assert.equal(L.kpiVerdict(0, goal), "neutral", `zero is neutral for ${goal}`);
  assert.equal(L.kpiVerdict(null, goal), "neutral", `missing is neutral for ${goal}`);
}
assert.equal(L.kpiVerdict(Number.NaN, "higher"), "neutral");

// Differences keep the explicit sign, unit and signed relative change.
assert.equal(L.fmtKpiDelta(2, 0.4, "kg"), "+2 kg (+40 %)");
assert.equal(L.fmtKpiDelta(-2, -0.4, "kg"), "−2 kg (−40 %)");
assert.equal(L.fmtKpiDelta(0, 0, "kg"), "0 kg (0 %)");
assert.equal(L.fmtKpiDelta(1.5, null, "kg"), "+1.5 kg (relative n/a)");

// Negative baseline: the sign of the delta and the relative change follow value - baseline and |baseline|.
const kpi = (value) => [{ id: "harvest", group: "Harvest", label: "Cumulative harvest", value, unit: "kg" }];
const deltas = L.kpiDeltas("A", [{ jobId: "A", kpis: kpi(-5) }, { jobId: "B", kpis: kpi(-3) }, { jobId: "C", kpis: kpi(-7) }]);
const harvest = deltas.find((item) => item.id === "harvest");
const up = harvest.values.find((value) => value.jobId === "B");
const down = harvest.values.find((value) => value.jobId === "C");
assert.equal(up.delta, 2);
assert.equal(up.relative, 0.4);
assert.equal(down.delta, -2);
assert.equal(down.relative, -0.4);
assert.equal(L.kpiVerdict(up.delta, "higher"), "better");
assert.equal(L.kpiVerdict(up.delta, "lower"), "worse");
assert.equal(L.kpiVerdict(down.delta, "higher"), "worse");
assert.equal(L.kpiVerdict(down.delta, "lower"), "better");
assert.equal(L.fmtKpiDelta(up.delta, up.relative, harvest.unit), "+2 kg (+40 %)");
assert.equal(L.fmtKpiDelta(down.delta, down.relative, harvest.unit), "−2 kg (−40 %)");

// Missing values keep their reason and have no delta.
const missing = L.kpiDeltas("A", [{ jobId: "A", kpis: kpi(1) }, { jobId: "B", kpis: [] }]).find((item) => item.id === "harvest");
assert.equal(missing.values[0].delta, null);
assert.equal(missing.values[0].reason, "This run has no such quantity.");
assert.equal(L.kpiVerdict(missing.values[0].delta, "higher"), "neutral");

// Preferences are per workspace and invalid stored goals are ignored.
assert.notEqual(L.kpiGoalKey("ws1"), L.kpiGoalKey("ws2"));
assert.match(L.kpiGoalKey("ws1"), /ws1/);
assert.deepEqual(L.restoreKpiGoals({ harvest: "higher", events: "lower", vol_prod: "none", bad: "sideways", num: 3 }),
  { harvest: "higher", events: "lower", vol_prod: "none" });
assert.deepEqual(L.restoreKpiGoals(null), {});
assert.deepEqual(L.restoreKpiGoals(["higher"]), {});

// The comparison table wires the control, the verdict text/symbol and the token colours; missing stays plain.
const comparison = read("src/components/dynamic/Comparison.tsx");
for (const name of ["kpiGoalKey", "restoreKpiGoals", "KPI_GOALS", "KPI_GOAL_LABELS", "kpiVerdict", "fmtKpiDelta", "window.localStorage"]) assert.ok(comparison.includes(name), name);
assert.match(comparison, /aria-label=\{`Goal for \$\{item\.label\}`\}/);
assert.match(comparison, /if \(value\.delta === null\) return <td key=\{value\.jobId\}>\{value\.reason \?\? "not available"\}<\/td>;/);
assert.match(comparison, /aria-hidden="true">\{verdict === "better" \? "▲" : "▼"\}<\/span> \{verdict\}/);
const css = read("src/components/dynamic/DynamicPanel.css");
assert.match(css, /\.dyn-kpi-delta--better\s*\{[^}]*var\(--color-status-success-text\)/);
assert.match(css, /\.dyn-kpi-delta--worse\s*\{[^}]*var\(--color-status-danger-text\)/);
console.log("dynamic KPI goal comparison: passed");
