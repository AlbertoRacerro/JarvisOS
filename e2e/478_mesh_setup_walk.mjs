#!/usr/bin/env node
// Spec 478 UI slice: clean-profile walk of the Design Mesh node in Lumen Light and Dark, with the real OpenFOAM tools.
//
// Geometry (step 1 decision). Every part the CAD feature inspector builds is a hollow annular tube, and region_mapping
// needs exactly two unconnected native solids: an enclosure that strictly contains the body, leaving one connected fluid
// region with two shells. A user reaches that with visible controls only: tube_run_1 (Outer Ø 200 mm, Wall 60 mm,
// Length 200 mm) is the enclosure, an annular duct whose wall material (radius 40 to 100 mm) is the fluid; tube_run_2
// (Outer Ø 20 mm, Wall 2 mm, Length 100 mm) is placed freely at X 50, Y 0, Z 70 mm, heading 0, inside that material
// (radius 60 to 80 mm, X 50 to 150 mm: 20 mm clearance). The body's bore is open at both ends, so the fluid (enclosure
// minus a solid torus) stays one connected region. Inlet and outlet are the enclosure's two annular end faces, the two
// cylinders are its walls and the body's four faces its wall. The geometry change rebuilds tube_run_1 at Length 250 mm.
//
// Each appearance gets its own fresh temporary data root and backend; the project is created from the "Create workspace"
// form at `/`. Nothing is seeded through the API; the walk only GETs public routes to cross-check what the page shows.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/478_mesh_setup_walk.mjs <evidence-dir>
// Env: JARVISOS_PROOF_PORT (8478), JARVISOS_PROOF_REGISTRY (required: operator registry enabling the pinned OpenFOAM
// mesh tools), JARVISOS_PROOF_PYTHON (backend/.venv/bin/python), JARVISOS_PROOF_APPEARANCES (light,dark),
// PLAYWRIGHT_MODULE.
import { createHash } from "node:crypto";
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) { console.log("JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/478_mesh_setup_walk.mjs <evidence-dir>  (needs built frontend, OpenFOAM v2412 tools, Playwright)"); process.exit(0); }
const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8478);
const appearances = (process.env.JARVISOS_PROOF_APPEARANCES ?? "light,dark").split(",");
const assert = (condition, message) => { if (!condition) throw new Error(message); };
assert(port !== 8000, "port 8000 is the live app; refusing");
assert(process.argv[2], "usage: 478_mesh_setup_walk.mjs <evidence-dir>");
assert(process.env.JARVISOS_PROOF_REGISTRY, "set JARVISOS_PROOF_REGISTRY to an operator registry enabling the OpenFOAM mesh tools");
const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });
const registry = join(evidence, "operator_registry.yaml");
await copyFile(process.env.JARVISOS_PROOF_REGISTRY, registry);

const ENCLOSURE = { outer_d_mm: "200", wall_t_mm: "60", length_mm: "200" };
const BODY = { outer_d_mm: "20", wall_t_mm: "2", length_mm: "100" };
const BODY_PLACEMENT = ["50", "0", "70", "0"];
const CHANGED_LENGTH = "250";
const PROJECT = "Annular duct mesh proof";
const RUN_TIMEOUT_MS = 10 * 60_000;
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();
const summary = { spec: "478", slice: "UI: Design Mesh node setup, client checks, server refusals, runs, stop, logs, run evidence, staleness", head, worktree_dirty: Boolean(dirty),
  browser: null, started_at: new Date().toISOString(), data_root: "fresh temporary JARVISOS_DATA_ROOT per appearance",
  toolchain_registry: "operator_registry.yaml (OpenFOAM v2412 surfaceCheck, blockMesh, surfaceFeatureExtract, snappyHexMesh, checkMesh)",
  geometry: { enclosure: { feature: "tube_run_1", ...ENCLOSURE }, body: { feature: "tube_run_2", ...BODY, placement_xyz_heading: BODY_PLACEMENT },
    changed: { feature: "tube_run_1", length_mm: CHANGED_LENGTH } },
  appearances: {}, limits: [
    "The appearance is chosen by the stored Lumen preference (localStorage) before the first load, as in cfd_pipe_walk.mjs.",
    "Stop is pressed on a surfaceLevel 3 run (about a minute of snappyHexMesh on this machine); the finishing run uses blocks 24 24 24."] };

const portFree = () => new Promise((ok, fail) => {
  const probe = createServer().once("error", () => fail(new Error(`port ${port} is in use; refusing to use a foreign backend`)))
    .once("listening", () => probe.close(ok)).listen(port, "127.0.0.1");
});

async function startBackend(appearance) {
  await portFree();
  const dataRoot = await mkdtemp(join(tmpdir(), `jarvisos-478-${appearance}-`));
  await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
  const env = { ...process.env, PYTHONPATH: backend, JARVISOS_DATA_ROOT: dataRoot, JARVISOS_BLUECAD_TOOL_REGISTRY: registry,
    LANG: "C.UTF-8", LC_ALL: "C.UTF-8", XDG_STATE_HOME: join(dataRoot, "host"), LOCALAPPDATA: join(dataRoot, "host") };
  const init = spawnSync(python, ["-c", "from app.core.database import initialize_database; initialize_database()"], { cwd: backend, env, encoding: "utf8" });
  assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);
  const log = openSync(join(evidence, `backend-${appearance}.log`), "w");
  const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], { cwd: backend, env, stdio: ["ignore", log, log] });
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, `backend exited; see backend-${appearance}.log`);
    try { if ((await fetch(`${base}/health`)).ok) break; } catch { /* starting */ }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }
  return { server, dataRoot };
}

async function get(path) {
  const response = await fetch(`${base}${path}`);
  const body = await response.text();
  assert(response.ok, `GET ${path} -> ${response.status}: ${body.slice(0, 300)}`);
  return body ? JSON.parse(body) : null;
}

