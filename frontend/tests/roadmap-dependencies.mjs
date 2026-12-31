import fs from "node:fs";

import {
  availableDependencies,
  availableLinkTargets,
  dependencyRows,
  dependencyWaitingLine,
  linkRows,
  linkTargetsFromCollections,
  ROADMAP_LINK_REF_TYPES,
  WAITING_FOR_UNFINISHED_LINE
} from "../src/pages/roadmapDependencies.ts";

const page = fs.readFileSync(new URL("../src/pages/DevelopmentRoadmap.tsx", import.meta.url), "utf8");
const api = fs.readFileSync(new URL("../src/api/development.ts", import.meta.url), "utf8");
const logic = fs.readFileSync(new URL("../src/pages/roadmapDependencies.ts", import.meta.url), "utf8");

function check(condition, message) {
  if (!condition) throw new Error(message);
}
function equal(actual, expected, message) {
  check(JSON.stringify(actual) === JSON.stringify(expected), `${message}: got ${JSON.stringify(actual)}`);
}

// Dependencies: rows are titled, the unfinished line is one short line, and
// the add list offers only other, not-yet-linked work items.
const items = [
  { id: "item-a", title: "Alpha", status: "Planned" },
  { id: "item-b", title: "Beta", status: "Done" },
  { id: "item-c", title: "Gamma", status: "In progress" },
  { id: "item-d", title: "Delta", status: "Planned" }
];
const dependencies = [{ depends_on_item_id: "item-b" }, { depends_on_item_id: "item-c" }];
const rows = dependencyRows(items, dependencies);
equal(rows.map((row) => row.title), ["Beta", "Gamma"], "dependency rows must use titles");
equal(rows.map((row) => row.item?.status), ["Done", "In progress"], "dependency rows must carry status");
check(!rows.map((row) => row.title).join(" ").includes("item-b"), "dependency rows must not show raw ids");
equal(dependencyWaitingLine(rows), WAITING_FOR_UNFINISHED_LINE, "an unfinished dependency must produce the waiting line");
equal(dependencyWaitingLine(dependencyRows(items, [{ depends_on_item_id: "item-b" }])), null, "all dependencies finished must produce no waiting line");
equal(dependencyWaitingLine([]), null, "no dependencies must produce no waiting line");
equal(availableDependencies(items, "item-a", dependencies).map((item) => item.id), ["item-d"], "add list must exclude the item itself and existing dependencies");
const missingRows = dependencyRows(items, [{ depends_on_item_id: "missing-item" }]);
check(!missingRows[0].title.includes("missing-item"), "a missing dependency must not show its raw id");
check(dependencyWaitingLine(missingRows) !== null, "a missing dependency is not finished");

