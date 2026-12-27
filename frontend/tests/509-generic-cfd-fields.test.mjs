// Spec 509: Generic CFD 3D field display, CAD Z-up <-> glTF Y-up transforms, rho_ref conversion, and UI wiring.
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

const cfdField3d = loadTs("src/pages/cfdField3d.ts");
const {
  cadToGltf,
  gltfToCad,
  validGenericField3d,
  convertGenericFieldValue,
  genericFieldUnit,
  genericFieldRhoAttribution,
} = cfdField3d;

const space3dLogic = loadTs("src/components/space3d/space3dLogic.ts", {
  "../../pages/cfdField3d": cfdField3d,
});
const {
  genericAvailableFields,
  genericFieldRange,
  genericSurfaceMeshes,
  genericProbeValue,
  genericProbeCoordinates,
  buildGenericUvArray,
  buildColormapRampData,
  formatGenericProbeNumber,
  flowColor,
  genericFieldBoundsGltf,
} = space3dLogic;

const cfdMeshSetup = loadTs("src/pages/cfdMeshSetup.ts");
const {
  postprocessDraftFrom,
  postprocessDraftProblems,
  postprocessPayload,
  postprocessDraftDiffers,
  hasPostprocessChatAttribution,
} = loadTs("src/pages/cfdGenericFlowSetup.ts", { "./cfdMeshSetup": cfdMeshSetup });

// 1. CAD Z-up <-> glTF Y-up exact round-trip
assert.deepEqual(cadToGltf([1.5, 2.0, 3.25]), [1.5, 3.25, -2.0]);
assert.deepEqual(gltfToCad([1.5, 3.25, -2.0]), [1.5, 2.0, 3.25]);
for (const pt of [
  [0, 0, 0],
  [-0.125, 0.4, 1.8],
  [0.05, -0.75, 0],
]) {
  assert.deepEqual(gltfToCad(cadToGltf(pt)), pt);
}

// 2. Single shared rho_ref conversion helper
assert.deepEqual(convertGenericFieldValue("p", 2.5, 998.0), {
  value: 2.5 * 998.0,
  unit: "Pa",
  rhoAttribution: "convertito con ρ_ref = 998 kg/m³",
});
assert.deepEqual(convertGenericFieldValue("p_rgh", 1.0, 1000), {
  value: 1000,
  unit: "Pa",
  rhoAttribution: "convertito con ρ_ref = 1000 kg/m³",
});
assert.deepEqual(convertGenericFieldValue("wallShearStress", 0.02, 998), {
  value: 0.02 * 998,
  unit: "Pa",
  rhoAttribution: "convertito con ρ_ref = 998 kg/m³",
});
assert.deepEqual(convertGenericFieldValue("p", 2.5, null), {
  value: 2.5,
  unit: "m²/s²",
  rhoAttribution: null,
});
assert.equal(genericFieldUnit("U", 998), "m/s");
assert.equal(genericFieldUnit("T", 998), "K");
assert.equal(genericFieldUnit("yPlus", 998), "dimensionless");
assert.equal(genericFieldRhoAttribution("U", 998), null);

