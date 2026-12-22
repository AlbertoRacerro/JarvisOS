#!/usr/bin/env node
// Spec 506 criterion 5: clean-profile Chromium walk of the "no internal body" generic CFD path, from `/`, through
// visible controls: one-cylinder candidate (D 10 mm, L 300 mm) -> Design -> CFD -> Mesh (No internal body; inlet, outlet
// and enclosure wall only) -> run mesh -> Physics (solid-wall controls not applicable) -> laminar flow run -> results
// (solid_* observables "not applicable") -> change a setting and rerun.
//
// Authoring. The Design feature inspector builds hollow tubes only; a filled cylinder is a BlueCad `draft_body`, which
// enters through a chat sketch ("Salva come bozza in Design" -> "Use as starting point" -> "Attach geometry"). The one
// thing the walk does not do through the page is produce the agent's sketch itself (a model proposal): after the
// workspace exists, a Python seed in the same temporary data root records one assistant sketch holding a single assumed
// cylinder draft_body, exactly as e2e/cad_draft_bodies_walk.mjs does. Every step after that is a visible control. The
// walk only GETs public routes to cross-check what the page shows.
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/506_single_body_cfd_walk.mjs <evidence-dir> [<data-root-copy>]
//   # or set JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
//
// Env: JARVISOS_PROOF_PORT (8506; 8000 is refused), JARVISOS_PROOF_REGISTRY, JARVISOS_PROOF_CFD_ENV,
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
    "JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/506_single_body_cfd_walk.mjs <evidence-dir> [<data-root-copy>]  (needs built frontend, OpenFOAM v2412 tools, Playwright)",
  );
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8506);
const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};
assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");
assert(process.argv[2], "usage: 506_single_body_cfd_walk.mjs <evidence-dir> [<data-root-copy>]");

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
const LENGTH_MM = 300;
const PROJECT = "Spec 506 Single Body Proof";
const COMPONENT = "Empty pipe";
const FIRST_END_TIME = "30";
const RERUN_END_TIME = "45";
const MEMORY_MB = 2048;
const NOT_APPLICABLE = "not applicable: no internal body";
const RUN_TIMEOUT_MS = 10 * 60_000;
const base = `http://127.0.0.1:${port}`;
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();

// Near-cubic background blocks over the padded bounding box of the pipe (axis x), 10 cells across; the padding is the
// product default of the mesh setting padding_fraction (0.02 of the box diagonal).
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
  spec: "506",
  criterion: "5 (browser walk from `/`, no internal body)",
  head,
  worktree_dirty: Boolean(dirty),
  browser: null,
  started_at: new Date().toISOString(),
  data_root: process.argv[3] ? "temporary copy of the given data root" : "fresh temporary JARVISOS_DATA_ROOT",
  toolchain_registry: "operator_registry.yaml (OpenFOAM v2412 mesh + simpleFoam)",
  geometry: { kind: "draft_body", shape: "cylinder", diameter_mm: DIAMETER_MM, length_mm: LENGTH_MM, blocks: BLOCKS },
  seeded_outside_the_page: "one assistant sketch with a single assumed cylinder draft_body (the agent proposal)",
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

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-506-data-"));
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

