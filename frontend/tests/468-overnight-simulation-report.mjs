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

const { REPORTS_TAB_LABEL, ReportsView, ReportDetailView } = mod.exports;
assert.equal(REPORTS_TAB_LABEL, "Rapporti");

// 1. No active workspace: explicit workspace selector is shown
const noWsHtml = renderToStaticMarkup(
  React.createElement(ReportsView, {
    workspaceId: null,
    workspaceName: null,
    workspaces: [{ id: "ws-1", name: "Impianto Alpha" }],
    data: null,
    loading: false,
    error: null,
    kindFilter: "",
    onKindFilterChange: () => {},
    onPageChange: () => {},
    onAcknowledge: () => {},
    acknowledging: false,
    onOpenReport: () => {},
  })
);
assert.ok(noWsHtml.includes("Seleziona workspace"), "explicit workspace selector when none is active");
assert.ok(noWsHtml.includes("Impianto Alpha"), "workspace option listed");

// 2. Active workspace list with unacknowledged notice, running + terminal rows, pagination
const listData = {
  workspace_id: "ws-1",
  workspace_name: "Impianto Alpha",
  total: 25,
  limit: 20,
  offset: 0,
  has_more: true,
  unacknowledged_count: 1,
  unacknowledged_notices: [
    {
      key: "cfd_pipe:aaa",
      kind: "cfd_pipe",
      kind_label: "CFD tubo (Design)",
      run_id: "aaa",
      owner_id: "comp-1",
      owner_label: "Tubo 1",
      state: "finished",
      state_label: "Completato",
      finished_at: "2026-12-01T10:30:00Z",
      summary: "Completato · dP/dx=12.5 Pa/m",
    },
  ],
  items: [
    {
      key: "cfd_pipe:aaa",
      workspace_id: "ws-1",
      kind: "cfd_pipe",
      kind_label: "CFD tubo (Design)",
      run_id: "aaa",
      owner_type: "design_component",
      owner_id: "comp-1",
      owner_label: "Tubo 1",
      state: "finished",
      owner_state: "finished",
      state_label: "Completato",
      is_running: false,
      is_terminal: true,
      started_at: "2026-12-01T10:00:00Z",
      ended_at: "2026-12-01T10:30:00Z",
      acknowledged: false,
      acknowledged_at: null,
      summary: "Completato · dP/dx=12.5 Pa/m",
      links: [{ kind: "run", label: "Apri esecuzione CFD", target: "/design/project?stage=cfd&component=comp-1&run=aaa" }],
    },
    {
      key: "process_dynamic:dyn-1",
      workspace_id: "ws-1",
      kind: "process_dynamic",
      kind_label: "Process dinamico",
      run_id: "dyn-1",
      owner_type: "process_draft",
      owner_id: "draft-1",
      owner_label: "Bozza 1",
      state: "running",
      owner_state: "running",
      state_label: "In corso",
      is_running: true,
      is_terminal: false,
      started_at: "2026-12-01T11:00:00Z",
      ended_at: null,
      acknowledged: false,
      acknowledged_at: null,
      summary: "Simulazione dinamica in corso (40%).",
      links: [{ kind: "run", label: "Apri esecuzione dinamica", target: "/design/process?draft=draft-1&job=dyn-1" }],
    },
  ],
};

const listHtml = renderToStaticMarkup(
  React.createElement(ReportsView, {
    workspaceId: "ws-1",
    workspaceName: "Impianto Alpha",
    workspaces: [{ id: "ws-1", name: "Impianto Alpha" }],
    data: listData,
    loading: false,
    error: null,
    kindFilter: "",
    onKindFilterChange: () => {},
    onPageChange: () => {},
    onAcknowledge: () => {},
    acknowledging: false,
    onOpenReport: () => {},
  })
);
assert.ok(listHtml.includes("Impianto Alpha"), "shows active workspace name");
assert.ok(listHtml.includes("Conferma presa visione"), "shows acknowledge button");
assert.ok(listHtml.includes("CFD tubo (Design) · Tubo 1"), "shows CFD row");
assert.ok(listHtml.includes("In corso"), "running run stays visibly running");
assert.ok(listHtml.includes("1–2 di 25"), "shows pagination count");
assert.ok(listHtml.includes("Apri esecuzione CFD"), "shows owner link");

// 3. Report detail view with unavailable/interrupted explanation and exact settings
const detailHtml = renderToStaticMarkup(
  React.createElement(ReportDetailView, {
    report: {
      ...listData.items[1],
      state: "interrupted",
      owner_state: "failed",
      state_label: "Interrotto (riavvio backend)",
      is_running: false,
      is_terminal: true,
      inputs_status: "available",
      inputs_note: null,
      inputs: { scenario_id: "scen-overnight", draft_revision: "rev-2" },
      outputs_status: "missing",
      outputs_note: "Nessun risultato: esecuzione interrotta dal riavvio del backend.",
      outputs: {},
      validity_status: "unavailable",
      validity_label: "Interrotto (riavvio backend)",
      validity_reasons: [],
      error: "JOB_INTERRUPTED_BY_RESTART: Dynamic run was interrupted by process restart",
      explanation: "Esecuzione dinamica fallita per interruzione da riavvio del backend (JOB_INTERRUPTED_BY_RESTART).",
      logs: { status: "inapplicable", note: "Le simulazioni dinamiche non producono un log testuale continuo.", total_events: null, truncated: false, tail_lines: [] },
    },
    loading: false,
    error: null,
    onBack: () => {},
  })
);
assert.ok(detailHtml.includes("JOB_INTERRUPTED_BY_RESTART"), "explains restart interruption");
assert.ok(detailHtml.includes("scen-overnight"), "shows recorded settings");
assert.ok(detailHtml.includes("inapplicable"), "shows inapplicable log status");

// 4. Host-sleep / stopped-backend warning near all 3 start controls
for (const file of [
  "src/pages/CfdRunsPanel.tsx",
  "src/stages/ProcessDraftEditor.tsx",
  "src/components/dynamic/RunsPanel.tsx",
]) {
  const src = read(file);
  assert.ok(src.includes("host-sleep-warning"), `${file} includes host-sleep-warning`);
  assert.ok(src.includes("sospensione"), `${file} warns about host sleep`);
  assert.ok(src.includes("backend"), `${file} warns about stopped backend`);
}

console.log("468 overnight simulation report tests: OK");