// 3. Generic 3D field payload validator (arbitrary non-pipe geometry, no quarter-symmetry)
const genericPayload = {
  status: "available",
  run_id: "run-509",
  solver_mode: "buoyantBoussinesqSimpleFoam",
  time: "250",
  coordinate_frame: "cad_z_up_m",
  rho_ref_kg_m3: 998.0,
  exported_fields: ["p_rgh", "U", "T", "wallShearStress", "yPlus"],
  point_count: 6,
  cell_count: 2,
  surfaces: [
    {
      name: "enclosure_wall",
      kind: "wall",
      provenance: "computed",
      points: [
        [0, 0, 0],
        [0.2, 0, 0],
        [0.2, 0.1, 0.3],
      ],
      polygons: [[0, 1, 2]],
      point_count: 3,
      cell_count: 1,
      source_files: ["enclosure_wall.vtk"],
      fields: {
        p_rgh: { values: [1, 2, 3], min: 1, max: 3, units: "m2/s2" },
        U: {
          values: [
            [1, 0, 0],
            [0, 2, 0],
            [0, 0, 3],
          ],
          magnitude_min: 1,
          magnitude_max: 3,
          units: "m/s",
        },
        "|U|": { values: [1, 2, 3], min: 1, max: 3, units: "m/s" },
        T: { values: [293, 294, 295], min: 293, max: 295, units: "K" },
        wallShearStress: {
          values: [
            [0.01, 0, 0],
            [0.02, 0, 0],
            [0.03, 0, 0],
          ],
          magnitude_min: 0.01,
          magnitude_max: 0.03,
          units: "m2/s2",
        },
        yPlus: { values: [1.1, 2.2, 3.3], min: 1.1, max: 3.3, units: "dimensionless" },
      },
    },
    {
      name: "plane_mid_z",
      kind: "section",
      provenance: "computed",
      points: [
        [0, 0, 0.15],
        [0.2, 0, 0.15],
        [0.2, 0.1, 0.15],
      ],
      polygons: [[0, 1, 2]],
      point_count: 3,
      cell_count: 1,
      source_files: ["plane_mid_z.vtk"],
      fields: {
        p_rgh: { values: [0.5, 1.5, 2.5], min: 0.5, max: 2.5, units: "m2/s2" },
        U: {
          values: [
            [0.5, 0, 0],
            [0, 0.5, 0],
            [0, 0, 0.5],
          ],
          magnitude_min: 0.5,
          magnitude_max: 0.5,
          units: "m/s",
        },
        T: { values: [293.5, 294, 294.5], min: 293.5, max: 294.5, units: "K" },
      },
    },
  ],
};

assert.equal(validGenericField3d(genericPayload), true);
assert.equal(validGenericField3d({ ...genericPayload, coordinate_frame: "unknown" }), false);
assert.equal(validGenericField3d({ status: "too_large", reason: "too many cells" }), false);
assert.equal(validGenericField3d({ status: "unavailable", reason: "unfinished" }), false);

// 4. Surface mesh construction, wall-only gating, flat Float32Array colors, and glTF bounds
assert.deepEqual(genericAvailableFields(genericPayload), ["U", "p_rgh", "T", "wallShearStress", "yPlus"]);

const pRange = genericFieldRange(genericPayload, "p_rgh", 998);
assert.deepEqual(pRange, { min: 0.5 * 998, max: 3 * 998 });

// wallShearStress must only include wall surfaces, never cutting planes
const wssMeshes = genericSurfaceMeshes(genericPayload, "wallShearStress", 998);
assert.equal(wssMeshes.length, 1);
assert.equal(wssMeshes[0].name, "enclosure_wall");
assert.ok(wssMeshes[0].positions instanceof Float32Array);
assert.ok(wssMeshes[0].values instanceof Float64Array);
assert.equal(wssMeshes[0].positions.length, 9);
// Point [0.2, 0.1, 0.3] in CAD Z-up -> [0.2, 0.3, -0.1] in glTF Y-up
assert.ok(Math.abs(wssMeshes[0].positions[6] - 0.2) < 1e-6);
assert.ok(Math.abs(wssMeshes[0].positions[7] - 0.3) < 1e-6);
assert.ok(Math.abs(wssMeshes[0].positions[8] - -0.1) < 1e-6);

// Opposing vectors retain their vertex magnitudes in both the colour input and probe.
const opposing = structuredClone(genericPayload);
opposing.surfaces[0].fields.U.values = [[1, 0, 0], [-1, 0, 0], [0, 2, 0]];
opposing.surfaces[0].fields.wallShearStress.values = [[1, 0, 0], [-1, 0, 0], [0, 2, 0]];
opposing.surfaces[0].fields["|U|"].values = [1, 1, 2];
const weights = [0.5, 0.5, 0];
const indices = [0, 1, 2];
for (const name of ["U", "wallShearStress"]) {
  const patch = genericSurfaceMeshes(opposing, name, 998)[0];
  const factor = name === "U" ? 1 : 998;
  assert.equal(genericProbeValue(patch, indices, weights), factor);
  assert.equal(genericProbeValue(patch, indices, [0.25, 0.25, 0.5]), 1.5 * factor);
  assert.deepEqual(Array.from(patch.values), [factor, factor, 2 * factor]);
}
const scalarPatch = genericSurfaceMeshes(opposing, "p_rgh", 998)[0];
assert.equal(genericProbeValue(scalarPatch, indices, weights), 1.5 * 998);


