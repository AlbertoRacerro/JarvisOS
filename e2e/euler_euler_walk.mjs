#!/usr/bin/env node
// Spec 502: genuine clean-profile Chromium walk of Design -> CFD -> Physics
// from `/` using visible controls only (no direct API seeding or storage shortcuts).
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/euler_euler_walk.mjs <evidence-dir>
//   # or set JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
//
// Env: JARVISOS_PROOF_PORT (8491), JARVISOS_PROOF_REGISTRY, JARVISOS_PROOF_CFD_ENV,
//      JARVISOS_PROOF_PYTHON (backend/.venv/bin/python), PLAYWRIGHT_MODULE.
import { createHash } from "node:crypto";
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log(
    "JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/euler_euler_walk.mjs <evidence-dir>  (needs built frontend, OpenFOAM v2412 tools, Playwright)",
  );
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8502);
const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};
assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");
assert(process.argv[2], "usage: euler_euler_walk.mjs <evidence-dir>");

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

const ENCLOSURE = { outer_d_mm: "200", wall_t_mm: "60", length_mm: "200" };
const BODY = { outer_d_mm: "20", wall_t_mm: "2", length_mm: "100" };
const BODY_PLACEMENT = ["50", "0", "70", "0"];
const CHANGED_LENGTH = "250";
const PROJECT = "Spec 502 Euler-Euler Proof";
const RUN_TIMEOUT_MS = 10 * 60_000;
const base = `http://127.0.0.1:${port}`;
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();

