import assert from "node:assert/strict";
import fs from "node:fs";
import { isToolCallShaped } from "../src/components/ai/workspaceActionPresentation.ts";

const workspaceActionsApi = fs.readFileSync(new URL("../src/api/workspaceActions.ts", import.meta.url), "utf8");
const developmentApi = fs.readFileSync(new URL("../src/api/development.ts", import.meta.url), "utf8");
const clientApi = fs.readFileSync(new URL("../src/api/client.ts", import.meta.url), "utf8");
const actionCards = fs.readFileSync(new URL("../src/components/ai/WorkspaceActionCards.tsx", import.meta.url), "utf8");
const projectBasis = fs.readFileSync(new URL("../src/components/fusion/FinalOperatorReadSurface.tsx", import.meta.url), "utf8");
const roadmapPage = fs.readFileSync(new URL("../src/pages/DevelopmentRoadmap.tsx", import.meta.url), "utf8");

// 1. Typed API contracts
assert(workspaceActionsApi.includes('"development" | "decisions"'), "ActionOutcome.surface must include development and decisions");
assert(workspaceActionsApi.includes("ai_job_id?: string | null"), "ActionOrigin must declare optional ai_job_id");
assert(developmentApi.includes("created_by?: string"), "RoadmapItem and CalendarAllocation must declare created_by");
for (const field of ["origin?: \"user\" | \"assistant\"", "ledger_state?:", "ledger_reason?:", "reopen_condition?:", "superseded_by_decision_id?:"]) {
  assert(clientApi.includes(field), `Decision type in client.ts must declare ${field}`);
}

// 2. isToolCallShaped covers jarvis_records_read/act and records action ops
for (const sample of [
  'jarvis_records_act({"actions":[{"op":"add_reminder"}]})',
  'mcp__jarvis__jarvis_records_read({"grant_id":"g1"})',
  '{"op":"add_roadmap_item","title":"Buy tubing","item_type":"Procurement"}',
  '{"op":"add_reminder","title":"Call supplier","date":"2026-12-20","timezone":"Europe/Rome"}',
  '{"op":"record_decision","title":"Material","decision_text":"Use 316L","ledger_state":"parked","reopen_condition":"Wait"}',
  '{"op":"set_decision_state","decision_id":"d1","expected_updated_at":"t1","ledger_state":"discarded","ledger_reason":"Too costly"}',
]) {
  assert.equal(isToolCallShaped(sample), true, `isToolCallShaped must match: ${sample}`);
}

// 3. Immediate action card badge + Undo
assert(actionCards.includes('action.surface === "development" || action.surface === "decisions"'), "WorkspaceActionCards must check development/decisions surface");
assert(actionCards.includes('action.tier === "immediate"'), "WorkspaceActionCards must check immediate tier");
assert(actionCards.includes("scritto dall&apos;assistente") || actionCards.includes("scritto dall'assistente"), "WorkspaceActionCards must render scritto dall'assistente badge");
assert(actionCards.includes("action.undo_available") && actionCards.includes(">Annulla<"), "WorkspaceActionCards must render one-click Undo");

// 4. Memory -> Project Basis decision ledger fields & assistant badge
for (const token of ["ledger_state", "ledger_reason", "reopen_condition", "superseded_by_decision_id", 'item.origin === "assistant"', "scritto dall"]) {
  assert(projectBasis.includes(token), `FinalOperatorReadSurface must render ${token}`);
}

// 5. Development Roadmap & Calendar assistant badge
assert(roadmapPage.includes('item.created_by === "assistant"'), "DevelopmentRoadmap must check item.created_by === 'assistant'");
assert(roadmapPage.includes('allocation.created_by === "assistant"'), "DevelopmentRoadmap must check allocation.created_by === 'assistant'");
assert(roadmapPage.includes("scritto dall"), "DevelopmentRoadmap must render scritto dall'assistente badge");

console.log("465 records writes frontend checks passed");

// A narrow chat wraps its controls: the send button and the memory meter never leave the edge.
const sidecarCss = fs.readFileSync(new URL("../src/components/ai/JarvisSidecar.css", import.meta.url), "utf8");
assert(/\.jarvis-sidecar__input \.jarvis-sidecar__tools \{ flex-wrap: wrap; \}/.test(sidecarCss), "the message tools must wrap");
assert(/\.jarvis-sidecar__composer-bar \.jarvis-hud \{[^}]*flex-wrap: wrap;/.test(sidecarCss), "the model bar must wrap");
