#!/usr/bin/env node
// Spec 472: Clean-profile browser walk of Primary-KPI version comparison with Spec 484 cost alongside,
// non-comparable missing-result row, cost evidence detail, and secondary Pareto analysis.

import { createHash } from "node:crypto";
import { existsSync, openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/version_primary_kpi_walk.mjs <evidence-dir>  (needs built frontend, Playwright)");
  process.exit(0);
}

const npxPw = join(process.env.HOME ?? "", ".npm/_npx/fd3bca3c548369c0/node_modules/playwright/index.mjs");
const pwModule = process.env.PLAYWRIGHT_MODULE ?? (existsSync(npxPw) ? npxPw : "playwright");

const pw = await import(pwModule);
const chromium = pw.chromium ?? pw.default?.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = resolve(
  root,
  process.env.JARVISOS_PROOF_PYTHON ??
    (existsSync(join(backend, ".venv/bin/python"))
      ? join(backend, ".venv/bin/python")
      : resolve(root, "../../JarvisOS/backend/.venv/bin/python")),
);

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8472);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: node e2e/version_primary_kpi_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => {
  if (!ok) throw new Error(message);
};
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-472-data-"));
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
    .once("error", (e) => fail(new Error(`port ${port} is in use: ${e.message}`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();

const seedScript = `
from app.core.bootstrap import initialize_storage
from app.modules.workspaces.service import list_workspaces
initialize_storage(seed_default=True)
print(f"SEEDED_WS:{list_workspaces()[0].id}")
`;
const seedResult = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
assert(seedResult.status === 0, `Storage seeding failed: ${seedResult.stderr}`);
const projectId = /SEEDED_WS:(\S+)/.exec(seedResult.stdout)?.[1];
assert(projectId, "seeded project id missing");

const resultsScript = `
import json
import sys
from datetime import UTC, datetime
from uuid import uuid4
from app.core.database import open_sqlite_connection
from app.modules.economics.models import (
    CapexItem,
    EconomicsAssumptions,
    EconomicsModelInput,
    ProductionDrivers,
    ProvenancedDriver,
)
from app.modules.economics.service import save_workspace_economics

now = datetime.now(UTC).isoformat()
ws_list = sys.argv[1:4]
# ws_list[0]: Base (prod 2.5, cost 1000 EUR, complete)
# ws_list[1]: Variant B (prod 4.2, cost 50000 EUR, complete -> proves cost does not change order)
# ws_list[2]: Variant C (missing Productivity, missing drivers -> non-comparable + missing cost driver)
specs = [
    (ws_list[0], [("Capital Index", "10", "EUR"), ("Productivity", "2.5", "kg/m3/day")], 1000.0, True),
    (ws_list[1], [("Capital Index", "12", "EUR"), ("Productivity", "4.2", "kg/m3/day")], 50000.0, True),
    (ws_list[2], [("Capital Index", "8", "EUR")], 500.0, False),
]

with open_sqlite_connection() as conn:
    for ws, kpis, capex, has_drivers in specs:
        run_id, batch_id = str(uuid4()), str(uuid4())
        conn.execute(
            "INSERT INTO simulation_runs (id, workspace_id, run_label, status, created_at) VALUES (?, ?, 'Run', 'completed', ?)",
            (run_id, ws, now),
        )
        conn.execute(
            "INSERT INTO simulation_result_batches (id, workspace_id, run_id, source_payload_digest, extractor_version, created_at) VALUES (?, ?, ?, 'sha256:walk472', '1', ?)",
            (batch_id, ws, run_id, now),
        )
        for name, val, unit in kpis:
            conn.execute(
                "INSERT INTO simulation_result_values (id, batch_id, output_name, source_payload_digest, extractor_id, extractor_version, quantity, value_text, unit, conditions_json, status, created_at) VALUES (?, ?, ?, 'sha256:walk472', 'ext', '1', 'productivity', ?, ?, ?, 'passed', ?)",
                (str(uuid4()), batch_id, name, val, unit, json.dumps({"temp_C": 25}), now),
            )
    conn.commit()

for ws, _, capex, has_drivers in specs:
    drivers = (
        ProductionDrivers(
            service_life_years=ProvenancedDriver(value=10.0),
            areal_productivity_g_m2_day=ProvenancedDriver(value=10.0),
            culture_area_m2=100.0,
            operating_days_per_year=300.0,
            maintenance_hours_per_month=ProvenancedDriver(value=2.0),
            maintenance_hourly_rate=25.0,
            specific_energy_kwh_per_kg=ProvenancedDriver(value=1.0),
            electricity_price_per_kwh=0.15,
        )
        if has_drivers
        else ProductionDrivers()
    )
    save_workspace_economics(
        ws,
        EconomicsModelInput(
            assumptions=EconomicsAssumptions(currency="EUR"),
            production_drivers=drivers,
            capex_items=[CapexItem(id="c1", name="Reactor", unit_cost=capex, quantity=1, lifetime_years=10)],
        ),
    )
`;

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

const summary = {
  spec: "472",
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
    if (server.exitCode !== null) throw new Error("backend exited prematurely; see backend.log");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {}
    if (i > 120) throw new Error("backend did not become healthy in time");
    await delay(500);
  }

  const versionsUrl = `${base}/workspaces/${projectId}/design-versions`;
  const first = await (await fetch(versionsUrl)).json();
  for (const label of ["Variant B", "Variant C"]) {
    const created = await fetch(versionsUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ label, expected_active_version_id: first.active_version_id, mode: "empty" }),
    });
    assert(created.status === 201, `version create ${label} failed: ${created.status}`);
  }
  const versions = (await (await fetch(versionsUrl)).json()).versions;
  assert(versions.length === 3, `expected 3 versions, got ${versions.length}`);

  const seeded = spawnSync(python, ["-c", resultsScript, ...versions.map((v) => v.data_workspace_id)], {
    cwd: backend,
    env,
    encoding: "utf8",
  });
  assert(seeded.status === 0, `Result seeding failed: ${seeded.stderr}`);

  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);

  page.on("console", (m) => {
    if (m.type() === "error") summary.console_errors.push(m.text());
  });
  page.on("pageerror", (e) => summary.page_errors.push(String(e)));
  page.on("response", (response) => {
    if (response.status() >= 400) {
      summary.http_errors.push(`${response.status()} ${response.request().method()} ${response.url().replace(base, "")}`);
    }
  });

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };
  const step = (name, detail = {}) => summary.steps.push({ step: name, status: "pass", ...detail });

  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".design-project").waitFor();
  step("reach_design_from_root");

  await page.getByRole("navigation", { name: "Design stages" }).getByRole("button", { name: "CAD", exact: true }).click();
  const versionsFold = page.locator("details.design-project__fold").filter({ has: page.locator(":scope > summary", { hasText: "Versions" }) });
  await versionsFold.waitFor();
  if ((await versionsFold.getAttribute("open")) === null) await versionsFold.locator(":scope > summary").click();

  const section = versionsFold.locator("details.design-project__pareto");
  await section.waitFor();
  assert((await section.getAttribute("open")) === null, "Confronta versioni starts collapsed");
  await section.locator(":scope > summary", { hasText: "Confronta versioni" }).click();

  const kpiSelect = section.getByLabel("KPI principale", { exact: true });
  await kpiSelect.waitFor();
  assert((await kpiSelect.inputValue()) === "", "no silent default primary KPI");
  await section.getByText(/Seleziona un KPI fisico principale/).waitFor();
  await shot("selection-required");
  step("open_confronta_no_default");

  await kpiSelect.selectOption("simulation_results::Productivity::productivity");
  const primaryTable = section.getByRole("table", { name: "Confronto versioni per KPI principale" });
  await primaryTable.waitFor();
  const compRows = primaryTable.locator("tbody tr");
  assert((await compRows.count()) === 2, `expected 2 comparable rows, got ${await compRows.count()}`);
  const firstRowText = await compRows.nth(0).innerText();
  const secondRowText = await compRows.nth(1).innerText();
  assert(firstRowText.includes("Variant B") && firstRowText.includes("4.2"), `expected Variant B first, got: ${firstRowText}`);
  assert(secondRowText.includes("2.5"), `expected 2.5 second, got: ${secondRowText}`);
  assert(firstRowText.includes("EUR/kg"), `expected EUR/kg cost in row, got: ${firstRowText}`);

  // Expand cost detail on first row to inspect annualized cost
  await compRows.nth(0).locator("details.design-project__cost-detail > summary").click();
  await compRows.nth(0).getByText(/Costo annualizzato:/).waitFor();

  // Inspect missing-result row (Variant C) in non-comparable table
  const nonComp = section.locator(".design-project__non-comparable");
  await nonComp.waitFor();
  const nonCompText = await nonComp.innerText();
  assert(nonCompText.includes("Variant C"), "non-comparable table lists Variant C");
  assert(nonCompText.includes("Nessun risultato disponibile"), "non-comparable table shows missing reason");
  assert(nonCompText.includes("Driver mancanti") || nonCompText.includes("Incompleto"), "non-comparable row shows missing cost driver");

  await shot("primary-comparison");
  step("primary_comparison_and_cost_evidence");

  // Open secondary Pareto analysis
  const secondary = section.locator("details.design-project__pareto-secondary");
  await secondary.locator(":scope > summary").click();
  await secondary.getByRole("checkbox", { name: "Include capital index" }).check();
  await secondary.getByRole("checkbox", { name: "Include productivity" }).check();
  await secondary.getByLabel("Goal for productivity").selectOption("maximize");
  await secondary.getByRole("button", { name: "Calcola fronte" }).click();
  const paretoTable = secondary.getByRole("table", { name: "Version comparison" });
  await paretoTable.waitFor();
  await shot("secondary-pareto");
  step("secondary_pareto_opened");

  if (summary.console_errors.length) {
    throw new Error(`Console errors during walk: ${JSON.stringify(summary.console_errors)}`);
  }
  if (summary.page_errors.length) {
    throw new Error(`Page errors during walk: ${JSON.stringify(summary.page_errors)}`);
  }
  if (summary.http_errors.length) {
    throw new Error(`HTTP errors during walk: ${JSON.stringify(summary.http_errors)}`);
  }

  summary.completed_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2), "utf8");
  console.log(`WALK PASS: ${evidence}`);
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await delay(500);
  try {
    await rm(dataRoot, { recursive: true, force: true });
  } catch {}
}
