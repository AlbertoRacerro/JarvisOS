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
// 6b. Mesh-only difference (same geometry, solver, post-process & surfaces, units): shared scale allowed with no-interpolation note
const runDiffMesh = { ...runB, mesh_run_id: "m2" };
const cmpDiffMesh = fluidJourney.compareGenericRuns(runA, mkField(), runDiffMesh, mkField());
assert.equal(cmpDiffMesh.allGeometryMeshMatch, false);
assert.equal(cmpDiffMesh.fieldStatuses.U.compatible, true);
assert.match(cmpDiffMesh.fieldStatuses.U.note, /nessuna differenza puntuale né interpolazione/);

// Different geometry refuses shared scale (retains independent ranges)
const cmpDiffGeom = fluidJourney.compareGenericRuns(runA, mkField(), { ...runB, candidate_digest: "sha256:g2" }, mkField());
assert.equal(cmpDiffGeom.fieldStatuses.U.compatible, false);
assert.match(cmpDiffGeom.fieldStatuses.U.reason, /Geometrie diverse/);
assert.deepEqual(cmpDiffGeom.fieldStatuses.U.rangeA, { min: 0, max: 2, unit: "m/s" });
assert.deepEqual(cmpDiffGeom.fieldStatuses.U.rangeB, { min: 0, max: 2, unit: "m/s" });

// Different post-process digest refuses shared scale
const cmpDiffPp = fluidJourney.compareGenericRuns(runA, mkField(), { ...runB, postprocess_setup_digest: "sha256:pp2" }, mkField());
assert.equal(cmpDiffPp.fieldStatuses.U.compatible, false);
assert.match(cmpDiffPp.fieldStatuses.U.reason, /post-processo 3D diversa/);

// Unknown post-process digest refuses shared scale
const cmpUnknownPp = fluidJourney.compareGenericRuns(runA, mkField(), { ...runB, postprocess_setup_digest: null }, mkField());
assert.equal(cmpUnknownPp.fieldStatuses.U.compatible, false);
assert.match(cmpUnknownPp.fieldStatuses.U.reason, /sconosciuta/);

// Different exported surface coverage refuses shared scale even with equal digest
const fieldExtraSurface = mkField({
  surfaces: [
    ...mkField().surfaces,
    {
      name: "slice_1", kind: "section", provenance: "computed",
      points: [[0, 0, 0], [1, 0, 0], [0, 1, 0]], polygons: [[0, 1, 2]],
      point_count: 3, cell_count: 1, source_files: ["slice_1.vtk"],
      fields: { U: { values: [[1, 0, 0], [2, 0, 0], [0, 0, 0]], magnitude_min: 0, magnitude_max: 2, units: "m/s" } },
    },
  ],
});
const cmpDiffSurfaces = fluidJourney.compareGenericRuns(runA, mkField(), runB, fieldExtraSurface);
assert.equal(cmpDiffSurfaces.fieldStatuses.U.compatible, false);
assert.match(cmpDiffSurfaces.fieldStatuses.U.reason, /Superfici o piani/);

// Different solver mode refuses shared scale for BOTH U and p, and separates scalar observables with values & units
const cmpDiff = fluidJourney.compareGenericRuns(runA, mkField(), runDiff, mkField({ rho_ref_kg_m3: null }));
assert.equal(cmpDiff.allGeometryMeshMatch, false);
assert.equal(cmpDiff.fieldStatuses.U.compatible, false);
assert.match(cmpDiff.fieldStatuses.U.reason, /Modalità solutore diverse/);
assert.equal(cmpDiff.fieldStatuses.p.compatible, false);
assert.match(cmpDiff.fieldStatuses.p.reason, /Modalità solutore diverse/);
assert.equal(cmpDiff.compatibleObservables.length, 0);
const pDropIncompat = cmpDiff.incompatibleObservables.find((r) => r.key === "pressure_drop_pa");
assert.ok(pDropIncompat && pDropIncompat.valueA === "100" && pDropIncompat.valueB === "50" && pDropIncompat.unitA === "Pa" && pDropIncompat.unitB === "Pa");
const tempIncompat = cmpDiff.incompatibleObservables.find((r) => r.key === "inlet_temp_k");
assert.ok(tempIncompat && tempIncompat.valueA === null && tempIncompat.valueB === "300" && tempIncompat.unitB === "K");

// Same solver & geometry & post-process but missing rho_ref on runB -> incompatible units for p, compatible for U
const runDiffRho = { ...runB, settings: { values: {}, sources: {} } };
const cmpDiffRho = fluidJourney.compareGenericRuns(runA, mkField(), runDiffRho, mkField({ rho_ref_kg_m3: null }));
assert.equal(cmpDiffRho.fieldStatuses.U.compatible, true);
assert.equal(cmpDiffRho.fieldStatuses.p.compatible, false);
assert.match(cmpDiffRho.fieldStatuses.p.reason, /Unità incompatibili/);
assert.equal(cmpDiffRho.fieldStatuses.p.rangeA.unit, "Pa");
assert.equal(cmpDiffRho.fieldStatuses.p.rangeB.unit, "m²/s²");

// 6c. shouldShowGenericResults honors explicit compare IDs even when pipe runs exist
assert.equal(fluidJourney.shouldShowGenericResults({ pipeRunCount: 1, genericRuns: [runA, runB], resultsKind: null, compareGenericIds: null }), false);
assert.equal(fluidJourney.shouldShowGenericResults({ pipeRunCount: 1, genericRuns: [runA, runB], resultsKind: null, compareGenericIds: [runB.run_id, runA.run_id] }), true);
assert.equal(fluidJourney.shouldShowGenericResults({ pipeRunCount: 1, genericRuns: [runA, runB], resultsKind: "pipe", compareGenericIds: [runB.run_id, runA.run_id] }), false);
assert.equal(fluidJourney.shouldShowGenericResults({ pipeRunCount: 0, genericRuns: [runA], resultsKind: null, compareGenericIds: null }), true);
assert.equal(fluidJourney.shouldShowGenericResults({ pipeRunCount: 0, genericRuns: [], resultsKind: null, compareGenericIds: ["missing"] }), false);

// 6d. Pending fluid start persistence across reloads + definitive vs lost-response classification
const memMap = new Map();
const memStorage = {
  getItem: (k) => (memMap.has(k) ? memMap.get(k) : null),
  setItem: (k, v) => { memMap.set(k, String(v)); },
  removeItem: (k) => { memMap.delete(k); },
};
const pendingKey = fluidJourney.fluidPendingStorageKey("p1", "v1", "c1");
const pendingPayload = {
  ...steadyPayload,
  request_id: "fl_lost_response_0001",
  expected_revision: 7,
};
const pendingFp = fluidJourney.fluidPayloadFingerprint(pendingPayload);
// Revision changes do not change the backend-matching fingerprint
assert.equal(fluidJourney.fluidPayloadFingerprint({ ...pendingPayload, expected_revision: 99 }), pendingFp);
fluidJourney.writePendingFluidStart(memStorage, pendingKey, {
  requestId: pendingPayload.request_id,
  fingerprint: pendingFp,
  payload: pendingPayload,
  createdAt: "2026-12-30T10:00:00Z",
});
const reloadedPending = fluidJourney.readPendingFluidStart(memStorage, pendingKey);
assert.equal(reloadedPending.requestId, "fl_lost_response_0001");
assert.equal(reloadedPending.fingerprint, pendingFp);
assert.equal(reloadedPending.payload.flow.values.residual_target, 0.00005);
// Corrupt or empty-fingerprint entries are rejected
memStorage.setItem(pendingKey, JSON.stringify({ requestId: "fl_bad_0001", fingerprint: "", payload: pendingPayload }));
assert.equal(fluidJourney.readPendingFluidStart(memStorage, pendingKey), null);
assert.equal(fluidJourney.isDefinitiveStartRefusal({ status: 422 }), true);
assert.equal(fluidJourney.isDefinitiveStartRefusal({ status: 409 }), true);
assert.equal(fluidJourney.isDefinitiveStartRefusal({ status: 502 }), false);
assert.equal(fluidJourney.isDefinitiveStartRefusal(new TypeError("Failed to fetch")), false);

