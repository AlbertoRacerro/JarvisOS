// Spec 478: the Mesh node maps faces explicitly and sends every typed native value with its source.
import assert from "node:assert/strict";
import fs from "node:fs";
import { draftFrom, parseValue, refusalText, rolesFor, setupPayload, STALE_REASON_TEXT, swapParts } from "../src/pages/cfdMeshSetup.ts";

const faces = { candidate_digest: "sha256:c", solids: [
  { part_id: "body", units: "mm", faces: [{ id: "b1", type: "PLANE", area: 10, center: [0, 0, 0] }] },
  { part_id: "box", units: "mm", faces: [{ id: "e1", type: "PLANE", area: 100, center: [0, 0, 0] }, { id: "e2", type: "PLANE", area: 100, center: [1, 0, 0] }] },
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
assert.deepEqual(draft.roles, { b1: "solid_wall", e1: "enclosure_wall", e2: "enclosure_wall" });
assert.deepEqual(rolesFor("body", draft), ["solid_wall"]);
assert.deepEqual(rolesFor("box", draft), ["inlet", "outlet", "enclosure_wall"]);
assert.equal(draft.settings.surfaceLevel.source, "default");

// typed values: empty = default (not sent), typed = user
const edited = { ...draft, roles: { ...draft.roles, e1: "inlet", e2: "outlet" },
  settings: { ...draft.settings, surfaceLevel: { text: "3 3", source: "user" } }, location: { text: "0.1, 0, 0", source: "user" } };
const body = setupPayload(edited, faces, schema);
assert.deepEqual(body.mapping.inlet, { name: "inlet", faces: ["e1"] });
assert.deepEqual(body.mapping.enclosure_wall.faces, []);
assert.deepEqual(body.settings, { values: { surfaceLevel: [3, 3] }, sources: { surfaceLevel: "user" } });
assert.deepEqual(body.limits, { values: {}, sources: {} });
assert.deepEqual(body.location, { point: [0.1, 0, 0], source: "user" });
// a malformed value goes to the server as typed, so its refusal names the setting
assert.equal(parseValue("3", "int2"), "3");
assert.equal(parseValue("abc", "real"), "abc");

// a saved setup keeps its sources; a stale one is not reused for the mapping
const saved = { mapping: { candidate_digest: "sha256:c", enclosure_id: "box", solid_id: "body",
  inlet: { name: "in", faces: ["e1"] }, outlet: { name: "out", faces: ["e2"] }, enclosure_wall: { name: "w", faces: [] }, solid_wall: { name: "b", faces: ["b1"] } },
  settings: { values: { includedAngle: 120 }, sources: { includedAngle: "chat" } }, limits: { values: {}, sources: {} },
  bands: { values: {}, sources: {} }, location: { point: null, source: "default" }, stale: false };
const reread = draftFrom(faces, schema, saved);
assert.equal(reread.roles.e1, "inlet"); assert.equal(reread.names.inlet, "in");
assert.deepEqual(reread.settings.includedAngle, { text: "120", source: "chat" });
assert.equal(setupPayload(reread, faces, schema).settings.sources.includedAngle, "chat");
assert.equal(draftFrom(faces, schema, { ...saved, stale: true }).roles.e1, "enclosure_wall");

// swapping parts resets every face to its part's wall
const swapped = swapParts(edited, faces);
assert.equal(swapped.enclosureId, "body"); assert.equal(swapped.roles.e1, "solid_wall");
assert.ok(STALE_REASON_TEXT.geometry_changed);

// a request-shape refusal (no face on a role) names each refused field instead of a bare "Refused"
const shapeRefusal = Object.assign(new Error("Refused"), { detail: [
  { loc: ["body", "mapping", "inlet", "faces"], msg: "Tuple should have at least 1 item after validation, not 0" },
  { loc: ["body", "mapping", "outlet", "faces"], msg: "Tuple should have at least 1 item after validation, not 0" }] });
assert.equal(refusalText(shapeRefusal, "x"), "mapping.inlet.faces: Tuple should have at least 1 item after validation, not 0; "
  + "mapping.outlet.faces: Tuple should have at least 1 item after validation, not 0");
assert.equal(refusalText(Object.assign(new Error("includedAngle: out of domain"), { detail: { field: "includedAngle" } }), "x"), "includedAngle: out of domain");
assert.equal(refusalText("nope", "fallback"), "fallback");

assert.ok(fs.readFileSync(new URL("../src/pages/CfdMeshPanel.tsx", import.meta.url), "utf8").includes("setSaveError(refusalText(cause"));
const panelSource = fs.readFileSync(new URL("../src/pages/CfdMeshPanel.tsx", import.meta.url), "utf8");
// the inspector breaks words anywhere; the mesh tables keep whole words and scroll sideways
assert.ok(panelSource.includes('overflowX: "auto", overflowWrap: "normal"') && panelSource.split("<div style={TABLE_SCROLL}><table").length === 4);
// the face type is the kernel's surface type without its enum prefix (GeomType.PLANE -> plane)
assert.ok(panelSource.includes('readableProse(face.type.replace(/^GeomType\\./, ""))'));
// Logs follows the events cursor page by page, not only the first page
assert.ok(/for \(let cursor = 0; ;\)[\s\S]*getComponentCfdRunEvents\([^)]*cursor\)[\s\S]*cursor = page\.cursor;/.test(panelSource));
assert.ok(panelSource.includes('event.line.replace(/\\r?\\n$/, "")'), "log lines keep no trailing newline");
const panel = fs.readFileSync(new URL("../src/pages/CfdMeshPanel.tsx", import.meta.url), "utf8");
for (const label of ["Face roles", "Mesh settings", "Run limits", "Mesh reading bands", "Inside point", "Save mesh setup", "Run mesh", "Mesh runs of the saved setup", "Mesh per CFD run"]) {
  assert.ok(panel.includes(label), label);
}
console.log("478 mesh setup ok");
