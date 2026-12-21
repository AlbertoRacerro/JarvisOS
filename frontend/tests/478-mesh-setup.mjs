// Spec 478: the Mesh node maps faces explicitly and sends every typed native value with its source.
import assert from "node:assert/strict";
import fs from "node:fs";
import {
  draftDiffers, draftFrom, draftProblems, faceLabel, flatRows, logNotice, parseValue, readEvents, refusalOf, rolesFor, runBlocked,
  setupPayload, STALE_REASON_TEXT, swapParts,
} from "../src/pages/cfdMeshSetup.ts";

const faces = { candidate_digest: "sha256:c", solids: [
  { part_id: "body", units: "mm", faces: [{ id: "b1", type: "PLANE", area: 10, center: [0, 0, 0] }] },
  { part_id: "box", units: "mm", faces: [{ id: "e1", type: "PLANE", area: 100, center: [0, 0, 0] }, { id: "e2", type: "PLANE", area: 100, center: [1, 0, 0] },
    { id: "e3", type: "CYLINDER", area: 50, center: [0.5, 0, 0] }] },
] };
const schema = {
  settings: { surfaceLevel: { dictionary: "snappyHexMeshDict", default: [2, 2], unit: "level", kind: "int2", domain: "each >= 0" },
    includedAngle: { dictionary: "surfaceFeatureExtractDict", default: 150, unit: "degrees", kind: "real", domain: "0 to 180" } },
  limits: { cell_limit: { default: null, minimum: 1, maximum: null, unit: "cells", integer: true } },
  bands: { volume_relative: { default: 0.01, unit: "relative error", domain: "0 to 1" } },
  locationInMesh: { unit: "m", domain: "inside" }, sources: ["chat", "default", "local_model", "user"], host_ceilings: {},
};

// proposal: larger part is the enclosure; every face a wall of its part
const draft = draftFrom(faces, schema, null);
assert.equal(draft.enclosureId, "box"); assert.equal(draft.solidId, "body");
assert.deepEqual(draft.roles, { b1: "solid_wall", e1: "enclosure_wall", e2: "enclosure_wall", e3: "enclosure_wall" });
assert.deepEqual(rolesFor("body", draft), ["inlet", "outlet", "solid_wall"]);
assert.deepEqual(rolesFor("box", draft), ["inlet", "outlet", "enclosure_wall"]);
assert.equal(draft.settings.surfaceLevel.source, "default");

// typed values: empty = default (not sent), typed = user
const edited = { ...draft, roles: { ...draft.roles, e1: "inlet", e2: "outlet" },
  settings: { ...draft.settings, surfaceLevel: { text: "3 3", source: "user" } }, location: { text: "0.1, 0, 0", source: "user" } };
const body = setupPayload(edited, faces, schema);
assert.deepEqual(body.mapping.inlet, { name: "inlet", faces: ["e1"] });
assert.deepEqual(body.mapping.enclosure_wall.faces, ["e3"]);
assert.deepEqual(body.settings, { values: { surfaceLevel: [3, 3] }, sources: { surfaceLevel: "user" } });
assert.deepEqual(body.limits, { values: {}, sources: {} });
assert.deepEqual(body.location, { point: [0.1, 0, 0], source: "user" });
// a malformed value goes to the server as typed, so its refusal names the setting
assert.equal(parseValue("3", "int2"), "3");
assert.equal(parseValue("abc", "real"), "abc");

// a saved setup keeps its sources; a stale one is not reused for the mapping
const saved = { mapping: { candidate_digest: "sha256:c", enclosure_id: "box", solid_id: "body",
  inlet: { name: "in", faces: ["e1"] }, outlet: { name: "out", faces: ["e2"] }, enclosure_wall: { name: "w", faces: ["e3"] }, solid_wall: { name: "b", faces: ["b1"] } },
  settings: { values: { includedAngle: 120 }, sources: { includedAngle: "chat" } }, limits: { values: {}, sources: {} },
  bands: { values: {}, sources: {} }, location: { point: null, source: "default" }, stale: false };
const reread = draftFrom(faces, schema, saved);
assert.equal(reread.roles.e1, "inlet"); assert.equal(reread.names.inlet, "in");
assert.deepEqual(reread.settings.includedAngle, { text: "120", source: "chat" });
assert.equal(setupPayload(reread, faces, schema).settings.sources.includedAngle, "chat");
const stale = draftFrom(faces, schema, { ...saved, stale: true });
assert.equal(stale.roles.e1, "enclosure_wall");
// names do not depend on the geometry: a stale mapping keeps them
assert.deepEqual(stale.names, { inlet: "in", outlet: "out", enclosure_wall: "w", solid_wall: "b" });

// swapping parts resets every face to its part's wall
const swapped = swapParts(edited, faces);
assert.equal(swapped.enclosureId, "body"); assert.equal(swapped.roles.e1, "solid_wall");
assert.ok(STALE_REASON_TEXT.geometry_changed);

// client-side checks name the role before the server's request validation would refuse it
assert.deepEqual(draftProblems(draft).map((item) => item.role), ["inlet", "outlet"]);
assert.match(draftProblems(draft)[0].text, /^Inlet has no faces/);
assert.deepEqual(draftProblems({ ...edited, names: { ...edited.names, inlet: "my inlet", outlet: "" } }).map((item) => item.text), [
  'Inlet patch name "my inlet" must start with a letter and use only letters, digits and _.',
  "Outlet patch name must start with a letter and use only letters, digits and _.",
]);
assert.deepEqual(draftProblems({ ...edited, roles: { ...edited.roles, e3: "outlet" } }).map((item) => item.role), ["enclosure_wall"]);
assert.deepEqual(draftProblems(edited), []);
assert.deepEqual(draftProblems(reread), []);

