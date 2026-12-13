#!/usr/bin/env node
// Spec 479 BLOCKER-COVERAGE-MAP-1 browser walk (AC 8):
// Clean browser profile at `/` -> Memory -> Project Basis -> "Mappa" -> "Copertura blocchi"
// -> verify assistant-written badge + one-click undo ("Annulla")
// -> create fundamental blocker + cost blocker -> link real quick_bounds draft & verify missing-data honesty ("Dati mancanti" / "manca")
// -> check KPI ordering (Produttività -> Resistenza / durabilità -> Costo) -> add/edit/remove measurement.

import { existsSync, openSync } from "node:fs";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/blocker_coverage_walk.mjs <evidence-dir>");
  process.exit(0);
}
if (!process.argv[2]) {
  throw new Error("usage: node e2e/blocker_coverage_walk.mjs <evidence-dir>");
}

const npxPw = join(process.env.HOME ?? "", ".npm/_npx/fd3bca3c548369c0/node_modules/playwright/index.mjs");
const pwModule = process.env.PLAYWRIGHT_MODULE ?? (existsSync(npxPw) ? npxPw : "playwright");
const pw = await import(pwModule);
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const localVenvPython = join(backend, ".venv/bin/python");
const python =
  process.env.JARVISOS_PROOF_PYTHON ??
  (existsSync(localVenvPython) ? localVenvPython : "python3");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8479);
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
const data = await mkdtemp(join(tmpdir(), "jarvisos-479-"));
await mkdir(join(data, "host"), { recursive: true, mode: 0o700 });

const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: data,
  XDG_STATE_HOME: join(data, "host"),
  LOCALAPPDATA: join(data, "host"),
};

const seedScript = `
import json
from app.core.database import initialize_database, open_sqlite_connection
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace
from app.modules.workspaces import kpi_preferences
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import AddUnit
from app.modules.project_knowledge import blocker_coverage

initialize_database()
ws = create_workspace(WorkspaceCreate(name="Blocker Coverage Proof", slug="blocker-coverage-proof"))
kpi_preferences.save(
    ws.id,
    objectives=[{"kpi": "Specific yield", "sense": "maximize", "weight": 1.0}],
    origin="user",
)
d = draft.create_draft(ws.id, "Screening draft")
draft.patch(ws.id, d["draft_id"], d["revision"], [AddUnit(op="add_unit", type="PhotobioreactorT1", tag="pbr", x=0.0, y=0.0)])
with open_sqlite_connection() as conn:
    res = blocker_coverage.create_blocker(
        conn,
        ws.id,
        blocker_coverage.BlockerCreateRequest(
            title="Assistant seeded blocker",
            test_article="pilot",
            priority="high",
            kpi_category="resistance_durability",
            kpi_name="Fatigue margin",
        ),
        written_by="assistant",
    )
    conn.commit()
print(json.dumps({"workspace_id": ws.id, "draft_id": d["draft_id"], "assistant_blocker_id": res.blocker.id}))
`;

const init = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
if (init.status !== 0) {
  throw new Error(`seed failed: ${init.stderr}\n${init.stdout}`);
}
const seeded = JSON.parse(init.stdout.trim().split("\n").pop());

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", log, log] }
);

