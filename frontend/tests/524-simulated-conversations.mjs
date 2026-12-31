import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const api = readFileSync(new URL("../src/api/simulatedConversations.ts", import.meta.url), "utf8");
const sidecar = readFileSync(new URL("../src/components/ai/useJarvisSidecar.tsx", import.meta.url), "utf8");
const css = readFileSync(new URL("../src/styles/ai-threads.css", import.meta.url), "utf8");

// API module points at the isolated simulated-conversations endpoints and passes workspace_id query params.
assert.match(api, /\/ai\/simulated-conversations/);
assert.match(api, /listSimulatedConversations/);
assert.match(api, /getSimulatedConversation/);
assert.match(api, /addSimulatedConversationFeedback/);
assert.match(api, /withWorkspaceQuery/);
assert.match(api, /params\.set\("workspace_id", workspaceId\.trim\(\)\)/);
assert.match(api, /getSimulatedConversation\(\s*conversationId: string,\s*workspaceId\?: string \| null/);
assert.match(api, /addSimulatedConversationFeedback\(\s*conversationId: string,\s*payload: SimulatedConversationFeedbackCreate,\s*workspaceId\?: string \| null/);

// History list displays simulated conversations with badges, search filter, empty-threads visibility, and visible errors.
assert.match(sidecar, /jarvis-sidecar__history/);
assert.match(sidecar, /totalConversationCount > 0 \|\| simulatedHistoryError !== null/);
assert.match(sidecar, /totalConversationCount > 6 \|\| simulatedConversations\.length > 0/);
assert.match(sidecar, /data-testid="sim-history-error"/);
assert.match(sidecar, /setSimulatedHistoryError\("Non riesco a caricare le conversazioni simulate\."\)/);
assert.match(sidecar, /data-testid="sim-history-heading"/);
assert.match(sidecar, /Simulazioni \(sola lettura\)/);
assert.match(sidecar, /jarvis-sim-badge">Simulazione</);
assert.match(sidecar, /jarvis-sim-badge jarvis-sim-badge--global">Globale</);
assert.match(sidecar, /shownSimulated/);

// Transcript renders read-only banner with status and scope, unambiguous author labels for both speakers, metrics, and object-safe tools.
assert.match(sidecar, /Conversazione simulata dal supervisor — sola lettura\. Non entra in memoria né nelle decisioni\./);
assert.match(sidecar, /simulatedDetail\.status \? `stato: \$\{simulatedDetail\.status\}` : null/);
assert.match(sidecar, /simulatedDetail\.workspace_id \? `workspace: \$\{simulatedDetail\.workspace_id\}` : "globale"/);
assert.match(sidecar, /Supervisor \(simulazione\)/);
assert.match(sidecar, /Jarvis \(simulazione\)/);
assert.match(sidecar, /tok\/s/);
assert.match(sidecar, /strumenti:/);
assert.match(sidecar, /JSON\.stringify\(tool\)/);
assert.match(sidecar, /Giudizio del manutentore/);
assert.match(sidecar, /Salva giudizio/);

// Feedback box is rendered on both supervisor_sim and assistant turns and disables save buttons while any feedback saves.
const feedbackBoxCalls = sidecar.match(/renderSimulatedFeedbackBox\(turn\.turn_index/g) ?? [];
assert.equal(feedbackBoxCalls.length, 2, "expected turn-level feedback box on both supervisor_sim and assistant turns");
assert.match(sidecar, /const anySaving = feedbackSavingKey !== null;/);
assert.match(sidecar, /disabled=\{!draft\.trim\(\) \|\| anySaving\}/);

// Selecting the same simulated ID twice returns early so the transcript is never cleared permanently.
assert.match(sidecar, /if \(conversationId === selectedSimulatedId\) return;/);

// Stale callback guards and workspace_id propagation on detail and feedback calls.
assert.match(sidecar, /simulatedDetailOwner/);
assert.match(sidecar, /simulatedFeedbackOwner/);
assert.match(sidecar, /selectedSimulatedRef/);
assert.match(sidecar, /getSimulatedConversation\(targetId, workspaceId\)/);
assert.match(sidecar, /addSimulatedConversationFeedback\(targetId, \{[\s\S]*?\}, workspaceId\)/);
assert.match(sidecar, /const isCurrentView = \(\) =>/);

// Regular composer, research jobs, pinned content, sensitivity notices, and live/shortcut submit paths are suppressed while a simulated conversation is selected.
assert.match(sidecar, /\{!selectedSimulatedId \? <form/);
assert.match(sidecar, /\{!selectedSimulatedId \? <ResearchJobsControls/);
assert.match(sidecar, /\{!selectedSimulatedId \? <>\{pinnedContent\}<\/> : null\}/);
assert.match(sidecar, /\{!selectedSimulatedId && basisDiscussionBlocked/);
assert.match(sidecar, /if \(selectedSimulatedRef\.current !== null\) return;/);

// Styles define history section heading, badge, global badge, banner, metrics, and feedback rules.
assert.match(css, /\.jarvis-sim-history__heading/);
assert.match(css, /\.jarvis-sim-badge/);
assert.match(css, /\.jarvis-sim-badge--global/);
assert.match(css, /\.jarvis-sim-banner/);
assert.match(css, /\.jarvis-sim-metrics/);
assert.match(css, /\.jarvis-sim-feedback/);

console.log("524 simulated conversations test passed");
