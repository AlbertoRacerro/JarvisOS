#!/usr/bin/env node
// Spec 456: Coding → Runtime shows titles and git-derived states for pruned specs.
//   JARVISOS_PROOF_PYTHON=<backend venv python> JARVISOS_PROOF_PORT=<free port> node e2e/coding_closed_specs_walk.mjs <evidence-dir>
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

const root = resolve(new URL("../", import.meta.url).pathname), backend = join(root, "backend");
const evidence = resolve(process.argv[2] ?? "");
if (!process.argv[2]) throw new Error("usage: coding_closed_specs_walk.mjs <evidence-dir>");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8456), base = `http://127.0.0.1:${port}`;
const assert = (ok, message) => { if (!ok) throw new Error(message); };
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
await mkdir(evidence, { recursive: true });
const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-456-data-"));
const controlDir = join(evidence, "control"), continuity = join(controlDir, "continuity");
const relayRepo = join(dataRoot, "relay-repo");
await mkdir(continuity, { recursive: true });
await mkdir(join(relayRepo, ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
const plan = { schema: "plan.v1", updated_at: new Date().toISOString(), goal: "Verificare gli stati delle specifiche chiuse",
  steps: [{ title: "Controllare una specifica chiusa", state: "done", specs: ["446"] }] };
await writeFile(join(continuity, "plan.json"), `${JSON.stringify(plan, null, 2)}\n`);
const env = { ...process.env, PYTHONPATH: backend, JARVISOS_DATA_ROOT: dataRoot, JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: continuity, JARVIS_RELAY_REPO: relayRepo, XDG_STATE_HOME: join(dataRoot, "host"), LOCALAPPDATA: join(dataRoot, "host") };
for (const key of ["GH_TOKEN", "GITHUB_TOKEN", "JARVISOS_GITHUB_READ_TOKEN"]) delete env[key];
await new Promise((ok, fail) => { const s = createServer().once("error", () => fail(new Error(`port ${port} is in use`))).once("listening", () => s.close(ok)).listen(port, "127.0.0.1"); });
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();
const fixture = (id) => {
  const file = spawnSync("git", ["ls-files", `docs/specs/${id}-*.md`], { cwd: root, encoding: "utf8" }).stdout.trim();
  assert(file && !file.includes("\n"), `expected one tracked spec file for ${id}`);
  const heading = readFile(join(root, file), "utf8");
  return heading.then((body) => {
    const raw = body.split("\n", 1)[0].replace(/^#\s+\d+\s*[—–:-]\s*/, "").trim();
    const title = /^[A-Z0-9-]+$/.test(raw)
      ? raw.replace(/-\d+$/, "").split("-").map((part) => part[0] + part.slice(1).toLowerCase()).join(" ")
      : raw;
    return { id, title, file };
  });
};
const fixtures = await Promise.all(["450", "451", "446"].map(fixture));
const merges = spawnSync("git", ["log", "--first-parent", "--merges", "--format=%cs %s"], { cwd: root, encoding: "utf8" }).stdout;
for (const id of ["450", "451"]) assert(merges.split("\n").some((line) => line.startsWith("2026-12-07 ") && line.includes(`impl/${id}-`)), `${id} lacks a 2026-12-07 impl merge fixture`);
assert(!merges.split("\n").some((line) => line.includes("impl/446-")), "446 is not an older closed fixture");
const init = spawnSync(python, ["-c", "from app.core.database import initialize_database; from app.modules.workspaces.service import create_workspace, default_workspace_payload; initialize_database(); create_workspace(default_workspace_payload())"], { cwd: backend, env, encoding: "utf8" });
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], { cwd: backend, env, stdio: ["ignore", log, log] });
const summary = { spec: "456", head, dirty, data_root: "isolated temporary root; plan under evidence control root", assertions: [], screenshots: [], console_errors: [], page_errors: [] };
let browser;
try {
  for (let i = 0; ; i++) { assert(server.exitCode === null, "backend exited"); try { if ((await fetch(`${base}/health`)).ok) break; } catch {} assert(i < 120, "backend did not become healthy"); await delay(500); }
  browser = await chromium.launch({ headless: true }); summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } }), page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (m) => { if (m.type() === "error") summary.console_errors.push(m.text()); });
  page.on("pageerror", (e) => summary.page_errors.push(String(e)));
  const shot = async (name) => { const file = join(evidence, `${name}.png`); await page.screenshot({ path: file, fullPage: true }); summary.screenshots.push(file.slice(evidence.length + 1)); };
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const create = page.getByRole("button", { name: "Create workspace", exact: true });
  if (await create.isVisible()) { await page.getByLabel("Workspace name").fill("Closed Specs Proof"); await create.click(); }
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Coding", exact: true }).click();
  await page.getByRole("navigation", { name: "Coding destinations" }).getByRole("link", { name: "Runtime", exact: true }).click();
  const recent = page.getByRole("region", { name: "Recent work" }); await recent.locator(".coding-work-row").first().waitFor();
  for (const f of fixtures.slice(0, 2)) {
    const row = recent.locator("summary").filter({ hasText: f.title });
    const rowCount = await row.count();
    const rowState = rowCount === 1 ? await row.locator(".coding-state").innerText() : "";
    const rowId = rowCount === 1 ? await row.locator(".coding-work-id").innerText() : "";
    assert(rowCount === 1 && rowId === f.id && rowState === "Merged", `recent work missing ${f.id} title/Merged: count=${rowCount}, id=${rowId}, state=${rowState}`);
    summary.assertions.push({ surface: "recent_work", id: f.id, title: f.title, state: "Merged", pass: true });
  }
  await recent.scrollIntoViewIfNeeded(); await shot("coding-runtime-recent-work");
  const planRegion = page.getByRole("region", { name: "Up next" }).getByRole("region", { name: "Il percorso" });
  await planRegion.waitFor();
  const planEntry = planRegion.locator(".coding-plan-spec").filter({ hasText: "446" });
  assert(await planEntry.count() === 1 && (await planEntry.innerText()).includes(fixtures[2].title) && (await planEntry.locator(".coding-state").innerText()) === "Closed", `plan missing 446 title/Closed`);
  summary.assertions.push({ surface: "coordinator_plan", id: "446", title: fixtures[2].title, state: "Closed", pass: true });
  await planRegion.scrollIntoViewIfNeeded(); await shot("coding-runtime-older-closed-plan");
  assert(!/Not in registry|no registry state/i.test(await page.locator("body").innerText()), "registry fallback wording is visible");
  assert(!summary.console_errors.length && !summary.page_errors.length, `browser errors: ${JSON.stringify(summary.console_errors.concat(summary.page_errors))}`);
  summary.passed = true; await context.close();
} catch (error) { summary.error = String(error); throw error; }
finally {
  await browser?.close(); server.kill("SIGTERM");
  for (let i = 0; i < 20 && server.exitCode === null; i++) await delay(250);
  if (server.exitCode === null) server.kill("SIGKILL");
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
  summary.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
}
console.log(JSON.stringify({ head, passed: summary.passed, assertions: summary.assertions }));
