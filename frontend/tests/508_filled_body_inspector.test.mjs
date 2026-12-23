// Spec 508: filled bodies in the Design feature inspector. Runs the exported helpers of the real component module.
import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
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

// The real component, mounted with minimal hooks: its handlers are used and the payload it sends is read back.
const jsxRuntime = createRequire(import.meta.url)("react/jsx-runtime");
async function mount(history) {
  const states = [];
  const sent = [];
  let cursor, queued, tree;
  let served = history;
  const react = {
    useState(initial) { const i = cursor++; if (!(i in states)) states[i] = initial; return [states[i], (next) => { states[i] = typeof next === "function" ? next(states[i]) : next; }]; },
    useRef(initial) { const i = cursor++; return (states[i] ??= { current: initial }); },
    useEffect(run, deps) { const i = cursor++; if (!states[i] || deps.some((dep, k) => dep !== states[i].deps[k])) queued.push(() => { states[i]?.cleanup?.(); states[i] = { deps, cleanup: run() }; }); }
  };
  const api = {
    getComponentFeatureHistory: async () => served,
    putComponentFeatureHistory: async (_project, _version, _component, sequence) => {
      sent.push(plain(sequence));
      return (served = { ...served, persisted: true, revision: 1, sequence: plain(sequence) });
    }
  };
  const modules = { react, "react/jsx-runtime": jsxRuntime, "../api/designProject": api,
    "../app/designTargets": { designTarget: () => ({}) }, "../components/ui/NumericInput": { default: "NumericInput" } };
  const loaded = { exports: {} };
  vm.runInNewContext(js, { module: loaded, exports: loaded.exports, require: (name) => modules[name] });
  const props = { projectId: "p", versionId: "v", component: { id: "c", revision: 1, geometry_candidate_id: history.attached_candidate_id },
    draftRevision: null, onApplied: async () => {}, onMarkerChange: () => {} };
  const render = () => { cursor = 0; queued = []; tree = loaded.exports.default(props); queued.forEach((run) => run()); };
  const settle = async () => { for (let i = 0; i < 3; i += 1) { render(); await new Promise(setImmediate); } render(); };
  const nodes = (node) => Array.isArray(node) ? node.flatMap(nodes)
    : node === null || node === undefined || typeof node === "boolean" ? []
      : typeof node !== "object" ? [String(node)]
        : typeof node.type === "function" ? nodes(node.type(node.props)) : [node, ...nodes(node.props.children)];
  const textOf = (node) => nodes(node).filter((item) => typeof item === "string").join("");
  const all = (test) => nodes(tree).filter((item) => typeof item === "object" && test(item));
  const control = (id) => all((item) => item.props.id === id)[0];
  const act = async (change) => { change(); await settle(); };
  await settle();
  return {
    sent, control,
    text: () => textOf(tree),
    badges: () => all((item) => item.props.className === "design-project__reduced-status").map(textOf),
    items: () => all((item) => item.type === "li").length,
    click: (name) => act(() => all((item) => item.type === "button" && (textOf(item) === name || item.props["aria-label"] === name))[0].props.onClick()),
    type: (id, value) => act(() => { const { props: field } = control(id); if (field.onValueChange) field.onValueChange(value); else field.onChange({ target: { value } }); }),
    attach: (next) => act(() => { served = next; props.component = { ...props.component, revision: props.component.revision + 1, geometry_candidate_id: next.attached_candidate_id }; })
  };
}

const history = (features, extra = {}, sequence = {}) => ({
  component_id: "c", persisted: false, revision: null, candidate_id: "c1", attached_candidate_id: "c1", stale_against_attached_candidate: false,
  sequence: { schema_version: "feature_sequence_v1", parameters: [], features, ...sequence }, ...extra
});
const chatBody = body({ diameter: 10, length: 300 }, { feature_id: "chat", created_by: "assistant" });
const chatHistory = history([chatBody], {}, { draft_note: "Chat sketch" });

// The badge and every filled-body field render; a loaded draft note is kept and sent by Rebuild.
let ui = await mount(chatHistory);
assert.deepEqual(ui.badges(), ["Assistant"]);
assert.equal(ui.control("feature-chat-label").props.value, "Body 1");
assert.equal(ui.control("feature-chat-shape").props.value, "cylinder");
assert.equal(ui.control("feature-chat-diameter").props.value, "10");
assert.equal(ui.control("feature-chat-length").props.value, "300");
for (let i = 0; i < 6; i += 1) assert.ok(ui.control(`pose-chat-${i}`), `pose ${i}`);
assert.match(ui.text(), /Draft Chat sketch/);
assert.match(ui.text(), /Rebuild geometry replaces the whole earlier tube or bend history on this component/);
await ui.click("Rebuild geometry");
assert.equal(ui.sent[0].draft_note, "Chat sketch");

