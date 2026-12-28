import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const cards = readFileSync(new URL("../src/components/ai/WorkspaceActionCards.tsx", import.meta.url), "utf8");
const sidecar = readFileSync(new URL("../src/components/ai/useJarvisSidecar.tsx", import.meta.url), "utf8");
const api = readFileSync(new URL("../src/api/workspaceActions.ts", import.meta.url), "utf8");

for (const state of ["read_from_sketch", "assumed", "unreadable", "user_corrected"]) {
  assert.match(cards, new RegExp(state), `dimension provenance ${state} is visible`);
  assert.match(api, new RegExp(state), `dimension provenance ${state} has a typed contract`);
}
assert.match(cards, /shown\.preview_url/, "the stored incomplete diagram is shown");
assert.match(cards, /missing\.length/, "required unreadable dimensions block controls");
assert.match(cards, /Conferma revisione/, "confirmation names the displayed revision");
assert.match(cards, /option value="cad"/);
assert.match(cards, /option value="process"/);
assert.match(cards, /shown\.confirmed_destination !== destination/, "handoff needs the chosen confirmation");
assert.match(cards, /correctPaperSketch\(shown, dim\.key/, "correction carries the displayed revision");
assert.match(cards, /dismissPaperSketch\(shown\)/, "operator can dismiss an active paper sketch");
assert.match(cards, /Base Process:/, "process target base is shown before confirmation");
assert.match(cards, /processBase\.draftId/, "existing process draft id is displayed");
assert.match(cards, /processBase\.revision/, "process base revision is displayed");
assert.match(cards, /refreshProcessBase\(\)/, "process base is refreshed on conflict");
assert.match(cards, /processRevision/, "process base tracks surface revision changes");
assert.match(
  cards,
  /aria-label="Destinazione schizzo"[\s\S]*disabled=\{busy \|\| Boolean\(shown\.confirmed_destination\) \|\| shown\.handoff_state !== "idle"\}/,
  "destination selection is locked once confirmed or while busy"
);
assert.match(api, /dismissPaperSketch/, "dismiss endpoint has a typed client");
assert.match(api, /revision: sketch\.revision/g);
assert.match(sidecar, /paperSketch=\{interaction\.paper_sketch\}/, "chat displays the interpretation in its turn");
assert.doesNotMatch(cards, /dangerouslySetInnerHTML/, "the diagram is never injected as markup");

assert.match(cards, /destination === "process" && shown\.process_preview_url \? shown\.process_preview_url : shown\.preview_url/, "the preview follows the destination");
assert.match(cards, /<PaperSketchContents sketch=\{shown\} destination=\{destination\} \/>/, "everything to be built is listed before confirmation");
for (const listed of [/sketch\.parts\.map/, /sketch\.cad_connections\.map/, /sketch\.units\.map/, /sketch\.connections\.map/, /sketch\.endpoints\.map/]) {
  assert.match(cards, listed);
}
assert.equal(cards.match(/\?\? dim\.unit \?\? "mm"/g)?.length, 2, "a correction starts from the unit that was read");

console.log("511 paper sketch chat frontend checks passed");