// refusals: FastAPI's list-shaped detail names the role; the backend's own shape keeps its text and the faces it names
const listRefusal = refusalOf({ detail: [
  { loc: ["body", "mapping", "inlet", "faces"], msg: "List should have at least 1 item after validation, not 0" },
  { loc: ["body", "mapping", "outlet", "name"], msg: "String should match pattern '^[A-Za-z][A-Za-z0-9_]*$'" },
  { loc: ["body", "expected_revision"], msg: "Field required" }] }, "Refused");
assert.equal(listRefusal.text, "Inlet faces: List should have at least 1 item after validation, not 0; "
  + "Outlet name: String should match pattern '^[A-Za-z][A-Za-z0-9_]*$'; expected_revision: Field required");
assert.deepEqual(listRefusal.roles, ["inlet", "outlet"]);
const faceRefusal = refusalOf({ detail: { code: "missing_assignment", identities: ["abcdef0123456789", "e2"], message: "Every source face needs a patch" } }, "Refused");
assert.equal(faceRefusal.text, `Every source face needs a patch (${faceLabel("abcdef0123456789")}, e2)`);
assert.equal(faceLabel("abcdef0123456789"), "abcdef012345");
// faces of one part stay distinguishable: the label keeps the part and the start of the hash, not a shared prefix
assert.equal(faceLabel("tube_run_1:face:30d8308021d69dd3e762"), "tube_run_1:30d83080");
assert.notEqual(faceLabel("tube_run_1:face:30d8308021d69dd3e762"), faceLabel("tube_run_1:face:353b9aef320277852a12"));
assert.deepEqual(faceRefusal.faces, ["abcdef0123456789", "e2"]);
assert.equal(refusalOf({ detail: { code: "SETTING_OUT_OF_RANGE", field: "includedAngle", message: "must be 0 to 180" } }, "x").text, "must be 0 to 180 (includedAngle)");
assert.equal(refusalOf({ detail: { code: "revision_changed", message: "Component changed; reload." } }, "x").code, "revision_changed");
assert.equal(refusalOf(new Error("network down"), "x").text, "network down");
assert.equal(refusalOf({ detail: [] }, "fallback").text, "fallback");

// dirty: the reread setup is clean; a typed value, a role, a name or a reverted-but-resourced value is not
assert.equal(draftDiffers(reread, reread, faces, schema), false);
assert.equal(draftDiffers({ ...reread, roles: { e3: "enclosure_wall", e2: "outlet", e1: "inlet", b1: "solid_wall" } }, reread, faces, schema), false);
assert.equal(draftDiffers({ ...reread, settings: { ...reread.settings, surfaceLevel: { text: "3 3", source: "user" } } }, reread, faces, schema), true);
assert.equal(draftDiffers({ ...reread, names: { ...reread.names, inlet: "in2" } }, reread, faces, schema), true);
assert.equal(draftDiffers({ ...reread, settings: { ...reread.settings, includedAngle: { text: "120", source: "user" } } }, reread, faces, schema), true);
assert.equal(runBlocked(saved, false, false), null);
assert.match(runBlocked(saved, true, false), /^Unsaved changes/);
assert.match(runBlocked({ ...saved, stale: true }, false, false), /stale/);
assert.match(runBlocked(null, false, false), /Save a mesh setup first/);

// logs: page by cursor until an empty page; a truncated run says its log ends early
const pages = { 0: [1, 2], 2: [3], 3: [] };
const reads = [];
const log = await readEvents(async (cursor) => { reads.push(cursor); const seqs = pages[cursor];
  return { run_id: "r", state: "finished", live: false, cursor: seqs.at(-1) ?? cursor,
    events: seqs.map((seq) => ({ seq, kind: "log", emitted_at: "", stream: "openfoam_checkmesh", line: `line ${seq}` })) }; }, 0);
assert.deepEqual(reads, [0, 2, 3]);
assert.deepEqual(log, { lines: ["openfoam_checkmesh: line 1", "openfoam_checkmesh: line 2", "openfoam_checkmesh: line 3"], cursor: 3, live: false, complete: true });
const capped = await readEvents(async (cursor) => ({ run_id: "r", state: "running", live: true, cursor: cursor + 1,
  events: [{ seq: cursor + 1, kind: "residual", iteration: cursor + 1 }] }), 5, 2);
assert.deepEqual(capped, { lines: ["iteration 6", "iteration 7"], cursor: 7, live: true, complete: false });
assert.match(logNotice({ events_truncated: true }), /ends early/);
assert.equal(logNotice({ events_truncated: false }), null);

// run evidence flattens to readable rows, lists of records indexed
assert.deepEqual(flatRows({ point: [0.1, 0, 0], origin: "automatic", tool_runs: [{ tool: "a", usage: { wall: 1 } }], empty: {}, none: null }), [
  ["point", "0.1, 0, 0"], ["origin", "automatic"], ["tool_runs[0].tool", "a"], ["tool_runs[0].usage.wall", "1"], ["empty", "none"], ["none", "none"]]);

const panel = fs.readFileSync(new URL("../src/pages/CfdMeshPanel.tsx", import.meta.url), "utf8");
for (const label of ["Face roles", "Mesh settings", "Run limits", "Mesh reading bands", "Inside point", "Save mesh setup", "Run mesh", "Mesh runs of the saved setup", "Mesh per CFD run",
  "Mesh run evidence", "getComponentMeshRun", "Unsaved changes", "Reload", "is-refused", "units_provenance"]) {
  assert.ok(panel.includes(label), label);
}
const page = fs.readFileSync(new URL("../src/pages/DesignProject.tsx", import.meta.url), "utf8");
assert.match(page, /<CfdMeshPanel key=\{/, "the panel remounts per component");
console.log("478 mesh setup ok");
