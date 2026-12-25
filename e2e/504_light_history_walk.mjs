#!/usr/bin/env node
// Spec 504 Slice 2: clean-profile Chromium walk from `/`, visible controls only, no seeded geometry.
// Design workspace -> component -> Geometry ("Add filled body" cylinder -> "Rebuild geometry") ->
// CFD -> Mesh (inlet, outlet, enclosure wall -> real OpenFOAM mesh) -> Physics (laminar simpleFoam ->
// real OpenFOAM flow run) -> Light History (select flow run, edit native track/light/exposure settings,
// verify user vs default source attribution and Reset, save, run, inspect distribution/dose/dark-spell
// summary and logs, then threshold-only rerun without re-running OpenFOAM).
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/504_light_history_walk.mjs <evidence-dir> [<data-root-copy>]
//   # or set JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
//
// Env: JARVISOS_PROOF_PORT (8504; 8000 is refused), JARVISOS_PROOF_REGISTRY, JARVISOS_PROOF_CFD_ENV,
//      JARVISOS_PROOF_PYTHON (backend/.venv/bin/python), PLAYWRIGHT_MODULE.
import { createHash } from "node:crypto";
import { copyFile, cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log(
    "JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/504_light_history_walk.mjs <evidence-dir> [<data-root-copy>]  (needs built frontend, OpenFOAM v2412 tools, Playwright)",
  );
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8504);
const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};
assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");
assert(process.argv[2], "usage: 504_light_history_walk.mjs <evidence-dir> [<data-root-copy>]");

const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });
const registry = join(evidence, "operator_registry.yaml");
if (process.env.JARVISOS_PROOF_REGISTRY) {
  await copyFile(process.env.JARVISOS_PROOF_REGISTRY, registry);
} else {
  const cfdEnv = process.env.JARVISOS_PROOF_CFD_ENV;
  assert(
    cfdEnv,
    "set JARVISOS_PROOF_REGISTRY (operator registry YAML) or JARVISOS_PROOF_CFD_ENV (conda env with OpenFOAM v2412)",
  );
  const built = spawnSync(
    python,
    [join(root, "e2e/cfd_operator_registry.py"), "--env", cfdEnv, "--out", registry],
    { cwd: backend, env: { ...process.env, PYTHONPATH: backend }, encoding: "utf8" },
  );
  assert(built.status === 0, `operator registry build failed: ${built.stderr}`);
}

const DIAMETER_MM = 10;
const LENGTH_MM = 100;
const PROJECT = "Spec 504 Light History Proof";
const COMPONENT = "Illuminated pipe";
const END_TIME = "400";
const INLET_VELOCITY = "0.01";
const MEMORY_MB = 2048;
const RUN_TIMEOUT_MS = 10 * 60_000;
const base = `http://127.0.0.1:${port}`;
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();

const CELLS_ACROSS = 10;
const lengthM = LENGTH_MM / 1000;
const diameterM = DIAMETER_MM / 1000;
const pad = 0.02 * Math.sqrt(lengthM ** 2 + 2 * diameterM ** 2);
const BLOCKS = [
  Math.max(1, Math.round((CELLS_ACROSS * (lengthM + 2 * pad)) / (diameterM + 2 * pad))),
  CELLS_ACROSS,
  CELLS_ACROSS,
].join(" ");

