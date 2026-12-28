#!/usr/bin/env node
// Spec 517: real Process PBR steady results and PBR_BRANCH_UNRESOLVED, from `/`.
// Every project, model, flowsheet and run mutation below uses a visible browser control.
// Requires the real DWSIM MCP because a Process steady run flashes material streams.

import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/517_process_pbr_walk.mjs <evidence-dir>\nRequires JARVISOS_DWSIM_MCP_PATH and JARVISOS_DWSIM_MCP_SHA256; JARVISOS_PROOF_PORT defaults to 8517.");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: node e2e/517_process_pbr_walk.mjs <evidence-dir>");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });
const summary = {
  spec: "517", head: spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim(),
  started_at: new Date().toISOString(), browser: null, status: "failed", steps: [], screenshots: [],
  page_errors: [], http_5xx: [],
};
const record = (step, detail = {}) => summary.steps.push({ step, status: "pass", ...detail });
const assert = (condition, message) => { if (!condition) throw new Error(message); };
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8517);
const base = `http://127.0.0.1:${port}`;
let server;
let browser;
let page;
let dataRoot;

try {
  assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, `invalid proof port: ${port}`);
  assert(process.env.JARVISOS_DWSIM_MCP_PATH && process.env.JARVISOS_DWSIM_MCP_SHA256,
    "Process steady Run needs the real DWSIM MCP: set JARVISOS_DWSIM_MCP_PATH and JARVISOS_DWSIM_MCP_SHA256");
  await new Promise((ok, fail) => {
    const probe = createServer().once("error", () => fail(new Error(`proof port ${port} is in use`)))
      .once("listening", () => probe.close(ok)).listen(port, "127.0.0.1");
  });
  const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
  const chromium = pw.chromium ?? pw.default.chromium;
  const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
  dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-517-"));
  const controlDir = join(dataRoot, "control");
  await mkdir(join(controlDir, "continuity", "jobs"), { recursive: true });
  await mkdir(join(dataRoot, "relay-repo", ".agent-relay", "devctx"), { recursive: true });
  await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
  const env = {
    ...process.env, PYTHONPATH: backend, JARVISOS_DATA_ROOT: dataRoot, JARVIS_CONTROL_DIR: controlDir,
    RELAY_CONTINUITY_DIR: join(controlDir, "continuity"), JARVIS_RELAY_REPO: join(dataRoot, "relay-repo"),
    XDG_STATE_HOME: join(dataRoot, "host"), LOCALAPPDATA: join(dataRoot, "host"),
    JARVISOS_AGY_BIN: "/nonexistent/agy", JARVISOS_CODEX_BIN: "/nonexistent/codex",
    JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay", LANG: "C.UTF-8", LC_ALL: "C.UTF-8",
  };
  delete env.GH_TOKEN; delete env.GITHUB_TOKEN; delete env.JARVISOS_GITHUB_READ_TOKEN;
  const init = spawnSync(python, ["-c", "from app.core.database import initialize_database; initialize_database()"],
    { cwd: backend, env, encoding: "utf8" });
  assert(init.status === 0, `storage initialization failed: ${init.stderr}`);
  const log = openSync(join(evidence, "backend.log"), "w");
  server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
    { cwd: backend, env, stdio: ["ignore", log, log] });
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "proof backend exited before becoming healthy");
    try { if ((await fetch(`${base}/health`)).ok) break; } catch { /* wait for startup */ }
    assert(i < 120, "proof backend did not become healthy");
    await delay(500);
  }

  browser = await chromium.launch({ headless: true,
    ...(process.env.PLAYWRIGHT_EXECUTABLE_PATH ? { executablePath: process.env.PLAYWRIGHT_EXECUTABLE_PATH } : {}) });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: "light" });
  page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("pageerror", (error) => summary.page_errors.push(error.message));
  page.on("response", (response) => {
    if (response.status() >= 500) summary.http_5xx.push(`${response.status()} ${response.request().method()} ${response.url().replace(base, "")}`);
  });
  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({ file: file.slice(evidence.length + 1), sha256: createHash("sha256").update(await readFile(file)).digest("hex") });
  };
  const patched = async (action) => {
    const response = page.waitForResponse((r) => r.request().method() === "POST" && /\/process\/drafts\/[^/]+\/patch$/.test(r.url()));
    await action();
    const result = await response;
    assert(result.ok(), `draft patch failed: HTTP ${result.status()} ${await result.text()}`);
  };
  const selectTag = async (tag) => {
    await page.locator(".draft-node").filter({ has: page.locator(".draft-node__tag", { hasText: new RegExp(`^${tag}$`) }) }).first().click();
    await page.locator(".draft-inspector__title h3", { hasText: new RegExp(`\\b${tag}$`) }).waitFor();
  };
  const selectPort = async (control, tag) => {
    const value = await control.locator("option").evaluateAll((options, expected) =>
      options.find((option) => option.value.endsWith(":0") && option.textContent?.includes(expected))?.value ?? "", tag);
    assert(value, `no visible port 0 option for ${tag}`);
    await patched(() => control.selectOption(value));
  };
  const setQuantity = async (scope, label, value, unit) => {
    const selector = scope.getByLabel(`${label} unit`, { exact: true });
    // QuantityInput disables the selector for quantities with a single display unit.
    if (await selector.isEnabled()) await selector.selectOption({ value: unit });
    assert(await selector.inputValue() === unit, `${label} must use ${unit}`);
    await scope.getByRole("textbox", { name: label, exact: true }).fill(value);
  };
  const setBio = async (library, label, value) => {
    const row = library.locator("table.bio-parameter-table tbody tr", { hasText: label });
    await row.getByRole("button", { name: "Edit", exact: true }).click();
    await library.getByLabel(`${label} value`, { exact: true }).fill(value);
    await row.getByRole("button", { name: "Save", exact: true }).click();
    await row.getByRole("button", { name: "Edit", exact: true }).waitFor();
    assert(!(await library.locator(".bio-library__notice").filter({ hasText: /failed|invalid|missing/i }).count()), `Biology value ${label} was refused`);
  };

  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await shot("root-clean-profile");
  await page.getByLabel("Workspace name").fill("Spec 517 PBR branch walk");
  await page.getByRole("button", { name: "Create workspace", exact: true }).click();
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  const tools = page.getByRole("navigation", { name: "Design tools" });
  if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible())) await tools.getByText("More Design tools").click();
  await tools.getByRole("link", { name: "Process editor", exact: true }).click();
  await page.getByRole("heading", { name: "Process workspace" }).waitFor();
  await page.getByText("Advanced · Native DWSIM cases", { exact: true }).click();
  await page.getByRole("tab", { name: "Flowsheet draft" }).click();
  await page.getByRole("button", { name: "Crea bozza di processo" }).click();
  const toolbar = page.getByRole("toolbar", { name: "Azioni processo" });
  await toolbar.waitFor();
  record("reach_process_from_root_by_visible_controls");
  await shot("process-empty-draft");

  // A new draft with no compounds opens the setup drawer automatically.
  const setup = page.getByRole("region", { name: "Sostanze e termodinamica" });
  await patched(() => setup.getByLabel("Pacchetto termodinamico").selectOption("NRTL"));
  const water = setup.getByRole("checkbox", { name: "Water", exact: true });
  await patched(() => water.click());
  await setup.getByRole("checkbox", { name: "Water", exact: true, checked: true }).waitFor();
  await setup.getByRole("button", { name: "Chiudi configurazione" }).click();
  const palette = page.getByRole("complementary", { name: "Tavolozza" });
  await palette.getByRole("button", { name: "Corrente materiale" }).click();
  await page.locator(".draft-inspector__title h3", { hasText: /\bS1$/ }).waitFor();
  await palette.getByRole("button", { name: "Corrente materiale" }).click();
  await page.locator(".draft-inspector__title h3", { hasText: /\bS2$/ }).waitFor();
  await palette.getByRole("button", { name: "Photobioreactor (T1)", exact: true }).click();
  const inspector = page.getByRole("region", { name: "Ispettore PBR" });
  await inspector.waitFor();
  const pbrTag = (await page.locator(".draft-inspector__title h3").innerText()).trim().split(/\s+/).pop();

  // The documented 517 coexistence fixture: V = 10π(.05)^2(100)/4 m³,
  // D = .015 h⁻¹ (then .065 h⁻¹), X_in = 0, N_in = .2 kg/m³, O2_in = .008 kg/m³.
  // Density is obtained by the real DWSIM stream flash, so the measured D is checked in Results.
  const volume = 10 * Math.PI * 0.05 ** 2 * 100 / 4;
  const feedMassFlow = (dilution) => String(dilution * volume * 1000 / 3600);
  await selectTag("S1");
  await selectPort(page.getByLabel("Destinatario corrente"), pbrTag);
  for (const [label, value, unit] of [["Pressure", "101325", "Pa"], ["Temperature", "298.15", "K"], ["Mass flow", feedMassFlow(0.015), "kg/s"]]) {
    await setQuantity(page, label, value, unit);
  }
  await patched(() => page.getByRole("button", { name: "Applica condizioni" }).click());
  await page.getByLabel("Water frazione massiva").fill("1");
  await patched(() => page.getByRole("button", { name: "Applica composizione massiva" }).click());
  await page.getByLabel("Questo alimento contiene una coltura").check();
  for (const [label, value, unit] of [["Biomassa X", "0", "kg/m3"], ["Azoto disciolto (come N)", "0.2", "kg/m3"], ["O₂ disciolto", "0.008", "kg/m3"], ["Salinità", "35", "g/kg"]]) {
    await setQuantity(page, label, value, unit);
  }
  await patched(() => page.getByRole("button", { name: "Applica coltura" }).click());
  await selectTag("S2");
  await selectPort(page.getByLabel("Sorgente corrente"), pbrTag);

  await selectTag(pbrTag);
  const params = [
    ["Geometria", [["Tube inner diameter", "0.05", "m"], ["Tube length", "100", "m"], ["Tube count", "10", "dimensionless"]]],
    ["Operazione", [["Liquid velocity", "0.5", "m/s"], ["Pump efficiency", "60", "percent"],
      ["Baffle friction multiplier", "1.5", "dimensionless"], ["Oxygen transfer coefficient (kLa)", "20", "1/h"],
      ["Oxygen saturation concentration", "8", "mg/L"]]],
    ["Luce e ambiente", [["Peak PAR", "2000", "umol/(m2.s)"], ["Photoperiod", "24", "h"],
      ["Diffuse fraction", "0.2", "dimensionless"], ["Mean culture temperature", "25", "degC"],
      ["Diel temperature amplitude", "0", "K"]]],
  ];
  for (const [tab, fields] of params) {
    await inspector.getByRole("tab", { name: tab, exact: true }).click();
    for (const [label, value, unit] of fields) {
      await setQuantity(inspector, label, value, unit);
    }
    await patched(() => inspector.getByRole("button", { name: `Applica ${tab.toLowerCase()}` }).click());
  }
  await shot("pbr-physical-inputs");

  await toolbar.locator("details.draft-secondary summary").click();
  await toolbar.getByRole("button", { name: "Modelli biologici…" }).click();
  const library = page.getByTestId("biology-model-library");
  await library.waitFor();
  await library.getByRole("button", { name: "New empty template" }).click();
  await library.getByLabel("Light factor").selectOption("light.steele");
  await library.getByLabel("Temperature factor").selectOption("temperature.isothermal");
  await library.getByLabel("Nutrient combination").selectOption("combine.multiplicative");
  await library.getByLabel("μ_max value").fill("0.08");
  for (const [label, value] of [
    ["Optimum irradiance", "150"], ["Nutrient 1 half saturation", "0.005"], ["Specific biomass loss", "0.002"],
    ["Biomass formula coefficient a, H per C-mol — PBR input", "1.8"],
    ["Biomass formula coefficient b, O per C-mol — PBR input", "0.5"],
    ["Biomass formula coefficient c, N per C-mol — PBR input", "0.1"],
    ["Biomass formula coefficient d, P per C-mol — PBR input", "0.01"],
    ["Ash mass fraction w_ash — PBR input", "0.05"],
    ["Specific light extinction k_X — PBR input", "50"],
  ]) await setBio(library, label, value);
  await library.getByRole("button", { name: "Save model card" }).click();
  await library.getByRole("status").filter({ hasText: "Model card created" }).waitFor();
  await shot("steele-card-visible");
  await library.getByRole("button", { name: "Close biology model library" }).click();
  await inspector.getByRole("tab", { name: "Biologia" }).click();
  const pinCard = inspector.getByRole("button", { name: "Usa scheda modello Growth model" });
  await pinCard.waitFor();
  assert(await pinCard.isEnabled(), "Growth model card button is unexpectedly disabled for light.steele");
  await patched(() => pinCard.click());
  await inspector.getByRole("button", { name: "Fissata Growth model" }).waitFor();
  record("configure_and_pin_inhibitory_self_shading_card");

  const runButton = toolbar.getByRole("button", { name: "Calcola il regime", exact: true });
  await runButton.waitFor();
  await inspector.getByRole("tab", { name: "Risultati", exact: true }).click();
  await runButton.click();
  const results = inspector.getByRole("region", { name: "Risultati · Jarvis" });
  await results.locator(".pbr-branch--productive").waitFor({ timeout: 180_000 });
  assert((await results.innerText()).includes("sufficient inoculum is required to avoid washout"),
    "productive result omitted the visible coexistence explanation");
  await results.locator(".pbr-numerics summary").click();
  const successText = await results.innerText();
  for (const fact of ["Intervallo scansione rami", "Limite dominio ricerca", "Coesistenza con dilavamento", "dipendente dall'inoculo", "PBR_BRANCH_COEXISTENCE"])
    assert(successText.includes(fact), `productive result omitted ${fact}`);
  await shot("productive-coexistence-results");
  record("productive_coexistence_visible", { branch: "productive", evidence: "productive-coexistence-results" });

  // Raise dilution through the same feed controls. The 517 fixture has no exclusion bound here;
  // the solver must report its bounded uncertainty rather than washout.
  await selectTag("S1");
  await setQuantity(page, "Mass flow", feedMassFlow(0.065), "kg/s");
  await patched(() => page.getByRole("button", { name: "Applica condizioni" }).click());
  await selectTag(pbrTag);
  await inspector.getByRole("tab", { name: "Luce e ambiente", exact: true }).click();
  await setQuantity(inspector, "Diffuse fraction", "0", "dimensionless");
  await patched(() => inspector.getByRole("button", { name: "Applica luce e ambiente" }).click());
  await inspector.getByRole("tab", { name: "Risultati", exact: true }).click();
  await toolbar.getByRole("button", { name: "Calcola il regime", exact: true }).click();
  const failure = results.locator(".pbr-failure[role='alert']");
  await failure.waitFor({ timeout: 180_000 });
  const heading = await failure.locator("strong").innerText();
  const firstSentence = await failure.locator("p").innerText();
  const fullMessage = await failure.getAttribute("title");
  assert(heading === "Branch could not be resolved", `wrong failure heading: ${heading}`);
  assert(fullMessage?.startsWith("PBR_BRANCH_UNRESOLVED: Scan ["), `wrong failure code/message: ${fullMessage}`);
  for (const fact of ["kg/m³", "pts", "res", "uncertain"])
    assert(firstSentence.includes(fact), `unresolved first sentence omitted ${fact}: ${firstSentence}`);
  assert(!await results.locator(".pbr-branch--washout").count(), "unresolved run was shown as washout");
  await shot("branch-unresolved-results");
  record("typed_unresolved_failure_visible", { code: "PBR_BRANCH_UNRESOLVED", first_sentence: firstSentence, full_message: fullMessage });

  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join(" | ")}`);
  assert(summary.http_5xx.length === 0, `HTTP 5xx: ${summary.http_5xx.join(" | ")}`);
  summary.status = "passed";
} catch (error) {
  summary.error = String(error).slice(0, 1000);
  summary.steps.push({ step: "walk_failure", status: "fail", error: summary.error });
  if (page) {
    const file = join(evidence, "failure.png");
    await page.screenshot({ path: file, fullPage: true }).then(async () => summary.screenshots.push({
      file: "failure.png", sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    })).catch(() => undefined);
  }
  process.exitCode = 1;
} finally {
  summary.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2) + "\n");
  await browser?.close();
  if (server) { server.kill("SIGTERM"); await delay(500); if (server.exitCode === null) server.kill("SIGKILL"); }
  if (dataRoot) await rm(dataRoot, { recursive: true, force: true });
}
