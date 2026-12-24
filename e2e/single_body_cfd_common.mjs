// Shared by the single-body walks (506, 508): a private backend on a temporary data root with the real OpenFOAM
// registry, a clean-profile Chromium, evidence recording, and the CFD half from Design -> CFD -> Mesh to the rerun.
// Env: JARVISOS_PROOF_PORT (8000 is refused), JARVISOS_PROOF_REGISTRY (operator registry YAML) or
// JARVISOS_PROOF_CFD_ENV (conda env with OpenFOAM v2412), JARVISOS_PROOF_PYTHON (backend/.venv/bin/python),
// PLAYWRIGHT_MODULE.
import { createHash } from "node:crypto";
import { copyFile, cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

const FIRST_END_TIME = "30";
const RERUN_END_TIME = "45";
const MEMORY_MB = 2048;
const NOT_APPLICABLE = "not applicable: no internal body";
const RUN_TIMEOUT_MS = 10 * 60_000;

export const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};

// Near-cubic background blocks over the padded bounding box of the pipe (axis x), 10 cells across; the padding is the
// product default of the mesh setting padding_fraction (0.02 of the box diagonal).
export function blocksFor(diameterMm, lengthMm) {
  const cellsAcross = 10;
  const length = lengthMm / 1000;
  const diameter = diameterMm / 1000;
  const pad = 0.02 * Math.sqrt(length ** 2 + 2 * diameter ** 2);
  return [Math.max(1, Math.round((cellsAcross * (length + 2 * pad)) / (diameter + 2 * pad))), cellsAcross, cellsAcross].join(" ");
}

