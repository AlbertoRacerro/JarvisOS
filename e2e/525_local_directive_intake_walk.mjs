#!/usr/bin/env node
// Spec 525 clean-profile Chromium walk:
// 1. Composer pairing via visible "Seleziona file" -> "Sessione verificata" (200 /ai/composer-session)
// 2. Token attachment (X-Jarvis-Composer-Token) & SQLite direct_human_composer + user_text SHA-256
// 3. Full non-authorizing directive receipt (verbatim vs advisory split, conflicts, wake/supervisor state, Annulla)
// 4. Safe undo (clean directive undone + retracted + restored) & conflict protection (409 alert, later edit untouched)
// 5. Observed progress in Coding -> Runtime -> Richieste e regole (matches real events.jsonl, zero proof-less done)
//
// Starts completely isolated on a non-8000 port (default 8525) with temp JARVISOS_DATA_ROOT,
// JARVIS_CONTROL_DIR, RELAY_CONTINUITY_DIR, JARVISOS_LIVE_DIRECTIVES_ENABLED=1, and a loopback
// mock Ollama endpoint. Never touches ~/jarvis-control or port 8000.
//
// Run:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PYTHON=<venv-python> PLAYWRIGHT_MODULE=<playwright/index.mjs> node e2e/525_local_directive_intake_walk.mjs <evidence-dir>
import { createHash, randomBytes } from "node:crypto";
import { closeSync, openSync } from "node:fs";
import { chmod, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer as createHttpServer } from "node:http";
import { createServer as createNetServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/525_local_directive_intake_walk.mjs <evidence-dir>");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: 525_local_directive_intake_walk.mjs <evidence-dir>");

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const evidence = resolve(process.argv[2]);
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8525);
const base = `http://127.0.0.1:${port}`;
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const assert = (ok, msg) => { if (!ok) throw new Error(msg); };

assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, `invalid proof port: ${port}`);
await mkdir(evidence, { recursive: true });

await new Promise((ok, fail) => {
  const probe = createNetServer()
    .once("error", (err) => fail(new Error(`port ${port} is in use: ${err.message}`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const summary = {
  spec: "525",
  head: spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim(),
  port,
  isolated: true,
  touched_live_control_dir: false,
  checks: [],
  screenshots: [],
  http_5xx: [],
  page_errors: [],
  console_errors: [],
};

function startMockOllama() {
  return new Promise((resolveServer, rejectServer) => {
    const server = createHttpServer((req, res) => {
      const url = new URL(req.url ?? "/", "http://127.0.0.1");
      if (req.method === "GET" && url.pathname === "/api/version") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ version: "0.5.0-proof" }));
        return;
      }
      if (req.method === "GET" && (url.pathname === "/api/tags" || url.pathname === "/api/ps")) {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ models: [{ name: "qwen3:8b", model: "qwen3:8b" }] }));
        return;
      }
      if (req.method === "POST" && url.pathname === "/api/generate") {
        let body = "";
        req.on("data", (chunk) => { body += chunk; });
        req.on("end", () => {
          const parsed = JSON.parse(body || "{}");
          res.writeHead(200, { "Content-Type": "application/json" });
          res.end(JSON.stringify({
            model: parsed.model ?? "qwen3:8b",
            created_at: new Date().toISOString(),
            response: "Ricevuto in locale dal modello di prova.",
            done: true,
            done_reason: "stop",
            prompt_eval_count: 12,
            eval_count: 8,
            total_duration: 1000000,
          }));
        });
        return;
      }
      res.writeHead(404);
      res.end("not found");
    });
    server.once("error", rejectServer);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolveServer({ server, port: addr.port });
    });
  });
}

function runPython(code, env, extraArgs = []) {
  const res = spawnSync(python, ["-c", code, ...extraArgs], {
    cwd: backend,
    env,
    encoding: "utf8",
  });
  assert(res.status === 0, `python helper failed (exit ${res.status}):\nSTDOUT: ${res.stdout}\nSTDERR: ${res.stderr}`);
  return res.stdout.trim();
}

