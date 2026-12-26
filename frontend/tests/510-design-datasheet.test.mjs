import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const mod = { exports: {} };
new Function(
  "require",
  "module",
  "exports",
  ts.transpileModule(readFileSync(resolve(root, "src/components/design/designDatasheetExport.ts"), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText,
)(() => ({}), mod, mod.exports);

const {
  MISSING_DATA_TEXT,
  datasheetFilename,
  datasheetToJson,
  datasheetToMarkdown,
  escapeMarkdownCell,
  escapeMarkdownInline,
  formatConvergedFlag,
  formatDatasheetUnit,
  formatDatasheetValue,
  formatStaleFlag,
} = mod.exports;

// 1. Missing vs zero vs unreadable, stale vs unknown, converged=false vs unknown
assert.equal(formatDatasheetValue(0, "available"), "0");
assert.equal(formatDatasheetValue(false, "available"), "false");
assert.equal(formatDatasheetValue(null, "missing"), MISSING_DATA_TEXT);
assert.equal(formatDatasheetValue(undefined, "available"), MISSING_DATA_TEXT);
assert.equal(formatDatasheetValue(null, "unreadable"), "fonte non leggibile");
assert.equal(formatDatasheetUnit(null), MISSING_DATA_TEXT);
assert.equal(formatDatasheetUnit("Pa"), "Pa");

assert.equal(formatStaleFlag(true), "obsoleto (stale)");
assert.equal(formatStaleFlag(false), "aggiornato");
assert.equal(formatStaleFlag(null), `stato sconosciuto (${MISSING_DATA_TEXT})`);

assert.equal(formatConvergedFlag(true), "convergente");
assert.equal(formatConvergedFlag(false), "non convergente");
assert.equal(formatConvergedFlag(null), `convergenza sconosciuta (${MISSING_DATA_TEXT})`);

// 2. Markdown escaping
assert.equal(escapeMarkdownCell("a | b *c* _d_\n<script>"), "a \\| b \\*c\\* \\_d\\_ \\<script\\>");
assert.equal(escapeMarkdownInline("# Heading [link](x) `code`"), "\\# Heading \\[link\\](x) \\`code\\`");

// 3. Structured parity between captured DesignDatasheet, JSON, and Markdown
const sampleSheet = {
  project_id: "proj-1",
  version_id: "ver-1",
  component_id: "comp-1",
  workspace_id: "ws-1",
  read_at: "2026-12-26T04:00:00Z",
  scope: "component",
  attribution_note: "Evidence without an authoritative component ID remains version-wide; a component association may be unavailable.",
  unreadable: ["structural_fem"],
  governance: {
    project_id: "proj-1",
    version_id: "ver-1",
    holds: [],
    auto_holds: [
      {
        key: "dp_max",
        title: "Delta P",
        reason: "exceeds limit",
        source: "requirement",
        severity: "violated",
      },
    ],
    freeze: {
      version_id: "ver-1",
      label: "Baseline A",
      note: "",
      frozen_at: "2026-12-25T10:00:00Z",
      snapshot_digest: "abcd1234",
      numbers: [
        {
          key: "flow/pipe-1/dp",
          where: "pipe-1",
          label: "Frozen Pressure Drop",
          value: 100,
          unit: "Pa",
          calculated_at: "2026-12-25T09:30:00Z",
        },
      ],
      requirement_verdicts: { req1: "met" },
      open_hold_count: 1,
    },
    change_impact: {
      impact_summary: "regressed",
      changed_numbers: [
        {
          key: "dp",
          label: "Pressure Drop",
          where: "pipe-1",
          unit: "Pa",
          frozen_value: 100,
          current_value: 0,
          rel_delta: -1.0,
          status: "changed",
        },
      ],
      new_numbers: [],
      requirement_regressions: [
        {
          id: "req1",
          key: "dp",
          label: "Pressure Drop",
          frozen_verdict: "met",
          current_verdict: "violated",
        },
      ],
    },
    freeze_history: [],
    validation_level: {
      level: "L1_screening",
      label: "Screening",
      reasons: ["Process converged"],
      blockers: ["Open HOLDs present"],
    },
    unreadable: [],
  },
  process: {
    latest_run: { run_id: "proc-run-2", status: "failed", queued_at: "2026-12-26T03:00:00Z", draft_id: "draft-1" },
    latest_result: { run_id: "proc-run-1", status: "completed", queued_at: "2026-12-26T02:00:00Z", draft_id: "draft-1", outcome: { state: "converged" } },
    status: "available",
    message: null,
    results: [],
  },
  structural_fem: {
    latest_run: null,
    latest_result: null,
    status: "unreadable",
    message: "fonte non leggibile",
    results: [],
  },
  version_numbers: [
    {
      key: "total_cost",
      label: "Cost | Total",
      value: 0,
      unit: "EUR",
      source_kind: "costs",
      project_id: "proj-1",
      version_id: "ver-1",
      workspace_id: "ws-1",
      component_id: null,
      source_id: "cost-1",
      source_draft_id: null,
      timestamp: "2026-12-26T01:00:00Z",
      stale: null,
      converged: null,
      reasons: [],
      status: "available",
    },
  ],
  version_requirements: [
    {
      id: "req-1",
      key: "dp_max",
      source: "flow",
      where: "pipe-1",
      label: "Delta P",
      operator: "<=",
      limit: 500,
      unit: "Pa",
      margin_percent: 10,
      reason: "pump head",
      verdict: "violated",
      value: 620,
      room_percent: -24,
      stale: true,
      caution: "residui non a convergenza",
      calculated_at: "2026-12-26T02:30:00Z",
      component_id: null,
      set_from: null,
      updated_at: "2026-12-26T02:30:00Z",
    },
  ],
  components: [
    {
      component: {
        id: "comp-1",
        project_id: "proj-1",
        version_id: "ver-1",
        parent_id: null,
        name: "Pipe <Main>",
        revision: 3,
        created_at: "2026-12-25T00:00:00Z",
        updated_at: "2026-12-26T00:00:00Z",
        source_draft_id: "draft-1",
        source_unit_id: "unit-1",
        geometry_candidate_id: "cand-1",
        geometry_source_draft_revision: "rev-1",
        geometry_workspace_id: "ws-1",
        models: [],
      },
      parameters: [
        {
          key: "diameter",
          label: "diameter",
          value: null,
          unit: null,
          source_kind: "process_parameter",
          project_id: "proj-1",
          version_id: "ver-1",
          workspace_id: "ws-1",
          component_id: "comp-1",
          source_id: "unit-1",
          source_draft_id: null,
          timestamp: null,
          stale: null,
          converged: null,
          reasons: [],
          status: "missing",
        },
      ],
      numbers: [
        {
          key: "dp",
          label: "Pressure Drop",
          value: 620,
          unit: "Pa",
          source_kind: "flow",
          project_id: "proj-1",
          version_id: "ver-1",
          workspace_id: "ws-1",
          component_id: "comp-1",
          source_id: "cfd-run-1",
          source_draft_id: "draft-1",
          timestamp: "2026-12-26T02:30:00Z",
          stale: true,
          converged: false,
          reasons: ["residui non a convergenza"],
          status: "available",
        },
      ],
      requirements: [],
      pipe_cfd: {
        latest_run: { run_id: "cfd-run-2", state: "failed", queued_at: "2026-12-26T03:10:00Z" },
        latest_result: { run_id: "cfd-run-1", state: "finished", queued_at: "2026-12-26T02:10:00Z", measurement: { status: "measured" } },
        status: "available",
        message: null,
        results: [],
      },
      generic_cfd: {
        latest_run: null,
        latest_result: null,
        status: "missing",
        message: "manca il dato",
        results: [],
      },
      reduced_models: [
        {
          model_version_id: "rm-1",
          reduced_model_id: "rm-id-1",
          reduced_model_version_id: "rmv-1",
          node: "Reduced model",
          attached_at: "2026-12-25T12:00:00Z",
          fidelity: "low",
          status: "obsolete",
          segments: [],
          geometry_digest: "old-dig",
          current_geometry_digest: "new-dig",
          obsolete_reasons: ["geometry changed"],
          process_unit_pinned: true,
        },
      ],
      reduced_models_status: "available",
      unreadable: [],
    },
  ],
};

const jsonStr = datasheetToJson(sampleSheet);
const parsed = JSON.parse(jsonStr);
assert.equal(parsed.export_format, "jarvisos-design-datasheet/v1");
assert.equal(parsed.scope, "component");
assert.equal(parsed.read_at, "2026-12-26T04:00:00Z");
assert.equal(parsed.version_numbers[0].value, 0);
assert.equal(parsed.components[0].parameters[0].value, null);
assert.equal(parsed.components[0].pipe_cfd.latest_run.run_id, "cfd-run-2");
assert.equal(parsed.components[0].pipe_cfd.latest_result.run_id, "cfd-run-1");

const md = datasheetToMarkdown(sampleSheet);
assert.ok(md.includes("Contesto di progetto/versione — non validazione specifica del componente"));
assert.ok(md.includes("2026-12-26T04:00:00Z"));
assert.ok(md.includes("Cost \\| Total"));
assert.ok(md.includes("Pipe \\<Main\\>"));
assert.ok(md.includes("lista vuota (nessun HOLD manuale registrato)"));
assert.ok(md.includes("proc-run-2"));
assert.ok(md.includes("proc-run-1"));
assert.ok(md.includes("cfd-run-2"));
assert.ok(md.includes("cfd-run-1"));
assert.ok(md.includes("non convergente"));
assert.ok(md.includes("obsoleto (stale)"));
assert.ok(md.includes("convergenza sconosciuta (manca il dato)"));
assert.ok(md.includes("geometry changed"));
assert.ok(md.includes("10%"));
assert.ok(md.includes("-24%"));
assert.ok(md.includes("Baseline A"));
assert.ok(md.includes("Frozen Pressure Drop"));
assert.ok(md.includes("flow/pipe-1/dp"));
assert.ok(md.includes("2026-12-25T09:30:00Z"));

// Parity on frozen numbers even when change_impact.changed_numbers is empty
const cleanFreezeSheet = {
  ...sampleSheet,
  governance: {
    ...sampleSheet.governance,
    change_impact: {
      impact_summary: "clean",
      changed_numbers: [],
      new_numbers: [],
      requirement_regressions: [],
    },
  },
};
const cleanFreezeJson = JSON.parse(datasheetToJson(cleanFreezeSheet));
const cleanFreezeMd = datasheetToMarkdown(cleanFreezeSheet);
assert.equal(cleanFreezeJson.governance.freeze.numbers.length, 1);
assert.ok(cleanFreezeMd.includes("Frozen Pressure Drop"));
assert.ok(cleanFreezeMd.includes("flow/pipe-1/dp"));
assert.ok(cleanFreezeMd.includes("100 Pa"));
assert.ok(cleanFreezeMd.includes("2026-12-25T09:30:00Z"));

assert.equal(datasheetFilename(sampleSheet, "md"), "datasheet-proj-1-ver-1-component-comp-1.md");
assert.equal(datasheetFilename(sampleSheet, "json"), "datasheet-proj-1-ver-1-component-comp-1.json");

// 4. Static UI wiring, print CSS, and safe rendering checks
const page = readFileSync(resolve(root, "src/pages/DesignProject.tsx"), "utf8");
assert.ok(page.includes("selectedComponentId={selected?.id ?? null}"), "DesignProject passes selectedComponentId");
assert.ok(page.includes("selectedComponentName={selected?.name ?? null}"), "DesignProject passes selectedComponentName");

const govUi = readFileSync(resolve(root, "src/components/design/DesignGovernance.tsx"), "utf8");
assert.ok(govUi.includes("Scheda tecnica"), "DesignGovernance exposes Scheda tecnica button");
assert.ok(govUi.includes("<DesignDatasheetModal"), "DesignGovernance renders DesignDatasheetModal");

const modalUi = readFileSync(resolve(root, "src/components/design/DesignDatasheetModal.tsx"), "utf8");
assert.ok(!modalUi.includes("dangerouslySetInnerHTML"), "DesignDatasheetModal must not use dangerouslySetInnerHTML");
assert.ok(modalUi.includes("window.print()"), "DesignDatasheetModal supports browser print");
assert.ok(modalUi.includes("Scarica Markdown (.md)"), "DesignDatasheetModal has Markdown download");
assert.ok(modalUi.includes("Scarica JSON (.json)"), "DesignDatasheetModal has JSON download");
assert.ok(modalUi.includes("Aggiorna"), "DesignDatasheetModal has Refresh button");
assert.ok(modalUi.includes("Versione") && modalUi.includes("Componente"), "DesignDatasheetModal has scope toggle");
assert.ok(modalUi.includes("Governance non leggibile"), "Distinguishes unreadable governance from empty HOLDs");
assert.ok(modalUi.includes("normalizeFrozenNumber"), "View/Print renders full frozen numbers");
assert.ok(modalUi.includes("Numeri congelati"), "View/Print labels frozen numbers table");

const modalCss = readFileSync(resolve(root, "src/components/design/designDatasheet.css"), "utf8");
assert.ok(modalCss.includes("@media print"), "Print styles are defined");
assert.ok(modalCss.includes("overflow: visible"), "Print styles prevent clipping");
assert.ok(!modalCss.includes("break-inside: avoid-page"), "Tall sections must not avoid-page clip in print");

console.log("510 design datasheet: ok");