// Probe values and CAD coordinates retain the input precision beyond three digits.
const precise = structuredClone(genericPayload);
precise.surfaces[0].points[0] = [0.123456789123, -0.234567891234, 0.345678912345];
precise.surfaces[0].fields.p_rgh.values[0] = 1.234567891234;
const precisePatch = genericSurfaceMeshes(precise, "p_rgh", 1)[0];
assert.equal(genericProbeValue(precisePatch, indices, [1, 0, 0]), 1.234567891234);
assert.deepEqual(genericProbeCoordinates(precisePatch, indices, [1, 0, 0]), precise.surfaces[0].points[0]);

// Concave L-shaped polygon: its notch must remain unpainted in both orientations.
for (const tilt of [false, true]) for (const reverse of [false, true]) {
  const xy = [[0, 0], [3, 0], [3, 1], [1, 1], [1, 3], [0, 3]];
  const points = xy.map(([x, y]) => tilt ? [x, y, x + 2 * y] : [x, y, 0]);
  const polygon = xy.map((_, i) => i);
  if (reverse) polygon.reverse();
  const surface = structuredClone(genericPayload.surfaces[0]);
  surface.points = points;
  surface.polygons = [polygon];
  surface.fields.U.values = xy.map(([x, y]) => [x, y, x - y]);
  surface.fields["|U|"].values = surface.fields.U.values.map((v) => Math.hypot(...v));
  const patch = genericSurfaceMeshes({ ...genericPayload, surfaces: [surface] }, "U", null)[0];
  assert.equal(patch.positions.length, 36);
  let area = 0;
  for (let i = 0; i < patch.values.length; i += 3) {
    const vertices = [0, 1, 2].map (j => gltfToCad(Array.from(patch.positions.slice((i + j) * 3, (i + j + 1) * 3))));
    const [a, b, c] = vertices;
    area += Math.abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])) / 2;
    const cx = (a[0] + b[0] + c[0]) / 3, cy = (a[1] + b[1] + c[1]) / 3;
    assert.ok(cx <= 1 || cy <= 1, "triangle must not cover the notch");
    for (let j = 0; j < 3; j++) {
      const [x, y] = vertices[j];
      assert.ok(Math.abs(patch.values[i + j] - Math.hypot(x, y, x - y)) < 1e-6);
    }
    assert.ok(Math.abs(genericProbeValue(patch, [i, i + 1, i + 2], [1/3, 1/3, 1/3]) - (patch.values[i] + patch.values[i + 1] + patch.values[i + 2]) / 3) < 1e-6);
  }
  assert.equal(area, 5);
}

const uvs = buildGenericUvArray([0, 1, NaN], 0, 1);
assert.deepEqual([...uvs], [0, 0.5, 1, 0.5, 0.5, 0.5]);
assert.equal((uvs[0] + uvs[2]) / 2, 0.5);
assert.deepEqual([...buildGenericUvArray([4], 4, 4)], [0.5, 0.5]);
const ramp = buildColormapRampData();
assert.equal(ramp.length, 256 * 4);
assert.ok(Math.abs((ramp[127 * 4] + ramp[128 * 4]) / 2 / 255 - flowColor(0.5, 0, 1)[0]) < 0.005);
assert.notEqual(flowColor(0.5, 0, 1)[0], (flowColor(0, 0, 1)[0] + flowColor(1, 0, 1)[0]) / 2);
assert.equal(formatGenericProbeNumber(0.09999999466883071), "0.1");
assert.notEqual(formatGenericProbeNumber(0.12341), formatGenericProbeNumber(0.12349));

