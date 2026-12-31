// Spec 507: Design -> CFD -> Physics UI checks for IATE bubble size settings and observables.
import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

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
const {
  draftAfterSave,
  draftDiffers,
  draftFrom,
  editSetting,
  isIateObservables,
  observableRows,
  sectionsForSolver,
  setupPayload,
  visibleForSolver,
} = load("src/pages/cfdGenericFlowSetup.ts", { "./cfdMeshSetup": mesh });

const schema = {
  settings: {
    solver_mode: {
      section: "solver",
      dictionary: "system/controlDict",
      default: "simpleFoam",
      kind: "enum",
      choices: ["simpleFoam", "buoyantBoussinesqSimpleFoam", "twoPhaseEulerFoam"],
    },
    diameter_model: {
      section: "phases",
      dictionary: "constant/phaseProperties",
      default: "constant",
      kind: "enum",
      choices: ["constant", "isothermal", "IATE"],
      applies_when: { solver_mode: "twoPhaseEulerFoam" },
    },
    bubble_diameter_m: {
      section: "phases",
      dictionary: "constant/phaseProperties",
      default: 0.004,
      kind: "real",
      applies_when: { solver_mode: "twoPhaseEulerFoam" },
    },
    iate_cwe: {
      section: "phases",
      dictionary: "constant/phaseProperties",
      default: 0.002,
      kind: "real",
      applies_when: { solver_mode: "twoPhaseEulerFoam", diameter_model: "IATE" },
    },
    iate_source_wake_entrainment: {
      section: "phases",
      dictionary: "constant/phaseProperties",
      default: "yes",
      kind: "enum",
      choices: ["yes", "no"],
      applies_when: { solver_mode: "twoPhaseEulerFoam", diameter_model: "IATE" },
    },
  },
};

assert.equal(visibleForSolver("iate_cwe", schema.settings.iate_cwe, "twoPhaseEulerFoam", "constant"), false);
assert.equal(visibleForSolver("iate_cwe", schema.settings.iate_cwe, "twoPhaseEulerFoam", "isothermal"), false);
assert.equal(visibleForSolver("iate_cwe", schema.settings.iate_cwe, "simpleFoam", "IATE"), false);
assert.equal(visibleForSolver("iate_cwe", schema.settings.iate_cwe, "twoPhaseEulerFoam", "IATE"), true);

const constantSections = sectionsForSolver(schema, "twoPhaseEulerFoam", "constant");
const constantPhaseFields = constantSections.find((s) => s.id === "phases")?.fields.map(([k]) => k) ?? [];
assert.equal(constantPhaseFields.includes("iate_cwe"), false);
assert.equal(constantPhaseFields.includes("iate_source_wake_entrainment"), false);

const iateSections = sectionsForSolver(schema, "twoPhaseEulerFoam", "IATE");
const iatePhaseFields = iateSections.find((s) => s.id === "phases")?.fields.map(([k]) => k) ?? [];
assert.equal(iatePhaseFields.includes("iate_cwe"), true);
assert.equal(iatePhaseFields.includes("iate_source_wake_entrainment"), true);

// Draft preserves unsaved iate_* edits when toggling away from IATE, while setupPayload omits them.
let draft = draftFrom(schema, null, [{ run_id: "m1", kind: "mesh", state: "finished", stale: false, mesh: { status: "meshed" } }]);
draft = editSetting(schema, draft, "solver_mode", "twoPhaseEulerFoam");
draft = editSetting(schema, draft, "diameter_model", "IATE");
draft = editSetting(schema, draft, "iate_cwe", "0.005");
assert.equal(setupPayload(draft, schema).settings.values.iate_cwe, 0.005);

draft = editSetting(schema, draft, "iate_source_wake_entrainment", "no");
const toggledOff = editSetting(schema, draft, "diameter_model", "constant");
assert.equal("iate_cwe" in setupPayload(toggledOff, schema).settings.values, false);
assert.equal(toggledOff.settings.iate_cwe.text, "0.005");

const toggledBack = editSetting(schema, toggledOff, "diameter_model", "IATE");
assert.equal(setupPayload(toggledBack, schema).settings.values.iate_cwe, 0.005);

// Save replaces visible fields with the server response but keeps hidden drafts in memory.
const saved = setupPayload(toggledOff, schema);
const baseline = draftFrom(schema, saved, []);
const afterSave = draftAfterSave(schema, saved, [], toggledOff);
assert.equal(draftDiffers(afterSave, baseline, schema), false);
assert.deepEqual(setupPayload(afterSave, schema), saved);
assert.equal("iate_source_wake_entrainment" in saved.settings.sources, false);
const restored = editSetting(schema, afterSave, "diameter_model", "IATE");
assert.equal(draftDiffers(restored, baseline, schema), true);
const active = setupPayload(restored, schema);
assert.equal(active.settings.values.iate_cwe, 0.005);
assert.equal(active.settings.values.iate_source_wake_entrainment, "no");
active.settings.values.iate_cwe = 0.006;
assert.deepEqual(draftAfterSave(schema, active, [], restored), draftFrom(schema, active, []));

