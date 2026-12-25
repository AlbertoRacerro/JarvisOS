import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const read = (relative) => readFileSync(path.join(root, relative), "utf8");

const api = read("src/api/processDraft.ts");
const panel = read("src/components/process/GroupDuplicatePanel.tsx");
const editor = read("src/stages/ProcessDraftEditor.tsx");
const pkg = JSON.parse(read("package.json"));

for (const pattern of [
  "export type GroupPort",
  "export type DraftGroup",
  "export type GroupUnitsOp",
  "export type UngroupUnitsOp",
  "export type ToggleGroupCollapsedOp",
  "export type DuplicateGroupOp",
  "groups?: Record<string, DraftGroup>",
]) {
  assert.ok(api.includes(pattern), `processDraft.ts missing: ${pattern}`);
}

for (const pattern of [
  "GroupDuplicatePanel",
  "Raggruppa in un nodo",
  "Duplica",
  "In serie",
  "In parallelo",
  "NumericInput",
  "parallelWiringCounts",
  "cascadeNodeCount",
  "2 * (branches + splitters - 1)",
  "groupedUnitIds.has(u.id)",
  "computeDuplicateBudget",
  "group_units",
  "ungroup_units",
  "toggle_group_collapsed",
  "duplicate_group",
  "MAX_DRAFT_OBJECTS",
]) {
  assert.ok(panel.includes(pattern), `GroupDuplicatePanel.tsx missing: ${pattern}`);
}

// The panel mutates only through the editor's onApply callback.
for (const method of ["POST", "PATCH", "PUT", "DELETE", "patchDraft"]) {
  assert.ok(
    !panel.includes(`"${method}"`) && !panel.includes(method === "patchDraft" ? method : `'${method}'`),
    `panel must not call ${method} itself`,
  );
}

for (const pattern of [
  "<GroupDuplicatePanel",
  "key={draft.draft_id}",
  "Gruppi e duplicazione",
  "collapsedByMember",
  'data-port="group-entry"',
  'data-port="group-exit"',
  "group-node-",
  "group-frame-",
  "onPointerDown={(e) => e.stopPropagation()}",
]) {
  assert.ok(editor.includes(pattern), `ProcessDraftEditor.tsx missing: ${pattern}`);
}

assert.equal(pkg.scripts?.["test:475"], "node tests/475-group-duplicate.mjs");
assert.ok(pkg.scripts?.build?.includes("npm run test:475"), "npm run build must include test:475");

console.log("475 group duplicate frontend conformance: PASS");
