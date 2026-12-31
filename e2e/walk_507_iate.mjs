#!/usr/bin/env node
// Spec 507: clean-profile Chromium walk of Design -> CFD -> Physics with IATE
// from `/` using visible controls only (no direct API seeding or storage shortcuts).
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/walk_507_iate.mjs <evidence-dir>
//   # or set JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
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
    "JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/walk_507_iate.mjs <evidence-dir>  (needs built frontend, OpenFOAM v2412 tools, Playwright)",
  );
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8507);
const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};
assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");
assert(process.argv[2], "usage: walk_507_iate.mjs <evidence-dir>");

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
const PROJECT = "Spec 507 IATE Bubble Size Proof";
const RUN_TIMEOUT_MS = 10 * 60_000;
const base = `http://127.0.0.1:${port}`;
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();

const summary = {
  spec: "507",
  slice: "IATE bubble size UI clean-profile browser walk",
  head,
  worktree_dirty: Boolean(dirty),
  browser: null,
  started_at: new Date().toISOString(),
  data_root: "fresh temporary JARVISOS_DATA_ROOT",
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

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-507-data-"));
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

  const stages = page.getByRole("navigation", { name: "Sezioni del progetto" });
  const tree = page.getByRole("tree", { name: "Component model tree" });
  const featureInspector = page.getByRole("region", { name: "Feature inspector" });
  const meshSetup = page.getByRole("region", { name: "Mesh setup" });
  const meshRunsRegion = page.getByRole("region", { name: "Mesh runs" });
  const meshRunsTable = page.getByRole("table", { name: "Mesh runs of the saved setup" });
  const faceTable = meshSetup.getByRole("table", { name: "Face roles" });
  const physicsSetup = page.getByRole("region", { name: "Generic CFD physics setup" });
  const physicsRunsRegion = page.getByRole("region", { name: "Generic CFD runs" });
  const physicsRunsTable = page.getByRole("table", { name: "Generic CFD flow and heat runs" });

  let ids = {};
  const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;
  const settingControl = (tableTitle, name) => physicsSetup.getByLabel(`${tableTitle}: ${name}`, { exact: true });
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
  };

  await step("create_workspace_cad_and_mesh_from_root", async () => {
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    await page.getByLabel("Workspace name").fill(PROJECT);
    await page.getByRole("button", { name: "Create workspace", exact: true }).click();
    await page.getByRole("navigation", { name: "Primary navigation" }).waitFor();
    await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
    await stages.waitFor();
    const projects = await get("/workspaces");
    const project = projects.find((item) => item.name === PROJECT);
    const versions = await get(`/workspaces/${project.id}/design-versions`);
    ids = { project: project.id, version: versions.active_version_id };

    await stages.getByRole("button", { name: "Modello 3D", exact: true }).click();
    await page.getByLabel("Aggiungi un componente").fill("IATE column");
    await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Aggiungi", exact: true }).click();
    await tree.getByRole("treeitem", { name: /^IATE column\b/ }).click();
    const geometry = tree.getByRole("treeitem", { name: /^Geometria\b/ });
    if (await geometry.count()) await geometry.first().click();
    await featureInspector.waitFor();
    await featureInspector.getByRole("button", { name: "Add tube", exact: true }).click();
    for (const [k, v] of Object.entries(ENCLOSURE)) await featureInspector.locator(`#feature-tube_run_1-${k}`).fill(v);
    await featureInspector.getByRole("button", { name: "Add tube", exact: true }).click();
    for (const [k, v] of Object.entries(BODY)) await featureInspector.locator(`#feature-tube_run_2-${k}`).fill(v);
    await featureInspector.getByLabel("Placement tube_run_2").selectOption("free");
    for (const [i, value] of BODY_PLACEMENT.entries()) await featureInspector.locator(`#placement-tube_run_2-${i}`).fill(value);
    await featureInspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
    await featureInspector.getByRole("status").first().getByText(/Feature history revision 1 /).waitFor({ timeout: 120_000 });

    const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
      (item) => item.name === "IATE column",
    );
    ids.component = component.id;

    await stages.getByRole("button", { name: "Fluido", exact: true }).click();
    await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
    await faceTable.waitFor({ timeout: 60_000 });
    const faces = await get(`${compPath()}/cfd-mesh/faces`);
    const planes = faces.solids
      .flatMap((solid) => solid.faces.map((f) => ({ ...f, part: solid.part_id })))
      .filter((face) => face.part === "tube_run_1" && /PLANE/i.test(face.type))
      .sort((a, b) => a.center[0] - b.center[0]);
    await meshSetup.getByLabel(`Role of face ${planes[0].id}`, { exact: true }).selectOption({ label: "Inlet" });
    await meshSetup.getByLabel(`Role of face ${planes[1].id}`, { exact: true }).selectOption({ label: "Outlet" });
    await meshSetup.getByLabel("Mesh settings: blocks", { exact: true }).fill("16 16 16");
    await meshSetup.getByLabel("Run limits: memory_bytes", { exact: true }).fill("1073741824");
    await meshSetup.getByRole("button", { name: "Save mesh setup", exact: true }).click();
    await meshSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 120_000 });

    const knownMeshes = new Set((await get(`${compPath()}/cfd-mesh-runs`)).map((item) => item.run_id));
    await meshRunsRegion.getByRole("button", { name: "Run mesh", exact: true }).click();
    let meshRunId;
    for (let i = 0; i < 40; i++) {
      const created = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => !knownMeshes.has(item.run_id));
      if (created) {
        meshRunId = created.run_id;
        break;
      }
      await delay(250);
    }
    await page.waitForFunction(
      ([id]) => {
        const cell = document.querySelector(`table[aria-label='Mesh runs of the saved setup'] tr[title='${id}'] td:nth-child(2)`);
        return Boolean(cell && /Finished|Failed/i.test(cell.textContent ?? ""));
      },
      [meshRunId],
      { timeout: RUN_TIMEOUT_MS, polling: 500 },
    );
    await shot("01-mesh-finished", meshRunsTable);
    return { component_id: ids.component, mesh_run_id: meshRunId };
  });

  await step("iate_physics_toggle_notes_and_save", async () => {
    await tree.getByRole("treeitem", { name: /^Fisica\b/ }).click();
    await physicsSetup.getByLabel("Checked Spec 478 mesh run", { exact: true }).waitFor({ timeout: 60_000 });
    await settingControl("Solver", "solver_mode").selectOption("twoPhaseEulerFoam");
    assert((await settingControl("Gas & liquid phases", "iate_cwe").count()) === 0, "iate_cwe must be hidden under constant");
    await settingControl("Gas & liquid phases", "diameter_model").selectOption("IATE");
    await settingControl("Gas & liquid phases", "iate_cwe").waitFor();
    await settingControl("Gas & liquid phases", "iate_cwe").fill("0.005");
    await settingControl("Gas & liquid phases", "two_phase_turbulence").selectOption("laminar");
    await physicsSetup.getByText(/Inert in laminar mode/).first().waitFor();
    await settingControl("Gas & liquid phases", "diameter_model").selectOption("constant");
    assert((await settingControl("Gas & liquid phases", "iate_cwe").count()) === 0, "iate_cwe must hide on constant");
    await settingControl("Gas & liquid phases", "diameter_model").selectOption("IATE");
    assert((await settingControl("Gas & liquid phases", "iate_cwe").inputValue()) === "0.005", "unsaved IATE draft must be preserved");
    await settingControl("Gas & liquid phases", "two_phase_turbulence").selectOption("kEpsilonSato");
    await physicsSetup.getByText(/LaheyKEpsilon Cp 0/).first().waitFor();
    const scheme = settingControl("Transient numerics & averaging", "iate_convection_scheme");
    assert((await scheme.inputValue()) === "upwind", "iate_convection_scheme must default to upwind");
    await physicsSetup.getByText(/can diverge where there is almost no gas/).waitFor();
    await settingControl("Gas & liquid phases", "gravity_m_s2").fill("-9.81 0 0");
    await settingControl("Transient numerics & averaging", "end_time_s").fill("0.01");
    await settingControl("Transient numerics & averaging", "averaging_start_s").fill("0.005");
    await settingControl("Transient numerics & averaging", "write_interval_s").fill("0.001");
    await settingControl("Transient numerics & averaging", "delta_t_s").fill("0.0005");
    await settingControl("Transient numerics & averaging", "max_delta_t_s").fill("0.0005");
    await settingControl("Run limits & resources", "memory_mb").fill("1024");
    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });
    await view("02-iate-physics-saved", physicsSetup);
  });

  let run1Id;
  await step("run_iate_and_verify_diameter_observables", async () => {
    const known = new Set((await genericRuns()).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    const started = await waitNewGenericRun(known);
    run1Id = started.run_id;
    await waitPhysicsState(run1Id, /Finished|Failed/i, RUN_TIMEOUT_MS);
    const run = await get(`${compPath()}/generic-cfd-runs/${run1Id}`);
    assert(run.status === "finished", `IATE run failed: ${JSON.stringify(run.reasons)}`);
    assert("0/kappai.air" in (run.files ?? {}), "0/kappai.air missing from generated files");
    const evBox = physicsRunsRegion.locator("details[aria-label='Generic CFD run evidence']").first();
    await evBox.getByText("IATE tracks one mean bubble diameter per cell; this is NOT a bubble size distribution.").waitFor();
    const obsTable = evBox.getByRole("table", { name: "Flow and heat observables" });
    await obsTable.getByText("Sauter mean diameter d32 (bubbly region)").waitFor();
    await obsTable.getByText("Inlet Sauter mean diameter (unmasked)").waitFor();
    await view("03-iate-run-evidence", evBox);
    return { run_id: run1Id };
  });

  await step("edit_iate_coefficient_and_rerun", async () => {
    await settingControl("Gas & liquid phases", "iate_cwe").fill("0.01");
    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });
    const known = new Set((await genericRuns()).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    const started = await waitNewGenericRun(known);
    await waitPhysicsState(started.run_id, /Finished|Failed/i, RUN_TIMEOUT_MS);
    const run2 = await get(`${compPath()}/generic-cfd-runs/${started.run_id}`);
    assert(run2.status === "finished", `second IATE run failed: ${JSON.stringify(run2.reasons)}`);
    assert(run2.settings.values.iate_cwe === 0.01 && run2.settings.sources.iate_cwe === "user", "changed IATE setting not recorded");
    const allRuns = await genericRuns();
    assert(allRuns.length >= 2, "expected both runs stored");
    await view("04-iate-rerun-stored", physicsRunsTable);
    return { second_run_id: started.run_id, run_count: allRuns.length };
  });

  assert(summary.page_errors.length === 0 && summary.foreign_requests.length === 0, "page errors or foreign requests");
  assert(summary.error_responses.every((l) => /^409 GET .*\/fluid-domain$/.test(l)), `unexpected HTTP errors: ${JSON.stringify(summary.error_responses)}`);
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
  console.log(JSON.stringify({ evidence, passed: summary.passed, steps: summary.steps }, null, 2));
}

if (failure) {
  console.error(failure);
  process.exit(1);
}