// Observable rows for IATE diameter fields.
const obs = {
  mean_gas_holdup: 0.1,
  sauter_mean_diameter_m: 0.0042,
  bubble_diameter_min_m: 0.0038,
  bubble_diameter_max_m: 0.0049,
  inlet_sauter_diameter_m: 0.004,
  inlet_kappai_m_inv: 1500,
  comparison_slab_d32_m: 0.0041,
  comparison_slab_status: "available",
  comparison_slab_cell_count: 16,
  free_surface_height_m: 1.8,
  free_surface_status: "detected",
  slice_thickness_d_m: 0.02,
  bubble_diameter_cell_count: 240,
  sparger_excluded_gas_share: 0.05,
  sparger_excluded_d32_m: 0.004,
  sparger_exclusion_rel_bias: 0.0025,
  iate_sources_encoding: "active_sources",
  bubble_diameter_basis: "Bubbly-region mask",
};
assert.equal(isIateObservables(obs), true);
const rows = observableRows(obs, "twoPhaseEulerFoam");
for (const key of [
  "sauter_mean_diameter_m",
  "bubble_diameter_min_m",
  "bubble_diameter_max_m",
  "inlet_sauter_diameter_m",
  "inlet_kappai_m_inv",
  "comparison_slab_d32_m",
  "comparison_slab_cell_count",
  "free_surface_height_m",
  "slice_thickness_d_m",
  "bubble_diameter_cell_count",
  "sparger_excluded_gas_share",
  "sparger_excluded_d32_m",
  "sparger_exclusion_rel_bias",
]) {
  assert.ok(rows.some((r) => r.key === key), `missing observable row ${key}`);
}
const noFsRows = observableRows(
  {
    ...obs,
    free_surface_height_m: null,
    free_surface_status: "not detected",
    comparison_slab_d32_m: null,
    comparison_slab_status: "not available: no free surface detected",
    sparger_excluded_gas_share: null,
    sparger_excluded_d32_m: null,
    sparger_exclusion_rel_bias: null,
  },
  "twoPhaseEulerFoam",
);
assert.equal(noFsRows.find((r) => r.key === "free_surface_height_m")?.value, "not detected");
assert.equal(noFsRows.find((r) => r.key === "comparison_slab_d32_m")?.value, "not available: no free surface detected");

// Panel static checks for required notes and labels.
const panel = fs.readFileSync(resolve(root, "src/pages/CfdGenericFlowPanel.tsx"), "utf8");
assert.ok(panel.includes("setDraft(draftAfterSave(schema, result, meshRuns, draft))"));
assert.ok(panel.includes("effective.diameter_model"));
assert.ok(panel.includes("Inert in laminar mode"));
assert.ok(panel.includes("kEpsilonSato"));
assert.equal(panel.includes("div(phi.air,kappai.air) Gauss vanLeer"), false);
assert.ok(panel.includes("{field.description}"));
const scheme = {
  section: "transient_numerics", dictionary: "system/fvSchemes", default: "upwind", kind: "enum",
  choices: ["upwind", "vanLeer"], applies_when: { solver_mode: "twoPhaseEulerFoam", diameter_model: "IATE" },
};
const schemeSchema = { settings: { ...schema.settings, iate_convection_scheme: scheme } };
let schemeDraft = draftFrom(schemeSchema, undefined, []);
schemeDraft = editSetting(schemeSchema, schemeDraft, "solver_mode", "twoPhaseEulerFoam");
schemeDraft = editSetting(schemeSchema, schemeDraft, "diameter_model", "IATE");
schemeDraft = editSetting(schemeSchema, schemeDraft, "iate_convection_scheme", "vanLeer");
assert.equal(setupPayload(schemeDraft, schemeSchema).settings.values.iate_convection_scheme, "vanLeer");
assert.equal(setupPayload(schemeDraft, schemeSchema).settings.sources.iate_convection_scheme, "user");
schemeDraft = editSetting(schemeSchema, schemeDraft, "diameter_model", "constant");
assert.equal("iate_convection_scheme" in setupPayload(schemeDraft, schemeSchema).settings.values, false);
assert.ok(panel.includes("smoothSolver / symGaussSeidel"));
assert.ok(panel.includes("IATE tracks one mean bubble diameter per cell; this is NOT a bubble size distribution."));
assert.ok(panel.includes("Bubble diameter histogram"));
assert.ok(panel.includes("IATE dilatation-term floor"));

console.log("507 IATE bubble size UI checks: ok");

// Results expose the backend coverage validity detail, including the benchmark verdict.
assert.match(panel, /<GenericCfdCoverageBlock coverage=\{run\.coverage\} \/>/);
assert.match(panel, /coverage\.entries\.map/);
assert.match(panel, /\{entry\.detail\}/);
