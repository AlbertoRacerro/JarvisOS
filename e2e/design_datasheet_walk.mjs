#!/usr/bin/env node
// Spec 510 Design Engineering Datasheet UI browser walk:
// Clean browser profile at `/` -> select project -> Design -> select component
// -> Governance drawer -> "Scheda tecnica" -> verify component sheet & version sheet
// -> verify missing data ("manca il dato"), HOLD, provenance, print, Markdown & JSON downloads.

import { existsSync, openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/design_datasheet_walk.mjs <evidence-dir>");
  process.exit(0);
}
if (!process.argv[2]) {
  throw new Error("usage: node e2e/design_datasheet_walk.mjs <evidence-dir>");
}

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const localVenvPython = join(backend, ".venv/bin/python");
const python =
  process.env.JARVISOS_PROOF_PYTHON ??
  (existsSync(localVenvPython) ? localVenvPython : "python3");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8794);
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
const data = await mkdtemp(join(tmpdir(), "jarvisos-510-"));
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
  walk: "design_datasheet",
  head: spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim(),
  steps: [],
  screenshots: [],
  downloads: [],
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

  const get = async (path) => {
    const r = await fetch(`${base}${path}`);
    if (!r.ok) throw new Error(`${path}: ${r.status} ${await r.text()}`);
    return r.json();
  };

  const ws = await post("/workspaces", { name: "Datasheet Proof", slug: "datasheet-proof" });
  const versions = await get(`/workspaces/${encodeURIComponent(ws.id)}/design-versions`);
  const activeVersion = Array.isArray(versions) ? versions[0] : versions.versions?.[0];
  if (!activeVersion?.id) {
    throw new Error("Could not find initial design version for Datasheet Proof");
  }
  const comp = await post(
    `/workspaces/${encodeURIComponent(ws.id)}/design-versions/${encodeURIComponent(activeVersion.id)}/components`,
    { name: "Main Vessel", parent_id: null, expected_active_version_id: activeVersion.id }
  );
  summary.steps.push(`Seeded project ${ws.id}, version ${activeVersion.id}, component ${comp.id}`);

  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 }, acceptDownloads: true });
  const page = await context.newPage();
  page.setDefaultTimeout(30000);
  page.on("pageerror", (err) => summary.page_errors.push(String(err)));
  page.on("response", (resp) => {
    if (resp.status() >= 500) {
      summary.http_5xx.push(`${resp.status()} ${resp.url()}`);
    }
  });

  await page.addInitScript(() => {
    window.__printCalled = 0;
    window.print = () => {
      window.__printCalled += 1;
    };
  });

  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const picker = page.getByLabel("Project", { exact: true });
  if (await picker.count()) {
    await picker.selectOption({ label: "Datasheet Proof" });
  }

  await page
    .getByRole("navigation", { name: "Primary navigation" })
    .getByRole("link", { name: "Design", exact: true })
    .click();
  await page.locator(".design-project").waitFor();

  // Switch to Modello 3D space and select the seeded component in the Model tree
  await page.getByRole("button", { name: "Modello 3D", exact: true }).click();
  const compEntry = page.getByRole("treeitem", { name: /^Main Vessel\b/ }).first();
  await compEntry.waitFor();
  await compEntry.click();

  // Open Governance drawer -> click "Scheda tecnica"
  const govBtn = page.getByRole("button", { name: "Governance del progetto", exact: true });
  await govBtn.waitFor();
  await govBtn.click();

  const drawer = page.getByRole("complementary", { name: "Governance del progetto" });
  await drawer.waitFor();
  await drawer.getByLabel("Titolo HOLD", { exact: true }).fill("Verificare tolleranza flangia");
  await drawer.getByLabel("Categoria HOLD", { exact: true }).selectOption("geometry");
  await drawer.getByLabel("Responsabile HOLD", { exact: true }).fill("Team Meccanica");
  await drawer.getByLabel("Impatto HOLD", { exact: true }).fill("Tenuta guarnizione");
  await drawer.getByRole("button", { name: "Aggiungi HOLD", exact: true }).click();
  await drawer.locator("li.design-governance__hold").filter({ hasText: "Verificare tolleranza flangia" }).waitFor();
  await drawer.getByRole("button", { name: "Scheda tecnica", exact: true }).click();

  const dialog = page.getByRole("dialog", { name: "Scheda tecnica" });
  await dialog.waitFor();
  await dialog.getByText("Verificare tolleranza flangia").waitFor();
  await dialog.getByText("manca il dato").first().waitFor();
  await dialog.getByRole("note").waitFor();
  await dialog.getByText("Ambito: component", { exact: true }).waitFor();
  await dialog.getByText("Governance (Contesto di progetto/versione").waitFor();
  await page.screenshot({ path: join(evidence, "datasheet-component.png") });
  summary.screenshots.push("datasheet-component.png");
  summary.steps.push("Opened Scheda tecnica dialog on selected Component scope and verified HOLD, missing-data markers, attribution note, and version-level governance framing");

  // Switch explicitly to Versione scope and verify
  await dialog.getByRole("button", { name: "Versione", exact: true }).click();
  await dialog.getByText("Ambito: version", { exact: true }).waitFor();
  await dialog.getByText(`Componente: Main Vessel (${comp.id})`).waitFor();
  await page.screenshot({ path: join(evidence, "datasheet-version.png") });
  summary.screenshots.push("datasheet-version.png");
  summary.steps.push("Switched to Versione scope and verified component listing and identity");

  // Switch back to Componente scope to verify round-trip toggle
  const compScopeBtn = dialog.getByRole("button", { name: "Componente", exact: true });
  await compScopeBtn.click();
  await dialog.getByText("Ambito: component", { exact: true }).waitFor();
  summary.steps.push("Switched back to Componente scope and verified round-trip toggle");

  // Exercise Print
  await dialog.getByRole("button", { name: "Stampa", exact: true }).click();
  const printCount = await page.evaluate(() => window.__printCalled);
  if (printCount < 1) {
    throw new Error(`Expected window.print to be invoked, got ${printCount}`);
  }
  summary.steps.push(`Verified Stampa invoked window.print (${printCount})`);

  // Exercise Markdown download
  const [mdDownload] = await Promise.all([
    page.waitForEvent("download"),
    dialog.getByRole("button", { name: "Scarica Markdown (.md)", exact: true }).click(),
  ]);
  const mdPath = join(evidence, mdDownload.suggestedFilename());
  await mdDownload.saveAs(mdPath);
  const mdText = await readFile(mdPath, "utf8");
  if (!mdText.includes("Verificare tolleranza flangia") || !mdText.includes("manca il dato")) {
    throw new Error("Markdown export missing expected HOLD or missing-data marker");
  }
  summary.downloads.push(mdDownload.suggestedFilename());
  summary.steps.push(`Downloaded and verified Markdown export (${mdDownload.suggestedFilename()})`);

  // Exercise JSON download
  const [jsonDownload] = await Promise.all([
    page.waitForEvent("download"),
    dialog.getByRole("button", { name: "Scarica JSON (.json)", exact: true }).click(),
  ]);
  const jsonPath = join(evidence, jsonDownload.suggestedFilename());
  await jsonDownload.saveAs(jsonPath);
  const jsonObj = JSON.parse(await readFile(jsonPath, "utf8"));
  if (jsonObj.project_id !== ws.id || jsonObj.version_id !== activeVersion.id) {
    throw new Error("JSON export identity mismatch");
  }
  if (!jsonObj.governance?.holds?.some((h) => h.title === "Verificare tolleranza flangia")) {
    throw new Error("JSON export missing expected HOLD");
  }
  summary.downloads.push(jsonDownload.suggestedFilename());
  summary.steps.push(`Downloaded and verified JSON export (${jsonDownload.suggestedFilename()})`);

  // Close dialog
  await dialog.getByRole("button", { name: "Chiudi scheda tecnica", exact: true }).click();
  await dialog.waitFor({ state: "detached" });
  summary.steps.push("Closed Scheda tecnica dialog cleanly");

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
console.log(`design datasheet walk passed: ${evidence}`);
