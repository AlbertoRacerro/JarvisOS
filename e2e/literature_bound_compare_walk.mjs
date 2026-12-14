#!/usr/bin/env node
// Spec 485: browser walk of a literature-bound comparison on the readiness board (Prontezza).
// Walk criteria, on an isolated data root and a temporary copy of the fake pack whose case declares
// `published = "literature"` (no number in the case file):
// 1. From `/` in a clean browser profile, opens Prontezza via visible controls.
// 2. With a current dynamic run but no accepted datum, Confronto is red and names the missing source datum, with a
//    link to Letteratura.
// 3. After the datum is accepted, Confronto shows the published value as the accepted source datum, the
//    tolerance with its reason, and the current dynamic run.
// 4. "Registra verdetto" records a verdict within tolerance.
// 5. Zero console errors and zero page errors throughout.

import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/literature_bound_compare_walk.mjs <evidence-dir>");
  process.exit(0);
}

if (!process.argv[2]) {
  throw new Error("usage: literature_bound_compare_walk.mjs <evidence-dir>");
}

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8485);
const base = `http://127.0.0.1:${port}`;

if (!Number.isInteger(port) || port < 1 || port > 65535 || port === 8000) {
  throw new Error("Invalid proof port: cannot be 8000");
}

const evidence = resolve(process.argv[2]);
const assert = (ok, message) => {
  if (!ok) throw new Error(message);
};
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-485-data-"));
const controlDir = join(dataRoot, "control");
await mkdir(join(controlDir, "continuity", "jobs"), { recursive: true });
await mkdir(join(dataRoot, "relay-repo", ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });

// A temporary copy of the fake pack whose only case is literature-bound.
const zephyrPack = join(dataRoot, "pack");
await cp(join(backend, "tests/fixtures/packs/zephyr"), zephyrPack, { recursive: true });
await writeFile(
  join(zephyrPack, "readiness_cases.toml"),
  [
    "[[cases]]",
    'id = "generic-literature-bound-1"',
    'title = "Generic literature-bound case"',
    'workspace = "zephyr"',
    'source_title = "Generic Productivity Study"',
    'facts = ["volumetric_productivity"]',
    "",
    "[cases.compare]",
    'quantity = "volumetric_productivity"',
    'published = "literature"',
    "rel_tol = 0.05",
    'rel_tol_reason = "the paper reports one significant figure"',
    ""
  ].join("\n")
);

const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: join(controlDir, "continuity"),
  JARVIS_RELAY_REPO: join(dataRoot, "relay-repo"),
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_PACK_PATH: zephyrPack,
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay"
};
delete env.GH_TOKEN;
delete env.GITHUB_TOKEN;
delete env.JARVISOS_GITHUB_READ_TOKEN;

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();

// Initialize isolated database with default workspace
const init = spawnSync(
  python,
  ["-c", "from app.core.bootstrap import initialize_storage\ninitialize_storage(seed_default=True)"],
  { cwd: backend, env, encoding: "utf8" }
);
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);

// Seed with the backend's own test helpers: workspace, a registered source with backing text, and one current
// dynamic run whose manifest reports 0.49 kg/(m^3*d). No datum yet.
const seedPython = (code) => {
  // Python bodies are written indented with the surrounding JavaScript; drop that common indent.
  const lines = code.split("\n");
  const indent = Math.min(...lines.filter((l) => l.trim()).map((l) => l.length - l.trimStart().length));
  const source = lines.map((l) => l.slice(indent)).join("\n");
  const run = spawnSync(python, ["-c", source], { cwd: backend, env, encoding: "utf8" });
  assert(run.status === 0, `seed failed: ${run.stderr}`);
  return run.stdout.trim();
};
let seed;

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log]
});

const summary = {
  spec: "485",
  head,
  browser: null,
  started_at: new Date().toISOString(),
  console_errors: [],
  page_errors: [],
  screenshots: [],
  steps: []
};

