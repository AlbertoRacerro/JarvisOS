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
const module = { exports: {} };
const code = ts.transpileModule(read("src/components/ActivityPanel.tsx"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
new Function("require", "module", "exports", code)(
  (name) => (name === "../api/coding" ? {} : require(name)),
  module,
  module.exports
);
const { ActivityView, NO_DOWNLOADS } = module.exports;

assert.equal(NO_DOWNLOADS, "nessun download registrato");

const baseData = (downloads = []) => ({
  generated_at: "2026-11-18T12:00:00Z",
  running: downloads.filter((d) => d.state === "running").length,
  rows: [],
  groups: [],
  quota: { state: "ok", pools: [] },
  downloads,
  downloads_empty: NO_DOWNLOADS,
});

const now = Date.parse("2026-11-18T12:00:00Z");
const render = (downloads) =>
  renderToStaticMarkup(React.createElement(ActivityView, { data: baseData(downloads), now }));

// 1. Empty downloads section
const emptyHtml = render([]);
assert.ok(emptyHtml.includes("nessun download registrato"), "shows empty text when no downloads");
assert.ok(!emptyHtml.includes("<progress"), "no progress bar when no downloads");

// 2. Download rows with progress bar and state
const runningDownload = {
  key: "download:d-run",
  kind: "download",
  title: "Download di weights.gguf",
  runner: "motore locale",
  started_at: "2026-11-18T11:55:00Z",
  ended_at: null,
  state: "running",
  state_word: "in corso",
  progress: { done: 500, total: 1000, unit: "MB" },
  step: "sto scaricando",
  outcome: null,
  links: [],
};

const finishedDownload = {
  key: "download:d-fin",
  kind: "download",
  title: "Download di dataset.parquet",
  runner: "motore locale",
  started_at: "2026-11-18T11:40:00Z",
  ended_at: "2026-11-18T11:50:00Z",
  state: "done",
  state_word: "completato",
  progress: { done: 200, total: 200, unit: "MB" },
  step: null,
  outcome: "completato",
  links: [],
};

const filledHtml = render([runningDownload, finishedDownload]);
assert.ok(!filledHtml.includes("nessun download registrato"), "does not show empty text when downloads present");
assert.ok(filledHtml.includes("Download di weights.gguf"), "shows running download title");
assert.ok(filledHtml.includes("Download di dataset.parquet"), "shows finished download title");
assert.ok(filledHtml.includes("motore locale"), "shows runner motore locale");
assert.ok(filledHtml.includes("sto scaricando"), "shows step sto scaricando");
assert.ok(filledHtml.includes('<progress value="500" max="1000"'), "renders megabyte progress bar");
assert.ok(filledHtml.includes('<progress value="200" max="200"'), "renders completed progress bar");

// 3. Amount, speed, time left, and the clocks of what is being waited for
const { downloadProgress, waitClock, WaitView } = module.exports;
const big = { ...runningDownload, progress: { done: 1024, total: 4096, unit: "MB", per_second: 3 } };
assert.equal(downloadProgress(big), "1 di 4 GB · 3 MB/s · ancora 17 min");
assert.equal(downloadProgress({ ...big, progress: { ...big.progress, per_second: 0 } }), "1 di 4 GB · fermo");
assert.equal(downloadProgress(finishedDownload), "200 di 200 MB");
assert.equal(downloadProgress({ ...big, kind: "job" }), null);
const wait = { key: "w", title: "Torna la quota", who: "Quota", needs: "time", since: "2026-11-18T11:00:00Z", until: "2026-11-18T14:05:00Z", note: "finita" };
assert.match(waitClock(wait, now), /^tra 2 h 05 min · \d\d:\d\d$/);
assert.equal(waitClock({ ...wait, until: null }, now), "da 1 h 00 min");
assert.equal(waitClock(wait, now + 86_400_000), "scaduto");
const waitHtml = renderToStaticMarkup(React.createElement(WaitView, { wait, now }));
assert.ok(waitHtml.includes("Quota · finita · tra 2 h 05 min") && waitHtml.includes("<progress"));
assert.ok(renderToStaticMarkup(React.createElement(ActivityView, { data: { ...baseData([]), waits: [wait] }, now })).includes("Torna la quota"));
assert.ok(read("src/pages/CodingWorkbench.tsx").includes("<NowPanel />"), "the Runtime screen shows it");

console.log("download state tests: OK");
