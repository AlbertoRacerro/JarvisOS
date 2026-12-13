#!/usr/bin/env node
// Spec 471 (QUANTITY-LIMITS-1): clean-profile browser walk from `/` via visible controls.
// Covers:
//   - Navigation from `/` via visible controls to Process editor & Biology model library
//   - Editing a Biology parameter-set limit and re-pinning a model card
//   - Setting a Process unit limit on a Photobioreactor and pinning the model card
//   - Generating an Environment profile & running a real Dynamic simulation
//   - Verifying `within`, `exceeded`, and red `Limite non inserito: tolleranza non verificata` on run results
//   - Zero page errors and zero HTTP 5xx
// Usage:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   node e2e/quantity_limits_walk.mjs <evidence-dir>

import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/quantity_limits_walk.mjs <evidence-dir>\nJARVISOS_PROOF_PORT (default 8472)");
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8472);
const assert = (cond, msg) => {
  if (!cond) throw new Error(msg);
};
assert(Number.isInteger(port) && port >= 1 && port <= 65535 && port !== 8000, `invalid proof port: ${port}`);
assert(process.argv[2], "usage: quantity_limits_walk.mjs <evidence-dir>");

const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-471-"));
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
  LANG: "C.UTF-8",
  LC_ALL: "C.UTF-8",
};
delete env.GH_TOKEN;
delete env.GITHUB_TOKEN;
delete env.JARVISOS_GITHUB_READ_TOKEN;

const init = spawnSync(
  python,
  ["-c", "from app.core.bootstrap import initialize_storage; initialize_storage(seed_default=True)"],
  { cwd: backend, env, encoding: "utf8" },
);
assert(init.status === 0, `storage initialization failed: ${init.stderr}`);

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

for (let i = 0; ; i++) {
  assert(server.exitCode === null, "backend exited prematurely");
  try {
    const res = await fetch(`${base}/health`);
    if (res.ok) break;
  } catch {
    // wait
  }
  assert(i < 120, "backend did not become healthy in time");
  await delay(500);
}

const pageErrors = [];
const http5xx = [];
const screenshots = [];
let browser;

