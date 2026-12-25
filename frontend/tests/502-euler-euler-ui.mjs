import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { applyEvents, emptyConsole } from "../src/pages/cfdRunConsole.ts";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
function load(rel, imports = {}) {
  const mod = { exports: {} };
  const code = ts.transpileModule(fs.readFileSync(resolve(root, rel), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  new Function("require", "module", "exports", code)((name) => imports[name] ?? require(name), mod, mod.exports);
  return mod.exports;
}
const mesh = load("src/pages/cfdMeshSetup.ts");
const { schemaForSetup, draftFrom, draftFromRun, editSetting, visibleForSolver, sectionsForSolver, appliesWhenMet, effectiveValues, observableRows, setupPayload, GENERIC_FLOW_SECTIONS } =
  load("src/pages/cfdGenericFlowSetup.ts", { "./cfdMeshSetup": mesh });
const sections = GENERIC_FLOW_SECTIONS.map((section) => section.id);
for (const name of ["phases", "interphase", "two_phase_bc", "transient_numerics"]) assert(sections.includes(name));
const euler = { section: "interphase", dictionary: "constant/phaseProperties", default: "none", kind: "enum",
  applies_when: { solver_mode: "twoPhaseEulerFoam" } };
const old = { section: "inlet", dictionary: "0/U", default: 0.2, kind: "real" };
assert(visibleForSolver("lift_model", euler, "twoPhaseEulerFoam"));
assert(!visibleForSolver("inlet_velocity_m_s", old, "twoPhaseEulerFoam"));
assert(visibleForSolver("inlet_velocity_m_s", old, "simpleFoam"));
const logMb = { section: "limits", dictionary: "run_limits", default: 8, kind: "int", applies_when: { solver_mode: "twoPhaseEulerFoam" } };
assert(visibleForSolver("log_mb", logMb, "twoPhaseEulerFoam"));
assert(!visibleForSolver("log_mb", logMb, "simpleFoam"));
assert(!visibleForSolver("log_mb", logMb, "buoyantBoussinesqSimpleFoam"));
assert(appliesWhenMet(euler, { solver_mode: "twoPhaseEulerFoam" }));
const schema = { settings: { solver_mode: { default: "simpleFoam", kind: "enum" },
  outlet_pressure_pa: { default: 0, kind: "real" } } };
const draft = { settings: { solver_mode: { text: "twoPhaseEulerFoam", source: "user" },
  outlet_pressure_pa: { text: "", source: "default" } } };
assert.equal(effectiveValues(schema, draft).outlet_pressure_pa, 101325);
const switched = { settings: { ...draft.settings, inlet_velocity_m_s: { text: "0.2", source: "user" } }, meshRunId: "mesh" };
assert(!("inlet_velocity_m_s" in setupPayload(switched, { settings: { ...schema.settings,
  inlet_velocity_m_s: old } }).settings.values));
const rows = observableRows({ mean_gas_holdup: .2, dispersion_gas_holdup: .02, superficial_gas_velocity_m_s: .0049,
  max_courant_number: .5, pressure_drop_pa: 42 }, "twoPhaseEulerFoam");
assert(rows.some((row) => row.label.includes("aerated liquid") && row.value === "0.02"));
assert(rows.some((row) => row.label.includes("with headspace") && row.value === "0.2"));
assert(rows.some((row) => row.label.includes("inlet patch area")));
assert(rows.some((row) => row.label.includes("p_rgh")));
assert(rows.some((row) => row.label.includes("Courant")));
const panel = fs.readFileSync(resolve(root, "src/pages/CfdGenericFlowPanel.tsx"), "utf8");
assert(panel.includes("sectionsForSolver") && panel.includes("Undo assistant write"));
const eulerSections = sectionsForSolver({ settings: {
  solver_mode: { section: "solver" }, bubble_diameter_m: { section: "phases" },
  gravity_m_s2: { section: "fluid" }, outlet_pressure_pa: { section: "outlet" },
  inlet_velocity_m_s: { section: "inlet" }, processors: { section: "limits" },
} }, "twoPhaseEulerFoam");
assert.deepEqual(eulerSections.map((section) => section.id), ["solver", "phases", "two_phase_bc", "limits"]);
const progressed = applyEvents(emptyConsole("run"), { run_id: "run", state: "running", live: true, cursor: 1,
  events: [{ seq: 1, kind: "progress", emitted_at: "t", time_s: .005, courant_max: .3, alpha_min: 0, alpha_max: .6 }] });
assert.equal(progressed.progress?.time_s, .005);
assert.equal(progressed.progress?.alpha_max, .6);
assert.match(panel, /item\.state === "finished" && item\.solver_mode !== "twoPhaseEulerFoam" && item\.residual_converged !== undefined/);
// A setup saved under an older default keeps its recorded closure, and choosing today's default is an explicit edit.
const closures = { settings: { drag_model: { section: "interphase", default: "IshiiZuber", kind: "enum" },
  outlet_pressure_pa: { section: "outlet", default: 0, kind: "real" } } };
const stored = { mesh_run_id: "mesh", settings: {
  values: { drag_model: "SchillerNaumann", outlet_pressure_pa: 101325 },
  sources: { drag_model: "default", outlet_pressure_pa: "default" } } };
const kept = schemaForSetup(closures, stored);
assert.equal(kept.settings.drag_model.default, "SchillerNaumann");
assert.equal(kept.settings.drag_model.current_default, "IshiiZuber");
assert.equal(kept.settings.outlet_pressure_pa.default, 0);
assert.equal(schemaForSetup(closures, null), closures);
const storedDraft = draftFrom(kept, stored, []);
assert(!("drag_model" in setupPayload(storedDraft, kept).settings.values));
assert.equal(editSetting(kept, storedDraft, "drag_model", "IshiiZuber").settings.drag_model.source, "user");
const oldRun = { run_id: "r", mesh_run_id: "mesh", settings: stored.settings };
assert.deepEqual(draftFromRun(closures, oldRun, []).settings.drag_model, { text: "SchillerNaumann", source: "user" });
assert.equal(draftFromRun(closures, oldRun, []).settings.outlet_pressure_pa.source, "default");
assert.equal(draftFromRun(kept, oldRun, []).settings.drag_model.source, "default");
assert.match(panel, /<ClosureNote regime=\{regime\} name=\{name\} value=\{enumValue\} \/>/);
assert(panel.includes("saved?.bubble_regime") && panel.includes("Save to check this choice."));
assert(panel.includes("advice.reason") && panel.includes("advice.range"));
console.log("502 Euler-Euler UI checks: ok");
