#!/usr/bin/env node
// Spec 419 (superseding 240): real-Chromium walk of Coding → Runtime supervisor controls (Italian UI),
// network-wait state, RESTART marker without STOP, confirmed Stop, coherent resume + fake host-ops spool,
// and open maintainer question answers + capability provenance.
// Starts at `/` in a clean profile, navigates via visible controls only.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PYTHON=<backend venv python> node e2e/coding_supervisor_walk.mjs <evidence-dir>
import { createHash } from "node:crypto";
import { access, mkdir, mkdtemp, readdir, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/coding_supervisor_walk.mjs <evidence-dir>  (needs built frontend, Playwright)");
  process.exit(0);
}
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8240);
const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2] ?? "");
if (!process.argv[2]) throw new Error("usage: coding_supervisor_walk.mjs <evidence-dir>");
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-419-data-"));
const controlDir = join(dataRoot, "control");
const continuityDir = join(controlDir, "continuity");
const relayRepo = join(dataRoot, "relay-repo");
const spoolDir = join(dataRoot, "hostops-spool");
await mkdir(continuityDir, { recursive: true });
await mkdir(join(relayRepo, ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(spoolDir, "requests"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });

const questionId = "L20261103160000-240a";
const seedQuestion = {
  schema: "devctx.v1",
  id: questionId,
  ts: "2026-11-03T16:00:00Z",
  kind: "question",
  status: null,
  author: "argon",
  refs: {},
  conflicts: [],
  supersedes: [],
  text: "Quale modalità preferisci per il controllo supervisor?\n1. (consigliata) Controlli diretti in UI — Conseguenza: Pausa, ripresa e risposta immediata da Coding → Runtime.\n2. Solo CLI — Conseguenza: Richiede accesso al terminale.",
};
await writeFile(join(controlDir, "ledger.jsonl"), `${JSON.stringify(seedQuestion)}\n`);
await writeFile(
  join(continuityDir, "roadmap.json"),
  JSON.stringify({
    schema: 1,
    enabled: true,
    authority: "L20261103141101-7c11",
    started_at: "2026-11-03T15:00:00Z",
    cycle: 284,
    paused: null,
    paused_at: null,
    no_progress: 0,
  }, null, 2) + "\n",
);

const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: continuityDir,
  JARVIS_RELAY_REPO: relayRepo,
  JARVISOS_HOSTOPS_SPOOL: spoolDir,
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
};
delete env.JARVISOS_BLUECAD_TOOL_REGISTRY;
delete env.GH_TOKEN;
delete env.GITHUB_TOKEN;
delete env.JARVISOS_GITHUB_READ_TOKEN;

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();
const init = spawnSync(python, ["-c", [
  "from app.core.database import initialize_database",
  "from app.modules.workspaces.service import create_workspace, default_workspace_payload",
  "initialize_database()",
  "create_workspace(default_workspace_payload())",
].join("; ")], {
  cwd: backend,
  env,
  encoding: "utf8",
});
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);

const lockHolder = spawn(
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
  lockHolder.once("exit", (code) => rejectReady(new Error(`lockHolder exited early with ${code}`)));
});

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

const summary = {
  spec: "419",
  head,
  dirty,
  browser: null,
  started_at: new Date().toISOString(),
  data_root: "isolated temporary JARVISOS_DATA_ROOT + JARVIS_CONTROL_DIR + JARVIS_RELAY_REPO",
  console_errors: [],
  page_errors: [],
  screenshots: [],
  steps: [],
};

