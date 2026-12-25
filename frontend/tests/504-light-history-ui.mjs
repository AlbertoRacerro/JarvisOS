// Spec 504 Slice 2: Light history UI & helper checks.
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
  LIGHT_LIMIT_KEYS,
  eligibleFlowRunsForLight,
  formatLightStaleReasons,
  hasLightChatAttribution,
  lightDraftDiffers,
  lightDraftFrom,
  lightDraftFromRun,
  lightDraftProblems,
  lightRunBlocked,
  lightSetupPayload,
  mappedPatchesForLight,
  parseSeedsText,
  parseVector3Text,
} = loadTs("src/pages/cfdLightHistorySetup.ts", { "./cfdMeshSetup": cfdMeshSetup });

const schema = {
  algorithm: "504-light-v1",
  fields: {
    seeds: { group: "tracks", unit: "m", domain: "1 to 200 points", default: null, required: true },
    nSubCycle: { group: "tracks", unit: "steps per cell", domain: "2 to 100", default: 5, required: false },
    lifeTime: { group: "tracks", unit: "steps", domain: "1000 to 1000000", default: 100000, required: false },
    interpolationScheme: { group: "tracks", unit: "", domain: "cellPoint or cell", default: "cellPoint", required: false },
    window_patches: { group: "light", unit: "", domain: "mapped patches", default: null, required: true },
    beams: { group: "light", unit: "W/m2", domain: "1 to 8 beams", default: null, required: true },
    absorption_coefficient_1_m: { group: "light", unit: "1/m", domain: "0 to 10000", default: null, required: true },
    dark_threshold_w_m2: { group: "exposure", unit: "W/m2", domain: "0 to 5000", default: null, required: true },
  },
  read_only_settings: {
    ray_nSubCycle: { value: 2, reason: "uniform field" },
    ray_lifeTime: { value: 1000000, reason: "uniform field" },
    ray_interpolationScheme: { value: "cellPoint", reason: "uniform field" },
    ray_direction: { value: "backward", reason: "uniform field" },
  },
  not_included: ["scattering"],
  turbulence_note: "Tracks follow the mean velocity.",
  sources: ["chat", "default", "local_model", "user"],
  max_field_rays: 1000000,
  limits: {},
  host_ceilings: {},
};

const flowRuns = [
  { run_id: "f_euler", state: "finished", status: "finished", residual_converged: true, solver_mode: "twoPhaseEulerFoam", stale: false, velocity: { sha256: "abc" } },
  { run_id: "f_unconv", state: "finished", status: "finished", residual_converged: false, solver_mode: "simpleFoam", stale: false, velocity: { sha256: "abc" } },
  { run_id: "f_legacy", state: "finished", status: "finished", residual_converged: true, solver_mode: "simpleFoam", stale: false, velocity: null },
  { run_id: "f_ok", state: "finished", status: "finished", residual_converged: true, solver_mode: "simpleFoam", stale: false, velocity: { sha256: "deadbeef" }, patches: { inlet: "inlet", outlet: "outlet", enclosure_wall: "walls", solid_wall: "body_wall" } },
];

assert.deepEqual(eligibleFlowRunsForLight(flowRuns).map((r) => r.run_id), ["f_ok"]);

const patches = mappedPatchesForLight(flowRuns[3], null, null);
assert.equal(patches.find((p) => p.name === "body_wall")?.opaque, true);
assert.equal(patches.find((p) => p.name === "inlet")?.opaque, false);

assert.deepEqual(parseSeedsText("0.01, 0.02, 0.02\n0.03 0.02 0.02"), [[0.01, 0.02, 0.02], [0.03, 0.02, 0.02]]);
assert.equal(parseSeedsText("0.01, 0.02"), null);
assert.deepEqual(parseVector3Text("1, 0, 0"), [1, 0, 0]);
assert.equal(parseVector3Text("1, 0"), null);

const initial = lightDraftFrom(null, flowRuns);
assert.equal(initial.flowRunId, "f_ok");
assert.ok(lightDraftProblems(initial).some((p) => p.includes("seed")));

assert.deepEqual(LIGHT_LIMIT_KEYS, ["cell_limit", "wall_seconds", "memory_bytes", "disk_bytes", "output_bytes"]);

const edited = {
  ...initial,
  seedsText: "0.01, 0.02, 0.02",
  seedsSource: "user",
  nSubCycle: { text: "10", source: "user" },
  windowPatches: ["inlet"],
  windowPatchesSource: "user",
  beams: [{ directionText: "1, 0, 0", fluxText: "100" }],
  beamsSource: "user",
  absorptionK: { text: "20", source: "user" },
  darkThreshold: { text: "15", source: "user" },
  limits: {
    ...initial.limits,
    wall_seconds: { text: "180", source: "chat" },
    memory_bytes: { text: String(512 * 1024 * 1024), source: "user" },
  },
};
assert.deepEqual(lightDraftProblems(edited), []);
const payload = lightSetupPayload(edited, schema);
assert.deepEqual(payload.tracks.values, { seeds: [[0.01, 0.02, 0.02]], nSubCycle: 10 });
assert.deepEqual(payload.light.values, {
  window_patches: ["inlet"],
  beams: [{ direction: [1, 0, 0], flux_w_m2: 100 }],
  absorption_coefficient_1_m: 20,
});
assert.deepEqual(payload.exposure.values, { dark_threshold_w_m2: 15 });
assert.deepEqual(payload.limits.values, { wall_seconds: 180, memory_bytes: 512 * 1024 * 1024 });
assert.deepEqual(payload.limits.sources, { wall_seconds: "chat", memory_bytes: "user" });

