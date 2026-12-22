// Spec 506: a one-part candidate has no internal body; the Mesh and Physics UI say so and offer nothing for a body.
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
const { activeRoles, draftFrom, draftProblems, proposedParts, rolesFor, setupPayload, swapParts } = cfdMeshSetup;
const { isothermalWallConflict, observableRows, formatStaleReasons, NOT_APPLICABLE_NO_BODY, meshDomain, DOMAIN_UNKNOWN_REASON } =
  loadTs("src/pages/cfdGenericFlowSetup.ts", { "./cfdMeshSetup": cfdMeshSetup });

const faces = { candidate_digest: "sha256:c", solids: [
  { part_id: "pipe", units: "mm", faces: [{ id: "f1", type: "PLANE", area: 10, center: [0, 0, 0] }, { id: "f2", type: "PLANE", area: 10, center: [1, 0, 0] },
    { id: "f3", type: "CYLINDER", area: 50, center: [0.5, 0, 0] }] },
] };
const schema = { settings: {}, limits: {}, bands: {}, locationInMesh: { unit: "m", domain: "inside" }, sources: [], host_ceilings: {} };

assert.deepEqual(proposedParts(faces), ["pipe", null]);
const draft = draftFrom(faces, schema, null);
assert.equal(draft.enclosureId, "pipe"); assert.equal(draft.solidId, null);
assert.deepEqual(draft.roles, { f1: "enclosure_wall", f2: "enclosure_wall", f3: "enclosure_wall" });
assert.deepEqual(rolesFor("pipe", draft), ["inlet", "outlet", "enclosure_wall"]);
assert.deepEqual(activeRoles(draft), ["inlet", "outlet", "enclosure_wall"]);
assert.equal(swapParts(draft, faces), draft);

// the payload writes the null pair explicitly and sends no body patch
const mapped = { ...draft, roles: { f1: "inlet", f2: "outlet", f3: "enclosure_wall" } };
const { mapping } = setupPayload(mapped, faces, schema);
assert.equal(mapping.solid_id, null); assert.equal(mapping.solid_wall, null);
assert.ok("solid_id" in mapping && "solid_wall" in mapping);
assert.deepEqual(mapping.inlet, { name: "inlet", faces: ["f1"] });
assert.deepEqual(draftProblems(mapped), []);

// a missing patch role is refused, and the body wall is never asked for
const noOutlet = draftProblems({ ...draft, roles: { f1: "inlet", f2: "enclosure_wall", f3: "enclosure_wall" } });
assert.equal(noOutlet.length, 1); assert.equal(noOutlet[0].role, "outlet");
assert.ok(draftProblems(draft).every((item) => item.role !== "solid_wall"));

// a saved enclosure-only setup (solid_wall null) is read back
const saved = { mapping: { candidate_digest: "sha256:c", enclosure_id: "pipe", solid_id: null,
  inlet: { name: "in", faces: ["f1"] }, outlet: { name: "out", faces: ["f2"] }, enclosure_wall: { name: "w", faces: ["f3"] }, solid_wall: null },
  settings: { values: {}, sources: {} }, limits: { values: {}, sources: {} }, bands: { values: {}, sources: {} },
  location: { point: null, source: "default" }, stale: false };
const reread = draftFrom(faces, schema, saved);
assert.equal(reread.solidId, null); assert.equal(reread.roles.f1, "inlet"); assert.equal(reread.names.solid_wall, "body");

// two parts keep the body wall
const two = { candidate_digest: "sha256:c", solids: [...faces.solids, { part_id: "core", units: "mm", faces: [{ id: "c1", type: "PLANE", area: 1, center: [0, 0, 0] }] }] };
assert.equal(draftFrom(two, schema, null).solidId, "core");
assert.equal(setupPayload(draftFrom(two, schema, null), two, schema).mapping.solid_wall.faces[0], "c1");

// Physics: solid_* observables are not applicable, never zero; the wall conflict ignores the body wall
const obs = { pressure_drop_pa: 1, solid_drag_force_n: 0, solid_total_force_mag_n: 0, solid_force_vector_n: [0, 0, 0] };
const rows = observableRows(obs, "simpleFoam", false);
for (const row of rows.filter((item) => item.key.startsWith("solid_"))) assert.equal(row.value, NOT_APPLICABLE_NO_BODY);
assert.equal(NOT_APPLICABLE_NO_BODY, "not applicable: no internal body");
assert.equal(rows.find((item) => item.key === "pressure_drop_pa").value, "1");
assert.equal(observableRows(obs, "simpleFoam").find((item) => item.key === "solid_drag_force_n").value, "0");
assert.match(formatStaleReasons(["solid_wall_settings_without_body"]), /no internal body/);
const gschema = { settings: { solver_mode: { default: "simpleFoam" }, enclosure_wall_thermal_mode: { default: "adiabatic" }, solid_wall_thermal_mode: { default: "adiabatic" } } };
const gdraft = { meshRunId: "m", settings: { solid_wall_thermal_mode: { text: "fixed_temperature", source: "user" } } };
assert.equal(isothermalWallConflict(gschema, gdraft), true);
assert.equal(isothermalWallConflict(gschema, gdraft, false), false);

// a stale or missing mesh setup says nothing about the domain, whichever way it was saved
assert.equal(meshDomain(saved), "no_body");
assert.equal(meshDomain({ stale: false, mapping: { solid_id: "core" } }), "body");
assert.equal(meshDomain({ ...saved, stale: true }), "unknown");
assert.equal(meshDomain({ stale: true, mapping: { solid_id: "core" } }), "unknown");
assert.equal(meshDomain(null), "unknown");
assert.equal(DOMAIN_UNKNOWN_REASON, "domain not known until the mesh setup is saved again");

// literals in the panels
const mesh = fs.readFileSync(new URL("../src/pages/CfdMeshPanel.tsx", import.meta.url), "utf8");
assert.ok(mesh.includes("NO_INTERNAL_BODY_LABEL") && mesh.includes("only inlet, outlet and enclosure wall are mapped"));
assert.ok(fs.readFileSync(new URL("../src/pages/cfdMeshSetup.ts", import.meta.url), "utf8").includes('"No internal body"'));
const flow = fs.readFileSync(new URL("../src/pages/CfdGenericFlowPanel.tsx", import.meta.url), "utf8");
assert.ok(flow.includes("internal_body === false") && flow.includes("not applicable: {notApplicable}") && flow.includes("disabled={disabled}"));
assert.ok(flow.includes("setDomain(meshDomain(loadedMeshSetup))") && flow.includes("const disabled = !!notApplicable || !!unknownReason;"));
assert.ok(flow.includes('domain === "unknown" && section.id === SOLID_WALL_SECTION ? DOMAIN_UNKNOWN_REASON'));
// a failed mesh setup read is an error, never "has a body"
assert.ok(!flow.includes(".catch(() => null)") && flow.includes("The mesh setup could not be read:"));
console.log("506 single-body UI ok");
