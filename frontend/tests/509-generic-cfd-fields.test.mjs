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
  buildGenericColorArray,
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
assert.ok(wssMeshes[0].values instanceof Float32Array);
assert.equal(wssMeshes[0].positions.length, 9);
// Point [0.2, 0.1, 0.3] in CAD Z-up -> [0.2, 0.3, -0.1] in glTF Y-up
assert.ok(Math.abs(wssMeshes[0].positions[6] - 0.2) < 1e-6);
assert.ok(Math.abs(wssMeshes[0].positions[7] - 0.3) < 1e-6);
assert.ok(Math.abs(wssMeshes[0].positions[8] - -0.1) < 1e-6);

const colors = buildGenericColorArray(wssMeshes[0].values, 0.01 * 998, 0.03 * 998);
assert.ok(colors instanceof Float32Array);
assert.equal(colors.length, 9);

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
assert.match(canvas, /buildGenericColorArray/);
assert.match(canvas, /gltfToCad/);
assert.match(canvas, /!genericPainted && part && field \? placeField/);
assert.match(canvas, /genericPainted \? 1 : bounds \? sectionScale\(bounds\) : 1/);
assert.match(canvas, /Superfici e piani di taglio/);

const panel = fs.readFileSync(new URL("../src/pages/CfdGenericFlowPanel.tsx", import.meta.url), "utf8");
assert.match(panel, /surfaces_enabled/);
assert.match(panel, /cutting_planes/);
assert.match(panel, /Riesegui post-processo 3D/);
assert.match(panel, /Fixed 3D post-process settings/);

const partView = fs.readFileSync(new URL("../src/pages/DesignPartView.tsx", import.meta.url), "utf8");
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

console.log("509 generic CFD 3D fields UI ok");
