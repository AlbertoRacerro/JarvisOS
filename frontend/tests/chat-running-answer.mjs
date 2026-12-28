import assert from "node:assert/strict";
import fs from "node:fs";

import { runningTime, stepLine } from "../src/components/ai/chatPresentation.ts";
import { commandOf, matchingCommands } from "../src/components/ai/slashCommands.ts";

assert.equal(runningTime(59.9), "59 s");
assert.equal(runningTime(125), "2 min 05 s");
assert.equal(stepLine({ label: "Leggo", status: "running", detail: "git log" }), "▸ Leggo: git log");
assert.equal(stepLine({ label: "Leggo", status: "failed" }), "✕ Leggo");

assert.deepEqual(matchingCommands("/co").map((item) => item.name), ["/compact"]);
assert.equal(matchingCommands("/").length, 4);
assert.equal(matchingCommands("/compact i numeri").length, 0);
assert.equal(matchingCommands("ciao /co").length, 0);
assert.equal(commandOf("/compact tieni i numeri")?.name, "/compact");
assert.equal(commandOf("/Compress")?.name, "/compact");
assert.equal(commandOf("/ferma")?.acts, "stop");
assert.equal(commandOf("/ferma tutto"), null);
assert.equal(commandOf("/home/a/b"), null);

// The frame has fixed rows, and its last one is drawn whether the engine is writing or not.
const css = fs.readFileSync(new URL("../src/components/ai/JarvisSidecar.css", import.meta.url), "utf8");
const frame = fs.readFileSync(new URL("../src/components/ai/RunningAnswer.tsx", import.meta.url), "utf8");
assert.match(css, /\.jarvis-running \{[^}]*grid-template-rows: 22px 11rem 58px 24px/);
assert.doesNotMatch(frame, /engine \? <button/);
console.log("chat running answer checks passed");
