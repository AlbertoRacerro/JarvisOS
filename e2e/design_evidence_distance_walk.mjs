#!/usr/bin/env node
// Spec 400 acceptance 7: from "/" with visible controls only (Design, a component stage, Versions fold),
// "Distanza dalle prove" starts collapsed, fetches nothing until "Verifica distanza", then displays the
// reliability badge, plain message, nearest validated case, score, effective factor, and group table.
// Zero console errors and zero page errors, and no 4xx/5xx response, throughout.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PORT=8400 node e2e/design_evidence_distance_walk.mjs <evidence-dir>
import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/design_evidence_distance_walk.mjs <evidence-dir>  (needs built frontend, Playwright)");
  process.exit(0);
}
const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = resolve(root, process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python"));
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8400);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: node e2e/design_evidence_distance_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-400-data-"));
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
const env = { ...process.env, PYTHONPATH: backend, JARVISOS_DATA_ROOT: dataRoot, XDG_STATE_HOME: join(dataRoot, "host"), LOCALAPPDATA: join(dataRoot, "host") };
delete env.GH_TOKEN; delete env.GITHUB_TOKEN; delete env.JARVISOS_GITHUB_READ_TOKEN;
await new Promise((ok, fail) => {
  const probe = createServer().once("error", (e) => fail(new Error(`port ${port} is in use: ${e.message}`)))
    .once("listening", () => probe.close(ok)).listen(port, "127.0.0.1");
});
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();

