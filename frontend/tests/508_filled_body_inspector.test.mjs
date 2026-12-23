// Spec 508: filled bodies in the Design feature inspector. Runs the exported helpers of the real component module.
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import ts from "typescript";
const read = (path) => fs.readFileSync(new URL(path, import.meta.url), "utf8");
const inspector = read("../src/pages/DesignFeatureInspector.tsx");
const api = read("../src/api/designProject.ts");
const pkg = read("../package.json");

const js = ts.transpileModule(inspector, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } }).outputText;
const module_ = { exports: {} };
vm.runInNewContext(js, { module: module_, exports: module_.exports, require: () => ({}) });
const { featureDraftProblem, toSequence, draftNoteAfterRemoval } = module_.exports;
const plain = (value) => JSON.parse(JSON.stringify(value));

const body = (params = {}, extra = {}) => ({
  feature_id: "body_1", enabled: true, kind: "filled_body", created_by: "user",
  params: { label: "Body 1", shape: "cylinder", diameter: "10", length: "300", ...params },
  frame: { origin: [0, 0, 0], direction: [1, 0, 0] }, ...extra
});

// The client ranges are the server's, and label and shape are not asked to be numbers.
assert.equal(featureDraftProblem([body()]), null);
assert.equal(featureDraftProblem([body({ shape: "box", size_x: "0.1", size_y: "100000", size_z: "5" })]), null);
assert.equal(featureDraftProblem([body({ shape: "sphere" })]), null);
assert.equal(featureDraftProblem([body({ label: "12", length: { $param: "len" } })]), null);
for (const bad of ["0.05", "100001", "-1"]) assert.match(featureDraftProblem([body({ diameter: bad })]), /Diameter must be between 0\.1 and 100000 mm/);
assert.match(featureDraftProblem([body({ length: "" })]), /Length must be a finite number/);
for (const label of ["", "   ", "x".repeat(61), "a\nb", "a b"]) assert.match(featureDraftProblem([body({ label })]), /Label must be 1 to 60 printable characters/);
assert.match(featureDraftProblem([body({ shape: "cone" })]), /Shape must be box, cylinder or sphere/);
assert.match(featureDraftProblem([body({}, { pose: ["0", "0", "0", "0", "0", "0"] })]), /direction must not be zero/);
assert.match(featureDraftProblem([body({}, { pose: ["0", "", "0", "1", "0", "0"] })]), /must be finite numbers/);

// toSequence: dimensions become numbers, label and shape stay strings, provenance and the draft note are written.
const sent = plain(toSequence(null, [body({ label: "12" }, { pose: ["1", "2", "3", "1", "0", "1"] })], "Chat sketch"));
assert.deepEqual(sent.features[0].params, { label: "12", shape: "cylinder", diameter: 10, length: 300 });
assert.deepEqual(sent.features[0].frame, { origin: [1, 2, 3], direction: [1, 0, 1] });
assert.equal(sent.features[0].created_by, "user");
assert.equal(sent.draft_note, "Chat sketch");
assert.ok(!("pose" in sent.features[0]));
assert.ok(!("draft_note" in toSequence(null, [body()], null)));

// The draft note leaves with the last body it came with, not with one the user added.
const chat = body({}, { feature_id: "chat", created_by: "assistant" });
const unknown = body({}, { feature_id: "unknown", created_by: undefined });
assert.equal(draftNoteAfterRemoval("note", chat, [body()]), null);
assert.equal(draftNoteAfterRemoval("note", chat, [unknown, body()]), "note");
assert.equal(draftNoteAfterRemoval("note", body(), [chat]), "note");
assert.equal(draftNoteAfterRemoval("note", chat, []), null);

// Visible controls, badges, units and the full direction vector.
assert.match(inspector, />Add filled body</);
assert.match(inspector, /user: "You", assistant: "Assistant"/);
assert.match(inspector, />Draft<\/span> \{draftNote\}/);
assert.match(inspector, /\{BODY_LABELS\[key\]\} \(mm\)/);
for (const label of ["Position X (mm)", "Position Y (mm)", "Position Z (mm)", "Direction X", "Direction Y", "Direction Z"]) assert.ok(inspector.includes(`"${label}"`), label);
for (const shape of ["box", "cylinder", "sphere"]) assert.match(inspector, new RegExp(`${shape}: \\{`));
assert.match(inspector, /box local z is global z projected perpendicular to it/);
assert.match(inspector, /disabled bodies and parameter links of an earlier sequence do not come back/);
assert.match(api, /"serpentine" \| "filled_body"/);
assert.match(api, /created_by\?: "user" \| "assistant" \| null/);
assert.match(pkg, /npm run test:508/);
assert.match(pkg, /"test:508": "node tests\/508_filled_body_inspector\.test\.mjs"/);
