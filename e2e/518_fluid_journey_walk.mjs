#!/usr/bin/env node
// Spec 518: clean-profile Chromium walk of the unified freeform Fluid journey from `/`,
// using visible controls only (no seeding).
//
// Manages its own isolated temporary data root and restartable uvicorn backend process (port 8518;
// 8000 is refused) so it can exercise browser-visible backend SIGKILL/restart during a live flow
// without modifying shared e2e/single_body_cfd_common.mjs.
//
// Usage (run by coordinator with built frontend and OpenFOAM v2412 tools):
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/518_fluid_journey_walk.mjs <evidence-dir>
//   # or JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
//
// Env: JARVISOS_PROOF_PORT (8518; 8000 is refused), JARVISOS_PROOF_REGISTRY, JARVISOS_PROOF_CFD_ENV,
//      JARVISOS_PROOF_PYTHON, PLAYWRIGHT_MODULE.
import { createHash } from "node:crypto";
import { openSync, readdirSync, readFileSync, readlinkSync, statSync } from "node:fs";
import { copyFile, cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import { assert } from "./single_body_cfd_common.mjs";

const PROJECT = "Spec 518 Fluid Journey Proof";
const COMPONENT = "Annular duct";
const ENCLOSURE = { outer_d_mm: "200", wall_t_mm: "60", length_mm: "200" };
const BODY = { outer_d_mm: "20", wall_t_mm: "2", length_mm: "100" };
const BODY_PLACEMENT = ["50", "0", "70", "0"];
const CHANGED_LENGTH = "250";
const MESH_BLOCKS = "16 16 16";
const MEMORY_MB = 2048;
const FIRST_END_TIME = "30";
const RERUN_END_TIME = "40";
const KILL_RUN_END_TIME = "500";
const PARALLEL_PROCESSORS = 2;
const RUN_TIMEOUT_MS = 10 * 60_000;

if (process.argv.includes("--help")) {
  console.log(
    "JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/518_fluid_journey_walk.mjs <evidence-dir> [<data-root-copy>]",
  );
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backendDir = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backendDir, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8518);
assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");
assert(process.argv[2], "usage: 518_fluid_journey_walk.mjs <evidence-dir> [<data-root-copy>]");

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
    { cwd: backendDir, env: { ...process.env, PYTHONPATH: backendDir }, encoding: "utf8" },
  );
  assert(built.status === 0, `operator registry build failed: ${built.stderr}`);
}