let browser;
let failure = null;
try {
  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  for (const appearance of appearances) {
    const record = { screenshots: [], steps: [], console_errors: [], page_errors: [], foreign_requests: [], write_requests: [], error_responses: [],
      started_at: new Date().toISOString() };
    summary.appearances[appearance] = record;
    const { server, dataRoot } = await startBackend(appearance);
    const context = await browser.newContext({ viewport: { width: 1600, height: 1100 } });
    try {
      await context.addInitScript(([key, value]) => { try { localStorage.setItem(key, value); } catch { /* ignore */ } }, ["jarvisos:appearance:v1", appearance]);
      const page = await context.newPage();
      page.setDefaultTimeout(30_000);
      page.on("console", (message) => { if (message.type() === "error") record.console_errors.push(message.text()); });
      page.on("pageerror", (error) => record.page_errors.push(String(error)));
      page.on("request", (request) => {
        const url = request.url();
        if (!url.startsWith(base) && !url.startsWith("data:") && !url.startsWith("blob:")) record.foreign_requests.push(url);
        if (!["GET", "HEAD", "OPTIONS"].includes(request.method())) record.write_requests.push(`${request.method()} ${url.replace(base, "").split("?")[0]}`);
      });
      page.on("response", (response) => { if (response.status() >= 400) record.error_responses.push(`${response.status()} ${response.request().method()} ${response.url().replace(base, "")}`); });
      const shot = async (name, locator) => {
        const file = join(evidence, `${appearance}-${String(record.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
        await (locator ?? page).screenshot({ path: file });
        record.screenshots.push({ file: file.slice(evidence.length + 1), sha256: createHash("sha256").update(await readFile(file)).digest("hex") });
      };
      // The Design panes scroll internally: scroll the control into view, then capture the viewport.
      const view = async (name, locator) => { await locator.scrollIntoViewIfNeeded(); await shot(name, page); };
      const step = async (name, work) => {
        const began = Date.now();
        try {
          const detail = (await work()) ?? {};
          record.steps.push({ step: name, status: "pass", seconds: Math.round((Date.now() - began) / 1000), ...detail });
        } catch (error) {
          record.steps.push({ step: name, status: "fail", seconds: Math.round((Date.now() - began) / 1000), error: String(error).slice(0, 800) });
          await shot(`FAILED-${name.replace(/\W+/g, "-")}`).catch(() => {});
          throw error;
        }
      };

      const stages = page.getByRole("navigation", { name: "Design stages" });
      const tree = page.getByRole("tree", { name: "Component model tree" });
      const inspector = page.getByRole("region", { name: "Feature inspector" });
      const lineage = inspector.getByRole("status").first();
      const setup = page.getByRole("region", { name: "Mesh setup" });
      const runsRegion = page.getByRole("region", { name: "Mesh runs" });
      const runsTable = page.getByRole("table", { name: "Mesh runs of the saved setup" });
      const faceTable = setup.getByRole("table", { name: "Face roles" });
      const valueInput = (table, name) => setup.getByLabel(`${table}: ${name}`, { exact: true });
      const sourceOf = async (table, name) => (await valueInput(table, name).locator("xpath=ancestor::tr[1]/td[6]").innerText()).trim();
      const saveButton = setup.getByRole("button", { name: "Save mesh setup", exact: true });
      const runButton = runsRegion.getByRole("button", { name: "Run mesh", exact: true });
      // Run mesh is disabled with its reason both as the button title and as a visible status next to it.
      const runBlockedBy = async (reason) => {
        assert(await runButton.isDisabled(), `Run mesh is enabled; expected it blocked by: ${reason}`);
        assert(await runButton.getAttribute("title") === reason, `Run mesh title: ${await runButton.getAttribute("title")}`);
        await runsRegion.getByRole("status").filter({ hasText: reason }).waitFor();
        return reason;
      };
      const runAllowed = async () => {
        assert(await runButton.isEnabled() && await runButton.getAttribute("title") === null, "Run mesh is not enabled without a reason");
      };
      const problemTexts = () => setup.locator("p[role='status'].design-project__error").allInnerTexts();
      let ids = {};
      const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;
      const openDesign = async () => {
        await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
        await stages.waitFor();
      };
      const openComponent = async () => {
        const item = tree.getByRole("treeitem", { name: /^Annular duct\b/ });
        await item.click();
      };
      const openMesh = async () => {
        await stages.getByRole("button", { name: "CFD", exact: true }).click();
        await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
        await faceTable.waitFor({ timeout: 60_000 });
      };
      const openGeometry = async () => {
        await stages.getByRole("button", { name: "CAD", exact: true }).click();
        const geometry = tree.getByRole("treeitem", { name: /^Geometry\b/ });
        if (await geometry.count()) await geometry.first().click();
        await inspector.waitFor();
      };
      const setFeature = async (feature, values) => {
        const labels = { outer_d_mm: "outer_d_mm", wall_t_mm: "wall_t_mm", length_mm: "length_mm" };
        for (const [key, value] of Object.entries(values)) await inspector.locator(`#feature-${feature}-${labels[key]}`).fill(value);
      };
      // A face's short label: its part and the start of its hash (ids are `<part>:face:<hash>`).
      const faceLabel = (id) => id.replace(/^(.+):face:([0-9a-f]{8})[0-9a-f]*$/, "$1:$2");
      const faceRow = (faceId) => faceTable.locator(`tr:has(td[title='${faceId}'])`);
      const roleSelect = (faceId) => setup.getByLabel(`Role of face ${faceId}`, { exact: true });
      const runRow = (runId) => runsTable.locator(`tr[title='${runId}']`);
      const meshRuns = () => get(`${compPath()}/cfd-mesh-runs`);
      const newRun = async (known) => {
        for (let i = 0; i < 40; i++) {
          const run = (await meshRuns()).find((item) => !known.has(item.run_id));
          if (run) return run;
          await delay(250);
        }
        throw new Error("the started mesh run is not listed by the API");
      };
      const allEvents = async (runId) => {
        const events = [];
        for (let cursor = 0; ;) {
          const page = await get(`${compPath()}/cfd-runs/${runId}/events?cursor=${cursor}`);
          if (!page.events.length) return events;
          events.push(...page.events); cursor = page.cursor;
        }
      };
      // What Logs must show: every event of the run, one line each, as the route returns them page by page.
      const expectedLog = (events) => events.map((event) => event.kind === "log" ? `${event.stream}: ${event.line.replace(/\r?\n$/, "")}` : `iteration ${event.iteration}`).join("\n");
      const stateCell = (runId) => runRow(runId).locator("td").nth(1);
      const waitState = async (runId, pattern, timeout) => {
        await page.waitForFunction(([id, source, flags]) => {
          const cell = document.querySelector(`table[aria-label='Mesh runs of the saved setup'] tr[title='${id}'] td:nth-child(2)`);
          return Boolean(cell && new RegExp(source, flags).test(cell.textContent ?? ""));
        }, [runId, pattern.source, pattern.flags], { timeout, polling: 500 });
        return (await stateCell(runId).innerText()).trim();
      };
      const showLogs = async (runId) => {
        await runRow(runId).getByRole("button", { name: "Logs", exact: true }).click();
        const log = page.locator("details[aria-label='Mesh run log']");
        await log.getByText(`Log of ${runId.slice(0, 8)}`).waitFor();
        return await log.locator("pre").evaluate((element) => element.textContent ?? "");
      };

      await step("project_created_from_root", async () => {
        await page.goto(`${base}/`, { waitUntil: "networkidle" });
        assert(await page.evaluate(() => document.documentElement.dataset.theme) === appearance, `Lumen ${appearance} not applied`);
        await page.getByLabel("Workspace name").fill(PROJECT);
        await page.getByRole("button", { name: "Create workspace", exact: true }).click();
        await page.getByRole("navigation", { name: "Primary navigation" }).waitFor();
        await openDesign();
        const projects = await get("/workspaces");
        const project = projects.find((item) => item.name === PROJECT);
        assert(project && projects.length === 1, `expected exactly the UI-created project: ${JSON.stringify(projects.map((p) => p.name))}`);
        const versions = await get(`/workspaces/${project.id}/design-versions`);
        ids = { project: project.id, version: versions.active_version_id };
        await shot("design-from-root");
        return { project_id: project.id, version_id: ids.version };
      });

      await step("cad_enclosure_and_body_built", async () => {
        await stages.getByRole("button", { name: "CAD", exact: true }).click();
        await page.getByLabel("Add a component").fill("Annular duct");
        await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Add", exact: true }).click();
        await openComponent();
        await openGeometry();
        await lineage.getByText("No geometry yet").waitFor();
        await inspector.getByRole("button", { name: "Add tube", exact: true }).click();
        await setFeature("tube_run_1", ENCLOSURE);
        await inspector.getByRole("button", { name: "Add tube", exact: true }).click();
        await setFeature("tube_run_2", BODY);
        await inspector.getByLabel("Placement tube_run_2").selectOption("free");
        for (const [i, value] of BODY_PLACEMENT.entries()) await inspector.locator(`#placement-tube_run_2-${i}`).fill(value);
        await inspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
        await lineage.getByText(/Feature history revision 1 /).waitFor({ timeout: 120_000 });
        await page.getByRole("region", { name: "Component viewport" }).locator("canvas").waitFor({ timeout: 120_000 });
        const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find((item) => item.name === "Annular duct");
        ids.component = component.id;
        const history = await get(`${compPath()}/geometry/feature-history`);
        const [enclosure, body] = history.sequence.features;
        assert(enclosure.params.outer_d_mm === 200 && enclosure.params.wall_t_mm === 60 && enclosure.params.length_mm === 200, `enclosure params: ${JSON.stringify(enclosure.params)}`);
        assert(body.params.outer_d_mm === 20 && !body.connect_to && JSON.stringify(body.frame.origin) === "[50,0,70]", `body: ${JSON.stringify(body)}`);
        assert(history.attached_candidate_id === history.candidate_id, "the rebuilt geometry is not attached");
        await shot("cad-two-tubes");
        return { component_id: component.id, revision: history.revision, candidate_id: history.candidate_id };
      });

      let faces;
      const caps = {};
      await step("faces_listed_with_type_area_centre", async () => {
        await openMesh();
        faces = await get(`${compPath()}/cfd-mesh/faces`);
        const listed = faces.solids.flatMap((solid) => solid.faces.map((face) => ({ ...face, part: solid.part_id, units: solid.units })));
        assert(listed.length === 8, `expected 8 faces (4 per tube), API has ${listed.length}`);
        assert(await faceTable.locator("tbody tr").count() === listed.length, "face table rows differ from the API faces");
        for (const face of listed) {
          const cells = (await faceRow(face.id).locator("td").allInnerTexts()).map((text) => text.trim());
          assert(cells[0] === faceLabel(face.id) && cells[0] !== face.id, `${face.id} label ${cells[0]}`);
          assert(cells[1] === face.part, `${face.id} part ${cells[1]} != ${face.part}`);
          assert(cells[2].toLowerCase().includes(face.type.replace(/^GeomType\./, "").toLowerCase()), `${face.id} type ${cells[2]} != ${face.type}`);
          assert(cells[3] === `${face.area.toPrecision(4)} ${face.units}²`, `${face.id} area ${cells[3]}`);
          assert(cells[4] === `${face.center.map((v) => v.toPrecision(4)).join(", ")} ${face.units}`, `${face.id} centre ${cells[4]}`);
        }
        assert(new Set(listed.map((face) => faceLabel(face.id))).size === listed.length, "two faces share a label in the face table");
        const planes = listed.filter((face) => face.part === "tube_run_1" && /PLANE/i.test(face.type)).sort((a, b) => a.center[0] - b.center[0]);
        assert(planes.length === 2 && planes[0].center[0] === 0 && planes[1].center[0] === 200, `enclosure end faces: ${JSON.stringify(planes)}`);
        caps.inlet = planes[0].id; caps.outlet = planes[1].id;
        const parts = (await setup.locator("p", { hasText: "Enclosure:" }).innerText()).trim();
        assert(/Enclosure: tube_run_1 · Body: tube_run_2/.test(parts), `proposed parts: ${parts}`);
        await view("mesh-node-faces", faceTable);
        return { faces: listed.map((face) => ({ id: face.id, part: face.part, type: face.type, area: face.area, center: face.center })), proposed: parts };
      });

      await step("part_swap_and_back", async () => {
        const swap = setup.getByRole("button", { name: "Swap enclosure and body", exact: true });
        await swap.click();
        await setup.getByText(/Enclosure:\s*tube_run_2\s*· Body:\s*tube_run_1/).waitFor();
        const options = await roleSelect(caps.inlet).locator("option").allInnerTexts();
        assert(JSON.stringify(options) === JSON.stringify(["Body wall"]), `after swap tube_run_1 faces offer ${options}`);
        await view("parts-swapped", setup.getByRole("button", { name: "Swap enclosure and body", exact: true }));
        await swap.click();
        await setup.getByText(/Enclosure:\s*tube_run_1\s*· Body:\s*tube_run_2/).waitFor();
        const back = await roleSelect(caps.inlet).locator("option").allInnerTexts();
        assert(JSON.stringify(back) === JSON.stringify(["Inlet", "Outlet", "Enclosure wall"]), `after swap back: ${back}`);
        return { swapped_options: options, restored_options: back };
      });

      await step("tables_readable_at_default_inspector_width", async () => {
        // At the default inspector width, cells keep whole words on one line and the tables scroll sideways.
        const inspectorWidth = await page.locator("#design-pane-inspector").evaluate((element) => element.getBoundingClientRect().width);
        // Line boxes of a cell's text: 1 means the name is whole on one line (before the fix each letter had its own line).
        const lines = (locator) => locator.evaluate((element) => { const range = document.createRange(); range.selectNodeContents(element);
          return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size; });
        const lineCounts = {};
        for (const [table, name] of [["Mesh settings", "maxBoundarySkewness"], ["Run limits", "wall_seconds"], ["Mesh reading bands", "area_relative"]]) {
          lineCounts[name] = await lines(valueInput(table, name).locator("xpath=ancestor::tr[1]/td[1]"));
          assert(lineCounts[name] === 1, `${table} ${name} spans ${lineCounts[name]} lines: the word is broken`);
        }
        lineCounts.face_id = await lines(faceRow(caps.inlet).locator("td").first());
        assert(lineCounts.face_id === 1, `face id spans ${lineCounts.face_id} lines`);
        await view("default-width-settings", valueInput("Mesh settings", "maxBoundarySkewness"));
        // Widen the inspector with its visible splitter (End = widest) for the remaining evidence.
        await page.getByRole("separator", { name: "Resize inspector" }).focus();
        await page.keyboard.press("End");
        const widened = await page.locator("#design-pane-inspector").evaluate((element) => element.getBoundingClientRect().width);
        assert(widened > inspectorWidth, "the inspector did not widen");
        return { inspector_width_px: inspectorWidth, widened_px: widened, text_lines: lineCounts };
      });

      const putCount = () => record.write_requests.filter((item) => item.startsWith("PUT ") && item.endsWith("/cfd-mesh/setup")).length;
      const revisionNow = async () => (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find((c) => c.id === ids.component).revision;
      await step("client_block_missing_inlet_and_outlet_sends_nothing", async () => {
        // The proposal leaves every enclosure face a wall: no inlet, no outlet. The form names both roles and keeps Save
        // disabled, so nothing reaches the server (the server's own refusal is proven with an out-of-domain setting below).
        const before = putCount(); const revision = await revisionNow();
        const texts = (await problemTexts()).map((text) => text.trim());
        const expected = ["Inlet has no faces: set at least one enclosure face to Inlet.", "Outlet has no faces: set at least one enclosure face to Outlet."];
        assert(JSON.stringify(texts) === JSON.stringify(expected), `client problems: ${JSON.stringify(texts)}`);
        assert(await saveButton.isDisabled(), "Save is enabled although Inlet and Outlet have no faces");
        assert(await setup.getByLabel("Inlet patch name").getAttribute("aria-invalid") === "true"
          && await setup.getByLabel("Outlet patch name").getAttribute("aria-invalid") === "true", "the roles without faces are not marked invalid");
        assert(await setup.getByLabel("Enclosure wall patch name").getAttribute("aria-invalid") === null, "a role with faces is marked invalid");
        await saveButton.click({ force: true });  // a disabled button: the click must not send anything
        await delay(1000);
        assert(putCount() === before, "a blocked save was sent to the server");
        assert(!await setup.getByRole("alert").count(), "a blocked save shows a server alert");
        assert(await get(`${compPath()}/cfd-mesh/setup`) === null, "a blocked save recorded a setup");
        assert(await revisionNow() === revision, "a blocked save changed the component revision");
        const reason = await runBlockedBy("Save a mesh setup first.");
        await view("client-block-missing-roles", saveButton);
        return { problems: texts, save_disabled: true, puts_sent: 0, run_mesh_reason: reason };
      });

      await step("roles_and_patch_names_assigned", async () => {
        await roleSelect(caps.inlet).selectOption({ label: "Inlet" });
        await roleSelect(caps.outlet).selectOption({ label: "Outlet" });
        await setup.getByLabel("Inlet patch name").fill("annulus_in");
        await setup.getByLabel("Body wall patch name").fill("sleeve");
        // An invalid patch name is blocked in the form too, naming its role.
        await setup.getByLabel("Outlet patch name").fill("2out");
        const nameProblem = (await problemTexts()).map((text) => text.trim());
        assert(JSON.stringify(nameProblem) === JSON.stringify(['Outlet patch name "2out" must start with a letter and use only letters, digits and _.']), `name problem: ${JSON.stringify(nameProblem)}`);
        assert(await saveButton.isDisabled() && await setup.getByLabel("Outlet patch name").getAttribute("aria-invalid") === "true", "invalid patch name not blocked");
        await view("client-block-invalid-patch-name", setup.getByLabel("Outlet patch name"));
        await setup.getByLabel("Outlet patch name").fill("outlet");
        assert(!(await problemTexts()).length && await saveButton.isEnabled(), "Save still blocked after the roles and names are valid");
        const roles = {};
        for (const solid of faces.solids) for (const face of solid.faces) roles[face.id] = await roleSelect(face.id).inputValue();
        assert(roles[caps.inlet] === "inlet" && roles[caps.outlet] === "outlet", "inlet/outlet not selected");
        assert(faces.solids.find((s) => s.part_id === "tube_run_2").faces.every((f) => roles[f.id] === "solid_wall"), "body faces are not the body wall");
        return { roles, name_problem: nameProblem[0] };
      });

      await step("refusal_out_of_domain_setting_names_field", async () => {
        const before = putCount(); const revision = await revisionNow();
        await valueInput("Mesh settings", "includedAngle").fill("200");
        await saveButton.click();
        const alert = setup.getByRole("alert");
        await alert.getByText(/includedAngle/).waitFor();
        const text = (await alert.innerText()).trim();
        assert(putCount() === before + 1, "the save was not sent to the server");
        const refused = record.error_responses.filter((line) => /^422 PUT .*\/cfd-mesh\/setup$/.test(line));
        assert(refused.length === 1, `expected exactly one server 422 for the setup: ${JSON.stringify(record.error_responses)}`);
        assert(/\(includedAngle\)$/.test(text), `the server refusal does not name the field: ${text}`);
        assert(!(await problemTexts()).length, "the out-of-domain value was caught client-side, not by the server");
        assert(!await alert.getByRole("button", { name: "Reload" }).count(), "a domain refusal offers Reload");
        assert(await get(`${compPath()}/cfd-mesh/setup`) === null, "a refused save recorded a setup");
        assert(await revisionNow() === revision, "a refused save changed the component revision");
        await view("refusal-included-angle", alert);
        await valueInput("Mesh settings", "includedAngle").fill("");
        assert(await sourceOf("Mesh settings", "includedAngle") === "default", "cleared setting is not back to default");
        return { alert: text, http: refused[0] };
      });

      const EDITS = { setting: ["Mesh settings", "surfaceLevel", "3 3"], limit: ["Run limits", "wall_seconds", "900"], band: ["Mesh reading bands", "volume_relative", "0.02"] };
      await step("settings_limits_bands_location_edited_with_sources", async () => {
        const schema = await get(`${compPath()}/cfd-mesh/schema`);
        for (const [table, name, value] of Object.values(EDITS)) {
          assert(await sourceOf(table, name) === "default", `${name} not default before the edit`);
          await valueInput(table, name).fill(value);
          assert(await sourceOf(table, name) === "user", `${name} source is not user after the edit`);
        }
        assert(await sourceOf("Mesh settings", "blocks") === "default" && await sourceOf("Run limits", "cell_limit") === "default"
          && await sourceOf("Mesh reading bands", "area_relative") === "default", "untouched values are not default");
        const placeholder = await valueInput("Mesh settings", "blocks").getAttribute("placeholder");
        assert(placeholder === schema.settings.blocks.default.join(" "), `blocks placeholder ${placeholder} != schema default`);
        const inside = setup.getByLabel("Inside point", { exact: true });
        await inside.fill("");
        assert(await inside.getAttribute("placeholder") === "automatic", "inside point placeholder is not automatic");
        await setup.getByText("Source: default", { exact: true }).waitFor();
        await view("edited-setting-surfaceLevel", valueInput("Mesh settings", "surfaceLevel"));
        await view("edited-limit-and-band", valueInput("Run limits", "wall_seconds"));
        await view("edited-inside-point-automatic", inside);
        return { edits: EDITS, schema_defaults: { surfaceLevel: schema.settings.surfaceLevel.default, wall_seconds: schema.limits.wall_seconds.default,
          volume_relative: schema.bands.volume_relative.default, locationInMesh: schema.locationInMesh.default } };
      });

      await step("save_and_reload_keep_values_and_sources", async () => {
        await saveButton.click();
        await setup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 120_000 });
        assert(!await setup.getByRole("alert").count(), "an alert is still shown after a successful save");
        const saved = await get(`${compPath()}/cfd-mesh/setup`);
        assert(saved && !saved.stale, "saved setup missing or stale");
        assert(JSON.stringify(saved.settings.values.surfaceLevel) === "[3,3]" && saved.settings.sources.surfaceLevel === "user", `settings: ${JSON.stringify(saved.settings)}`);
        assert(saved.limits.values.wall_seconds === 900 && saved.limits.sources.wall_seconds === "user", `limits: ${JSON.stringify(saved.limits)}`);
        assert(saved.bands.values.volume_relative === 0.02 && saved.bands.sources.volume_relative === "user", `bands: ${JSON.stringify(saved.bands)}`);
        assert(saved.location.point === null && saved.location.source === "default", `location: ${JSON.stringify(saved.location)}`);
        assert(saved.mapping.inlet.name === "annulus_in" && JSON.stringify(saved.mapping.inlet.faces) === JSON.stringify([caps.inlet]), `inlet: ${JSON.stringify(saved.mapping.inlet)}`);
        assert(saved.mapping.solid_wall.name === "sleeve" && saved.mapping.solid_wall.faces.length === 4, `body: ${JSON.stringify(saved.mapping.solid_wall)}`);
        assert(saved.mapping.enclosure_id === "tube_run_1" && saved.mapping.solid_id === "tube_run_2", "saved parts differ");
        assert(!("includedAngle" in saved.settings.values), "the refused includedAngle was recorded");
        await runAllowed();
        await page.reload({ waitUntil: "networkidle" });
        if (!await tree.getByRole("treeitem", { name: /^Mesh\b/ }).isVisible().catch(() => false)) { await openDesign(); await openComponent(); }
        await openMesh();
        for (const [table, name, value] of Object.values(EDITS)) {
          assert(await valueInput(table, name).inputValue() === value, `${name} after reload: ${await valueInput(table, name).inputValue()}`);
          assert(await sourceOf(table, name) === "user", `${name} source after reload is not user`);
        }
        assert(await valueInput("Mesh settings", "includedAngle").inputValue() === "" && await sourceOf("Mesh settings", "includedAngle") === "default", "includedAngle not default after reload");
        assert(await setup.getByLabel("Inside point", { exact: true }).inputValue() === "", "inside point not empty after reload");
        await setup.getByText("Source: default", { exact: true }).waitFor();
        assert(await setup.getByLabel("Inlet patch name").inputValue() === "annulus_in" && await setup.getByLabel("Body wall patch name").inputValue() === "sleeve", "patch names lost on reload");
        assert(await roleSelect(caps.inlet).inputValue() === "inlet" && await roleSelect(caps.outlet).inputValue() === "outlet", "roles lost on reload");
        await setup.getByText(/^Saved .* by user\.$/).waitFor();
        await view("reloaded-setting-surfaceLevel", valueInput("Mesh settings", "surfaceLevel"));
        await view("reloaded-limit-band-inside-point", valueInput("Mesh reading bands", "volume_relative"));
        return { setup_digest: saved.setup_digest, candidate_digest: saved.candidate_digest, updated_at: saved.updated_at };
      });

      const runIds = {};
      await step("run_mesh_then_stop", async () => {
        const known = new Set((await meshRuns()).map((run) => run.run_id));
        await runButton.click();
        const run = await newRun(known);
        runIds.stopped = run.run_id;
        await runRow(run.run_id).waitFor();
        await waitState(run.run_id, /Running/i, 120_000);
        // Let snappyHexMesh start before stopping, so the stop ends running tools.
        let snappyStarted = false;
        for (let i = 0; i < 240 && !snappyStarted; i++) {
          snappyStarted = (await allEvents(run.run_id)).some((event) => event.kind === "log" && event.stream === "openfoam_snappyhexmesh");
          if (!snappyStarted) await delay(500);
        }
        assert(snappyStarted, "snappyHexMesh never started logging");
        await view("run-running", runsTable);
        await runRow(run.run_id).getByRole("button", { name: "Stop", exact: true }).click();
        const state = await waitState(run.run_id, /Stopped/i, 5 * 60_000);
        assert(await runButton.isEnabled(), "Run mesh stays disabled after the stop");
        const api = (await meshRuns()).find((item) => item.run_id === run.run_id);
        assert(api.state === "stopped", `API state after stop: ${api.state}`);
        const log = await showLogs(run.run_id);
        const events = { events: await allEvents(run.run_id) };
        assert(events.events.length > 0 && log === expectedLog(events.events), `shown log (${log.split("\n").length} lines) differs from the ${events.events.length} API events`);
        await view("run-stopped-with-log", runsTable);
        return { run_id: run.run_id, ui_state: state, api_state: api.state, api_message: api.message ?? null, log_lines: events.events.length, log_tail: log.split("\n").slice(-3) };
      });

      await step("rerun_with_new_setting_finishes_with_cells_and_log", async () => {
        await valueInput("Mesh settings", "surfaceLevel").fill("");
        await valueInput("Mesh settings", "blocks").fill("24 24 24");
        assert(await sourceOf("Mesh settings", "surfaceLevel") === "default" && await sourceOf("Mesh settings", "blocks") === "user", "sources after the edit");
        // Unsaved edits: Run mesh would run the saved setup, so it is disabled with its reason until the edits are saved.
        await setup.getByText(/^Saved .* by user\. Unsaved changes\.$/).waitFor();
        const dirtyReason = await runBlockedBy("Unsaved changes: Run mesh runs the saved setup, so save or undo the edits first.");
        await view("run-mesh-blocked-unsaved", runButton);
        await saveButton.click();
        await setup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 120_000 });
        await runAllowed();
        await page.waitForFunction(() => /Stale/.test(document.querySelector("table[aria-label='Mesh runs of the saved setup'] tbody")?.textContent ?? ""), null, { timeout: 30_000 });
        const stoppedCurrent = (await runRow(runIds.stopped).locator("td").nth(2).innerText()).trim();
        assert(stoppedCurrent === "Stale: the mesh setup was saved again after this run", `stopped run after re-save: ${stoppedCurrent}`);
        const known = new Set((await meshRuns()).map((run) => run.run_id));
        await runButton.click();
        const run = await newRun(known);
        runIds.finished = run.run_id;
        await runRow(run.run_id).waitFor();
        const state = await waitState(run.run_id, /Finished|Failed/i, RUN_TIMEOUT_MS);
        const api = (await meshRuns()).find((item) => item.run_id === run.run_id);
        assert(api.state === "finished" && api.mesh?.status === "meshed", `mesh run did not finish meshed: ${JSON.stringify({ state: api.state, message: api.message, reasons: api.mesh?.reasons })}`);
        const cells = (await runRow(run.run_id).locator("td").nth(3).innerText()).trim();
        assert(cells === String(api.mesh.cells), `cells shown ${cells} != API ${api.mesh.cells}`);
        assert((await runRow(run.run_id).locator("td").nth(2).innerText()).trim() === "Current", "finished run is not current");
        const log = await showLogs(run.run_id);
        const events = await allEvents(run.run_id);
        assert(events.length > 500 && log === expectedLog(events), `shown log (${log.split("\n").length} lines) differs from the ${events.length} API events`);
        assert(/^openfoam_checkmesh: /m.test(log) && /^openfoam_snappyhexmesh: /m.test(log), "log lacks snappyHexMesh and checkMesh lines");
        await view("run-finished-with-log", runsTable);
        const pre = page.locator("details[aria-label='Mesh run log'] pre");
        await pre.evaluate((element) => element.scrollIntoView({ block: "end" }));
        await shot("run-finished-log-end", page);
        return { run_id: run.run_id, ui_state: state, run_mesh_reason_while_unsaved: dirtyReason, log_lines: events.length, log_tail: log.split("\n").slice(-3),
          cells: api.mesh.cells, patch_faces: api.mesh.patch_faces, reasons: api.mesh.reasons, tools_run: api.mesh.tools_run, location: api.mesh.location ?? null };
      });

      await step("run_evidence_matches_the_run_record", async () => {
        // Evidence shows the exact setup, sources, checks, tool versions/runs and files of the run, as GET /cfd-mesh-runs/{id} has them.
        const runId = runIds.finished;
        await runRow(runId).getByRole("button", { name: "Evidence", exact: true }).click();
        assert(await runRow(runId).getByRole("button", { name: "Evidence", exact: true }).getAttribute("aria-pressed") === "true", "Evidence not pressed");
        const box = page.locator("details[aria-label='Mesh run evidence']");
        await box.locator("summary").first().getByText(`Evidence of run ${runId.slice(0, 8)}`).waitFor();
        const detail = await get(`${compPath()}/cfd-mesh-runs/${runId}`);
        assert(detail.setup && detail.mesh, `run detail lacks setup or mesh: ${Object.keys(detail)}`);
        const summaryText = (await box.locator("summary").first().innerText()).trim();
        const prose = (word) => word.replace(/_/g, " ");
        assert(detail.state === "finished" && detail.mesh.status === "meshed"
          && summaryText === `Evidence of run ${runId.slice(0, 8)} · ${prose(detail.state)} · ${prose(detail.mesh.status)}`, `evidence summary: ${summaryText}`);
        const digests = await box.locator("p.draft-hint").first().getAttribute("title");
        assert(digests === `${detail.setup_digest} ${detail.candidate_digest}`, `evidence digests ${digests}`);
        const dl = async (label) => Object.fromEntries(await box.locator(`dl[aria-label='${label}'] > div`).evaluateAll((rows) =>
          rows.map((row) => [row.querySelector("dt")?.textContent ?? "", row.querySelector("dd")?.textContent ?? ""])));
        const labels = { inlet: "Inlet", outlet: "Outlet", enclosure_wall: "Enclosure wall", solid_wall: "Body wall" };
        const patches = await dl("Patches this run used");
        for (const [role, label] of Object.entries(labels)) {
          const mapping = detail.setup.mapping[role];
          assert(patches[label] === `${mapping.name} · ${mapping.faces.map(faceLabel).join(", ")}`, `${label} patch: ${patches[label]} vs ${JSON.stringify(mapping)}`);
        }
        assert(detail.setup.mapping.inlet.name === "annulus_in" && detail.setup.mapping.solid_wall.name === "sleeve", "run setup names differ from the saved names");
        const table = async (label) => box.getByRole("table", { name: label }).locator("tbody tr").evaluateAll((rows) =>
          rows.map((row) => [...row.querySelectorAll("td")].map((cell) => (cell.textContent ?? "").trim())));
        const text = (value) => Array.isArray(value) ? value.join(" ") : String(value);
        const sourced = { "Settings this run used": detail.mesh.settings ?? detail.setup.settings, "Limits this run used": detail.mesh.limits ?? detail.setup.limits,
          "Bands this run used": detail.setup.bands };
        const shownTables = {};
        for (const [label, part] of Object.entries(sourced)) {
          const rows = await table(label);
          const expected = Object.keys(part.values).map((name) => [name, text(part.values[name]), part.sources[name] ?? "default"]);
          assert(JSON.stringify(rows) === JSON.stringify(expected.length ? expected : [["All defaults"]]), `${label}: ${JSON.stringify(rows)} vs ${JSON.stringify(expected)}`);
          shownTables[label] = rows;
        }
        const settingsRows = Object.fromEntries(shownTables["Settings this run used"].map(([name, value, source]) => [name, `${value} (${source})`]));
        assert(settingsRows.blocks === "24 24 24 (user)" && (!("surfaceLevel" in settingsRows) || settingsRows.surfaceLevel.endsWith("(default)")), `run settings: ${JSON.stringify(settingsRows)}`);
        assert(shownTables["Limits this run used"].some(([name, value, source]) => name === "wall_seconds" && value === "900" && source === "user"), "wall_seconds 900 (user) missing");
        assert(shownTables["Bands this run used"].some(([name, value, source]) => name === "volume_relative" && value === "0.02" && source === "user"), "volume_relative 0.02 (user) missing");
        const listed = (items) => items?.length ? items.join("; ") : "empty";
        const failed = (await box.getByText(/^Failed checks:/).innerText()).replace(/^Failed checks:\s*/, "").trim();
        const flagged = (await box.getByText(/^Flagged, not refused:/).innerText()).replace(/^Flagged, not refused:\s*/, "").trim();
        assert(failed === listed(detail.mesh.failed_checks), `failed checks ${failed} vs ${JSON.stringify(detail.mesh.failed_checks)}`);
        assert(flagged === listed(detail.mesh.flagged_checks), `flagged checks ${flagged} vs ${JSON.stringify(detail.mesh.flagged_checks)}`);
        const patchFaces = await dl("Patch faces");
        assert(JSON.stringify(Object.fromEntries(Object.entries(detail.mesh.patch_faces).map(([k, v]) => [k, String(v)]))) === JSON.stringify(patchFaces), `patch faces ${JSON.stringify(patchFaces)}`);
        await view("run-evidence-setup", box.locator("summary").first());
        // Tool versions and runs, and generated files, are folded: open them with their visible summaries.
        const toolsFold = box.locator("details", { has: page.locator("summary", { hasText: /^Tool versions and runs/ }) });
        const toolsSummary = (await toolsFold.locator("summary").innerText()).trim();
        assert(toolsSummary === `Tool versions and runs · ${detail.mesh.tool_runs.length} tool runs`, `tools summary ${toolsSummary}`);
        await toolsFold.locator("summary").click();
        const versions = await dl("Tool versions");
        assert(Object.keys(detail.mesh.tool_versions).length > 0 && JSON.stringify(versions) === JSON.stringify(detail.mesh.tool_versions), `tool versions ${JSON.stringify(versions)} vs ${JSON.stringify(detail.mesh.tool_versions)}`);
        const toolRuns = await dl("Tool runs");
        for (const [i, item] of detail.mesh.tool_runs.entries()) for (const [key, value] of Object.entries(item)) {
          if (value === null || typeof value !== "object") assert(toolRuns[`[${i}].${key}`] === (value === null ? "none" : String(value)), `tool run ${i}.${key}: ${toolRuns[`[${i}].${key}`]} vs ${value}`);
        }
        await view("run-evidence-tools", toolsFold.locator("summary"));
        const filesFold = box.locator("details", { has: page.locator("summary", { hasText: /^Generated files/ }) });
        const files = detail.mesh.files ?? {};
        assert((await filesFold.locator("summary").innerText()).trim() === `Generated files · ${Object.keys(files).length}` && Object.keys(files).length > 0, "generated files count");
        await filesFold.locator("summary").click();
        const shownFiles = await box.locator("dl[aria-label='Generated files'] > div").evaluateAll((rows) =>
          rows.map((row) => [row.querySelector("dt")?.textContent ?? "", row.querySelector("dd")?.getAttribute("title") ?? "", row.querySelector("dd")?.textContent ?? ""]));
        assert(JSON.stringify(shownFiles.map(([path, sha]) => [path, sha])) === JSON.stringify(Object.entries(files)), "generated files differ from the run record");
        assert(shownFiles.every(([, sha, short]) => short === sha.replace(/^sha256:/, "").slice(0, 12)), "file digests are not the record's");
        await view("run-evidence-files", filesFold.locator("summary"));
        return { run_id: runId, summary: summaryText, patches, settings: shownTables, failed_checks: failed, flagged_checks: flagged,
          tool_versions: versions, tool_runs: detail.mesh.tool_runs.length, files: Object.keys(files).length };
      });

      await step("geometry_change_marks_setup_and_runs_stale", async () => {
        await openGeometry();
        await lineage.getByText(/Feature history revision 1 /).waitFor();
        await inspector.locator("#feature-tube_run_1-length_mm").fill(CHANGED_LENGTH);
        await inspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
        await lineage.getByText(/Feature history revision 2 /).waitFor({ timeout: 120_000 });
        const history = await get(`${compPath()}/geometry/feature-history`);
        assert(history.sequence.features[0].params.length_mm === 250 && history.attached_candidate_id === history.candidate_id, "changed geometry not attached");
        await openMesh();
        const alert = setup.getByRole("alert");
        await alert.getByText(/Saved setup is stale/).waitFor();
        const alertText = (await alert.innerText()).trim();
        const saved = await get(`${compPath()}/cfd-mesh/setup`);
        assert(saved.stale && alertText.includes(saved.stale_reason), `stale alert ${alertText} vs API ${saved.stale_reason}`);
        const staleReason = await runBlockedBy("The saved setup is stale; map the faces again and save.");
        // Patch names do not depend on the geometry: the stale mapping's names stay in the form.
        const names = {};
        for (const label of ["Inlet", "Outlet", "Enclosure wall", "Body wall"]) names[label] = await setup.getByLabel(`${label} patch name`).inputValue();
        assert(JSON.stringify(names) === JSON.stringify({ Inlet: saved.mapping.inlet.name, Outlet: saved.mapping.outlet.name,
          "Enclosure wall": saved.mapping.enclosure_wall.name, "Body wall": saved.mapping.solid_wall.name }) && names.Inlet === "annulus_in" && names["Body wall"] === "sleeve",
          `patch names after the geometry change: ${JSON.stringify(names)} vs ${JSON.stringify(saved.mapping)}`);
        const runs = await meshRuns();
        const finished = runs.find((item) => item.run_id === runIds.finished);
        assert(finished.stale && finished.stale_reasons.includes("geometry_changed"), `finished run staleness: ${JSON.stringify(finished.stale_reasons)}`);
        const shown = (await runRow(runIds.finished).locator("td").nth(2).innerText()).trim();
        assert(shown.startsWith("Stale:") && shown.includes("the attached geometry changed after this run"), `finished run shows ${shown}`);
        const stoppedShown = (await runRow(runIds.stopped).locator("td").nth(2).innerText()).trim();
        await view("stale-setup-alert", alert);
        await view("stale-names-kept", setup.getByLabel("Inlet patch name"));
        await view("stale-runs-and-run-mesh-disabled", runsTable);
        return { setup_stale_reason: saved.stale_reason, alert: alertText, run_mesh_reason: staleReason, patch_names: names, finished_run: shown, stopped_run: stoppedShown,
          finished_api_reasons: finished.stale_reasons };
      });

      record.final_runs = (await meshRuns()).map((run) => ({ run_id: run.run_id, state: run.state, cells: run.mesh?.cells ?? null, stale_reasons: run.stale_reasons }));
      record.finished_at = new Date().toISOString();
      assert(record.page_errors.length === 0 && record.foreign_requests.length === 0,
        `${appearance} page errors or external requests: ${JSON.stringify({ page: record.page_errors, foreign: record.foreign_requests })}`);
      // Expected HTTP refusals only: the one server-refused mesh setup save (the missing roles never leave the form), and the CFD stage's tube fluid-domain read, which
      // refuses a non-pipe component (spec 216 path, not this slice). Each logs one "Failed to load resource" console line.
      const allowed = (line) => /^422 PUT .*\/cfd-mesh\/setup$/.test(line) || /^409 GET .*\/fluid-domain$/.test(line);
      const refusedSaves = record.error_responses.filter((line) => line.startsWith("422 PUT")).length;
      assert(refusedSaves === 1 && record.error_responses.every(allowed), `${appearance} unexpected HTTP errors: ${JSON.stringify(record.error_responses)}`);
      assert(record.console_errors.length === record.error_responses.length && record.console_errors.every((text) => text.startsWith("Failed to load resource")),
        `${appearance} console errors beyond the expected refusals: ${JSON.stringify(record.console_errors)}`);
    } finally {
      await context.close().catch(() => {});
      server.kill("SIGTERM");
      for (let i = 0; i < 40 && server.exitCode === null; i++) await delay(250);
      await rm(dataRoot, { recursive: true, force: true });
    }
  }
} catch (error) {
  failure = error;
  summary.failure = String(error?.stack ?? error);
} finally {
  await browser?.close().catch(() => {});
  summary.finished_at = new Date().toISOString();
  summary.passed = !failure && appearances.every((name) => summary.appearances[name]?.finished_at && summary.appearances[name].steps.every((s) => s.status === "pass"));
  await writeFile(join(evidence, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
  console.log(JSON.stringify({ evidence, passed: summary.passed, steps: Object.fromEntries(Object.entries(summary.appearances).map(([k, a]) => [k, a.steps.map((s) => `${s.status} ${s.step} ${s.seconds}s`)])) }, null, 2));
}
if (failure) { console.error(failure); process.exit(1); }
