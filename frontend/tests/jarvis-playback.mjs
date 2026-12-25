// «Fammi vedere»: what Jarvis changed is played back one box at a time, and the chat stays off the boxes.
import assert from "node:assert/strict";
import { build } from "esbuild";
import { clearOf } from "../src/components/bubu/bubblePlacement.ts";

const { outputFiles } = await build({ entryPoints: ["src/app/jarvisPlayback.ts"], bundle: true, write: false, format: "esm", platform: "neutral", define: { "import.meta.env": "{}" } });
const { playbackFrames, framePace, followedScreen, mayFollow, objectTarget, fieldTarget } = await import(`data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`);

const q = (value, unit) => ({ si: value, value, unit });
const pump = { id: "u1", kind: "unit", type: "Pump", tag: "P-1", x: 0, y: 0, mode: "outlet_pressure", params: { outlet_pressure: q(3, "bar"), efficiency: q(75, "percent") } };
const feed = { id: "s1", kind: "stream", type: "MaterialStream", tag: "FEED", x: -100, y: 0, source: null, target: { unit: "u1", port: 0 },
  spec: { pressure: q(1, "bar"), composition: { Water: 1 }, composition_basis: "mass" } };
const draft = (objects, more = {}) => ({ draft_id: "d", revision: "2:b", compounds: ["Water"], property_package: "Steam", objects, findings: [], results: { state: "none" }, proposals: [], ...more });

// From nothing: the fluid first, then the units, then what enters; the last frame is the saved flowsheet.
const whole = draft([feed, pump]);
const first = playbackFrames(null, whole);
assert.deepEqual(first.map((f) => f.target), [fieldTarget("compounds"), fieldTarget("property_package"), objectTarget("u1"), // a new unit comes with its way of working
  fieldTarget("outlet_pressure"), fieldTarget("efficiency"), objectTarget("s1"), fieldTarget("pressure"), fieldTarget("composition")]);
assert.equal(first[0].setup, true);
const last = first.at(-1).draft;
assert.deepEqual(Object.fromEntries(last.objects.map((o) => [o.id, { ...o }])).u1.params, pump.params);
assert.deepEqual(last.objects.find((o) => o.id === "s1").spec.composition, { Water: 1 });
assert.ok(first.every((f) => f.draft.objects.every((o) => o.kind === "unit" || !o.target || f.draft.objects.some((u) => u.id === o.target.unit))), "a stream never points at a unit not drawn yet");

// One value changed: one step, on that box, with the new value in words; the old value stays until then.
const changed = draft([feed, { ...pump, params: { ...pump.params, outlet_pressure: q(4, "bar") } }], { revision: "3:c" });
const one = playbackFrames(whole, changed);
assert.deepEqual(one.map((f) => [f.target, f.label, f.selectedId, f.setup]), [[fieldTarget("outlet_pressure"), "4 bar", "u1", false]]);

// Something removed is shown going; nothing changed is nothing to show.
assert.equal(playbackFrames(whole, draft([pump], { revision: "4:d" }))[0].draft.objects.length, 1);
assert.deepEqual(playbackFrames(whole, { ...whole, revision: "5:e" }), []);

assert.ok(framePace(1) <= 900 && framePace(1000) >= 160);
assert.equal(followedScreen(["flowsheet"], null), "/design/process");
assert.equal(followedScreen(["flowsheet"], "decisions"), "/memory/project-basis", "the page of the last change wins");
assert.equal(followedScreen(["code"], null), null);

// The chat moves beside the inspector, and stays where it is when there is no room beside it.
const size = { width: 360, height: 500 };
assert.deepEqual(clearOf({ left: 1068, top: 290 }, size, [{ left: 1110, top: 130, width: 300, height: 760 }]), { left: 738, top: 290 });
assert.deepEqual(clearOf({ left: 100, top: 290 }, size, [{ left: 1110, top: 130, width: 300, height: 760 }]), { left: 100, top: 290 });
assert.deepEqual(clearOf({ left: 12, top: 290 }, size, [{ left: 0, top: 0, width: 400, height: 800 }]), { left: 12, top: 290 });
console.log("jarvis playback: ok");

// The page of the work wins over the page where it is noted down.
assert.equal(followedScreen(["write_down", "materials"], null), "/design/project?stage=materials");
assert.equal(followedScreen(["write_down"], null), "/memory/project-basis");

// On an ordinary page only what changed is pointed at, and an empty box that appeared is no news.
const { changedBoxes } = await import("../src/app/jarvisFills.ts");
const box = (key, value) => ({ key, value, label: value });
assert.deepEqual(changedBoxes([box("a", "1"), box("b", "2"), box("c", "3")], [box("a", "1"), box("b", "5"), box("c", ""), box("d", "new"), box("e", "")]).map((item) => item.key), ["b", "c", "d"]);

// Whoever goes elsewhere while Jarvis works is not taken back.
const costs = "/design/project?stage=costs", cards = "/design/project?stage=materials";
assert.equal(mayFollow(costs, [], "/runs"), true);
assert.equal(mayFollow(costs, [costs], "/runs"), false);
assert.equal(mayFollow(costs, [cards], "/design/project?project=p&stage=materials"), true, "the work moved on, the user was watching");
assert.equal(mayFollow(costs, [cards], "/runs"), false);