const seedScript = `
from fastapi.testclient import TestClient
from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.main import app
from app.modules.process_stack import draft
from app.modules.process_stack.draft_models import AddUnit, DraftQuantity, SetUnitParams
from app.modules.workspaces.service import list_workspaces

initialize_storage(seed_default=True)
project = list_workspaces()[0].id
base = {"tube_inner_diameter": (0.05, "m"), "tube_length": (100.0, "m"), "tube_count": (4.0, "dimensionless"),
        "liquid_velocity": (0.03, "m/s"), "pump_efficiency": (60.0, "percent"), "baffle_friction_multiplier": (1.0, "dimensionless"),
        "oxygen_kla": (0.002, "1/s"), "oxygen_saturation": (0.0075, "kg/m3"), "peak_par": (1500.0, "umol/(m2.s)"),
        "photoperiod": (14.0, "h"), "diffuse_fraction": (0.0, "dimensionless"), "temperature_mean": (293.15, "K"),
        "temperature_amplitude": (3.0, "K")}
def quantities(values):
    return {key: DraftQuantity(value=value, unit=unit) for key, (value, unit) in values.items()}

with open_sqlite_connection() as connection:
    first = connection.execute("SELECT id, data_workspace_id FROM design_project_versions WHERE project_id = ? AND active = 1", (project,)).fetchone()

# Candidate Design version holds a full-scale turbulent PhotobioreactorT1 unit.
d_cand = draft.create_draft(first["data_workspace_id"], "Full-scale loop")
draft.patch(first["data_workspace_id"], d_cand["draft_id"], d_cand["revision"], [
    AddUnit(op="add_unit", id="pbr", type="PhotobioreactorT1", tag="PBR-FS", x=120, y=140),
    SetUnitParams(op="set_unit_params", unit="pbr", values=quantities({**base, "tube_inner_diameter": (0.2, "m"), "liquid_velocity": (0.5, "m/s")}))])

# Validated bench workspace holds a laminar prototype unit with an accepted passing case verdict.
client = TestClient(app)
val_ws = client.post("/workspaces", json={"name": "Pilot Bench", "slug": "pilot-bench"}).json()["id"]
d_val = draft.create_draft(val_ws, "Pilot loop")
draft.patch(val_ws, d_val["draft_id"], d_val["revision"], [
    AddUnit(op="add_unit", id="pbr", type="PhotobioreactorT1", tag="PBR-PILOT", x=120, y=140),
    SetUnitParams(op="set_unit_params", unit="pbr", values=quantities(base))])

now = "2026-12-01T08:00:00Z"
with open_sqlite_connection() as connection:
    connection.execute(
        "INSERT INTO case_verdicts (id, workspace_id, case_id, run_id, quantity, computed_value, computed_unit, "
        "published_value, published_unit, rel_tol, deviation, verdict, status, created_at, updated_at) "
        "VALUES ('cv-walk-1', ?, 'C1-validation', 'bench_run_1', 'kLa', 0.002, '1/s', 0.002, '1/s', 0.1, 0.0, 'pass', 'accepted', ?, ?)",
        (val_ws, now, now))
    connection.commit()
print("SEEDED")
`;
const seeded = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
assert(seeded.status === 0 && seeded.stdout.includes("SEEDED"), `seeding failed: ${seeded.stderr}`);

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], { cwd: backend, env, stdio: ["ignore", log, log] });
const summary = {
  spec: "400", head, browser: null, started_at: new Date().toISOString(), console_errors: [], page_errors: [],
  error_responses: [], evidence_requests: [], screenshots: [], steps: [],
};
let browser;
try {
  for (let i = 0; ; i++) {
    if (server.exitCode !== null) throw new Error("backend exited prematurely; see backend.log");
    try { if ((await fetch(`${base}/health`)).ok) break; } catch { /* starting */ }
    if (i > 120) throw new Error("backend did not become healthy in time");
    await delay(500);
  }
  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (m) => { if (m.type() === "error") summary.console_errors.push(m.text()); });
  page.on("pageerror", (e) => summary.page_errors.push(String(e)));
  page.on("response", (r) => { if (r.status() >= 400) summary.error_responses.push(`${r.status()} ${r.request().method()} ${r.url().replace(base, "")}`); });
  page.on("request", (r) => { if (r.url().includes("/design-versions/evidence-distance")) summary.evidence_requests.push(r.method()); });
  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({ file: file.slice(evidence.length + 1), sha256: createHash("sha256").update(await readFile(file)).digest("hex") });
  };
  const step = (name, detail = {}) => summary.steps.push({ step: name, status: "pass", ...detail });

  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".design-project").waitFor();
  await page.getByRole("navigation", { name: "Design stages" }).getByRole("button", { name: "CAD", exact: true }).click();
  const versions = page.locator("details.design-project__fold", { has: page.locator("summary", { hasText: /^Versions$/ }) });
  await versions.locator("summary").first().click();
  const section = page.locator("[data-evidence-distance]");
  await section.waitFor();
  assert((await section.getAttribute("open")) === null, "the section must start collapsed");
  assert(summary.evidence_requests.length === 0, "nothing may be fetched before Verifica distanza");
  step("reach_versions_fold");

  await section.locator("summary").click();
  assert(summary.evidence_requests.length === 0, "opening the section must not fetch");
  const versionSelect = section.getByLabel("Version");
  const activeLabel = await page.locator("#design-version option:checked").innerText();
  const selectedLabel = await versionSelect.locator("option:checked").innerText();
  assert(activeLabel.includes(selectedLabel), `version select must default to active version (${selectedLabel} vs ${activeLabel})`);
  await shot("evidence-distance-open");
  step("open_section");

  await section.getByRole("button", { name: "Verifica distanza", exact: true }).click();
  const resultBox = section.locator("[data-evidence-distance-result]");
  await resultBox.waitFor();
  const badge = section.locator("[data-evidence-reliability]");
  assert((await badge.getAttribute("data-evidence-reliability")) === "extrapolated", "expected extrapolated reliability");
  const message = await section.locator("[data-evidence-distance-message]").innerText();
  assert(message.includes("C1-validation") && message.includes("reynolds"), `unexpected message: ${message}`);
  const rows = section.locator("tbody tr");
  assert((await rows.count()) === 4, "four groups expected");
  assert((await resultBox.innerText()).includes("C1-validation"), "nearest case must be displayed");
  await shot("evidence-distance-result");
  step("verify_distance", { message });

  assert(summary.evidence_requests.length === 1 && summary.evidence_requests[0] === "GET", "exactly one GET to /evidence-distance");
  assert(!summary.error_responses.length, `HTTP errors during walk: ${JSON.stringify(summary.error_responses)}`);
  assert(!summary.console_errors.length, `Console errors during walk: ${JSON.stringify(summary.console_errors)}`);
  assert(!summary.page_errors.length, `Page errors during walk: ${JSON.stringify(summary.page_errors)}`);
  summary.completed_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2), "utf8");
  console.log(`WALK PASS: ${evidence}`);
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await delay(500);
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
}