const summary = {
  spec: "502",
  slice: "Euler-Euler Physics UI clean-profile browser walk",
  head,
  worktree_dirty: Boolean(dirty),
  browser: null,
  started_at: new Date().toISOString(),
  data_root: "fresh temporary JARVISOS_DATA_ROOT",
  toolchain_registry: "operator_registry.yaml (OpenFOAM v2412 mesh + setFields + twoPhaseEulerFoam)",
  steps: [],
  screenshots: [],
  console_errors: [],
  page_errors: [],
  foreign_requests: [],
  write_requests: [],
  error_responses: [],
};

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use; refusing to use a foreign backend`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-502-data-"));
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
    if (!["GET", "HEAD", "OPTIONS"].includes(request.method())) {
      summary.write_requests.push(`${request.method()} ${url.replace(base, "").split("?")[0]}`);
    }
  });
  page.on("response", (response) => {
    if (response.status() >= 400) {
      summary.error_responses.push(
        `${response.status()} ${response.request().method()} ${response.url().replace(base, "")}`,
      );
    }
  });

  const shot = async (name, locator) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await (locator ?? page).screenshot({ path: file });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };
  const view = async (name, locator) => {
    await locator.scrollIntoViewIfNeeded();
    await shot(name, page);
  };
  const step = async (name, work) => {
    const began = Date.now();
    try {
      const detail = (await work()) ?? {};
      summary.steps.push({ step: name, status: "pass", seconds: Math.round((Date.now() - began) / 1000), ...detail });
    } catch (error) {
      summary.steps.push({
        step: name,
        status: "fail",
        seconds: Math.round((Date.now() - began) / 1000),
        error: String(error).slice(0, 800),
      });
      await shot(`FAILED-${name.replace(/\W+/g, "-")}`).catch(() => {});
      throw error;
    }
  };

  const stages = page.getByRole("navigation", { name: "Design stages" });
  const tree = page.getByRole("tree", { name: "Component model tree" });
  const featureInspector = page.getByRole("region", { name: "Feature inspector" });
  const lineage = featureInspector.getByRole("status").first();
  const meshSetup = page.getByRole("region", { name: "Mesh setup" });
  const meshRunsRegion = page.getByRole("region", { name: "Mesh runs" });
  const meshRunsTable = page.getByRole("table", { name: "Mesh runs of the saved setup" });
  const faceTable = meshSetup.getByRole("table", { name: "Face roles" });

  const physicsSetup = page.getByRole("region", { name: "Generic CFD physics setup" });
  const physicsRunsRegion = page.getByRole("region", { name: "Generic CFD runs" });
  const physicsRunsTable = page.getByRole("table", { name: "Generic CFD flow and heat runs" });

  let ids = {};
  const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;

  const openDesign = async () => {
    await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
    await stages.waitFor();
  };
  const openComponent = async () => {
    await tree.getByRole("treeitem", { name: /^Annular duct\b/ }).click();
  };
  const openGeometry = async () => {
    await stages.getByRole("button", { name: "CAD", exact: true }).click();
    const geometry = tree.getByRole("treeitem", { name: /^Geometry\b/ });
    if (await geometry.count()) await geometry.first().click();
    await featureInspector.waitFor();
  };
  const openMesh = async () => {
    await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
    await faceTable.waitFor({ timeout: 60_000 });
  };
  const openPhysics = async () => {
    await tree.getByRole("treeitem", { name: /^Physics\b/ }).click();
    await physicsSetup.getByLabel("Checked Spec 478 mesh run", { exact: true }).waitFor({ timeout: 60_000 });
  };

  const settingControl = (tableTitle, name) => physicsSetup.getByLabel(`${tableTitle}: ${name}`, { exact: true });
  const settingSource = async (tableTitle, name) =>
    (await settingControl(tableTitle, name).locator("xpath=ancestor::tr[1]/td[6]/span").first().innerText()).trim();
  const physicsRunRow = (runId) => physicsRunsTable.locator(`tr[title='${runId}']`);
  const genericRuns = () => get(`${compPath()}/generic-cfd-runs`);

  const waitNewGenericRun = async (known) => {
    for (let i = 0; i < 40; i++) {
      const run = (await genericRuns()).find((item) => !known.has(item.run_id));
      if (run) return run;
      await delay(250);
    }
    throw new Error("started generic CFD run was not listed by the API");
  };

  const waitPhysicsState = async (runId, pattern, timeout) => {
    await page.waitForFunction(
      ([id, source, flags]) => {
        const cell = document.querySelector(
          `table[aria-label='Generic CFD flow and heat runs'] tr[title='${id}'] td:nth-child(3)`,
        );
        return Boolean(cell && new RegExp(source, flags).test(cell.textContent ?? ""));
      },
      [runId, pattern.source, pattern.flags],
      { timeout, polling: 500 },
    );
    return (await physicsRunRow(runId).locator("td").nth(2).innerText()).trim();
  };

  // 1. Create workspace from `/` and navigate to Design through visible controls.
  await step("create_workspace_and_open_design_from_root", async () => {
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    await page.getByLabel("Workspace name").fill(PROJECT);
    await page.getByRole("button", { name: "Create workspace", exact: true }).click();
    await page.getByRole("navigation", { name: "Primary navigation" }).waitFor();
    await openDesign();
    const projects = await get("/workspaces");
    const project = projects.find((item) => item.name === PROJECT);
    assert(project && projects.length === 1, "expected exactly the UI-created workspace");
    const versions = await get(`/workspaces/${project.id}/design-versions`);
    ids = { project: project.id, version: versions.active_version_id };
    await shot("01-design-from-root");
    return { project_id: project.id, version_id: ids.version };
  });

  // 2. Build a two-solid enclosure + enclosed body in CAD Geometry.
  await step("build_two_solid_cad_geometry", async () => {
    await stages.getByRole("button", { name: "CAD", exact: true }).click();
    await page.getByLabel("Add a component").fill("Annular duct");
    await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Add", exact: true }).click();
    await openComponent();
    await openGeometry();
    await lineage.getByText("No geometry yet").waitFor();
    await featureInspector.getByRole("button", { name: "Add tube", exact: true }).click();
    for (const [k, v] of Object.entries(ENCLOSURE)) await featureInspector.locator(`#feature-tube_run_1-${k}`).fill(v);
    await featureInspector.getByRole("button", { name: "Add tube", exact: true }).click();
    for (const [k, v] of Object.entries(BODY)) await featureInspector.locator(`#feature-tube_run_2-${k}`).fill(v);
    await featureInspector.getByLabel("Placement tube_run_2").selectOption("free");
    for (const [i, value] of BODY_PLACEMENT.entries()) {
      await featureInspector.locator(`#placement-tube_run_2-${i}`).fill(value);
    }
    await featureInspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
    await lineage.getByText(/Feature history revision 1 /).waitFor({ timeout: 120_000 });
    await page.getByRole("region", { name: "Component viewport" }).locator("canvas").waitFor({ timeout: 120_000 });
    const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
      (item) => item.name === "Annular duct",
    );
    ids.component = component.id;
    await shot("02-cad-two-solids");
    return { component_id: component.id };
  });

  // 3. Map faces and generate a checked Spec 478 mesh in Design -> CFD -> Mesh.
  let meshRunId;
  await step("mesh_two_solid_geometry", async () => {
    await openMesh();
    const faces = await get(`${compPath()}/cfd-mesh/faces`);
    const planes = faces.solids
      .flatMap((solid) => solid.faces.map((f) => ({ ...f, part: solid.part_id })))
      .filter((face) => face.part === "tube_run_1" && /PLANE/i.test(face.type))
      .sort((a, b) => a.center[0] - b.center[0]);
    assert(planes.length === 2, `expected 2 enclosure end faces, found ${planes.length}`);
    await meshSetup.getByLabel(`Role of face ${planes[0].id}`, { exact: true }).selectOption({ label: "Inlet" });
    await meshSetup.getByLabel(`Role of face ${planes[1].id}`, { exact: true }).selectOption({ label: "Outlet" });
    await meshSetup.getByLabel("Mesh settings: blocks", { exact: true }).fill("16 16 16");
    await meshSetup.getByRole("button", { name: "Save mesh setup", exact: true }).click();
    await meshSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 120_000 });

    const known = new Set((await get(`${compPath()}/cfd-mesh-runs`)).map((item) => item.run_id));
    await meshRunsRegion.getByRole("button", { name: "Run mesh", exact: true }).click();
    for (let i = 0; i < 40; i++) {
      const created = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => !known.has(item.run_id));
      if (created) {
        meshRunId = created.run_id;
        break;
      }
      await delay(250);
    }
    assert(meshRunId, "mesh run was not listed");
    await page.waitForFunction(
      ([id]) => {
        const cell = document.querySelector(
          `table[aria-label='Mesh runs of the saved setup'] tr[title='${id}'] td:nth-child(2)`,
        );
        return Boolean(cell && /Finished|Failed/i.test(cell.textContent ?? ""));
      },
      [meshRunId],
      { timeout: RUN_TIMEOUT_MS, polling: 500 },
    );
    const meshRecord = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => item.run_id === meshRunId);
    assert(
      meshRecord.state === "finished" && meshRecord.mesh?.status === "meshed",
      `mesh run did not finish meshed: ${JSON.stringify(meshRecord)}`,
    );
    await view("03-checked-mesh-finished", meshRunsTable);
    return { mesh_run_id: meshRunId, cells: meshRecord.mesh.cells };
  });

  // 4. Reach Physics through visible controls, select Euler-Euler, edit native settings and save.
  await step("select_euler_euler_and_save_native_settings", async () => {
    await openPhysics();
    const schema = await get(`${compPath()}/generic-cfd-schema`);
    assert(schema.settings.solver_mode.choices.includes("twoPhaseEulerFoam"), "Euler-Euler solver is absent");
    await settingControl("Solver", "solver_mode").selectOption("twoPhaseEulerFoam");
    await settingControl("Gas & liquid phases", "gravity_m_s2").fill("-9.81 0 0");
    await settingControl("Gas & liquid phases", "bubble_diameter_m").fill("0.006");
    await settingControl("Interphase closures", "drag_model").selectOption("TomiyamaCorrelated");
    await settingControl("Transient numerics & averaging", "end_time_s").fill("0.01");
    await settingControl("Transient numerics & averaging", "averaging_start_s").fill("0.005");
    await settingControl("Transient numerics & averaging", "write_interval_s").fill("0.001");
    await settingControl("Transient numerics & averaging", "delta_t_s").fill("0.0005");
    await settingControl("Transient numerics & averaging", "max_delta_t_s").fill("0.0005");
    await settingControl("Run limits & resources", "log_mb").fill("16");
    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });
    const saved = await get(`${compPath()}/generic-cfd-setup`);
    assert(saved.settings.values.solver_mode === "twoPhaseEulerFoam", "Euler setup was not saved");
    assert(saved.settings.sources.bubble_diameter_m === "user", "bubble diameter lost its user source");
    assert(JSON.stringify(saved.settings.values.gravity_m_s2) === JSON.stringify([-9.81, 0, 0]),
      "vertical-column gravity was not saved");
    assert(saved.settings.sources.gravity_m_s2 === "user", "gravity lost its user source");
    assert(saved.settings.values.log_mb === 16 && saved.settings.sources.log_mb === "user",
      "solver log limit was not saved from the run limits table");
    assert(saved.settings.values.drag_model === "TomiyamaCorrelated", "drag choice was not saved");
    assert(saved.settings.values.lift_model === "Tomiyama" && saved.settings.values.turbulent_dispersion_model === "Burns",
      "lift and dispersion defaults are not Tomiyama and Burns");
    assert(saved.settings.values.two_phase_turbulence === "kEpsilonSato", "turbulence default is not kEpsilonSato");
    await physicsSetup.getByLabel("Bubble regime").getByText(saved.bubble_regime.summary, { exact: false }).waitFor();
    for (const name of ["drag_model", "lift_model", "turbulent_dispersion_model", "two_phase_turbulence"]) {
      await physicsSetup.getByLabel(`Range check: ${name}`)
        .getByText(saved.bubble_regime.closures[name].reason, { exact: false }).waitFor();
    }
    await view("04-euler-settings-saved", physicsSetup);
    await view("04b-closure-advice", physicsSetup.getByRole("table", { name: "Interphase closures settings" }));
    return { setup_digest: saved.setup_digest, mesh_run_id: saved.mesh_run_id };
  });

  // 5. Run the checked case and inspect telemetry, observables and physical coverage.
  await step("run_euler_euler_and_inspect_evidence", async () => {
    const known = new Set((await genericRuns()).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    const started = await waitNewGenericRun(known);
    await waitPhysicsState(started.run_id, /Finished|Failed/i, RUN_TIMEOUT_MS);
    const run = await get(`${compPath()}/generic-cfd-runs/${started.run_id}`);
    assert(run.status === "finished", `Euler-Euler run failed: ${JSON.stringify(run.reasons ?? run.message)}`);
    assert(run.tool_runs.some((item) => item.tool === "openfoam_setfields"), "setFields was not executed");
    assert(run.tool_runs.some((item) => item.tool === "openfoam_twophaseeulerfoam"), "solver was not executed");
    assert(run.tool_runs.some((item) => item.tool === "openfoam_postprocess"), "postProcess was not executed");
    assert(run.tool_runs.every((item) => item.returncode === 0), "a tool exited unsuccessfully");
    assert(run.settings.values.drag_model === "TomiyamaCorrelated", "the run did not use the chosen drag");
    assert(Array.isArray(run.observable_errors) && run.observable_errors.length === 0,
      `observable errors: ${JSON.stringify(run.observable_errors)}`);
    assert(!(run.reasons?.length), `solver errors: ${JSON.stringify(run.reasons)}`);
    for (const key of ["dispersion_gas_holdup", "mean_upward_liquid_velocity_m_s", "mean_gas_holdup",
      "pressure_drop_pa", "gas_mass_flow_in_kg_s", "gas_mass_flow_out_kg_s"]) {
      assert(Number.isFinite(run.observables?.[key]), `${key} was not measured as a finite value`);
    }
    assert(Number.isFinite(run.observables?.mean_gas_holdup), "mean gas holdup was not measured");
    assert(Number.isFinite(run.observables?.max_courant_number), "maximum Courant number was not measured");
    assert(run.coverage?.entries?.some((entry) => entry.id === "unmodelled.population_balance_polydispersity"),
      "population-balance gap is absent from coverage");
    const evBox = physicsRunsRegion.locator("details[aria-label='Generic CFD run evidence']").first();
    const obsTable = evBox.getByRole("table", { name: "Flow and heat observables" });
    await obsTable.getByText("Gas holdup in the aerated liquid (time-mean)").waitFor();
    await obsTable.getByText("Mean gas fraction, whole domain with headspace (averaging window)").waitFor();
    await obsTable.getByText("Mean upward liquid velocity in the aerated liquid (time-mean)").waitFor();
    await obsTable.getByText("Maximum Courant number").waitFor();
    await evBox.getByText(/population balance polydispersity/).waitFor();
    await view("05-euler-evidence-and-coverage", evBox);
    return { run_id: started.run_id, observables: run.observables, observable_errors: run.observable_errors };
  });

  assert(
    summary.page_errors.length === 0 && summary.foreign_requests.length === 0,
    `page errors or external requests: ${JSON.stringify({ page: summary.page_errors, foreign: summary.foreign_requests })}`,
  );
  const allowedHttp = (line) =>
    /^422 PUT .*\/generic-cfd-setup$/.test(line) || /^409 GET .*\/fluid-domain$/.test(line);
  assert(
    summary.error_responses.every(allowedHttp),
    `unexpected HTTP errors: ${JSON.stringify(summary.error_responses)}`,
  );
  assert(
    summary.console_errors.length === summary.error_responses.length &&
      summary.console_errors.every((text) => text.startsWith("Failed to load resource")),
    `unexpected console errors: ${JSON.stringify(summary.console_errors)}`,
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
