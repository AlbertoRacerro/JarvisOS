// Spec 518 slice 2: Freeform Fluid journey, residual_target policy, transient ETA,
// idempotent start identity, stop limits, deep links, and side-by-side generic 3D comparison.
import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
const read = (rel) => fs.readFileSync(resolve(root, rel), "utf8");

function loadTs(relPath, imports = {}) {
  const mod = { exports: {} };
  const code = ts.transpileModule(read(relPath), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  new Function("require", "module", "exports", code)((name) => imports[name] ?? require(name), mod, mod.exports);
  return mod.exports;
}

const cfdField3d = loadTs("src/pages/cfdField3d.ts");
const cfdMeshSetup = loadTs("src/pages/cfdMeshSetup.ts");
const cfdGenericFlowSetup = loadTs("src/pages/cfdGenericFlowSetup.ts", { "./cfdMeshSetup": cfdMeshSetup });
const space3dLogic = loadTs("src/components/space3d/space3dLogic.ts", { "../../pages/cfdField3d": cfdField3d });
const fluidJourney = loadTs("src/pages/fluidJourney.ts", {
  "./cfdField3d": cfdField3d,
  "./cfdGenericFlowSetup": cfdGenericFlowSetup,
  "./cfdMeshSetup": cfdMeshSetup,
  "../components/space3d/space3dLogic": space3dLogic,
});
const designView = loadTs("src/pages/designView.ts", {
  "../components/design/DesignComponentTree": { DESIGN_NODES: ["Parameters", "Geometry", "Materials", "Physics", "Mesh", "Results", "Reduced model"] },
});

// 1. Deep links and aliases
const resView = designView.readDesignView("?stage=cfd&component=c1&node=studies&compare=r2,r1");
assert.equal(resView.node, "Results");
assert.deepEqual(resView.compareIds, ["r2", "r1"]);
assert.equal(designView.designViewHref(resView, ""), "/design/project?stage=cfd&component=c1&node=results&compare=r2%2Cr1");

const physView = designView.readDesignView("?stage=cfd&component=c1&node=physics&run=r1&compare=r2,r1");
assert.equal(physView.runId, "r1");
assert.equal(physView.compareIds, undefined);

const meshView = designView.readDesignView("?stage=cfd&component=c1&node=mesh&run=r1&compare=r2,r1");
assert.equal(meshView.runId, undefined);
assert.equal(meshView.compareIds, undefined);

// 2. Request identity idempotency
const id1 = fluidJourney.generateFluidRequestId();
assert.match(id1, /^[A-Za-z0-9_-]{8,64}$/);
const firstReq = fluidJourney.resolveFluidRequestId(null, "fp-a", () => "req-one-1234");
assert.deepEqual(firstReq, { requestId: "req-one-1234", fingerprint: "fp-a" });
assert.deepEqual(fluidJourney.resolveFluidRequestId(firstReq, "fp-a", () => "req-two-5678"), firstReq);
assert.deepEqual(fluidJourney.resolveFluidRequestId(firstReq, "fp-b", () => "req-two-5678"), {
  requestId: "req-two-5678",
  fingerprint: "fp-b",
});

// 3. residual_target display, omission for twoPhaseEulerFoam, and round-trip preservation
const flowSchema = {
  version: "bluecad_generic_flow_settings_v1",
  settings: {
    solver_mode: {
      section: "solver", dictionary: "system/controlDict", default: "simpleFoam",
      unit: "solver", kind: "enum", domain: "modes",
      choices: ["simpleFoam", "buoyantBoussinesqSimpleFoam", "twoPhaseEulerFoam"],
    },
    endTime: { section: "numerics", dictionary: "system/controlDict", default: 1000, unit: "iterations", kind: "int", domain: ">= 1" },
    residual_target: { section: "numerics", dictionary: "system/fvSolution", default: 1e-4, unit: "dimensionless", kind: "real", domain: "1e-10 to 1e-1" },
    end_time_s: { section: "transient_numerics", dictionary: "system/controlDict", default: 10, unit: "s", kind: "real", domain: "> 0", applies_when: { solver_mode: "twoPhaseEulerFoam" } },
  },
  patch_roles: ["inlet", "outlet", "enclosure_wall"],
  deferred_settings: { pimpleFoam: "Deferred transient solver." },
  sources: ["default", "user", "chat", "local_model"],
  host_ceilings: {},
};
const meshSchema = {
  settings: { surfaceLevel: { dictionary: "snappyHexMeshDict", default: [1, 2], unit: "level", kind: "int2", domain: "levels" } },
  limits: {},
  bands: {},
  locationInMesh: { unit: "m", domain: "inside" },
  sources: ["default", "user"],
  host_ceilings: {},
};
const faces = {
  candidate_digest: "sha256:cand1",
  solids: [{ part_id: "box", units: "mm", faces: [
    { id: "box:face:1", type: "PLANE", area: 1, center: [0, 0, 0] },
    { id: "box:face:2", type: "PLANE", area: 1, center: [1, 0, 0] },
    { id: "box:face:3", type: "PLANE", area: 4, center: [0.5, 0, 0] },
  ] }],
};
const meshDraft = {
  ...cfdMeshSetup.draftFrom(faces, meshSchema, null),
  roles: { "box:face:1": "inlet", "box:face:2": "outlet", "box:face:3": "enclosure_wall" },
};

assert.equal(fluidJourney.isResidualTargetApplicable("simpleFoam"), true);
assert.equal(fluidJourney.isResidualTargetApplicable("buoyantBoussinesqSimpleFoam"), true);
assert.equal(fluidJourney.isResidualTargetApplicable("twoPhaseEulerFoam"), false);
assert.match(fluidJourney.RESIDUAL_TARGET_INAPPLICABLE_REASON, /twoPhaseEulerFoam/);

assert.deepEqual(fluidJourney.residualTargetDisplay(flowSchema.settings.residual_target, { text: "", source: "default" }), {
  value: "0.0001",
  source: "default",
  isSuggested: true,
});
assert.deepEqual(fluidJourney.residualTargetDisplay(flowSchema.settings.residual_target, { text: "0.00001", source: "chat" }), {
  value: "0.00001",
  source: "chat",
  isSuggested: false,
});

// Edit residual_target in steady -> switch to twoPhaseEulerFoam (omits key & source) -> switch back (restores edit & source)
let fd = cfdGenericFlowSetup.draftFrom(flowSchema, null, []);
const defaultStartPayload = fluidJourney.buildFluidStartPayload({
  requestId: "req-default-1", meshDraft, faces, meshSchema, flowDraft: fd, flowSchema,
  expectedRevision: 1, expectedActiveVersionId: "v1",
});
assert.equal("residual_target" in defaultStartPayload.flow.values, false);
assert.equal("residual_target" in defaultStartPayload.flow.sources, false);

fd = cfdGenericFlowSetup.editSetting(flowSchema, fd, "residual_target", "0.00005");
fd = { ...fd, settings: { ...fd.settings, residual_target: { text: "0.00005", source: "local_model" } } };
const steadyPayload = fluidJourney.buildFluidStartPayload({
  requestId: "req-steady-1", meshDraft, faces, meshSchema, flowDraft: fd, flowSchema,
  sourceRunId: "origin-run", expectedRevision: 2, expectedActiveVersionId: "v1",
});
assert.equal(steadyPayload.flow.values.residual_target, 0.00005);
assert.equal(steadyPayload.flow.sources.residual_target, "local_model");
assert.equal(steadyPayload.source_run_id, "origin-run");
assert.equal("postprocess" in steadyPayload, false);

const twoPhaseDraft = cfdGenericFlowSetup.editSetting(flowSchema, fd, "solver_mode", "twoPhaseEulerFoam");
const twoPhasePayload = fluidJourney.buildFluidStartPayload({
  requestId: "req-tp-1", meshDraft, faces, meshSchema, flowDraft: twoPhaseDraft, flowSchema,
  expectedRevision: 2, expectedActiveVersionId: "v1",
});
assert.equal("residual_target" in twoPhasePayload.flow.values, false);
assert.equal("residual_target" in twoPhasePayload.flow.sources, false);

const backSteadyDraft = cfdGenericFlowSetup.editSetting(flowSchema, twoPhaseDraft, "solver_mode", "simpleFoam");
assert.deepEqual(backSteadyDraft.settings.residual_target, { text: "0.00005", source: "local_model" });
const backSteadyPayload = fluidJourney.buildFluidStartPayload({
  requestId: "req-steady-2", meshDraft, faces, meshSchema, flowDraft: backSteadyDraft, flowSchema,
  expectedRevision: 2, expectedActiveVersionId: "v1",
});
assert.equal(backSteadyPayload.flow.values.residual_target, 0.00005);
assert.equal(backSteadyPayload.flow.sources.residual_target, "local_model");

// 4. Transient ETA
assert.equal(fluidJourney.transientTimeLeft([{ atMs: 1000, timeS: 0.1 }], 1.0), null);
assert.equal(fluidJourney.transientTimeLeft([{ atMs: 1000, timeS: 0.2 }, { atMs: 3000, timeS: 0.2 }], 1.0), null);
const eta = fluidJourney.transientTimeLeft(
  [{ atMs: 0, timeS: 0 }, { atMs: 5000, timeS: 0.25 }, { atMs: 10000, timeS: 0.5 }],
  1.0,
);
assert.ok(eta && Math.abs(eta.seconds - 10) < 1e-9);
assert.ok(Math.abs(eta.rateSPerS - 0.05) < 1e-9);

// 5. Stop capabilities & truthful stage labels
const baseState = {
  request_id: "req-1", source_run_id: null, active: true, step: "mesh",
  mesh_run_id: "m1", mesh_state: "running", flow_run_id: null, flow_state: null,
  failed_step: null, code: null, reason: null, holder_pids: [],
  stop_requested: false, continue_possible: false, mesh_reusable: false,
  requested: { flow: null, postprocess: null }, owned_elsewhere: null,
};
assert.deepEqual(fluidJourney.fluidStopCapabilities(baseState, { state: "running" }, null).canKeepLast, false);
assert.equal(fluidJourney.fluidStopCapabilities(baseState, { state: "running" }, null).canHardStop, true);

const flowActive = { ...baseState, step: "flow", mesh_state: "finished", flow_run_id: "f1", flow_state: "running" };
assert.equal(fluidJourney.fluidStopCapabilities(flowActive, null, { state: "running", solver_mode: "simpleFoam" }).canKeepLast, true);
assert.equal(fluidJourney.fluidStopCapabilities(flowActive, null, { state: "running", solver_mode: "twoPhaseEulerFoam" }).canKeepLast, false);
assert.equal(fluidJourney.fluidStopCapabilities(flowActive, null, { state: "queued", solver_mode: "simpleFoam" }).canKeepLast, false);
assert.equal(fluidJourney.fluidStopCapabilities({ ...flowActive, owned_elsewhere: "other" }, null, { state: "running", solver_mode: "simpleFoam" }).canHardStop, false);

assert.match(fluidJourney.fluidStageLabel({ ...flowActive, holder_pids: [1234] }), /1234/);
assert.match(fluidJourney.fluidStageLabel({ ...baseState, active: false, continue_possible: true, mesh_reusable: true }), /Mesh pronta/);
assert.match(fluidJourney.fluidStageLabel({ ...baseState, active: false, failed_step: "flow_setup", reason: "bad endTime" }), /Salvataggio impostazioni flusso/);

// 6. Generic two-run selection & comparison without interpolation
const mkField = (over = {}) => ({
  status: "available",
  coordinate_frame: "cad_z_up_m",
  rho_ref_kg_m3: 998,
  exported_fields: ["U", "p"],
  surfaces: [{
    name: "wall", kind: "wall", provenance: "computed",
    points: [[0, 0, 0], [1, 0, 0], [0, 1, 0]], polygons: [[0, 1, 2]],
    point_count: 3, cell_count: 1, source_files: ["wall.vtk"],
    fields: {
      U: { values: [[1, 0, 0], [2, 0, 0], [0, 0, 0]], magnitude_min: 0, magnitude_max: 2, units: "m/s" },
      p: { values: [1, 2, 3], min: 1, max: 3, units: "m2/s2" },
    },
  }],
  ...over,
});
const runA = {
  run_id: "a".repeat(32), state: "finished", solver_mode: "simpleFoam",
  candidate_digest: "sha256:g1", mesh_run_id: "m1", mesh_setup_digest: "sha256:ms1",
  postprocess_setup_digest: "sha256:pp1", queued_at: "2026-12-28T10:00:00Z",
  settings: { values: { rho_ref: 998 }, sources: { rho_ref: "user" } },
  observables: { pressure_drop_kind: "static", pressure_drop_pa: 100, solid_drag_basis: "pressure_plus_viscous", solid_drag_force_n: 2 },
  coverage: { scope: { domain: { internal_body: true, cells: 1000 } } },
};
const runB = {
  ...runA,
  run_id: "b".repeat(32), queued_at: "2026-12-28T11:00:00Z",
  started_from_run_id: runA.run_id,
  observables: { pressure_drop_kind: "static", pressure_drop_pa: 120, solid_drag_basis: "pressure_plus_viscous", solid_drag_force_n: 2.5 },
};
assert.deepEqual(fluidJourney.defaultGenericComparePair([runA, runB]), [runB.run_id, runA.run_id]);
assert.deepEqual(fluidJourney.defaultGenericComparePair([runA, runB], [runA.run_id]), [runA.run_id]);

const cmpSame = fluidJourney.compareGenericRuns(runA, mkField(), runB, mkField());
assert.equal(cmpSame.allGeometryMeshMatch, true);
assert.equal(cmpSame.fieldStatuses.U.compatible, true);
assert.deepEqual({ min: cmpSame.fieldStatuses.U.min, max: cmpSame.fieldStatuses.U.max }, { min: 0, max: 2 });
assert.equal(cmpSame.fieldStatuses.p.compatible, true);
assert.equal(cmpSame.fieldStatuses.p.unit, "Pa");
assert.equal(cmpSame.compatibleObservables.some((r) => r.key === "pressure_drop_pa" && r.valueA === "100" && r.valueB === "120"), true);

// Incompatible unit (rho_ref missing on runB -> Pa vs m²/s²), different mesh, different pressure basis
const runDiff = {
  ...runB,
  mesh_run_id: "m2",
  settings: { values: {}, sources: {} },
  observables: { pressure_drop_kind: "piezometric", pressure_drop_pa: 50, inlet_temp_k: 300 },
  solver_mode: "buoyantBoussinesqSimpleFoam",
};
const cmpDiff = fluidJourney.compareGenericRuns(runA, mkField(), runDiff, mkField({ rho_ref_kg_m3: null }));
assert.equal(cmpDiff.allGeometryMeshMatch, false);
assert.equal(cmpDiff.fieldStatuses.p.compatible, false);
assert.match(cmpDiff.fieldStatuses.p.reason, /incompatibili/i);
assert.match(cmpDiff.fieldStatuses.U.note, /nessuna differenza puntuale né interpolazione/);
assert.equal(cmpDiff.incompatibleObservables.some((r) => r.key === "pressure_drop_pa" && /Base pressione diversa/.test(r.reason)), true);
assert.equal(cmpDiff.incompatibleObservables.some((r) => r.key === "inlet_temp_k"), true);

// 7. DOM checks via fakeDom: FluidSetup mounts FluidJourneyPanel for freeform parts,
// residual_target switches cleanly between steady and twoPhaseEulerFoam, and DesignPartView renders side-by-side comparison.
const { all, fakeFetch, installDom, loader, mount, one } = await import("./support/fakeDom.mjs");
installDom();

{
  let submittedPayload = null;
  const load = loader({
    "pages/CfdMeshPanel": { __esModule: true, default: () => null },
  });
  const ui = mount(load);
  const FluidSetup = load("pages/FluidSetup").default;
  fakeFetch((method, path, body) => {
    if (path.endsWith("/cfd-study-contract-schema")) return { type: "object", properties: {} };
    if (path.endsWith("/fluid-domain-status")) return { domain: null, reason: "freeform" };
    if (path.endsWith("/cfd-toolchain")) return { binary_verified: true, tools: [] };
    if (path.endsWith("/cfd-mesh/faces")) return faces;
    if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
    if (path.endsWith("/cfd-mesh/setup")) return null;
    if (path.endsWith("/cfd-mesh-runs")) return [];
    if (path.endsWith("/generic-cfd-schema")) return flowSchema;
    if (path.endsWith("/generic-cfd-setup")) return null;
    if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
    if (path.endsWith("/generic-cfd-postprocess-setup")) return { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
    if (path.endsWith("/fluid-starts/latest")) return null;
    if (path.endsWith("/generic-cfd-runs")) return [];
    if (method === "POST" && path.endsWith("/fluid-starts")) {
      submittedPayload = body;
      return [202, { ...baseState, request_id: body.request_id, active: false, flow_run_id: null }];
    }
    return {};
  });
  await ui.render(ui.React.createElement(FluidSetup, {
    projectId: "p1", versionId: "v1",
    component: { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" },
    runs: [], shown: undefined, compared: undefined,
    onChoose: () => {}, onSaved: async () => {}, onStarted: async () => {}, onOpenNode: () => {},
  }));
  // Replaces the old two-step redirect with the coordinated single-start journey
  assert.match(ui.container.textContent, /Prova di flusso \(forma libera\)/);
  assert.match(ui.container.textContent, /valore suggerito/);
  const tolInput = one(ui.container, "input", "Numerics: residual_target");
  assert.equal(tolInput.value, "0.0001");
  await ui.type(tolInput, "0.00002");
  assert.equal(one(ui.container, "input", "Numerics: residual_target").value, "0.00002");

  // Switch to twoPhaseEulerFoam -> field disappears, inapplicable explanation appears
  const solverSelect = one(ui.container, "select", "Solver: solver_mode");
  await ui.type(solverSelect, "twoPhaseEulerFoam");
  assert.match(ui.container.textContent, /Non applicabile a twoPhaseEulerFoam/);
  assert.equal(all(ui.container, "input").some((el) => el.getAttribute("aria-label") === "Numerics: residual_target"), false);

  // Map inlet and outlet faces through visible controls so mesh prerequisites pass
  await ui.type(one(ui.container, "select", "Fluid role of face box:face:1"), "inlet");
  await ui.type(one(ui.container, "select", "Fluid role of face box:face:2"), "outlet");

  // Start in twoPhaseEulerFoam -> submitted payload omits residual_target key and source
  await ui.click(one(ui.container, "button", "Avvia la prova"));
  assert.ok(submittedPayload, "fluid-starts POST should have been sent");
  assert.equal("residual_target" in submittedPayload.flow.values, false);
  assert.equal("residual_target" in submittedPayload.flow.sources, false);

  // Switch back to steady in same open form -> prior edit and source restored
  await ui.type(one(ui.container, "select", "Solver: solver_mode"), "simpleFoam");
  assert.equal(one(ui.container, "input", "Numerics: residual_target").value, "0.00002");
  await ui.unmount();
}

{
  const canvasProps = [];
  const load = loader({
    "components/space3d/SpaceCanvas": {
      __esModule: true,
      default: (p) => { canvasProps.push(p); return null; },
    },
    "components/space3d/FluidDock": { __esModule: true, default: () => null, MotionDock: () => null },
    "components/space3d/LiveRun": { __esModule: true, default: () => null },
  });
  const ui = mount(load);
  const PartView = load("pages/DesignPartView").default;
  fakeFetch((_method, path) => {
    if (path.endsWith("/fields-3d")) return mkField();
    return {};
  });
  const editedRuns = [];
  await ui.render(ui.React.createElement(PartView, {
    projectId: "p1", versionId: "v1", componentId: "c1",
    geometryUrl: null, geometryState: "none", lens: "fluid",
    runs: [], genericRuns: [runA, runB], genericRunsLoading: false, genericRefreshKey: "k1",
    runsRead: "ready", motion: null,
    follow: { runId: null, points: [], cursor: 0 },
    past: { follow: { runId: null, points: [], cursor: 0 }, failed: null },
    problem: null, onStop: async () => {}, onLook: () => {},
    onEditGenericRun: (r) => editedRuns.push(r.run_id),
  }));
  assert.equal(canvasProps.filter((p) => p.paneId === "run-a" || p.paneId === "run-b").length >= 2, true);
  assert.match(ui.container.textContent, /Scala comune/);
  const obsTable = all(ui.container, "table").find((t) => t.getAttribute("aria-label") === "Confronto osservabili scalari");
  assert.ok(obsTable, "observable comparison table should render");
  assert.match(obsTable.textContent, /Pressure drop Δp.*120.*100.*Pa/);
  assert.match(ui.container.textContent, /Avviata da aaaaaaaa/);
  const editButtons = all(ui.container, "button").filter((b) => b.textContent.includes("Modifica e rilancia"));
  assert.equal(editButtons.length, 2);
  await ui.click(editButtons[1]);
  assert.deepEqual(editedRuns, [runA.run_id]);
  await ui.unmount();
}

console.log("518 freeform Fluid journey ok");