async function openSidecarIfClosed(page) {
  const pairingStatus = page.locator(".jarvis-composer-pairing");
  if (await pairingStatus.isVisible().catch(() => false)) return;
  const sidecar = page.locator("#shell-sidecar");
  if (!await sidecar.isVisible().catch(() => false)) {
    const launcher = page.getByRole("button", { name: /Open Jarvis/i }).first();
    if (await launcher.isVisible().catch(() => false)) {
      await launcher.click();
      await delay(300);
    }
    const expand = page.getByRole("button", { name: "Expand", exact: true }).first();
    if (await expand.isVisible().catch(() => false)) {
      await expand.click();
      await delay(300);
    }
  }
  await pairingStatus.waitFor({ state: "visible", timeout: 15000 });
}

let tempRoot;
let mockOllama;
let lockHolder;
let server;
let browser;
let logFd;
let failure;

try {
  tempRoot = await mkdtemp(join(tmpdir(), "jarvisos-525-walk-"));
  const dataRoot = join(tempRoot, "data");
  const controlDir = join(tempRoot, "control");
  const continuityDir = join(controlDir, "continuity");
  const commitmentsDir = join(controlDir, "commitments");
  const relayRepo = join(tempRoot, "relay-repo");
  const spoolDir = join(tempRoot, "hostops-spool");
  const bootstrapFile = join(tempRoot, "composer-bootstrap.token");
  const bootstrapToken = randomBytes(32).toString("base64url");

  await mkdir(dataRoot, { recursive: true });
  await mkdir(continuityDir, { recursive: true });
  await mkdir(commitmentsDir, { recursive: true });
  await mkdir(join(relayRepo, ".agent-relay", "devctx"), { recursive: true });
  await mkdir(join(spoolDir, "requests"), { recursive: true });
  await mkdir(join(tempRoot, "host"), { recursive: true, mode: 0o700 });
  await writeFile(bootstrapFile, `${bootstrapToken}\n`, { mode: 0o600 });
  await chmod(bootstrapFile, 0o600);

  // Seed one overlapping open commitment (no proof-less done) in events.jsonl so conflict detection fires.
  const seedCommitment = {
    schema: "commitments.v1",
    ts: "2027-01-02T10:00:00Z",
    op: "add",
    id: "req-overlap-1",
    kind: "task",
    text: "Mantenere deterministica la verifica della coda direttive locale e riportare tutte le prove",
    lane: "S",
    origins: ["L20270102100000-seed"],
  };
  await writeFile(join(commitmentsDir, "events.jsonl"), `${JSON.stringify(seedCommitment)}\n`);
  await writeFile(join(controlDir, "ledger.jsonl"), "");

  // Seed waiting supervisor state (roadmap coordinator_blocked with an active dummy job).
  const activeJobId = "j-20270102T100000Z-abc123";
  await mkdir(join(continuityDir, "jobs"), { recursive: true });
  await writeFile(
    join(continuityDir, "jobs", `${activeJobId}.json`),
    JSON.stringify({
      id: activeJobId,
      status: "running",
      pid: process.pid,
      started_at: "2027-01-02T10:00:00Z",
    }, null, 2) + "\n",
  );
  await writeFile(
    join(continuityDir, "roadmap.json"),
    JSON.stringify({
      schema: 1,
      enabled: true,
      authority: "L20270102100000-seed",
      started_at: "2027-01-02T10:00:00Z",
      cycle: 1,
      paused: "coordinator_blocked",
      paused_at: "2027-01-02T10:05:00Z",
      job_wait: [activeJobId],
      no_progress: 0,
    }, null, 2) + "\n",
  );

  mockOllama = await startMockOllama();

  // Strip inherited host config to guarantee full isolation (including proxy env so loopback mock Ollama is direct).
  const env = Object.fromEntries(
    Object.entries(process.env).filter(([k]) => !/^(JARVIS|OPENAI|ANTHROPIC|OLLAMA|SCW_|SCALEWAY|GH_TOKEN|GITHUB_TOKEN|RELAY_|HTTP_PROXY|HTTPS_PROXY|ALL_PROXY|NO_PROXY)/i.test(k)),
  );
  Object.assign(env, {
    PYTHONPATH: backend,
    NO_PROXY: "127.0.0.1,localhost",
    no_proxy: "127.0.0.1,localhost",
    JARVISOS_DATA_ROOT: dataRoot,
    JARVIS_CONTROL_DIR: controlDir,
    RELAY_CONTINUITY_DIR: continuityDir,
    JARVIS_RELAY_REPO: relayRepo,
    JARVISOS_HOSTOPS_SPOOL: spoolDir,
    JARVISOS_LIVE_DIRECTIVES_ENABLED: "1",
    JARVISOS_CORS_ORIGINS: base,
    JARVISOS_COMPOSER_BOOTSTRAP_TOKEN: bootstrapToken,
    JARVISOS_DEV_MESSAGE_ROUTE_ENDPOINT: `http://127.0.0.1:${mockOllama.port}/api/generate`,
    JARVISOS_DEV_MESSAGE_ROUTE_MODEL: "qwen3:8b",
    XDG_STATE_HOME: join(tempRoot, "host"),
    LOCALAPPDATA: join(tempRoot, "host"),
    JARVISOS_AGY_BIN: "/nonexistent/agy",
    JARVISOS_CODEX_BIN: "/nonexistent/codex",
    JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
  });

  // Initialize isolated SQLite DB with workspace and local_ollama provider_mode.
  runPython([
    "from app.core.database import initialize_database",
    "from app.modules.workspaces.service import create_workspace, default_workspace_payload",
    "from app.modules.ai.models import AISettingsUpdate",
    "from app.modules.ai.settings import ensure_ai_settings, update_ai_settings",
    "initialize_database()",
    "ws = create_workspace(default_workspace_payload())",
    "ensure_ai_settings()",
    "update_ai_settings(AISettingsUpdate(provider_mode='local_ollama'))",
    "print(ws.id)",
  ].join("; "), env);

  // Hold isolated serve.lock so relay_observe reports owner alive & waiting.
  lockHolder = spawn(
    python,
    [
      "-c",
      "import fcntl, sys, time; f = open(sys.argv[1], 'w'); fcntl.flock(f, fcntl.LOCK_EX); print('LOCKED', flush=True); time.sleep(300)",
      join(continuityDir, "serve.lock"),
    ],
    { stdio: ["ignore", "pipe", "ignore"] },
  );
  await new Promise((resolveReady, rejectReady) => {
    let buf = "";
    const onData = (chunk) => {
      buf += chunk.toString();
      if (buf.includes("LOCKED")) {
        lockHolder.stdout.off("data", onData);
        resolveReady();
      }
    };
    lockHolder.stdout.on("data", onData);
    lockHolder.once("exit", (code) => rejectReady(new Error(`lockHolder exited with ${code}`)));
  });

  logFd = openSync(join(evidence, "backend.log"), "w");
  server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
    cwd: backend,
    env,
    stdio: ["ignore", logFd, logFd],
  });

  for (let i = 0; ; i++) {
    assert(server.exitCode === null, `backend exited early with ${server.exitCode}; see backend.log`);
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch { /* booting */ }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }

  const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
  browser = await playwright.chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, locale: "it-IT", timezoneId: "UTC" });
  const page = await context.newPage();
  page.setDefaultTimeout(20000);

  page.on("pageerror", (err) => summary.page_errors.push(String(err)));
  page.on("console", (msg) => {
    if (msg.type() === "error") summary.console_errors.push(msg.text());
  });
  page.on("response", (res) => {
    if (res.status() >= 500) {
      const url = res.url();
      const entry = `${res.status()} ${url}`;
      summary.http_5xx_all = summary.http_5xx_all ?? [];
      summary.http_5xx_all.push(entry);
      const isOfflineGithubRef = res.status() === 503 && new URL(url).pathname === "/api/coding/repository/ref";
      if (!isOfflineGithubRef) summary.http_5xx.push(entry);
    }
  });

  const capturedComposerHeaders = [];
  const capturedUndoHeaders = [];
  let sessionResponseStatus = null;

  page.on("request", (req) => {
    const url = req.url();
    if (req.method() === "POST" && /\/ai\/threads\/[^/]+\/interactions$/.test(new URL(url).pathname)) {
      capturedComposerHeaders.push({
        path: new URL(url).pathname,
        token: req.headers()["x-jarvis-composer-token"] ?? null,
      });
    }
    if (req.method() === "POST" && /\/workspaces\/[^/]+\/actions\/[^/]+\/undo$/.test(new URL(url).pathname)) {
      capturedUndoHeaders.push({
        path: new URL(url).pathname,
        token: req.headers()["x-jarvis-composer-token"] ?? null,
      });
    }
  });
  page.on("response", (res) => {
    if (new URL(res.url()).pathname.endsWith("/ai/composer-session")) {
      sessionResponseStatus = res.status();
    }
  });

  await context.route("**/*", (route) => (new URL(route.request().url()).origin === base ? route.continue() : route.abort()));

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push(file.slice(evidence.length + 1));
  };

  // --- Step 1: Composer pairing via visible controls only ---
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const createBtn = page.getByRole("button", { name: "Create workspace", exact: true });
  if (await createBtn.isVisible().catch(() => false)) {
    await page.getByLabel("Workspace name").fill("Spec 525 Proof");
    await createBtn.click();
    await page.waitForLoadState("networkidle");
  }
  await openSidecarIfClosed(page);
  await page.getByText(/Sessione non verificata/i).waitFor({ state: "visible" });
  await shot("composer-unverified");

  const [chooser] = await Promise.all([
    page.waitForEvent("filechooser"),
    page.getByRole("button", { name: "Seleziona file", exact: true }).click(),
  ]);
  await chooser.setFiles(bootstrapFile);
  await page.getByText("Sessione verificata", { exact: true }).waitFor({ state: "visible" });
  assert(sessionResponseStatus === 200, `expected 200 /ai/composer-session, got ${sessionResponseStatus}`);
  await shot("composer-verified");
  summary.checks.push({ step: "composer_pairing", status: "pass", session_status: sessionResponseStatus });

  // Wait for conversation options and switch away from fake route ("Risposte di prova, non AI") if present.
  const responderBtn = page.locator(".jarvis-sidecar__composer-bar button").first();
  if (await responderBtn.isVisible().catch(() => false)) {
    const label = (await responderBtn.innerText()).trim();
    if (/Risposte di prova/i.test(label)) {
      await responderBtn.click();
      await delay(250);
      const localOption = page.getByRole("menuitem", { name: /qwen|ollama|locale/i }).first();
      if (await localOption.isVisible().catch(() => false)) {
        await localOption.click();
        await delay(250);
      } else {
        await page.keyboard.press("Escape");
      }
    }
  }
  const responderAfter = await responderBtn.innerText().catch(() => "");
  assert(!/Risposte di prova/i.test(responderAfter), `still on synthetic fake route: ${responderAfter}`);

  // --- Step 2: Token attachment on real prompt submission + SQLite provenance check ---
  const prompt1 = "Verifica la coda direttive locale e mantieni deterministica la registrazione con tutte le prove.";
  const promptBox = page.locator("#jarvis-prompt");
  await promptBox.waitFor({ state: "visible" });
  await promptBox.fill(prompt1);
  const sendBtn = page.locator("button.jarvis-send");
  await sendBtn.waitFor({ state: "visible" });
  await sendBtn.click();

  await page.waitForFunction(() => document.body.innerText.includes("Ricevuto in locale"), null, { timeout: 20000 });
  assert(capturedComposerHeaders.length >= 1, "no POST /ai/threads/.../interactions captured");
  assert(Boolean(capturedComposerHeaders[0].token), "X-Jarvis-Composer-Token missing on composer POST");

  const expectedSha1 = createHash("sha256").update(prompt1, "utf8").digest("hex");
  const interaction1Json = runPython([
    "import json",
    "from app.core.database import open_sqlite_connection",
    "cm = open_sqlite_connection(read_only=True)",
    "conn = cm.__enter__()",
    "row = conn.execute('SELECT i.id, i.thread_id, t.workspace_id, i.origin_kind, i.verbatim_sha256, i.user_text FROM ai_thread_interactions i JOIN ai_threads t ON t.id=i.thread_id ORDER BY i.created_at DESC LIMIT 1').fetchone()",
    "print(json.dumps(dict(row)))",
    "cm.__exit__(None, None, None)",
  ].join("; "), env);
  const interaction1 = JSON.parse(interaction1Json);
  assert(interaction1.origin_kind === "direct_human_composer", `unexpected origin_kind: ${interaction1.origin_kind}`);
  assert(interaction1.verbatim_sha256 === expectedSha1, `sha256 mismatch: ${interaction1.verbatim_sha256} vs ${expectedSha1}`);
  await shot("composer-prompt-submitted");
  summary.checks.push({
    step: "token_attachment_and_provenance",
    status: "pass",
    interaction_id: interaction1.id,
    origin_kind: interaction1.origin_kind,
    verbatim_sha256: interaction1.verbatim_sha256,
  });

  // --- Step 3: Submit a real directive_record and verify full non-authorizing receipt UI ---
  const advisory1 = "Commento di supporto non vincolante dell'assistente.";
  const submit1Json = runPython([
    "import json, sys",
    "from app.modules.workspace_actions import service as wa_service",
    "from app.modules.workspace_actions.models import ActionOrigin, ActionRequest",
    "meta = json.loads(sys.argv[1])",
    "origin = ActionOrigin(kind='local', thread_id=meta['thread_id'], interaction_id=meta['id'], model='qwen3:8b')",
    "req = ActionRequest.model_validate({'surface': 'queue', 'base_revision': 'current', 'actions': [{'op': 'directive_record', 'assistant_advisory': sys.argv[2]}]})",
    "out = wa_service.submit(meta['workspace_id'], req, origin)",
    "print(json.dumps(out.model_dump(mode='json')))",
  ].join("; "), env, [interaction1Json, advisory1]);
  const outcome1 = JSON.parse(submit1Json);
  assert(outcome1.state === "applied", `directive_record 1 failed: ${outcome1.state} ${outcome1.reason}`);
  assert(outcome1.receipt?.schema === "directive-receipt.v1", "missing directive-receipt.v1");
  assert(outcome1.receipt?.conflicts?.some((c) => c.id === "req-overlap-1"), "expected req-overlap-1 conflict");

  await page.reload({ waitUntil: "networkidle" });
  await openSidecarIfClosed(page);
  const receipt1 = page.locator(`[data-directive-id="${outcome1.receipt.directive_id}"]`);
  await receipt1.waitFor({ state: "visible", timeout: 15000 });
  const receiptText1 = await receipt1.innerText();
  assert(receiptText1.includes("Ricevuta non autorizzativa · nessun permesso operativo concesso"), "missing non-authorizing marker");
  assert(receiptText1.includes("Testo fedele del maintainer (autorevole)"), "missing authoritative verbatim header");
  assert(receiptText1.includes(prompt1), "missing full verbatim text");
  assert(receiptText1.includes("non autorevole"), "missing non-authoritative advisory label");
  assert(receiptText1.includes(advisory1), "missing advisory text");
  assert(receiptText1.includes("req-overlap-1"), "missing overlapping conflict ID");
  assert(receiptText1.includes(String(outcome1.receipt.supervisor_state)), "missing supervisor state");
  assert(receiptText1.includes(String(outcome1.receipt.wake_outcome)), "missing wake outcome");
  const undoBtn1 = receipt1.getByRole("button", { name: /^Annulla/ });
  await undoBtn1.waitFor({ state: "visible" });
  await receipt1.scrollIntoViewIfNeeded();
  await shot("directive-receipt-applied");
  summary.checks.push({
    step: "full_non_authorizing_receipt",
    status: "pass",
    directive_id: outcome1.receipt.directive_id,
    supervisor_state: outcome1.receipt.supervisor_state,
    wake_outcome: outcome1.receipt.wake_outcome,
    conflicts: outcome1.receipt.conflicts.map((c) => c.id),
  });

  // --- Step 4a: Safe undo on clean directive receipt ---
  await undoBtn1.click();
  await receipt1.getByText("Annullata", { exact: true }).waitFor({ state: "visible", timeout: 15000 });
  await receipt1.scrollIntoViewIfNeeded();
  assert(capturedUndoHeaders.length >= 1, "no undo request captured");
  assert(Boolean(capturedUndoHeaders[0].token), "X-Jarvis-Composer-Token missing on undo POST");

  const ledgerTextAfterUndo = await readFile(join(controlDir, "ledger.jsonl"), "utf8");
  assert(ledgerTextAfterUndo.includes('"directive_retraction"'), "retraction entry missing from ledger.jsonl");
  assert(ledgerTextAfterUndo.includes(outcome1.receipt.directive_id), "retracted directive_id missing from ledger.jsonl");
  const eventsTextAfterUndo = await readFile(join(commitmentsDir, "events.jsonl"), "utf8");
  assert(eventsTextAfterUndo.includes('"restore_snapshot"'), "restore_snapshot missing from events.jsonl");
  await shot("directive-receipt-undone");
  summary.checks.push({ step: "safe_undo_clean", status: "pass", retraction_recorded: true, restored: true });

  // --- Step 4b: Conflict protection on later edit ---
  const prompt2 = "Seconda direttiva di prova per verificare la protezione dai conflitti su annullamento.";
  await promptBox.fill(prompt2);
  await sendBtn.click();
  await page.waitForFunction(
    (txt) => document.querySelectorAll(".jarvis-bubble__text").length >= 2 || document.body.innerText.includes(txt),
    prompt2,
    { timeout: 20000 },
  );
  // Wait for the second interaction row to be captured in SQLite.
  let interaction2;
  for (let i = 0; i < 40; i++) {
    const raw = runPython([
      "import json",
      "from app.core.database import open_sqlite_connection",
      "cm = open_sqlite_connection(read_only=True)",
      "conn = cm.__enter__()",
      "row = conn.execute('SELECT i.id, i.thread_id, t.workspace_id, i.origin_kind, i.verbatim_sha256, i.user_text FROM ai_thread_interactions i JOIN ai_threads t ON t.id=i.thread_id ORDER BY i.created_at DESC LIMIT 1').fetchone()",
      "print(json.dumps(dict(row)))",
      "cm.__exit__(None, None, None)",
    ].join("; "), env);
    interaction2 = JSON.parse(raw);
    if (interaction2.user_text === prompt2) break;
    await delay(250);
  }
  assert(interaction2.user_text === prompt2, "second interaction not found in SQLite");
  assert(interaction2.origin_kind === "direct_human_composer", "second interaction not direct_human_composer");

  const submit2Json = runPython([
    "import json, sys",
    "from app.modules.workspace_actions import service as wa_service",
    "from app.modules.workspace_actions.models import ActionOrigin, ActionRequest",
    "meta = json.loads(sys.argv[1])",
    "origin = ActionOrigin(kind='local', thread_id=meta['thread_id'], interaction_id=meta['id'], model='qwen3:8b')",
    "req = ActionRequest.model_validate({'surface': 'queue', 'base_revision': 'current', 'actions': [{'op': 'directive_record'}]})",
    "out = wa_service.submit(meta['workspace_id'], req, origin)",
    "print(json.dumps(out.model_dump(mode='json')))",
  ].join("; "), env, [JSON.stringify(interaction2)]);
  const outcome2 = JSON.parse(submit2Json);
  assert(outcome2.state === "applied", `directive_record 2 failed: ${outcome2.state} ${outcome2.reason}`);
  const eventsNow = (await readFile(join(commitmentsDir, "events.jsonl"), "utf8"))
    .trim().split("\n").filter(Boolean).map((line) => JSON.parse(line));
  const createdEvent2 = eventsNow.find(
    (ev) => ev.op === "add" && Array.isArray(ev.origins) && ev.origins.includes(outcome2.receipt.directive_id),
  );
  const createdId2 = createdEvent2?.id;
  assert(Boolean(createdId2), `expected created requirement ID for ${outcome2.receipt.directive_id} in events.jsonl`);

  await page.reload({ waitUntil: "networkidle" });
  await openSidecarIfClosed(page);
  const receipt2 = page.locator(`[data-directive-id="${outcome2.receipt.directive_id}"]`);
  await receipt2.waitFor({ state: "visible", timeout: 15000 });

  // Simulate a later concurrent edit to that requirement in events.jsonl.
  const laterEditMarker = "Modifica successiva da preservare integralmente";
  const laterEditEvent = {
    schema: "commitments.v1",
    ts: new Date().toISOString(),
    op: "queue_state",
    id: createdId2,
    queue_state: "paused",
    reason: laterEditMarker,
    actor: "later-maintainer-edit",
  };
  await writeFile(join(commitmentsDir, "events.jsonl"), `${JSON.stringify(laterEditEvent)}\n`, { flag: "a" });

  await receipt2.getByRole("button", { name: /^Annulla/ }).click();
  const alert2 = receipt2.locator('[role="alert"]');
  await alert2.waitFor({ state: "visible", timeout: 15000 });
  const alertText2 = (await alert2.innerText()).trim();
  assert(alertText2.length > 0, "empty conflict alert");
  const eventsAfterConflict = await readFile(join(commitmentsDir, "events.jsonl"), "utf8");
  assert(eventsAfterConflict.includes(laterEditMarker), "later edit was clobbered!");
  await shot("directive-receipt-undo-conflict");
  summary.checks.push({
    step: "safe_undo_conflict_protection",
    status: "pass",
    alert: alertText2,
    later_edit_preserved: true,
  });

  // --- Step 5: Observed progress in Coding -> Runtime -> Supervisore -> Richieste e regole ---
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Coding", exact: true }).click();
  await page.getByRole("navigation", { name: "Coding destinations" }).getByRole("link", { name: "Runtime", exact: true }).click();
  await page.getByRole("navigation", { name: "Viste di Runtime" }).getByRole("link", { name: "Supervisore", exact: true }).click();
  const panel = page.getByRole("region", { name: "Richieste e regole" });
  await panel.waitFor({ state: "visible", timeout: 15000 });
  await panel.scrollIntoViewIfNeeded();
  // Wait for counts to load (non-empty tablist).
  const doneTab = panel.getByRole("tab", { name: /Chiuse con prova/i });
  await doneTab.waitFor({ state: "visible" });
  const doneTabText = (await doneTab.innerText()).trim();
  assert(/Chiuse con prova \(0\)/.test(doneTabText), `expected 0 proof-backed done items, got: ${doneTabText}`);
  const openTabText = (await panel.getByRole("tab", { name: /^Aperte\b/i }).innerText()).trim();
  // Expect 2 open items: seeded req-overlap-1 + createdId2 (undone directive 1 was superseded by restore_snapshot).
  assert(/Aperte \(2\)/.test(openTabText), `expected 2 open items matching events.jsonl, got: ${openTabText}`);
  await shot("observed-progress-commitments");
  summary.checks.push({
    step: "observed_progress",
    status: "pass",
    open_tab: openTabText,
    done_tab: doneTabText,
  });

  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join("; ")}`);
  assert(summary.http_5xx.length === 0, `HTTP 5xx errors: ${summary.http_5xx.join("; ")}`);
} catch (err) {
  failure = err;
  summary.failure = String(err?.stack ?? err);
  await browser?.contexts()[0]?.pages()[0]?.screenshot({ path: join(evidence, "failure.png"), fullPage: true }).catch(() => {});
} finally {
  summary.result = failure ? "fail" : "pass";
  await writeFile(join(evidence, "evidence.json"), JSON.stringify(summary, null, 2) + "\n");
  await browser?.close().catch(() => {});
  if (server) { server.kill("SIGTERM"); await delay(500); }
  if (lockHolder) { lockHolder.kill("SIGTERM"); }
  if (mockOllama?.server) { await new Promise((r) => mockOllama.server.close(r)); }
  if (logFd !== undefined) closeSync(logFd);
  if (tempRoot) await rm(tempRoot, { recursive: true, force: true });
}

if (failure) {
  console.error(failure);
  process.exit(1);
}
console.log(`525 local directive intake walk: PASS (${evidence})`);
