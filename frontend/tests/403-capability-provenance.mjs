import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");
const require = createRequire(import.meta.url);

const panelSource = read("src/components/CapabilityProvenancePanel.tsx");
assert.ok(!panelSource.includes("useEffect("), "CapabilityProvenancePanel must not fetch on mount");

const module = { exports: {} };
const code = ts.transpileModule(panelSource, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
new Function("require", "module", "exports", code)(
  (name) => (name === "../api/coding" ? {} : require(name)),
  module,
  module.exports,
);

const { CapabilityProvenanceView } = module.exports;
const render = (props) =>
  renderToStaticMarkup(
    React.createElement(CapabilityProvenanceView, {
      queryText: "",
      onQueryChange: () => {},
      onSubmit: () => {},
      loading: false,
      error: null,
      result: null,
      ...props,
    }),
  );

const collapsed = render({});
for (const fragment of [
  "coding-provenance",
  "data-capability-provenance",
  "Traccia origine funzionalità",
  'aria-label="Cerca funzionalità o spec"',
  ">Traccia<",
]) {
  assert.ok(collapsed.includes(fragment), `collapsed view missing ${fragment}`);
}
assert.ok(!collapsed.includes("open=\"\""), "details must start collapsed");

const populated = render({
  queryText: "402",
  result: {
    query: "402",
    limit: 10,
    verdict: "present_and_registered",
    summary: "Capability '402' is implemented and registered in UI.",
    specs: [
      {
        spec_id: "402",
        status: "merged",
        prs: [240],
        title: "RUNTIME-ESTIMATE-1",
        dependencies: [],
        description: "Runtime estimate",
        spec_path: "docs/specs/402-runtime-estimate.md",
      },
    ],
    ui_matches: [
      { path: "frontend/src/components/Estimate.tsx", line: 12, excerpt: "export function Estimate", kind: "component" },
    ],
    backend_matches: [
      { path: "backend/app/modules/coding/estimate.py", line: 4, excerpt: "def estimate", kind: "backend_module" },
    ],
    git_status: "available",
    commits: [],
    last_change: {
      sha: "abcdef1234567890",
      short_sha: "abcdef1",
      date: "2026-12-01T10:00:00+00:00",
      subject: "feat: runtime estimate (#240)",
      pr_numbers: [240],
    },
  },
});

for (const fragment of [
  'data-provenance-verdict="present_and_registered"',
  "data-provenance-summary",
  "Capability &#x27;402&#x27; is implemented and registered in UI.",
  "abcdef1",
  "#240",
  "RUNTIME-ESTIMATE-1",
  "frontend/src/components/Estimate.tsx:12",
  "backend/app/modules/coding/estimate.py:4",
]) {
  assert.ok(populated.includes(fragment), `populated view missing ${fragment}`);
}

const workbenchSource = read("src/pages/CodingWorkbench.tsx");
assert.ok(workbenchSource.includes("<CapabilityProvenancePanel />"), "CodingWorkbench must render CapabilityProvenancePanel");

console.log("403-capability-provenance.mjs: ok");