// The agent's sketch: one assumed cylinder draft_body along x, recorded as an assistant chat interaction.
const SEED = [
  "import json, sys, uuid",
  "from app.core.database import initialize_database, open_sqlite_connection",
  "from app.modules.ai.settings import get_ai_settings",
  "from app.modules.ai.token_flow_service import create_flow_in_transaction",
  "from app.modules.workspace_actions.models import ActionOrigin, ActionRequest",
  "from app.modules.workspace_actions.service import submit",
  "ws_id, diameter, length = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])",
  "initialize_database()",
  "get_ai_settings()",
  "thread_id, inter_id = str(uuid.uuid4()), str(uuid.uuid4())",
  "with open_sqlite_connection() as conn:",
  "    conn.execute(\"INSERT INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) VALUES (?, ?, 'Walk 506', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')\", (thread_id, ws_id))",
  "    f1 = create_flow_in_transaction(conn, task_kind='agent', requested_route_class='hermes:agent', workspace_id=ws_id)",
  "    conn.execute(\"UPDATE ai_flows SET state='complete' WHERE id=?\", (f1,))",
  "    conn.execute(\"INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) VALUES (?, ?, 'req-506', 'sha256:506', 1, 'Disegnami un tubo vuoto', 'Ecco il tubo come corpo pieno. Lo salvo come bozza?', 0, ?, 'captured', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')\", (inter_id, thread_id, f1))",
  "    conn.commit()",
  "req = ActionRequest.model_validate({'surface':'bluecad','base_revision':'new','actions':[{'op':'render_sketch','name':'empty_pipe','draft_note':'Single cylinder, no internal body','mode':'3d','parts':[{'part_id':'pipe','kind':'draft_body','label':'pipe','params':{'shape':'cylinder','diameter':diameter,'length':length},'frame':{'origin':[0.0,0.0,0.0],'direction':[1.0,0.0,0.0]},'source':{'assumed':'walk geometry'}}]}]})",
  "out = submit(ws_id, req, ActionOrigin(kind='local', thread_id=thread_id, interaction_id=inter_id))",
  "assert out.state == 'applied' and out.sketch is not None, out",
  "print(json.dumps({'thread_id': thread_id, 'sketch_id': out.sketch.sketch_id}))",
].join("\n");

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

  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  const stages = page.getByRole("navigation", { name: "Design stages" });
  const tree = page.getByRole("tree", { name: "Component model tree" });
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
    await primaryNav.getByRole("link", { name: "Design", exact: true }).click();
    await stages.waitFor();
  };
  const openComponent = async () => {
    await tree.getByRole("treeitem", { name: new RegExp(`^${COMPONENT}\\b`) }).click();
  };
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

  // 1. Workspace from `/`.
  await step("create_workspace_from_root", async () => {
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
    await shot("workspace-created-from-root");
    return { project_id: project.id, version_id: ids.version };
  });

  // 2. The one-cylinder draft body: the agent's sketch is recorded, then saved and used from the page.
  await step("author_one_cylinder_candidate", async () => {
    const seeded = spawnSync(python, ["-c", SEED, ids.project, String(DIAMETER_MM), String(LENGTH_MM)], {
      cwd: backend,
      env,
      encoding: "utf8",
    });
    assert(seeded.status === 0, `sketch seed failed: ${seeded.stderr}\n${seeded.stdout}`);
    await page.reload({ waitUntil: "networkidle" });

    await page.getByRole("button", { name: /open jarvis/i }).click();
    const expand = page.getByRole("dialog", { name: "Jarvis" }).getByRole("button", { name: "Expand" });
    if (await expand.isVisible().catch(() => false)) await expand.click();
    const jarvis = page.getByRole("complementary", { name: "Jarvis" });
    await jarvis.waitFor({ timeout: 60_000 });
    const history = jarvis.getByRole("button", { name: /conversations|history/i });
    if (await history.isVisible().catch(() => false)) {
      await history.click();
      await jarvis.getByRole("button", { name: /Walk 506/i }).click();
    }
    const card = jarvis.locator(".jarvis-cad-sketch-card").first();
    await card.waitFor({ timeout: 60_000 });
    await card.getByRole("button", { name: /Salva come bozza in Design/i }).click();
    await card.getByRole("button", { name: /Bozza salvata in Design/i }).waitFor({ timeout: 60_000 });
    await shot("sketch-saved-as-draft");

    await primaryNav.getByRole("link", { name: /^Design$/i }).click();
    await page.locator("summary", { hasText: /Design tools/i }).first().click();
    await page.getByRole("link", { name: /BlueCad/i }).first().click();
    await page.locator(".status-draft").first().waitFor({ timeout: 60_000 });
    await page.getByRole("button", { name: /Use as starting point/i }).click();
    await page.getByText(/Created ordinary design from draft/i).waitFor({ timeout: 60_000 });
    await page.locator(".status-draft").waitFor({ state: "detached", timeout: 60_000 });
    await shot("candidate-from-draft");
    return { thread: JSON.parse(seeded.stdout.trim().split("\n").pop()) };
  });

  // 3. Attach it to a Design component.
  await step("attach_candidate_to_design_component", async () => {
    await openDesign();
    await stages.getByRole("button", { name: "CAD", exact: true }).click();
    await page.getByLabel("Add a component").fill(COMPONENT);
    await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Add", exact: true }).click();
    await openComponent();
    const geometry = tree.getByRole("treeitem", { name: /^Geometry\b/ });
    if (await geometry.count()) await geometry.first().click();
    const attach = page.getByLabel("Attach BlueCad candidate");
    await attach.waitFor();
    await attach.locator("option", { hasText: /Agent-derived BLUECAD child of/ }).first().waitFor({ state: "attached", timeout: 60_000 });
    const options = await attach.locator("option").evaluateAll((all) =>
      all.map((o) => ({ value: o.value, text: o.textContent ?? "" })).filter((o) => o.value),
    );
    const ordinary = options.filter((o) => /Agent-derived BLUECAD child of/.test(o.text));
    assert(ordinary.length === 1, `expected one ordinary candidate from the draft, found ${JSON.stringify(options)}`);
    await attach.selectOption(ordinary[0].value);
    await page.getByRole("button", { name: "Attach geometry", exact: true }).click();
    const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
      (item) => item.name === COMPONENT,
    );
    assert(component, "component not listed");
    ids.component = component.id;
    let faces = null;
    for (let i = 0; i < 60 && !faces; i++) {
      faces = await get(`${compPath()}/cfd-mesh/faces`).catch(() => null);
      if (!faces) await delay(500);
    }
    assert(faces, "the attached candidate never exposed its faces");
    assert(faces.solids.length === 1, `expected one solid, found ${faces.solids.length}`);
    await shot("candidate-attached");
    return { component_id: component.id, candidate_part: faces.solids[0].part_id };
  });

  // 4. CFD -> Mesh: "No internal body", three roles only, map them.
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
    await meshSetup.getByLabel("Mesh settings: blocks", { exact: true }).fill(BLOCKS);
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
    return { mesh_run_id: meshRunId, cells: record.mesh.cells, blocks: BLOCKS };
  });

  // 5. CFD -> Physics: "no internal body" statements, solid-wall controls not applicable.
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

  // 6. Laminar flow at a small end time, saved through the visible controls.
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

  // 7. Run the flow; results show "no internal body" and solid_* observables not applicable.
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

  // 8. Change a setting and rerun.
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
