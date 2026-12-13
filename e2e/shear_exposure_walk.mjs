#!/usr/bin/env node
// Spec 469 (SHEAR-EXPOSURE-1): clean-profile browser walk from `/` via visible controls.
// Covers AC 9:
//   - Navigation from `/` via visible controls to Process editor & Biology model library
//   - Flowsheet: S1 -> PBR1 -> S2 -> SE1 -> S3 (ShearExposure unit added via UI palette)
//   - Biology model library: creating card initially without phi / wall_shear_stress limit
//   - ShearExposureInspector: insert refusal banner pointing to CFD (`has_inserts=true`)
//   - Switching to valid screening source -> dynamic simulation -> honest missing-data
//     message ("questo dato manca, non posso calcolarlo") without fabricated pass or 0%
//   - Updating Biology card with `phi` + `wall_shear_stress` limit, re-pinning, re-running ->
//     verifying evaluated shear stress & (1 - phi)^n survival + Spec 471 limit-checks
//   - Toggling `returns_to_culture=false` (harvest path), re-running -> verifying harvest
//     non-penalty badge (`culture_viability_penalty_applied=false`) with zero page errors and zero HTTP 5xx.
// Usage:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   node e2e/shear_exposure_walk.mjs <evidence-dir>

import { createHash } from "node:crypto";
import { existsSync, openSync, readdirSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { homedir, tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/shear_exposure_walk.mjs <evidence-dir>\nJARVISOS_PROOF_PORT (default 8473)");
  process.exit(0);
}

const findPlaywrightModule = () => {
  if (process.env.PLAYWRIGHT_MODULE) return process.env.PLAYWRIGHT_MODULE;
  const npxRoot = join(homedir(), ".npm", "_npx");
  if (existsSync(npxRoot)) {
    for (const entry of readdirSync(npxRoot)) {
      for (const candidate of ["index.mjs", "index.js"]) {
        const modPath = join(npxRoot, entry, "node_modules", "playwright", candidate);
        if (existsSync(modPath)) return modPath;
      }
    }
  }
  return "playwright";
};

const playwright = await import(findPlaywrightModule());
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8473);
const assert = (cond, msg) => {
  if (!cond) throw new Error(msg);
};
assert(Number.isInteger(port) && port >= 1 && port <= 65535 && port !== 8000, `invalid proof port: ${port}`);
assert(process.argv[2], "usage: shear_exposure_walk.mjs <evidence-dir>");

