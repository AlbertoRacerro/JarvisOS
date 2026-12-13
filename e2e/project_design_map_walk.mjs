#!/usr/bin/env node
// Spec 474 PROJECT-DESIGN-MAP-1 browser walk (AC 11):
// Clean browser profile at `/` -> Memory -> Project Basis -> "Mappa" -> "Nuova variabile" + "Nuovo legame"
// -> Approve all -> Final reconcile -> select variable -> verify reached requirement with path and horizon.

import { existsSync, openSync } from "node:fs";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/project_design_map_walk.mjs <evidence-dir>");
  process.exit(0);
}
if (!process.argv[2]) {
  throw new Error("usage: node e2e/project_design_map_walk.mjs <evidence-dir>");
}

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const localVenvPython = join(backend, ".venv/bin/python");
const python =
  process.env.JARVISOS_PROOF_PYTHON ??
  (existsSync(localVenvPython) ? localVenvPython : "python3");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8474);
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
const data = await mkdtemp(join(tmpdir(), "jarvisos-474-"));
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
  spec: 474,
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

  const ws = await post("/workspaces", { name: "Design Map Proof", slug: "design-map-proof" });
  await post(`/workspaces/${ws.id}/requirements`, {
    statement: "Maintain laminar shear limit",
    rationale: "Avoid cell damage",
    status: "active",
    basis_kind: "stable_constraint",
  });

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
    await picker.selectOption({ label: "Design Map Proof" });
  }

  await page
    .getByRole("navigation", { name: "Primary navigation" })
    .getByRole("link", { name: "Memory", exact: true })
    .click();
  await page
    .getByRole("navigation", { name: "Project knowledge destinations" })
    .getByRole("link", { name: "Project Basis", exact: true })
    .click();

  const basis = page.getByRole("region", { name: "Project Basis" });
  await basis.getByRole("button", { name: "Mappa", exact: true }).click();
  await basis.getByRole("region", { name: "Mappa di progetto" }).waitFor();
  summary.steps.push("Opened Memory -> Project Basis -> Mappa via visible controls");

  await basis
    .getByLabel("Orizzonte requisito Maintain laminar shear limit", { exact: true })
    .selectOption("plant");
  await basis
    .getByLabel("Nota ambito requisito Maintain laminar shear limit", { exact: true })
    .fill("continuous plant operation");
  await basis
    .locator('[data-map-requirement-id]')
    .filter({ hasText: "Maintain laminar shear limit" })
    .getByRole("button", { name: "Aggiorna orizzonte", exact: true })
    .click();
  await basis.getByText("Impact complete", { exact: true }).waitFor();

  const newVar = basis.getByRole("region", { name: "Nuova variabile" });
  await newVar.getByLabel("Nome variabile", { exact: true }).fill("Diametro tubo");
  await newVar.getByLabel("Unità variabile", { exact: true }).fill("mm");
  await newVar.getByLabel("Stato variabile", { exact: true }).selectOption("bounded");
  await newVar.getByLabel("Valore minimo", { exact: true }).fill("10");
  await newVar.getByLabel("Valore massimo", { exact: true }).fill("50");
  await newVar.getByLabel("Orizzonte variabile", { exact: true }).selectOption("pilot");
  await newVar.getByRole("button", { name: "Aggiungi variabile", exact: true }).click();
  await basis.getByText("Impact complete", { exact: true }).waitFor();

  const newCoupling = basis.getByRole("region", { name: "Nuovo legame" });
  await newCoupling.getByLabel("Effetto legame", { exact: true }).selectOption("increases");
  await newCoupling
    .getByLabel("Spiegazione legame", { exact: true })
    .fill("Diametro maggiore cambia il profilo di taglio");
  await newCoupling.getByRole("button", { name: "Aggiungi legame", exact: true }).click();
  await basis.getByText("create design coupling", { exact: false }).waitFor();
  await page.screenshot({ path: join(evidence, "draft-preview.png") });
  summary.screenshots.push("draft-preview.png");
  summary.steps.push("Added Nuova variabile and Nuovo legame to single draft");

  await basis.getByRole("button", { name: "Approve all", exact: true }).click();
  await basis.getByText("Deterministic revalidation", { exact: true }).waitFor();
  await basis.getByRole("button", { name: "Final reconcile", exact: true }).click();

  const varsSection = basis.getByRole("region", { name: "Variabili di progetto" });
  const varBtn = varsSection.getByRole("button", { name: /Diametro tubo/ });
  await varBtn.waitFor();
  await varBtn.click();

  const propSection = basis.getByRole("region", { name: "Propagazione variabile" });
  await propSection.getByText("Maintain laminar shear limit", { exact: true }).waitFor();
  await propSection
    .getByText("Percorso: Diametro tubo --[increases]--> Maintain laminar shear limit", { exact: true })
    .waitFor();
  await propSection.getByText("· Orizzonte: plant", { exact: false }).waitFor();
  await page.screenshot({ path: join(evidence, "propagation.png") });
  summary.screenshots.push("propagation.png");
  summary.steps.push("Approved, reconciled, selected variable, and verified path and horizon");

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
console.log(`project design map walk passed: ${evidence}`);
