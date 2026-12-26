// Spec 491 Slice 3: Design -> CFD -> Physics interface for generic flow and Boussinesq heat transfer.
import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
function loadTs(relPath, imports = {}) {
  const mod = { exports: {} };
  const code = ts.transpileModule(fs.readFileSync(resolve(root, relPath), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  new Function("require", "module", "exports", code)((name) => imports[name] ?? require(name), mod, mod.exports);
  return mod.exports;
}

const cfdMeshSetup = loadTs("src/pages/cfdMeshSetup.ts");
const {
  appliesWhenMet,
  draftDiffers,
  draftFrom,
  draftFromRun,
  draftProblems,
  editSetting,
  effectiveValues,
  eligibleMeshRuns,
  formatStaleReasons,
  GENERIC_STALE_REASON_TEXT,
  groupedSchemaSections,
  hasChatAttribution,
  isothermalWallConflict,
  observableRows,
  parseSettingValue,
  resetSetting,
  runBlocked,
  setupPayload,
} = loadTs("src/pages/cfdGenericFlowSetup.ts", { "./cfdMeshSetup": cfdMeshSetup });

const schema = {
  version: "bluecad_generic_flow_settings_v1",
  settings: {
    solver_mode: {
      section: "solver", dictionary: "system/controlDict", default: "simpleFoam",
      unit: "solver", kind: "enum", domain: "simpleFoam or buoyantBoussinesqSimpleFoam",
      choices: ["simpleFoam", "buoyantBoussinesqSimpleFoam"],
    },
    simulationType: {
      section: "turbulence", dictionary: "constant/turbulenceProperties", default: "RAS",
      unit: "mode", kind: "enum", domain: "laminar or RAS", choices: ["laminar", "RAS"],
    },
    RASModel: {
      section: "turbulence", dictionary: "constant/turbulenceProperties", default: "kOmegaSST",
      unit: "model", kind: "enum", domain: "kOmegaSST or kEpsilon", choices: ["kOmegaSST", "kEpsilon"],
      applies_when: { simulationType: "RAS" },
    },
    gravity_m_s2: {
      section: "fluid", dictionary: "constant/g", default: [0, 0, -9.81],
      unit: "m/s2", kind: "real3", domain: "3 finite numbers",
      applies_when: { solver_mode: "buoyantBoussinesqSimpleFoam" },
    },
    inlet_velocity_m_s: {
      section: "inlet", dictionary: "0/U", default: 0.2,
      unit: "m/s", kind: "real", domain: "> 0",
      applies_when: { inlet_spec: "mean_velocity" },
    },
    inlet_spec: {
      section: "inlet", dictionary: "0/U", default: "mean_velocity",
      unit: "mode", kind: "enum", domain: "volumetric_flow_rate or mean_velocity",
      choices: ["volumetric_flow_rate", "mean_velocity"],
    },
    enclosure_wall_thermal_mode: {
      section: "enclosure_wall", dictionary: "0/T, 0/alphat", default: "adiabatic",
      unit: "mode", kind: "enum", domain: "adiabatic, fixed_temperature, or fixed_heat_flux",
      choices: ["adiabatic", "fixed_temperature", "fixed_heat_flux"],
      applies_when: { solver_mode: "buoyantBoussinesqSimpleFoam" },
    },
    solid_wall_thermal_mode: {
      section: "solid_wall", dictionary: "0/T, 0/alphat", default: "adiabatic",
      unit: "mode", kind: "enum", domain: "adiabatic, fixed_temperature, or fixed_heat_flux",
      choices: ["adiabatic", "fixed_temperature", "fixed_heat_flux"],
      applies_when: { solver_mode: "buoyantBoussinesqSimpleFoam" },
    },
    solid_wall_heat_flux_w_m2: {
      section: "solid_wall", dictionary: "0/T", default: 0.0,
      unit: "W/m2", kind: "real", domain: "finite number",
      applies_when: { solver_mode: "buoyantBoussinesqSimpleFoam", solid_wall_thermal_mode: "fixed_heat_flux" },
    },
    endTime: {
      section: "numerics", dictionary: "system/controlDict", default: 1000,
      unit: "iterations", kind: "int", domain: ">= 1",
    },
    memory_mb: {
      section: "limits", dictionary: "run_limits", default: 4096,
      unit: "MiB", kind: "int", domain: ">= 256 and <= host ceiling",
    },
  },
  patch_roles: ["inlet", "outlet", "enclosure_wall", "solid_wall"],
  deferred_settings: { pimpleFoam: "Transient solvers require time-step validation in a later slice." },
  sources: ["chat", "default", "local_model", "user"],
  host_ceilings: { memory_mb: 32768, disk_mb: 102400 },
};

const meshRuns = [
  { run_id: "m_stale", kind: "mesh", state: "finished", stale: true, mesh: { status: "meshed", cells: 1000 } },
  { run_id: "m_fail", kind: "mesh", state: "failed", stale: false, mesh: { status: "refused" } },
  { run_id: "m_ok", kind: "mesh", state: "finished", stale: false, mesh: { status: "meshed", cells: 4200 } },
];

assert.deepEqual(eligibleMeshRuns(meshRuns).map((r) => r.run_id), ["m_ok"]);

// Draft defaults to the first eligible mesh run and omits default-sourced values from PUT payload.
const initial = draftFrom(schema, null, meshRuns);
assert.equal(initial.meshRunId, "m_ok");
assert.equal(initial.settings.solver_mode.source, "default");
assert.deepEqual(setupPayload(initial, schema), { mesh_run_id: "m_ok", settings: { values: {}, sources: {} } });
assert.deepEqual(draftProblems({ ...initial, meshRunId: "" }), ["Select a checked Spec 478 mesh run first."]);
assert.deepEqual(draftProblems(initial), []);

// Editing enum and numeric fields sets source="user"; clearing/resetting restores "default".
let edited = editSetting(schema, initial, "solver_mode", "buoyantBoussinesqSimpleFoam");
edited = editSetting(schema, edited, "solid_wall_thermal_mode", "fixed_heat_flux");
edited = editSetting(schema, edited, "solid_wall_heat_flux_w_m2", "20000");
edited = editSetting(schema, edited, "gravity_m_s2", "0, 0, -9.81");
const payload = setupPayload(edited, schema);
assert.deepEqual(payload.settings.values, {
  solver_mode: "buoyantBoussinesqSimpleFoam",
  solid_wall_thermal_mode: "fixed_heat_flux",
  solid_wall_heat_flux_w_m2: 20000,
  gravity_m_s2: [0, 0, -9.81],
});
assert.equal(payload.settings.sources.solid_wall_heat_flux_w_m2, "user");
assert.equal("endTime" in payload.settings.values, false);

assert.equal(parseSettingValue("kEpsilon", "enum"), "kEpsilon");
assert.equal(parseSettingValue("bad", "real3"), "bad");

const effThermal = effectiveValues(schema, edited);
assert.equal(appliesWhenMet(schema.settings.solid_wall_heat_flux_w_m2, effThermal), true);
assert.equal(isothermalWallConflict(schema, edited), false);
const backToSimple = editSetting(schema, edited, "solver_mode", "simpleFoam");
assert.equal(isothermalWallConflict(schema, backToSimple), true);
assert.equal(appliesWhenMet(schema.settings.gravity_m_s2, effectiveValues(schema, backToSimple)), false);

const cleared = resetSetting(editSetting(schema, edited, "solid_wall_heat_flux_w_m2", ""), "solver_mode");
assert.equal(cleared.settings.solid_wall_heat_flux_w_m2.source, "default");
assert.equal(cleared.settings.solver_mode.source, "default");

// Saved setup with backend-filled defaults preserves only explicit non-default sources, including "chat".
const savedSetup = {
  component_id: "c1",
  mesh_run_id: "m_ok",
  settings: {
    values: { solver_mode: "buoyantBoussinesqSimpleFoam", endTime: 500, memory_mb: 4096 },
    sources: { solver_mode: "user", endTime: "chat", memory_mb: "default" },
  },
  setup_digest: "sha256:abc",
  candidate_digest: "sha256:cand",
  mesh_setup_digest: "sha256:mesh",
  updated_at: "2026-12-20T00:00:00Z",
  source: "agent",
  stale: false,
  stale_reasons: [],
};
const reread = draftFrom(schema, savedSetup, meshRuns);
assert.equal(reread.settings.endTime.text, "500");
assert.equal(reread.settings.endTime.source, "chat");
assert.equal(reread.settings.memory_mb.source, "default");
assert.equal(hasChatAttribution(savedSetup), true);
assert.equal(draftDiffers(reread, reread, schema), false);
assert.equal(draftDiffers(editSetting(schema, reread, "endTime", "750"), reread, schema), true);

assert.equal(runBlocked(null, false, false), "Save a generic CFD setup first.");
assert.match(runBlocked({ ...savedSetup, stale: true }, false, false), /stale/);
assert.match(runBlocked(savedSetup, true, false), /^Unsaved changes/);
assert.match(runBlocked(savedSetup, false, true), /already active/);
assert.equal(runBlocked(savedSetup, false, false), null);

// Edit & Rerun loads run settings and falls back to eligible mesh run if run's mesh is stale.
const oldRun = {
  run_id: "r1",
  mesh_run_id: "m_stale",
  solver_mode: "buoyantBoussinesqSimpleFoam",
  settings: {
    values: { solver_mode: "buoyantBoussinesqSimpleFoam", endTime: 300, memory_mb: 4096 },
    sources: { solver_mode: "user", endTime: "user", memory_mb: "default" },
  },
};
const rerunDraft = draftFromRun(schema, oldRun, meshRuns);
assert.equal(rerunDraft.meshRunId, "m_ok");
assert.equal(rerunDraft.settings.endTime.text, "300");
assert.equal(rerunDraft.settings.memory_mb.source, "default");

// Observables rows distinguish isothermal vs thermal.
const isoRows = observableRows({ pressure_drop_label: "Static pressure drop Δp (Pa)", pressure_drop_pa: 12.3, mass_flow_in_kg_s: 0.5 }, "simpleFoam");
assert.equal(isoRows.some((r) => r.key === "inlet_temp_k"), false);
assert.equal(isoRows[0].label, "Static pressure drop Δp (Pa)");
const thermalRows = observableRows({ pressure_drop_label: "Piezometric driving pressure drop Δp_rgh (Pa)", inlet_temp_k: 293.15, solid_heat_rate_w: 157.1 }, "buoyantBoussinesqSimpleFoam");
assert.equal(thermalRows.some((r) => r.key === "solid_heat_rate_w" && r.value === "157.1"), true);

assert.ok(GENERIC_STALE_REASON_TEXT.mesh_setup_changed);
assert.match(formatStaleReasons(["geometry_changed", "mesh_run_stale"]), /attached geometry changed/);
assert.deepEqual(groupedSchemaSections(schema).map((s) => s.id), ["solver", "turbulence", "fluid", "inlet", "enclosure_wall", "solid_wall", "numerics", "limits"]);

// Component and wiring checks.
const api = fs.readFileSync(new URL("../src/api/designProject.ts", import.meta.url), "utf8");
for (const sym of [
  "getComponentGenericCfdSchema",
  "getComponentGenericCfdSetup",
  "setComponentGenericCfdSetup",
  "undoComponentGenericCfdSetup",
  "startComponentGenericCfdRun",
  "listComponentGenericCfdRuns",
  "getComponentGenericCfdRun",
  "getComponentGenericCfdRunEvents",
  "stopComponentGenericCfdRun",
]) {
  assert.ok(api.includes(sym), `missing API helper ${sym}`);
}

const panel = fs.readFileSync(new URL("../src/pages/CfdGenericFlowPanel.tsx", import.meta.url), "utf8");
for (const token of [
  "Checked Spec 478 mesh run",
  "Deferred OpenFOAM settings",
  "Save physics setup",
  "Run simulation",
  "Generic CFD flow and heat runs",
  "Live residuals per field",
  "Generic CFD run log",
  "Generic CFD run evidence",
  "Flow and heat observables",
  "Physical coverage",
  "Undo assistant write",
  "Edit &amp; Rerun",
  "Ferma e tieni l'ultimo stato",
  "non a convergenza",
]) {
  assert.ok(panel.includes(token), `panel missing ${token}`);
}
assert.match(panel, /item\.solver_mode !== "twoPhaseEulerFoam"[\s\S]*Ferma e tieni l'ultimo stato/);

const liveRun = fs.readFileSync(new URL("../src/components/space3d/LiveRun.tsx", import.meta.url), "utf8");
assert.ok(liveRun.includes("Ferma e tieni l'ultimo stato"), "LiveRun missing keep-last-state stop button");

const page = fs.readFileSync(new URL("../src/pages/DesignProject.tsx", import.meta.url), "utf8");
assert.match(page, /selectedNode === "Physics" && active \? <CfdGenericFlowPanel key=/, "CfdGenericFlowPanel mounted on Physics node");
console.log("491 generic CFD UI ok");