let browser;
try {
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "backend exited");
    try { if ((await fetch(`${base}/health`)).ok) break; } catch { /* starting */ }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }
  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (msg) => { if (msg.type() === "error") summary.console_errors.push(msg.text()); });
  page.on("pageerror", (err) => summary.page_errors.push(String(err)));

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };

  // 1. Start at `/` in a clean profile, create the initial workspace if prompted, and navigate to Coding -> Runtime via visible controls only.
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const createBtn = page.getByRole("button", { name: "Create workspace", exact: true });
  if (await createBtn.isVisible()) {
    await page.getByLabel("Workspace name").fill("Supervisor Proof Workspace");
    await createBtn.click();
  }
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Coding", exact: true }).click();
  await page.getByRole("navigation", { name: "Coding destinations" }).getByRole("link", { name: "Runtime", exact: true }).click();

  const monitor = page.getByRole("region", { name: "Relay owner" });
  const controls = monitor.getByRole("group", { name: "Controlli supervisore" });
  const questions = monitor.getByRole("region", { name: "Open maintainer questions" });
  await controls.waitFor();
  await questions.waitFor();
  await monitor.getByText("owner process alive").waitFor();
  await page.getByText("Ciclo 284 in corso").waitFor();
  await questions.getByText(/Quale modalità preferisci per il controllo supervisor\?/).waitFor();
  await shot("runtime-initial-active-and-question");
  summary.steps.push({ step: "reach_runtime_from_root_and_render_controls", status: "pass" });

  // 2. Click Metti in pausa and verify state + on-disk roadmap.json
  const pauseBtn = controls.getByRole("button", { name: "Metti in pausa", exact: true });
  const resumeBtn = controls.getByRole("button", { name: "Riprendi supervisore", exact: true });
  const restartBtn = controls.getByRole("button", { name: "Riavvia supervisore", exact: true });
  const stopBtn = controls.getByRole("button", { name: "Ferma supervisore", exact: true });
  await pauseBtn.click();
  await controls.getByText("In pausa").waitFor();
  assert(await pauseBtn.isDisabled(), "Metti in pausa should be disabled when already paused with maintainer_stop");
  const pausedRoadmap = JSON.parse(await readFile(join(continuityDir, "roadmap.json"), "utf8"));
  assert(pausedRoadmap.paused === "maintainer_stop", `expected maintainer_stop on disk, got ${pausedRoadmap.paused}`);
  await shot("supervisor-paused");
  summary.steps.push({ step: "pause_supervisor", status: "pass", paused_on_disk: pausedRoadmap.paused });

  // 3. Click Riprendi supervisore and verify state + on-disk roadmap.json
  await resumeBtn.click();
  await controls.getByText("Ciclo 284 in corso").waitFor();
  const resumedRoadmap = JSON.parse(await readFile(join(continuityDir, "roadmap.json"), "utf8"));
  assert(resumedRoadmap.paused === null, `expected paused=null on disk, got ${resumedRoadmap.paused}`);
  await shot("supervisor-resumed");
  summary.steps.push({ step: "resume_supervisor", status: "pass", paused_on_disk: resumedRoadmap.paused });

  // 4. Verify network-wait label renders for active waiting mission with wait_kind=network (via intercepted GET)
  const networkWaitRoute = async (route) => {
    const resp = await route.fetch();
    const json = await resp.json();
    await route.fulfill({
      response: resp,
      json: { ...json, state: "waiting", wait_kind: "network" },
    });
  };
  await page.route(/\/api\/coding\/relay-monitor\?/, networkWaitRoute);
  await monitor.getByText("in attesa della rete").waitFor();
  await shot("supervisor-network-wait");
  await page.unroute(/\/api\/coding\/relay-monitor\?/, networkWaitRoute);
  await controls.getByText("Ciclo 284 in corso").waitFor();
  summary.steps.push({ step: "network_wait_label", status: "pass" });

  // 5. Click Riavvia supervisore and verify RESTART file creation WITHOUT STOP
  await restartBtn.click();
  await controls.getByText("Riavvio richiesto").waitFor();
  const restartText = (await readFile(join(continuityDir, "RESTART"), "utf8")).trim();
  assert(restartText.length > 0, "RESTART file was not written");
  const stopExistsAfterRestart = await access(join(continuityDir, "STOP")).then(() => true, () => false);
  assert(!stopExistsAfterRestart, "STOP file must not be written on restart");
  await shot("supervisor-restart-requested");
  summary.steps.push({ step: "restart_writes_RESTART_without_STOP", status: "pass", restart_timestamp: restartText });

  // 6. Click Ferma supervisore, confirm in dialog, verify STOP file creation, then Riprendi supervisore
  await stopBtn.click();
  const stopDialog = controls.getByRole("alertdialog", { name: "Conferma arresto" });
  await stopDialog.waitFor();
  await stopDialog.getByRole("button", { name: "Conferma arresto", exact: true }).click();
  await controls.getByText("Arresto richiesto").waitFor();
  const stopText = (await readFile(join(continuityDir, "STOP"), "utf8")).trim();
  assert(stopText.length > 0, "STOP file was not written");
  await shot("supervisor-stop-confirmed");
  await resumeBtn.click();
  await controls.getByText("Riavvio richiesto").waitFor();
  const stopExistsAfterResume = await access(join(continuityDir, "STOP")).then(() => true, () => false);
  assert(!stopExistsAfterResume, "STOP file should be cleared after resume");
  summary.steps.push({
    step: "confirmed_stop_and_coherent_resume",
    status: "pass",
    stop_timestamp: stopText,
  });

  // 7. Stopped-owner restart: release serve.lock, verify owner_down in UI, click restart, and confirm 1 host-ops start request
  lockHolder.kill("SIGTERM");
  await monitor.getByText("owner process not running").waitFor();
  await rm(join(continuityDir, "RESTART"), { force: true });
  await restartBtn.click();
  await controls.getByText("Avvio richiesto").waitFor();
  const spoolRequests = await readdir(join(spoolDir, "requests"));
  assert(spoolRequests.length === 1, `expected 1 host-ops start request in spool, got ${spoolRequests.length}`);
  await shot("supervisor-stopped-owner-restart-spool");
  summary.steps.push({
    step: "stopped_owner_restart_enqueues_hostops_start",
    status: "pass",
    spool_requests_count: spoolRequests.length,
  });

  // 7b. Spec 497: real redacted Relay launch_error renders short and once, and clears when a subsequent launch succeeds
  const missionId497 = "m-20261221T000000Z-497aaa";
  const syntheticSecret = "sk-" + "secret12345678901234567890";
  const seedLaunchErr = spawnSync(python, ["-c", [
    "import importlib.util, json, sys; from pathlib import Path; from datetime import UTC, datetime",
    "spec = importlib.util.spec_from_file_location('relay_continuity', Path(sys.argv[1]) / 'scripts' / 'relay_continuity.py')",
    "rc = importlib.util.module_from_spec(spec); sys.modules['relay_continuity'] = rc; spec.loader.exec_module(rc)",
    "root = Path(sys.argv[2]); mid = sys.argv[3]; secret = sys.argv[4]; now = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)",
    "(root / 'missions').mkdir(parents=True, exist_ok=True)",
    "(root / 'missions' / f'{mid}.json').write_text(json.dumps({'schema': rc.MISSION_SCHEMA, 'id': mid, 'authority': 'L20261103141101-7c11', 'submitted_at': rc.iso(now), 'session': None, 'repo': '/repo', 'tasks': [{'text': 'Roadmap continuation cycle 284.'}]}))",
    "st = rc.default_state(); st['mission'] = {'id': mid, 'next': 0, 'total': 1, 'done': []}; st['phase'] = 'held'",
    "st['hold'] = {'reason': 'attempt_unresolved', 'at': rc.iso(now), 'attempt': 1, 'turn': None}",
    "st['last_launch_error'] = {'message': f'OSError: Device or resource busy on permissions.toml; OPENAI_API_KEY={secret}', 'attempt_id': 'rc-497', 'ts': rc.iso(now)}",
    "rc.Store(root / 'missions' / mid).save(st, now)",
  ].join("; "), root, continuityDir, missionId497, syntheticSecret], { encoding: "utf8" });
  assert(seedLaunchErr.status === 0, `seedLaunchErr failed: ${seedLaunchErr.stderr}`);
  const launchErrBanner = monitor.locator(".coding-relay-launch-error");
  await launchErrBanner.waitFor();
  const launchErrText = await launchErrBanner.innerText();
  assert(launchErrText.includes("OSError: Device or resource busy"), `unexpected launch_error banner text: ${launchErrText}`);
  assert(!launchErrText.includes(syntheticSecret), "secret leaked to launch_error banner");
  assert((await monitor.getByText("OSError: Device or resource busy").count()) === 1, "launch_error must render once");
  await shot("supervisor-launch-error-once");

  const clearLaunchErr = spawnSync(python, ["-c", [
    "import importlib.util, sys; from pathlib import Path; from datetime import UTC, datetime",
    "spec = importlib.util.spec_from_file_location('relay_continuity', Path(sys.argv[1]) / 'scripts' / 'relay_continuity.py')",
    "rc = importlib.util.module_from_spec(spec); sys.modules['relay_continuity'] = rc; spec.loader.exec_module(rc)",
    "store = rc.Store(Path(sys.argv[2]) / 'missions' / sys.argv[3]); st = store.load()",
    "st['phase'] = 'running'; st['hold'] = None; st['last_launch_error'] = None",
    "store.save(st, datetime(2026, 12, 21, 0, 1, tzinfo=UTC))",
  ].join("; "), root, continuityDir, missionId497], { encoding: "utf8" });
  assert(clearLaunchErr.status === 0, `clearLaunchErr failed: ${clearLaunchErr.stderr}`);
  await launchErrBanner.waitFor({ state: "detached" });
  await rm(join(continuityDir, "missions", `${missionId497}.json`), { force: true });
  await rm(join(continuityDir, "missions", missionId497), { recursive: true, force: true });
  summary.steps.push({ step: "launch_error_rendered_once_and_cleared", status: "pass" });

  // 5. Answer the open maintainer question by clicking the recommended option button
  const optionBtn = questions.getByRole("button", { name: /Controlli diretti in UI \(consigliata\)/ });
  await optionBtn.click();
  await questions.waitFor({ state: "detached" });
  const ledgerLines = (await readFile(join(controlDir, "ledger.jsonl"), "utf8"))
    .trim()
    .split("\n")
    .map((line) => JSON.parse(line));
  const decision = ledgerLines.find((entry) => entry.kind === "decision" && (entry.supersedes ?? []).includes(questionId));
  assert(decision, "decision entry superseding the question was not written to ledger");
  await shot("question-answered-and-cleared");
  summary.steps.push({ step: "answer_open_question_via_option_button", status: "pass", decision_id: decision.id });

  // 6. Spec 403: open Capability Provenance tracer, submit a query, and verify verdict + summary render
  const provenanceDetails = page.locator("[data-capability-provenance]");
  await provenanceDetails.getByText("Traccia origine funzionalità").click();
  const provenanceInput = provenanceDetails.getByLabel("Cerca funzionalità o spec");
  await provenanceInput.fill("runtime-estimate");
  assert(await provenanceDetails.getByRole("button", { name: "Traccia", exact: true }).isEnabled(), "Traccia button is not enabled");
  const provenanceResponsePromise = page.waitForResponse(
    (resp) => resp.url().includes("/api/coding/capability-provenance") && resp.request().method() === "GET",
  );
  // The floating Bubu launcher sits over the bottom-right corner where this last panel's button lands, so the
  // walk submits the form from the visible search field with Enter, as a keyboard user would.
  await provenanceInput.press("Enter");
  const provenanceResponse = await provenanceResponsePromise;
  assert(provenanceResponse.status() === 200, `expected 200 from capability-provenance, got ${provenanceResponse.status()}`);
  await provenanceDetails.locator("[data-provenance-verdict]").waitFor();
  await provenanceDetails.locator("[data-provenance-summary]").waitFor();
  await shot("capability-provenance-traced");
  summary.steps.push({ step: "trace_capability_provenance", status: "pass" });

  assert(summary.console_errors.length === 0, `console errors: ${JSON.stringify(summary.console_errors)}`);
  assert(summary.page_errors.length === 0, `page errors: ${JSON.stringify(summary.page_errors)}`);
  summary.passed = summary.steps.length === 10 && summary.steps.every((s) => s.status === "pass");
  await context.close();
} finally {
  await browser?.close();
  if (lockHolder.exitCode === null) lockHolder.kill("SIGKILL");
  server.kill("SIGTERM");
  for (let i = 0; i < 20 && server.exitCode === null; i++) await delay(250);
  if (server.exitCode === null) server.kill("SIGKILL");
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
  summary.finished_at = new Date().toISOString();
  summary.passed = Boolean(summary.passed) && summary.console_errors.length === 0 && summary.page_errors.length === 0;
  await writeFile(join(evidence, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
  process.exitCode = summary.passed ? 0 : 1;
}
console.log(JSON.stringify({ head, browser: summary.browser, passed: summary.passed, steps: summary.steps }));
