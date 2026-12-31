import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const api = readFileSync(new URL("../src/api/simulatedConversations.ts", import.meta.url), "utf8");
const sidecar = readFileSync(new URL("../src/components/ai/useJarvisSidecar.tsx", import.meta.url), "utf8");
const css = readFileSync(new URL("../src/styles/ai-threads.css", import.meta.url), "utf8");

// API module points at the isolated simulated-conversations endpoints.
assert.match(api, /\/ai\/simulated-conversations/);
assert.match(api, /listSimulatedConversations/);
assert.match(api, /getSimulatedConversation/);
assert.match(api, /addSimulatedConversationFeedback/);

// History list displays simulated conversations with the Simulazione badge and search filter.
assert.match(sidecar, /jarvis-sidecar__history/);
assert.match(sidecar, /jarvis-sim-badge">Simulazione</);
assert.match(sidecar, /shownSimulated/);

// Transcript renders read-only banner, Supervisor (simulazione) label, metrics, and feedback UI.
assert.match(sidecar, /Conversazione simulata dal supervisor — sola lettura\. Non entra in memoria né nelle decisioni\./);
assert.match(sidecar, /Supervisor \(simulazione\)/);
assert.match(sidecar, /tok\/s/);
assert.match(sidecar, /strumenti:/);
assert.match(sidecar, /Giudizio del manutentore/);
assert.match(sidecar, /Salva giudizio/);

// Regular composer and mutation controls are suppressed while a simulated conversation is selected.
assert.match(sidecar, /\{!selectedSimulatedId \? <form/);
assert.match(sidecar, /\{!selectedSimulatedId \? <ResearchJobsControls/);

// Styles define badge, banner, metrics, and feedback rules.
assert.match(css, /\.jarvis-sim-badge/);
assert.match(css, /\.jarvis-sim-banner/);
assert.match(css, /\.jarvis-sim-metrics/);
assert.match(css, /\.jarvis-sim-feedback/);

console.log("524 simulated conversations test passed");