// 6e. Continuation preserves exact requested.flow AND requested.postprocess (never drops postprocess)
const contState = {
  ...baseState,
  active: false,
  continue_possible: true,
  mesh_reusable: true,
  source_run_id: runA.run_id,
  requested: {
    flow: { values: { endTime: 42, residual_target: 0.00002 }, sources: { endTime: "user", residual_target: "chat" } },
    postprocess: {
      values: { surfaces_enabled: true, cutting_planes: [{ name: "mid_x", point_m: [0.1, 0, 0], normal: [1, 0, 0] }] },
      sources: { surfaces_enabled: "user", cutting_planes: "user" },
    },
  },
};
const contBuilt = fluidJourney.buildContinueFluidStartPayload({
  requestId: "fl_continue_0001",
  fluidState: contState,
  savedMesh: null,
  meshDraft,
  faces,
  meshSchema,
  expectedRevision: 3,
  expectedActiveVersionId: "v1",
});
assert.equal(contBuilt.ok, true);
assert.deepEqual(contBuilt.payload.flow, contState.requested.flow);
assert.deepEqual(contBuilt.payload.postprocess, contState.requested.postprocess);
assert.equal(contBuilt.payload.source_run_id, runA.run_id);

const contMissingFlow = fluidJourney.buildContinueFluidStartPayload({
  requestId: "fl_continue_0002",
  fluidState: { ...contState, requested: { flow: null, postprocess: null } },
  savedMesh: null,
  meshDraft,
  faces,
  meshSchema,
  expectedRevision: 3,
  expectedActiveVersionId: "v1",
});
assert.equal(contMissingFlow.ok, false);
assert.match(contMissingFlow.error, /requested\.flow/);

// 6f. Origin snapshot restores flow + mesh + postprocess together and fails visibly on missing backend data
const exactMeshDetail = {
  run_id: "m1",
  kind: "mesh",
  state: "finished",
  live: false,
  setup_digest: "sha256:ms1",
  candidate_digest: "sha256:cand1",
  source: "user",
  setup: {
    mapping: {
      candidate_digest: "sha256:cand1",
      enclosure_id: "box",
      solid_id: null,
      inlet: { name: "in_old", faces: ["box:face:2"] },
      outlet: { name: "out_old", faces: ["box:face:1"] },
      enclosure_wall: { name: "walls_old", faces: ["box:face:3"] },
      solid_wall: null,
    },
    settings: { values: { surfaceLevel: [2, 3] }, sources: { surfaceLevel: "chat" } },
    limits: { values: {}, sources: {} },
    bands: { values: {}, sources: {} },
    location: { point: [0.2, 0, 0], source: "local_model" },
  },
};
const originRun = {
  ...runA,
  candidate_digest: "sha256:cand1",
  settings: { values: { endTime: 77, solver_mode: "simpleFoam" }, sources: { endTime: "user", solver_mode: "user" } },
  postprocess_settings: {
    values: { surfaces_enabled: false, cutting_planes: [{ name: "old_cut", point_m: [0, 0, 0], normal: [0, 0, 1] }] },
    sources: { surfaces_enabled: "user", cutting_planes: "chat" },
  },
};
const snapOk = fluidJourney.buildOriginSettingsSnapshot({
  run: originRun, meshDetail: exactMeshDetail, faces, meshSchema, flowSchema, meshRuns: [],
});
assert.equal(snapOk.blockingErrors.length, 0);
assert.equal(snapOk.flowDraft.settings.endTime.text, "77");
assert.equal(snapOk.meshDraft.names.inlet, "in_old");
assert.equal(snapOk.meshDraft.roles["box:face:2"], "inlet");
assert.equal(snapOk.meshDraft.settings.surfaceLevel.text, "2 3");
assert.equal(snapOk.meshDraft.settings.surfaceLevel.source, "chat");
assert.equal(snapOk.meshDraft.location.text, "0.2 0 0");
assert.equal(snapOk.ppDraft.surfacesEnabled, false);
assert.equal(snapOk.ppDraft.cuttingPlanes[0].name, "old_cut");

const snapMissingMesh = fluidJourney.buildOriginSettingsSnapshot({
  run: originRun, meshDetail: null, meshLoadError: "404 not found", faces, meshSchema, flowSchema, meshRuns: [],
});
assert.ok(snapMissingMesh.blockingErrors.some((e) => /setup\.json/.test(e)));

const snapMissingPp = fluidJourney.buildOriginSettingsSnapshot({
  run: { ...originRun, postprocess_settings: undefined }, meshDetail: exactMeshDetail, faces, meshSchema, flowSchema, meshRuns: [],
});
assert.ok(snapMissingPp.blockingErrors.some((e) => /postprocess_settings/.test(e)));

const snapMismatchGeom = fluidJourney.buildOriginSettingsSnapshot({
  run: originRun,
  meshDetail: {
    ...exactMeshDetail,
    setup: {
      ...exactMeshDetail.setup,
      mapping: { ...exactMeshDetail.setup.mapping, candidate_digest: "sha256:other" },
    },
  },
  faces, meshSchema, flowSchema, meshRuns: [],
});
assert.equal(snapMismatchGeom.mappingDigestMismatch, true);
assert.ok(snapMismatchGeom.warnings.some((w) => /geometria attuale/i.test(w)));
assert.equal(snapMismatchGeom.meshDraft.settings.surfaceLevel.text, "2 3");

// 7. DOM checks via fakeDom: FluidSetup mounts FluidJourneyPanel for freeform parts,
// residual_target switches cleanly between steady and twoPhaseEulerFoam, and DesignPartView renders side-by-side comparison.
const { all, disabled, fakeFetch, installDom, loader, mount, one, props } = await import("./support/fakeDom.mjs");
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

// 8. Regression DOM tests for P1/P2 review findings:
// 8a. Existing pipe results do NOT block automatic generic comparison when compareGenericIds is set.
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
  const pipeRun = { run_id: "pipe-1", component_id: "c1", regime: "laminar", state: "finished", live: false, queued_at: "2026-12-28T09:00:00Z", qualifies_publication: false, authority: "" };
  await ui.render(ui.React.createElement(PartView, {
    projectId: "p1", versionId: "v1", componentId: "c1",
    geometryUrl: null, geometryState: "none", lens: "fluid",
    runs: [pipeRun], genericRuns: [runA, runB], genericRunsLoading: false, genericRefreshKey: "k2",
    runsRead: "ready", motion: null,
    follow: { runId: null, points: [], cursor: 0 },
    past: { follow: { runId: null, points: [], cursor: 0 }, failed: null },
    problem: null, onStop: async () => {}, onLook: () => {},
    compareGenericIds: [runB.run_id, runA.run_id],
  }));
  assert.equal(canvasProps.filter((p) => p.paneId === "run-a" || p.paneId === "run-b").length >= 2, true);
  assert.ok(all(ui.container, "table").find((t) => t.getAttribute("aria-label") === "Confronto osservabili scalari"));
  // User can still switch back to pipe results manually
  const kindSelect = all(ui.container, "select").find((s) => s.getAttribute("id") === "cfd-results-kind");
  assert.ok(kindSelect);
  await ui.type(kindSelect, "pipe");
  assert.equal(all(ui.container, "table").find((t) => t.getAttribute("aria-label") === "Confronto osservabili scalari"), undefined);
  await ui.unmount();
}

// 8b. Incompatible scalar values AND incompatible field ranges render separately (never disappear).
{
  const load = loader({
    "components/space3d/SpaceCanvas": { __esModule: true, default: () => null },
    "components/space3d/FluidDock": { __esModule: true, default: () => null, MotionDock: () => null },
    "components/space3d/LiveRun": { __esModule: true, default: () => null },
  });
  const ui = mount(load);
  const PartView = load("pages/DesignPartView").default;
  const runBThermal = {
    ...runB,
    solver_mode: "buoyantBoussinesqSimpleFoam",
    observables: { pressure_drop_kind: "piezometric", pressure_drop_pa: 50, inlet_temp_k: 300 },
  };
  fakeFetch((_method, path) => {
    if (path.endsWith("/fields-3d")) return mkField();
    return {};
  });
  await ui.render(ui.React.createElement(PartView, {
    projectId: "p1", versionId: "v1", componentId: "c1",
    geometryUrl: null, geometryState: "none", lens: "fluid",
    runs: [], genericRuns: [runA, runBThermal], genericRunsLoading: false, genericRefreshKey: "k3",
    runsRead: "ready", motion: null,
    follow: { runId: null, points: [], cursor: 0 },
    past: { follow: { runId: null, points: [], cursor: 0 }, failed: null },
    problem: null, onStop: async () => {}, onLook: () => {},
  }));
  assert.match(ui.container.textContent, /Campo non confrontabile su scala comune/);
  assert.match(ui.container.textContent, /Valori separati: Prova A/);
  const sepTable = all(ui.container, "table").find((t) => t.getAttribute("aria-label") === "Tabella osservabili separati");
  assert.ok(sepTable, "incompatible observables table should render");
  assert.match(sepTable.textContent, /100 Pa/);
  assert.match(sepTable.textContent, /50 Pa/);
  assert.match(sepTable.textContent, /300 K/);
  await ui.unmount();
}

