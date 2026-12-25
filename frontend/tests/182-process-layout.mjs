import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import {
  autoLayoutFlowsheet,
  boxesOverlap,
  findNonOverlappingSpot,
  FLOWSHEET_MARGIN_X,
  FLOWSHEET_MARGIN_Y,
  FLOWSHEET_UNIT_H,
  FLOWSHEET_UNIT_W,
  resolveOverlaps,
} from "../src/components/process/useFlowsheetViewport.ts";

// Spec 182: the flowsheet canvas owns the central width; Setup and the inspector are temporary panels.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");
const editor = read("src/stages/ProcessDraftEditor.tsx");
const editorCss = read("src/stages/ProcessDraftEditor.css");
const resultsCss = read("src/components/process/RunResults.css");

const toolbar = editor.slice(editor.indexOf('<div className="draft-toolbar"'), editor.indexOf("{biologyOpen && <BiologyModelLibrary"));
// Toolbar: Run first, then Setup and the run status chip, plus the results state; what is seldom used is under "Altro".
const order = ["draft-run-button", "draft-setup-toggle", "<RunStateIndicator", 'data-testid="results-state"', "Modelli biologici…"];
order.reduce((at, needle) => {
  const next = toolbar.indexOf(needle);
  assert.ok(next > at, `toolbar must hold ${needle} after the previous control`);
  return next;
}, -1);
// The toolbar name must not collide with the "Process draft" select inside More controls.
assert.match(editor, /role="toolbar" aria-label="Azioni processo"/);
assert.match(toolbar, /aria-expanded=\{setupOpen\} aria-controls="draft-setup-drawer"/);
assert.match(toolbar, /setupOpen \? closeSetup\(\) : openSetup\(\)/, "Setup toggles open and closed from the toolbar");

// Canvas full width when nothing is selected: two columns only; the inspector column exists only with a selection.
assert.match(editorCss, /\.draft-body \{\n  display: grid;\n  grid-template-columns: 140px minmax\(0, 1fr\);\n/);
assert.match(editorCss, /\.draft-body--inspector \{ grid-template-columns: 140px minmax\(0, 1fr\) 300px; \}/);
assert.match(editorCss, /draft-body--wide-inspector[\s\S]*380px/);
assert.match(editor, /draft-body\$\{selected \? " draft-body--inspector" : ""\}/);
assert.match(editor, /\{selected \? \(\n\s*<aside className="draft-inspector" aria-label="Ispettore"/);
assert.doesNotMatch(editor, /draft-inspector__empty/, "no permanent empty inspector");
assert.doesNotMatch(editor, /Open setup \(species and thermodynamics\)/);

// Inspector closes and restores width: close button, Escape, background click; focus returns to the canvas.
assert.match(editor, /aria-label="Chiudi ispettore"[^>]*onClick=\{\(\) => setSelectedId\(null\)\}/);
assert.match(editor, /if \(click\) setSelectedId\(null\)/, "a click on the empty canvas deselects");
assert.match(editor, /event\.key !== "Escape"/);
assert.match(editor, /<div className="draft-editor" onKeyDown=\{onEditorKeyDown\}>/);
assert.match(editor, /wasInspectorOpen\.current && !inspectorOpen[\s\S]*svgRef\.current\?\.focus/);
assert.match(editor, /ref=\{viewport\.attach\}\n\s*tabIndex=\{-1\}/);

// Setup is an overlay drawer inside the canvas frame (zero width when closed), focus in on open, back on close.
const frame = editor.slice(editor.indexOf('<div className="draft-canvas-frame">'), editor.indexOf("<ContextMenu label=\"Orientamento unità\""));
assert.match(frame, /\{setupOpen && \(\n\s*<section id="draft-setup-drawer"/);
assert.match(resultsCss, /\.draft-setup-drawer \{ position: absolute;/);
assert.match(editor, /const closeSetup = \(\) => \{ setSetupOpen\(false\); setupToggleRef\.current\?\.focus/);
assert.match(editor, /setupRef\.current\?\.focus/);
// Proposals stay visible without a selection: they sit below the flowsheet box, outside the inspector.
assert.ok(editor.indexOf("<ProcessProposals workspaceId") > editor.indexOf('<div className="draft-below">'));
assert.ok(editor.indexOf('<div className="draft-below">') > editor.indexOf('<aside className="draft-inspector"'));

// Problem 2: Placed and auto-laid-out neighboring units have zero bounding-box overlap with positive clearance.
const placedBoxes = [];
for (const w of [FLOWSHEET_UNIT_W, 150, 175, 130, 160, 95, 140]) {
  const spot = findNonOverlappingSpot(placedBoxes, { w, h: FLOWSHEET_UNIT_H });
  const box = { x: spot.x, y: spot.y, w, h: FLOWSHEET_UNIT_H };
  for (const existing of placedBoxes) {
    assert.equal(
      boxesOverlap(box, existing, FLOWSHEET_MARGIN_X - 1, FLOWSHEET_MARGIN_Y - 1),
      false,
      `placed box ${JSON.stringify(box)} must not overlap ${JSON.stringify(existing)}`,
    );
  }
  placedBoxes.push(box);
}

// Overlapping saved positions are separated cleanly with positive clearance.
const overlappingNodes = [
  { id: "u1", kind: "unit", x: 100, y: 100, w: 150, h: FLOWSHEET_UNIT_H },
  { id: "u2", kind: "unit", x: 120, y: 105, w: 160, h: FLOWSHEET_UNIT_H },
  { id: "u3", kind: "unit", x: 100, y: 100, w: 120, h: FLOWSHEET_UNIT_H },
];
const nudged = resolveOverlaps(overlappingNodes, FLOWSHEET_MARGIN_X, FLOWSHEET_MARGIN_Y);
const nudgedBoxes = overlappingNodes.map((n) => ({ ...n, ...nudged[n.id] }));
for (let i = 0; i < nudgedBoxes.length; i += 1) {
  for (let j = i + 1; j < nudgedBoxes.length; j += 1) {
    assert.equal(
      boxesOverlap(nudgedBoxes[i], nudgedBoxes[j], FLOWSHEET_MARGIN_X - 1, FLOWSHEET_MARGIN_Y - 1),
      false,
      `nudged nodes ${nudgedBoxes[i].id} and ${nudgedBoxes[j].id} must have positive clearance`,
    );
  }
}

// Auto-layout arranges connected units left-to-right with zero overlap and positive clearance.
const autoPositions = autoLayoutFlowsheet(
  overlappingNodes,
  [{ sourceId: "u1", targetId: "u2" }, { sourceId: "u2", targetId: "u3" }],
  FLOWSHEET_MARGIN_X,
  FLOWSHEET_MARGIN_Y,
);
const autoBoxes = overlappingNodes.map((n) => ({ ...n, ...autoPositions[n.id] }));
assert.ok(autoBoxes[0].x < autoBoxes[1].x && autoBoxes[1].x < autoBoxes[2].x, "auto-layout orders connected units left-to-right");
for (let i = 0; i < autoBoxes.length; i += 1) {
  for (let j = i + 1; j < autoBoxes.length; j += 1) {
    assert.equal(
      boxesOverlap(autoBoxes[i], autoBoxes[j], FLOWSHEET_MARGIN_X - 1, FLOWSHEET_MARGIN_Y - 1),
      false,
      `auto-laid-out nodes ${autoBoxes[i].id} and ${autoBoxes[j].id} must not overlap`,
    );
  }
}

console.log("182 process layout: ok");
