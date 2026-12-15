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
const mod = { exports: {} };
const code = ts.transpileModule(read("src/components/ActivityPanel.tsx"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
new Function("require", "module", "exports", code)(
  (name) => (name === "../api/coding" ? {} : require(name)),
  mod,
  mod.exports
);
const { CAUSE_CLASS_LABELS, CauseClassBadge } = mod.exports;

assert.deepEqual(CAUSE_CLASS_LABELS, {
  result: "Risultato",
  computation: "Errore di calcolo",
  user_stopped: "Fermata dall'utente",
  undetermined: "Causa non determinata",
  running: "In corso",
});
const html = renderToStaticMarkup(React.createElement(CauseClassBadge, { causeClass: "computation", reason: "mesh non valida" }));
assert.match(html, /data-cause-class="computation"/);
assert.match(html, /title="mesh non valida"/);
assert.match(html, />Errore di calcolo</);

const panel = read("src/components/ActivityPanel.tsx");
assert.match(panel, /<CauseClassBadge causeClass=\{item\.cause_class\} reason=\{item\.cause_reason\}/);
assert.match(panel, /<CauseClassBadge causeClass=\{report\.cause_class\}/);

const review = read("src/stages/ReviewStage.tsx");
assert.match(review, /startsWith\(RUN_REF_PREFIX\)/);
assert.match(review, /"simulation_run:"/);
assert.match(review, /Esecuzione di origine/);
assert.match(review, /Resoconto non più disponibile/);
assert.match(review, /readSimulationReport\(workspaceId, run\.kind, run\.runId\)/);
assert.match(review, /data-source-run=\{sourceRef\}/);
assert.match(review, /setMessage\(error instanceof Error \? error\.message/);

const coding = read("src/api/coding.ts");
assert.match(coding, /cause_class: SimulationCauseClass;/);
assert.match(coding, /cause_reason: string;/);
console.log("489 evidence-linked lessons frontend: ok");