const base = `http://127.0.0.1:${port}`;
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();
const summary = {
  spec: "518",
  title: "Unified freeform Fluid journey: single start, tolerance policy, transient omission, stop, live telemetry, automatic comparison, post-process currency, backend kill/restart, staleness, legacy deep links",
  evidence_dir: evidence,
  head,
  worktree_dirty: Boolean(dirty),
  browser: null,
  started_at: new Date().toISOString(),
  data_root: process.argv[3] ? "temporary copy of the given data root" : "fresh temporary JARVISOS_DATA_ROOT",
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

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-518-proof-"));
if (process.argv[3]) await cp(resolve(process.argv[3]), dataRoot, { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
const env = {
  ...process.env,
  PYTHONPATH: backendDir,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVISOS_BLUECAD_TOOL_REGISTRY: registry,
  LANG: "C.UTF-8",
  LC_ALL: "C.UTF-8",
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
};
const init = spawnSync(python, ["-c", "from app.core.database import initialize_database; initialize_database()"], {
  cwd: backendDir,
  env,
  encoding: "utf8",
});
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);

const logFd = openSync(join(evidence, "backend.log"), "a");
let server = null;
const waitHealthy = async () => {
  for (let i = 0; ; i++) {
    assert(server && server.exitCode === null, "backend exited prematurely; see backend.log");
    try {
      if ((await fetch(`${base}/health`)).ok) return;
    } catch {
      /* starting */
    }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }
};
const startBackend = async () => {
  server = spawn(
    python,
    ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
    { cwd: backendDir, env, stdio: ["ignore", logFd, logFd] },
  );
  await waitHealthy();
};
const killAndRestartBackend = async () => {
  assert(server && server.exitCode === null, "expected live backend before SIGKILL");
  const killed = server;
  killed.kill("SIGKILL");
  for (let i = 0; i < 40 && killed.exitCode === null; i++) await delay(100);
  await delay(500);
  await startBackend();
};

const get = async (path) => {
  const response = await fetch(`${base}${path}`);
  const body = await response.text();
  assert(response.ok, `GET ${path} -> ${response.status}: ${body.slice(0, 300)}`);
  return body ? JSON.parse(body) : null;
};

const hasResidualTargetKey = (obj) =>
  Boolean(obj && typeof obj === "object" && Object.prototype.hasOwnProperty.call(obj, "residual_target"));

const findRunDir = (baseDir, runId) => {
  const stack = [baseDir];
  while (stack.length) {
    const dir = stack.pop();
    let entries = [];
    try {
      entries = readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      if (!entry.isDirectory()) continue;
      const full = join(dir, entry.name);
      if (entry.name === runId) {
        try {
          statSync(join(full, "run.json"));
          return full;
        } catch {
          try {
            statSync(join(full, "run.lock"));
            return full;
          } catch {
            /* keep scanning */
          }
        }
      }
      stack.push(full);
    }
  }
  return null;
};

const inspectRunProcesses = (runDir, runId, excludePids) => {
  const lockPath = join(runDir, "run.lock");
  let lockStat = null;
  try {
    lockStat = statSync(lockPath);
  } catch {
    lockStat = null;
  }
  const found = [];
  let procEntries = [];
  try {
    procEntries = readdirSync("/proc");
  } catch {
    return found;
  }
  for (const name of procEntries) {
    if (!/^\d+$/.test(name)) continue;
    const pid = Number(name);
    if (excludePids.has(pid)) continue;
    let cmdline = "";
    let cwd = "";
    try {
      cmdline = readFileSync(`/proc/${pid}/cmdline`, "utf8").replace(/\0/g, " ").trim();
    } catch {
      continue;
    }
    try {
      cwd = readlinkSync(`/proc/${pid}/cwd`);
    } catch {
      cwd = "";
    }
    let lockHolder = false;
    if (lockStat) {
      let fds = [];
      try {
        fds = readdirSync(`/proc/${pid}/fd`);
      } catch {
        fds = [];
      }
      for (const fd of fds) {
        try {
          const fdStat = statSync(`/proc/${pid}/fd/${fd}`);
          if (fdStat.dev !== lockStat.dev || fdStat.ino !== lockStat.ino) continue;
          const fdinfo = readFileSync(`/proc/${pid}/fdinfo/${fd}`, "utf8");
          if (fdinfo.split("\n").some((line) => line.startsWith("lock:") && line.includes(" FLOCK "))) {
            lockHolder = true;
            break;
          }
        } catch {
          /* fd closed or inaccessible */
        }
      }
    }
    const matchedRef = cmdline.includes(runId) || cmdline.includes(runDir) || cwd.startsWith(runDir);
    if (lockHolder || matchedRef) {
      found.push({ pid, lockHolder, matchedRef, cmdline: cmdline.slice(0, 200) });
    }
  }
  return found;
};

const canAcquireExclusiveFlock = (lockPath) => {
  const probe = spawnSync(
    python,
    [
      "-c",
      "import fcntl, os, sys; fd=os.open(sys.argv[1], os.O_RDONLY); fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); os.close(fd)",
      lockPath,
    ],
    { encoding: "utf8" },
  );
  return probe.status === 0;
};

const formatSourcedValueForWalk = (value) =>
  Array.isArray(value) ? value.join(" ") : typeof value === "object" && value !== null ? JSON.stringify(value) : String(value);

let browser;
let context;
let failure = null;

try {
  await startBackend();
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

  let ids = {};
  const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;

  const primaryNav = page.getByRole("navigation", { name: /Primary|Principale/ });
  const stages = page.getByRole("navigation", { name: "Sezioni del progetto" });
  const tree = page.getByRole("tree", { name: "Component model tree" });
  const featureInspector = page.getByRole("region", { name: "Feature sequence" });
  const lineage = page.getByLabel("Geometry lineage");
  const journey = page.getByLabel("Percorso Fluido su forma libera");
  const statusBanner = journey.getByRole("region", { name: "Stato della prova" });
  const originBanner = journey.getByRole("region", { name: "Impostazioni esatte della prova di origine" });
  const compareGrid = page.getByLabel("Confronto campi CFD 3D affiancati");

  const openDesign = async () => {
    const link = primaryNav.getByRole("link", { name: "Design", exact: true });
    if (await link.count()) await link.click();
  };
  const openModelStage = async (label) => {
    await stages.getByRole("button", { name: "Modello 3D", exact: true }).click();
    await stages.getByRole("button", { name: label, exact: true }).click();
  };
  const waitRenderFrames = () =>
    page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));

  const waitSequenceIdle = async (requestId) => {
    const deadline = Date.now() + RUN_TIMEOUT_MS;
    while (Date.now() < deadline) {
      const state = await get(`${compPath()}/fluid-starts/latest?request_id=${encodeURIComponent(requestId)}`);
      if (state && !state.active) return state;
      await delay(1000);
    }
    throw new Error(`fluid sequence ${requestId} timed out`);
  };

  const waitFlowRunning = async (requestId) => {
    const deadline = Date.now() + RUN_TIMEOUT_MS;
    while (Date.now() < deadline) {
      const state = await get(`${compPath()}/fluid-starts/latest?request_id=${encodeURIComponent(requestId)}`);
      if (state && state.flow_run_id && state.flow_state === "running") return state;
      if (state && !state.active) {
        throw new Error(`expected running flow before backend kill, got terminal state: ${JSON.stringify(state)}`);
      }
      await delay(500);
    }
    throw new Error(`flow ${requestId} never reached running state`);
  };

  // 1. Clean profile at `/` -> create workspace -> open Design via visible controls.
  await step("create_workspace_and_open_design_from_root", async () => {
    await page.context().addInitScript(() => {
      if (!("__proofInitialStorage" in window)) {
        window.__proofInitialStorage = [localStorage.length, sessionStorage.length];
      }
    });
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    const storageCounts = await page.evaluate(() => window.__proofInitialStorage);
    assert(storageCounts[0] === 0 && storageCounts[1] === 0, `expected clean storage on arrival, got ${storageCounts}`);
    await page.getByLabel("Workspace name").fill(PROJECT);
    await page.getByRole("button", { name: "Create workspace", exact: true }).click();
    await primaryNav.waitFor();
    await openDesign();
    const projects = await get("/workspaces");
    const project = projects.find((item) => item.name === PROJECT);
    assert(project && projects.length === 1, "expected exactly the UI-created workspace");
    const versions = await get(`/workspaces/${project.id}/design-versions`);
    ids = { project: project.id, version: versions.active_version_id };
    await shot("01-design-from-root");
    return { project_id: ids.project, version_id: ids.version };
  });

  // 2. Build two-body freeform CAD geometry (enclosure + internal obstacle).
  await step("build_two_solid_cad_geometry", async () => {
    await openModelStage("Geometria");
    await page.getByLabel("Aggiungi un componente").fill(COMPONENT);
    await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Aggiungi", exact: true }).click();
    await tree.getByRole("treeitem", { name: new RegExp(`^${COMPONENT}\\b`) }).click();
    const geomNode = tree.getByRole("treeitem", { name: /^Geometria\b/ });
    if (await geomNode.count()) await geomNode.first().click();
    await featureInspector.waitFor();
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
    await page.getByText("Apro la geometria…").waitFor({ state: "hidden", timeout: 120_000 });
    await waitRenderFrames();
    const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
      (item) => item.name === COMPONENT,
    );
    assert(component, "created component missing");
    ids.component = component.id;
    await shot("02-cad-two-solids");
    return { component_id: component.id };
  });

  // 3. Open Fluido directly, check residual_target policy & restore edit after round-trip, map mesh.
  const getSettingSource = async (inputLabel) => {
    const row = journey.locator("tr").filter({ has: journey.getByLabel(inputLabel, { exact: true }) }).first();
    return (await row.locator("td").last().innerText()).trim();
  };
  let enclosurePlanes = [];
  let sawEstimatingDuringMesh = false;
  await step("open_fluid_and_check_residual_target_policy", async () => {
    await openModelStage("Fluido");
    await journey.waitFor({ timeout: 60_000 });

    const tolInput = journey.getByLabel("Numerics: residual_target", { exact: true });
    await tolInput.waitFor({ timeout: 30_000 });
    const initialTol = await tolInput.inputValue();
    assert(initialTol === "0.0001", `expected prefilled residual_target 0.0001, got ${initialTol}`);
    const journeyText = await journey.innerText();
    assert(journeyText.includes("valore suggerito"), "residual_target default should be labelled valore suggerito");

    await tolInput.fill("0.00005");
    assert(/^user\b/.test(await getSettingSource("Numerics: residual_target")), "expected residual_target source to become user after edit");
    await journey.getByLabel("Numerics: endTime", { exact: true }).fill(FIRST_END_TIME);

    // Switch to twoPhaseEulerFoam -> residual_target hidden with reason
    const solverSelect = journey.getByLabel("Solver: solver_mode", { exact: true });
    await solverSelect.selectOption("twoPhaseEulerFoam");
    await journey.getByText(/Non applicabile a twoPhaseEulerFoam/).waitFor({ timeout: 10_000 });
    assert((await tolInput.count()) === 0, "residual_target input must be hidden for twoPhaseEulerFoam");
    await shot("03-twophase-residual-inapplicable");

    // Return to steady in same open form -> prior edit and source restored
    await solverSelect.selectOption("simpleFoam");
    await tolInput.waitFor({ timeout: 10_000 });
    assert((await tolInput.inputValue()) === "0.00005", "expected restored residual_target 0.00005");
    assert(/^user\b/.test(await getSettingSource("Numerics: residual_target")), "expected restored residual_target source user");

    // Map enclosure end faces from the UI Centre column (no GET /cfd-mesh/faces call) + native mesh settings
    await journey.locator("summary", { hasText: "Mesh e mappatura facce" }).click();
    const faceTable = journey.getByRole("table", { name: "Ruoli facce mesh" });
    await faceTable.waitFor({ timeout: 15_000 });
    const uiRows = await faceTable.locator("tbody tr").evaluateAll((trs) =>
      trs.map((tr) => {
        const tds = Array.from(tr.querySelectorAll("td"));
        const select = tr.querySelector("select");
        const aria = select?.getAttribute("aria-label") ?? "";
        const idMatch = aria.match(/^Fluid role of face (.+)$/);
        return {
          id: idMatch ? idMatch[1] : (tds[0]?.getAttribute("title") ?? ""),
          part: (tds[1]?.textContent ?? "").trim(),
          type: (tds[2]?.textContent ?? "").trim(),
          centreText: (tds[4]?.textContent ?? "").trim(),
        };
      }),
    );
    const solidIds = new Set(uiRows.map((row) => row.part));
    assert(solidIds.size === 2, `expected 2 solids in UI face table, found ${[...solidIds].join(", ")}`);
    const parseCentre = (text) => {
      const match = text.trim().match(/^(.+?)\s+([a-zA-Z]+)$/);
      assert(match, `unexpected Centre cell format: ${text}`);
      const coords = match[1].split(",").map((s) => Number(s.trim()));
      assert(coords.length === 3 && coords.every(Number.isFinite), `invalid Centre coordinates: ${text}`);
      return { center: coords, unit: match[2] };
    };
    const planes = uiRows
      .filter((row) => row.part === "tube_run_1" && /plane/i.test(row.type))
      .map((row) => ({ ...row, ...parseCentre(row.centreText) }))
      .sort((a, b) => a.center[0] - b.center[0]);
    assert(planes.length === 2, `expected 2 enclosure end faces in UI Centre column, found ${planes.length}`);
    enclosurePlanes = planes;
    await journey.getByLabel(`Fluid role of face ${planes[0].id}`, { exact: true }).selectOption({ label: "Inlet" });
    await journey.getByLabel(`Fluid role of face ${planes[1].id}`, { exact: true }).selectOption({ label: "Outlet" });
    await journey.getByLabel("Impostazioni mesh: blocks", { exact: true }).fill(MESH_BLOCKS);
    await journey.getByLabel("Limiti esecuzione mesh: memory_bytes", { exact: true }).fill(String(MEMORY_MB * 1024 * 1024));
    await shot("04-fluid-ready-to-start");
  });

  // 4. Submit twoPhaseEulerFoam, verify BOTH submitted and saved payloads omit residual_target key & source,
  //    observe "sto stimando" during meshing, wait for flow to run, verify keep-last is NOT offered, and hard Stop.
  await step("transient_payload_omits_residual_target_and_hard_stop", async () => {
    const solverSelect = journey.getByLabel("Solver: solver_mode", { exact: true });
    await solverSelect.selectOption("twoPhaseEulerFoam");
    await journey.getByText(/Non applicabile a twoPhaseEulerFoam/).waitFor({ timeout: 10_000 });

    let sentBody = null;
    const onRequest = (req) => {
      if (req.method() === "POST" && req.url().endsWith("/fluid-starts")) {
        try { sentBody = JSON.parse(req.postData() ?? "{}"); } catch { /* ignore */ }
      }
    };
    page.on("request", onRequest);
    try {
      const startResp = page.waitForResponse(
        (res) => res.request().method() === "POST" && res.url().endsWith("/fluid-starts"),
        { timeout: 30_000 },
      );
      await journey.getByRole("button", { name: "Avvia la prova", exact: true }).click();
      const started = await (await startResp).json();

      assert(sentBody && sentBody.flow, "transient fluid-starts POST missing flow payload");
      assert(!hasResidualTargetKey(sentBody.flow.values), "submitted transient values must omit residual_target");
      assert(!hasResidualTargetKey(sentBody.flow.sources), "submitted transient sources must omit residual_target");

      const savedState = await get(`${compPath()}/fluid-starts/latest?request_id=${encodeURIComponent(started.request_id)}`);
      assert(savedState && savedState.requested?.flow, "saved transient state missing requested.flow");
      assert(!hasResidualTargetKey(savedState.requested.flow.values), "saved transient requested.flow.values must omit residual_target");
      assert(!hasResidualTargetKey(savedState.requested.flow.sources), "saved transient requested.flow.sources must omit residual_target");

      await statusBanner.waitFor({ timeout: 15_000 });
      const flowDeadline = Date.now() + RUN_TIMEOUT_MS;
      let runningState = null;
      while (Date.now() < flowDeadline) {
        const text = await statusBanner.innerText().catch(() => "");
        if (/Tempo rimasto:\s*sto stimando/.test(text) && /Fase:\s*mesh\b/.test(text)) {
          sawEstimatingDuringMesh = true;
        }
        const cur = await get(`${compPath()}/fluid-starts/latest?request_id=${encodeURIComponent(started.request_id)}`);
        if (cur && cur.flow_run_id && cur.flow_state === "running") {
          runningState = cur;
          break;
        }
        if (cur && !cur.active) {
          throw new Error(`expected twoPhaseEulerFoam to enter running flow before Stop, got: ${JSON.stringify(cur)}`);
        }
        await delay(200);
      }
      assert(runningState && runningState.flow_run_id, "twoPhaseEulerFoam never reached running flow state");
      await statusBanner.getByText(/Fase:\s*flow\b/).waitFor({ timeout: 10_000 });
      assert(
        (await statusBanner.getByRole("button", { name: "Ferma e tieni l'ultimo stato", exact: true }).count()) === 0,
        "twoPhaseEulerFoam must not offer keep-last stop",
      );
      const stopBtn = statusBanner.getByRole("button", { name: "Ferma", exact: true });
      await stopBtn.waitFor({ state: "visible", timeout: 10_000 });
      assert(await stopBtn.isEnabled(), "expected hard Stop button to be enabled for active twoPhaseEulerFoam flow");
      await stopBtn.click();
      await shot("05-twophase-hard-stop");
      const ended = await waitSequenceIdle(started.request_id);
      assert(ended.flow_run_id, `expected twoPhaseEulerFoam flow_run_id after stopping running flow, got ${JSON.stringify(ended)}`);
      assert(
        ended.flow_state === "stopped",
        `expected stopped transient flow state after clicking Stop, got ${JSON.stringify(ended)}`,
      );
      const flowRecord = await get(`${compPath()}/generic-cfd-runs/${encodeURIComponent(ended.flow_run_id)}`);
      assert(!hasResidualTargetKey(flowRecord.settings?.values), "saved flow run values must omit residual_target");
      assert(!hasResidualTargetKey(flowRecord.settings?.sources), "saved flow run sources must omit residual_target");

      // Return to simpleFoam -> prior residual_target edit AND source restored
      await solverSelect.selectOption("simpleFoam");
      const tolInput = journey.getByLabel("Numerics: residual_target", { exact: true });
      await tolInput.waitFor({ timeout: 10_000 });
      assert((await tolInput.inputValue()) === "0.00005", "expected restored residual_target 0.00005 after transient check");
      const restoredSource = await getSettingSource("Numerics: residual_target");
      assert(/^user\b/.test(restoredSource), `expected restored residual_target source user after transient check, got ${restoredSource}`);
      return {
        transient_request_id: started.request_id,
        stopped_flow_run_id: ended.flow_run_id,
        stopped_step: "flow",
        terminal_state: ended.flow_state,
        sawEstimatingDuringMesh,
      };
    } finally {
      page.off("request", onRequest);
    }
  });

  // 5. One coordinated steady start -> observe live stage, residuals, elapsed, ETA, logs, stop/keep-last buttons -> finish.
  let firstRunId;
  await step("single_start_live_progress_residuals_logs_and_finish", async () => {
    let sentBody = null;
    const onRequest = (req) => {
      if (req.method() === "POST" && req.url().endsWith("/fluid-starts")) {
        try { sentBody = JSON.parse(req.postData() ?? "{}"); } catch { /* ignore */ }
      }
    };
    page.on("request", onRequest);
    try {
      await journey.getByRole("button", { name: "Avvia la prova", exact: true }).click();
      await statusBanner.waitFor({ timeout: 30_000 });
      assert(sentBody && sentBody.request_id, "fluid-starts POST must include request_id");
      assert(sentBody.flow?.values?.residual_target === 0.00005, "submitted steady payload must include edited residual_target");
      assert(sentBody.flow?.sources?.residual_target === "user", "submitted steady payload must include user source for residual_target");

      // Observe live elapsed, numeric ETA (not just "sto stimando"), residuals, live logs, and steady stop/keep-last buttons while running.
      let sawResiduals = false;
      let sawLogs = false;
      let sawElapsed = false;
      let sawEstimating = false;
      let sawEta = false;
      let sawSteadyHardStop = false;
      let sawSteadyKeepLast = false;
      const deadline = Date.now() + RUN_TIMEOUT_MS;
      while (Date.now() < deadline) {
        const text = await statusBanner.innerText().catch(() => "");
        if (/Passati:\s*\d+\s*(?:s|min|h)\b/.test(text)) sawElapsed = true;
        if (/Tempo rimasto:\s*sto stimando/.test(text)) {
          sawEstimating = true;
          if (/Fase:\s*mesh\b/.test(text)) sawEstimatingDuringMesh = true;
        }
        if (/Tempo rimasto:\s*\d+\s*(?:s|min|h)\b/.test(text)) sawEta = true;
        if (/Iterazione\s+\d+/.test(text)) sawResiduals = true;
        if (/Fase:\s*flow\b/.test(text)) {
          const hardStopBtn = statusBanner.getByRole("button", { name: "Ferma", exact: true });
          const keepLastBtn = statusBanner.getByRole("button", { name: "Ferma e tieni l'ultimo stato", exact: true });
          if ((await hardStopBtn.count()) && (await hardStopBtn.isEnabled())) sawSteadyHardStop = true;
          if ((await keepLastBtn.count()) && (await keepLastBtn.isEnabled())) sawSteadyKeepLast = true;
        }
        if (await statusBanner.locator("pre.fluid-journey__log").count()) sawLogs = true;
        const state = await get(`${compPath()}/fluid-starts/latest?request_id=${encodeURIComponent(sentBody.request_id)}`);
        if (state && !state.active) {
          assert(state.flow_state === "finished", `expected finished flow, got ${JSON.stringify(state)}`);
          firstRunId = state.flow_run_id;
          break;
        }
        await delay(200);
      }
      assert(firstRunId, "first steady run did not finish before timeout");
      assert(sawElapsed, "never observed live elapsed duration during steady run");
      assert(sawEstimating, "never observed 'Tempo rimasto: sto stimando' before numeric ETA became available");
      assert(sawEstimatingDuringMesh, "never observed 'Tempo rimasto: sto stimando' during meshing");
      assert(sawSteadyHardStop, "never observed enabled 'Ferma' button during running steady flow");
      assert(sawSteadyKeepLast, "never observed enabled 'Ferma e tieni l'ultimo stato' button during running steady flow");
      assert(sawResiduals, "never observed live residual iteration updates during steady run");
      assert(sawEta, "never observed a computed numeric ETA (only 'sto stimando' or missing)");
      assert(sawLogs, "never observed live solver logs during steady run");
      await shot("06-first-run-finished");
      await page.reload();
      await journey.waitFor({ timeout: 30_000 });
      return {
        first_run_id: firstRunId,
        request_id: sentBody.request_id,
        sawElapsed,
        sawEstimating,
        sawEstimatingDuringMesh,
        sawSteadyHardStop,
        sawSteadyKeepLast,
        sawEta,
        sawResiduals,
        sawLogs,
      };
    } finally {
      page.off("request", onRequest);
    }
  });

  // 6. Edit & rerun -> verify exact settings (flow + mesh + post-process) shown before editing,
  //    wait for UI polling to finish, and assert side-by-side comparison opens AUTOMATICALLY (no manual goto!).
  let secondRunId;
  await step("edit_rerun_and_automatic_side_by_side_comparison", async () => {
    const rerunBtn = page.getByRole("button", { name: "Modifica e rilancia", exact: true }).first();
    await rerunBtn.waitFor({ timeout: 30_000 });
    await rerunBtn.click();

    const firstFlow = await get(`${compPath()}/generic-cfd-runs/${encodeURIComponent(firstRunId)}`);
    const firstMesh = await get(`${compPath()}/cfd-mesh-runs/${encodeURIComponent(firstFlow.mesh_run_id)}`);

    await originBanner.waitFor({ timeout: 30_000 });
    const originDetails = originBanner.locator("details");
    if ((await originDetails.getAttribute("open")) === null) {
      await originDetails.locator("summary").click();
    }
    const originText = await originBanner.innerText();
    assert(
      originText.includes("Flusso:") && originText.includes("Mesh") && originText.includes("Post-processo 3D:"),
      `origin settings summary incomplete: ${originText}`,
    );
    assert(
      originText.includes(`endTime=${FIRST_END_TIME} (${firstFlow.settings?.sources?.endTime ?? "default"})`),
      `origin summary missing exact endTime value/source: ${originText}`,
    );
    assert(
      originText.includes(`residual_target=0.00005 (${firstFlow.settings?.sources?.residual_target ?? "default"})`),
      `origin summary missing exact residual_target value/source: ${originText}`,
    );
    assert(
      originText.includes(`solver_mode=${firstFlow.settings?.values?.solver_mode} (${firstFlow.settings?.sources?.solver_mode ?? "default"})`),
      `origin summary missing exact solver_mode value/source: ${originText}`,
    );
    assert(
      originText.includes(`blocks=${formatSourcedValueForWalk(firstMesh.setup?.settings?.values?.blocks)} (${firstMesh.setup?.settings?.sources?.blocks ?? "default"})`),
      `origin summary missing exact mesh blocks value/source: ${originText}`,
    );
    assert(
      originText.includes(`memory_bytes=${formatSourcedValueForWalk(firstMesh.setup?.limits?.values?.memory_bytes)} (${firstMesh.setup?.limits?.sources?.memory_bytes ?? "default"})`),
      `origin summary missing exact mesh memory_bytes value/source: ${originText}`,
    );
    assert(
      originText.includes(`inlet (${firstMesh.setup?.mapping?.inlet?.name})`) && originText.includes(`outlet (${firstMesh.setup?.mapping?.outlet?.name})`),
      `origin summary missing mesh patch mapping: ${originText}`,
    );
    const originPpValues = Object.entries(firstFlow.postprocess_settings?.values ?? {});
    if (originPpValues.length === 0) {
      assert(originText.includes("tutti i valori di default"), `origin summary missing default post-process note: ${originText}`);
    } else {
      for (const [key, val] of originPpValues) {
        const src = firstFlow.postprocess_settings?.sources?.[key] ?? "default";
        if (typeof val !== "object") {
          assert(originText.includes(`${key}=${val} (${src})`), `origin summary missing post-process ${key}=${val} (${src}): ${originText}`);
        } else {
          assert(originText.includes(`${key}=`) && originText.includes(`(${src})`), `origin summary missing post-process ${key} (${src}): ${originText}`);
        }
      }
    }
    assert((await journey.getByLabel("Numerics: endTime", { exact: true }).inputValue()) === FIRST_END_TIME, "origin endTime not loaded into form");
    assert((await journey.getByLabel("Numerics: residual_target", { exact: true }).inputValue()) === "0.00005", "origin residual_target not loaded into form");

    await journey.getByLabel("Numerics: endTime", { exact: true }).fill(RERUN_END_TIME);
    const startPromise = page.waitForResponse(
      (res) => res.request().method() === "POST" && res.url().endsWith("/fluid-starts"),
      { timeout: 30_000 },
    );
    await journey.getByRole("button", { name: "Avvia nuova prova", exact: true }).click();
    const started = await (await startPromise).json();
    assert(started.source_run_id === firstRunId, `expected source_run_id ${firstRunId}, got ${started.source_run_id}`);

    // Do NOT navigate manually! Wait for the UI itself to open comparison automatically on completion.
    await compareGrid.waitFor({ timeout: RUN_TIMEOUT_MS });
    const ended = await get(`${compPath()}/fluid-starts/latest?request_id=${encodeURIComponent(started.request_id)}`);
    assert(ended && ended.flow_state === "finished", `expected finished rerun, got ${JSON.stringify(ended)}`);
    secondRunId = ended.flow_run_id;
    const rerunFlow = await get(`${compPath()}/generic-cfd-runs/${encodeURIComponent(secondRunId)}`);
    assert(
      rerunFlow.settings?.values?.residual_target === firstFlow.settings?.values?.residual_target
        && rerunFlow.settings?.sources?.residual_target === firstFlow.settings?.sources?.residual_target,
      `unchanged residual_target value/source drifted on rerun: ${JSON.stringify({ first: firstFlow.settings?.sources?.residual_target, rerun: rerunFlow.settings?.sources?.residual_target })}`,
    );
    const sourceChanges = Object.keys({ ...(firstFlow.settings?.sources ?? {}), ...(rerunFlow.settings?.sources ?? {}) })
      .filter((key) => firstFlow.settings?.sources?.[key] !== rerunFlow.settings?.sources?.[key])
      .map((key) => ({ key, before: firstFlow.settings?.sources?.[key], after: rerunFlow.settings?.sources?.[key] }));
    assert(page.url().includes("compare="), `expected comparison URL parameter set automatically, got ${page.url()}`);

    const scaleText = await page.getByLabel("Scala comune e compatibilità").innerText();
    assert(scaleText.includes("Scala comune") || scaleText.includes("non confrontabile"), `missing scale status: ${scaleText}`);
    const compatText = await page.getByLabel("Compatibilità tra le due prove").innerText();
    assert(compatText.includes("Geometria:") && compatText.includes("Mesh / griglia:"), `missing compatibility details: ${compatText}`);

    // Verify both SpaceCanvas panes render a <canvas> with a loaded 3D field, legend, and working camera sync.
    const paneA = compareGrid.getByLabel(`Prova A: ${secondRunId.slice(0, 8)}`, { exact: true });
    const paneB = compareGrid.getByLabel(`Prova B: ${firstRunId.slice(0, 8)}`, { exact: true });
    for (const [label, pane] of [["Prova A", paneA], ["Prova B", paneB]]) {
      const canvas = pane.locator("canvas");
      await canvas.waitFor({ state: "visible", timeout: 30_000 });
      const box = await canvas.boundingBox();
      assert(box && box.width > 0 && box.height > 0, `${label} canvas has zero size: ${JSON.stringify(box)}`);
      await pane.getByRole("group", { name: "Campo mostrato" }).waitFor({ state: "visible", timeout: 30_000 });
      await pane.getByLabel("Scala dei colori").waitFor({ state: "visible", timeout: 30_000 });
    }
    await waitRenderFrames();
    const paneBCanvas = paneB.locator("canvas");
    const paneBBefore = await paneBCanvas.screenshot();
    await paneA.getByRole("button", { name: "Alto", exact: true }).click();
    await waitRenderFrames();
    await delay(250);
    await waitRenderFrames();
    const paneBAfter = await paneBCanvas.screenshot();
    assert(!paneBBefore.equals(paneBAfter), "camera sync did not update Prova B canvas after clicking Alto preset on Prova A");

    await shot("07-auto-side-by-side-comparison");
    return { second_run_id: secondRunId, url: page.url(), source_changes: sourceChanges, camera_sync_verified: true };
  });

  // 7. Post-process-only edit keeps the solve current (not stale), targets the selected run explicitly,
  //    performs actual resampling, and shows exported field evidence through visible controls.
  await step("postprocess_only_edit_resampling_and_field_evidence", async () => {
    const beforeSetup = await get(`${compPath()}/generic-cfd-postprocess-setup`);
    const fieldsBefore = await get(`${compPath()}/generic-cfd-runs/${encodeURIComponent(secondRunId)}/fields-3d`);
    assert(fieldsBefore && fieldsBefore.status === "available", `expected available fields-3d before resample: ${JSON.stringify(fieldsBefore?.status)}`);
    assert((fieldsBefore.exported_fields ?? []).length > 0, "expected non-empty exported_fields before resample");

    await journey.locator("summary", { hasText: "Post-processo 3D (superfici e piani di taglio)" }).click();
    await compareGrid.waitFor({ timeout: 10_000 });

    // Verify explicit resample target follows the selected primary run (stale relaunch source must not override it).
    const resampleSelect = journey.getByLabel("Prova da ricampionare", { exact: true });
    await resampleSelect.waitFor({ timeout: 10_000 });
    await journey.getByRole("button", { name: `Riesegui post-processo 3D su ${secondRunId}`, exact: true }).waitFor({ timeout: 10_000 });
    assert((await resampleSelect.inputValue()) === secondRunId, `expected resample target ${secondRunId}, got ${await resampleSelect.inputValue()}`);
    await page.locator("#generic-results-run").selectOption(firstRunId);
    await journey.getByRole("button", { name: `Riesegui post-processo 3D su ${firstRunId}`, exact: true }).waitFor({ timeout: 10_000 });
    assert((await resampleSelect.inputValue()) === firstRunId, `expected resample target to follow older run ${firstRunId}, got ${await resampleSelect.inputValue()}`);
    await compareGrid.waitFor({ timeout: 10_000 });
    await page.locator("#generic-results-run").selectOption(secondRunId);
    await journey.getByRole("button", { name: `Riesegui post-processo 3D su ${secondRunId}`, exact: true }).waitFor({ timeout: 10_000 });
    assert((await resampleSelect.inputValue()) === secondRunId, `expected resample target back on ${secondRunId}`);
    await compareGrid.waitFor({ timeout: 10_000 });

    // Add a cutting plane through the midpoint of the duct (in meters) via visible inputs from UI Centre column.
    assert(enclosurePlanes.length === 2, "missing enclosure end faces for cutting plane midpoint");
    const scaleToM = enclosurePlanes[0].unit === "mm" ? 1000 : enclosurePlanes[0].unit === "m" ? 1 : 0;
    assert(scaleToM > 0, `unexpected Centre unit: ${enclosurePlanes[0].unit}`);
    const midPtM = [0, 1, 2].map((axis) => ((enclosurePlanes[0].center[axis] + enclosurePlanes[1].center[axis]) / (2 * scaleToM)).toFixed(4));
    await journey.getByRole("button", { name: "Aggiungi piano", exact: true }).click();
    await journey.getByLabel("Fluid plane 1 name", { exact: true }).fill("mid_x");
    await journey.getByLabel("Fluid plane 1 point x", { exact: true }).fill(midPtM[0]);
    await journey.getByLabel("Fluid plane 1 point y", { exact: true }).fill(midPtM[1]);
    await journey.getByLabel("Fluid plane 1 point z", { exact: true }).fill(midPtM[2]);
    await journey.getByLabel("Fluid plane 1 normal nx", { exact: true }).fill("1");
    await journey.getByLabel("Fluid plane 1 normal ny", { exact: true }).fill("0");
    await journey.getByLabel("Fluid plane 1 normal nz", { exact: true }).fill("0");

    await journey.getByRole("button", { name: "Salva solo post-processo 3D", exact: true }).click();
    await journey.getByText(/non diventa obsoleto/).waitFor({ timeout: 20_000 });
    const afterSetup = await get(`${compPath()}/generic-cfd-postprocess-setup`);
    assert(afterSetup.postprocess_setup_digest !== beforeSetup.postprocess_setup_digest, "expected post-process digest to change");

    const runAfter = await get(`${compPath()}/generic-cfd-runs/${encodeURIComponent(secondRunId)}`);
    const solveStaleReasons = (runAfter.stale_reasons ?? []).filter((r) =>
      ["geometry_changed", "mesh_setup_changed", "setup_changed", "mesh_run_changed"].includes(r),
    );
    assert(solveStaleReasons.length === 0, `post-process-only edit must not stale the solve: ${JSON.stringify(runAfter.stale_reasons)}`);

    // Actually resample secondRunId via the visible explicit target button.
    const resampleRespPromise = page.waitForResponse(
      (res) => res.request().method() === "POST" && res.url().endsWith(`/generic-cfd-runs/${encodeURIComponent(secondRunId)}/postprocess`),
      { timeout: RUN_TIMEOUT_MS },
    );
    await journey.getByRole("button", { name: `Riesegui post-processo 3D su ${secondRunId}`, exact: true }).click();
    const resampleResp = await resampleRespPromise;
    assert(resampleResp.ok(), `expected postprocess 2xx for ${secondRunId}, got ${resampleResp.status()}`);
    await journey.getByText(`Post-processo 3D rieseguito sulla prova ${secondRunId}.`, { exact: true }).waitFor({ timeout: 30_000 });

    // Confirm exported field evidence updated on disk/API for secondRunId only (OpenFOAM prefixes cutting planes with plane_).
    const fieldsAfter = await get(`${compPath()}/generic-cfd-runs/${encodeURIComponent(secondRunId)}/fields-3d`);
    assert(fieldsAfter && fieldsAfter.status === "available", `expected available fields-3d after resample: ${JSON.stringify(fieldsAfter?.status)}`);
    assert(fieldsAfter.postprocess_setup_digest === afterSetup.postprocess_setup_digest, "resampled fields digest does not match saved post-process digest");
    const midPlane = (fieldsAfter.surfaces ?? []).find((s) => s.name === "plane_mid_x");
    assert(midPlane && midPlane.point_count > 0 && midPlane.cell_count > 0, `expected non-empty resampled plane_mid_x, got: ${JSON.stringify(fieldsAfter.surfaces?.map((s) => s.name))}`);
    const firstFieldsAfter = await get(`${compPath()}/generic-cfd-runs/${encodeURIComponent(firstRunId)}/fields-3d`);
    assert(!(firstFieldsAfter.surfaces ?? []).some((s) => s.name === "plane_mid_x"), "older run must not be resampled when secondRunId was targeted");

    // Verify visible exported field evidence through SpaceCanvas & DesignPartView controls (coexisting with journey).
    await compareGrid.waitFor({ timeout: 30_000 });
    const paneA = compareGrid.getByLabel(`Prova A: ${secondRunId.slice(0, 8)}`, { exact: true });
    const paneB = compareGrid.getByLabel(`Prova B: ${firstRunId.slice(0, 8)}`, { exact: true });
    await paneA.getByRole("group", { name: "Superfici e piani di taglio" }).getByRole("button", { name: "piano mid_x", exact: true }).waitFor({ timeout: 30_000 });
    assert(
      (await paneB.getByRole("group", { name: "Superfici e piani di taglio" }).getByRole("button", { name: "piano mid_x", exact: true }).count()) === 0,
      "Pane B (firstRunId) must not show resampled piano mid_x",
    );
    const fieldGroup = paneA.getByRole("group", { name: "Campo mostrato" });
    await fieldGroup.waitFor({ timeout: 15_000 });
    const fieldButtons = await fieldGroup.getByRole("button").allInnerTexts();
    assert(fieldButtons.length >= 2, `expected at least 2 exported field buttons, got ${JSON.stringify(fieldButtons)}`);
    const pressureBtn = fieldGroup.getByRole("button", { name: "Pressione p", exact: true });
    assert((await pressureBtn.count()) === 1, `expected 'Pressione p' button in field group, got ${JSON.stringify(fieldButtons)}`);
    await pressureBtn.click();
    const scaleAfter = await page.getByLabel("Scala comune e compatibilità").innerText();
    assert(/non confrontabile|post-processo 3D diversa/i.test(scaleAfter), `expected post-process mismatch reported honestly: ${scaleAfter}`);
    await shot("08-postprocess-resampled-field-evidence");

    // Check single-run exported source_files and updated digest through visible compare selector, then restore pair.
    await page.locator("#generic-results-compare").selectOption("");
    await compareGrid.waitFor({ state: "hidden", timeout: 15_000 });
    const dock = page.getByLabel("Risultati CFD 3D");
    await dock.getByText(/file:/i).waitFor({ timeout: 15_000 });
    const dockNote = await dock.innerText();
    assert(
      dockNote.includes(afterSetup.postprocess_setup_digest.replace(/^sha256:/, "").slice(0, 8)),
      `expected single-run field digest and source_files evidence in visible dock: ${dockNote}`,
    );
    await page.locator("#generic-results-compare").selectOption(firstRunId);
    await compareGrid.waitFor({ timeout: 30_000 });

    return {
      resampled_run_id: secondRunId,
      mid_plane_points: midPlane.point_count,
      mid_plane_cells: midPlane.cell_count,
      exported_fields: fieldsAfter.exported_fields,
      postprocess_digest: afterSetup.postprocess_setup_digest,
      field_buttons: fieldButtons,
    };
  });

  // 8. Browser-visible backend SIGKILL and restart during a live parallel steady flow (processors > 1).
  await step("backend_kill_restart_during_live_flow", async () => {
    const flowSchema = await get(`${compPath()}/generic-cfd-schema`);
    const maxProcs = flowSchema?.host_ceilings?.processors;
    assert(
      typeof maxProcs !== "number" || maxProcs >= PARALLEL_PROCESSORS,
      `host ceiling processors=${maxProcs} cannot run parallel restart proof with ${PARALLEL_PROCESSORS} processors`,
    );
    await journey.getByLabel("Numerics: endTime", { exact: true }).fill(KILL_RUN_END_TIME);
    await journey.getByLabel("Numerics: residual_target", { exact: true }).fill("0.000000001");
    await journey.getByLabel("Run limits & resources: processors", { exact: true }).fill(String(PARALLEL_PROCESSORS));

    let sentBody = null;
    const onRequest = (req) => {
      if (req.method() === "POST" && req.url().endsWith("/fluid-starts")) {
        try { sentBody = JSON.parse(req.postData() ?? "{}"); } catch { /* ignore */ }
      }
    };
    page.on("request", onRequest);
    let started;
    try {
      const startPromise = page.waitForResponse(
        (res) => res.request().method() === "POST" && res.url().endsWith("/fluid-starts"),
        { timeout: 30_000 },
      );
      await journey.getByRole("button", { name: /Avvia( nuova)? prova/ }).click();
      started = await (await startPromise).json();
      assert(sentBody?.flow?.values?.processors === PARALLEL_PROCESSORS, `expected submitted processors=${PARALLEL_PROCESSORS}, got ${JSON.stringify(sentBody?.flow?.values?.processors)}`);
      assert(sentBody?.flow?.sources?.processors === "user", `expected user source for processors, got ${JSON.stringify(sentBody?.flow?.sources?.processors)}`);
    } finally {
      page.off("request", onRequest);
    }

    const liveState = await waitFlowRunning(started.request_id);
    const liveFlowRecord = await get(`${compPath()}/generic-cfd-runs/${encodeURIComponent(liveState.flow_run_id)}`);
    assert(liveFlowRecord.settings?.values?.processors === PARALLEL_PROCESSORS, `saved flow run missing processors=${PARALLEL_PROCESSORS}`);
    assert(liveFlowRecord.settings?.sources?.processors === "user", "saved flow run missing user source for processors");

    const runDir = findRunDir(dataRoot, liveState.flow_run_id);
    assert(runDir, `could not locate run directory for live flow ${liveState.flow_run_id} under ${dataRoot}`);
    const lockPath = join(runDir, "run.lock");
    const preKillExclude = new Set([process.pid, server.pid]);
    const findProcessorDirs = () => {
      const found = [];
      for (const rel of ["case", "."]) {
        const baseCheck = join(runDir, rel);
        try {
          for (const entry of readdirSync(baseCheck, { withFileTypes: true })) {
            if (entry.isDirectory() && /^processor\d+$/.test(entry.name)) found.push(entry.name);
          }
        } catch {
          /* case dir not created yet */
        }
      }
      return [...new Set(found)].sort();
    };
    let preKillProcesses = [];
    let processorDirs = [];
    let preKillLockHolders = [];
    const parallelWaitDeadline = Date.now() + 60_000;
    while (Date.now() < parallelWaitDeadline) {
      processorDirs = findProcessorDirs();
      preKillProcesses = inspectRunProcesses(runDir, liveState.flow_run_id, preKillExclude);
      preKillLockHolders = preKillProcesses.filter((p) => p.lockHolder);
      const sawParallelCmd = preKillProcesses.some((p) => /-parallel|mpirun|mpiexec/.test(p.cmdline));
      if (processorDirs.length >= PARALLEL_PROCESSORS && (preKillLockHolders.length >= PARALLEL_PROCESSORS || sawParallelCmd)) break;
      await delay(250);
    }
    assert(
      processorDirs.length >= PARALLEL_PROCESSORS,
      `expected >= ${PARALLEL_PROCESSORS} processor directories for parallel run ${liveState.flow_run_id}, found ${JSON.stringify(processorDirs)}`,
    );
    assert(
      preKillLockHolders.length >= PARALLEL_PROCESSORS || preKillProcesses.some((p) => /-parallel|mpirun|mpiexec/.test(p.cmdline)),
      `expected live parallel solver/MPI processes before SIGKILL for ${liveState.flow_run_id}, got ${JSON.stringify(preKillProcesses)}`,
    );
    await shot("09-before-backend-sigkill");
    await killAndRestartBackend();

    const afterState = await get(`${compPath()}/fluid-starts/latest?request_id=${encodeURIComponent(started.request_id)}`);
    assert(afterState && !afterState.active, `expected interrupted inactive state after restart, got ${JSON.stringify(afterState)}`);
    assert(afterState.flow_state === "interrupted", `expected interrupted flow after SIGKILL/restart, got ${JSON.stringify(afterState)}`);
    assert((afterState.holder_pids ?? []).length === 0, `expected no live holder_pids after restart, got ${JSON.stringify(afterState.holder_pids)}`);

    // Independently check /proc and OS flock instead of trusting backend's reported holder_pids.
    const postKillExclude = new Set([process.pid, server.pid]);
    const postKillProcesses = inspectRunProcesses(runDir, liveState.flow_run_id, postKillExclude);
    assert(
      postKillProcesses.length === 0,
      `surviving solver or lock-holding process(es) found after restart: ${JSON.stringify(postKillProcesses)}`,
    );
    assert(canAcquireExclusiveFlock(lockPath), `run.lock is still held by another process after restart: ${lockPath}`);

    await page.reload();
    await journey.waitFor({ timeout: 30_000 });
    await statusBanner.waitFor({ timeout: 30_000 });
    const afterBanner = await statusBanner.innerText();
    assert(/Fermato a:|interrupted/i.test(afterBanner), `expected truthful interrupted banner after reload, got: ${afterBanner}`);
    await shot("10-after-backend-restart-interrupted");

    // AC 2: verify the finished mesh is reused and a new start works immediately after restart.
    const existingMeshRunId = afterState.mesh_run_id;
    assert(existingMeshRunId, "expected finished mesh_run_id preserved after restart");
    const meshCountBeforeRestartStart = (await get(`${compPath()}/cfd-mesh-runs`)).length;
    await journey.getByLabel("Numerics: endTime", { exact: true }).fill("20");
    await journey.getByLabel("Numerics: residual_target", { exact: true }).fill("0.0001");
    await journey.getByLabel("Run limits & resources: processors", { exact: true }).fill("1");
    const restartStartPromise = page.waitForResponse(
      (res) => res.request().method() === "POST" && res.url().endsWith("/fluid-starts"),
      { timeout: 30_000 },
    );
    await journey.getByRole("button", { name: /Avvia( nuova)? prova/ }).click();
    const restartStarted = await (await restartStartPromise).json();
    const restartEnded = await waitSequenceIdle(restartStarted.request_id);
    assert(restartEnded && restartEnded.flow_state === "finished", `new start after restart did not finish: ${JSON.stringify(restartEnded)}`);
    assert(restartEnded.mesh_run_id === existingMeshRunId, `expected finished mesh ${existingMeshRunId} reused after restart, got ${restartEnded.mesh_run_id}`);
    assert(restartEnded.flow_run_id !== liveState.flow_run_id, "expected a new flow run after restart");
    const meshCountAfterRestartStart = (await get(`${compPath()}/cfd-mesh-runs`)).length;
    assert(meshCountAfterRestartStart === meshCountBeforeRestartStart, `expected no new mesh run created after restart (${meshCountBeforeRestartStart} -> ${meshCountAfterRestartStart})`);

    return {
      interrupted_flow_id: liveState.flow_run_id,
      reused_mesh_run_id: restartEnded.mesh_run_id,
      post_restart_flow_id: restartEnded.flow_run_id,
      processors: PARALLEL_PROCESSORS,
      processor_dirs: processorDirs,
      pre_kill_pids: preKillProcesses.map((p) => p.pid),
      pre_kill_lock_holders: preKillLockHolders.map((p) => p.pid),
      post_kill_pids: postKillProcesses.map((p) => p.pid),
      lock_free_verified: true,
    };
  });

  // 9. Change geometry and navigate back to Fluido via visible UI controls to verify older runs read as stale.
  await step("geometry_edit_stales_older_runs", async () => {
    await openModelStage("Geometria");
    await tree.getByRole("treeitem", { name: /^Geometria\b/ }).click();
    await featureInspector.locator("#feature-tube_run_1-length_mm").fill(CHANGED_LENGTH);
    await featureInspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
    await lineage.getByText(/Feature history revision 2 /).waitFor({ timeout: 120_000 });
    await openModelStage("Fluido");
    await compareGrid.waitFor({ timeout: 30_000 });
    const alerts = await compareGrid.getByRole("alert").allInnerTexts();
    assert(alerts.some((text) => /Obsoleta/i.test(text)), `expected stale alert after geometry change, got: ${JSON.stringify(alerts)}`);
    await shot("11-stale-after-geometry-edit");
  });

  // 10. Legacy deep links remain reachable with settings, sources, evidence, and Back/Forward history.
  await step("legacy_deep_links_work", async () => {
    await page.goto(`${base}/design/project?stage=cfd&component=${encodeURIComponent(ids.component)}&node=mesh`);
    const meshSetupRegion = page.getByRole("region", { name: "Mesh setup" });
    await meshSetupRegion.waitFor({ timeout: 30_000 });
    assert((await meshSetupRegion.getByLabel("Mesh settings: blocks", { exact: true }).inputValue()) === MESH_BLOCKS, "legacy mesh view missing saved blocks value");
    const meshRunsTable = page.getByRole("table", { name: "Mesh runs of the saved setup" });
    await meshRunsTable.getByRole("button", { name: "Evidence", exact: true }).first().click();
    const meshEvidence = page.getByLabel("Mesh run evidence");
    await meshEvidence.waitFor({ timeout: 30_000 });
    const meshSettingsText = await meshEvidence.getByRole("table", { name: "Settings this run used" }).innerText();
    assert(meshSettingsText.includes("blocks") && meshSettingsText.includes(MESH_BLOCKS) && meshSettingsText.includes("user"), `mesh evidence missing blocks value/source: ${meshSettingsText}`);
    const meshLimitsText = await meshEvidence.getByRole("table", { name: "Limits this run used" }).innerText();
    assert(meshLimitsText.includes("memory_bytes") && meshLimitsText.includes(String(MEMORY_MB * 1024 * 1024)) && meshLimitsText.includes("user"), `mesh evidence missing memory_bytes value/source: ${meshLimitsText}`);

    await page.goto(`${base}/design/project?stage=cfd&component=${encodeURIComponent(ids.component)}&node=physics&run=${encodeURIComponent(firstRunId)}`);
    await page.getByRole("region", { name: "Generic CFD physics setup" }).waitFor({ timeout: 30_000 });
    const physEvidence = page.getByLabel("Generic CFD run evidence");
    await physEvidence.waitFor({ timeout: 30_000 });
    assert((await physEvidence.locator("summary").first().innerText()).includes(firstRunId.slice(0, 8)), "physics deep link did not open requested run evidence");
    const physSettingsText = await physEvidence.getByRole("table", { name: "Settings this run used" }).innerText();
    assert(physSettingsText.includes("endTime") && physSettingsText.includes(FIRST_END_TIME) && physSettingsText.includes("user"), `physics evidence missing endTime value/source: ${physSettingsText}`);
    assert(physSettingsText.includes("residual_target") && physSettingsText.includes("0.00005") && physSettingsText.includes("user"), `physics evidence missing residual_target value/source: ${physSettingsText}`);

    await page.goto(`${base}/design/project?stage=cfd&component=${encodeURIComponent(ids.component)}&node=studies`);
    await journey.waitFor({ timeout: 30_000 });

    // Exercise browser Back/Forward across the legacy links and verify selected run evidence persists.
    await page.goBack();
    await physEvidence.waitFor({ timeout: 30_000 });
    assert(page.url().includes("node=physics") && page.url().includes(`run=${encodeURIComponent(firstRunId)}`), `Back did not restore physics run URL: ${page.url()}`);
    assert((await physEvidence.locator("summary").first().innerText()).includes(firstRunId.slice(0, 8)), "Back did not restore requested run evidence");

    await page.goBack();
    await meshSetupRegion.waitFor({ timeout: 30_000 });
    assert(page.url().includes("node=mesh"), `Back did not restore mesh URL: ${page.url()}`);

    await page.goForward();
    await physEvidence.waitFor({ timeout: 30_000 });
    assert(page.url().includes("node=physics") && page.url().includes(`run=${encodeURIComponent(firstRunId)}`), `Forward did not restore physics run URL: ${page.url()}`);

    await page.goForward();
    await journey.waitFor({ timeout: 30_000 });
    await shot("12-legacy-deep-links-ok");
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
  if (server && server.exitCode === null) {
    server.kill("SIGTERM");
    for (let i = 0; i < 40 && server.exitCode === null; i++) await delay(250);
  }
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