const saved = {
  component_id: "c1",
  flow_run_id: "f_ok",
  mesh_run_id: "m1",
  patches: { inlet: "inlet", outlet: "outlet", enclosure_wall: "walls" },
  settings: {
    tracks: { values: { seeds: [[0.01, 0.02, 0.02]], nSubCycle: 5 }, sources: { seeds: "chat", nSubCycle: "default" } },
    light: { values: { window_patches: ["inlet"], beams: [{ direction: [1, 0, 0], flux_w_m2: 100 }], absorption_coefficient_1_m: 20 }, sources: { window_patches: "user", beams: "user", absorption_coefficient_1_m: "user" } },
    exposure: { values: { dark_threshold_w_m2: 15 }, sources: { dark_threshold_w_m2: "chat" } },
  },
  setup_digest: "sha256:s",
  tracks_digest: "sha256:t",
  light_digest: "sha256:l",
  exposure_digest: "sha256:e",
  candidate_digest: "sha256:c",
  mesh_setup_digest: "sha256:ms",
  flow_setup_digest: "sha256:fs",
  velocity: { time: "1", sha256: "deadbeef", polymesh_sha256: {} },
  updated_at: "2026-12-25T00:00:00Z",
  source: "agent",
  stale: false,
  stale_reasons: [],
};
assert.equal(hasLightChatAttribution(saved), true);
const loaded = lightDraftFrom(saved, flowRuns);
assert.equal(loaded.seedsSource, "chat");
assert.equal(loaded.darkThreshold.source, "chat");
assert.equal(lightDraftDiffers(loaded, loaded, schema), false);
assert.equal(lightDraftDiffers({ ...loaded, darkThreshold: { text: "25", source: "user" } }, loaded, schema), true);
assert.equal(lightRunBlocked(saved, false, false), null);
assert.match(lightRunBlocked({ ...saved, stale: true }, false, false), /stale/);
assert.match(formatLightStaleReasons(["exposure_setup_changed"]), /dark threshold changed/);

const fromRun = lightDraftFromRun({
  run_id: "r1",
  component_id: "c1",
  flow_run_id: "f_ok",
  mesh_run_id: "m1",
  settings: saved.settings,
  setup_digest: "sha256:s",
  tracks_digest: "sha256:t",
  light_digest: "sha256:l",
  exposure_digest: "sha256:e",
  candidate_digest: "sha256:c",
  mesh_setup_digest: "sha256:ms",
  flow_setup_digest: "sha256:fs",
  velocity: { time: "1", sha256: "deadbeef" },
  queued_at: "2026-12-25T00:00:00Z",
  source: "user",
  stale: false,
  stale_reasons: [],
}, flowRuns);
assert.equal(fromRun.flowRunId, "f_ok");
assert.equal(fromRun.absorptionK.text, "20");

const api = fs.readFileSync(new URL("../src/api/designProject.ts", import.meta.url), "utf8");
for (const sym of [
  "getComponentLightHistorySchema",
  "getComponentLightHistorySetup",
  "setComponentLightHistorySetup",
  "undoComponentLightHistorySetup",
  "startComponentLightHistoryRun",
  "listComponentLightHistoryRuns",
  "getComponentLightHistoryRun",
  "getComponentLightHistoryRunEvents",
  "stopComponentLightHistoryRun",
  "rerunComponentLightHistoryThreshold",
]) {
  assert.ok(api.includes(sym), `missing API helper ${sym}`);
}

const section = fs.readFileSync(new URL("../src/pages/CfdLightHistorySection.tsx", import.meta.url), "utf8");
for (const token of [
  "Particle tracks &amp; light history",
  "Source single-phase flow run",
  "seeds",
  "nSubCycle",
  "lifeTime",
  "interpolationScheme",
  "window_patches",
  "beams",
  "absorption_coefficient_1_m",
  "dark_threshold_w_m2",
  "Read-only ray &amp; tracker settings",
  "Save light history setup",
  "Run light history",
  "Rerun threshold only",
  "Equal-weight distribution over complete tracks",
  "Track irradiance G(t) plot",
  "Spec 470 omissions",
  "Undo assistant write",
]) {
  assert.ok(section.includes(token), `section missing ${token}`);
}

const panel = fs.readFileSync(new URL("../src/pages/CfdGenericFlowPanel.tsx", import.meta.url), "utf8");
assert.ok(panel.includes("CfdLightHistorySection"), "CfdGenericFlowPanel must render CfdLightHistorySection");

console.log("504 light history UI ok");
