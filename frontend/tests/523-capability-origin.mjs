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

const panelSource = read("src/components/coding/CapabilityOriginPanel.tsx");
assert.ok(!panelSource.includes("<details"), "CapabilityOriginPanel must not hide content behind collapsed details");

const module = { exports: {} };
const code = ts.transpileModule(panelSource, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
}).outputText;
new Function("require", "module", "exports", code)(
  (name) => (name === "../../api/coding" ? {} : require(name)),
  module,
  module.exports,
);

const { CapabilityOriginView } = module.exports;
const html = renderToStaticMarkup(
  React.createElement(CapabilityOriginView, {
    loading: false,
    error: null,
    data: {
      schema: "capability-origin.v1",
      deterministic_repo: {
        plane: "deterministic_repo",
        radar_slots: [{ slot: "tool-use", label: "Tool use", modules: ["backend/app/modules/agents"], mapped: true }],
        unmapped_radar_slots: [],
        unmapped_capabilities: [],
        derived_supported_programs: [
          {
            program: "binary:copilot",
            kind: "binary",
            slot: "coordinator-workers",
            source_file: "scripts/worker_routing.py",
            wrapper_chain: ["scripts/worker_routing.py:bare_command", "scripts/copilot_worker.py", "binary:copilot"],
            preflight: ["binary:gh"],
            via_worker_routing: true,
          },
          {
            program: "adapter:OpenAICompatAdapter",
            kind: "provider_adapter",
            slot: "scientific-reasoning",
            source_file: "backend/app/modules/ai/providers/openai_compat_adapter.py",
            wrapper_chain: ["backend/app/modules/ai/execution.py:run_ai_task", "adapter:OpenAICompatAdapter"],
            preflight: [],
            via_worker_routing: false,
          },
        ],
        entries: [
          {
            path: "backend/app/modules/agents",
            status: "live",
            origin_status: "declared",
            slot: "tool-use",
            implementation: "hermes-broker-mcp",
            version: "local",
            licence: "unverified",
            declared_tier: 0,
            effective_tier: 0,
            tier_downgraded: false,
            admitted: true,
            active_implementation: "hermes-broker-mcp",
            qualification_evidence: "missing",
            outcome_evidence: "pending",
            external_provenance: "none",
            local_modifications: false,
            supported_programs: [],
            evidence_flags: ["licence:unverified", "qualification_evidence:missing"],
            weekly_search_eligible: true,
          },
        ],
      },
      host_local: {
        plane: "host_local",
        checked_in_ci: false,
        items: [{ program: "binary:copilot", binary: "copilot", present: true, version: "unknown", licence: "unverified" }],
      },
      mutable_search: {
        plane: "mutable_search",
        checked_in_ci: false,
        state_status: "available",
        last_searches: {},
        negative_findings: [{ at: "2026-12-31T00:00:00Z", capability: "agents", slot: "tool-use", reason: "none_found" }],
        comparison_queue: [{ capability_slot: "tool-use", candidate_id: "alt-x", version: "1.0", source: "openrouter_public", outcome: "pending", status: "queued" }],
        errors: [],
      },
      selection_boundary: {
        single_target_enforced: ["scripts/worker_routing.py:decide"],
        gated_pending_ownership_release: ["scripts/relay_continuity_roadmap.py:command_serve"],
        model_can_mutate_active: false,
      },
      exclusive_subscription_exceptions: [],
    },
  }),
);

for (const fragment of [
  "data-capability-origin",
  'data-origin-plane="deterministic_repo"',
  'data-origin-plane="host_local"',
  'data-origin-plane="mutable_search"',
  "1 / 1 slot RADAR mappati",
  "binary:copilot",
  "adapter:OpenAICompatAdapter",
  "esterno a worker_routing",
  "none_found",
  "alt-x",
  "Mutazioni da modello consentite: no",
]) {
  assert.ok(html.includes(fragment), `CapabilityOriginView missing ${fragment}`);
}

const workbench = read("src/pages/CodingWorkbench.tsx");
const sviluppoIdx = workbench.indexOf('view === "sviluppo" ?');
const showPipelineIdx = workbench.indexOf('view === "sviluppo" && showPipeline ?');
const originIdx = workbench.indexOf("<CapabilityOriginPanel />");
assert.ok(sviluppoIdx >= 0 && originIdx > sviluppoIdx && originIdx < showPipelineIdx,
  "CapabilityOriginPanel must render directly under sviluppo, not behind showPipeline");

console.log("523-capability-origin.mjs: ok");
