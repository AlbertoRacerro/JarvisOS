#!/usr/bin/env node
// Spec 454 PROCESS-PROFILES-SERVER-1: from a fresh temporary data root and visible controls only, run a steady draft
// on the real DWSIM MCP twice (one input changed in between) and check on each run's results screen that the
// "Profili lungo il flowsheet" section comes with the run's results (no /runs/*/profiles request), shows the worst
// points per basis or the backend's reasons, shows a reason wherever a value is missing, and matches the /results JSON
// the backend returned for that run. Evidence: walk.json (pass/fail per check), screenshots, backend.log.

import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/process_profiles_walk.mjs <evidence-dir>\n" +
    "needs JARVISOS_DWSIM_MCP_PATH and JARVISOS_DWSIM_MCP_SHA256 (the real DWSIM MCP); JARVISOS_PROOF_PORT (default 8483)");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: node e2e/process_profiles_walk.mjs <evidence-dir>");
if (!process.env.JARVISOS_DWSIM_MCP_PATH || !process.env.JARVISOS_DWSIM_MCP_SHA256) {
  console.error("DWSIM not configured: set JARVISOS_DWSIM_MCP_PATH and JARVISOS_DWSIM_MCP_SHA256 (this walk needs the real tool)");
  process.exit(2);
}

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8483);
const base = `http://127.0.0.1:${port}`;
if (!Number.isInteger(port) || port < 1 || port > 65535 || port === 8000) throw new Error("Invalid proof port");

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", (error) => fail(new Error(`port ${port} is in use: ${error.message}`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-454-data-"));
const controlDir = join(dataRoot, "control");
await mkdir(join(controlDir, "continuity", "jobs"), { recursive: true });
await mkdir(join(dataRoot, "relay-repo", ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });

const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: join(controlDir, "continuity"),
  JARVIS_RELAY_REPO: join(dataRoot, "relay-repo"),
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
  LANG: "C.UTF-8",
  LC_ALL: "C.UTF-8",
};
delete env.GH_TOKEN;
delete env.GITHUB_TOKEN;
delete env.JARVISOS_GITHUB_READ_TOKEN;

const init = spawnSync(python, ["-c", "from app.core.bootstrap import initialize_storage\ninitialize_storage(seed_default=True)"],
  { cwd: backend, env, encoding: "utf8" });
if (init.status !== 0) throw new Error(`storage initialization failed: ${init.stderr}`);

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", log, log] });

const walk = { spec: "454", head, browser: null, started_at: new Date().toISOString(), checks: [], runs: [], requests: [],
  console_errors: [], page_errors: [], screenshots: [] };
const check = (id, pass, detail) => {
  walk.checks.push({ id, pass: Boolean(pass), detail });
  console.log(`${pass ? "PASS" : "FAIL"} ${id}${pass ? "" : `: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`}`);
};

