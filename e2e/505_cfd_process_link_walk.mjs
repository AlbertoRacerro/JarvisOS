#!/usr/bin/env node
// Spec 505 criterion 12: clean-profile Chromium walk from `/`, visible controls only. A one-cylinder body is meshed and
// solved with the real OpenFOAM toolchain (laminar simpleFoam), then: Process -> Valve in pressure_drop mode ->
// "Collega a risultato CFD" -> provenance -> link to Design -> CFD -> Physics -> change a flow setting -> the parameter
// is "non aggiornato" and Run is blocked -> rerun (real) -> newer-run notice -> rebind -> link a run of the Valve's own
// component (real) -> its Design Parameters turn "non aggiornato" after a change in Physics, without a page reload.
//
// Seeded outside the page: only the agent's sketch (a model proposal), as in e2e/506_single_body_cfd_walk.mjs. DWSIM is
// never run. The walk only GETs public routes to cross-check what the page shows.
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/505_cfd_process_link_walk.mjs <evidence-dir> [<data-root-copy>]
//
// Env: JARVISOS_PROOF_PORT (8505; 8000 is refused), JARVISOS_PROOF_REGISTRY, JARVISOS_PROOF_CFD_ENV,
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
    "JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/505_cfd_process_link_walk.mjs <evidence-dir> [<data-root-copy>]  (needs built frontend, OpenFOAM v2412 tools, Playwright)",
  );
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8505);
const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};
assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");
assert(process.argv[2], "usage: 505_cfd_process_link_walk.mjs <evidence-dir> [<data-root-copy>]");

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
const PROJECT = "Spec 505 CFD Link Proof";
const COMPONENT = "Empty pipe";
const END_TIME = "600"; // enough iterations for the residual gate of the binding
const FIRST_VELOCITY = "0.01";
const SECOND_VELOCITY = "0.02";
const MEMORY_MB = 2048;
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
  spec: "505",
  criterion: "12 (browser walk from `/`: bind, provenance, Design link, stale and blocked, rebind)",
  head,
  worktree_dirty: Boolean(dirty),
  browser: null,
  started_at: new Date().toISOString(),
  data_root: process.argv[3] ? "temporary copy of the given data root" : "fresh temporary JARVISOS_DATA_ROOT",
  toolchain_registry: "operator_registry.yaml (OpenFOAM v2412 mesh + simpleFoam)",
  seeded: ["one assistant sketch with a single assumed cylinder draft_body (the agent proposal); every CFD run is real"],
  not_run: ["DWSIM (Run/Validate are only read as enabled or blocked, never clicked)"],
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

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-505-data-"));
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
  "    conn.execute(\"INSERT INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) VALUES (?, ?, 'Walk 505', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')\", (thread_id, ws_id))",
  "    f1 = create_flow_in_transaction(conn, task_kind='agent', requested_route_class='hermes:agent', workspace_id=ws_id)",
  "    conn.execute(\"UPDATE ai_flows SET state='complete' WHERE id=?\", (f1,))",
  "    conn.execute(\"INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) VALUES (?, ?, 'req-505', 'sha256:505', 1, 'Disegnami un tubo vuoto', 'Ecco il tubo come corpo pieno. Lo salvo come bozza?', 0, ?, 'captured', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')\", (inter_id, thread_id, f1))",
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
  // `solver` says what each step computed with: "real" ran OpenFOAM, "seeded" wrote data outside the page.
  const step = async (name, solver, work) => {
    const began = Date.now();
    try {
      const detail = (await work()) ?? {};
      summary.steps.push({ step: name, status: "pass", solver, seconds: Math.round((Date.now() - began) / 1000), ...detail });
    } catch (error) {
      summary.steps.push({ step: name, status: "fail", solver, seconds: Math.round((Date.now() - began) / 1000), error: String(error).slice(0, 800) });
      await shot(`FAILED-${name.replace(/\W+/g, "-")}`).catch(() => {});
      throw error;
    }
  };

  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  const stages = page.getByRole("navigation", { name: "Sezioni del progetto" });
  const tree = page.getByRole("tree", { name: "Component model tree" });
  const meshSetup = page.getByRole("region", { name: "Mesh setup" });
  const meshRunsRegion = page.getByRole("region", { name: "Mesh runs" });
  const physicsSetup = page.getByRole("region", { name: "Generic CFD physics setup" });
  const physicsRunsRegion = page.getByRole("region", { name: "Generic CFD runs" });
  const inspector = page.getByRole("complementary", { name: "Inspector" });
  const inputs = inspector.getByRole("group", { name: "Inputs" });
  const linked = inspector.getByRole("region", { name: "Pressure drop da risultato CFD" });
  const linkStatus = linked.getByTestId("cfd-link-status");
  const toolbar = page.getByRole("toolbar", { name: "Process actions" });
  const runButton = toolbar.getByRole("button", { name: "Calcola il regime", exact: true });
  const blockedRunButton = toolbar.getByRole("button", { name: /^Completa i dati/ });
  const readiness = page.getByTestId("readiness-chip");

  let ids = {};
  const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;
  const openDesign = async () => {
    await primaryNav.getByRole("link", { name: "Design", exact: true }).click();
    await stages.waitFor();
  };
  const openComponent = async () => {
    await tree.getByRole("treeitem", { name: new RegExp(`^${COMPONENT}\\b`) }).click();
  };
  const settingControl = (tableTitle, name) => physicsSetup.getByLabel(`${tableTitle}: ${name}`, { exact: true });
  const savePhysics = async () => {
    await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
    await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });
    assert(!(await physicsSetup.getByText(/Unsaved changes/).count()), "the physics setup still has unsaved changes");
  };
  const runFlow = async () => {
    const known = new Set((await get(`${compPath()}/generic-cfd-runs`)).map((item) => item.run_id));
    await physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click();
    let runId;
    for (let i = 0; i < 40 && !runId; i++) {
      runId = (await get(`${compPath()}/generic-cfd-runs`)).find((item) => !known.has(item.run_id))?.run_id;
      if (!runId) await delay(250);
    }
    assert(runId, "started generic CFD run was not listed");
    await page.waitForFunction(
      ([id]) => /finished|failed/i.test(document.querySelector(`table[aria-label='Generic CFD flow and heat runs'] tr[title='${id}'] td:nth-child(3)`)?.textContent ?? ""),
      [runId], { timeout: RUN_TIMEOUT_MS, polling: 500 },
    );
    const record = await get(`${compPath()}/generic-cfd-runs/${runId}`);
    assert(record.state === "finished" && record.status === "finished" && record.residual_converged === true,
      `flow run not usable: ${JSON.stringify({ state: record.state, converged: record.residual_converged, reasons: record.reasons })}`);
    return record;
  };
  // On the Geometry node of the selected component (`ids.component`): attach the body saved from the sketch.
  const attachCandidate = async () => {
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
    let faces = null;
    for (let i = 0; i < 60 && !faces; i++) {
      faces = await get(`${compPath()}/cfd-mesh/faces`).catch(() => null);
      if (!faces) await delay(500);
    }
    assert(faces, "the attached candidate never exposed its faces");
    assert(faces.solids.length === 1, `expected one solid, found ${faces.solids.length}`);
    return faces;
  };
  // On the Mesh node: inlet and outlet on the two end faces, then a real mesh.
  const meshBody = async () => {
    await meshSetup.getByRole("table", { name: "Face roles" }).waitFor({ timeout: 60_000 });
    const planes = (await get(`${compPath()}/cfd-mesh/faces`)).solids[0].faces
      .filter((f) => /PLANE/i.test(f.type)).sort((a, b) => a.center[0] - b.center[0]);
    await meshSetup.getByLabel(`Role of face ${planes[0].id}`, { exact: true }).selectOption({ label: "Inlet" });
    await meshSetup.getByLabel(`Role of face ${planes[1].id}`, { exact: true }).selectOption({ label: "Outlet" });
    await meshSetup.getByLabel("Mesh settings: blocks", { exact: true }).fill(BLOCKS);
    await meshSetup.getByLabel("Run limits: memory_bytes", { exact: true }).fill(String(MEMORY_MB * 1024 * 1024));
    await meshSetup.getByRole("button", { name: "Save mesh setup", exact: true }).click();
    await meshSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 120_000 });
    const known = new Set((await get(`${compPath()}/cfd-mesh-runs`)).map((item) => item.run_id));
    await meshRunsRegion.getByRole("button", { name: "Run mesh", exact: true }).click();
    let meshRunId;
    for (let i = 0; i < 40 && !meshRunId; i++) {
      meshRunId = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => !known.has(item.run_id))?.run_id;
      if (!meshRunId) await delay(250);
    }
    assert(meshRunId, "mesh run was not listed");
    await page.waitForFunction(
      ([id]) => /Finished|Failed/i.test(document.querySelector(`table[aria-label='Mesh runs of the saved setup'] tr[title='${id}'] td:nth-child(2)`)?.textContent ?? ""),
      [meshRunId], { timeout: RUN_TIMEOUT_MS, polling: 500 },
    );
    const record = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => item.run_id === meshRunId);
    assert(record.state === "finished" && record.mesh?.status === "meshed", `mesh run did not finish meshed: ${JSON.stringify(record)}`);
    return { mesh_run_id: meshRunId, cells: record.mesh.cells };
  };
  // On the Physics node: a first laminar setup and a real run.
  const solveLaminar = async () => {
    await settingControl("Turbulence", "simulationType").selectOption("laminar");
    await settingControl("Inlet boundary", "inlet_velocity_m_s").fill(FIRST_VELOCITY);
    await settingControl("Numerics", "endTime").fill(END_TIME);
    await settingControl("Numerics", "writeInterval").fill(END_TIME);
    await settingControl("Run limits & resources", "memory_mb").fill(String(MEMORY_MB));
    await savePhysics();
    return runFlow();
  };
  // Design -> Plant -> the Valve on the flowsheet -> its component.
  const deepenValve = async () => {
    await openDesign();
    await stages.getByRole("button", { name: "Impianto", exact: true }).click();
    await page.getByRole("button", { name: "Valve V-1", exact: true }).click();
    await page.getByRole("button", { name: "Deepen in Design", exact: true }).click();
  };
  // Every edit saves a new revision, which resets the inspector forms: wait for it before typing again.
  const edit = async (action) => {
    const revision = () => toolbar.locator(".draft-revision").textContent();
    const before = await revision();
    await action();
    for (let i = 0; i < 100 && (await revision()) === before; i++) await delay(100);
    assert((await revision()) !== before, "the edit saved no new revision");
  };
  // Design -> Plant -> the full Process editor, then the Valve on the flowsheet.
  const openProcess = async () => {
    await openDesign();
    await stages.getByRole("button", { name: "Impianto", exact: true }).click();
    await page.getByRole("link", { name: "Editor completo", exact: true }).click();
    await page.getByRole("heading", { name: "Process workspace" }).waitFor();
  };
  const selectValve = async () => {
    await page.getByRole("button", { name: "Valve V-1", exact: true }).click();
    await inspector.getByRole("heading", { name: "Valve V-1" }).waitFor();
  };
  const projection = async () => {
    const [draft] = await get(`/workspaces/${ids.project}/process/drafts`);
    return get(`/workspaces/${ids.project}/process/drafts/${draft.draft_id}`);
  };
  const openFold = async (name) => {
    await linked.locator("summary", { hasText: name }).click();
    return linked.locator("details").filter({ has: page.locator("summary", { hasText: name }) });
  };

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
    await shot("workspace-created-from-root");
    return { project_id: project.id, version_id: ids.version };
  });

  // 2. The one-cylinder draft body: the agent's sketch is recorded, then saved and used from the page.
  await step("author_one_cylinder_candidate", "seeded", async () => {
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
      await jarvis.getByRole("button", { name: /Walk 505/i }).click();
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
  await step("attach_candidate_to_design_component", "none", async () => {
    await openDesign();
    await stages.getByRole("button", { name: "Modello 3D", exact: true }).click();
    await page.getByLabel("Aggiungi un componente").fill(COMPONENT);
    await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Aggiungi", exact: true }).click();
    await openComponent();
    const geometry = tree.getByRole("treeitem", { name: /^Geometria\b/ });
    if (await geometry.count()) await geometry.first().click();
    const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
      (item) => item.name === COMPONENT,
    );
    assert(component, "component not listed");
    ids.component = component.id;
    const faces = await attachCandidate();
    await shot("candidate-attached");
    return { component_id: component.id, candidate_part: faces.solids[0].part_id };
  });

  // 4. Mesh and a first laminar flow run, both with the real toolchain.
  await step("mesh_the_body", "real", async () => {
    await stages.getByRole("button", { name: "Modello 3D", exact: true }).click();
    await stages.getByRole("button", { name: "Fluido", exact: true }).click();
    await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
    return meshBody();
  });

  let first;
  await step("first_flow_run", "real", async () => {
    await tree.getByRole("treeitem", { name: /^Fisica\b/ }).click();
    first = await solveLaminar();
    return { run_id: first.run_id, pressure_drop_pa: first.observables.pressure_drop_pa };
  });

  // 5. A runnable flowsheet drawn with the editor: feed -> Valve -> product.
  await step("draw_the_process_flowsheet", "none", async () => {
    await openProcess();
    await page.getByRole("button", { name: "Create process draft", exact: true }).click();
    const palette = page.getByRole("complementary", { name: "Palette" });
    // Setup is already open on a draft with no compounds.
    const thermo = page.getByRole("group", { name: "Thermo" });
    await edit(() => thermo.getByRole("checkbox", { name: "Water", exact: true }).click()); // controlled: ticks after the patch
    await edit(() => thermo.getByLabel("Property package").selectOption({ index: 1 }));
    await toolbar.getByRole("button", { name: "Chiudi le sostanze", exact: true }).click();

    await edit(() => palette.getByRole("button", { name: "Valve", exact: true }).click());
    await inspector.getByRole("heading", { name: "Valve V-1" }).waitFor();
    await edit(() => palette.getByRole("button", { name: "Material stream", exact: true }).click());
    await edit(() => inspector.getByLabel("Stream target").selectOption({ label: "V-1 · inlet" }));
    for (const [label, unit, value] of [["Temperature", "K", "298.15"], ["Pressure", "Pa", "200000"], ["Mass flow", "kg/s", "0.5"]]) {
      await inputs.getByLabel(`${label} unit`, { exact: true }).selectOption(unit);
      await inputs.getByRole("textbox", { name: label, exact: true }).fill(value);
    }
    await edit(() => inputs.getByRole("button", { name: "Apply conditions", exact: true }).click());
    await inputs.getByLabel("Water mass fraction", { exact: true }).fill("1");
    await edit(() => inputs.getByRole("button", { name: "Apply mass composition", exact: true }).click());
    await edit(() => palette.getByRole("button", { name: "Material stream", exact: true }).click());
    await edit(() => inspector.getByLabel("Stream source").selectOption({ label: "V-1 · outlet" }));
    await selectValve();
    await inspector.getByLabel("Unit mode").selectOption("pressure_drop");
    await edit(() => inspector.getByRole("button", { name: "Apply inputs", exact: true }).click());
    await inputs.getByRole("button", { name: "Collega a risultato CFD", exact: true }).and(page.locator(":enabled")).waitFor();
  });

  // What you will see (1): the list of finished, eligible flow runs on the pressure drop parameter.
  let bound;
  await step("bind_the_finished_run", "none", async () => {
    await inputs.getByRole("button", { name: "Collega a risultato CFD", exact: true }).click();
    const list = inputs.getByRole("group", { name: "Simulazioni di flusso" });
    const collega = list.getByRole("button", { name: `Collega la simulazione ${first.run_id.slice(0, 8)}`, exact: true });
    await collega.waitFor();
    await list.getByText(`${first.observables.pressure_drop_pa} Pa · unvalidated`).waitFor();
    await view("eligible-runs", list);
    await collega.click();
    await linked.waitFor();
    bound = (await projection()).cfd_bindings[0];
    assert(bound.value_si === first.observables.pressure_drop_pa && bound.run_id === first.run_id, `binding differs from the run: ${JSON.stringify(bound)}`);
  });

  // What you will see (2): value, unit, run, settings with sources, unmodelled effects, log and errors.
  await step("read_provenance_on_the_parameter", "none", async () => {
    await linked.getByText(`${first.observables.pressure_drop_pa} Pa`, { exact: true }).waitFor();
    assert((await linkStatus.innerText()).trim() === "aggiornato", "the new link is not current");
    const text = await linked.innerText();
    for (const expected of ["unvalidated", `simulazione CFD ${first.run_id.slice(0, 8)}`, "Errori registrati: nessuno", "not checked"]) {
      assert(text.includes(expected), `the parameter does not show "${expected}"`);
    }
    const effects = await linked.getByRole("list", { name: "Effetti non modellati" }).locator("li").allInnerTexts();
    assert(effects.length === bound.skipped_effects.length && effects.length > 0, `effects shown ${effects.length}`);
    await view("linked-parameter", linked);
    const settings = await openFold("Impostazioni del run e loro fonte");
    const velocity = settings.getByRole("listitem").filter({ hasText: /^inlet_velocity_m_s:/ });
    await velocity.filter({ hasText: `inlet_velocity_m_s: ${FIRST_VELOCITY} m/s · fonte user` }).waitFor();
    await view("run-settings-and-sources", settings);
    const gates = await openFold("Controlli di idoneità registrati");
    assert(!(await gates.getByText(/non superato/).count()), "a gate is shown as failed on a bound run");
    await view("recorded-gates", gates);
    const log = await openFold("Log della simulazione");
    await log.getByText(/Time =|simpleFoam/).first().waitFor();
    await view("run-log", log);
    assert(await runButton.isEnabled(), "Run is blocked while the link is current");
    const readinessText = (await readiness.count()) ? await readiness.innerText() : "no warnings";
    return { value_si: bound.value_si, unit: bound.unit, binding_digest: bound.binding_digest, readiness: readinessText };
  });

  await step("follow_the_link_and_change_a_setting", "none", async () => {
    await linked.getByRole("link", { name: "Apri la simulazione in Design → CFD → Physics", exact: true }).click();
    const evidenceBox = physicsRunsRegion.locator("details[aria-label='Generic CFD run evidence']");
    await evidenceBox.getByText(`Evidence of run ${first.run_id.slice(0, 8)}`).first().waitFor({ timeout: 60_000 });
    await view("design-physics-opened-on-the-run", page.getByRole("table", { name: "Generic CFD flow and heat runs" }));
    await evidenceBox.getByRole("button", { name: "Edit & Rerun", exact: true }).click();
    await settingControl("Inlet boundary", "inlet_velocity_m_s").fill(SECOND_VELOCITY);
    await savePhysics();
    await view("design-setting-changed", settingControl("Inlet boundary", "inlet_velocity_m_s"));
  });

  // What you will see (3): stale with its reason, not used by Process.
  await step("parameter_is_stale_and_solve_is_blocked", "none", async () => {
    await openProcess();
    await selectValve();
    await linked.waitFor();
    assert((await linkStatus.innerText()).trim() === "non aggiornato", `status ${await linkStatus.innerText()}`);
    await linked.getByText("Il calcolo di Process non usa questo valore.").waitFor();
    const state = await projection();
    const now = state.cfd_bindings[0];
    assert(now.stale_reasons.includes("setup_changed") && now.binding_digest === bound.binding_digest, JSON.stringify(now.stale_reasons));
    await linked.getByText(/^Motivo: /).waitFor();
    await linked.getByText(`${bound.value_si} Pa`, { exact: true }).waitFor();
    await blockedRunButton.waitFor();
    await page.getByRole("list").getByText(/The CFD component changed/).last().waitFor();
    await view("stale-parameter", linked);
    await view("solve-blocked", toolbar);
    return { stale_reasons: now.stale_reasons, reason_shown: await linked.getByText(/^Motivo: /).innerText(), readiness: await blockedRunButton.innerText() };
  });

  let second;
  await step("rerun_in_design", "real", async () => {
    await openDesign();
    await stages.getByRole("button", { name: "Modello 3D", exact: true }).click();
    await stages.getByRole("button", { name: "Fluido", exact: true }).click();
    await openComponent();
    await tree.getByRole("treeitem", { name: /^Fisica\b/ }).click();
    second = await runFlow();
    assert(second.observables.pressure_drop_pa !== first.observables.pressure_drop_pa, "the rerun gave the same pressure drop");
    return { run_id: second.run_id, pressure_drop_pa: second.observables.pressure_drop_pa };
  });

  await step("rebind_the_newer_run", "none", async () => {
    await openProcess();
    await selectValve();
    const rebind = linked.getByRole("button", { name: "Ricollega a questa simulazione", exact: true });
    await rebind.waitFor();
    await linked.getByText(new RegExp(`più recente: ${second.run_id.slice(0, 8)}`)).waitFor();
    const before = await projection();
    assert(before.cfd_bindings[0].binding_digest === bound.binding_digest, "the link changed without a rebind");
    await view("newer-run-notice", linked);
    await rebind.click();
    await linked.getByText(`${second.observables.pressure_drop_pa} Pa`, { exact: true }).waitFor();
    assert((await linkStatus.innerText()).trim() === "aggiornato", "the rebound link is not current");
    const after = (await projection()).cfd_bindings[0];
    assert(after.supersedes === bound.binding_digest && after.run_id === second.run_id, JSON.stringify(after));
    assert(await runButton.isEnabled(), "Run is still blocked after the rebind");
    await view("rebound-parameter", linked);
  });

  // The Design component of the Valve repeats the parameter: it says where the number comes from.
  await step("design_parameters_name_the_source", "none", async () => {
    await deepenValve();
    await tree.getByRole("treeitem", { name: /^Parametri\b/ }).click();
    const note = page.getByText(`Risultato CFD, simulazione ${second.run_id.slice(0, 8)} · unvalidated · aggiornato`);
    await note.waitFor();
    await view("design-parameters-source", note);
  });

  // The currency shown on Parameters follows a CFD change made on the same page. The linked run must belong to the
  // unit-linked component itself: switching between two components would read again for another reason.
  let own;
  await step("link_a_run_of_the_valve_component", "real", async () => {
    const valve = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find((item) => item.source_unit_id);
    assert(valve, "Deepen in Design left no unit-linked component");
    ids.component = valve.id;
    await tree.getByRole("treeitem", { name: /^Geometria\b/ }).click();
    await attachCandidate();
    await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
    await meshBody();
    await tree.getByRole("treeitem", { name: /^Fisica\b/ }).click();
    own = await solveLaminar();
    await openProcess();
    await selectValve();
    await linked.getByRole("button", { name: "Ricollega a un'altra simulazione", exact: true }).click();
    await linked.getByRole("button", { name: `Collega la simulazione ${own.run_id.slice(0, 8)}`, exact: true }).click();
    await linked.getByText(`${own.observables.pressure_drop_pa} Pa`, { exact: true }).waitFor();
    return { component_id: valve.id, run_id: own.run_id };
  });

  await step("design_parameters_follow_a_change_in_physics", "none", async () => {
    const note = (status) => page.getByText(`Risultato CFD, simulazione ${own.run_id.slice(0, 8)} · unvalidated · ${status}`);
    await deepenValve();
    await tree.getByRole("treeitem", { name: /^Parametri\b/ }).click();
    await note("aggiornato").waitFor();
    await page.evaluate(() => { window.walkNotReloaded = true; });
    await tree.getByRole("treeitem", { name: /^Fisica\b/ }).click();
    await settingControl("Inlet boundary", "inlet_velocity_m_s").fill(SECOND_VELOCITY);
    await savePhysics();
    await tree.getByRole("treeitem", { name: /^Parametri\b/ }).click();
    await note("non aggiornato").waitFor();
    assert(!(await note("aggiornato").count()), "Parameters still claim the stale link is current");
    assert(await page.evaluate(() => window.walkNotReloaded === true), "the page was reloaded during the check");
    await view("design-parameters-stale-without-reload", note("non aggiornato"));
  });

  // A followed link is used once: the version chosen next in the selector stays active.
  await step("the_next_version_choice_wins_over_the_followed_link", "none", async () => {
    const selector = page.getByLabel("Project version", { exact: true });
    const versionSet = () => get(`/workspaces/${ids.project}/design-versions`);
    const activeIs = async (id) => {
      for (let i = 0; i < 40 && (await versionSet()).active_version_id !== id; i++) await delay(250);
      assert((await versionSet()).active_version_id === id, `version ${id} is not the active one`);
    };
    await page.locator("summary", { hasText: /^Versioni$/ }).click();
    await page.getByLabel("New version (forks the current version)").fill("Walk 505 B");
    await page.getByRole("button", { name: "Fork version", exact: true }).click();
    let fork;
    for (let i = 0; i < 40 && !fork; i++) {
      fork = (await versionSet()).versions.find((item) => item.label === "Walk 505 B");
      if (!fork) await delay(250);
    }
    assert(fork, "the forked version is not listed");
    await activeIs(fork.id);
    await selector.selectOption(`version:${ids.version}`);
    await activeIs(ids.version);
    await openProcess();
    await selectValve();
    await linked.getByRole("link", { name: "Apri la simulazione in Design → CFD → Physics", exact: true }).click();
    await page.waitForURL((url) => url.searchParams.get("node") === "physics" && !url.searchParams.has("version"));
    await selector.selectOption(`version:${fork.id}`);
    await activeIs(fork.id);
    await delay(3000);
    assert((await versionSet()).active_version_id === fork.id, "the followed link took the version back");
    assert((await selector.inputValue()) === `version:${fork.id}`, "the selector left the chosen version");
    assert(!new URL(page.url()).searchParams.has("version"), `the address names a version again: ${page.url()}`);
    await view("chosen-version-stays-after-the-link", selector);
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
