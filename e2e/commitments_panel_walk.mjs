#!/usr/bin/env node
// Spec 494: clean-profile Coding → Runtime register walk with a temporary control root.
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (!process.argv[2]) throw new Error("usage: commitments_panel_walk.mjs <evidence-dir>");
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend"), evidence = resolve(process.argv[2]);
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8494), base = `http://127.0.0.1:${port}`;
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });
const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-494-data-"));
const controlDir = join(dataRoot, "control"), continuity = join(controlDir, "continuity");
const relayRepo = join(dataRoot, "relay-repo");
await mkdir(join(controlDir, "commitments"), { recursive: true });
await mkdir(continuity, { recursive: true });
await mkdir(join(relayRepo, ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true });
const old = new Date(Date.now() - 40 * 86_400_000).toISOString();
const now = new Date().toISOString();
const event = (op, id, fields, ts = now) => JSON.stringify({ schema: "commitments.v1", op, id, ts, ...fields });
await writeFile(join(controlDir, "commitments", "events.jsonl"), [
  event("add", "R-1", { kind: "task", text: "Controllare le prove", lane: "backend" }, old),
  event("add", "R-2", { kind: "task", text: "Confermare il risultato", lane: "backend" }),
  event("done", "R-2", { proof: { guard: "backend/tests/test_guard.py" } }),
  event("add", "R-3", { kind: "task", text: "Rivedere il controllo", lane: "backend" }),
  event("done", "R-3", { proof: { guard: "backend/tests/test_guard.py" } }),
  event("reopen", "R-3", { reason: "guard missing" }),
].join("\n") + "\n");
const env = { ...process.env, PYTHONPATH: backend, JARVISOS_DATA_ROOT: dataRoot, JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: continuity, JARVIS_RELAY_REPO: relayRepo, XDG_STATE_HOME: join(dataRoot, "host"), LOCALAPPDATA: join(dataRoot, "host") };
for (const key of ["GH_TOKEN", "GITHUB_TOKEN", "JARVISOS_GITHUB_READ_TOKEN"]) delete env[key];
await new Promise((ok, fail) => { const socket = createServer().once("error", () => fail(new Error(`port ${port} is in use`)))
  .once("listening", () => socket.close(ok)).listen(port, "127.0.0.1"); });
const init = spawnSync(python, ["-c", "from app.core.database import initialize_database; from app.modules.workspaces.service import create_workspace, default_workspace_payload; initialize_database(); create_workspace(default_workspace_payload())"], { cwd: backend, env, encoding: "utf8" });
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", log, log] });
const summary = { spec: "494", head: spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim(),
  passed: false, screenshots: [], console_errors: [], page_errors: [], commitments_responses: [] };
let browser;
try {
  for (let i = 0; ; i++) { assert(server.exitCode === null, "backend exited");
    try { if ((await fetch(`${base}/health`)).ok) break; } catch { /* startup */ }
    assert(i < 120, "backend did not become healthy"); await delay(500); }
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage(); page.setDefaultTimeout(30_000);
  const offlineRefFailures = new Set();
  page.on("response", (response) => {
    const url = new URL(response.url());
    if (url.pathname === "/api/coding/commitments") summary.commitments_responses.push(response.status());
    if (url.pathname === "/api/coding/repository/ref" && response.status() === 503) offlineRefFailures.add(response.url());
  });
  page.on("console", (m) => {
    if (m.type() !== "error") return;
    const url = m.location().url;
    if (offlineRefFailures.has(url) && m.text().includes("503")) return;
    summary.console_errors.push(m.text());
  });
  page.on("pageerror", (error) => summary.page_errors.push(String(error)));
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const create = page.getByRole("button", { name: "Create workspace", exact: true });
  if (await create.isVisible()) { await page.getByLabel("Workspace name").fill("Register Proof"); await create.click(); }
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Coding", exact: true }).click();
  await page.getByRole("navigation", { name: "Coding destinations" }).getByRole("link", { name: "Runtime", exact: true }).click();
  const panel = page.getByRole("region", { name: "Richieste e regole" }); await panel.waitFor();
  for (const [tab, content] of [["Aperte", "Controllare le prove"], ["Chiuse con prova", "Confermare il risultato"],
    ["Riaperte", "Rivedere il controllo"], ["Ferme", "Controllare le prove"]]) {
    await panel.getByRole("tab", { name: new RegExp(`^${tab}`) }).click();
    await panel.getByRole("tabpanel").getByText(content, { exact: true }).waitFor();
  }
  const shown = await panel.innerText();
  assert(!/\bR-[\w-]+\b|\bL20\w+\b|#\d+|\/home\//.test(shown), "raw references are visible");
  const shot = join(evidence, "coding-commitments.png"); await panel.screenshot({ path: shot });
  summary.screenshots.push(shot.slice(evidence.length + 1));
  assert(summary.commitments_responses.length > 0 && summary.commitments_responses.every((status) => status === 200),
    "commitments API response failed");
  assert(!summary.console_errors.length && !summary.page_errors.length, "browser errors");
  summary.passed = true; await context.close();
} catch (error) { summary.error = String(error); throw error; }
finally { await browser?.close(); server.kill("SIGTERM");
  for (let i = 0; i < 20 && server.exitCode === null; i++) await delay(250);
  if (server.exitCode === null) server.kill("SIGKILL");
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
  await writeFile(join(evidence, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
}
console.log(JSON.stringify({ passed: summary.passed, screenshot: summary.screenshots }));