// Position and direction edits reach the feature.
ui = await mount(chatHistory);
await ui.type("pose-chat-0", "7");
await ui.type("pose-chat-5", "1");
assert.equal(ui.control("pose-chat-0").props.value, "7");
await ui.click("Rebuild geometry");
assert.deepEqual(ui.sent[0].features[0].frame, { origin: [7, 0, 0], direction: [1, 0, 1] });

// "Add filled body" adds one, marked as the user's; removing the last body the note came with drops the note.
ui = await mount(chatHistory);
await ui.click("Add filled body");
assert.equal(ui.items(), 2);
assert.deepEqual(ui.badges(), ["Assistant", "You"]);
await ui.click("Remove chat");
assert.doesNotMatch(ui.text(), /Chat sketch/);
await ui.click("Rebuild geometry");
assert.equal(ui.sent[0].features.length, 1);
assert.equal(ui.sent[0].features[0].created_by, "user");
assert.ok(!("draft_note" in ui.sent[0]));

// Unapplied edits keep their parameters, note and status when other geometry is attached.
const tube = { feature_id: "tube_run_1", enabled: true, kind: "tube_run", connect_to: null,
  params: { outer_d_mm: { $param: "outer_d_mm" }, wall_t_mm: 2, length_mm: 200 } };
const parameters = [{ name: "outer_d_mm", value: 20 }];
const hollow = history([tube], { persisted: true, revision: 1 }, { parameters });
const attachedBody = history([chatBody], { candidate_id: "c2", attached_candidate_id: "c2" }, { draft_note: "Chat sketch" });
ui = await mount(hollow);
await ui.type("feature-tube_run_1-length_mm", "250");
await ui.attach(attachedBody);
assert.match(ui.text(), /Feature history revision 1 · stale against the attached geometry/);
assert.match(ui.text(), /= outer_d_mm \(20\)/);
assert.doesNotMatch(ui.text(), /Chat sketch|Listed from the attached geometry/);
await ui.click("Rebuild geometry");
assert.deepEqual(ui.sent[0].parameters, parameters);
assert.equal(ui.sent[0].features[0].kind, "tube_run");
assert.ok(!("draft_note" in ui.sent[0]));

// Without unapplied edits the attached bodies replace the list.
ui = await mount(hollow);
await ui.attach(attachedBody);
assert.match(ui.text(), /Listed from the attached geometry/);
assert.ok(ui.control("feature-chat-diameter"));

// A list that was never saved does not go on claiming it started from what is attached now.
ui = await mount(chatHistory);
await ui.type("feature-chat-length", "200");
await ui.attach(history([tube], { candidate_id: "c3", attached_candidate_id: "c3" }, { parameters }));
assert.match(ui.text(), /The attached geometry changed after these edits began; rebuilding replaces it\./);

// Visible controls, badges, units and the full direction vector.
assert.match(inspector, />Add filled body</);
assert.match(inspector, /user: "You", assistant: "Assistant"/);
assert.match(inspector, />Draft<\/span> \{draftNote\}/);
assert.match(inspector, /\{BODY_LABELS\[key\]\} \(mm\)/);
for (const label of ["Position X (mm)", "Position Y (mm)", "Position Z (mm)", "Direction X", "Direction Y", "Direction Z"]) assert.ok(inspector.includes(`"${label}"`), label);
for (const shape of ["box", "cylinder", "sphere"]) assert.match(inspector, new RegExp(`${shape}: \\{`));
assert.match(inspector, /box local z is global z projected perpendicular to it/);
assert.match(inspector, /disabled bodies and parameter links of an earlier sequence do not come back\. Rebuild geometry replaces the whole earlier tube or bend history on this component/);
assert.match(api, /"serpentine" \| "filled_body"/);
assert.match(api, /created_by\?: "user" \| "assistant" \| null/);
assert.match(pkg, /npm run test:508/);
assert.match(pkg, /"test:508": "node tests\/508_filled_body_inspector\.test\.mjs"/);