let browser;
try {
  for (let i = 0; ; i++) {
    if (server.exitCode !== null) throw new Error("backend exited prematurely");
    try { if ((await fetch(`${base}/health`)).ok) break; } catch { /* wait */ }
    if (i > 120) throw new Error("backend did not become healthy in time");
    await delay(500);
  }

  browser = await chromium.launch({ headless: true });
  walk.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(60_000);
  page.on("console", (m) => { if (m.type() === "error") walk.console_errors.push(m.text()); });
  page.on("pageerror", (e) => walk.page_errors.push(String(e)));
  page.on("request", (r) => walk.requests.push({ method: r.method(), url: r.url().replace(base, "") }));
  const resultsJson = {};
  page.on("response", async (r) => {
    const m = /\/runs\/([^/]+)\/results$/.exec(new URL(r.url()).pathname);
    if (m && r.request().method() === "GET" && r.ok()) resultsJson[m[1]] = await r.json().catch(() => null);
  });

  const shot = async (name) => {
    const file = join(evidence, `${String(walk.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    walk.screenshots.push({ file: file.slice(evidence.length + 1), sha256: createHash("sha256").update(await readFile(file)).digest("hex") });
  };
  const seed = (code, ...args) => {
    const result = spawnSync(python, ["-c", code, ...args], { cwd: backend, env, encoding: "utf8" });
    if (result.status !== 0) throw new Error(`seed failed: ${result.stderr}`);
  };

  // 1. From `/`: Design, a new question (this makes the workspace)
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const nav = page.getByRole("navigation", { name: "Primary navigation" });
  await nav.getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".guided-flow-bar").waitFor();
  await page.locator(".guided-flow-bar__new-btn").click();
  await page.locator('.guided-flow-bar__create-form input[type="text"]').first().fill("Profili Process");
  const created = page.waitForResponse((r) => r.request().method() === "POST" && /\/engineering\/guided-questions$/.test(r.url()));
  await page.getByRole("button", { name: "Crea domanda" }).click();
  const workspaceId = (await (await created).json()).workspace_id;
  if (!workspaceId) throw new Error("question has no workspace_id");
  await page.locator(".guided-flow-bar__question-card", { hasText: "Profili Process" }).waitFor();

  // Test setup (not part of the checks): a runnable one-heater steady draft in that workspace, as the latency walk does.
  seed([
    "import sys",
    "from app.modules.process_stack import draft",
    "from app.modules.process_stack.draft_models import AddStream, AddUnit, Connect, DraftQuantity, SetStreamSpec, SetThermo, SetUnitParams",
    "ws = sys.argv[1]",
    "state = draft.create_draft(ws, 'Profiles heater')",
    "draft.patch(ws, state['draft_id'], state['revision'], [",
    "    SetThermo(op='set_thermo', compounds=['Water'], property_package='NRTL'),",
    "    AddStream(op='add_stream', id='f', tag='Feed', x=-80, y=0),",
    "    AddUnit(op='add_unit', id='h', type='Heater', tag='Heater', x=100, y=0),",
    "    AddStream(op='add_stream', id='p', tag='Product', x=200, y=-50),",
    "    Connect(op='connect', stream='f', end='target', unit='h', port=0),",
    "    Connect(op='connect', stream='p', end='source', unit='h', port=0),",
    "    SetStreamSpec(op='set_stream_spec', stream='f', pressure=DraftQuantity(value=1.0, unit='bar'), temperature=DraftQuantity(value=300, unit='K'), mass_flow=DraftQuantity(value=0.01, unit='kg/s'), composition={'Water': 1.0}, composition_basis='mass'),",
    "    SetUnitParams(op='set_unit_params', unit='h', mode='outlet_temperature', values={'outlet_temperature': DraftQuantity(value=320, unit='K')}),",
    "])",
  ].join("\n"), workspaceId);

  // 2. Design -> the question -> Design tools > Process editor
  await page.reload({ waitUntil: "networkidle" });
  await page.locator(".guided-flow-bar__question-card", { hasText: "Profili Process" }).click();
  const tools = page.getByRole("navigation", { name: "Design tools" });
  if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible())) await tools.getByText("More Design tools").click();
  await tools.getByRole("link", { name: "Process editor", exact: true }).click();
  await page.getByRole("heading", { name: "Process workspace" }).waitFor();
  const draftTab = page.getByRole("tab", { name: "Flowsheet draft" });
  if (await draftTab.count()) await draftTab.click();
  const runButton = page.getByRole("toolbar", { name: "Process actions" }).getByRole("button", { name: "Run", exact: true });
  await runButton.waitFor();
  await page.getByText("No blockers").first().waitFor();
  await shot("process-draft-before-run");

  // 3. Run, wait for the results of the new run to be shown
  const doRun = async (label) => {
    const known = new Set(Object.keys(resultsJson));
    await runButton.click();
    await page.locator('.draft-run-button', { hasText: /Running/ }).waitFor({ timeout: 15_000 }).catch(() => undefined);
    let runId;
    for (let i = 0; i < 900 && !runId; i++) {
      runId = Object.keys(resultsJson).find((id) => !known.has(id));
      if (!runId) await delay(200);
    }
    if (!runId) throw new Error(`${label}: no /results response for a new run`);
    await page.waitForFunction((id) => document.querySelector('.draft-run-button')?.textContent?.trim() === "Run"
      && document.querySelector("[data-testid='results-profiles']") != null, runId, { timeout: 60_000 });
    return runId;
  };

  const inspectRun = async (label, runId) => {
    const view = resultsJson[runId];
    const section = page.getByTestId("results-profiles");
    if (!(await section.evaluate((el) => el.open))) await section.getByText("Profili lungo il flowsheet", { exact: true }).click();
    await shot(`${label}-profiles`);
    const profiles = view?.profiles;
    const dom = await page.evaluate(() => {
      const sec = document.querySelector("[data-testid='results-profiles']");
      const rows = [...sec.querySelectorAll("[data-testid='results-profiles-table'] tbody tr")].map((tr) => {
        const tds = [...tr.querySelectorAll("td")];
        return { segment: tds[0].innerText.trim(), stream: tds[1].innerText.trim(), path: tds[2].innerText.trim().replace(/\s+/g, " "),
          cells: tds.slice(3).map((td) => ({ text: td.innerText.trim(), title: td.getAttribute("title") })) };
      });
      const badges = [...sec.querySelectorAll("[data-testid='results-profiles-worst'] [data-profile-prop]")]
        .map((p) => ({ key: p.getAttribute("data-profile-prop"), text: p.innerText.trim().replace(/\s+/g, " ") }));
      return { visible: sec.getBoundingClientRect().height > 0, text: sec.innerText, rows, badges };
    });
    const record = { label, run_id: runId, profiles, dom };
    walk.runs.push(record);

    // (a) present with the results of this run; no profiles request
    check(`${label}.a1 section present, with profiles in the run's /results JSON`, dom.visible && profiles && Array.isArray(profiles.segments), { visible: dom.visible, keys: profiles && Object.keys(profiles) });
    check(`${label}.a2 /results JSON is the run's own`, view?.run_id === runId, { view_run: view?.run_id, runId });

    // (b) rows exist and the worst points are per basis or the backend's reason
    check(`${label}.b1 table rows exist (one per backend segment)`, dom.rows.length > 0 && dom.rows.length === profiles.segments.length, { rows: dom.rows.length, segments: profiles.segments.length });
    const gas = profiles.worst_points.gas_buildup;
    const bases = Object.entries(gas.by_basis ?? {});
    let gasOk;
    if (bases.length) {
      gasOk = bases.every(([basis, w]) => {
        const badge = dom.badges.find((b) => b.key === `gas-${basis}`);
        return badge && (w.status === "available" ? badge.text.includes(w.stream_tag) : !w.reason || badge.text.includes(w.reason));
      });
    } else {
      const badge = dom.badges.find((b) => b.key === "gas");
      gasOk = Boolean(badge) && Boolean(gas.reason) && badge.text.includes(gas.reason);
    }
    check(`${label}.b2 gas worst points per basis (${bases.map(([b]) => b).join(", ") || "none"}) or the backend's reason`, gasOk,
      { by_basis: gas.by_basis, reason: gas.reason, badges: dom.badges });

    // (c) every missing value has its reason visible
    const missing = [];
    profiles.segments.forEach((seg, i) => {
      for (const [prop, idx] of [["gas_buildup", 0], ["ph", 1], ["temperature", 2], ["pressure", 3]]) {
        if (seg[prop].value === null) missing.push({ stream: seg.stream_tag, prop, reason: seg[prop].reason, cell: dom.rows[i]?.cells[idx] });
      }
    });
    for (const [key, w] of [["ph", profiles.worst_points.ph], ["temp", profiles.worst_points.temperature], ["pres", profiles.worst_points.pressure]]) {
      if (w.status !== "available") missing.push({ stream: null, prop: key, reason: w.reason, badge: dom.badges.find((b) => b.key === key) });
    }
    const reasonVisible = (m) => Boolean(m.reason) && (m.cell ? dom.text.includes(m.reason) : m.badge?.text.includes(m.reason));
    record.missing = missing;
    check(`${label}.c missing values (${missing.length}) each show a visible reason`, missing.every(reasonVisible),
      missing.filter((m) => !reasonVisible(m)));

    // DOM == the backend JSON of this run
    const num = (text) => Number.parseFloat(text.replace(/\s/g, "").replace(",", "."));
    const close = (shown, value) => Number.isFinite(shown) && Math.abs(shown - value) <= Math.max(0.01 * Math.abs(value), 0.02);
    const mismatches = [];
    profiles.segments.forEach((seg, i) => {
      const row = dom.rows[i];
      if (!row) return mismatches.push({ i, missing_row: true });
      if (row.stream !== seg.stream_tag) mismatches.push({ i, stream: [row.stream, seg.stream_tag] });
      if (!row.segment.includes(`Segmento ${seg.segment_index} `)) mismatches.push({ i, segment: [row.segment, seg.segment_index] });
      const path = `${seg.from_unit ?? "feed"} → ${seg.to_unit ?? "product"}`;
      if (row.path !== path) mismatches.push({ i, path: [row.path, path] });
      ["gas_buildup", "ph", "temperature", "pressure"].forEach((prop, idx) => {
        const q = seg[prop];
        const cell = row.cells[idx];
        if (q.value === null) { if (!cell.text.startsWith("non calcolato")) mismatches.push({ i, prop, cell: cell.text, expected: "non calcolato" }); }
        else if (!close(num(cell.text), q.value)) mismatches.push({ i, prop, cell: cell.text, value: q.value });
      });
    });
    check(`${label}.d DOM rows equal this run's /results JSON`, mismatches.length === 0, mismatches);
    return record;
  };

  // Run 1
  const run1 = await doRun("run1");
  await shot("run1-done");
  const r1 = await inspectRun("run1", run1);

  // Change one input through visible controls: Feed temperature 300 K -> 310 K
  await page.getByTestId("results-profiles-table").getByRole("button", { name: "Feed", exact: true }).first().click();
  const temperature = page.getByRole("textbox", { name: "Temperature", exact: true });
  await temperature.waitFor();
  await temperature.fill("310");
  await page.getByRole("button", { name: "Apply conditions" }).click();
  await page.getByText("No blockers").first().waitFor();
  await shot("input-changed");

  // Run 2
  const run2 = await doRun("run2");
  check("runs.different run ids", run1 !== run2, { run1, run2 });
  await shot("run2-done");
  const r2 = await inspectRun("run2", run2);

  // Cross-run: each DOM came from its own run's response, and the two runs differ only as the backend returned them
  const sameJson = JSON.stringify(r1.profiles) === JSON.stringify(r2.profiles);
  const sameDom = JSON.stringify(r1.dom.rows) === JSON.stringify(r2.dom.rows) && JSON.stringify(r1.dom.badges) === JSON.stringify(r2.dom.badges);
  check("cross.e run1 vs run2: DOM differs exactly when the backend profiles differ", sameJson === sameDom, { sameJson, sameDom });
  check("cross.e2 run2 profiles carry run2's own temperatures (input change visible)", !sameJson, "backend profiles identical for both runs");

  // (a, network) no profiles route is ever requested
  const profileRequests = walk.requests.filter((r) => /\/runs\/[^/]+\/profiles/.test(r.url));
  const resultsRequests = walk.requests.filter((r) => /\/runs\/[^/]+\/results$/.test(r.url));
  check("a.net no request to /runs/*/profiles", profileRequests.length === 0, profileRequests);
  check("a.net the run results were requested (one request per run view)", resultsRequests.length >= 2, resultsRequests);

  check("console and page errors absent", !walk.console_errors.length && !walk.page_errors.length, { console: walk.console_errors, page: walk.page_errors });
  walk.note = "The editor shows the latest run's results only (no run picker); run 1 is inspected right after its run, run 2 after the input change and second run.";
} catch (error) {
  walk.fatal = String(error?.stack ?? error);
  check("walk completed", false, walk.fatal);

} finally {
  walk.completed_at = new Date().toISOString();
  walk.pass = walk.checks.length > 0 && walk.checks.every((c) => c.pass) && !walk.fatal;
  await writeFile(join(evidence, "walk.json"), JSON.stringify(walk, null, 2), "utf8");
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await delay(1000);
  if (server.exitCode === null) server.kill("SIGKILL");
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
  console.log(walk.pass ? `WALK PASS: ${evidence}` : `WALK FAIL: ${evidence}`);
  process.exitCode = walk.pass ? 0 : 1;
}
