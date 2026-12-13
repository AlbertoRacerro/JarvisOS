import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";

const root = path.resolve(import.meta.dirname, "..");
const read = (rel) => fs.readFileSync(path.join(root, rel), "utf8");

const cards = read("src/components/ai/WorkspaceActionCards.tsx");
assert.ok(cards.includes("CadSketchCard"), "WorkspaceActionCards must render CadSketchCard");
assert.ok(cards.includes("sketch.preview_url"), "CadSketchCard must render img src from sketch.preview_url");
assert.ok(cards.includes("Scarica STL"), "CadSketchCard must include Scarica STL link");
assert.ok(
  cards.includes("Salva come bozza in Design → CAD"),
  "CadSketchCard must include Salva come bozza in Design -> CAD button"
);
assert.ok(!cards.includes("dangerouslySetInnerHTML"), "WorkspaceActionCards must never inject raw SVG HTML");

const workbench = read("src/components/bluecad/BluecadWorkbench.tsx");
assert.ok(workbench.includes("status-draft"), "BluecadWorkbench must render Draft mark");
assert.ok(workbench.includes("Use as starting point"), "BluecadWorkbench must render Use as starting point button");
assert.ok(workbench.includes("Replace with…"), "BluecadWorkbench must render Replace with… button for placeholders");

const client = read("src/api/client.ts");
assert.ok(client.includes("/bluecad/sketches/"), "client.ts must expose bluecad sketch helpers");
assert.ok(client.includes("use-as-starting-point"), "client.ts must expose useBluecadDraftAsStartingPoint");
assert.ok(client.includes("replace-part"), "client.ts must expose replaceBluecadPart");

console.log("466-cad-draft-bodies frontend static assertions passed");
