#!/usr/bin/env node
// Specs 398, 405, and 410: Real-Chromium walks of the version comparison, component FMEA inspector, and KPI preferences memory.
// Two versions hold stored KPI results (seeded: there is no visible control that fabricates results). From a clean
// profile at "/", visible controls only: Design, Versions fold, "Confronta versioni", choose two KPIs, "Calcola fronte",
// save KPI preferences (rev 1), reload and verify persistence, change a weight and save (rev 2), restore rev 1 from
// "Cronologia pesi" (rev 3), and recompute Pareto using saved weights (rev 3). Zero console, page, or HTTP errors throughout.

import { createHash } from "node:crypto";
import { existsSync, openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/design_version_pareto_walk.mjs <evidence-dir>  (needs built frontend, Playwright)");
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
      : resolve(root, "../../JarvisOS/backend/.venv/bin/python"))
);

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8398);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: node e2e/design_version_pareto_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-398-data-"));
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

// Results have no visible creation control: insert them straight into each version's data workspace.
const resultsScript = `
import sys
from datetime import UTC, datetime
from uuid import uuid4
from app.core.database import open_sqlite_connection
data = {"first": (10, 9), "second": (12, 7)}
now = datetime.now(UTC).isoformat()
with open_sqlite_connection() as conn:
    for workspace, (cost, yld) in zip(sys.argv[1:3], data.values()):
        run, batch = str(uuid4()), str(uuid4())
        conn.execute("INSERT INTO simulation_runs (id, workspace_id, run_label, status, created_at) VALUES (?, ?, 'Run', 'completed', ?)", (run, workspace, now))
        conn.execute("INSERT INTO simulation_result_batches (id, workspace_id, run_id, source_payload_digest, extractor_version, created_at) VALUES (?, ?, ?, 'dig', 'ext', ?)", (batch, workspace, run, now))
        for name, value, unit in (("Capital Index", cost, "EUR"), ("Product Yield", yld, "g")):
            conn.execute("INSERT INTO simulation_result_values (id, batch_id, output_name, source_payload_digest, extractor_id, extractor_version, quantity, value_text, unit, conditions_json, status, created_at) VALUES (?, ?, ?, 'dig', 'ext', '1', 'q', ?, ?, '{}', 'passed', ?)", (str(uuid4()), batch, name, str(value), unit, now))
    conn.commit()
`;

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

