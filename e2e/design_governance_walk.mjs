#!/usr/bin/env node
// DesignGovernance UI browser walk:
// Clean browser profile at `/` -> select project -> Design -> Governance drawer
// -> L0 -> add HOLD -> resolve HOLD -> delete HOLD -> Freeze version -> verify snapshot & level badge.

import { existsSync, openSync } from "node:fs";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/design_governance_walk.mjs <evidence-dir>");
  process.exit(0);
}
if (!process.argv[2]) {
  throw new Error("usage: node e2e/design_governance_walk.mjs <evidence-dir>");
}

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const localVenvPython = join(backend, ".venv/bin/python");
const python =
  process.env.JARVISOS_PROOF_PYTHON ??
  (existsSync(localVenvPython) ? localVenvPython : "python3");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8793);
const base = `http://127.0.0.1:${port}`;
if (!Number.isInteger(port) || port < 1 || port > 65535 || port === 8000) {
  throw new Error("Invalid proof port");
}

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", (error) => fail(new Error(`port ${port} is in use: ${error.message}`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });
const data = await mkdtemp(join(tmpdir(), "jarvisos-713-"));
await mkdir(join(data, "host"), { recursive: true, mode: 0o700 });

const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: data,
  XDG_STATE_HOME: join(data, "host"),
  LOCALAPPDATA: join(data, "host"),
};

const log = openSync(join(evidence, "backend.log"), "w");
const init = spawnSync(
  python,
  ["-c", "from app.core.database import initialize_database\ninitialize_database()"],
  { cwd: backend, env, encoding: "utf8" }
);
if (init.status !== 0) {
  throw new Error(`database initialization failed: ${init.stderr}`);
}

const server = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", log, log] }
);

const summary = {
  walk: "design_governance",
  head: spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim(),
  steps: [],
  screenshots: [],
  page_errors: [],
  http_5xx: [],
};

let browser;
let failure;
try {
  for (let i = 0; ; i++) {
    if (server.exitCode !== null) throw new Error("backend exited");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {
      // wait for uvicorn
    }
    if (i > 120) throw new Error("backend timeout");
    await delay(500);
  }

  const post = async (path, body) => {
    const r = await fetch(`${base}${path}`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error(`${path}: ${r.status} ${await r.text()}`);
    return r.json();
  };

  await post("/workspaces", { name: "Governance Proof", slug: "governance-proof" });

  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  page.setDefaultTimeout(30000);
  page.on("pageerror", (err) => summary.page_errors.push(String(err)));
  page.on("response", (resp) => {
    if (resp.status() >= 500) {
      summary.http_5xx.push(`${resp.status()} ${resp.url()}`);
    }
  });

  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const picker = page.getByLabel("Project", { exact: true });
  if (await picker.count()) {
    await picker.selectOption({ label: "Governance Proof" });
  }

  await page
    .getByRole("navigation", { name: "Primary navigation" })
    .getByRole("link", { name: "Design", exact: true })
    .click();
  await page.locator(".design-project").waitFor();

  const govBtn = page.getByRole("button", { name: "Governance del progetto", exact: true });
  await govBtn.waitFor();
  await govBtn.getByText("L0", { exact: true }).waitFor();
  await govBtn.click();

  const drawer = page.getByRole("complementary", { name: "Governance del progetto" });
  await drawer.waitFor();
  await drawer
    .getByRole("region", { name: "Livello di validazione" })
    .getByText("L0 · Concetto", { exact: true })
    .waitFor();
  summary.steps.push("Opened Design -> Governance drawer with initial L0 · Concetto level");

  // Add an explicit HOLD
  await drawer.getByLabel("Titolo HOLD", { exact: true }).fill("Verificare spessore parete");
  await drawer.getByLabel("Categoria HOLD", { exact: true }).selectOption("geometry");
  await drawer.getByLabel("Responsabile HOLD", { exact: true }).fill("Team Meccanica");
  await drawer.getByLabel("Impatto HOLD", { exact: true }).fill("Impatto su massa e rigidezza");
  await drawer.getByRole("button", { name: "Aggiungi HOLD", exact: true }).click();

  const holdItem = drawer.locator("li.design-governance__hold").filter({ hasText: "Verificare spessore parete" });
  await holdItem.waitFor();
  if ((await holdItem.getAttribute("data-status")) !== "open") {
    throw new Error("Expected newly created HOLD to have data-status='open'");
  }
  await govBtn.locator(".design-governance__holds-chip").getByText("1", { exact: true }).waitFor();
  await page.screenshot({ path: join(evidence, "hold.png") });
  summary.screenshots.push("hold.png");
  summary.steps.push("Added explicit HOLD and verified open status and chip count");

  // Resolve the HOLD
  await holdItem
    .getByLabel("Nota chiusura Verificare spessore parete", { exact: true })
    .fill("Spessore verificato 3 mm");
  await holdItem.getByRole("button", { name: "Risolvi", exact: true }).click();
  await drawer
    .locator('li.design-governance__hold[data-status="resolved"]')
    .filter({ hasText: "Verificare spessore parete" })
    .waitFor();
  await holdItem.getByText("Chiusura: Spessore verificato 3 mm", { exact: true }).waitFor();
  summary.steps.push("Resolved HOLD with resolution note");

  // Delete the HOLD
  await holdItem.getByRole("button", { name: "Elimina", exact: true }).click();
  await drawer.getByText("Nessun HOLD esplicito registrato.", { exact: true }).waitFor();
  if ((await holdItem.count()) !== 0) {
    throw new Error("Expected deleted HOLD to be removed from list");
  }
  summary.steps.push("Deleted HOLD and verified empty list");

  // Freeze the version
  await drawer.getByLabel("Etichetta congelamento", { exact: true }).fill("Baseline v1");
  await drawer.getByLabel("Nota congelamento", { exact: true }).fill("Prima baseline di prova");
  await drawer.getByRole("button", { name: "Congela versione", exact: true }).click();

  const freezeSection = drawer.getByRole("region", { name: "Congelamento e impatto modifiche" });
  await freezeSection.getByText("Baseline v1", { exact: true }).waitFor();
  await freezeSection.getByText("Prima baseline di prova", { exact: true }).waitFor();
  await freezeSection.getByText("Nessuna variazione rispetto al congelamento", { exact: true }).waitFor();
  await freezeSection.getByRole("button", { name: "Scongela", exact: true }).waitFor();
  await drawer.locator(".design-governance__badge").getByText(/^L[0-3]\s·/).waitFor();
  await page.screenshot({ path: join(evidence, "frozen.png") });
  summary.screenshots.push("frozen.png");
  summary.steps.push("Froze version and verified freeze snapshot and validation level badge");

  if (summary.page_errors.length > 0) {
    throw new Error(`Page errors recorded: ${summary.page_errors.join("; ")}`);
  }
  if (summary.http_5xx.length > 0) {
    throw new Error(`HTTP 5xx responses recorded: ${summary.http_5xx.join("; ")}`);
  }
} catch (error) {
  failure = error;
  summary.failure = String(error?.stack ?? error);
} finally {
  summary.result = failure ? "fail" : "pass";
  await writeFile(join(evidence, "evidence.json"), JSON.stringify(summary, null, 2) + "\n");
  await browser?.close();
  server.kill("SIGTERM");
  await delay(500);
  await rm(data, { recursive: true, force: true });
}

if (failure) throw failure;
console.log(`design governance walk passed: ${evidence}`);
