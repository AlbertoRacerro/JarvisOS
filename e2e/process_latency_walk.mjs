#!/usr/bin/env node
// Spec 481 slice 1: PROCESS-LATENCY-1 measurement walk, on the real installed DWSIM (no fake fallback).
// From `/` with visible controls only: three native DWSIM case creations, three native edits (Add unit) and three
// draft steady solves from the Process editor. For each action it records the click time, the matching
// PerformanceResourceTiming (responseEnd, serverTiming) and the time of the next paint after the changed element
// appears, then writes latency.json (raw samples) and latency.md (medians) to the evidence directory.

import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/process_latency_walk.mjs <evidence-dir> [<data-root-copy>]\n" +
    "needs JARVISOS_DWSIM_MCP_PATH and JARVISOS_DWSIM_MCP_SHA256 (the real DWSIM MCP); optional JARVISOS_WALK_REPEATS (default 3)");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: node e2e/process_latency_walk.mjs <evidence-dir> [<data-root-copy>]");
if (!process.env.JARVISOS_DWSIM_MCP_PATH || !process.env.JARVISOS_DWSIM_MCP_SHA256) {
  console.error("DWSIM not configured: set JARVISOS_DWSIM_MCP_PATH and JARVISOS_DWSIM_MCP_SHA256 (this walk measures the real tool)");
  process.exit(2);
}

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8481);
const base = `http://127.0.0.1:${port}`;
const repeats = Number(process.env.JARVISOS_WALK_REPEATS ?? 3);

if (!Number.isInteger(port) || port < 1 || port > 65535 || port === 8000) throw new Error("Invalid proof port");

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", (error) => fail(new Error(`port ${port} is in use: ${error.message}`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const sourceRoot = process.argv[3] ? resolve(process.argv[3]) : null;
// Spec 377: a source data root inside or containing the private vault is refused before it is read.
if (sourceRoot && spawnSync("python3", [resolve(root, "scripts/vault_guard.py"), "check", sourceRoot], { stdio: "inherit" }).status !== 0) {
  throw new Error("source data root refused by the vault guard");
}
const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-481-data-"));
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

if (sourceRoot) {
  await cp(sourceRoot, dataRoot, { recursive: true, filter: (p) => !/jarvisos\.db(-wal|-shm|-journal)?$/.test(p) });
  const snapshot = spawnSync(python, ["-I", "-c", [
    "import sqlite3,sys",
    "src=sqlite3.connect('file:'+sys.argv[2]+'/jarvisos.db?mode=ro',uri=True); dst=sqlite3.connect(sys.argv[1]+'/jarvisos.db'); src.backup(dst)",
    "n=dst.execute(\"UPDATE artifacts SET stored_path=? || substr(stored_path, ?) WHERE stored_path LIKE ? || '%'\",(sys.argv[1],len(sys.argv[2])+1,sys.argv[2])).rowcount",
    "dst.commit(); print(n)",
  ].join("\n"), dataRoot, sourceRoot], { encoding: "utf8" });
  if (snapshot.status !== 0) throw new Error(`snapshot failed: ${snapshot.stderr}`);
} else {
  const init = spawnSync(python, ["-c", "from app.core.bootstrap import initialize_storage\ninitialize_storage(seed_default=True)"],
    { cwd: backend, env, encoding: "utf8" });
  if (init.status !== 0) throw new Error(`storage initialization failed: ${init.stderr}`);
}

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", log, log] });

const summary = { spec: "481", slice: 1, head, browser: null, started_at: new Date().toISOString(), console_errors: [], page_errors: [], screenshots: [], samples: [] };

