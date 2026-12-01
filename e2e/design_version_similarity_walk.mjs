#!/usr/bin/env node
// Spec 399 acceptance 8: from "/" with visible controls only (Design, a component stage, Versions fold), two Design versions
// holding a tubular photobioreactor unit each are compared with "Confronta"; the message and the group table appear.
// The prototype is laminar (D 0.05 m, v 0.03 m/s), the full-scale unit turbulent (D 0.2 m, v 0.5 m/s).
// Zero console errors and zero page errors, and no 4xx/5xx response, throughout.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PORT=8399 node e2e/design_version_similarity_walk.mjs <evidence-dir>
import { createHash } from "node:crypto";
import { existsSync, openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/design_version_similarity_walk.mjs <evidence-dir>  (needs built frontend, Playwright)");
  process.exit(0);
}
const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = resolve(root, process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python"));
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8399);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: node e2e/design_version_similarity_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-399-data-"));
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
const env = { ...process.env, PYTHONPATH: backend, JARVISOS_DATA_ROOT: dataRoot, XDG_STATE_HOME: join(dataRoot, "host"), LOCALAPPDATA: join(dataRoot, "host") };
delete env.GH_TOKEN; delete env.GITHUB_TOKEN; delete env.JARVISOS_GITHUB_READ_TOKEN;
await new Promise((ok, fail) => {
  const probe = createServer().once("error", (e) => fail(new Error(`port ${port} is in use: ${e.message}`)))
    .once("listening", () => probe.close(ok)).listen(port, "127.0.0.1");
});
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();

// Seed: the default project's first version gets the prototype unit; "Full scale" is forked from it and its unit rescaled.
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
d = draft.create_draft(first["data_workspace_id"], "Tube loop")
draft.patch(first["data_workspace_id"], d["draft_id"], d["revision"], [
    AddUnit(op="add_unit", id="pbr", type="PhotobioreactorT1", tag="PBR-1", x=120, y=140),
    SetUnitParams(op="set_unit_params", unit="pbr", values=quantities(base))])
client = TestClient(app)
created = client.post(f"/workspaces/{project}/design-versions", json={"label": "Full scale", "expected_active_version_id": first["id"], "mode": "fork"})
assert created.status_code == 201, created.text
forked = next(v for v in created.json()["versions"] if v["label"] == "Full scale")
listing = draft.list_drafts(forked["data_workspace_id"])[0]
draft.patch(forked["data_workspace_id"], listing["draft_id"], listing["revision"], [
    SetUnitParams(op="set_unit_params", unit="pbr", values=quantities({"tube_inner_diameter": (0.2, "m"), "liquid_velocity": (0.5, "m/s")}))])
print("SEEDED")
`;
const seeded = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
assert(seeded.status === 0 && seeded.stdout.includes("SEEDED"), `seeding failed: ${seeded.stderr}`);

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], { cwd: backend, env, stdio: ["ignore", log, log] });
const summary = { spec: "399", head, browser: null, started_at: new Date().toISOString(), console_errors: [], page_errors: [],
  error_responses: [], similarity_requests: [], screenshots: [], steps: [] };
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
  page.on("request", (r) => { if (r.url().includes("/design-versions/similarity")) summary.similarity_requests.push(r.method()); });
  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({ file: file.slice(evidence.length + 1), sha256: createHash("sha256").update(await readFile(file)).digest("hex") });
  };
  const step = (name, detail = {}) => summary.steps.push({ step: name, status: "pass", ...detail });

  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".design-project").waitFor();
  // The Versions fold is not shown on the Plant stage: open a component stage first.
  await page.getByRole("navigation", { name: "Design stages" }).getByRole("button", { name: "CAD", exact: true }).click();
  const versions = page.locator("details.design-project__fold", { has: page.locator("summary", { hasText: /^Versions$/ }) });
  await versions.locator("summary").first().click();
  const section = page.locator("[data-version-similarity]");
  await section.waitFor();
  assert((await section.getAttribute("open")) === null, "the section must start collapsed");
  assert(summary.similarity_requests.length === 0, "nothing may be fetched before Confronta");
  step("reach_versions_fold");

  await section.locator("summary").click();
  assert(summary.similarity_requests.length === 0, "opening the section must not fetch");
  const reference = section.getByLabel("Reference version");
  const candidate = section.getByLabel("Candidate version");
  // Defaults: first version and the active version, which are the same one until another version is activated.
  const activeLabel = await page.locator("#design-version option:checked").innerText();
  assert((await reference.locator("option:checked").innerText()) === (await reference.locator("option").first().innerText()), "reference defaults to the first version");
  assert(activeLabel.includes(await candidate.locator("option:checked").innerText()), "candidate defaults to the active version");
  // Compare the prototype (reference) with the forked full-scale version (candidate).
  await candidate.selectOption({ label: "Full scale" });
  await reference.selectOption({ index: 0 });
  await shot("similarity-section-open");
  step("open_section");

  await section.getByRole("button", { name: "Confronta", exact: true }).click();
  const message = section.locator("[data-similarity-message]");
  await message.waitFor();
  const text = await message.innerText();
  assert(/\d+ of \d+ groups preserved\. Not preserved: reynolds \(laminar against turbulent\)/.test(text), `unexpected message: ${text}`);
  const rows = section.locator("tbody tr");
  assert((await rows.count()) === 4, "four groups expected");
  assert((await rows.first().innerText()).startsWith("reynolds"), "reynolds is listed first");
  assert((await rows.first().innerText()).includes("not preserved: laminar against turbulent"), "reynolds row names both regimes");
  await shot("similarity-result");
  step("compare", { message: text });

  assert(summary.similarity_requests.length === 1 && summary.similarity_requests[0] === "POST", "exactly one POST to /similarity");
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
