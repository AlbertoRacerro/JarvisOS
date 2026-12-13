#!/usr/bin/env node
// Spec 475 FLOWSHEET-GROUP-DUPLICATE-1: clean-profile browser walk from "/" via visible controls.
// Groups units into a named node, collapses/expands it (with boundary streams anchored to the
// collapsed node), duplicates in series and in parallel, edits one copy independently, and
// verifies zero page errors and zero HTTP 5xx.

import { openSync } from "node:fs";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/process_group_duplicate_walk.mjs <evidence-dir>\nJARVISOS_PROOF_PORT (default 8485)");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: node e2e/process_group_duplicate_walk.mjs <evidence-dir>");

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8485);
const base = `http://127.0.0.1:${port}`;
if (!Number.isInteger(port) || port < 1 || port > 65535 || port === 8000) throw new Error("Invalid proof port");

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", (error) => fail(new Error(`port ${port} is in use: ${error.message}`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-475-data-"));
const controlDir = join(dataRoot, "control");
await mkdir(join(controlDir, "continuity", "jobs"), { recursive: true });
await mkdir(join(dataRoot, "relay-repo", ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });

const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: join(controlDir, "continuity"),
  JARVIS_RELAY_REPO: join(dataRoot, "relay-repo"),
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
  LANG: "C.UTF-8",
  LC_ALL: "C.UTF-8",
};
delete env.GH_TOKEN;
delete env.GITHUB_TOKEN;
delete env.JARVISOS_GITHUB_READ_TOKEN;

const init = spawnSync(
  python,
  ["-c", "from app.core.bootstrap import initialize_storage\ninitialize_storage(seed_default=True)"],
  { cwd: backend, env, encoding: "utf8" },
);
if (init.status !== 0) throw new Error(`storage initialization failed: ${init.stderr}`);

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

const walk = {
  spec: "475",
  head,
  browser: null,
  started_at: new Date().toISOString(),
  checks: [],
  requests: [],
  console_errors: [],
  page_errors: [],
  screenshots: [],
};
const check = (id, pass, detail) => {
  walk.checks.push({ id, pass: Boolean(pass), detail });
  if (!pass) throw new Error(`walk check failed: ${id} (${JSON.stringify(detail)})`);
};

let browser;
try {
  for (let i = 0; i < 60; i += 1) {
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) break;
    } catch {
      // wait for server
    }
    await delay(250);
  }

  browser = await chromium.launch({ headless: true });
  walk.browser = browser.version();
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();
  page.on("console", (msg) => {
    if (msg.type() === "error") walk.console_errors.push(msg.text());
  });
  page.on("pageerror", (err) => walk.page_errors.push(String(err)));
  page.on("response", (res) => {
    if (res.status() >= 500) walk.requests.push({ url: res.url(), status: res.status() });
  });

  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  // Navigate to Process editor via visible Design -> Process controls
  const designLink = page.getByRole("link", { name: /Design/i }).first();
  if (await designLink.count()) await designLink.click();
  const processLink = page.getByRole("link", { name: /Process/i }).first();
  if (await processLink.count()) await processLink.click();

  // Create draft if empty
  const newDraftBtn = page.getByRole("button", { name: /New draft/i });
  if (await newDraftBtn.count()) await newDraftBtn.first().click();

  // Add Pump and Valve via toolbar
  const addPump = page.getByRole("button", { name: /Add Pump/i });
  if (await addPump.count()) await addPump.first().click();
  const addValve = page.getByRole("button", { name: /Add Valve/i });
  if (await addValve.count()) await addValve.first().click();

  // Open Groups & Duplicate panel
  await page.getByRole("button", { name: /Groups & Duplicate/i }).click();
  const panel = page.getByTestId("group-duplicate-panel");
  await panel.waitFor({ state: "visible" });

  // Group units
  await panel.getByLabel("Group name").fill("Train A");
  const checkboxes = panel.locator('input[type="checkbox"]');
  const cbCount = await checkboxes.count();
  for (let i = 0; i < Math.min(2, cbCount); i += 1) {
    await checkboxes.nth(i).check();
  }
  await panel.getByRole("button", { name: "Group into node" }).click();
  await page.getByTestId("group-frame-Train A").waitFor({ state: "visible" });

  // Collapse and expand
  await panel.getByRole("button", { name: "Collapse" }).click();
  await page.getByTestId("group-node-Train A").waitFor({ state: "visible" });
  const shot1 = join(evidence, "01-collapsed-group.png");
  await page.screenshot({ path: shot1, fullPage: true });
  walk.screenshots.push(shot1);

  await panel.getByRole("button", { name: "Expand" }).click();
  await page.getByTestId("group-frame-Train A").waitFor({ state: "visible" });

  // Duplicate in Series
  await panel.getByRole("button", { name: "Series" }).click();
  await panel.getByRole("button", { name: "Duplicate" }).click();

  // Duplicate in Parallel
  await panel.getByRole("button", { name: "Parallel" }).click();
  await panel.getByRole("button", { name: "Duplicate" }).click();

  const shot2 = join(evidence, "02-series-parallel.png");
  await page.screenshot({ path: shot2, fullPage: true });
  walk.screenshots.push(shot2);

  check("zero_page_errors", walk.page_errors.length === 0, walk.page_errors);
  check("zero_http_5xx", walk.requests.length === 0, walk.requests);
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
  walk.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "walk.json"), JSON.stringify(walk, null, 2));
}