try {
  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("response", (res) => {
    if (res.status() >= 500) http5xx.push(`${res.status()} ${res.url()}`);
  });

  const shot = async (name) => {
    const file = join(evidence, `${String(screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };

  // 1. Navigate from `/` -> Design -> create guided question -> Design tools -> Process editor
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".guided-flow-bar").waitFor();
  await page.locator(".guided-flow-bar__new-btn").click();
  await page.locator('.guided-flow-bar__create-form input[type="text"]').first().fill("Quantity Limits Walk");
  const createdQuestion = page.waitForResponse(
    (r) => r.request().method() === "POST" && /\/engineering\/guided-questions$/.test(r.url()),
  );
  await page.getByRole("button", { name: "Crea domanda" }).click();
  const workspaceId = (await (await createdQuestion).json()).workspace_id;
  assert(workspaceId, "guided question did not return workspace_id");
  await page.locator(".guided-flow-bar__question-card", { hasText: "Quantity Limits Walk" }).click();

  const tools = page.getByRole("navigation", { name: "Design tools" });
  if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible())) {
    await tools.getByText("More Design tools").click();
  }
  await tools.getByRole("link", { name: "Process editor", exact: true }).click();
  await page.getByRole("heading", { name: "Process workspace" }).waitFor();

  // 2. Create Process draft, add Feed (S1) -> Photobioreactor (PBR-1) -> Product (S2)
  const draftTab = page.getByRole("tab", { name: "Flowsheet draft" });
  if (await draftTab.count()) await draftTab.click();
  await page.getByRole("button", { name: "Create process draft" }).click();
  await page.getByRole("toolbar", { name: "Process actions" }).waitFor();

  const openSetupBtn = page.getByRole("button", { name: "Setup", exact: true });
  if (await openSetupBtn.isVisible()) await openSetupBtn.click();
  await page.getByRole("group", { name: "Thermo" }).waitFor();
  const pkgSelect = page.getByLabel("Property package");
  if ((await pkgSelect.inputValue()) !== "NRTL") {
    const revBefore = await page.locator(".draft-revision").innerText();
    await pkgSelect.selectOption("NRTL");
    await page.locator(".draft-revision").filter({ hasNotText: revBefore }).waitFor();
  }
  const waterBox = page.getByRole("group", { name: "Compounds" }).getByLabel("Water", { exact: true });
  if (!(await waterBox.isChecked())) {
    const revBefore = await page.locator(".draft-revision").innerText();
    await waterBox.click();
    await page.locator(".draft-revision").filter({ hasNotText: revBefore }).waitFor();
  }
  await page.getByRole("button", { name: "Close setup" }).first().click();

  const palette = page.getByRole("complementary", { name: "Palette" });
  await palette.getByRole("button", { name: "Material stream" }).click();
  await page.locator(".draft-inspector__title h3", { hasText: /\bS1$/ }).waitFor();
  await palette.getByRole("button", { name: "Material stream" }).click();
  await page.locator(".draft-inspector__title h3", { hasText: /\bS2$/ }).waitFor();
  await palette.getByRole("button", { name: "Photobioreactor (T1)", exact: true }).click();
  const inspector = page.getByRole("region", { name: "Photobioreactor inspector" });
  await inspector.waitFor();
  const pbrTag = (await page.locator(".draft-inspector__title h3").innerText()).trim().split(/\s+/).pop();

  const selectFlowsheetObject = async (tag) => {
    const node = page.locator(".draft-node").filter({ has: page.locator(".draft-node__tag", { hasText: new RegExp(`^${tag}$`) }) }).first();
    await node.click();
    await page.locator(".draft-inspector__title h3", { hasText: new RegExp(`\\b${tag}$`) }).waitFor();
  };

  // Configure S1: connect to PBR port 0, conditions, Water=1, culture medium
  await selectFlowsheetObject("S1");
  const targetSelect = page.getByLabel("Stream target");
  const targetVal = await targetSelect
    .locator("option")
    .evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", pbrTag);
  assert(targetVal, `Stream target option for '${pbrTag}' port 0 not found`);
  await targetSelect.selectOption(targetVal);

  const waitPatch = () =>
    page
      .waitForResponse((r) => r.request().method() === "POST" && /\/process\/drafts\/[^/]+\/patch/.test(r.url()), {
        timeout: 15_000,
      })
      .catch(() => undefined);

  await page.getByRole("textbox", { name: "Pressure", exact: true }).fill("101325");
  await page.getByRole("textbox", { name: "Temperature", exact: true }).fill("298.15");
  await page.getByLabel("Temperature unit", { exact: true }).selectOption("K");
  await page.getByRole("textbox", { name: "Mass flow", exact: true }).fill("0.001");
  const condPatch = waitPatch();
  await page.getByRole("button", { name: "Apply conditions" }).click();
  await condPatch;

  await page.getByLabel("Water mass fraction").fill("1");
  const compPatch = waitPatch();
  await page.getByRole("button", { name: "Apply mass composition" }).click();
  await compPatch;

  const cultureCheck = page.getByLabel("This feed carries a culture");
  if (!(await cultureCheck.isChecked())) await cultureCheck.check();
  await page.getByRole("textbox", { name: "Biomass X", exact: true }).fill("0.05");
  await page.getByRole("textbox", { name: "Dissolved nitrogen (as N)", exact: true }).fill("0.05");
  await page.getByRole("textbox", { name: "Dissolved O₂", exact: true }).fill("0.008");
  await page.getByRole("textbox", { name: "Salinity", exact: true }).fill("35");
  const cultPatch = waitPatch();
  await page.getByRole("button", { name: "Apply culture" }).click();
  await cultPatch;

  // Configure S2: connect source to PBR port 0
  await selectFlowsheetObject("S2");
  const sourceSelect = page.getByLabel("Stream source");
  const sourceVal = await sourceSelect
    .locator("option")
    .evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", pbrTag);
  assert(sourceVal, `Stream source option for '${pbrTag}' port 0 not found`);
  await sourceSelect.selectOption(sourceVal);

  // Select PBR again and set all required PBR parameters needed for dynamic run
  await selectFlowsheetObject(pbrTag);
  await inspector.waitFor();
  const pbrParams = [
    ["Geometry", [["Tube inner diameter", "0.05"], ["Tube length", "100"], ["Tube count", "10"]]],
    ["Operation", [
      ["Liquid velocity", "0.5"],
      ["Pump efficiency", "75"],
      ["Baffle friction multiplier", "1.5"],
      ["Oxygen transfer coefficient (kLa)", "0.005"],
      ["Oxygen saturation concentration", "8"],
    ]],
    ["Light & environment", [
      ["Peak PAR", "1000"],
      ["Photoperiod", "12"],
      ["Diffuse fraction", "0.2"],
      ["Mean culture temperature", "25"],
      ["Diel temperature amplitude", "5"],
    ]],
  ];
  for (const [tab, fields] of pbrParams) {
    await inspector.getByRole("tab", { name: tab, exact: true }).click();
    for (const [label, value] of fields) {
      await inspector.getByRole("textbox", { name: label, exact: true }).fill(value);
    }
    await inspector.getByRole("button", { name: new RegExp(`^Apply ${tab.toLowerCase().replace(/[&]/g, "\\&")} inputs$`) }).click();
    await page.waitForResponse(
      (r) => r.request().method() === "POST" && /\/process\/drafts\/[^/]+\/patch/.test(r.url()),
      { timeout: 15_000 },
    ).catch(() => undefined);
  }

  // 3. Open Biology model library via visible toolbar button
  await page.getByRole("button", { name: /Biology models/i }).click();
  const bioLib = page.getByTestId("biology-model-library");
  await bioLib.waitFor({ state: "visible" });

  await bioLib.getByRole("button", { name: /New empty template/i }).click();
  const missingO2 = bioLib.getByTestId("bio-limit-missing-dissolved_oxygen");
  await missingO2.waitFor({ state: "visible" });
  assert(
    (await missingO2.innerText()).includes("limite non inserito: tolleranza non verificata"),
    "expected missing dissolved_oxygen red warning in Biology library",
  );
  await shot("bio-missing-limits");

  // Select isothermal temperature (keeping default Monod nutrient factor 1 as required by PBR)
  await bioLib.getByLabel("Temperature factor").selectOption("temperature.isothermal");

  const bioParams = [
    ["Light half saturation", "150"],
    ["Nutrient 1 half saturation", "0.001"],
    ["Specific biomass loss", "0.003"],
    ["Biomass formula coefficient a, H per C-mol — PBR input", "1.8"],
    ["Biomass formula coefficient b, O per C-mol — PBR input", "0.5"],
    ["Biomass formula coefficient c, N per C-mol — PBR input", "0.1"],
    ["Biomass formula coefficient d, P per C-mol — PBR input", "0.01"],
    ["Ash mass fraction w_ash — PBR input", "0.05"],
    ["Specific light extinction k_X — PBR input", "150"],
  ];
  const paramTable = bioLib.locator("table", { hasText: "Model parameters and provenance" });
  for (const [label, val] of bioParams) {
    const row = paramTable.locator("tbody tr", { hasText: label });
    await row.getByRole("button", { name: "Edit", exact: true }).click();
    await bioLib.getByLabel(`${label} value`, { exact: true }).fill(val);
    await row.getByRole("button", { name: "Save", exact: true }).click();
    await row.getByRole("button", { name: "Edit", exact: true }).waitFor({ state: "visible" });
  }

  // Add dissolved_oxygen limit on the Biology set
  await bioLib.getByLabel("Limit quantity").fill("dissolved_oxygen");
  await bioLib.getByLabel("Limit min").fill("0");
  await bioLib.getByLabel("Limit max").fill("1.0");
  await bioLib.getByLabel("Limit unit").fill("kg/m^3");
  await bioLib.getByRole("button", { name: /save quantity limit/i }).click();
  await bioLib.getByTestId("bio-limit-row-dissolved_oxygen").getByText("1").waitFor({ state: "visible" });

  // Create model card, then edit the dissolved_oxygen limit so repin button appears, then repin
  await bioLib.getByRole("button", { name: /save model card/i }).click();
  const o2Row = bioLib.getByTestId("bio-limit-row-dissolved_oxygen");
  await o2Row.getByRole("button", { name: "Edit", exact: true }).click();
  await bioLib.getByLabel("Limit max").fill("2.0");
  await bioLib.getByRole("button", { name: /save quantity limit/i }).click();
  await o2Row.getByText("2").waitFor({ state: "visible" });

  const repinBtn = bioLib.getByRole("button", { name: /update card to latest set/i });
  await repinBtn.waitFor({ state: "visible" });
  await repinBtn.click();
  await repinBtn.waitFor({ state: "detached" });
  await shot("bio-limits-edited-and-repin");

  await bioLib.getByRole("button", { name: "Close biology model library" }).click();
  await bioLib.waitFor({ state: "detached" });

  // 4. Pin the Biology model card on the PBR unit and set a Process unit limit (temperature max 10 degC -> exceeded)
  await inspector.getByRole("tab", { name: "Biology", exact: true }).click();
  const useCardBtn = inspector.getByRole("button", { name: /Use model card Growth model/i });
  await useCardBtn.waitFor({ state: "visible" });
  await useCardBtn.click();
  await inspector.getByRole("button", { name: /Pinned Growth model/i }).waitFor({ state: "visible" });

  const limitsSection = page.getByTestId("process-limits-section");
  await limitsSection.locator("summary").click();
  await limitsSection.getByLabel("Limit max").fill("10");
  await limitsSection.getByRole("button", { name: "Save limit", exact: true }).click();
  await limitsSection.getByTestId("object-limit-temperature").waitFor({ state: "visible" });
  await shot("process-unit-limit-and-card");

  // 5. Generate an Environment profile via visible controls
  await page.getByRole("button", { name: "Environment…" }).click();
  const envDialog = page.getByRole("dialog", { name: "Environment profiles" });
  await envDialog.waitFor({ state: "visible" });
  const siteSection = envDialog.locator("section.environment-card").filter({ has: page.getByRole("heading", { name: "Site" }) });
  await siteSection.getByLabel("Site name").fill("Walk Site");
  await siteSection.getByLabel("Latitude (°)").fill("45");
  await siteSection.getByLabel("Longitude (°)").fill("10");
  await siteSection.getByLabel("Elevation (m)").fill("100");
  await siteSection.getByRole("button", { name: "Save site", exact: true }).click();
  await envDialog.getByRole("status").filter({ hasText: "Site saved." }).waitFor({ state: "visible" });
  const genSection = envDialog.locator("section.environment-card").filter({ has: page.getByRole("heading", { name: "Create profile" }) });
  await genSection.getByLabel("First interval end (UTC)").fill("2026-01-01T00:00");
  await genSection.getByLabel("Days").fill("2");
  await genSection.getByLabel("Generator").selectOption("synthetic_day");
  await envDialog.getByRole("button", { name: "Generate", exact: true }).click();
  await envDialog.locator(".environment-profile-list button strong", { hasText: /Clear sky/ }).first().waitFor({ state: "visible" });
  await envDialog.getByRole("button", { name: "Close Environment" }).click();
  await envDialog.waitFor({ state: "detached" });

  // 6. Navigate to Dynamic Studio via visible link, run simulation, and verify limit checks
  await page.getByRole("link", { name: "Design › Dynamic", exact: true }).click();
  await page.getByRole("region", { name: "Dynamic Studio" }).waitFor();
  await page.getByRole("navigation", { name: "Dynamic simulation steps" }).getByRole("button", { name: /Scenario/ }).click();
  await page.locator('[aria-label="Scenario editor"]').waitFor();

  const profileSelect = page.getByLabel("Environment profile");
  const optionVal = await profileSelect.locator("option", { hasText: "Clear sky" }).first().getAttribute("value");
  assert(optionVal, "generated environment profile option not found");
  await profileSelect.selectOption(optionVal);
  await page.getByLabel("Start (UTC)").fill("2026-01-01T00:15:00Z");
  await page.getByLabel("End (UTC)").fill("2026-01-02T00:00:00Z");

  const unitCheckbox = page.getByLabel(/^Unit /).first();
  if (!(await unitCheckbox.isChecked())) await unitCheckbox.check();
  await page.getByRole("button", { name: "Save scenario" }).click();
  await page.getByRole("status").filter({ hasText: "Saved scenario" }).waitFor();

  await page.getByRole("navigation", { name: "Dynamic simulation steps" }).getByRole("button", { name: /Run/ }).first().click();
  const startRunResPromise = page.waitForResponse(
    (r) => r.request().method() === "POST" && /\/dynamic\/runs$/.test(r.url()),
  );
  await page.getByRole("button", { name: "Start run" }).click();
  const startRunRes = await startRunResPromise;
  assert(startRunRes.ok(), `Start run failed with HTTP ${startRunRes.status()}: ${await startRunRes.text()}`);
  const runRow = page.locator('ul[aria-label="Dynamic runs"] li').first();
  await runRow.locator("[data-run-status]", { hasText: /succeeded|failed|cancelled/ }).waitFor({ timeout: 240_000 });
  const runStatus = (await runRow.locator("[data-run-status]").innerText()).trim();
  assert(runStatus === "succeeded", `dynamic run ended with status: ${runStatus}`);

  await runRow.getByRole("button", { name: /View results of run/ }).click();
  const results = page.locator("section.dyn-results");
  await results.waitFor();

  const limitChecks = results.getByTestId("dynamic-limit-checks");
  await limitChecks.waitFor({ state: "visible" });
  await shot("dynamic-run-limit-checks");
  const withinCount = await limitChecks.locator('tr[data-verdict="within"]').count();
  const exceededCount = await limitChecks.locator('tr[data-verdict="exceeded"]').count();
  const missingCount = await limitChecks.locator('tr[data-verdict="missing"]').count();
  const checksText = await limitChecks.innerText();
  assert(withinCount > 0, `expected at least one 'within' verdict, got:\n${checksText}`);
  assert(exceededCount > 0, `expected at least one 'exceeded' verdict, got:\n${checksText}`);
  assert(missingCount > 0, `expected at least one 'missing' verdict, got:\n${checksText}`);
  assert(
    checksText.includes("Limite non inserito: tolleranza non verificata"),
    `expected Italian missing-limit warning, got:\n${checksText}`,
  );

  assert(pageErrors.length === 0, `Page errors: ${pageErrors.join("; ")}`);
  assert(http5xx.length === 0, `HTTP 5xx errors: ${http5xx.join("; ")}`);

  await writeFile(
    join(evidence, "summary.json"),
    JSON.stringify(
      {
        spec: "471",
        head,
        status: "pass",
        pageErrors: 0,
        http5xx: 0,
        screenshots,
      },
      null,
      2,
    ),
  );
  console.log("471 quantity limits browser walk: PASS");
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await delay(500);
  await rm(dataRoot, { recursive: true, force: true }).catch(() => undefined);
}