const median = (values) => {
  const sorted = values.filter((v) => typeof v === "number" && Number.isFinite(v)).sort((a, b) => a - b);
  if (!sorted.length) return null;
  const mid = sorted.length >> 1;
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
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
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(60_000);
  page.on("console", (m) => { if (m.type() === "error") summary.console_errors.push(m.text()); });
  page.on("pageerror", (e) => summary.page_errors.push(String(e)));

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({ file: file.slice(evidence.length + 1), sha256: createHash("sha256").update(await readFile(file)).digest("hex") });
  };
  const seed = (code, ...args) => {
    const result = spawnSync(python, ["-c", code, ...args], { cwd: backend, env, encoding: "utf8" });
    if (result.status !== 0) throw new Error(`seed failed: ${result.stderr}`);
  };

  // Click the control in the page and wait there, so neither the click time nor the paint time includes Playwright's
  // polling: t_click is taken just before click(), t_visible when `done()` first holds, t_paint after two animation frames.
  const measured = (name, control, doneSource, { timeout = 120_000 } = {}) => async () => {
    const handle = await control.elementHandle();
    const sample = await handle.evaluate(async (el, { doneSource, timeout }) => {
      const done = new Function(`return (${doneSource})`)();
      let seenBusy = false;
      const poll = () => { try { return Boolean(done({ markBusy: () => { seenBusy = true; } })); } catch { return false; } };
      const visible = new Promise((ok, fail) => {
        const watchdog = setTimeout(() => { observer.disconnect(); clearInterval(timer); fail(new Error("changed element never appeared")); }, timeout);
        const finish = () => { clearTimeout(watchdog); clearInterval(timer); observer.disconnect(); ok(performance.now()); };
        const check = () => { if (poll()) finish(); };
        const observer = new MutationObserver(check);
        observer.observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true });
        const timer = setInterval(check, 20);
      });
      const tClick = performance.now();
      el.click();
      const tVisible = await visible;
      await new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok)));
      const tPaint = performance.now();
      return { tClick, tVisible, tPaint, seenBusy };
    }, { doneSource, timeout });
    await handle.dispose();
    const entries = await page.evaluate((tClick) => performance.getEntriesByType("resource")
      .filter((e) => e.startTime >= tClick - 1 && /\/process\//.test(e.name))
      .map((e) => ({ url: e.name.replace(/^https?:\/\/[^/]+/, "").replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ":id"), startTime: e.startTime, responseEnd: e.responseEnd,
        serverTiming: e.serverTiming.map((s) => ({ name: s.name, duration: s.duration })) })), sample.tClick);
    return { action: name, ...sample, entries };
  };

  const record = (sample, extra = {}) => { summary.samples.push({ ...sample, ...extra }); };

  // 1. Open root, create a question through the visible form (this makes the workspace), seed requirement, source
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const nav = page.getByRole("navigation", { name: "Primary navigation" });
  await nav.getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".guided-flow-bar").waitFor();
  await page.locator(".guided-flow-bar__new-btn").click();
  await page.locator('.guided-flow-bar__create-form input[type="text"]').first().fill("Latenza Process");
  const created = page.waitForResponse((r) => r.request().method() === "POST" && /\/engineering\/guided-questions$/.test(r.url()));
  await page.getByRole("button", { name: "Crea domanda" }).click();
  const workspaceId = (await (await created).json()).workspace_id;
  if (!workspaceId) throw new Error("question has no workspace_id");
  await page.locator(".guided-flow-bar__question-card", { hasText: "Latenza Process" }).waitFor();

  // Test setup (not measured): a runnable one-heater draft in that workspace, so Run is enabled in the draft UI.
  seed([
    "import sys",
    "from app.modules.process_stack import draft",
    "from app.modules.process_stack.draft_models import AddStream, AddUnit, Connect, DraftQuantity, SetStreamSpec, SetThermo, SetUnitParams",
    "ws = sys.argv[1]",
    "state = draft.create_draft(ws, 'Latency heater')",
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

  // 2. Reach the Process editor from `/`: Design, the question, Design tools > Process editor
  await page.reload({ waitUntil: "networkidle" });
  await page.locator(".guided-flow-bar__question-card", { hasText: "Latenza Process" }).click();
  const tools = page.getByRole("navigation", { name: "Design tools" });
  if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible())) await tools.getByText("More Design tools").click();
  await tools.getByRole("link", { name: "Process editor", exact: true }).click();
  await page.getByRole("heading", { name: "Process workspace" }).waitFor();

  // 3. Native DWSIM case editor: Advanced > Native DWSIM cases
  await page.getByText("Advanced · Native DWSIM cases").click();
  await page.getByRole("tab", { name: "Native DWSIM cases (advanced)" }).click();
  const caseSelect = page.getByRole("combobox", { name: "DWSIM case" });
  await caseSelect.waitFor();
  await shot("native-editor-open");

  for (let n = 1; n <= repeats; n++) {
    await page.getByRole("textbox", { name: "New case name" }).fill(`Latency case ${n}`);
    const previous = await caseSelect.inputValue();
    const sample = await measured("native_create_case", page.getByRole("button", { name: "New blank case" }),
      `(ctx) => { const s = document.querySelector('select[aria-label="DWSIM case"]'); const b = [...document.querySelectorAll('button')].find((x) => x.textContent.trim() === 'New blank case');
        return s && b && !b.disabled && s.value !== ${JSON.stringify(previous)} && !!document.querySelector('[aria-label="DWSIM palette"] button:not([disabled])'); }`)();
    record(sample, { repeat: n });
    if (n === repeats) await shot("native-create-case");
  }
  for (let n = 1; n <= repeats; n++) {
    const tag = `LatUnit${n}`;
    await page.getByRole("textbox", { name: "Object tag" }).fill(tag);
    const sample = await measured("native_edit_add_unit", page.getByRole("button", { name: "Add unit", exact: true }),
      `() => !!document.querySelector('[aria-label^="${tag}, "]')`)();
    record(sample, { repeat: n });
    if (n === repeats) await shot("native-edit-add-unit");
  }

  // 4. Draft Process run (steady solve) from the normal draft UI; the console shows the "Timing: ..." line
  await page.getByRole("tab", { name: "Flowsheet draft" }).click();
  const runButton = page.getByRole("toolbar", { name: "Process actions" }).getByRole("button", { name: "Run", exact: true });
  await runButton.waitFor();
  await page.getByText("No blockers").first().waitFor();
  for (let n = 1; n <= repeats; n++) {
    const sample = await measured("draft_run_steady", runButton,
      // a fresh "Timing:" paragraph (new node or new text) after the run has been seen busy, with the button back to "Run"
      `(ctx) => { const btn = document.querySelector('.draft-run-button'); if (btn && /Running/.test(btn.textContent)) { window.__latBusy = true; }
        const timing = [...document.querySelectorAll('.solver-console p.draft-hint')].find((p) => p.textContent.startsWith('Timing:'));
        if (!timing) return false;
        if (window.__latBusy !== true) return false;
        return btn && btn.textContent.trim() === 'Run' && (timing !== window.__latTiming || timing.textContent !== window.__latTimingText); }`)().catch(async (error) => { await shot(`draft-run-${n}-failed`); throw error; });
    const timingText = await page.evaluate(() => {
      const timing = [...document.querySelectorAll(".solver-console p.draft-hint")].find((p) => p.textContent.startsWith("Timing:"));
      window.__latBusy = false; window.__latTiming = timing ?? null; window.__latTimingText = timing?.textContent ?? null;
      return timing?.textContent ?? null;
    });
    if (!timingText || !(await page.locator(".solver-console p.draft-hint", { hasText: "Timing:" }).first().isVisible())) throw new Error("Timing line is not visible after the draft run");
    const spans = {};
    for (const part of timingText.replace(/^Timing:\s*/, "").split(" · ")) {
      const m = /^(.+) ([0-9.]+) s$/.exec(part.trim());
      if (m) spans[m[1].replace(/ /g, "_")] = Number(m[2]);
    }
    record(sample, { repeat: n, timing_line: timingText, timing_spans_s: spans });
    if (n === repeats) await shot("draft-run-timing");
  }

  if (summary.console_errors.length) throw new Error(`Console errors during walk: ${JSON.stringify(summary.console_errors)}`);
  if (summary.page_errors.length) throw new Error(`Page errors during walk: ${JSON.stringify(summary.page_errors)}`);

  // 5. Aggregate
  const server_ms = (sample, name) => {
    if (sample.action === "draft_run_steady") {
      const v = sample.timing_spans_s?.[name];
      return v == null ? null : v * 1000;
    }
    let sum = null;
    for (const entry of sample.entries) for (const t of entry.serverTiming) if (t.name === name) sum = (sum ?? 0) + t.duration;
    return sum;
  };
  const callSum = (sample) => {
    const names = new Set();
    for (const entry of sample.entries) for (const t of entry.serverTiming) if (t.name.startsWith("call_")) names.add(t.name);
    for (const name of Object.keys(sample.timing_spans_s ?? {})) if (name.startsWith("call_")) names.add(name);
    let sum = null;
    for (const name of names) sum = (sum ?? 0) + (server_ms(sample, name) ?? 0);
    return sum;
  };
  // The matching response: the last process response ending before the element became visible (the one that carried the change).
  const primaryResponseEnd = (sample) => sample.entries.length ? Math.max(...sample.entries.map((e) => e.responseEnd)) : null;
  // Draft runs: the request that started the solve (it returns before the work runs); the later polls only observe it.
  const firstEnd = (sample) => {
    const starter = sample.entries.find((e) => /\/solves$/.test(e.url));
    return starter ? starter.responseEnd : primaryResponseEnd(sample);
  };
  const rows = [];
  for (const action of ["native_create_case", "native_edit_add_unit", "draft_run_steady"]) {
    const samples = summary.samples.filter((s) => s.action === action);
    for (const s of samples) {
      const end = primaryResponseEnd(s);
      s.derived = {
        click_to_response_ms: firstEnd(s) == null ? null : firstEnd(s) - s.tClick,
        click_to_last_response_ms: end == null ? null : end - s.tClick,
        click_to_visible_ms: s.tVisible - s.tClick,
        server_total_ms: action === "draft_run_steady" ? Object.values(s.timing_spans_s ?? {}).reduce((a, b) => a + b * 1000, 0) || null : server_ms(s, "total"),
        start_ms: server_ms(s, "start"), digest_ms: server_ms(s, "digest"), calls_ms: callSum(s),
        case_load_ms: server_ms(s, "case_load"), save_ms: server_ms(s, "save"), projection_ms: server_ms(s, "projection"),
        response_to_paint_ms: end == null ? null : s.tPaint - end,
        click_to_paint_ms: s.tPaint - s.tClick,
      };
      const total = s.derived.server_total_ms;
      s.derived.start_digest_share = total && (s.derived.start_ms != null || s.derived.digest_ms != null)
        ? ((s.derived.start_ms ?? 0) + (s.derived.digest_ms ?? 0)) / total : null;
    }
    const med = (key) => median(samples.map((s) => s.derived[key]));
    rows.push({ action, n: samples.length, median: Object.fromEntries(Object.keys(samples[0].derived).map((k) => [k, med(k)])) });
  }
  summary.medians = rows;

  const f = (v) => (v == null ? "n/a" : v.toFixed(1));
  const pct = (v) => (v == null ? "n/a" : `${(v * 100).toFixed(1)} %`);
  const md = [
    "# PROCESS-LATENCY-1 measurements",
    "",
    `Head ${head}; ${summary.browser}; installed DWSIM MCP; median of ${repeats} per action; milliseconds.`,
    "",
    "| action | click→response | server total | start | digest | call_* (sum) | case_load | save | projection | response→paint | click→paint | (start+digest)/total |",
    "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ...rows.map((r) => { const m = r.median; return `| ${r.action} | ${f(m.click_to_response_ms)} | ${f(m.server_total_ms)} | ${f(m.start_ms)} | ${f(m.digest_ms)} | ${f(m.calls_ms)} | ${f(m.case_load_ms)} | ${f(m.save_ms)} | ${f(m.projection_ms)} | ${f(m.response_to_paint_ms)} | ${f(m.click_to_paint_ms)} | ${pct(m.start_digest_share)} |`; }),
    "",
    "native_*: server columns sum every /process/ response of the action (a create is a POST plus the projection load); click→response is the last of them.",
    "draft_run_steady: solve_jobs returns before the work runs, so the work has no Server-Timing header; click→response is the POST that started the solve, the server columns are the spans of the Solver console \"Timing:\" line, `server total` is their sum, and response→paint is measured from the last poll that carried the finished run (click→paint is when its Timing line was painted).",
    "",
    "Timing lines read from the console:",
    ...summary.samples.filter((s) => s.timing_line).map((s) => `- run ${s.repeat}: ${s.timing_line}`),
    "",
  ].join("\n");
  await writeFile(join(evidence, "latency.md"), md, "utf8");
  await writeFile(join(evidence, "latency.json"), JSON.stringify({ head, browser: summary.browser, repeats, samples: summary.samples, medians: rows }, null, 2), "utf8");
  summary.completed_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2), "utf8");
  console.log(md);
  console.log(`WALK PASS: ${evidence}`);
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await delay(1000);
  if (server.exitCode === null) server.kill("SIGKILL");
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
}