const summary = {
  spec: "398+405+410",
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

  // A second version through the same API the "Fork version" control uses, then seeded results for both.
  const versionsUrl = `${base}/workspaces/${projectId}/design-versions`;
  const first = await (await fetch(versionsUrl)).json();
  const created = await fetch(versionsUrl, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ label: "Variant B", expected_active_version_id: first.active_version_id, mode: "empty" }),
  });
  assert(created.status === 201, `version create failed: ${created.status}`);
  const versions = (await created.json()).versions;
  assert(versions.length === 2, "expected two versions");
  const seeded = spawnSync(python, ["-c", resultsScript, ...versions.map((v) => v.data_workspace_id)], { cwd: backend, env, encoding: "utf8" });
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

  // The model tree with the Versions fold is shown on the component stages, not on Plant.
  await page.getByRole("navigation", { name: "Design stages" }).getByRole("button", { name: "CAD", exact: true }).click();
  await page.getByLabel("Add a component", { exact: true }).fill("Pump");
  await page.getByRole("button", { name: "Add", exact: true }).click();
  const pump = page.getByRole("treeitem", { name: "Pump", exact: true });
  await pump.waitFor();
  await pump.click();
  const fmeaFold = page.locator("#design-pane-inspector details.design-project__fold")
    .filter({ has: page.locator(":scope > summary", { hasText: "FMEA e normative" }) });
  await fmeaFold.waitFor();
  assert((await fmeaFold.getAttribute("open")) === null, "FMEA e normative starts collapsed");
  await fmeaFold.locator(":scope > summary").click();
  await fmeaFold.getByText("Cavitation", { exact: false }).waitFor();
  step("open_fmea_checklist");
  await fmeaFold.getByLabel("Regola proposta").fill("Pump pressure standard");
  await fmeaFold.getByRole("button", { name: "Verifica impatto", exact: true }).click();
  await fmeaFold.getByRole("heading", { name: "Componenti interessati" }).waitFor();
  await fmeaFold.locator("li").filter({ hasText: /^Pump ·/ }).waitFor();
  step("run_regulation_impact");
  const versionsFold = page.locator("details.design-project__fold").filter({ has: page.locator(":scope > summary", { hasText: "Versions" }) });
  await versionsFold.waitFor();
  if ((await versionsFold.getAttribute("open")) === null) await versionsFold.locator(":scope > summary").click();
  const section = versionsFold.locator("details.design-project__pareto");
  await section.waitFor();
  assert((await section.getAttribute("open")) === null, "Confronta versioni starts collapsed");
  await section.locator("summary", { hasText: "Confronta versioni" }).click();
  await section.getByRole("checkbox", { name: "Include capital index" }).waitFor();
  await shot("confronta-opened");
  step("open_confronta_versioni");

  await section.getByRole("checkbox", { name: "Include capital index" }).check();
  await section.getByRole("checkbox", { name: "Include product yield" }).check();
  await section.getByLabel("Goal for product yield").selectOption("maximize");
  await shot("kpis-chosen");
  step("choose_two_kpis");

  await section.getByRole("button", { name: "Calcola fronte" }).click();
  const message = section.getByRole("status");
  await message.waitFor();
  const messageText = await message.first().innerText();
  assert(/versions are on the front/.test(messageText), `unexpected message: ${messageText}`);
  const table = section.getByRole("table", { name: "Version comparison" });
  await table.waitFor();
  const rows = await table.locator("tbody tr").count();
  assert(rows === 2, `expected 2 table rows, got ${rows}`);
  const tableText = await table.innerText();
  assert(tableText.includes("Variant B"), "table lists the second version");
  await shot("front-computed");
  step("calcola_fronte", { message: messageText, rows });

  // Spec 410 criterion 8: save preferences (rev 1), reload and verify, update weight (rev 2), restore rev 1 (rev 3), recompute.
  await section.getByRole("button", { name: "Salva come preferenze", exact: true }).click();
  await section.getByText(/Pesi salvati: rev 1\b/).waitFor();
  await shot("prefs-saved-rev1");
  step("save_preferences_rev1");

  await page.reload({ waitUntil: "networkidle" });
  await page.locator(".design-project").waitFor();
  await page.getByRole("navigation", { name: "Design stages" }).getByRole("button", { name: "CAD", exact: true }).click();
  const reloadedVersionsFold = page.locator("details.design-project__fold").filter({ has: page.locator(":scope > summary", { hasText: "Versions" }) });
  await reloadedVersionsFold.waitFor();
  if ((await reloadedVersionsFold.getAttribute("open")) === null) await reloadedVersionsFold.locator(":scope > summary").click();
  const reloadedSection = reloadedVersionsFold.locator("details.design-project__pareto");
  await reloadedSection.waitFor();
  if ((await reloadedSection.getAttribute("open")) === null) await reloadedSection.locator("summary", { hasText: "Confronta versioni" }).click();
  await reloadedSection.getByText(/Pesi salvati: rev 1\b/).waitFor();
  await reloadedSection.getByRole("checkbox", { name: "Include capital index" }).waitFor();
  assert(
    await reloadedSection.getByRole("checkbox", { name: "Include capital index" }).isChecked(),
    "capital index should remain checked after reload"
  );
  assert(
    await reloadedSection.getByRole("checkbox", { name: "Include product yield" }).isChecked(),
    "product yield should remain checked after reload"
  );
  await shot("reload-prefs-persisted");
  step("reload_and_verify_rev1");

  await reloadedSection.getByRole("spinbutton", { name: "Weight for capital index" }).fill("2");
  await reloadedSection.getByRole("button", { name: "Salva come preferenze", exact: true }).click();
  await reloadedSection.getByText(/Pesi salvati: rev 2\b/).waitFor();
  await shot("prefs-saved-rev2");
  step("change_weight_save_rev2");

  await reloadedSection.getByText("Cronologia pesi", { exact: true }).click();
  const historyList = reloadedSection.getByRole("list", { name: "Cronologia pesi" });
  await historyList.waitFor();
  const rev1Entry = historyList.getByRole("listitem").filter({ hasText: /^rev 1\b/ });
  await rev1Entry.getByRole("button", { name: "Ripristina", exact: true }).click();
  await reloadedSection.getByText(/Pesi salvati: rev 3\b/).waitFor();
  await historyList.getByText(/ripristinata da rev 1/).waitFor();
  await shot("prefs-restored-rev3");
  step("restore_rev1_to_rev3");

  await reloadedSection.getByRole("button", { name: "Calcola fronte", exact: true }).click();
  const rev3Message = reloadedSection.getByRole("status").filter({ hasText: "saved weights (rev 3)" });
  await rev3Message.waitFor();
  const rev3MessageText = await rev3Message.innerText();
  assert(rev3MessageText.includes("saved weights (rev 3)"), `unexpected rev 3 message: ${rev3MessageText}`);
  await shot("front-computed-rev3");
  step("calcola_fronte_saved_weights_rev3", { message: rev3MessageText });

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
