#!/usr/bin/env node
// Spec 412: clean-profile software-rendered Chromium walk of "Libreria di euristiche" on Memory Search.
// Starts at `/`, navigates via visible links Memory -> Ricerca, expands "Libreria di euristiche",
// queries a situation ("balance closure") and filters by domain, and verifies matching method insight
// and checklist render with zero console/page/HTTP errors.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PYTHON=<backend venv python> node e2e/engineering_heuristics_walk.mjs <evidence-dir>
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/engineering_heuristics_walk.mjs <evidence-dir>  (needs built frontend, Playwright)");
  process.exit(0);
}
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8412);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: engineering_heuristics_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-412-data-"));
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
};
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

const seed = `
from app.core.database import initialize_database
from app.modules.workspaces.service import create_workspace, default_workspace_payload
initialize_database()
create_workspace(default_workspace_payload())
`;
const init = spawnSync(python, ["-c", seed], { cwd: backend, env, encoding: "utf8" });
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", log, log] },
);

const summary = {
  spec: "412",
  head,
  browser: null,
  started_at: new Date().toISOString(),
  console_errors: [],
  page_errors: [],
  http_errors: [],
  screenshots: [],
  steps: [],
};

let browser;
try {
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "backend exited");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {
      /* starting */
    }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }
  browser = await chromium.launch({
    headless: true,
    args: ["--disable-gpu", "--use-gl=angle", "--use-angle=swiftshader"],
  });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (m) => { if (m.type() === "error") summary.console_errors.push(m.text()); });
  page.on("pageerror", (e) => summary.page_errors.push(String(e)));
  page.on("response", (res) => { if (res.status() >= 400) summary.http_errors.push(`${res.status()} ${res.url()}`); });

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };

  // 1. From `/` open Memory -> Ricerca via visible controls
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await page.getByRole("link", { name: "Memory", exact: true }).click();
  await page.getByRole("link", { name: "Ricerca", exact: true }).click();
  await page.getByRole("heading", { name: "Ricerca", level: 1 }).waitFor();
  summary.steps.push({ step: "open_memory_search_from_root", status: "pass" });

  // 2. Verify "Libreria di euristiche" starts collapsed, then expand it
  const details = page.locator("details.memory-search__heuristics");
  await details.waitFor();
  assert((await details.getAttribute("open")) === null, "HeuristicsLibrary should start collapsed");
  await details.locator("summary", { hasText: "Libreria di euristiche" }).click();
  await page.getByLabel("Cerca per situazione").waitFor();
  await page.locator(".memory-search__heuristics-item").first().waitFor();
  await shot("heuristics-expanded");
  summary.steps.push({ step: "expand_heuristics_library", status: "pass" });

  // 3. Query "balance closure" and verify method insight + checklist render
  await page.getByLabel("Cerca per situazione").fill("balance closure");
  await page.getByRole("button", { name: "Cerca euristiche" }).click();
  await page.getByText("Verify mass, species, and energy balance closure first").waitFor();
  const checklistCount = await page.locator(".memory-search__heuristics-checklist li").count();
  assert(checklistCount >= 2, `expected >= 2 checklist bullets, got ${checklistCount}`);
  await shot("heuristics-query-balance");
  summary.steps.push({ step: "query_balance_closure_heuristic", status: "pass", checklistCount });

  // 4. Filter by domain "cfd" with empty query and verify cfd heuristic appears
  await page.getByLabel("Cerca per situazione").fill("");
  await page.getByLabel("Dominio euristiche").selectOption("cfd");
  await page.getByText("Check dimensionless groups and regime crossings before scaling").waitFor();
  await shot("heuristics-domain-cfd");
  summary.steps.push({ step: "filter_domain_cfd", status: "pass" });

  assert(summary.console_errors.length === 0, `console errors: ${summary.console_errors.join("; ")}`);
  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join("; ")}`);
  assert(summary.http_errors.length === 0, `http errors: ${summary.http_errors.join("; ")}`);
  summary.status = "pass";
  summary.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2));
  console.log("412 engineering heuristics walk: PASS");
} catch (error) {
  summary.status = "fail";
  summary.error = String(error);
  summary.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2));
  throw error;
} finally {
  await browser?.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
}