let browser;
try {
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "backend exited prematurely");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {
      /* wait */
    }
    assert(i < 120, "backend did not become healthy in time");
    await delay(500);
  }

  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (m) => {
    if (m.type() === "error") summary.console_errors.push(m.text());
  });
  page.on("pageerror", (e) => summary.page_errors.push(String(e)));

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex")
    });
  };

  // Helper to post JSON
  const post = async (path, body) => {
    const res = await fetch(`${base}${path}`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body)
    });
    if (!res.ok) throw new Error(`${path}: ${res.status} ${await res.text()}`);
    return res.json();
  };

    // Workspace through the API, as the product creates it; then the source and the current dynamic run.
  const created = await fetch(`${base}/workspaces`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ name: "Zephyr", slug: "zephyr" })
  });
  assert(created.ok, `create workspace: ${created.status}`);
  const ws = await created.json();
  seed = JSON.parse(
    seedPython(`
  import json
  from app.modules.process_stack import draft
  from tests.test_case_dynamic_compare_441 import _process_draft, _record_dynamic_job
  from tests.test_readiness_board_303 import _create_backing_artifact, _create_source
  from app.core.paths import build_paths
  ws = "${ws.id}"
  src = _create_source(ws, "Generic Productivity Study", _create_backing_artifact(ws, "Line 1: Header\\nLine 2: productivity 0.5 g/(L*d)\\n"))
  state = _process_draft(ws, "Linea 1")
  job = _record_dynamic_job(ws, state["draft_id"], manifest={"productivity": {"volumetric_kg_m3_day": 0.49}})
  path = build_paths().data_root / "process_dynamic" / ws / job / "job.json"
  record = json.loads(path.read_text())
  record["identity"] = {"content_digest": draft.current_digest(ws, state["draft_id"])}
  path.write_text(json.dumps(record))
  print(json.dumps({"ws": ws, "src": src}))
  `)
  );

  // 1. Open Prontezza from root `/` via visible controls only
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await page.getByRole("link", { name: "Development", exact: true }).click();
  await page.getByRole("link", { name: "Prontezza", exact: true }).click();
  await page.locator(".readiness-board").waitFor();
  await shot("prontezza-board-opened");
  summary.steps.push({ step: "open_prontezza_from_root_via_visible_controls", status: "pass" });

  // 2. No accepted datum yet: Confronto names the missing source datum and links to Letteratura
  const openCompare = async () => {
    const cell = page.locator('.readiness-board__cell-button[aria-label*="Confronto"]').first();
    await cell.waitFor();
    await cell.click();
    const detail = page.locator(".readiness-board__detail");
    await detail.waitFor();
    return detail;
  };
  let detail = await openCompare();
  await detail.getByText("Manca un dato pubblicato accettato, localizzato e con unità sulla fonte per:").waitFor();
  await detail.getByText("volumetric_productivity").first().waitFor();
  await detail.getByRole("link", { name: "Apri Letteratura" }).waitFor();
  assert((await detail.locator(".readiness-board__comparison").count()) === 0, "no comparison without a datum");
  await shot("confronto-red-missing-source-datum");
  summary.steps.push({ step: "missing_datum_named_with_literature_link", status: "pass" });

  // 3. Accept the located datum on the source, then reload: the published value is the accepted source datum
  seedPython(`
from tests.test_readiness_board_303 import _create_datum
_create_datum("${seed.ws}", "${seed.src}", "volumetric_productivity", 0.5, "g/(L*d)", 2, 2)
`);
  await page.reload({ waitUntil: "networkidle" });
  await page.locator(".readiness-board").waitFor();
  detail = await openCompare();
  const table = detail.locator(".readiness-board__comparison-table");
  await table.waitFor();
  const published = await table.locator("tr", { hasText: "Pubblicato" }).innerText();
  assert(published.includes("0.5 g/(L*d)") && published.includes("(dato accettato della fonte)"),
         `published row: ${published}`);
  const tolerance = await table.locator("tr", { hasText: "Tolleranza" }).innerText();
  assert(tolerance.includes("5%") && tolerance.includes("the paper reports one significant figure"),
         `tolerance row: ${tolerance}`);
  const run = await table.locator("tr", { hasText: "Run" }).innerText();
  assert(run.includes("Linea 1"), `run row: ${run}`);
  await shot("confronto-green-accepted-source-datum");
  summary.steps.push({ step: "published_value_from_accepted_datum_with_tolerance_reason", status: "pass" });

  // 4. Record the verdict
  await detail.locator(".readiness-board__record-verdict-button").click();
  const badge = detail.locator(".readiness-board__verdict-badge");
  await badge.waitFor();
  assert((await badge.innerText()).includes("Entro tolleranza"), "badge has text 'Entro tolleranza'");
  await shot("verdict-recorded-within-tolerance");
  summary.steps.push({ step: "record_verdict_within_tolerance", status: "pass" });

  assert(summary.console_errors.length === 0, `console errors: ${JSON.stringify(summary.console_errors)}`);
  assert(summary.page_errors.length === 0, `page errors: ${JSON.stringify(summary.page_errors)}`);
  summary.passed = summary.steps.length === 4 && summary.steps.every((s) => s.status === "pass");
  await context.close();
} catch (error) {
  summary.failure = String(error.stack ?? error);
  summary.passed = false;
  throw error;
} finally {
  await browser?.close();
  server.kill("SIGTERM");
  for (let i = 0; i < 20 && server.exitCode === null; i++) await delay(250);
  if (server.exitCode === null) server.kill("SIGKILL");
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
  summary.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
}

console.log(JSON.stringify({ head, browser: summary.browser, passed: summary.passed, steps: summary.steps }));