// Visibility toggle excludes hidden cutting plane
const visibleOnlyWall = new Set(["enclosure_wall"]);
assert.equal(genericSurfaceMeshes(genericPayload, "p_rgh", 998, visibleOnlyWall).length, 1);
assert.deepEqual(genericFieldRange(genericPayload, "p_rgh", 998, visibleOnlyWall), { min: 1 * 998, max: 3 * 998 });

const gltfBounds = genericFieldBoundsGltf(genericPayload);
assert.deepEqual(gltfBounds.min, [0, 0, -0.1]);
assert.deepEqual(gltfBounds.max, [0.2, 0.3, 0]);

// 5. Post-process draft & validation helpers
const ppDraft = postprocessDraftFrom({
  component_id: "c1",
  settings: {
    values: {
      surfaces_enabled: true,
      cutting_planes: [{ name: "mid_z", point_m: [0, 0, 0.15], normal: [0, 0, 1] }],
    },
    sources: { surfaces_enabled: "default", cutting_planes: "chat" },
  },
  postprocess_setup_digest: "sha256:pp",
  updated_at: "2026-12-26T00:00:00Z",
  source: "agent",
  saved: true,
});
assert.equal(ppDraft.planesSource, "chat");
assert.deepEqual(postprocessDraftProblems(ppDraft), []);
assert.equal(hasPostprocessChatAttribution({
  component_id: "c1",
  settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { cutting_planes: "chat" } },
  postprocess_setup_digest: "sha256:pp",
  updated_at: null,
  source: "agent",
  saved: true,
}), true);

const payload = postprocessPayload(ppDraft);
assert.deepEqual(payload.settings.values.cutting_planes, [{ name: "mid_z", point_m: [0, 0, 0.15], normal: [0, 0, 1] }]);
assert.equal(payload.settings.sources.cutting_planes, "chat");
assert.equal(postprocessDraftDiffers(ppDraft, { ...ppDraft, surfacesEnabled: false }), true);

const sevenPlanes = Array.from({ length: 7 }, (_, i) => ({
  name: `p${i}`,
  point_m: ["0", "0", "0"],
  normal: ["1", "0", "0"],
}));
assert.ok(postprocessDraftProblems({ ...ppDraft, cuttingPlanes: sevenPlanes }).length > 0);
assert.ok(postprocessDraftProblems({
  ...ppDraft,
  cuttingPlanes: [{ name: "bad", point_m: ["0", "0", "0"], normal: ["0", "0", "0"] }],
}).length > 0);

// 6. API, SpaceCanvas, CfdGenericFlowPanel, DesignPartView, and DesignProject wiring checks
const api = fs.readFileSync(new URL("../src/api/designProject.ts", import.meta.url), "utf8");
for (const sym of [
  "getComponentGenericCfdPostprocessSchema",
  "getComponentGenericCfdPostprocessSetup",
  "setComponentGenericCfdPostprocessSetup",
  "undoComponentGenericCfdPostprocessSetup",
  "getComponentGenericCfdRunFields3d",
  "repostprocessComponentGenericCfdRun",
]) {
  assert.ok(api.includes(sym), `designProject.ts missing ${sym}`);
}

const canvas = fs.readFileSync(new URL("../src/components/space3d/SpaceCanvas.tsx", import.meta.url), "utf8");
assert.match(canvas, /genericSurfaceMeshes/);
assert.match(canvas, /genericProbeValue\(patch, indices, barycentric\)/);
assert.match(canvas, /Modulo interpolato dai valori ai vertici/);
assert.match(canvas, /formatGenericProbeNumber\(cadX\).*formatGenericProbeNumber\(cadY\).*formatGenericProbeNumber\(cadZ\)/);
assert.match(canvas, /buildGenericUvArray/);
assert.match(canvas, /genericProbeCoordinates\(patch, indices, barycentric\)/);
assert.match(canvas, /!genericPainted && part && field \? placeField/);
assert.match(canvas, /genericPainted \? 1 : bounds \? sectionScale\(bounds\) : 1/);
assert.match(canvas, /Superfici e piani di taglio/);

