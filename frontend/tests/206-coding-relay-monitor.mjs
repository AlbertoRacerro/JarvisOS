import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = path => readFileSync(resolve(root, path), "utf8");
const require = createRequire(import.meta.url);

// Render the real panel module; only the API client is replaced (it reads import.meta.env).
const module = { exports: {} };
const code = ts.transpileModule(read("src/components/coding/RelayMonitorPanel.tsx"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX }
}).outputText;
new Function("require", "module", "exports", code)(
  name => name === "../../api/coding" ? { CodingRequestError: class extends Error {} } : require(name), module, module.exports
);
const { RelayMonitorView } = module.exports;
const render = props => renderToStaticMarkup(React.createElement(RelayMonitorView, { items: [], error: null, connected: true, ...props }));

// Semantic header: the spec 205 state, reason, mission, task, turn and liveness.
const running = render({ snapshot: {
  state: "held", reason: "task_check_failed", owner: true,
  mission: { id: "m-20261022T125110Z-1fae56", task: "1/1", label: "ciclo 7 della roadmap autonoma", agent: "claude" },
  turn: { turn: "turn-001", status: "continue", next_step: "wait for CI on #875" },
  problems: ["hostops_down"], incidents: [],
} });
for (const fragment of ['data-state="held"', ">fermo per una verifica<", "scrivi a Claude in chat", "owner process alive", "m-20261022T125110Z-1fae56",
  "task 1/1", "claude", "ciclo 7 della roadmap autonoma", "turn-001 · continue", "wait for CI on #875", "hostops down"]) {
  assert.ok(running.includes(fragment), `header is missing ${fragment}`);
}

// Timeline rendering and details disclosure on demand.
const at = { session: "20261022-125822-1260f3", turn: "turn-001" };
const timeline = render({ snapshot: { state: "running", owner: true, mission: { id: "m-1" } }, items: [
  { kind: "turn", mark: "──", text: "20261022-125822-1260f3/turn-001", ...at, offset: 0 },
  { kind: "message", mark: "●", text: "Reading the spec", ...at, offset: 10 },
  { kind: "tool", mark: "⏺", text: "Bash(git status)", ...at, offset: 20 },
  { kind: "output", mark: "✗", text: "boom one…", detail: "boom one\nboom two", failed: true, ...at, offset: 30 },
  { kind: "done", mark: "✓", text: "success", ...at, offset: 40 },
] });
assert.ok(timeline.includes('aria-label="Owner timeline"'));
assert.equal((timeline.match(/<li /g) ?? []).length, 5);
assert.ok(timeline.includes('data-kind="tool"') && timeline.includes("Bash(git status)"));
assert.ok(timeline.includes("Turn finished: success"));
assert.ok(timeline.includes('data-failed="true"'));
assert.equal((timeline.match(/<details>/g) ?? []).length, 1, "only shortened lines open details");
assert.ok(timeline.includes("<pre>boom one\nboom two</pre>"));
assert.ok(!/<input|<textarea|<button/.test(timeline), "the monitor has no input or control in this slice");

// Empty and unknown states are truthful, never an error page or a fake running state.
const loading = render({ snapshot: null });
assert.ok(loading.includes("Reading owner state…") && loading.includes('data-state="unknown"'));
const idle = render({ snapshot: { state: "idle", owner: true, roadmap: { enabled: true, cycle: 7, paused: null } } });
assert.ok(idle.includes("No mission is active · roadmap mode on") && idle.includes("No timeline events yet."));
const unknown = render({ snapshot: { state: "unknown", reason: "owner_state_missing" } });
assert.ok(unknown.includes("cannot be determined (owner state missing)") && unknown.includes("owner liveness unknown"));
assert.ok(!unknown.includes("No mission is active"));
const failed = render({ snapshot: null, error: "http_503", connected: false });
assert.ok(failed.includes("Owner state unavailable: http 503") && failed.includes("reconnecting"));

