#!/usr/bin/env node
// Spec 491 slice 3: genuine clean-profile Chromium walk of Design -> CFD -> Physics
// from `/` using visible controls only (no direct API seeding or storage shortcuts).
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/generic_cfd_flow_heat_walk.mjs <evidence-dir>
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
    "JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/generic_cfd_flow_heat_walk.mjs <evidence-dir>  (needs built frontend, OpenFOAM v2412 tools, Playwright)",
  );
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8491);
const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};
assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");
assert(process.argv[2], "usage: generic_cfd_flow_heat_walk.mjs <evidence-dir>");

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
const PROJECT = "Spec 491 Flow Heat Proof";
const RUN_TIMEOUT_MS = 10 * 60_000;
const base = `http://127.0.0.1:${port}`;
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();

const summary = {
  spec: "491",
  slice: "3 (Design CFD Physics UI + clean-profile browser walk)",
  head,
  worktree_dirty: Boolean(dirty),
  browser: null,
  started_at: new Date().toISOString(),
  data_root: "fresh temporary JARVISOS_DATA_ROOT",
  toolchain_registry: "operator_registry.yaml (OpenFOAM v2412 mesh + simpleFoam + buoyantBoussinesqSimpleFoam)",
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

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-491-data-"));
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
    await meshSetup.getByLabel("Mesh settings: blocks", { exact: true }).fill("24 24 24");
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

  // 4. Open Design -> CFD -> Physics and verify schema, checked mesh selector, deferred settings, and blocked Run.
  await step("open_physics_and_inspect_schema", async () => {
    await openPhysics();
    const schema = await get(`${compPath()}/generic-cfd-schema`);
    const meshSelect = physicsSetup.getByLabel("Checked Spec 478 mesh run", { exact: true });
    assert((await meshSelect.inputValue()) === meshRunId, "checked mesh run was not selected by default");

    // Verify every supported setting from schema is rendered with its default source.
    for (const [name, field] of Object.entries(schema.settings)) {
      if (["phases", "interphase", "two_phase_bc", "transient_numerics"].includes(field.section)) continue;
      const sectionMap = {
        solver: "Solver",
        turbulence: "Turbulence",
        fluid: "Fluid & Boussinesq properties",
        inlet: "Inlet boundary",
        outlet: "Outlet boundary",
        enclosure_wall: "Enclosure wall boundary",
        solid_wall: "Solid wall boundary",
        numerics: "Numerics",
        limits: "Run limits & resources",
      };
      const tableTitle = sectionMap[field.section];
      assert(tableTitle, `unexpected section ${field.section}`);
      await settingControl(tableTitle, name).waitFor();
      assert((await settingSource(tableTitle, name)) === "default", `${name} initial source is not default`);
    }

    const deferredFold = physicsSetup.locator("details[aria-label='Deferred OpenFOAM settings']");
    await deferredFold.locator("summary").click();
    await deferredFold.getByText("pimpleFoam", { exact: true }).waitFor();

    const runBtn = physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true });
    assert(await runBtn.isDisabled(), "Run simulation should be disabled before saving setup");
    await physicsRunsRegion.getByRole("status").filter({ hasText: "Save a generic CFD setup first." }).waitFor();
    await view("04-physics-schema-and-mesh", physicsSetup);
    return { settings_count: Object.keys(schema.settings).length, mesh_run_id: meshRunId };
  });

  // 5. Server refusal on out-of-domain value names the refused field and bumps no revision.
  await step("server_refusal_out_of_domain_setting", async () => {
    await settingControl("Turbulence", "inlet_turbulence_intensity").fill("0.9");
    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    const alert = physicsSetup.getByRole("alert");
    await alert.getByText(/inlet_turbulence_intensity/).waitFor();
    const alertText = (await alert.innerText()).trim();
    assert((await get(`${compPath()}/generic-cfd-setup`)) === null, "refused save should not persist setup");
    await view("05-physics-server-refusal", alert);
    await settingControl("Turbulence", "inlet_turbulence_intensity").fill("");
    assert((await settingSource("Turbulence", "inlet_turbulence_intensity")) === "default", "cleared field not default");
    return { alert: alertText };
  });

  // 6. Configure turbulent Boussinesq heat transfer, save, reload, and verify persistence & sources.
  await step("save_turbulent_heat_setup_and_reload", async () => {
    await settingControl("Solver", "solver_mode").selectOption("buoyantBoussinesqSimpleFoam");
    await settingControl("Turbulence", "simulationType").selectOption("RAS");
    await settingControl("Turbulence", "RASModel").selectOption("kOmegaSST");
    await settingControl("Inlet boundary", "inlet_velocity_m_s").fill("0.2");
    await settingControl("Solid wall boundary", "solid_wall_thermal_mode").selectOption("fixed_heat_flux");
    await settingControl("Solid wall boundary", "solid_wall_heat_flux_w_m2").fill("5000");
    await settingControl("Numerics", "endTime").fill("50");
    await settingControl("Numerics", "writeInterval").fill("50");

    assert((await settingSource("Solver", "solver_mode")) === "user", "solver_mode source should be user");
    assert(
      (await settingSource("Solid wall boundary", "solid_wall_heat_flux_w_m2")) === "user",
      "heat flux source should be user",
    );
    assert((await settingSource("Fluid & Boussinesq properties", "Pr")) === "default", "untouched Pr should remain default");

    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });
    assert(!(await physicsSetup.getByRole("alert").count()), "alert lingered after successful save");

    // Reload and verify UI + sources restore from SQLite.
    await page.reload({ waitUntil: "networkidle" });
    if (!(await tree.getByRole("treeitem", { name: /^Physics\b/ }).isVisible().catch(() => false))) {
      await openDesign();
      await openComponent();
    }
    await openPhysics();
    assert(
      (await settingControl("Solver", "solver_mode").inputValue()) === "buoyantBoussinesqSimpleFoam",
      "solver_mode lost on reload",
    );
    assert(
      (await settingControl("Solid wall boundary", "solid_wall_heat_flux_w_m2").inputValue()) === "5000",
      "heat flux lost on reload",
    );
    assert(
      (await settingSource("Solid wall boundary", "solid_wall_heat_flux_w_m2")) === "user",
      "heat flux source lost on reload",
    );
    assert((await settingSource("Fluid & Boussinesq properties", "Pr")) === "default", "Pr source changed on reload");
    await view("06-physics-saved-reloaded", physicsSetup);
    return { solver_mode: "buoyantBoussinesqSimpleFoam", solid_wall_thermal_mode: "fixed_heat_flux", endTime: 50 };
  });

  // 7. Run simulation, verify live residuals/logs, observables, and Spec 470 physical coverage.
  let firstRunId;
  await step("run_thermal_simulation_verify_residuals_observables_coverage", async () => {
    const known = new Set((await genericRuns()).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    const started = await waitNewGenericRun(known);
    firstRunId = started.run_id;
    await physicsRunRow(firstRunId).waitFor();

    // Live console should show residuals/logs while or right after running.
    const stateText = await waitPhysicsState(firstRunId, /Finished|Failed/i, RUN_TIMEOUT_MS);
    const runRecord = await get(`${compPath()}/generic-cfd-runs/${firstRunId}`);
    assert(
      runRecord.state === "finished" && runRecord.status === "finished",
      `generic CFD run did not finish: ${JSON.stringify({ state: runRecord.state, reasons: runRecord.reasons, message: runRecord.message })}`,
    );

    // Ensure logs and evidence match the finished run record.
    const consoleRegion = physicsRunsRegion.getByRole("region", { name: "Generic CFD run console" });
    await consoleRegion.waitFor();
    const logPre = consoleRegion.locator("details[aria-label='Generic CFD run log'] pre");
    const logText = (await logPre.innerText()).trim();
    assert(logText.length > 0 && /buoyantBoussinesqSimpleFoam|Time =/.test(logText), "run log is empty or missing solver output");

    const evBox = physicsRunsRegion.locator("details[aria-label='Generic CFD run evidence']");
    await evBox.locator("summary").first().getByText(`Evidence of run ${firstRunId.slice(0, 8)}`).waitFor();
    const obsTable = evBox.getByRole("table", { name: "Flow and heat observables" });
    await obsTable.waitFor();
    const obsRows = await obsTable.locator("tbody tr").evaluateAll((rows) =>
      Object.fromEntries(rows.map((r) => [r.children[0]?.textContent?.trim() ?? "", r.children[1]?.textContent?.trim() ?? ""])),
    );
    assert(
      obsRows["Inlet temperature"] && obsRows["Outlet temperature"] && obsRows["Solid wall heat rate"],
      `missing thermal observables in UI: ${JSON.stringify(obsRows)}`,
    );
    assert(obsRows["Mass flow in"] && obsRows["Relative mass imbalance"], `missing mass flow observables: ${JSON.stringify(obsRows)}`);

    const covBox = evBox.locator("details[aria-label='Physical coverage']");
    await covBox.getByText(/Physical coverage/).waitFor();
    await covBox.getByText(/conjugate solid-region heat transfer/).waitFor();
    await view("07-thermal-run-evidence-and-coverage", evBox);
    return {
      run_id: firstRunId,
      ui_state: stateText,
      observables: runRecord.observables,
      residual_converged: runRecord.residual_converged,
    };
  });

  // 8. Edit & Rerun: change thermal BC to fixed_temperature, save, verify old run marked Stale, and finish rerun.
  let secondRunId;
  await step("edit_and_rerun_fixed_temperature", async () => {
    await physicsRunRow(firstRunId).getByRole("button", { name: "Edit & Rerun", exact: true }).click();
    await physicsSetup.getByText(new RegExp(`Loaded settings from run ${firstRunId.slice(0, 8)}`)).waitFor();
    await settingControl("Solid wall boundary", "solid_wall_thermal_mode").selectOption("fixed_temperature");
    await settingControl("Solid wall boundary", "solid_wall_temperature_k").fill("313.15");
    await settingControl("Numerics", "endTime").fill("40");
    await settingControl("Numerics", "writeInterval").fill("40");

    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });
    await page.waitForFunction(
      ([id]) => {
        const cell = document.querySelector(
          `table[aria-label='Generic CFD flow and heat runs'] tr[title='${id}'] td:nth-child(4)`,
        );
        return Boolean(cell && /Stale:/.test(cell.textContent ?? ""));
      },
      [firstRunId],
      { timeout: 30_000 },
    );

    const known = new Set((await genericRuns()).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    const started = await waitNewGenericRun(known);
    secondRunId = started.run_id;
    const stateText = await waitPhysicsState(secondRunId, /Finished|Failed/i, RUN_TIMEOUT_MS);
    const runRecord = await get(`${compPath()}/generic-cfd-runs/${secondRunId}`);
    assert(runRecord.state === "finished" && runRecord.status === "finished", `rerun failed: ${JSON.stringify(runRecord)}`);
    await view("08-rerun-fixed-temperature-finished", physicsRunsTable);
    return { run_id: secondRunId, ui_state: stateText, observables: runRecord.observables };
  });

  // 9. Change CAD geometry and verify Physics setup + runs are marked Stale and Run simulation is blocked.
  await step("geometry_change_marks_physics_setup_and_runs_stale", async () => {
    await openGeometry();
    await lineage.getByText(/Feature history revision 1 /).waitFor();
    await featureInspector.locator("#feature-tube_run_1-length_mm").fill(CHANGED_LENGTH);
    await featureInspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
    await lineage.getByText(/Feature history revision 2 /).waitFor({ timeout: 120_000 });

    await openPhysics();
    const staleAlert = physicsSetup.getByRole("alert");
    await staleAlert.getByText(/Saved setup is stale:/).waitFor();
    const runBtn = physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true });
    assert(await runBtn.isDisabled(), "Run simulation should be blocked while setup is stale");
    const runsNow = await genericRuns();
    assert(
      runsNow.every((r) => r.stale && r.stale_reasons.includes("geometry_changed")),
      `expected all runs stale with geometry_changed: ${JSON.stringify(runsNow.map((r) => r.stale_reasons))}`,
    );
    await view("09-physics-stale-after-geometry-change", staleAlert);
    return { stale_alert: (await staleAlert.innerText()).trim(), runs_count: runsNow.length };
  });

  assert(
    summary.page_errors.length === 0 && summary.foreign_requests.length === 0,
    `page errors or external requests: ${JSON.stringify({ page: summary.page_errors, foreign: summary.foreign_requests })}`,
  );
  const allowedHttp = (line) =>
    /^422 PUT .*\/generic-cfd-setup$/.test(line) || /^409 GET .*\/fluid-domain$/.test(line);
  const refusedSaves = summary.error_responses.filter((line) => /^422 PUT .*\/generic-cfd-setup$/.test(line)).length;
  assert(
    refusedSaves === 1 && summary.error_responses.every(allowedHttp),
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