const panel = fs.readFileSync(new URL("../src/pages/CfdGenericFlowPanel.tsx", import.meta.url), "utf8");
assert.match(panel, /surfaces_enabled/);
assert.match(panel, /cutting_planes/);
assert.match(panel, /Riesegui post-processo 3D/);
assert.match(panel, /Fixed 3D post-process settings/);
assert.match(panel, /finally\s*\{\s*onRepostprocessBusy\?\.\(false\);\s*if\s*\(alive\.current\)\s*\{\s*setRepostBusyRunId\(null\);/);

const designCss = fs.readFileSync(new URL("../src/pages/designProject.css", import.meta.url), "utf8");
assert.match(designCss, /\.space3d-part__messages\s*\{[^}]*display:\s*grid[^}]*gap:/);
const msgRule = designCss.match(/\.space3d-part__message\s*\{[^}]*\}/);
assert.ok(msgRule && !/position:\s*absolute/.test(msgRule[0]), "space3d-part__message must stay in normal flow");
assert.match(designCss, /\.space3d-part__message\.design-project__error\s*\{[^}]*--color-status-danger-text/);

const partView = fs.readFileSync(new URL("../src/pages/DesignPartView.tsx", import.meta.url), "utf8");
assert.match(partView, /className="space3d-part__messages"/);
assert.match(partView, /validGenericField3d/);
assert.match(partView, /Campo 3D obsoleto/);
assert.match(partView, /Non a convergenza: valori dell'ultima iterazione/);
assert.match(partView, /Fisica non modellata/);
assert.match(partView, /orderedGeneric\.length > 0 && \(runs\.length === 0 \|\| resultsKind === "generic"\)/);
assert.match(partView, /runs\.length > 0 && orderedGeneric\.length > 0/);
assert.match(partView, /<option value="pipe">Simulazione tubo<\/option>/);
assert.match(partView, /<option value="generic">Campo CFD 3D<\/option>/);

const page = fs.readFileSync(new URL("../src/pages/DesignProject.tsx", import.meta.url), "utf8");
assert.match(page, /listComponentGenericCfdRuns/);
assert.match(page, /genericRuns=\{genericCfdRuns\}/);
assert.match(page, /const \[genericRepostBusyKey, setGenericRepostBusyKey\] = useState<string \| null>\(null\);/);
assert.match(page, /const genericRepostBusy = currentCfdKey !== null && genericRepostBusyKey === currentCfdKey;/);
assert.match(page, /setGenericRepostBusyKey\(\(prev\) => \(busy \? key : prev === key \? null : prev\)\)/);
assert.match(canvas, /genericPainted \? \(genericScope \? <small/);

// 7. Regression tests for P1 (stale/failed fields & reload guard) and P2 (scope isolation, ppDirty, slice_1)
const { all, fakeFetch, installDom, loader, mount, one } = await import("./support/fakeDom.mjs");
installDom();

const runId = "a".repeat(32);
const baseRun = (over = {}) => ({
  run_id: runId,
  component_id: "c1",
  kind: "generic_flow",
  state: "finished",
  solver_mode: "buoyantBoussinesqSimpleFoam",
  final_time: "250",
  mesh_run_id: "m".repeat(32),
  postprocess_setup_digest: "sha256:pp1",
  postprocess_export_valid: true,
  settings: { values: { rho_ref: 998 }, sources: { rho_ref: "user" } },
  stale: false,
  stale_reasons: [],
  residual_converged: true,
  user_stopped_kept: false,
  coverage: { unmodelled: [] },
  queued_at: "2026-12-27T00:00:00Z",
  ...over,
});

// 7a. DesignPartView: reload guard hides obsolete field, postprocess_setup_changed alert appears,
// and activeGenericRun.stale is never suppressed by cached genericFirst.raw.stale === false.
{
  const canvasProps = [];
  const load = loader({
    "components/space3d/SpaceCanvas": {
      __esModule: true,
      default: (p) => {
        canvasProps.push(p);
        return null;
      },
    },
    "components/space3d/FluidDock": { __esModule: true, default: () => null, MotionDock: () => null },
    "components/space3d/LiveRun": { __esModule: true, default: () => null },
  });
  const ui = mount(load);
  const PartView = load("pages/DesignPartView").default;

  let fieldsResponse = () => ({ ...genericPayload, postprocess_setup_digest: "sha256:pp1", stale: false, stale_reasons: [] });
  let pendingResolve = null;
  const calls = fakeFetch((_method, path) => {
    if (path.endsWith("/fields-3d")) {
      const next = fieldsResponse();
      if (next && typeof next.then === "function") return next;
      return next;
    }
    return {};
  });

  const renderView = (over = {}) =>
    ui.render(
      ui.React.createElement(PartView, {
        projectId: "p1",
        versionId: "v1",
        componentId: "c1",
        geometryUrl: null,
        geometryState: "none",
        lens: "fluid",
        runs: [],
        genericRuns: [baseRun()],
        genericRunsLoading: false,
        genericRefreshKey: "v1:c1:1:Physics:0",
        runsRead: "ready",
        motion: null,
        follow: { runId: null, points: [], cursor: 0 },
        past: { follow: { runId: null, points: [], cursor: 0 }, failed: null },
        problem: null,
        onStop: async () => {},
        onLook: () => {},
        ...over,
      }),
    );

  await renderView();
  assert.equal(calls.filter((c) => c.path.endsWith("/fields-3d")).length, 1);
  assert.equal(canvasProps.at(-1).genericField.run_id, "run-509");
  assert.equal(all(ui.container, "p").filter((n) => n.getAttribute("role") === "alert").length, 0);

  // During reload (genericRunsLoading=true), obsolete cached field must be cleared immediately and no fetch fired yet
  const fetchesBeforeReload = calls.filter((c) => c.path.endsWith("/fields-3d")).length;
  await renderView({ genericRunsLoading: true, genericRefreshKey: "v1:c1:1:Physics:0" });
  assert.equal(canvasProps.at(-1).genericField, null, "obsolete field hidden while genericRunsLoading");
  assert.equal(calls.filter((c) => c.path.endsWith("/fields-3d")).length, fetchesBeforeReload);

  // When genericRunsLoading finishes with a new genericRefreshKey and /fields-3d is pending, obsolete field stays hidden
  fieldsResponse = () => new Promise((resolve) => { pendingResolve = resolve; });
  await renderView({ genericRunsLoading: false, genericRefreshKey: "v1:c1:2:Results:1" });
  assert.equal(canvasProps.at(-1).genericField, null, "obsolete field stays hidden while fields-3d reloads");
  assert.equal(calls.filter((c) => c.path.endsWith("/fields-3d")).length, fetchesBeforeReload + 1);

  // Resolve /fields-3d with postprocess_setup_changed (even though R1.postprocess_setup_digest did not change)
  await ui.act(() => {
    pendingResolve({ ...genericPayload, postprocess_setup_digest: "sha256:pp1", stale: true, stale_reasons: ["postprocess_setup_changed"] });
  });
  assert.equal(canvasProps.at(-1).genericField.run_id, "run-509");
  const alertNode = one(ui.container, "p", /Campo 3D obsoleto/);
  assert.match(alertNode.textContent, /3D post-process settings were saved again/);

  // activeGenericRun.stale === true must still show alert even if /fields-3d returned stale: false,
  // and both alert and non-converged status must be stacked inside .space3d-part__messages.
  fieldsResponse = () => ({ ...genericPayload, stale: false, stale_reasons: [] });
  await renderView({
    genericRuns: [baseRun({ stale: true, stale_reasons: ["setup_changed"], residual_converged: false })],
    genericRunsLoading: false,
    genericRefreshKey: "v1:c1:3:Results:2",
  });
  const msgContainer = all(ui.container, "div").find((n) => n.getAttribute("class") === "space3d-part__messages");
  assert.ok(msgContainer, "expected .space3d-part__messages stack container");
  const setupAlert = one(msgContainer, "p", /Campo 3D obsoleto/);
  assert.match(setupAlert.textContent, /setup was saved again/);
  const statusMsg = one(msgContainer, "p", /Non a convergenza: valori dell'ultima iterazione/);
  assert.equal(statusMsg.getAttribute("role"), "status");
  await ui.unmount();
}

// 7b. DesignProject + CfdGenericFlowPanel + DesignPartView: failed re-postprocess clears old field
// and CfdGenericFlowPanel preserves ppDirty on Jarvis change and defaults new plane name to slice_1.
{
  const canvasProps = [];
  const nothing = () => null;
  const load = loader({
    "components/space3d/SpaceCanvas": {
      __esModule: true,
      default: (p) => {
        canvasProps.push(p);
        return null;
      },
    },
    "components/space3d/FluidDock": { __esModule: true, default: nothing, MotionDock: nothing },
    "components/space3d/LiveRun": { __esModule: true, default: nothing },
    "pages/CfdMeshPanel": { __esModule: true, default: nothing },
    "pages/CfdLightHistorySection": { __esModule: true, default: nothing },
    "pages/FluidSetup": { __esModule: true, default: nothing },
    "pages/CfdResultsCompare": { CfdResultBlocks: nothing, CfdRunPicker: nothing },
    "pages/ReducedModelsPanel": { __esModule: true, default: nothing },
    "pages/Studio": { __esModule: true, default: nothing },
    "pages/DesignFeatureInspector": { __esModule: true, default: nothing },
    "stages/ProcessDraftEditor": { __esModule: true, default: nothing },
    "stages/EnvironmentPanel": { __esModule: true, default: nothing },
    "components/BluecadGlbViewer": { __esModule: true, default: nothing },
    "components/design/GuidedFlowBar": { __esModule: true, default: nothing },
    "components/design/VersionPareto": { VersionPareto: nothing },
    "components/design/VersionRobustness": { VersionRobustness: nothing },
    "components/design/VersionSimilarity": { __esModule: true, default: nothing },
    "components/design/EvidenceDistance": { __esModule: true, default: nothing },
    "components/design/DesignRequirements": { __esModule: true, default: nothing },
    "components/design/DesignGovernance": { __esModule: true, default: nothing },
  });
  const ui = mount(load);
  const Page = load("pages/DesignProject").default;
  const ppSchema = {
    version: "bluecad_generic_flow_postprocess_settings_v1",
    settings: {
      surfaces_enabled: { section: "postprocess", dictionary: "system/controlDict", default: true, unit: "boolean", kind: "bool", domain: "true or false" },
      cutting_planes: { section: "postprocess", dictionary: "system/controlDict", default: [], unit: "m", kind: "cutting_plane_list", domain: "0 to 6", max_items: 6 },
    },
    fixed_settings: { interpolationScheme: { value: "cellPoint", dictionary: "system/controlDict", reason: "POINT_DATA" } },
    sources: ["chat", "default", "local_model", "user"],
  };
  let ppSetup = {
    component_id: "c1",
    settings: { values: { surfaces_enabled: true, cutting_planes: [] }, sources: { surfaces_enabled: "default", cutting_planes: "default" } },
    postprocess_setup_digest: "sha256:pp1",
    updated_at: null,
    source: "default",
    saved: false,
  };
  let exportValid = true;
  let compRevision = 1;
  fakeFetch((method, path) => {
    if (path === "/workspaces") return [{ id: "p1", name: "Project 1" }];
    if (path.endsWith("/design-versions")) {
      return { project_id: "p1", active_version_id: "v1", versions: [{ id: "v1", project_id: "p1", label: "V1", data_workspace_id: "w1" }] };
    }
    if (path.endsWith("/components")) {
      return [{ id: "c1", project_id: "p1", version_id: "v1", parent_id: null, name: "Bend", revision: compRevision, models: [], geometry_candidate_id: null }];
    }
    if (path.endsWith("/generic-cfd-schema")) {
      return { version: "v1", settings: { solver_mode: { section: "solver", dictionary: "system/controlDict", default: "simpleFoam", unit: "solver", kind: "enum", domain: "simpleFoam", choices: ["simpleFoam"] } }, patch_roles: ["inlet", "outlet", "enclosure_wall"], deferred_settings: {}, sources: ["default", "user"], host_ceilings: {} };
    }
    if (path.endsWith("/generic-cfd-setup")) {
      return { component_id: "c1", mesh_run_id: "m".repeat(32), settings: { values: { solver_mode: "simpleFoam" }, sources: { solver_mode: "user" } }, setup_digest: "sha256:s1", candidate_digest: "sha256:c1", mesh_setup_digest: "sha256:ms1", updated_at: "2026-12-27T00:00:00Z", source: "user", stale: false, stale_reasons: [] };
    }
    if (path.endsWith("/cfd-mesh/setup")) return { mapping: { enclosure_id: "e1", solid_id: null }, stale: false };
    if (path.endsWith("/cfd-mesh-runs")) return [{ run_id: "m".repeat(32), kind: "mesh", state: "finished", stale: false, mesh: { status: "meshed", cells: 100 }, queued_at: "2026-12-27T00:00:00Z" }];
    if (path.endsWith("/generic-cfd-postprocess-schema")) return ppSchema;
    if (path.endsWith("/generic-cfd-postprocess-setup")) return ppSetup;
    if (path.endsWith("/generic-cfd-runs")) return [baseRun({ postprocess_export_valid: exportValid })];
    if (path.endsWith("/fields-3d")) {
      return exportValid
        ? { ...genericPayload, postprocess_setup_digest: "sha256:pp1", stale: false, stale_reasons: [] }
        : { status: "unavailable", reason: "3D surface re-sampling did not complete; the export provenance is unavailable", stale: false, stale_reasons: [] };
    }
    if (method === "POST" && path.endsWith("/postprocess")) {
      exportValid = false;
      return [409, { detail: { code: "cfd_postprocess_failed", message: "openfoam_postprocess: exit_1" } }];
    }
    if (path.includes("/events?")) return { run_id: runId, state: "finished", live: false, events: [], cursor: 0 };
    return [];
  });

  window.location.pathname = "/design/project";
  window.location.search = "?stage=cfd&component=c1&node=physics";
  await ui.render(
    ui.React.createElement(Page, {
      projectId: "p1",
      onProjectChange: () => {},
      search: window.location.search,
      navigate: () => {},
      engineeringProperties: { set: () => {}, clear: () => {} },
    }),
  );

  // Initial field loaded on Physics
  assert.equal(canvasProps.at(-1).genericField.run_id, "run-509");

  // Click "Add cutting plane" -> default name must be slice_1 (not plane_1)
  await ui.click(one(ui.container, "button", "Add cutting plane"));
  const planeInput = one(ui.container, "input", "Plane 1 name");
  assert.equal(planeInput.value, "slice_1");
  await ui.type(planeInput, "my_unsaved_plane");

  // Jarvis change while ppDirty === true must NOT overwrite unsaved cutting-plane edit
  ppSetup = {
    component_id: "c1",
    settings: { values: { surfaces_enabled: true, cutting_planes: [{ name: "jarvis_plane", point_m: [0, 0, 0], normal: [1, 0, 0] }] }, sources: { surfaces_enabled: "default", cutting_planes: "chat" } },
    postprocess_setup_digest: "sha256:pp_jarvis",
    updated_at: "2026-12-27T01:00:00Z",
    source: "agent",
    saved: true,
  };
  await ui.act(() => {
    window.dispatchEvent(new Event("jarvis:change"));
  });
  assert.equal(one(ui.container, "input", "Plane 1 name").value, "my_unsaved_plane");
  assert.match(ui.container.textContent, /Jarvis changed 3D post-process settings while you have unsaved 3D edits/);

  // Failed re-postprocess while on Physics must invalidate & clear old 3D export immediately
  await ui.click(one(ui.container, "button", "Riesegui post-processo 3D"));
  assert.equal(canvasProps.at(-1).genericField, null, "failed repostprocess clears obsolete 3D field");
  assert.match(ui.container.textContent, /3D surface re-sampling did not complete/);
  assert.match(ui.container.textContent, /openfoam_postprocess: exit_1/);

  await ui.unmount();
}

console.log("509 generic CFD 3D fields UI ok");