// Wiring: the panel is in Coding → Runtime and the client only reads the two read-only endpoints.
assert.ok(read("src/pages/CodingWorkbench.tsx").includes("<RelayMonitorPanel />"));
const api = read("src/api/coding.ts");
assert.ok(api.includes("/api/coding/relay-monitor?") && api.includes("/api/coding/relay-monitor/timeline?"));
const panel = read("src/components/coding/RelayMonitorPanel.tsx");
assert.ok(!/method:\s*"(POST|PUT|DELETE|PATCH)"/.test(panel) && !/#[a-f\d]{3,8}\b/i.test(read("src/pages/CodingWorkbench.css").split("Spec 206")[1]));
console.log("206 coding relay monitor: PASS");

const controls = render({ snapshot: { state: "paused", stop: false, roadmap: { enabled: true, cycle: 3, paused: "maintainer_stop" }, open_questions: [{ id: "L20261103151937-abcd", prompt: "Proceed?", options: [{ index: 1, label: "Yes", recommended: true, consequence: "Safe" }] }] }, onControl: () => {}, onAnswerQuestion: () => {}, otherDrafts: {} });
for (const fragment of ["Controlli supervisore", "Metti in pausa", "Riprendi supervisore", "Riavvia supervisore", "Ferma supervisore", "Open maintainer questions", "Proceed?", "Yes (consigliata)", "Safe", "Altro"]) {
  assert.ok(controls.includes(fragment), `controls missing ${fragment}`);
}
assert.match(controls, /disabled=""[^>]*>Metti in pausa/);
for (const [wait_kind, label, next] of [["network", "in attesa della rete", "torna la rete"], ["quota", "in attesa della quota", "torna la quota"], ["jobs", "in attesa di lavori lunghi", "finiscono i lavori lunghi"]]) {
  const view = render({ snapshot: { state: "waiting", wait_kind } });
  assert.ok(view.includes(label) && view.includes(next));
}
assert.ok(render({ snapshot: { state: "stopped", stop: true } }).includes("fermato da te"));
assert.ok(render({ snapshot: { state: "waiting", restart: true }, onControl: () => {} }).includes("riavvio richiesto"));
assert.ok(panel.includes('role="alertdialog"') && panel.includes('onControl("stop")'));
assert.ok(api.includes('action, confirm'));
// Stopped owner can be recovered from Coding -> Runtime via Riavvia supervisore (including after STOP).
const deadOwner = render({ snapshot: { state: "stopped", owner: false, restart: true, roadmap: { enabled: true, cycle: 3, paused: null } }, onControl: () => {} });
assert.ok(!deadOwner.includes("riavvio richiesto") && deadOwner.includes("premi Riavvia supervisore per avviarlo"));
assert.match(deadOwner, /<button[^>]*>Riavvia supervisore<\/button>/);
assert.ok(!/<button[^>]*disabled=""[^>]*>Riavvia supervisore/.test(deadOwner));

const deadAfterStop = render({ snapshot: { state: "stopped", owner: false, stop: true, roadmap: { enabled: true, cycle: 3, paused: "maintainer_stop" } }, onControl: () => {} });
assert.ok(deadAfterStop.includes("fermato da te") && deadAfterStop.includes("premi Riavvia supervisore per annullare l") && deadAfterStop.includes("e farlo ripartire"));
assert.ok(!/<button[^>]*disabled=""[^>]*>Riavvia supervisore/.test(deadAfterStop));
assert.match(deadAfterStop, /disabled=""[^>]*>Riprendi supervisore/);

const startPending = render({ snapshot: { state: "stopped", owner: false, start_pending: true, roadmap: { enabled: true, cycle: 3, paused: null } }, onControl: () => {} });
assert.ok(startPending.includes("avvio richiesto") && startPending.includes("Avvio richiesto") && startPending.includes("servizio host avvii il supervisore"));
assert.match(startPending, /disabled=""[^>]*>Riavvia supervisore/);

const startRefused = render({ snapshot: { state: "stopped", owner: false, start_problem: "refused", roadmap: { enabled: true, cycle: 3, paused: null } }, onControl: () => {} });
assert.ok(startRefused.includes("rifiutato") && startRefused.includes("rifiutata"));
assert.ok(!/<button[^>]*disabled=""[^>]*>Riavvia supervisore/.test(startRefused));

const liveRestart = render({ snapshot: { state: "running", owner: true, restart: true, roadmap: { enabled: true, cycle: 3, paused: null } }, onControl: () => {} });
assert.ok(liveRestart.includes("riavvio richiesto"));
assert.match(liveRestart, /disabled=""[^>]*>Riavvia supervisore/);

const liveStop = render({ snapshot: { state: "stopped", owner: true, stop: true, roadmap: { enabled: true, cycle: 3, paused: null } }, onControl: () => {} });
assert.ok(!/<button[^>]*disabled=""[^>]*>Riprendi supervisore/.test(liveStop));
assert.ok(!/<button[^>]*disabled=""[^>]*>Riavvia supervisore/.test(liveStop));

const unknownOwner = render({ snapshot: { state: "unknown", owner: null }, onControl: () => {} });
assert.match(unknownOwner, /disabled=""[^>]*>Riavvia supervisore/);

assert.ok(panel.includes("hostops_spool_unavailable") && panel.includes("start_already_requested") && panel.includes("hostops_request_refused"));
assert.ok(render({ snapshot: { state: "stopped", stop: true } }).includes("annullare l&#x27;arresto") || render({ snapshot: { state: "stopped", stop: true } }).includes("annullare l'arresto"));

// Spec 497: real redacted Relay launch_error renders short and once, deduplicated against timeline, and hides when null.
const launchErrMsg = "OSError: Device or resource busy on permissions.toml";
const withLaunchErr = render({
  snapshot: { state: "held", reason: "attempt_unresolved", owner: true, launch_error: { message: launchErrMsg, attempt_id: "rc-1", ts: "2026-12-21T00:00:00Z" } },
  items: [{ kind: "error", mark: "✗", text: launchErrMsg, session: "s1", turn: "t1", offset: 0 }],
});
assert.ok(withLaunchErr.includes("coding-relay-launch-error"));
assert.equal(withLaunchErr.split(launchErrMsg).length - 1, 1, "launch_error.message must render exactly once");
const withoutLaunchErr = render({ snapshot: { state: "running", owner: true, launch_error: null } });
assert.ok(!withoutLaunchErr.includes("coding-relay-launch-error") && !withoutLaunchErr.includes("Errore avvio Relay"));

// Reading view: the model's words, its subagents and parallel workers; commands and their output only on request.
const readable = render({ showCommands: false, onShowCommands: () => {}, snapshot: { state: "running", owner: true, at: "2026-12-23T05:00:00Z",
  mission: { id: "m-20261223T040000Z-aaaaaa", task: "1/1" }, workers: [
    { id: "j-1", label: "508 review fixes", worker: "sonnet", calculation: false, started_at: "2026-12-23T04:40:00Z", last_at: "2026-12-23T04:59:00Z", notes: ["Reading the spec", "The new tests pass"] },
    { id: "j-2", label: "505 frontend", worker: "opus", calculation: false, started_at: "2026-12-23T04:30:00Z", last_at: "2026-12-23T04:35:00Z", notes: [] },
  ] }, items: [
  { kind: "turn", mark: "──", text: "20261022-125822-1260f3/turn-001", ...at, offset: 0 },
  { kind: "thinking", mark: "◦", text: "I should check the mesh first", ...at, offset: 5 },
  { kind: "message", mark: "●", text: "Reading the spec", ...at, offset: 10 },
  { kind: "agent", mark: "◆", text: "Review 506", ...at, offset: 15 },
  { kind: "tool", mark: "⏺", text: "Bash(cd /x; ls)", says: "List the running jobs", ...at, offset: 20 },
  { kind: "output", mark: "✗", text: "j-2026 exit 1", failed: true, ...at, offset: 30 },
] });
for (const fragment of ["I should check the mesh first", "Reading the spec", "Avvia un sottoagente: Review 506", "Nuovo turno", "Adesso:</strong> List the running jobs",
  "508 review fixes", "sonnet · da 20 min", "The new tests pass", "non scrive da 25 min", "Mostra i comandi"]) {
  assert.ok(readable.includes(fragment), `reading view is missing ${fragment}`);
}
for (const noise of ["Bash(", "exit 1", "1260f3", "m-20261223"]) assert.ok(!readable.includes(noise), `reading view shows ${noise}`);
