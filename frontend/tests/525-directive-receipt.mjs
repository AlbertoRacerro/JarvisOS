import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import * as presentation from "../src/components/ai/workspaceActionPresentation.ts";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
const mod = { exports: {} };
const code = ts.transpileModule(readFileSync(resolve(root, "src/components/ai/WorkspaceActionCards.tsx"), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
new Function("require", "module", "exports", code)(
  (name) => (name === "./workspaceActionPresentation" ? presentation : name.startsWith(".") ? {} : require(name)),
  mod,
  mod.exports,
);
const { default: Cards, isDirectiveReceipt } = mod.exports;

const noop = async () => undefined;
const longVerbatim = Array.from({ length: 60 }, (_, idx) => `Linea ${idx + 1}: istruzione completa del maintainer senza troncamento`).join("\n");
const fullSha = "a".repeat(64);
const verbatimSha = "b".repeat(64);

const appliedAction = {
  action_id: "act-525-1",
  workspace_id: "ws-1",
  surface: "queue",
  state: "applied",
  tier: "immediate",
  summary: "Direttiva L20270102000000-0001 registrata (non autorizzante · wake: doorbell_touched).",
  changes: [{ label: "Direttiva · L20270102000000-0001", before: null, after: longVerbatim }],
  base_revision: "1",
  result_revision: null,
  draft_id: null,
  candidate_id: null,
  child_candidate_id: null,
  reason_code: null,
  reason: null,
  origin: { kind: "local", thread_id: "th-1", interaction_id: "int-1" },
  request_digest: "digest-1",
  request: { surface: "queue", actions: [{ op: "directive_record" }] },
  undo_available: true,
  receipt: {
    schema: "directive-receipt.v1",
    authorizes_operations: false,
    grants_permissions: [],
    idempotency_key: "dir-v1:idem-1",
    directive_id: "L20270102000000-0001",
    directive_path: "directives/L20270102000000-0001.md",
    directive_sha256: fullSha,
    directive_bytes: longVerbatim.length,
    interaction_id: "int-1",
    provenance_class: "direct_human_composer",
    provenance_status: "local-chat-verified (int-1)",
    maintainer_verbatim: longVerbatim,
    verbatim_sha256: verbatimSha,
    verbatim_bytes: longVerbatim.length,
    assistant_advisory: "Nota di supporto non vincolante.",
    advisory_is_authoritative: false,
    intake_committed: true,
    intake_links: [{ point: "1", link: "new", id: "req-1" }],
    supersedes: [],
    replaces: [],
    conflicts: [
      { id: "req-10", status: "open", lane: "S", text: "Voce aperta sovrapposta uno" },
      { id: "req-11", status: "open", lane: "M", text: "Voce aperta sovrapposta due" },
      { id: "req-12", status: "unverified", lane: "F", text: "Voce aperta sovrapposta tre" },
      { id: "req-13", status: "open", lane: "S", text: "Voce aperta sovrapposta quattro oltre il vecchio limite" },
    ],
    open_questions: ["Q-101"],
    warnings: ["activity sources unavailable: git"],
    sources_status: { commitments: "available", ledger: "available", supervisor: "available", activity: "partial" },
    wake_outcome: "doorbell_touched",
    supervisor_state: "waiting",
    undo_status: "available",
    exposed_to_running_turn: false,
  },
  created_at: "2027-01-02T12:00:00Z",
  updated_at: "2027-01-02T12:00:00Z",
};

assert.equal(isDirectiveReceipt(appliedAction.receipt), true);
assert.equal(isDirectiveReceipt({ schema: "other" }), false);
assert.equal(isDirectiveReceipt(null), false);

const appliedHtml = renderToStaticMarkup(
  React.createElement(Cards, { actions: [appliedAction], onApply: noop, onDismiss: noop, onUndo: noop }),
);
// Must not fall back to the compact drawer.
assert.ok(!appliedHtml.includes("jarvis-action-compact"), "directive receipt must not use compact drawer");
assert.ok(appliedHtml.includes('data-receipt-schema="directive-receipt.v1"'));
assert.ok(appliedHtml.includes("Ricevuta non autorizzativa · nessun permesso operativo concesso"));
assert.ok(appliedHtml.includes("Testo fedele del maintainer (autorevole)"));
assert.ok(appliedHtml.includes("Analisi di supporto dell&#x27;assistente (non autorevole · non crea obblighi)"));
assert.ok(appliedHtml.includes("Nota di supporto non vincolante."));
// Verbatim must appear in full with zero truncation.
assert.ok(appliedHtml.includes("Linea 1: istruzione completa del maintainer senza troncamento"));
assert.ok(appliedHtml.includes("Linea 60: istruzione completa del maintainer senza troncamento"));
// All 4 conflicts, open questions, warnings, sources, wake & supervisor state, full SHA-256.
assert.ok(appliedHtml.includes("req-13"));
assert.ok(appliedHtml.includes("Voce aperta sovrapposta quattro oltre il vecchio limite"));
assert.ok(appliedHtml.includes("Q-101"));
assert.ok(appliedHtml.includes("activity sources unavailable: git"));
assert.ok(appliedHtml.includes("doorbell_touched"));
assert.ok(appliedHtml.includes("waiting"));
assert.ok(appliedHtml.includes(fullSha));
assert.ok(appliedHtml.includes(verbatimSha));
assert.ok(appliedHtml.includes("L20270102000000-0001"));
assert.ok(appliedHtml.includes(">Annulla<"));

// Undone state discloses exposure and retraction ID.
const undoneAction = {
  ...appliedAction,
  action_id: "act-525-2",
  state: "undone",
  undo_available: false,
  receipt: {
    ...appliedAction.receipt,
    undo_status: "undone",
    exposed_to_running_turn: true,
    retraction_id: "L20270102000500-retr",
  },
};
const undoneHtml = renderToStaticMarkup(
  React.createElement(Cards, { actions: [undoneAction], onApply: noop, onDismiss: noop, onUndo: noop }),
);
assert.ok(undoneHtml.includes('data-receipt-schema="directive-receipt.v1"'));
assert.ok(undoneHtml.includes("Sì — ritrattazione registrata"));
assert.ok(undoneHtml.includes("L20270102000500-retr"));
assert.ok(!undoneHtml.includes(">Annulla<"));

// Verify ActionOutcome type exports DirectiveReceipt and receipt field.
const actionsApiSource = readFileSync(resolve(root, "src/api/workspaceActions.ts"), "utf8");
assert.match(actionsApiSource, /export type DirectiveReceipt\s*=/);
assert.match(actionsApiSource, /receipt\?:\s*DirectiveReceipt\s*\|\s*Record<string,\s*unknown>\s*\|\s*null;/);

// Verify CSS does not clip verbatim text with max-height.
const css = readFileSync(resolve(root, "src/components/ai/JarvisSidecar.css"), "utf8");
assert.match(css, /\.jarvis-directive-receipt__verbatim[^{]*\{[^}]*white-space:\s*pre-wrap;/);

console.log("525 directive receipt UI checks passed");