const summary = {
  spec: 479,
  head: spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim(),
  seeded,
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
    await picker.selectOption({ label: "Blocker Coverage Proof" });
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

  await basis.getByRole("tab", { name: "Copertura blocchi", exact: true }).click();
  const panel = basis.getByRole("region", { name: "Copertura blocchi" });
  await panel.waitFor();
  summary.steps.push("Opened Memory -> Project Basis -> Mappa -> Copertura blocchi via visible controls");

  // 1. Verify assistant-written badge + one-click undo
  const assistantRow = panel.locator("[data-blocker-id]").filter({ hasText: "Assistant seeded blocker" });
  await assistantRow.waitFor();
  await assistantRow.getByText("scritto dall'assistente", { exact: true }).waitFor();
  await page.screenshot({ path: join(evidence, "assistant-badge.png") });
  summary.screenshots.push("assistant-badge.png");
  await assistantRow.getByRole("button", { name: "Annulla", exact: true }).click();
  await assistantRow.waitFor({ state: "detached" });
  summary.steps.push("Verified assistant-written badge and one-click undo");

  // 2. Create fundamental blocker (productivity) + secondary cost blocker (missing estimate)
  const addSection = panel.getByRole("region", { name: "Aggiungi blocco" });
  await addSection.getByLabel("Titolo blocco", { exact: true }).fill("Circuit pressure drop");
  await addSection.getByLabel("Articolo di prova blocco", { exact: true }).fill("prototype");
  await addSection.getByLabel("Priorità blocco", { exact: true }).selectOption("fundamental");
  await addSection.getByLabel("Categoria KPI blocco", { exact: true }).selectOption("productivity");
  await addSection.getByLabel("Nome KPI blocco", { exact: true }).fill("Volumetric output");
  await addSection.getByLabel("Valore KPI blocco", { exact: true }).fill("1.5");
  await addSection.getByLabel("Unità KPI blocco", { exact: true }).fill("kg/m3/d");
  await addSection.getByRole("button", { name: "Aggiungi blocco", exact: true }).click();

  const fundCard = panel.locator("[data-blocker-id]").filter({ hasText: "Circuit pressure drop" });
  await fundCard.waitFor();

  await addSection.getByLabel("Titolo blocco", { exact: true }).fill("Pumping capex");
  await addSection.getByLabel("Articolo di prova blocco", { exact: true }).fill("prototype");
  await addSection.getByLabel("Priorità blocco", { exact: true }).selectOption("normal");
  await addSection.getByLabel("Categoria KPI blocco", { exact: true }).selectOption("cost");
  await addSection.getByLabel("Nome KPI blocco", { exact: true }).fill("Unit pumping cost");
  await addSection.getByRole("button", { name: "Aggiungi blocco", exact: true }).click();
  await panel.locator("[data-blocker-id]").filter({ hasText: "Pumping capex" }).waitFor();
  summary.steps.push("Created fundamental and cost blockers");

  // 3. Link real quick_bounds draft (with missing scan inputs) and verify missing-data honesty
  await fundCard.getByLabel("Tipo evidenza per Circuit pressure drop", { exact: true }).selectOption("quick_bounds");
  await fundCard.getByLabel("Draft ID per Circuit pressure drop", { exact: true }).fill(seeded.draft_id);
  await fundCard.getByRole("button", { name: "Collega evidenza", exact: true }).click();

  await fundCard.locator('[data-coverage-level="missing_data"]').waitFor().catch(async () => {
    // attribute is on the li itself
    const level = await fundCard.getAttribute("data-coverage-level");
    if (level !== "missing_data") {
      throw new Error(`Expected data-coverage-level=missing_data, got ${level}`);
    }
  });
  await fundCard.getByText("Dati mancanti", { exact: true }).waitFor();
  summary.steps.push("Linked real quick_bounds draft and verified missing-data honesty");

  // 4. Verify KPI table ordering: productivity -> cost -> other ("manca")
  const kpiSection = panel.getByRole("region", { name: "Stime KPI per blocco" });
  const kpiCategories = await kpiSection
    .locator("tbody tr")
    .evaluateAll((rows) => rows.map((r) => r.getAttribute("data-kpi-category")));
  const prodIdx = kpiCategories.indexOf("productivity");
  const costIdx = kpiCategories.indexOf("cost");
  const otherIdx = kpiCategories.indexOf("other");
  if (!(prodIdx >= 0 && costIdx > prodIdx && otherIdx > costIdx)) {
    throw new Error(`Unexpected KPI category order: ${JSON.stringify(kpiCategories)}`);
  }
  await kpiSection.locator('tr[data-kpi-category="cost"]').getByText("manca", { exact: true }).first().waitFor();
  summary.steps.push("Verified KPI ordering and missing estimate honesty");

  // 5. Add, edit, and remove proposed measurement
  await fundCard.getByLabel("Sensore misura per Circuit pressure drop", { exact: true }).fill("Differential pressure sensor");
  await fundCard.getByLabel("Punto misura per Circuit pressure drop", { exact: true }).fill("Loop header");
  await fundCard.getByLabel("Durata misura per Circuit pressure drop", { exact: true }).fill("6 h");
  await fundCard.getByLabel("Motivo misura per Circuit pressure drop", { exact: true }).fill("Measure pressure gradient");
  await fundCard.getByRole("button", { name: "Aggiungi misura", exact: true }).click();

  const measRow = fundCard.locator("[data-measurement-id]").filter({ hasText: "Differential pressure sensor" });
  await measRow.waitFor();
  await measRow.getByRole("button", { name: "Modifica misura", exact: true }).click();
  await measRow.getByLabel("Modifica durata misura", { exact: true }).fill("12 h");
  await measRow.getByRole("button", { name: "Salva misura", exact: true }).click();
  await fundCard.locator("[data-measurement-id]").filter({ hasText: "12 h" }).waitFor();

  await page.screenshot({ path: join(evidence, "blocker-coverage-walk.png") });
  summary.screenshots.push("blocker-coverage-walk.png");

  await fundCard.locator("[data-measurement-id]").filter({ hasText: "12 h" }).getByRole("button", { name: "Elimina misura", exact: true }).click();
  await fundCard.locator("[data-measurement-id]").filter({ hasText: "Differential pressure sensor" }).waitFor({ state: "detached" });
  summary.steps.push("Added, edited, and removed proposed measurement");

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
console.log(`blocker coverage walk passed: ${evidence}`);