// Runs `work` against a fresh proof app and writes <evidence-dir>/summary.json; exits non-zero on any failure.
export async function runProof({ script, defaultPort, tmpPrefix, about }, work) {
  if (process.argv.includes("--help")) {
    console.log(
      `JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/${script} <evidence-dir> [<data-root-copy>]  (needs built frontend, OpenFOAM v2412 tools, Playwright)`,
    );
    process.exit(0);
  }
  const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
  const chromium = playwright.chromium ?? playwright.default.chromium;
  const root = resolve(new URL("../", import.meta.url).pathname);
  const backend = join(root, "backend");
  const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
  const port = Number(process.env.JARVISOS_PROOF_PORT ?? defaultPort);
  assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");
  assert(process.argv[2], `usage: ${script} <evidence-dir> [<data-root-copy>]`);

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

  const base = `http://127.0.0.1:${port}`;
  const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
  const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();
  const summary = {
    ...about,
    head,
    worktree_dirty: Boolean(dirty),
    browser: null,
    started_at: new Date().toISOString(),
    data_root: process.argv[3] ? "temporary copy of the given data root" : "fresh temporary JARVISOS_DATA_ROOT",
    toolchain_registry: "operator_registry.yaml (OpenFOAM v2412 mesh + simpleFoam)",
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

  const dataRoot = await mkdtemp(join(tmpdir(), tmpPrefix));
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
      await shot(name, locator);
    };
    const step = async (name, run) => {
      const began = Date.now();
      try {
        const detail = (await run()) ?? {};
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

    await work({ page, base, get, shot, view, step, backend, python, env });

    assert(
      summary.page_errors.length === 0 && summary.foreign_requests.length === 0,
      `page errors or external requests: ${JSON.stringify({ page: summary.page_errors, foreign: summary.foreign_requests })}`,
    );
    const serverErrors = summary.error_responses.filter((line) => /^5\d\d /.test(line));
    assert(serverErrors.length === 0, `HTTP 5xx responses: ${JSON.stringify(serverErrors)}`);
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
}

// CFD -> Mesh -> Physics -> flow run -> change a setting and rerun, for the one-cylinder body (axis x) attached to the
// selected component. `ids` holds project, version and component ids.
export async function singleBodyCfdSteps({ page, get, shot, view, step }, { ids, diameterMm, lengthMm }) {
  const blocks = blocksFor(diameterMm, lengthMm);
  const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;
  const stages = page.getByRole("navigation", { name: "Design stages" });
  const tree = page.getByRole("tree", { name: "Component model tree" });
  const meshSetup = page.getByRole("region", { name: "Mesh setup" });
  const meshRunsRegion = page.getByRole("region", { name: "Mesh runs" });
  const meshRunsTable = page.getByRole("table", { name: "Mesh runs of the saved setup" });
  const faceTable = meshSetup.getByRole("table", { name: "Face roles" });
  const physicsSetup = page.getByRole("region", { name: "Generic CFD physics setup" });
  const physicsRunsRegion = page.getByRole("region", { name: "Generic CFD runs" });
  const physicsRunsTable = page.getByRole("table", { name: "Generic CFD flow and heat runs" });

  const openMesh = async () => {
    await stages.getByRole("button", { name: "CFD", exact: true }).click();
    await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
    await faceTable.waitFor({ timeout: 60_000 });
  };
  const openPhysics = async () => {
    await stages.getByRole("button", { name: "CFD", exact: true }).click();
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

  // Reads the evidence block of a finished run and asserts the "no internal body" statements it carries.
  const checkRunEvidence = async (runId, shotName) => {
    const evBox = physicsRunsRegion.locator("details[aria-label='Generic CFD run evidence']");
    await evBox.locator("summary").first().getByText(`Evidence of run ${runId.slice(0, 8)}`).waitFor();
    const obsTable = evBox.getByRole("table", { name: "Flow and heat observables" });
    await obsTable.waitFor();
    const rows = await obsTable.locator("tbody tr").evaluateAll((trs) =>
      trs.map((r) => ({ label: r.children[0]?.textContent?.trim() ?? "", value: r.children[1]?.textContent?.trim() ?? "" })),
    );
    const solidRows = rows.filter((row) => /^solid/i.test(row.label));
    assert(solidRows.length > 0, `no solid_* rows listed to show as not applicable: ${JSON.stringify(rows)}`);
    for (const row of solidRows) {
      assert(row.value === NOT_APPLICABLE, `solid observable "${row.label}" shows "${row.value}", not "${NOT_APPLICABLE}"`);
    }
    const flowRows = rows.filter((row) => !/^solid/i.test(row.label));
    assert(flowRows.some((row) => /pressure drop/i.test(row.label) && row.value && row.value !== "—"), `no pressure drop value: ${JSON.stringify(flowRows)}`);
    const coverage = evBox.locator("details[aria-label='Physical coverage']");
    await coverage.getByText(/no internal body/i).first().waitFor();
    await view(shotName, obsTable); // the whole evidence block is far taller than the viewport and would be clipped
    return { solid_rows: solidRows.length, flow_rows: flowRows.length };
  };

  // CFD -> Mesh: "No internal body", three roles only, map them.
  let meshRunId;
  await step("mesh_no_internal_body", async () => {
    await openMesh();
    await meshSetup.getByText("No internal body", { exact: true }).first().waitFor();
    await meshSetup.getByText(/only inlet, outlet and enclosure wall are mapped/).waitFor();
    assert(!(await meshSetup.getByRole("button", { name: "Swap enclosure and body", exact: true }).count()), "swap offered with one part");
    assert(!(await meshSetup.getByLabel("Body wall patch name").count()), "a body wall patch is offered with no internal body");

    const faces = await get(`${compPath()}/cfd-mesh/faces`);
    const all = faces.solids[0].faces;
    const planes = all.filter((f) => /PLANE/i.test(f.type)).sort((a, b) => a.center[0] - b.center[0]);
    const sides = all.filter((f) => !/PLANE/i.test(f.type));
    assert(planes.length === 2 && sides.length >= 1, `expected 2 end planes and a side, found ${JSON.stringify(all.map((f) => f.type))}`);
    for (const face of all) {
      const options = await meshSetup.getByLabel(`Role of face ${face.id}`, { exact: true }).locator("option").allInnerTexts();
      assert(
        JSON.stringify(options.map((t) => t.trim())) === JSON.stringify(["Inlet", "Outlet", "Enclosure wall"]),
        `face ${face.id} offers ${JSON.stringify(options)}`,
      );
    }
    await shot("mesh-no-internal-body-roles-offered");

    await meshSetup.getByLabel(`Role of face ${planes[0].id}`, { exact: true }).selectOption({ label: "Inlet" });
    await meshSetup.getByLabel(`Role of face ${planes[1].id}`, { exact: true }).selectOption({ label: "Outlet" });
    for (const side of sides) {
      const role = await meshSetup.getByLabel(`Role of face ${side.id}`, { exact: true }).locator("option:checked").innerText();
      assert(role.trim() === "Enclosure wall", `side face ${side.id} is proposed as ${role}`);
    }
    await meshSetup.getByLabel("Mesh settings: blocks", { exact: true }).fill(blocks);
    // A small case: a cap below the default keeps the walk admissible while the host is busy with other runs.
    await meshSetup.getByLabel("Run limits: memory_bytes", { exact: true }).fill(String(MEMORY_MB * 1024 * 1024));
    await meshSetup.getByRole("button", { name: "Save mesh setup", exact: true }).click();
    await meshSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 120_000 });
    const saved = await get(`${compPath()}/cfd-mesh/setup`);
    assert(saved.mapping.solid_id === null && saved.mapping.solid_wall === null, `saved mapping has a body: ${JSON.stringify(saved.mapping)}`);
    await view("mesh-setup-saved", meshSetup);

    const known = new Set((await get(`${compPath()}/cfd-mesh-runs`)).map((item) => item.run_id));
    await meshRunsRegion.getByRole("button", { name: "Run mesh", exact: true }).click();
    for (let i = 0; i < 40 && !meshRunId; i++) {
      meshRunId = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => !known.has(item.run_id))?.run_id;
      if (!meshRunId) await delay(250);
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
    const record = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => item.run_id === meshRunId);
    assert(record.state === "finished" && record.mesh?.status === "meshed", `mesh run did not finish meshed: ${JSON.stringify(record)}`);
    await view("mesh-run-finished", meshRunsTable);
    return { mesh_run_id: meshRunId, cells: record.mesh.cells, blocks };
  });

  // CFD -> Physics: "no internal body" statements, solid-wall controls not applicable.
  await step("physics_solid_wall_not_applicable", async () => {
    await openPhysics();
    assert((await physicsSetup.getByLabel("Checked Spec 478 mesh run", { exact: true }).inputValue()) === meshRunId, "checked mesh run not selected");
    const schema = await get(`${compPath()}/generic-cfd-schema`);
    const solidNames = Object.entries(schema.settings).filter(([, field]) => field.section === "solid_wall").map(([name]) => name);
    assert(solidNames.length > 0, "the schema lists no solid_wall settings");
    for (const name of solidNames) {
      const control = settingControl("Solid wall boundary", name);
      await control.waitFor();
      assert(await control.isDisabled(), `solid-wall control ${name} is enabled with no internal body`);
    }
    await physicsSetup.getByText(/not applicable: no internal body/).first().waitFor();
    await view("physics-solid-wall-not-applicable", physicsSetup);
    return { solid_wall_settings: solidNames };
  });

  // Laminar flow at a small end time, saved through the visible controls.
  await step("save_laminar_setup", async () => {
    await settingControl("Turbulence", "simulationType").selectOption("laminar");
    await settingControl("Inlet boundary", "inlet_velocity_m_s").fill("0.01");
    await settingControl("Numerics", "endTime").fill(FIRST_END_TIME);
    await settingControl("Numerics", "writeInterval").fill(FIRST_END_TIME);
    await settingControl("Run limits & resources", "memory_mb").fill(String(MEMORY_MB));
    assert((await settingSource("Turbulence", "simulationType")) === "user", "simulationType source should be user");
    assert((await settingSource("Numerics", "endTime")) === "user", "endTime source should be user");
    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });
    assert(!(await physicsSetup.getByRole("alert").count()), "alert shown after a successful save");
    await view("physics-laminar-saved", physicsSetup);
    return { simulationType: "laminar", inlet_velocity_m_s: 0.01, endTime: Number(FIRST_END_TIME) };
  });

  // Run the flow; results show "no internal body" and solid_* observables not applicable.
  let firstRunId;
  await step("run_flow_and_read_results", async () => {
    const known = new Set((await genericRuns()).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    firstRunId = (await waitNewGenericRun(known)).run_id;
    await physicsRunRow(firstRunId).waitFor();
    const stateText = await waitPhysicsState(firstRunId, /Finished|Failed/i, RUN_TIMEOUT_MS);
    const record = await get(`${compPath()}/generic-cfd-runs/${firstRunId}`);
    assert(
      record.state === "finished" && record.status === "finished",
      `flow run did not finish: ${JSON.stringify({ state: record.state, reasons: record.reasons, message: record.message })}`,
    );
    assert(
      !Object.keys(record.observables ?? {}).some((key) => key.startsWith("solid_")),
      `API observables carry solid_* keys: ${JSON.stringify(Object.keys(record.observables))}`,
    );
    const logText = (await physicsRunsRegion.locator("details[aria-label='Generic CFD run log'] pre").innerText()).trim();
    assert(/simpleFoam|Time =/.test(logText), "run log has no solver output");
    const rows = await checkRunEvidence(firstRunId, "run-results-no-internal-body");
    return { run_id: firstRunId, ui_state: stateText, ...rows, observables: record.observables };
  });

  // Change a setting and rerun.
  await step("edit_setting_and_rerun", async () => {
    await physicsRunRow(firstRunId).getByRole("button", { name: "Edit & Rerun", exact: true }).click();
    await physicsSetup.getByText(new RegExp(`Loaded settings from run ${firstRunId.slice(0, 8)}`)).waitFor();
    await settingControl("Numerics", "endTime").fill(RERUN_END_TIME);
    await settingControl("Numerics", "writeInterval").fill(RERUN_END_TIME);
    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });
    const known = new Set((await genericRuns()).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    const secondRunId = (await waitNewGenericRun(known)).run_id;
    const stateText = await waitPhysicsState(secondRunId, /Finished|Failed/i, RUN_TIMEOUT_MS);
    const record = await get(`${compPath()}/generic-cfd-runs/${secondRunId}`);
    assert(record.state === "finished" && record.status === "finished", `rerun did not finish: ${JSON.stringify(record)}`);
    assert(record.setup_digest !== (await get(`${compPath()}/generic-cfd-runs/${firstRunId}`)).setup_digest, "rerun used the first setup digest");
    const rows = await checkRunEvidence(secondRunId, "rerun-results-no-internal-body");
    return { run_id: secondRunId, ui_state: stateText, endTime: Number(RERUN_END_TIME), ...rows };
  });
}