// 8c. Reload after a lost start response preserves pending identity & payload, and detects already-finished request.
{
  const prevStorage = globalThis.window.sessionStorage;
  const storeMap = new Map();
  const mockStorage = {
    getItem: (k) => (storeMap.has(k) ? storeMap.get(k) : null),
    setItem: (k, v) => { storeMap.set(k, String(v)); },
    removeItem: (k) => { storeMap.delete(k); },
    clear: () => { storeMap.clear(); },
  };
  Object.defineProperty(globalThis.window, "sessionStorage", { value: mockStorage, configurable: true });
  try {
    const sentRequests = [];
    let failFirstPost = true;
    const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
    const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
    const ui1 = mount(load);
    fakeFetch((method, path, body) => {
      if (path.endsWith("/cfd-mesh/faces")) return faces;
      if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
      if (path.endsWith("/cfd-mesh/setup")) return null;
      if (path.endsWith("/cfd-mesh-runs")) return [];
      if (path.endsWith("/generic-cfd-schema")) return flowSchema;
      if (path.endsWith("/generic-cfd-setup")) return null;
      if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
      if (path.endsWith("/generic-cfd-postprocess-setup")) return { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
      if (path.includes("/fluid-starts/latest")) return null;
      if (path.endsWith("/generic-cfd-runs")) return [];
      if (method === "POST" && path.endsWith("/fluid-starts")) {
        sentRequests.push(body);
        if (failFirstPost) {
          failFirstPost = false;
          throw new TypeError("network drop");
        }
        return [202, { ...baseState, request_id: body.request_id, active: false, flow_run_id: "f_retry", flow_state: "finished" }];
      }
      return {};
    });
    const comp = { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" };
    await ui1.render(ui1.React.createElement(FluidJourneyPanel, {
      projectId: "p1", versionId: "v1", component: comp, runs: [], editRun: null,
      onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
    }));
    await ui1.type(one(ui1.container, "input", "Numerics: residual_target"), "0.00003");
    await ui1.type(one(ui1.container, "select", "Fluid role of face box:face:1"), "inlet");
    await ui1.type(one(ui1.container, "select", "Fluid role of face box:face:2"), "outlet");
    await ui1.click(one(ui1.container, "button", "Avvia la prova"));
    assert.equal(sentRequests.length, 1);
    const firstId = sentRequests[0].request_id;
    await ui1.unmount();

    // Remount (simulated reload) before server confirmed: pending banner appears, draft preserved, retry sends SAME request_id & payload!
    const ui2 = mount(load);
    await ui2.render(ui2.React.createElement(FluidJourneyPanel, {
      projectId: "p1", versionId: "v1", component: comp, runs: [], editRun: null,
      onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
    }));
    assert.match(ui2.container.textContent, /Richiesta di avvio non ancora confermata/);
    assert.equal(one(ui2.container, "input", "Numerics: residual_target").value, "0.00003");
    await ui2.click(one(ui2.container, "button", "Riprova invio"));
    assert.equal(sentRequests.length, 2);
    assert.equal(sentRequests[1].request_id, firstId);
    assert.equal(sentRequests[1].flow.values.residual_target, 0.00003);
    await ui2.unmount();

    // Remount when backend already accepted and FINISHED the pending request: reconciles to finished and clears pending!
    const pKey = fluidJourney.fluidPendingStorageKey("p1", "v1", "c1");
    mockStorage.setItem(pKey, JSON.stringify({
      requestId: "fl_finished_before_reload",
      fingerprint: "fp-done",
      payload: { ...sentRequests[0], request_id: "fl_finished_before_reload" },
      createdAt: "2026-12-30T10:00:00Z",
    }));
    const comparedIds = [];
    fakeFetch((_method, path) => {
      if (path.endsWith("/cfd-mesh/faces")) return faces;
      if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
      if (path.endsWith("/cfd-mesh/setup")) return null;
      if (path.endsWith("/cfd-mesh-runs")) return [];
      if (path.endsWith("/generic-cfd-schema")) return flowSchema;
      if (path.endsWith("/generic-cfd-setup")) return null;
      if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
      if (path.endsWith("/generic-cfd-postprocess-setup")) return { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
      if (path.includes("request_id=fl_finished_before_reload")) return { ...baseState, request_id: "fl_finished_before_reload", active: false, flow_run_id: "f_done", flow_state: "finished", source_run_id: "f_src" };
      if (path.endsWith("/fluid-starts/latest")) return null;
      if (path.endsWith("/generic-cfd-runs")) return [];
      return {};
    });
    const ui3 = mount(load);
    await ui3.render(ui3.React.createElement(FluidJourneyPanel, {
      projectId: "p1", versionId: "v1", component: comp, runs: [], editRun: null,
      onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: (ids) => comparedIds.push(ids), onOpenNode: () => {},
    }));
    assert.equal(mockStorage.getItem(pKey), null);
    assert.deepEqual(comparedIds, [["f_done", "f_src"]]);
    assert.match(ui3.container.textContent, /Prova completata/);
    await ui3.unmount();
  } finally {
    Object.defineProperty(globalThis.window, "sessionStorage", { value: prevStorage, configurable: true });
  }
}

// 8d. Continue after interruption submits saved requested.postprocess even when ppDirty is false!
{
  let sentContinue = null;
  const savedPostprocessReq = {
    values: { surfaces_enabled: true, cutting_planes: [{ name: "saved_slice", point_m: [0.05, 0, 0], normal: [1, 0, 0] }] },
    sources: { surfaces_enabled: "user", cutting_planes: "user" },
  };
  const interruptedState = {
    ...baseState,
    request_id: "fl_interrupted_1",
    active: false,
    step: "mesh",
    mesh_state: "finished",
    continue_possible: true,
    mesh_reusable: true,
    requested: {
      flow: { values: { endTime: 33 }, sources: { endTime: "user" } },
      postprocess: savedPostprocessReq,
    },
  };
  const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
  const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
  const ui = mount(load);
  fakeFetch((method, path, body) => {
    if (path.endsWith("/cfd-mesh/faces")) return faces;
    if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
    if (path.endsWith("/cfd-mesh/setup")) return null;
    if (path.endsWith("/cfd-mesh-runs")) return [];
    if (path.endsWith("/generic-cfd-schema")) return flowSchema;
    if (path.endsWith("/generic-cfd-setup")) return null;
    if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
    if (path.endsWith("/generic-cfd-postprocess-setup")) return { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
    if (path.endsWith("/fluid-starts/latest")) return interruptedState;
    if (path.endsWith("/generic-cfd-runs")) return [];
    if (method === "POST" && path.endsWith("/fluid-starts")) {
      sentContinue = body;
      return [202, { ...baseState, request_id: body.request_id, active: false, flow_run_id: "f_cont", flow_state: "finished" }];
    }
    return {};
  });
  await ui.render(ui.React.createElement(FluidJourneyPanel, {
    projectId: "p1", versionId: "v1",
    component: { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" },
    runs: [], editRun: null, onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
  }));
  await ui.click(one(ui.container, "button", "Continua dalla mesh pronta"));
  assert.ok(sentContinue, "continue POST should be sent");
  assert.notEqual(sentContinue.request_id, "fl_interrupted_1");
  assert.deepEqual(sentContinue.flow, interruptedState.requested.flow);
  assert.deepEqual(sentContinue.postprocess, savedPostprocessReq);
  await ui.unmount();
}

// 8e. Edit & Rerun fails visibly and blocks Start when backend mesh setup.json is missing.
{
  const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
  const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
  const ui = mount(load);
  fakeFetch((_method, path) => {
    if (path.endsWith("/cfd-mesh/faces")) return faces;
    if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
    if (path.endsWith("/cfd-mesh/setup")) return null;
    if (path.endsWith("/cfd-mesh-runs")) return [];
    if (path.endsWith("/cfd-mesh-runs/m1")) return { run_id: "m1", kind: "mesh", state: "finished", live: false, setup: null };
    if (path.endsWith("/generic-cfd-schema")) return flowSchema;
    if (path.endsWith("/generic-cfd-setup")) return null;
    if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
    if (path.endsWith("/generic-cfd-postprocess-setup")) return { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
    if (path.endsWith("/fluid-starts/latest")) return null;
    if (path.endsWith("/generic-cfd-runs")) return [];
    return {};
  });
  await ui.render(ui.React.createElement(FluidJourneyPanel, {
    projectId: "p1", versionId: "v1",
    component: { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" },
    runs: [],
    editRun: { ...runA, candidate_digest: "sha256:cand1", postprocess_settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } } },
    onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
  }));
  assert.match(ui.container.textContent, /Dati backend mancanti.*setup\.json/);
  assert.equal(disabled(one(ui.container, "button", "Avvia nuova prova")), true);
  await ui.unmount();
}

// 8f. Edit & Rerun happy path restores flow, mesh AND post-process settings and shows exact settings & sources before editing.
{
  let sentRerun = null;
  const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
  const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
  const ui = mount(load);
  fakeFetch((method, path, body) => {
    if (path.endsWith("/cfd-mesh/faces")) return faces;
    if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
    if (path.endsWith("/cfd-mesh/setup")) return null;
    if (path.endsWith("/cfd-mesh-runs")) return [];
    if (path.endsWith("/cfd-mesh-runs/m1")) return exactMeshDetail;
    if (path.endsWith("/generic-cfd-schema")) return flowSchema;
    if (path.endsWith("/generic-cfd-setup")) return null;
    if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
    if (path.endsWith("/generic-cfd-postprocess-setup")) return { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
    if (path.endsWith("/fluid-starts/latest")) return null;
    if (path.endsWith("/generic-cfd-runs")) return [];
    if (method === "POST" && path.endsWith("/fluid-starts")) {
      sentRerun = body;
      return [202, { ...baseState, request_id: body.request_id, active: false, flow_run_id: "f_rerun", flow_state: "finished" }];
    }
    return {};
  });
  await ui.render(ui.React.createElement(FluidJourneyPanel, {
    projectId: "p1", versionId: "v1",
    component: { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" },
    runs: [],
    editRun: originRun,
    onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
  }));
  assert.match(ui.container.textContent, /Impostazioni esatte \(flusso, mesh e post-processo 3D\) caricate/);
  assert.match(ui.container.textContent, /in_old/);
  assert.match(ui.container.textContent, /old_cut/);
  assert.equal(disabled(one(ui.container, "button", "Avvia nuova prova")), false);
  await ui.click(one(ui.container, "button", "Avvia nuova prova"));
  assert.ok(sentRerun, "rerun POST should be sent");
  assert.equal(sentRerun.mesh_setup.mapping.inlet.name, "in_old");
  assert.deepEqual(sentRerun.mesh_setup.settings.values.surfaceLevel, [2, 3]);
  assert.equal(sentRerun.mesh_setup.settings.sources.surfaceLevel, "chat");
  assert.equal(sentRerun.postprocess.values.surfaces_enabled, false);
  assert.equal(sentRerun.postprocess.values.cutting_planes[0].name, "old_cut");
  await ui.unmount();
}

// 9. Regression: unstable inline callbacks and new runs arrays from parent do NOT re-run loadAll or wipe drafts.
{
  let setupFetchCount = 0;
  let onGenericRunsCalls = 0;
  const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
  const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
  const ui = mount(load);
  fakeFetch((_method, path) => {
    if (path.endsWith("/cfd-mesh/faces")) return faces;
    if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
    if (path.endsWith("/cfd-mesh/setup")) return null;
    if (path.endsWith("/cfd-mesh-runs")) return [];
    if (path.endsWith("/generic-cfd-schema")) return flowSchema;
    if (path.endsWith("/generic-cfd-setup")) { setupFetchCount += 1; return null; }
    if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
    if (path.endsWith("/generic-cfd-postprocess-setup")) return { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
    if (path.endsWith("/fluid-starts/latest")) return null;
    if (path.endsWith("/generic-cfd-runs")) return [runA];
    return {};
  });
  const comp = { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" };
  function Wrapper() {
    const [runsState, setRunsState] = ui.React.useState({ key: "k0", runs: [] });
    return ui.React.createElement(FluidJourneyPanel, {
      projectId: "p1", versionId: "v1", component: comp,
      runs: runsState.runs, editRun: null,
      // Intentionally fresh inline closures every render (mirrors pre-fix DesignProject).
      onEditRunConsumed: () => {},
      onSaved: async () => {},
      onGenericRunsChange: (next) => {
        onGenericRunsCalls += 1;
        setRunsState({ key: `k${onGenericRunsCalls}`, runs: [...next] });
      },
      onCompareGeneric: () => {},
      onOpenNode: () => {},
    });
  }
  await ui.render(ui.React.createElement(Wrapper));
  assert.equal(setupFetchCount, 1, "loadAll must run only once despite fresh inline parent callbacks");
  assert.equal(onGenericRunsCalls, 1);

  await ui.type(one(ui.container, "input", "Numerics: endTime"), "42");
  await ui.type(one(ui.container, "input", "Numerics: residual_target"), "0.00007");
  await ui.type(one(ui.container, "input", "Impostazioni mesh: surfaceLevel"), "2 3");
  assert.equal(setupFetchCount, 1);
  assert.equal(one(ui.container, "input", "Numerics: endTime").value, "42");
  assert.equal(one(ui.container, "input", "Numerics: residual_target").value, "0.00007");
  assert.equal(one(ui.container, "input", "Impostazioni mesh: surfaceLevel").value, "2 3");
  await ui.unmount();
}

// 10. Regression: Edit & Rerun provenance handling (matches backend recorded_defaults solver_mode rule
// and warns visibly when a historical default must be promoted to user).
{
  const schemaWithThermal = {
    ...flowSchema,
    settings: {
      ...flowSchema.settings,
      solver_mode: {
        ...flowSchema.settings.solver_mode,
        choices: ["simpleFoam", "buoyantBoussinesqSimpleFoam", "twoPhaseEulerFoam"],
      },
    },
  };
  // 10a. Saved setup (simpleFoam) has stale default endTime=500; origin run (buoyantBoussinesqSimpleFoam) has current default endTime=1000.
  // Backend recorded_defaults returns {} on solver_mode mismatch, so FluidJourneyPanel must use rawFlowSchema (keep source="default", omit on submit).
  let sentCrossMode = null;
  const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
  const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
  const uiCross = mount(load);
  fakeFetch((method, path, body) => {
    if (path.endsWith("/cfd-mesh/faces")) return faces;
    if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
    if (path.endsWith("/cfd-mesh/setup")) return null;
    if (path.endsWith("/cfd-mesh-runs")) return [];
    if (path.endsWith("/cfd-mesh-runs/m1")) return exactMeshDetail;
    if (path.endsWith("/generic-cfd-schema")) return schemaWithThermal;
    if (path.endsWith("/generic-cfd-setup")) {
      return {
        component_id: "c1", mesh_run_id: "m1", setup_digest: "s1", updated_at: "", source: "user", stale: false, stale_reasons: [],
        settings: { values: { solver_mode: "simpleFoam", endTime: 500 }, sources: { solver_mode: "default", endTime: "default" } },
      };
    }
    if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
    if (path.endsWith("/generic-cfd-postprocess-setup")) return { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
    if (path.endsWith("/fluid-starts/latest")) return null;
    if (path.endsWith("/generic-cfd-runs")) return [];
    if (method === "POST" && path.endsWith("/fluid-starts")) {
      sentCrossMode = body;
      return [202, { ...baseState, request_id: body.request_id, active: false, flow_run_id: "f_cross", flow_state: "finished" }];
    }
    return {};
  });
  const crossModeRun = {
    ...originRun,
    solver_mode: "buoyantBoussinesqSimpleFoam",
    settings: {
      values: { solver_mode: "buoyantBoussinesqSimpleFoam", endTime: 1000 },
      sources: { solver_mode: "user", endTime: "default" },
    },
  };
  await uiCross.render(uiCross.React.createElement(FluidJourneyPanel, {
    projectId: "p1", versionId: "v1",
    component: { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" },
    runs: [], editRun: crossModeRun,
    onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
  }));
  assert.doesNotMatch(uiCross.container.textContent, /Origine convertita da default a user/);
  await uiCross.click(one(uiCross.container, "button", "Avvia nuova prova"));
  assert.ok(sentCrossMode);
  assert.equal("endTime" in sentCrossMode.flow.values, false);
  assert.equal("endTime" in sentCrossMode.flow.sources, false);
  await uiCross.unmount();

  // 10b. Origin run has old default endTime=500 (schema default=1000) under buoyantBoussinesqSimpleFoam -> preserves 500 as user AND warns visibly.
  const uiWarn = mount(load);
  const oldDefaultRun = {
    ...originRun,
    solver_mode: "buoyantBoussinesqSimpleFoam",
    settings: {
      values: { solver_mode: "buoyantBoussinesqSimpleFoam", endTime: 500 },
      sources: { solver_mode: "user", endTime: "default" },
    },
  };
  await uiWarn.render(uiWarn.React.createElement(FluidJourneyPanel, {
    projectId: "p1", versionId: "v1",
    component: { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" },
    runs: [], editRun: oldDefaultRun,
    onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
  }));
  assert.match(uiWarn.container.textContent, /Origine convertita da default a user.*endTime=500/);
  assert.equal(one(uiWarn.container, "input", "Numerics: endTime").value, "500");
  await uiWarn.unmount();

  // 10c. Same solver_mode as savedFlow (both simpleFoam with recorded default endTime=500): keeps source="default" with NO promotion warning.
  const uiSame = mount(load);
  const sameModeRun = {
    ...originRun,
    solver_mode: "simpleFoam",
    settings: {
      values: { solver_mode: "simpleFoam", endTime: 500 },
      sources: { solver_mode: "default", endTime: "default" },
    },
  };
  await uiSame.render(uiSame.React.createElement(FluidJourneyPanel, {
    projectId: "p1", versionId: "v1",
    component: { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" },
    runs: [], editRun: sameModeRun,
    onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
  }));
  assert.doesNotMatch(uiSame.container.textContent, /Origine convertita da default a user/);
  await uiSame.unmount();
}

// 11. Regression: fluidMeshDomain derives from current validated draft (new 2-solid editable,
// single-solid non-applicable, invalid/stale/ambiguous unknown).
{
  const twoSolidFaces = {
    candidate_digest: "sha256:two",
    solids: [
      { part_id: "enclosure", units: "mm", faces: [{ id: "enclosure:face:1", type: "PLANE", area: 10, center: [0, 0, 0] }] },
      { part_id: "body", units: "mm", faces: [{ id: "body:face:1", type: "PLANE", area: 2, center: [0.5, 0, 0] }] },
    ],
  };
  const threeSolidFaces = {
    candidate_digest: "sha256:three",
    solids: [
      { part_id: "p1", units: "mm", faces: [{ id: "p1:face:1", type: "PLANE", area: 10, center: [0, 0, 0] }] },
      { part_id: "p2", units: "mm", faces: [{ id: "p2:face:1", type: "PLANE", area: 2, center: [0.5, 0, 0] }] },
      { part_id: "p3", units: "mm", faces: [{ id: "p3:face:1", type: "PLANE", area: 1, center: [0.8, 0, 0] }] },
    ],
  };
  const singleDraft = cfdMeshSetup.draftFrom(faces, meshSchema, null);
  const twoDraft = cfdMeshSetup.draftFrom(twoSolidFaces, meshSchema, null);

  for (const [label, f, d, s, expected] of [
    ["new 2-solid", twoSolidFaces, twoDraft, null, "body"],
    ["swapped 2-solid", twoSolidFaces, cfdMeshSetup.swapParts(twoDraft, twoSolidFaces), null, "body"],
    ["new 1-solid", faces, singleDraft, null, "no_body"],
    ["stale saved disagrees with 1-solid", faces, singleDraft, { stale: true, mapping: { solid_id: "old_body" } }, "no_body"],
    ["stale saved disagrees with 2-solid", twoSolidFaces, twoDraft, { stale: true, mapping: { solid_id: null } }, "body"],
    ["3 solids", threeSolidFaces, { enclosureId: "p1", solidId: "p2", roles: {} }, null, "unknown"],
    ["0 solids", { candidate_digest: "sha256:zero", solids: [] }, { enclosureId: "p1", solidId: null, roles: {} }, null, "unknown"],
    ["duplicate solid id", { candidate_digest: "sha256:dup", solids: [faces.solids[0], faces.solids[0]] }, { enclosureId: "box", solidId: "box", roles: {} }, null, "unknown"],
    ["2-solid missing solidId", twoSolidFaces, { ...twoDraft, solidId: null }, null, "unknown"],
    ["2-solid solidId equals enclosure", twoSolidFaces, { ...twoDraft, solidId: "enclosure" }, null, "unknown"],
    ["2-solid unknown solidId", twoSolidFaces, { ...twoDraft, solidId: "missing" }, null, "unknown"],
    ["1-solid ghost solidId", faces, { ...singleDraft, solidId: "ghost" }, null, "unknown"],
    ["1-solid solid_wall role", faces, { ...singleDraft, roles: { "box:face:3": "solid_wall" } }, null, "unknown"],
    ["no faces/draft/saved", null, null, null, "unknown"],
    ["fallback saved body", null, null, { stale: false, mapping: { solid_id: "body" } }, "body"],
  ]) {
    assert.equal(fluidJourney.fluidMeshDomain(f, d, s), expected, label);
  }

  const wallFlowSchema = {
    ...flowSchema,
    settings: {
      ...flowSchema.settings,
      enclosure_wall_thermal_mode: { section: "enclosure_wall", dictionary: "0/T", default: "adiabatic", unit: "mode", kind: "enum", domain: "modes", choices: ["adiabatic", "fixedTemperature"] },
      solid_wall_thermal_mode: { section: "solid_wall", dictionary: "0/T", default: "adiabatic", unit: "mode", kind: "enum", domain: "modes", choices: ["adiabatic", "fixedTemperature"] },
      solid_wall_temp_k: { section: "solid_wall", dictionary: "0/T", default: 300, unit: "K", kind: "real", domain: "> 0" },
    },
  };
  const comp = { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" };
  const ppSchemaMock = { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
  const ppSetupMock = { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
  const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
  const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
  const mockWallFetch = (faceSet) => fakeFetch((_method, path) => {
    if (path.endsWith("/cfd-mesh/faces")) return faceSet;
    if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
    if (path.endsWith("/cfd-mesh/setup")) return null;
    if (path.endsWith("/cfd-mesh-runs")) return [];
    if (path.endsWith("/generic-cfd-schema")) return wallFlowSchema;
    if (path.endsWith("/generic-cfd-setup")) return null;
    if (path.endsWith("/generic-cfd-postprocess-schema")) return ppSchemaMock;
    if (path.endsWith("/generic-cfd-postprocess-setup")) return ppSetupMock;
    if (path.endsWith("/fluid-starts/latest")) return null;
    if (path.endsWith("/generic-cfd-runs")) return [];
    return {};
  });
  const baseProps = {
    projectId: "p1", versionId: "v1", component: comp, runs: [], editRun: null,
    onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
  };

  // 11a. New 2-solid part -> solid_wall editable, conflict warning + fix button work
  mockWallFetch(twoSolidFaces);
  const uiTwo = mount(load);
  await uiTwo.render(uiTwo.React.createElement(FluidJourneyPanel, baseProps));
  assert.doesNotMatch(uiTwo.container.textContent, /domain not known until the mesh setup is saved again/);
  const solidMode = one(uiTwo.container, "select", "Solid wall boundary: solid_wall_thermal_mode");
  const solidTemp = one(uiTwo.container, "input", "Solid wall boundary: solid_wall_temp_k");
  assert.equal(disabled(solidMode), false);
  assert.equal(disabled(solidTemp), false);
  await uiTwo.type(solidTemp, "325");
  assert.equal(one(uiTwo.container, "input", "Solid wall boundary: solid_wall_temp_k").value, "325");
  await uiTwo.type(solidMode, "fixedTemperature");
  assert.match(uiTwo.container.textContent, /simpleFoam è isotermo e richiede pareti adiabatiche/);
  await uiTwo.click(one(uiTwo.container, "button", "Imposta pareti adiabatiche"));
  assert.equal(props(one(uiTwo.container, "select", "Solid wall boundary: solid_wall_thermal_mode")).value, "adiabatic");
  assert.doesNotMatch(uiTwo.container.textContent, /simpleFoam è isotermo e richiede pareti adiabatiche/);
  await uiTwo.unmount();

  // 11b. Single-solid new part -> solid_wall non-applicable & disabled
  mockWallFetch(faces);
  const uiOne = mount(load);
  await uiOne.render(uiOne.React.createElement(FluidJourneyPanel, baseProps));
  assert.match(uiOne.container.textContent, /no internal body/);
  assert.equal(disabled(one(uiOne.container, "select", "Solid wall boundary: solid_wall_thermal_mode")), true);
  assert.equal(disabled(one(uiOne.container, "input", "Solid wall boundary: solid_wall_temp_k")), true);
  await uiOne.unmount();

  // 11c. Unknown domain (3 solids) -> solid_wall disabled with unknown reason
  mockWallFetch(threeSolidFaces);
  const uiUnknown = mount(load);
  await uiUnknown.render(uiUnknown.React.createElement(FluidJourneyPanel, baseProps));
  assert.match(uiUnknown.container.textContent, /domain not known until the mesh setup is saved again/);
  assert.equal(disabled(one(uiUnknown.container, "select", "Solid wall boundary: solid_wall_thermal_mode")), true);
  await uiUnknown.unmount();
}

// 12. Regression: explicit resampling target wired from Results state, full IDs,
// no silent fallback, and stale relaunch origin never overrides a changed inspection.
{
  const designProjectSrc = fs.readFileSync(new URL("../src/pages/DesignProject.tsx", import.meta.url), "utf8");
  assert.match(designProjectSrc, /selectedGenericRunId=\{view\.compareIds\?\.\[0\] \?\? null\}/);

  const runOld = { ...runA, run_id: "11111111" + "a".repeat(24), final_time: "30", queued_at: "2026-12-28T10:00:00Z" };
  const runNew = { ...runB, run_id: "22222222" + "b".repeat(24), final_time: "40", queued_at: "2026-12-28T12:00:00Z" };
  const runThird = { ...runB, run_id: "66666666" + "f".repeat(24), final_time: "50", queued_at: "2026-12-28T16:00:00Z" };
  const runTwoPhase = { ...runB, run_id: "33333333" + "c".repeat(24), solver_mode: "twoPhaseEulerFoam", final_time: "2", queued_at: "2026-12-28T13:00:00Z" };
  const runInterrupted = { ...runB, run_id: "44444444" + "d".repeat(24), state: "interrupted", final_time: "10", queued_at: "2026-12-28T14:00:00Z" };
  const runNoFinal = { ...runB, run_id: "55555555" + "e".repeat(24), final_time: null, queued_at: "2026-12-28T15:00:00Z" };
  const allRuns = [runOld, runNew, runTwoPhase, runInterrupted, runNoFinal];

  // Pure helper assertions
  assert.deepEqual(fluidJourney.eligibleResampleRuns(allRuns).map((r) => r.run_id), [runNew.run_id, runOld.run_id]);
  assert.ok(fluidJourney.formatResampleRunLabel(runOld).includes(runOld.run_id));
  assert.equal("readInspectedGenericRunIdFromSearch" in fluidJourney, false);

  const unselected = fluidJourney.resolveResampleTarget({ runs: allRuns });
  assert.equal(unselected.targetRun, null);
  assert.equal(unselected.source, "none");
  assert.equal(fluidJourney.resolveResampleTarget({ runs: [runOld, runTwoPhase] }).targetRun?.run_id, runOld.run_id);
  assert.equal(fluidJourney.resolveResampleTarget({ runs: allRuns, selectedRunId: runOld.run_id }).targetRun?.run_id, runOld.run_id);
  assert.equal(fluidJourney.resolveResampleTarget({ runs: allRuns, sourceRunId: runOld.run_id, selectedRunId: runNew.run_id }).targetRun?.run_id, runOld.run_id);
  assert.equal(fluidJourney.resolveResampleTarget({ runs: allRuns, selectedRunId: runNew.run_id, explicitTargetId: "" }).targetRun, null);
  assert.equal(fluidJourney.resolveResampleTarget({ runs: allRuns, selectedRunId: runNew.run_id, explicitTargetId: runOld.run_id }).targetRun?.run_id, runOld.run_id);
  for (const [id, pat] of [
    [runTwoPhase.run_id, /twoPhaseEulerFoam/],
    [runInterrupted.run_id, /interrupted/],
    [runNoFinal.run_id, /final_time/],
    ["missing-run-id", /non presente/],
  ]) {
    const res = fluidJourney.resolveResampleTarget({ runs: allRuns, selectedRunId: id });
    assert.equal(res.targetRun, null);
    assert.equal(res.inspectedRunId, id);
    assert.match(res.ineligibleReason, pat);
  }

  // DOM tests passing selectedRunId directly (no window.location.search or popstate dependency)
  const repostCalls = [];
  const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
  const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
  const comp = { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" };
  const ppSchemaMock = { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
  const ppSetupMock = { component_id: "c1", settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } }, postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false };
  const installMock = (runsReturned) => fakeFetch((method, path) => {
    if (path.endsWith("/cfd-mesh/faces")) return faces;
    if (path.endsWith("/cfd-mesh/schema")) return meshSchema;
    if (path.endsWith("/cfd-mesh/setup")) return null;
    if (path.endsWith("/cfd-mesh-runs")) return [];
    if (path.endsWith("/cfd-mesh-runs/m1")) return exactMeshDetail;
    if (path.endsWith("/generic-cfd-schema")) return flowSchema;
    if (path.endsWith("/generic-cfd-setup")) return null;
    if (path.endsWith("/generic-cfd-postprocess-schema")) return ppSchemaMock;
    if (path.endsWith("/generic-cfd-postprocess-setup")) return ppSetupMock;
    if (path.endsWith("/fluid-starts/latest")) return null;
    if (method === "POST" && path.endsWith("/postprocess")) {
      repostCalls.push(path);
      return { run_id: path.split("/").at(-2) };
    }
    if (path.endsWith("/generic-cfd-runs")) return runsReturned;
    return {};
  });
  const panelProps = (extra = {}) => ({
    projectId: "p1", versionId: "v1", component: comp, runs: allRuns, editRun: null,
    onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
    ...extra,
  });

  // 12a. Selected older run targets older run with full ID in option, button, status, and notice
  installMock(allRuns);
  const uiOld = mount(load);
  await uiOld.render(uiOld.React.createElement(FluidJourneyPanel, panelProps({ selectedRunId: runOld.run_id })));
  const oldSel = one(uiOld.container, "select", "Prova da ricampionare");
  assert.equal(props(oldSel).value, runOld.run_id);
  assert.ok(oldSel.options.some((opt) => opt.textContent.includes(runOld.run_id)));
  const oldBtn = one(uiOld.container, "button", `Riesegui post-processo 3D su ${runOld.run_id}`);
  assert.equal(disabled(oldBtn), false);
  await uiOld.click(oldBtn);
  assert.deepEqual(repostCalls, [`/workspaces/p1/design-versions/v1/components/c1/generic-cfd-runs/${runOld.run_id}/postprocess`]);
  assert.ok(uiOld.container.textContent.includes(`Post-processo 3D rieseguito sulla prova ${runOld.run_id}.`));
  await uiOld.unmount();

  // 12b. Multiple eligible runs with no selectedRunId -> disabled, no silent default, manual choice works
  repostCalls.length = 0;
  const uiNone = mount(load);
  await uiNone.render(uiNone.React.createElement(FluidJourneyPanel, panelProps({ selectedRunId: null })));
  const noneSel = one(uiNone.container, "select", "Prova da ricampionare");
  assert.equal(props(noneSel).value, "");
  assert.equal(disabled(one(uiNone.container, "button", "Riesegui post-processo 3D")), true);
  assert.match(uiNone.container.textContent, /nessuna selezione automatica/);
  await uiNone.type(noneSel, runOld.run_id);
  await uiNone.click(one(uiNone.container, "button", `Riesegui post-processo 3D su ${runOld.run_id}`));
  assert.equal(repostCalls.length, 1);
  assert.ok(repostCalls[0].endsWith(`/generic-cfd-runs/${runOld.run_id}/postprocess`));
  await uiNone.unmount();

  // 12c. Ineligible selected run shows full ID and reason, disables button, no silent fallback
  repostCalls.length = 0;
  const uiInelig = mount(load);
  await uiInelig.render(uiInelig.React.createElement(FluidJourneyPanel, panelProps({ selectedRunId: runTwoPhase.run_id })));
  assert.equal(props(one(uiInelig.container, "select", "Prova da ricampionare")).value, "");
  assert.equal(disabled(one(uiInelig.container, "button", "Riesegui post-processo 3D")), true);
  assert.ok(uiInelig.container.textContent.includes(`Prova ${runTwoPhase.run_id} non idonea`));
  assert.match(uiInelig.container.textContent, /twoPhaseEulerFoam/);
  assert.match(uiInelig.container.textContent, /Nessuna sostituzione automatica/);
  await uiInelig.unmount();

  // 12d. Edit & Rerun targets origin initially, but a stale origin MUST NOT override a changed inspection
  const oldOrigin = { ...originRun, run_id: runOld.run_id, final_time: "30", queued_at: runOld.queued_at };
  installMock([oldOrigin, runNew, runThird]);
  repostCalls.length = 0;
  const uiOrigin = mount(load);
  await uiOrigin.render(uiOrigin.React.createElement(FluidJourneyPanel, panelProps({
    runs: [oldOrigin, runNew, runThird], selectedRunId: runNew.run_id, editRun: oldOrigin,
  })));
  assert.equal(props(one(uiOrigin.container, "select", "Prova da ricampionare")).value, runOld.run_id);
  // Inspection changes to runThird -> origin must yield to runThird
  await uiOrigin.render(uiOrigin.React.createElement(FluidJourneyPanel, panelProps({
    runs: [oldOrigin, runNew, runThird], selectedRunId: runThird.run_id, editRun: null,
  })));
  assert.equal(props(one(uiOrigin.container, "select", "Prova da ricampionare")).value, runThird.run_id);
  // Switching back to runNew must NOT resurrect the stale origin runOld
  await uiOrigin.render(uiOrigin.React.createElement(FluidJourneyPanel, panelProps({
    runs: [oldOrigin, runNew, runThird], selectedRunId: runNew.run_id, editRun: null,
  })));
  assert.equal(props(one(uiOrigin.container, "select", "Prova da ricampionare")).value, runNew.run_id);
  await uiOrigin.click(one(uiOrigin.container, "button", `Riesegui post-processo 3D su ${runNew.run_id}`));
  assert.equal(repostCalls.length, 1);
  assert.ok(repostCalls[0].endsWith(`/generic-cfd-runs/${runNew.run_id}/postprocess`));
  await uiOrigin.unmount();

  // 12e. Unsaved post-process edits show save-first reminder
  const uiDirty = mount(load);
  await uiDirty.render(uiDirty.React.createElement(FluidJourneyPanel, panelProps({ runs: [runOld], selectedRunId: runOld.run_id })));
  await uiDirty.click(one(uiDirty.container, "button", "Aggiungi piano"));
  assert.match(uiDirty.container.textContent, /Modifiche post-processo non salvate/);
  await uiDirty.unmount();
}

// 13. Regression tests for review repair wave (P1/P2/P3):
{
  // 13a. pressure_drop_kind set-vs-null refuses shared scale for p & p_rgh; field digest wins over run digest
  const pField = (over = {}) => mkField({
    exported_fields: ["U", "p", "p_rgh"],
    surfaces: [{
      name: "wall", kind: "wall", provenance: "computed",
      points: [[0, 0, 0], [1, 0, 0], [0, 1, 0]], polygons: [[0, 1, 2]],
      point_count: 3, cell_count: 1, source_files: ["wall.vtk"],
      fields: {
        U: { values: [[1, 0, 0], [2, 0, 0], [0, 0, 0]], magnitude_min: 0, magnitude_max: 2, units: "m/s" },
        p: { values: [1, 2, 3], min: 1, max: 3, units: "m2/s2" },
        p_rgh: { values: [4, 5, 6], min: 4, max: 6, units: "m2/s2" },
      },
    }],
    ...over,
  });
  const cmpSetVsNull = fluidJourney.compareGenericRuns(
    { ...runA, observables: { pressure_drop_kind: "static", pressure_drop_pa: 100, inlet_pressure_pa: 200, outlet_pressure_pa: 100 } },
    pField(),
    { ...runB, observables: { pressure_drop_kind: null, pressure_drop_pa: 110, inlet_pressure_pa: 210, outlet_pressure_pa: 100 } },
    pField(),
  );
  assert.equal(cmpSetVsNull.fieldStatuses.p.compatible, false);
  assert.match(cmpSetVsNull.fieldStatuses.p.reason, /static vs n\/d/);
  assert.equal(cmpSetVsNull.fieldStatuses.p_rgh.compatible, false);
  assert.match(cmpSetVsNull.fieldStatuses.p_rgh.reason, /static vs n\/d/);
  for (const key of ["pressure_drop_pa", "inlet_pressure_pa", "outlet_pressure_pa"]) {
    assert.equal(cmpSetVsNull.compatibleObservables.some((r) => r.key === key), false, `${key} should be incompatible on pressure basis mismatch`);
    assert.equal(cmpSetVsNull.incompatibleObservables.some((r) => r.key === key), true, `${key} should appear in incompatibleObservables`);
  }

  // Drag operating-basis guards on solid_total_force_mag_n and solid_force_vector_n
  const cmpDragBasis = fluidJourney.compareGenericRuns(
    { ...runA, observables: { solid_drag_basis: "pressure_plus_viscous", solid_drag_force_n: 2, solid_total_force_mag_n: 2.5, solid_force_vector_n: [2, 1, 0] } },
    pField(),
    { ...runB, observables: { solid_drag_basis: "pressure_only", solid_drag_force_n: 1.8, solid_total_force_mag_n: 2.1, solid_force_vector_n: [1.8, 0.9, 0] } },
    pField(),
  );
  for (const key of ["solid_drag_force_n", "solid_total_force_mag_n", "solid_force_vector_n"]) {
    assert.equal(cmpDragBasis.compatibleObservables.some((r) => r.key === key), false, `${key} should be incompatible on drag basis mismatch`);
    assert.equal(cmpDragBasis.incompatibleObservables.some((r) => r.key === key), true, `${key} should appear in incompatibleObservables`);
  }

  // Field payload postprocess_setup_digest takes precedence over run.postprocess_setup_digest
  const cmpFieldDigest = fluidJourney.compareGenericRuns(
    { ...runA, postprocess_setup_digest: "sha256:pp1" },
    pField({ postprocess_setup_digest: "sha256:fieldA" }),
    { ...runB, postprocess_setup_digest: "sha256:pp1" },
    pField({ postprocess_setup_digest: "sha256:fieldB" }),
  );
  assert.equal(cmpFieldDigest.fieldStatuses.U.compatible, false);
  assert.match(cmpFieldDigest.fieldStatuses.U.reason, /fieldA.*fieldB/);

  // 13b. DesignPartView choosePrimary swaps [runA, runB] instead of collapsing to single-run mode
  {
    const comparedPairs = [];
    const load = loader({
      "components/space3d/SpaceCanvas": { __esModule: true, default: () => null },
      "components/space3d/FluidDock": { __esModule: true, default: () => null, MotionDock: () => null },
      "components/space3d/LiveRun": { __esModule: true, default: () => null },
    });
    const ui = mount(load);
    const PartView = load("pages/DesignPartView").default;
    fakeFetch((_method, path) => {
      if (path.endsWith("/fields-3d")) return mkField();
      return {};
    });
    await ui.render(ui.React.createElement(PartView, {
      projectId: "p1", versionId: "v1", componentId: "c1",
      geometryUrl: null, geometryState: "none", lens: "fluid",
      runs: [], genericRuns: [runA, runB], genericRunsLoading: false, genericRefreshKey: "swap1",
      runsRead: "ready", motion: null,
      follow: { runId: null, points: [], cursor: 0 },
      past: { follow: { runId: null, points: [], cursor: 0 }, failed: null },
      problem: null, onStop: async () => {}, onLook: () => {},
      onCompareGenericIds: (ids) => comparedPairs.push(ids),
    }));
    const primarySel = all(ui.container, "select").find((s) => s.getAttribute("id") === "generic-results-run");
    assert.equal(props(primarySel).value, runB.run_id);
    await ui.type(primarySel, runA.run_id);
    assert.deepEqual(comparedPairs.at(-1), [runA.run_id, runB.run_id]);
    assert.equal(props(all(ui.container, "select").find((s) => s.getAttribute("id") === "generic-results-run")).value, runA.run_id);
    assert.equal(props(all(ui.container, "select").find((s) => s.getAttribute("id") === "generic-results-compare")).value, runB.run_id);
    await ui.unmount();
  }

  // 13c. FluidJourneyPanel refreshes savedMesh/savedFlow/savedPp after coordinated start (clears ppDirty),
  // shows Centre column in face table, and wires hostCeilings / typed number input / Reset in mesh limits table.
  {
    const richMeshSchema = {
      ...meshSchema,
      limits: {
        memory_bytes: { default: 1024, minimum: 512, maximum: 8192, unit: "bytes", integer: true },
      },
      host_ceilings: {
        memory_bytes: 4096,
        read_at: "2026-12-30T10:00:00Z",
        memory_source: "test-mem",
        disk_source: "test-disk",
      },
    };
    let savedMeshCalls = 0;
    let savedFlowCalls = 0;
    let savedPpCalls = 0;
    let currentPp = {
      component_id: "c1",
      settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } },
      postprocess_setup_digest: "sha256:pp1", updated_at: null, source: "default", saved: false,
    };
    let currentMesh = null;
    let currentFlow = null;
    let postedStart = false;
    const load = loader({ "pages/CfdMeshPanel": { __esModule: true, default: () => null } });
    const FluidJourneyPanel = load("pages/FluidJourneyPanel").default;
    const ui = mount(load);
    fakeFetch((method, path, body) => {
      if (path.endsWith("/cfd-mesh/faces")) return faces;
      if (path.endsWith("/cfd-mesh/schema")) return richMeshSchema;
      if (path.endsWith("/cfd-mesh/setup")) { savedMeshCalls += 1; return currentMesh; }
      if (path.endsWith("/cfd-mesh-runs")) return [];
      if (path.endsWith("/generic-cfd-schema")) return flowSchema;
      if (path.endsWith("/generic-cfd-setup")) { savedFlowCalls += 1; return currentFlow; }
      if (path.endsWith("/generic-cfd-postprocess-schema")) return { version: "v1", settings: { surfaces_enabled: { default: true }, cutting_planes: { default: [], max_items: 6 } }, fixed_settings: {}, sources: ["default", "user"] };
      if (path.endsWith("/generic-cfd-postprocess-setup")) { savedPpCalls += 1; return currentPp; }
      if (path.includes("/fluid-starts/latest")) return null;
      if (path.endsWith("/generic-cfd-runs")) return [];
      if (method === "POST" && path.endsWith("/fluid-starts")) {
        postedStart = true;
        currentMesh = {
          mapping: body.mesh_setup.mapping,
          settings: body.mesh_setup.settings,
          limits: body.mesh_setup.limits,
          bands: body.mesh_setup.bands,
          location: { point: null, source: "default" },
          candidate_digest: faces.candidate_digest,
          setup_digest: "sha256:ms-new",
          updated_at: "2026-12-30T11:00:00Z",
          source: "user",
          stale: false,
          stale_reason: null,
        };
        currentFlow = {
          component_id: "c1", mesh_run_id: "m1", setup_digest: "sha256:fs-new",
          updated_at: "2026-12-30T11:00:00Z", source: "user", stale: false, stale_reasons: [],
          settings: body.flow,
        };
        if (body.postprocess) {
          currentPp = {
            ...currentPp,
            settings: body.postprocess,
            postprocess_setup_digest: "sha256:pp-new",
            source: "user",
            saved: true,
          };
        }
        return [202, { ...baseState, request_id: body.request_id, active: false, flow_run_id: "f_ok", flow_state: "finished" }];
      }
      return {};
    });
    const comp = { id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Part", revision: 1, models: [], geometry_candidate_id: "cand1" };
    await ui.render(ui.React.createElement(FluidJourneyPanel, {
      projectId: "p1", versionId: "v1", component: comp, runs: [runA], editRun: null,
      onEditRunConsumed: () => {}, onSaved: async () => {}, onGenericRunsChange: () => {}, onCompareGeneric: () => {}, onOpenNode: () => {},
    }));

    // Verify Centre column in face table
    const faceTable = all(ui.container, "table").find((t) => t.getAttribute("aria-label") === "Ruoli facce mesh");
    assert.ok(faceTable);
    assert.match(faceTable.textContent, /Centre/);
    assert.match(faceTable.textContent, /1\.000, 0\.000, 0\.000 mm/);

    // Verify hostCeilings, typed numeric input, and Reset button in mesh limits table
    const limitsTable = all(ui.container, "table").find((t) => t.getAttribute("aria-label") === "Limiti esecuzione mesh");
    assert.ok(limitsTable);
    assert.match(limitsTable.textContent, /Host ceiling/);
    assert.match(limitsTable.textContent, /4096/);
    assert.match(limitsTable.textContent, /512 to 8192/);
    assert.match(ui.container.textContent, /memory from test-mem, disk from test-disk/);
    const memInput = one(ui.container, "input", "Limiti esecuzione mesh: memory_bytes");
    assert.equal(props(memInput).role, "spinbutton");
    assert.equal(props(memInput).inputMode, "numeric");
    assert.equal(props(memInput)["aria-valuemin"], 512);
    assert.equal(props(memInput)["aria-valuemax"], 8192);
    await ui.type(memInput, "2048");
    const resetBtn = all(limitsTable, "button").find((b) => b.textContent.trim() === "Reset");
    assert.ok(resetBtn, "expected Reset button on overridden mesh limit");
    await ui.click(resetBtn);
    assert.equal(one(ui.container, "input", "Limiti esecuzione mesh: memory_bytes").value, "");

    // Dirty post-process -> start -> verify savedMesh/savedFlow/savedPp refreshed and ppDirty cleared
    await ui.click(one(ui.container, "button", "Aggiungi piano"));
    assert.match(ui.container.textContent, /Modifiche post-processo non salvate/);
    const callsBefore = [savedMeshCalls, savedFlowCalls, savedPpCalls];
    await ui.type(one(ui.container, "select", "Fluid role of face box:face:1"), "inlet");
    await ui.type(one(ui.container, "select", "Fluid role of face box:face:2"), "outlet");
    await ui.click(one(ui.container, "button", "Avvia la prova"));
    assert.equal(postedStart, true);
    assert.ok(savedMeshCalls > callsBefore[0], "savedMesh should refresh after start");
    assert.ok(savedFlowCalls > callsBefore[1], "savedFlow should refresh after start");
    assert.ok(savedPpCalls > callsBefore[2], "savedPp should refresh after start");
    assert.doesNotMatch(ui.container.textContent, /Modifiche post-processo non salvate/);
    await ui.unmount();
  }

  // 13d. SpaceCanvas camera sync source check: wheel, damping inertia, and look(direction, true) propagate
  {
    const spaceCanvasSrc = read("src/components/space3d/SpaceCanvas.tsx");
    assert.doesNotMatch(spaceCanvasSrc, /if\s*\(held\)\s*\{[\s\S]*notifyCamera\.current/);
    assert.match(spaceCanvasSrc, /emitCamera\(\)/);
    assert.match(spaceCanvasSrc, /look\(direction,\s*true\)/);
    assert.match(spaceCanvasSrc, /addEventListener\("wheel"/);
  }

  // 13e. CfdGenericFlowPanel renders "(valore suggerito)" once on default residual_target and never when overridden
  {
    const load = loader({});
    const { SettingSectionTable } = load("pages/CfdGenericFlowPanel");
    const ui = mount(load);
    const fields = [["residual_target", flowSchema.settings.residual_target]];
    await ui.render(ui.React.createElement(SettingSectionTable, {
      title: "Numerics",
      fields,
      draft: { residual_target: { text: "", source: "default" } },
      effective: { solver_mode: "simpleFoam" },
      hostCeilings: {},
      onEdit: () => {},
      onReset: () => {},
    }));
    assert.equal((ui.container.textContent.match(/\(valore suggerito\)/g) ?? []).length, 1);
    await ui.render(ui.React.createElement(SettingSectionTable, {
      title: "Numerics",
      fields,
      draft: { residual_target: { text: "0.00005", source: "user" } },
      effective: { solver_mode: "simpleFoam" },
      hostCeilings: {},
      onEdit: () => {},
      onReset: () => {},
    }));
    assert.equal((ui.container.textContent.match(/\(valore suggerito\)/g) ?? []).length, 0);
    await ui.unmount();
  }
}

console.log("518 freeform Fluid journey ok");