const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-469-"));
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
  const executablePath = process.env.PLAYWRIGHT_EXECUTABLE_PATH;
  browser = await chromium.launch({ headless: true, ...(executablePath ? { executablePath } : {}) });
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
  await page.locator('.guided-flow-bar__create-form input[type="text"]').first().fill("Shear Exposure Walk");
  const createdQuestion = page.waitForResponse(
    (r) => r.request().method() === "POST" && /\/engineering\/guided-questions$/.test(r.url()),
  );
  await page.getByRole("button", { name: "Crea domanda" }).click();
  const workspaceId = (await (await createdQuestion).json()).workspace_id;
  assert(workspaceId, "guided question did not return workspace_id");
  await page.locator(".guided-flow-bar__question-card", { hasText: "Shear Exposure Walk" }).click();

  const openProcessEditor = async () => {
    const tools = page.getByRole("navigation", { name: "Design tools" });
    if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible())) {
      await tools.getByText("More Design tools").click();
    }
    await tools.getByRole("link", { name: "Process editor", exact: true }).click();
    await page.getByRole("heading", { name: "Process workspace" }).waitFor();
  };
  await openProcessEditor();

  // 2. Create Process draft, set Thermo, add S1 -> PBR -> S2 -> SE -> S3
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
  await palette.getByRole("button", { name: "Material stream" }).click();
  await page.locator(".draft-inspector__title h3", { hasText: /\bS3$/ }).waitFor();

  await palette.getByRole("button", { name: "Photobioreactor (T1)", exact: true }).click();
  const pbrInspector = page.getByRole("region", { name: "Photobioreactor inspector" });
  await pbrInspector.waitFor();
  const pbrTag = (await page.locator(".draft-inspector__title h3").innerText()).trim().split(/\s+/).pop();

  await palette.getByRole("button", { name: "Shear exposure", exact: true }).click();
  const shearInspector = page.getByTestId("shear-exposure-inspector");
  await shearInspector.waitFor();
  const seTag = (await page.locator(".draft-inspector__title h3").innerText()).trim().split(/\s+/).pop();

  const selectFlowsheetObject = async (tag) => {
    const node = page.locator(".draft-node").filter({ has: page.locator(".draft-node__tag", { hasText: new RegExp(`^${tag}$`) }) }).first();
    await node.click();
    await page.locator(".draft-inspector__title h3", { hasText: new RegExp(`\\b${tag}$`) }).waitFor();
  };

  const waitPatch = () =>
    page.waitForResponse(
      (r) => r.request().method() === "POST" && /\/process\/drafts\/[^/]+\/patch/.test(r.url()),
      { timeout: 15_000 },
    );

  // Configure S1: target -> PBR port 0, flow = 0.56889 kg/s (2.0 m3/h @ 1024 kg/m3), Water=1, culture
  await selectFlowsheetObject("S1");
  const s1Target = page.getByLabel("Stream target");
  const s1TargetVal = await s1Target.locator("option").evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", pbrTag);
  assert(s1TargetVal, `Stream target option for '${pbrTag}' port 0 not found`);
  const s1Patch = waitPatch();
  await s1Target.selectOption(s1TargetVal);
  await s1Patch;

  await page.getByRole("textbox", { name: "Pressure", exact: true }).fill("101325");
  await page.getByLabel("Pressure unit", { exact: true }).selectOption("Pa");
  await page.getByRole("textbox", { name: "Temperature", exact: true }).fill("298.15");
  await page.getByLabel("Temperature unit", { exact: true }).selectOption("K");
  await page.getByRole("textbox", { name: "Mass flow", exact: true }).fill("0.56889");
  await page.getByLabel("Mass flow unit", { exact: true }).selectOption("kg/s");
  const condPatch = waitPatch();
  await page.getByRole("button", { name: "Apply conditions" }).click();
  await condPatch;

  await page.getByLabel("Water mass fraction").fill("1");
  const compPatch = waitPatch();
  await page.getByRole("button", { name: "Apply mass composition" }).click();
  await compPatch;

  const cultureCheck = page.getByLabel("This feed carries a culture");
  if (!(await cultureCheck.isChecked())) await cultureCheck.check();
  await page.getByRole("textbox", { name: "Biomass X", exact: true }).fill("0.5");
  await page.getByRole("textbox", { name: "Dissolved nitrogen (as N)", exact: true }).fill("0.05");
  await page.getByRole("textbox", { name: "Dissolved O₂", exact: true }).fill("0.008");
  await page.getByRole("textbox", { name: "Salinity", exact: true }).fill("35");
  const cultPatch = waitPatch();
  await page.getByRole("button", { name: "Apply culture" }).click();
  await cultPatch;

  // S2: PBR port 0 -> ShearExposure port 0
  await selectFlowsheetObject("S2");
  const s2Src = page.getByLabel("Stream source");
  const s2SrcVal = await s2Src.locator("option").evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", pbrTag);
  assert(s2SrcVal, `Stream source option for '${pbrTag}' not found`);
  const s2SrcPatch = waitPatch();
  await s2Src.selectOption(s2SrcVal);
  await s2SrcPatch;
  const s2Dst = page.getByLabel("Stream target");
  const s2DstVal = await s2Dst.locator("option").evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", seTag);
  assert(s2DstVal, `Stream target option for '${seTag}' not found`);
  const s2DstPatch = waitPatch();
  await s2Dst.selectOption(s2DstVal);
  await s2DstPatch;

  // S3: ShearExposure port 0 -> product
  await selectFlowsheetObject("S3");
  const s3Src = page.getByLabel("Stream source");
  const s3SrcVal = await s3Src.locator("option").evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", seTag);
  assert(s3SrcVal, `Stream source option for '${seTag}' not found`);
  const s3Patch = waitPatch();
  await s3Src.selectOption(s3SrcVal);
  await s3Patch;

  // Configure PBR parameters needed for dynamic run
  await selectFlowsheetObject(pbrTag);
  await pbrInspector.waitFor();
  const pbrParams = [
    ["Geometry", [["Tube inner diameter", "0.0436"], ["Tube length", "33.5"], ["Tube count", "1"]]],
    ["Operation", [
      ["Liquid velocity", "0.37"],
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
      ["Diel temperature amplitude", "0"],
    ]],
  ];
  for (const [tab, fields] of pbrParams) {
    await pbrInspector.getByRole("tab", { name: tab, exact: true }).click();
    for (const [label, value] of fields) {
      await pbrInspector.getByRole("textbox", { name: label, exact: true }).fill(value);
    }
    const pPatch = waitPatch();
    await pbrInspector.getByRole("button", { name: new RegExp(`^Apply ${tab.toLowerCase().replace(/[&]/g, "\\&")} inputs$`) }).click();
    await pPatch;
  }

  // 3. Configure ShearExposure: verify insert-refusal banner -> switch to valid pipe -> set params
  await selectFlowsheetObject(seTag);
  await shearInspector.waitFor();

  const insertsToggle = shearInspector.getByTestId("shear-has-inserts");
  const insPatch1 = waitPatch();
  await insertsToggle.check();
  await insPatch1;
  const refusalBanner = shearInspector.getByTestId("shear-insert-refusal-banner");
  await refusalBanner.waitFor({ state: "visible" });
  const refusalText = await refusalBanner.innerText();
  assert(refusalText.includes("CFD"), `expected CFD mention in insert refusal banner, got: ${refusalText}`);
  await shot("shear-insert-refusal-banner");

  const insPatch2 = waitPatch();
  await insertsToggle.uncheck();
  await insPatch2;
  await refusalBanner.waitFor({ state: "detached" });

  await shearInspector.getByRole("textbox", { name: "Pipe diameter", exact: true }).fill("0.0436");
  await shearInspector.getByRole("textbox", { name: "Fluid density override", exact: true }).fill("1024");
  await shearInspector.getByRole("textbox", { name: "Fluid dynamic viscosity override", exact: true }).fill("0.0018");
  const paramPatch = waitPatch();
  await shearInspector.getByTestId("shear-apply-params").click();
  await paramPatch;

  // 4. Open Biology library: verify phi field, create initial card WITHOUT phi or wall_shear_stress limit -> test missing-data honesty
  await page.getByRole("button", { name: /Biology models/i }).click();
  const bioLib = page.getByTestId("biology-model-library");
  await bioLib.waitFor({ state: "visible" });
  await bioLib.getByRole("button", { name: /New empty template/i }).click();
  await bioLib.getByLabel("Temperature factor").selectOption("temperature.isothermal");

  const baseBioParams = [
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
  await paramTable.locator("tbody tr", { hasText: "Per-passage shear damage fraction φ" }).waitFor({ state: "visible" });
  for (const [label, val] of baseBioParams) {
    const row = paramTable.locator("tbody tr", { hasText: label });
    await row.getByRole("button", { name: "Edit", exact: true }).click();
    await bioLib.getByLabel(`${label} value`, { exact: true }).fill(val);
    await row.getByRole("button", { name: "Save", exact: true }).click();
    await row.getByRole("button", { name: "Edit", exact: true }).waitFor({ state: "visible" });
  }
  await bioLib.getByRole("button", { name: /save model card/i }).click();
  await bioLib.getByRole("button", { name: "Close biology model library" }).click();
  await bioLib.waitFor({ state: "detached" });

  // Pin initial no-phi / no-limit card onto PBR (SE1 inherits via connected loop)
  await selectFlowsheetObject(pbrTag);
  await pbrInspector.getByRole("tab", { name: "Biology", exact: true }).click();
  const pinPatch = waitPatch();
  await pbrInspector.getByRole("button", { name: /Use model card Growth model/i }).click();
  await pinPatch;
  await pbrInspector.getByRole("button", { name: /Pinned Growth model/i }).waitFor({ state: "visible" });

  // Generate Environment profile & run first Dynamic simulation (expect honest missing-data!)
  const siteGetPromise = page.waitForResponse(
    (r) => r.request().method() === "GET" && /\/environment\/site$/.test(new URL(r.url()).pathname),
  );
  const profilesGetPromise = page.waitForResponse(
    (r) => r.request().method() === "GET" && /\/environment\/profiles$/.test(new URL(r.url()).pathname),
  );
  await page.getByRole("button", { name: "Environment…" }).click();
  const envDialog = page.getByRole("dialog", { name: "Environment profiles" });
  await envDialog.waitFor({ state: "visible" });
  const [siteGetRes, profilesGetRes] = await Promise.all([siteGetPromise, profilesGetPromise]);
  assert(siteGetRes.ok(), `GET /environment/site failed with HTTP ${siteGetRes.status()}`);
  assert(profilesGetRes.ok(), `GET /environment/profiles failed with HTTP ${profilesGetRes.status()}`);
  const siteSection = envDialog.locator("section.environment-card").filter({ has: page.getByRole("heading", { name: "Site" }) });
  const siteNameInput = siteSection.getByLabel("Site name");
  const siteLatInput = siteSection.getByLabel("Latitude (°)");
  const siteLonInput = siteSection.getByLabel("Longitude (°)");
  const siteElevInput = siteSection.getByLabel("Elevation (m)");
  await siteNameInput.fill("Walk Site");
  await siteLatInput.fill("45");
  await siteLonInput.fill("10");
  await siteElevInput.fill("100");
  assert((await siteNameInput.inputValue()) === "Walk Site", `Site name mismatch: ${await siteNameInput.inputValue()}`);
  assert((await siteLatInput.inputValue()) === "45", `Latitude mismatch: ${await siteLatInput.inputValue()}`);
  assert((await siteLonInput.inputValue()) === "10", `Longitude mismatch: ${await siteLonInput.inputValue()}`);
  assert((await siteElevInput.inputValue()) === "100", `Elevation mismatch: ${await siteElevInput.inputValue()}`);
  const sitePutPromise = page.waitForResponse(
    (r) => r.request().method() === "PUT" && /\/environment\/site$/.test(new URL(r.url()).pathname),
  );
  await siteSection.getByRole("button", { name: "Save site", exact: true }).click();
  const siteAlert = envDialog.getByRole("alert");
  if (await siteAlert.isVisible()) {
    throw new Error(`Site save validation alert: ${await siteAlert.textContent()}`);
  }
  const sitePutRes = await sitePutPromise;
  assert(sitePutRes.ok(), `PUT /environment/site failed with HTTP ${sitePutRes.status()}: ${await sitePutRes.text()}`);
  await envDialog.getByRole("status").filter({ hasText: "Site saved." }).waitFor({ state: "visible" });
  const genSection = envDialog.locator("section.environment-card").filter({ has: page.getByRole("heading", { name: "Create profile" }) });
  await genSection.getByLabel("First interval end (UTC)").fill("2026-01-01T00:00");
  await genSection.getByLabel("Days").fill("2");
  await genSection.getByLabel("Generator").selectOption("synthetic_day");
  await envDialog.getByRole("button", { name: "Generate", exact: true }).click();
  await envDialog.locator(".environment-profile-list button strong", { hasText: /Clear sky/ }).first().waitFor({ state: "visible" });
  await envDialog.getByRole("button", { name: "Close Environment" }).click();
  await envDialog.waitFor({ state: "detached" });

  await page.getByRole("link", { name: "Design › Dynamic", exact: true }).click();
  await page.getByRole("region", { name: "Dynamic Studio" }).waitFor();
  await page.getByRole("navigation", { name: "Dynamic simulation steps" }).getByRole("button", { name: /Scenario/ }).click();
  await page.locator('[aria-label="Scenario editor"]').waitFor();
  const profileSelect = page.getByLabel("Environment profile");
  const optionVal = await profileSelect.locator("option", { hasText: "Clear sky" }).first().getAttribute("value");
  assert(optionVal, "generated environment profile option not found");
  await profileSelect.selectOption(optionVal);
  await page.getByLabel("Start (UTC)").fill("2026-01-01T00:15:00Z");
  await page.getByLabel("End (UTC)").fill("2026-01-01T01:15:00Z");
  const unitCheckbox = page.getByLabel(/^Unit /).first();
  if (!(await unitCheckbox.isChecked())) await unitCheckbox.check();
  await page.getByRole("button", { name: "Save scenario" }).click();
  await page.getByRole("status").filter({ hasText: "Saved scenario" }).waitFor();

  const runDynamicAndOpenResults = async () => {
    await page.getByRole("navigation", { name: "Dynamic simulation steps" }).getByRole("button", { name: /Run/ }).first().click();
    const startRunResPromise = page.waitForResponse(
      (r) => r.request().method() === "POST" && /\/dynamic\/runs$/.test(r.url()),
    );
    await page.getByRole("button", { name: "Start run" }).click();
    const startRunRes = await startRunResPromise;
    assert(startRunRes.ok(), `Start run failed with HTTP ${startRunRes.status()}: ${await startRunRes.text()}`);
    const { job_id: jobId } = await startRunRes.json();
    assert(jobId, "Start run response did not return job_id");
    const runRow = page.locator(`ul[aria-label="Dynamic runs"] li[data-job="${jobId}"]`);
    await runRow.waitFor({ state: "visible", timeout: 30_000 });
    await page.locator(`ul[aria-label="Dynamic runs"] li[data-job="${jobId}"][data-status="succeeded"], ul[aria-label="Dynamic runs"] li[data-job="${jobId}"][data-status="failed"], ul[aria-label="Dynamic runs"] li[data-job="${jobId}"][data-status="cancelled"]`).waitFor({ state: "visible", timeout: 240_000 });
    const runStatus = await runRow.getAttribute("data-status");
    assert(runStatus === "succeeded", `dynamic run ended with status: ${runStatus}`);
    await runRow.getByRole("button", { name: /View results of run/ }).click();
    const results = page.locator("section.dyn-results");
    await results.waitFor();
    return results;
  };

  const resultsMissing = await runDynamicAndOpenResults();
  const shearMissingPanel = resultsMissing.getByTestId("dynamic-shear-exposure");
  await shearMissingPanel.waitFor({ state: "visible" });
  const missingText = await shearMissingPanel.innerText();
  assert(missingText.includes("questo dato manca, non posso calcolarlo"), `expected missing-data copy, got:\n${missingText}`);
  await shot("shear-missing-data-honesty");

  // 5. Return to Process editor -> set phi=0.02 and wall_shear_stress max=2.0 Pa in Biology, repin card -> re-run!
  await openProcessEditor();
  await page.getByRole("button", { name: /Biology models/i }).click();
  await bioLib.waitFor({ state: "visible" });

  const phiRow = bioLib.locator("table", { hasText: "Model parameters and provenance" }).locator("tbody tr", { hasText: "Per-passage shear damage fraction φ" });
  await phiRow.getByRole("button", { name: "Edit", exact: true }).click();
  await bioLib.getByLabel("Per-passage shear damage fraction φ value", { exact: true }).fill("0.02");
  await phiRow.getByRole("button", { name: "Save", exact: true }).click();
  await phiRow.getByRole("button", { name: "Edit", exact: true }).waitFor({ state: "visible" });

  await bioLib.getByLabel("Limit quantity").fill("wall_shear_stress");
  await bioLib.getByLabel("Limit min").fill("");
  await bioLib.getByLabel("Limit max").fill("2.0");
  await bioLib.getByLabel("Limit unit").fill("Pa");
  await bioLib.getByRole("button", { name: /save quantity limit/i }).click();
  await bioLib.getByTestId("bio-limit-row-wall_shear_stress").waitFor({ state: "visible" });

  await bioLib.getByRole("button", { name: /update card to latest set/i }).click();
  await bioLib.getByRole("button", { name: /update card to latest set/i }).waitFor({ state: "detached" });
  await bioLib.getByRole("button", { name: "Close biology model library" }).click();
  await bioLib.waitFor({ state: "detached" });

  // Re-pin updated card on PBR (latest card revision)
  await selectFlowsheetObject(pbrTag);
  await pbrInspector.getByRole("tab", { name: "Biology", exact: true }).click();
  const repinPatch = waitPatch();
  await pbrInspector.getByRole("button", { name: /Use model card Growth model/i }).click();
  await repinPatch;
  await pbrInspector.getByRole("button", { name: /Pinned Growth model/i }).waitFor({ state: "visible" });

  await page.getByRole("link", { name: "Design › Dynamic", exact: true }).click();
  await page.getByRole("region", { name: "Dynamic Studio" }).waitFor();
  const resultsEvaluated = await runDynamicAndOpenResults();
  const shearEvalPanel = resultsEvaluated.getByTestId("dynamic-shear-exposure");
  await shearEvalPanel.waitFor({ state: "visible" });
  await shearEvalPanel.getByTestId(`shear-status-${seTag}`).filter({ hasText: "evaluated" }).waitFor({ state: "visible" });
  const evalText = await shearEvalPanel.innerText();
  assert(!evalText.includes("questo dato manca"), `expected evaluated survival, got:\n${evalText}`);
  const limitChecks = resultsEvaluated.getByTestId("dynamic-limit-checks");
  await limitChecks.waitFor({ state: "visible" });
  assert((await limitChecks.locator('tr[data-verdict="within"]').count()) > 0, "expected within verdict in limit-checks");
  await shot("shear-evaluated-survival");

  // 6. Toggle returns_to_culture=false (harvest path) -> re-run -> verify non-penalty badge
  await openProcessEditor();
  await selectFlowsheetObject(seTag);
  await shearInspector.waitFor();
  const harvPatch = waitPatch();
  await shearInspector.getByTestId("shear-returns-to-culture").uncheck();
  await harvPatch;
  await shearInspector.getByTestId("shear-harvest-hint").waitFor({ state: "visible" });

  await page.getByRole("link", { name: "Design › Dynamic", exact: true }).click();
  await page.getByRole("region", { name: "Dynamic Studio" }).waitFor();
  const resultsHarvest = await runDynamicAndOpenResults();
  const shearHarvestPanel = resultsHarvest.getByTestId("dynamic-shear-exposure");
  await shearHarvestPanel.waitFor({ state: "visible" });
  await shearHarvestPanel.getByTestId(`shear-harvest-badge-${seTag}`).waitFor({ state: "visible" });
  await shot("shear-harvest-non-penalty");

  assert(pageErrors.length === 0, `Page errors: ${pageErrors.join("; ")}`);
  assert(http5xx.length === 0, `HTTP 5xx errors: ${http5xx.join("; ")}`);

  await writeFile(
    join(evidence, "summary.json"),
    JSON.stringify(
      {
        spec: "469",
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
  console.log("469 shear exposure browser walk: PASS");
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await delay(500);
  await rm(dataRoot, { recursive: true, force: true }).catch(() => undefined);
}