const summary = {
  spec: "504",
  slice: "2 (Light History Design UI)",
  head,
  worktree_dirty: Boolean(dirty),
  browser: null,
  started_at: new Date().toISOString(),
  data_root: process.argv[3] ? "temporary copy of the given data root" : "fresh temporary JARVISOS_DATA_ROOT",
  toolchain_registry: "operator_registry.yaml (OpenFOAM v2412 mesh + simpleFoam)",
  seeded: [],
  steps: [],
  screenshots: [],
  console_errors: [],
  page_errors: [],
  foreign_requests: [],
  error_responses: [],
};

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use; refusing to use a foreign backend`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-504-data-"));
if (process.argv[3]) await cp(resolve(process.argv[3]), dataRoot, { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVISOS_BLUECAD_TOOL_REGISTRY: registry,
  LANG: "C.UTF-8",
  LC_ALL: "C.UTF-8",
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
};
const init = spawnSync(python, ["-c", "from app.core.database import initialize_database; initialize_database()"], {
  cwd: backend,
  env,
  encoding: "utf8",
});
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", log, log] },
);

async function get(path) {
  const response = await fetch(`${base}${path}`);
  const body = await response.text();
  assert(response.ok, `GET ${path} -> ${response.status}: ${body.slice(0, 300)}`);
  return body ? JSON.parse(body) : null;
}

let browser;
let context;
let failure = null;

try {
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "backend exited prematurely; see backend.log");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {
      /* starting */
    }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }

  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  // Clean profile: no localStorage or pre-seeded workspace shortcuts.
  context = await browser.newContext({ viewport: { width: 1600, height: 1100 } });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (message) => {
    if (message.type() === "error") summary.console_errors.push(message.text());
  });
  page.on("pageerror", (error) => summary.page_errors.push(String(error)));
  page.on("request", (request) => {
    const url = request.url();
    if (!url.startsWith(base) && !url.startsWith("data:") && !url.startsWith("blob:")) {
      summary.foreign_requests.push(url);
    }
  });
  page.on("response", (response) => {
    if (response.status() >= 400) {
      summary.error_responses.push(
        `${response.status()} ${response.request().method()} ${response.url().replace(base, "")}`,
      );
    }
  });

  const shot = async (filename, locator) => {
    const file = join(evidence, filename);
    await (locator ?? page).screenshot({ path: file });
    summary.screenshots.push({
      file: filename,
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };
  const view = async (filename, locator) => {
    await locator.scrollIntoViewIfNeeded();
    await shot(filename, locator);
  };
  const step = async (name, solver, work) => {
    const began = Date.now();
    try {
      const detail = (await work()) ?? {};
      summary.steps.push({ step: name, status: "pass", solver, seconds: Math.round((Date.now() - began) / 1000), ...detail });
    } catch (error) {
      summary.steps.push({ step: name, status: "fail", solver, seconds: Math.round((Date.now() - began) / 1000), error: String(error).slice(0, 800) });
      await shot(`FAILED-${name.replace(/\W+/g, "-")}.png`).catch(() => {});
      throw error;
    }
  };

  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  const stages = page.getByRole("navigation", { name: "Sezioni del progetto" });
  const tree = page.getByRole("tree", { name: "Component model tree" });
  const inspector = page.getByRole("region", { name: "Feature inspector" });
  const lineage = inspector.getByRole("status").first();
  const meshSetup = page.getByRole("region", { name: "Mesh setup" });
  const meshRunsRegion = page.getByRole("region", { name: "Mesh runs" });
  const physicsSetup = page.getByRole("region", { name: "Generic CFD physics setup" });
  const physicsRunsRegion = page.getByRole("region", { name: "Generic CFD runs" });
  const lightSection = page.getByRole("region", { name: "Light exposure along CFD particle paths" });

  let ids = {};
  const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;
  const settingControl = (tableTitle, name) => physicsSetup.getByLabel(`${tableTitle}: ${name}`, { exact: true });

  // 1. Workspace from `/`.
  await step("create_workspace_from_root", "none", async () => {
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    await page.getByLabel("Workspace name").fill(PROJECT);
    await page.getByRole("button", { name: "Create workspace", exact: true }).click();
    await primaryNav.waitFor();
    let project;
    for (let i = 0; i < 40 && !project; i++) {
      project = (await get("/workspaces")).find((item) => item.name === PROJECT);
      if (!project) await delay(250);
    }
    assert(project, "the UI-created workspace is not listed");
    const versions = await get(`/workspaces/${project.id}/design-versions`);
    ids = { project: project.id, version: versions.active_version_id };
    return { project_id: project.id, version_id: ids.version };
  });

  // 2. Design -> create component -> Geometry -> Add filled body (cylinder) -> Rebuild geometry (attaches it).
  let seedPoints;
  await step("create_component_and_attach_filled_body", "none", async () => {
    await primaryNav.getByRole("link", { name: "Design", exact: true }).click();
    await stages.waitFor();
    await stages.getByRole("button", { name: "Modello 3D", exact: true }).click();
    await page.getByLabel("Aggiungi un componente").fill(COMPONENT);
    await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Aggiungi", exact: true }).click();
    await tree.getByRole("treeitem", { name: new RegExp(`^${COMPONENT}\\b`) }).click();
    const geometry = tree.getByRole("treeitem", { name: /^Geometria\b/ });
    if (await geometry.count()) await geometry.first().click();
    await inspector.waitFor();

    const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
      (item) => item.name === COMPONENT,
    );
    assert(component, "component not listed");
    ids.component = component.id;

    await inspector.getByRole("button", { name: "Add filled body", exact: true }).click();
    await inspector.getByLabel("Shape", { exact: true }).selectOption("cylinder");
    await inspector.getByLabel("Diameter (mm)", { exact: true }).fill(String(DIAMETER_MM));
    await inspector.getByLabel("Length (mm)", { exact: true }).fill(String(LENGTH_MM));
    await inspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
    await lineage.getByText(/Feature history revision 1 · matches the attached geometry/).waitFor({ timeout: 120_000 });

    let faces = null;
    for (let i = 0; i < 60 && !faces; i++) {
      faces = await get(`${compPath()}/cfd-mesh/faces`).catch(() => null);
      if (!faces) await delay(500);
    }
    assert(faces && faces.solids.length === 1, `expected one attached solid, found ${JSON.stringify(faces)}`);
    const planes = faces.solids[0].faces.filter((f) => /PLANE/i.test(f.type)).sort((a, b) => a.center[0] - b.center[0]);
    assert(planes.length === 2, `expected 2 end planes, found ${planes.length}`);
    const mid = planes[0].center.map((v, idx) => Number(((v + planes[1].center[idx]) / 2).toFixed(6)));
    seedPoints = [
      [Number((mid[0] - 0.01).toFixed(6)), mid[1], mid[2]],
      [mid[0], Number((mid[1] + 0.001).toFixed(6)), mid[2]],
    ];
    return { component_id: component.id, seed_points: seedPoints };
  });

  // 3. Design -> CFD -> Mesh -> real OpenFOAM mesh.
  let meshRunId;
  await step("mesh_the_body", "real", async () => {
    await stages.getByRole("button", { name: "Fluido", exact: true }).click();
    await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
    await meshSetup.getByRole("table", { name: "Face roles" }).waitFor({ timeout: 60_000 });
    const planes = (await get(`${compPath()}/cfd-mesh/faces`)).solids[0].faces
      .filter((f) => /PLANE/i.test(f.type))
      .sort((a, b) => a.center[0] - b.center[0]);
    await meshSetup.getByLabel(`Role of face ${planes[0].id}`, { exact: true }).selectOption({ label: "Inlet" });
    await meshSetup.getByLabel(`Role of face ${planes[1].id}`, { exact: true }).selectOption({ label: "Outlet" });
    await meshSetup.getByLabel("Mesh settings: blocks", { exact: true }).fill(BLOCKS);
    await meshSetup.getByLabel("Run limits: memory_bytes", { exact: true }).fill(String(MEMORY_MB * 1024 * 1024));
    await meshSetup.getByRole("button", { name: "Save mesh setup", exact: true }).click();
    await meshSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 120_000 });

    const known = new Set((await get(`${compPath()}/cfd-mesh-runs`)).map((item) => item.run_id));
    await meshRunsRegion.getByRole("button", { name: "Run mesh", exact: true }).click();
    for (let i = 0; i < 40 && !meshRunId; i++) {
      meshRunId = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => !known.has(item.run_id))?.run_id;
      if (!meshRunId) await delay(250);
    }
    assert(meshRunId, "mesh run was not listed");
    await page.waitForFunction(
      ([id]) =>
        /Finished|Failed/i.test(
          document.querySelector(`table[aria-label='Mesh runs of the saved setup'] tr[title='${id}'] td:nth-child(2)`)?.textContent ?? "",
        ),
      [meshRunId],
      { timeout: RUN_TIMEOUT_MS, polling: 500 },
    );
    const record = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => item.run_id === meshRunId);
    assert(record.state === "finished" && record.mesh?.status === "meshed", `mesh run did not finish meshed: ${JSON.stringify(record)}`);
    return { mesh_run_id: meshRunId, cells: record.mesh.cells };
  });

  // 4. Design -> CFD -> Physics -> laminar simpleFoam run on real OpenFOAM v2412.
  let flowRun;
  await step("run_laminar_flow", "real", async () => {
    await tree.getByRole("treeitem", { name: /^Fisica\b/ }).click();
    await physicsSetup.getByLabel("Checked Spec 478 mesh run", { exact: true }).waitFor({ timeout: 60_000 });
    await settingControl("Turbulence", "simulationType").selectOption("laminar");
    await settingControl("Inlet boundary", "inlet_velocity_m_s").fill(INLET_VELOCITY);
    await settingControl("Numerics", "endTime").fill(END_TIME);
    await settingControl("Numerics", "writeInterval").fill(END_TIME);
    await settingControl("Run limits & resources", "memory_mb").fill(String(MEMORY_MB));
    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });

    const known = new Set((await get(`${compPath()}/generic-cfd-runs`)).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    let flowRunId;
    for (let i = 0; i < 40 && !flowRunId; i++) {
      flowRunId = (await get(`${compPath()}/generic-cfd-runs`)).find((item) => !known.has(item.run_id))?.run_id;
      if (!flowRunId) await delay(250);
    }
    assert(flowRunId, "started generic CFD run was not listed");
    await page.waitForFunction(
      ([id]) =>
        /finished|failed/i.test(
          document.querySelector(`table[aria-label='Generic CFD flow and heat runs'] tr[title='${id}'] td:nth-child(3)`)?.textContent ?? "",
        ),
      [flowRunId],
      { timeout: RUN_TIMEOUT_MS, polling: 500 },
    );
    flowRun = await get(`${compPath()}/generic-cfd-runs/${flowRunId}`);
    assert(
      flowRun.state === "finished" && flowRun.status === "finished" && flowRun.residual_converged === true,
      `flow run not usable: ${JSON.stringify({ state: flowRun.state, converged: flowRun.residual_converged, reasons: flowRun.reasons })}`,
    );
    return { flow_run_id: flowRun.run_id, pressure_drop_pa: flowRun.observables?.pressure_drop_pa };
  });

  // 5. Light History setup: flow run selectable, native track/light/exposure edits, user vs default attribution, Reset, save.
  await step("configure_and_save_light_history_setup", "none", async () => {
    await lightSection.getByRole("heading", { name: "Particle tracks & light history", exact: true }).waitFor();
    const flowSelect = lightSection.getByLabel("Source single-phase flow run", { exact: true });
    await flowSelect.locator("option", { hasText: flowRun.run_id.slice(0, 8) }).waitFor({ state: "attached" });
    await flowSelect.selectOption(flowRun.run_id);

    const seedsText = seedPoints.map((pt) => pt.join(", ")).join("\n");
    await lightSection.getByLabel("seeds", { exact: true }).fill(seedsText);

    const nSubCycleInput = lightSection.getByLabel("nSubCycle", { exact: true });
    const nSubCycleSource = nSubCycleInput.locator("xpath=ancestor::tr[1]/td[6]/span").first();
    assert((await nSubCycleSource.innerText()).trim() === "default", "nSubCycle should start as default");
    await nSubCycleInput.fill("10");
    assert((await nSubCycleSource.innerText()).trim() === "user", "nSubCycle source should become user");

    // Verify Reset returns a field from user back to default.
    const lifeTimeInput = lightSection.getByLabel("lifeTime", { exact: true });
    const lifeTimeRow = lifeTimeInput.locator("xpath=ancestor::tr[1]");
    const lifeTimeSource = lifeTimeRow.locator("td").nth(5).locator("span").first();
    await lifeTimeInput.fill("50000");
    assert((await lifeTimeSource.innerText()).trim() === "user", "lifeTime source should become user");
    await lifeTimeRow.getByRole("button", { name: "Reset", exact: true }).click();
    assert((await lifeTimeSource.innerText()).trim() === "default", "Reset should restore lifeTime source to default");
    assert((await lifeTimeInput.inputValue()) === "", "Reset should clear lifeTime input");

    await lightSection.getByRole("checkbox", { name: /\(inlet\)/ }).check();
    await lightSection.getByLabel("Beam 1 direction", { exact: true }).fill("1, 0, 0");
    await lightSection.getByLabel("Beam 1 flux (W/m2)", { exact: true }).fill("200");
    await lightSection.getByLabel("absorption_coefficient_1_m", { exact: true }).fill("20");
    await lightSection.getByLabel("dark_threshold_w_m2", { exact: true }).fill("50");

    // Set memory_bytes within host ceiling via the visible Resource limits disclosure.
    await lightSection.locator("summary", { hasText: "Resource limits" }).click();
    await lightSection.getByLabel("Light limit memory_bytes", { exact: true }).fill(String(MEMORY_MB * 1024 * 1024));

    await lightSection.getByRole("button", { name: "Save light history setup", exact: true }).click();
    const runBtn = lightSection.getByRole("button", { name: "Run light history", exact: true });
    await page.waitForFunction(() => {
      const btn = Array.from(document.querySelectorAll("section[aria-label='Light exposure along CFD particle paths'] button")).find(
        (b) => b.textContent?.trim() === "Run light history",
      );
      return Boolean(btn && !btn.disabled);
    });
    assert(await runBtn.isEnabled(), "Run light history button should be enabled after saving");
    await view("01-light-setup-saved.png", lightSection);
    return { flow_run_id: flowRun.run_id, nSubCycle: 10, dark_threshold_w_m2: 50 };
  });

  // 6. Start Light History run, wait for finished, verify distribution / dose / dark-spell summary and logs.
  let firstLightRun;
  await step("run_light_history_and_verify_results", "real", async () => {
    const known = new Set((await get(`${compPath()}/light-history-runs`)).map((item) => item.run_id));
    await lightSection.getByRole("button", { name: "Run light history", exact: true }).click();
    let lightRunId;
    for (let i = 0; i < 40 && !lightRunId; i++) {
      lightRunId = (await get(`${compPath()}/light-history-runs`)).find((item) => !known.has(item.run_id))?.run_id;
      if (!lightRunId) await delay(250);
    }
    assert(lightRunId, "started light history run was not listed");
    await page.waitForFunction(
      ([id]) =>
        /Finished|Failed/i.test(
          document.querySelector(`table[aria-label='Light history runs table'] tr[title='${id}'] td:nth-child(2)`)?.textContent ?? "",
        ),
      [lightRunId],
      { timeout: RUN_TIMEOUT_MS, polling: 500 },
    );
    firstLightRun = await get(`${compPath()}/light-history-runs/${lightRunId}`);
    assert(firstLightRun.state === "finished", `light history run did not finish: ${JSON.stringify(firstLightRun)}`);

    const resultsBox = lightSection.locator("details[aria-label='Light history run results']");
    await resultsBox.waitFor();
    await resultsBox.getByRole("table", { name: "Exposure distribution" }).waitFor();
    await resultsBox.getByRole("table", { name: "Particle tracks" }).waitFor();
    const distRows = await resultsBox.getByRole("table", { name: "Exposure distribution" }).locator("tbody tr td:first-child").allInnerTexts();
    assert(
      distRows.some((m) => /dose/i.test(m)) && distRows.some((m) => /dark/i.test(m)),
      `exposure distribution missing dose/dark metrics: ${JSON.stringify(distRows)}`,
    );
    const trackRows = await resultsBox.getByRole("table", { name: "Particle tracks" }).locator("tbody tr").count();
    assert(trackRows >= 1, "expected at least one particle track row");
    const logText = (await lightSection.locator("details[aria-label='Light history run log'] pre").innerText()).trim();
    assert(logText.length > 0 && logText !== "No log lines.", "light history run log is empty");

    await view("02-light-run-finished.png", resultsBox);
    return { light_run_id: lightRunId, metrics: distRows, track_rows: trackRows };
  });

  // 7. Threshold-only rerun: change dark threshold, rerun without re-running OpenFOAM, verify dark spells update.
  await step("threshold_only_rerun", "none", async () => {
    const flowCountBefore = (await get(`${compPath()}/generic-cfd-runs`)).length;
    const known = new Set((await get(`${compPath()}/light-history-runs`)).map((item) => item.run_id));
    const resultsBox = lightSection.locator("details[aria-label='Light history run results']");
    await resultsBox.getByLabel("New dark threshold (W/m2)", { exact: true }).fill("120");
    await resultsBox.getByRole("button", { name: "Rerun threshold only", exact: true }).click();

    let rerunId;
    for (let i = 0; i < 40 && !rerunId; i++) {
      rerunId = (await get(`${compPath()}/light-history-runs`)).find((item) => !known.has(item.run_id))?.run_id;
      if (!rerunId) await delay(250);
    }
    assert(rerunId, "threshold-only rerun was not listed");
    const rerunRecord = await get(`${compPath()}/light-history-runs/${rerunId}`);
    assert(rerunRecord.state === "finished", `threshold rerun did not finish: ${JSON.stringify(rerunRecord)}`);
    assert(rerunRecord.threshold_rerun_of === firstLightRun.run_id, "threshold_rerun_of mismatch");
    assert(rerunRecord.tracks_digest === firstLightRun.tracks_digest, "tracks_digest changed on threshold-only rerun");
    assert(rerunRecord.light_digest === firstLightRun.light_digest, "light_digest changed on threshold-only rerun");
    assert(rerunRecord.exposure_digest !== firstLightRun.exposure_digest, "exposure_digest did not update");
    assert((await get(`${compPath()}/generic-cfd-runs`)).length === flowCountBefore, "OpenFOAM flow run was re-triggered");

    await lightSection
      .locator(`table[aria-label='Light history runs table'] tr[title='${rerunId}']`)
      .getByText(`threshold rerun of ${firstLightRun.run_id.slice(0, 8)}`)
      .waitFor();
    await resultsBox.getByText(`threshold rerun of ${firstLightRun.run_id.slice(0, 8)}`).waitFor();
    await view("03-light-threshold-rerun.png", resultsBox);
    return {
      rerun_id: rerunId,
      original_longest_dark: firstLightRun.distribution?.metrics?.longest_dark_s?.mean ?? null,
      rerun_longest_dark: rerunRecord.distribution?.metrics?.longest_dark_s?.mean ?? null,
    };
  });

  const unexpectedErrors = summary.error_responses.filter(
    (line) => !/^409 GET \/workspaces\/[^/]+\/design-versions\/[^/]+\/components\/[^/]+\/fluid-domain$/.test(line),
  );
  assert(
    summary.page_errors.length === 0 &&
      summary.foreign_requests.length === 0 &&
      unexpectedErrors.length === 0,
    `browser/network errors detected: ${JSON.stringify({
      console_errors: summary.console_errors,
      page_errors: summary.page_errors,
      foreign_requests: summary.foreign_requests,
      unexpected_errors: unexpectedErrors,
    })}`,
  );
} catch (error) {
  failure = error;
  summary.failure = String(error?.stack ?? error);
} finally {
  await context?.close().catch(() => {});
  await browser?.close().catch(() => {});
  server.kill("SIGTERM");
  for (let i = 0; i < 40 && server.exitCode === null; i++) await delay(250);
  await rm(dataRoot, { recursive: true, force: true });
  summary.finished_at = new Date().toISOString();
  summary.passed = !failure && summary.steps.length > 0 && summary.steps.every((item) => item.status === "pass");
  await writeFile(join(evidence, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
  console.log(
    JSON.stringify(
      {
        evidence,
        passed: summary.passed,
        steps: summary.steps.map((item) => `${item.status} ${item.step} ${item.seconds}s`),
      },
      null,
      2,
    ),
  );
}

if (failure) {
  console.error(failure);
  process.exit(1);
}