// Links: every backend ref type is offered, labelled by the target's own
// title, never by its raw id; numbers keep their unit.
equal(
  [...ROADMAP_LINK_REF_TYPES],
  ["requirement", "parameter", "model_spec", "simulation_run", "decision", "literature_entry"],
  "link types must match the backend ref types"
);
const targets = linkTargetsFromCollections({
  requirements: [{ id: "req-1", statement: "Must hold pressure" }],
  parameters: [
    { id: "param-1", name: "Vessel volume", symbol: "V" },
    { id: "param-2", name: "Flow rate", symbol: null }
  ],
  modelSpecs: [{ id: "model-1", title: "Pump model" }],
  simulationRuns: [
    { id: "run-1", run_label: "Baseline run" },
    { id: "run-2", run_label: null }
  ],
  decisions: [{ id: "dec-1", title: "Use steel" }],
  literatureEntries: [
    { id: "lit-1", statement: "Steel conducts heat", value_text: null, value_number: null, unit: null },
    { id: "lit-2", statement: null, value_text: null, value_number: 42, unit: "W/mK" },
    { id: "lit-3", statement: "", value_text: "", value_number: null, unit: null, source_title: "Handbook" }
  ]
});
equal(targets.map((target) => `${target.ref_type}:${target.label}`), [
  "requirement:Must hold pressure",
  "parameter:Vessel volume (V)",
  "parameter:Flow rate",
  "model_spec:Pump model",
  "simulation_run:Baseline run",
  "simulation_run:Unnamed run",
  "decision:Use steel",
  "literature_entry:Steel conducts heat",
  "literature_entry:42 W/mK",
  "literature_entry:Handbook"
], "link targets must be labelled by title, with units kept on numbers");
const linked = [{ id: "link-1", ref_type: "requirement", ref_id: "req-1" }];
equal(linkRows(linked, targets).map((row) => row.label), ["Must hold pressure"], "link rows must use target titles");
const missingLinks = linkRows([{ id: "link-2", ref_type: "requirement", ref_id: "missing-ref" }], targets);
check(!missingLinks[0].label.includes("missing-ref"), "a missing link target must not show its raw ref id");
equal(missingLinks[0].label, "not found in this workspace", "loaded missing link target must say not found");
const erroredLinks = linkRows([{ id: "link-3", ref_type: "requirement", ref_id: "missing-ref" }], [], { requirement: "error" });
equal(erroredLinks[0].label, "unavailable (failed to load)", "failed link target collection must not say not found");
const loadingLinks = linkRows([{ id: "link-4", ref_type: "requirement", ref_id: "missing-ref" }], [], { requirement: "loading" });
equal(loadingLinks[0].label, "loading…", "loading link target collection must not say not found");
equal(availableLinkTargets(targets, linked, "requirement"), [], "an already linked target must leave the add list");
equal(availableLinkTargets(targets, linked, "decision").map((target) => target.ref_id), ["dec-1"], "other link types must stay addable");
check(!logic.includes(".slice("), "roadmap dependency helpers must not slice lists");

// API client: the six backend calls with their exact paths and body fields.
for (const token of [
  "listRoadmapDependencies",
  "addRoadmapDependency",
  "removeRoadmapDependency",
  "listRoadmapLinks",
  "addRoadmapLink",
  "removeRoadmapLink",
  "/dependencies?workspace_id=",
  "/links?workspace_id=",
  "depends_on_item_id: dependsOnItemId",
  "ref_type: refType",
  "ref_id: refId",
  'actor: "operator"',
  "&actor=operator",
  'method: "DELETE"'
]) {
  check(api.includes(token), `development API must expose ${token}`);
}

// Page: both sections in the selected item detail, clickable dependencies,
// add-from-list-by-title, removes, empty words, and refusals next to controls.
for (const token of [
  "Dependencies",
  "Links",
  "Add dependency",
  "Remove dependency",
  "Add link",
  "Remove link",
  "Depends on",
  "Link type",
  "Link target",
  "setSelectedItemId(row.dependency.depends_on_item_id)",
  "selectedWaitingLine",
  "dependencyWaitingLine",
  "availableDependencies",
  "availableLinkTargets",
  "linkTargetsFromCollections",
  "dependencyAddError",
  "linkAddError",
  "listRoadmapDependencies",
  "listRoadmapLinks",
  "addRoadmapDependency",
  "addRoadmapLink",
  "removeRoadmapDependency",
  "removeRoadmapLink",
  'data-testid="roadmap-dependencies"',
  'data-testid="roadmap-links"'
]) {
  check(page.includes(token), `Development Roadmap must expose ${token}`);
}
check(page.split("<li>empty</li>").length - 1 === 2, "both empty lists must render the word empty in the list");
check(!page.includes("loadOrEmpty"), "link target loaders must not swallow errors with loadOrEmpty");
check(page.includes("if (mode !== \"timeline\" || !workspaceId) return;"), "calendar mode must not load full link-target libraries");
check(page.includes("activeItem.current"), "async dependency and link handlers must guard against selection races");
check(page.includes("dependenciesLoadErrorByItemId"), "dependency load failures must be separated from add errors");
check(page.includes("linksLoadErrorByItemId"), "link load failures must be separated from add errors");
check(page.includes("selectedLinkTargetError"), "link target load failures must be shown next to the target control");
check(!page.includes("{row.link.ref_id}"), "link rows must not render the raw ref id");
check(page.includes('role="alert"'), "backend refusals must be shown next to their control");

console.log("roadmap dependencies/links frontend contract: OK");
