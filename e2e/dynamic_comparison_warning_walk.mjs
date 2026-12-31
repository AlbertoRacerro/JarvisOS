#!/usr/bin/env node
// Clean-profile browser walk for Dynamic Studio comparison goals and warning/event jumps.
// Uses the existing e2e harness (private backend on a temporary data root, Chromium via Playwright).
// Without a <data-root-copy>, deterministically seeds an isolated synthetic fixture via the real
// backend (two photobioreactor units PBR_A/PBR_B, two succeeded digest-verified runs with distinct
// KPIs, and a multi-target type="actions" event_log entry at 86400 s).
// Covers both changed surfaces from `/` via visible controls (no localStorage inspection as proof):
//   1. Compare runs: signed absolute + signed relative KPI deltas, goal selector, verdict flip
//      higher <-> lower, and restored goal selector value after reload and reopening Compare.
//   2. Runs and results -> multi-target action event jump (keyboard Enter activation):
//      individually labelled jumps with type and target, auto-opening Plant overview, visible
//      correct TimeBar instant, visible equipment identity (PBR_B), manual override to PBR_A,
//      run/selection preservation across tab remount, and no stale jump overriding PBR_A.
// Usage:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   node e2e/dynamic_comparison_warning_walk.mjs <evidence-dir> [<data-root-copy>]

import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log(
    "node e2e/dynamic_comparison_warning_walk.mjs <evidence-dir> [<data-root-copy>]\n" +
      "JARVISOS_PROOF_PORT (default 8473)",
  );
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8473);
const assert = (cond, msg) => {
  if (!cond) throw new Error(msg);
};
assert(Number.isInteger(port) && port >= 1 && port <= 65535 && port !== 8000, `invalid proof port: ${port}`);
assert(process.argv[2], "usage: node e2e/dynamic_comparison_warning_walk.mjs <evidence-dir> [<data-root-copy>]");

const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });
const sourceRoot = process.argv[3] ? resolve(process.argv[3]) : null;
if (
  sourceRoot &&
  spawnSync("python3", [resolve(root, "scripts/vault_guard.py"), "check", sourceRoot], { stdio: "inherit" }).status !== 0
) {
  throw new Error("source data root refused by the vault guard");
}

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", (err) => fail(new Error(`port ${port} is in use: ${err.message}`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-dynamic-compare-warn-"));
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
  await cp(sourceRoot, dataRoot, {
    recursive: true,
    filter: (p) => !/jarvisos\.db(-wal|-shm|-journal)?$/.test(p),
  });
  const snapshot = spawnSync(
    python,
    [
      "-I",
      "-c",
      [
        "import sqlite3,sys",
        "src=sqlite3.connect('file:'+sys.argv[2]+'/jarvisos.db?mode=ro',uri=True); dst=sqlite3.connect(sys.argv[1]+'/jarvisos.db'); src.backup(dst)",
        'n=dst.execute("UPDATE artifacts SET stored_path=? || substr(stored_path, ?) WHERE stored_path LIKE ? || \'%\'",(sys.argv[1],len(sys.argv[2])+1,sys.argv[2])).rowcount',
        "dst.commit(); print(n)",
      ].join("\n"),
      dataRoot,
      sourceRoot,
    ],
    { encoding: "utf8" },
  );
  assert(snapshot.status === 0, `snapshot failed: ${snapshot.stderr}`);
} else {
  const init = spawnSync(
    python,
    ["-c", "from app.core.bootstrap import initialize_storage; initialize_storage(seed_default=True)"],
    { cwd: backend, env, encoding: "utf8" },
  );
  assert(init.status === 0, `storage initialization failed: ${init.stderr}`);
}

const seedSyntheticFixture = (workspaceId) => {
  const script = [
    "import hashlib, json, os, sys",
    "from pathlib import Path",
    "from uuid import uuid4",
    "import numpy as np",
    "from app.core.database import open_sqlite_connection",
    "from app.core.paths import build_paths",
    "from app.modules.environment import profiles",
    "from app.modules.events.service import utc_now",
    "from app.modules.process_stack import draft, dynamic_jobs",
    "from app.modules.process_stack.draft_models import AddUnit, AddStream, Connect, SetThermo, SetStreamSpec, SetStreamCulture, SetUnitParams, SetScenario, DraftQuantity",
    "from tests.plumbing_170_support import pbr_quantities",
    "ws = sys.argv[1]",
    "now = utc_now()",
    "with open_sqlite_connection() as c:",
    "    c.execute(\"INSERT INTO requirements (id, workspace_id, statement, status, created_at, updated_at) VALUES (?, ?, 'Produttivita minima', 'active', ?, ?)\", (str(uuid4()), ws, now, now))",
    "    c.execute(\"INSERT INTO literature_sources (id, workspace_id, title, source_kind, state, created_at, updated_at) VALUES (?, ?, 'Manuale', 'book', 'accepted', ?, ?)\", (str(uuid4()), ws, now, now))",
    "    c.commit()",
    "stamps = ['2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z', '2026-01-03T00:00:00Z']",
    "profile = profiles.create_profile(ws, name='Dynamic walk profile', timestamps=stamps, channels={'par': [500.0, 500.0, 500.0]}, resolution_minutes=1440, provenance={'kind': 'deterministic_test'})",
    "d = draft.create_draft(ws, 'Dynamic walk synthetic')",
    "did = d['draft_id']",
    "ops = [",
    "    SetThermo(op='set_thermo', compounds=['Water'], property_package='NRTL'),",
    "    AddStream(op='add_stream', id='feed', tag='Feed', x=0, y=0),",
    "    AddUnit(op='add_unit', id='pbr_a', type='PhotobioreactorT1', tag='PBR_A', x=120, y=0),",
    "    AddUnit(op='add_unit', id='pbr_b', type='PhotobioreactorT1', tag='PBR_B', x=320, y=0),",
    "    AddStream(op='add_stream', id='product', tag='Product', x=500, y=0),",
    "    Connect(op='connect', stream='feed', end='target', unit='pbr_a', port=0),",
    "    Connect(op='connect', stream='product', end='source', unit='pbr_b', port=0),",
    "    SetStreamSpec(op='set_stream_spec', stream='feed', pressure=DraftQuantity(value=1.0, unit='bar'), temperature=DraftQuantity(value=298.15, unit='K'), mass_flow=DraftQuantity(value=0.001, unit='kg/s'), composition={'Water': 1.0}, composition_basis='mass'),",
    "    SetStreamCulture(op='set_stream_culture', stream='feed', culture={'biomass': DraftQuantity(value=0.0, unit='kg/m3'), 'nitrogen': DraftQuantity(value=0.05, unit='kg/m3'), 'oxygen': DraftQuantity(value=0.0, unit='kg/m3'), 'salinity': DraftQuantity(value=35.0, unit='g/kg')}),",
    "    SetUnitParams(op='set_unit_params', unit='pbr_a', values=pbr_quantities()),",
    "    SetUnitParams(op='set_unit_params', unit='pbr_b', values=pbr_quantities()),",
    "    SetScenario(op='set_scenario', id='synth', value={'units': ['PBR_A', 'PBR_B'], 'profiles': [{'profile_id': profile['profile_id'], 'digest': profile['digest']}], 'start_utc': '2026-01-01T00:00:00Z', 'end_utc': '2026-01-03T00:00:00Z', 'output_cadence_s': 3600, 'controller_cadence_s': 300, 'fidelity': 'T1', 'solver_method': 'BDF', 'rtol': 1e-6, 'atol': 1e-9, 'temperature_source': 'unit_mean', 'par_scale': 1.0, 'downstream_enabled': False, 'initial': {'PBR_A': {'X': 0.2, 'N': 0.05, 'O2': 0.008}, 'PBR_B': {'X': 0.2, 'N': 0.05, 'O2': 0.008}}, 'feed_flows': {}, 'circulation': {}}),",
    "]",
    "d = draft.patch(ws, did, d['revision'], ops)",
    "doc = draft.load_revision(draft.draft_dir(ws, did), d['revision'])['document']",
    "cdigest = draft.content_digest(doc)",
    "scdigest = draft.scenario_content_digest(doc, 'synth')",
    "t = np.array([0.0, 43200.0, 86400.0, 129600.0, 172800.0], dtype=np.float64)",
    "par = np.array([0.0, 700.0, 0.0, 650.0, 0.0], dtype=np.float64)",
    "def write_run(job_id, created_at, harvest_end, xa_end, xb_end, events):",
    "    directory = build_paths().data_root / 'process_dynamic' / ws / job_id",
    "    directory.mkdir(parents=True, exist_ok=True)",
    "    arrays = {",
    "        't_s': t,",
    "        'par': par,",
    "        'PBR_A_X': np.linspace(0.2, xa_end, len(t)),",
    "        'PBR_B_X': np.linspace(0.2, xb_end, len(t)),",
    "        'harvest_X_kg': np.linspace(0.0, harvest_end, len(t)),",
    "    }",
    "    channels = {'t_s': 's', 'par': 'umol/(m2*s)', 'PBR_A_X': 'kg/m3', 'PBR_B_X': 'kg/m3', 'harvest_X_kg': 'kg'}",
    "    manifest = {",
    "        'fidelity': 'T1',",
    "        'snapshot_digest': f'snap-{job_id}',",
    "        'draft_revision': d['revision'],",
    "        'content_digest': cdigest,",
    "        'scenario_id': 'synth',",
    "        'channels': channels,",
    "        'units': [{'tag': 'PBR_A'}, {'tag': 'PBR_B'}],",
    "        'solver': {'method': 'BDF', 'rtol': 1e-6, 'atol': 1e-9, 'owner': 'synthetic-walk'},",
    "        'event_log': events,",
    "        'controller_log': [],",
    "        'downstream_outcomes': [],",
    "        'balances': {'aggregate': {'X': {'residual_abs_kg': 0.0, 'residual_rel': 0.0}}, 'asserted': True},",
    "        'productivity': {'harvest_kg': float(harvest_end), 'volumetric_kg_m3_day': float(harvest_end / 2.0), 'areal_kg_m2_day': None, 'areal_unavailable_reason': 'synthetic fixture'},",
    "    }",
    "    artifacts = dynamic_jobs._write_artifacts(directory, arrays, manifest)",
    "    record = {",
    "        'job_id': job_id,",
    "        'workspace_id': ws,",
    "        'draft_id': did,",
    "        'scenario_id': 'synth',",
    "        'status': 'succeeded',",
    "        'progress': 1.0,",
    "        'created_at': created_at,",
    "        'finished_at': created_at,",
    "        'snapshot_digest': f'snap-{job_id}',",
    "        'artifacts': artifacts,",
    "        'identity': {",
    "            'workspace_id': ws, 'draft_id': did, 'draft_revision': d['revision'],",
    "            'content_digest': cdigest, 'run_content_digest': scdigest,",
    "            'snapshot_digest': f'snap-{job_id}', 'scenario_id': 'synth',",
    "            'card_refs': [], 'profile_refs': [],",
    "        },",
    "    }",
    "    dynamic_jobs._atomic_json(directory / 'job.json', record)",
    "events_a = [{",
    "    'order': 0, 'declared_order': 0, 'repeat_k': 0, 'time_s': 86400.0,",
    "    'type': 'actions', 'semantics': 'conservative_inventory_actions',",
    "    'actions': [",
    "        {'type': 'draw', 'tank': 'PBR_A', 'loop': 'L1', 'volume_m3': 0.2},",
    "        {'type': 'refill', 'tank': 'PBR_B', 'loop': 'L2', 'volume_m3': 0.2},",
    "    ],",
    "    'balance': {'closed': True},",
    "}]",
    "write_run('synth-a-run', '2026-01-01T01:00:00Z', 2.0, 0.5, 0.4, events_a)",
    "write_run('synth-b-run', '2026-01-01T02:00:00Z', 3.0, 0.8, 0.7, [])",
    "print(json.dumps({'draft_id': did, 'run_a': 'synth-a-run', 'run_b': 'synth-b-run'}))",
  ].join("\n");
  const result = spawnSync(python, ["-c", script, workspaceId], { cwd: backend, env, encoding: "utf8" });
  assert(result.status === 0, `synthetic fixture seed failed: ${result.stderr}`);
  return JSON.parse(result.stdout.trim());
};

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

const summary = {
  walk: "dynamic_comparison_warning_walk",
  head,
  browser: null,
  started_at: new Date().toISOString(),
  page_errors: [],
  http_5xx: [],
  screenshots: [],
  checks: [],
};
let browser;

try {
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "backend exited prematurely");
    try {
      const res = await fetch(`${base}/health`);
      if (res.ok) break;
    } catch {
      // wait
    }
    assert(i < 120, "backend did not become healthy in time");
    await delay(500);
  }

  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("pageerror", (err) => summary.page_errors.push(String(err)));
  page.on("response", (res) => {
    if (res.status() >= 500) summary.http_5xx.push(`${res.status()} ${res.url()}`);
  });

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };
  const record = (name, detail) => summary.checks.push({ name, status: "pass", detail });

  // 1. Enter from `/` -> Design. For a clean isolated run, create a guided question and seed
  // the deterministic synthetic fixture in the temporary data root.
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await shot("root");
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  await page.getByRole("navigation", { name: "Sezioni del progetto" }).getByRole("button", { name: "Modello 3D" }).click();
  const guidedSummary = page.locator("summary", { hasText: "Percorso guidato" });
  await guidedSummary.waitFor();
  await guidedSummary.click();
  await page.locator(".guided-flow-bar").waitFor();

  let fixture = null;
  if (!sourceRoot) {
    await page.locator(".guided-flow-bar__new-btn").click();
    await page.locator('.guided-flow-bar__create-form input[type="text"]').first().fill("Dynamic walk fixture");
    const created = page.waitForResponse((r) => r.request().method() === "POST" && /\/engineering\/guided-questions$/.test(r.url()));
    await page.getByRole("button", { name: "Crea domanda" }).click();
    const workspaceId = (await (await created).json()).workspace_id;
    assert(workspaceId, "created guided question has no workspace_id");
    fixture = seedSyntheticFixture(workspaceId);
    await page.reload({ waitUntil: "networkidle" });
    await page.getByRole("navigation", { name: "Sezioni del progetto" }).getByRole("button", { name: "Impianto" }).click();
    await page.getByRole("group", { name: "Impianto" }).getByRole("button", { name: "Nel tempo" }).click();
  }

  const openDynamicStudio = async () => {
    const existingStudio = page.getByRole("region", { name: "Dynamic Studio" });
    if (await existingStudio.isVisible().catch(() => false)) return existingStudio;

    const setupBtn = page.getByRole("button", { name: "Nuova prova" });
    await setupBtn.waitFor();
    await setupBtn.click();
    const foldSummary = page.locator("summary", { hasText: "Tutte le impostazioni, programmi e confronti" });
    await foldSummary.first().waitFor();
    await foldSummary.first().click();
    await existingStudio.waitFor();
    return existingStudio;

    const tools = page.getByRole("navigation", { name: "Design tools" });
    if (await tools.count()) {
      if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible().catch(() => false))) {
        await tools.getByText("Altri strumenti").click();
      }
      await tools.getByRole("link", { name: "Process editor", exact: true }).click();
      await page.getByRole("link", { name: "Design › Dynamic", exact: true }).click();
      await existingStudio.waitFor();
      return existingStudio;
    }
    throw new Error("Could not reach Dynamic Studio via visible controls");
  };

  const openTab = async (studio, pattern) => {
    const guidedNav = studio.getByRole("navigation", { name: "Dynamic simulation steps" });
    if (await guidedNav.count()) {
      const directSection = studio.locator(".dyn-steps__sections").getByRole("button", { name: pattern });
      if (await directSection.count()) {
        await directSection.first().click();
        return;
      }
      await guidedNav.getByRole("button", { name: pattern }).first().click();
      if (await directSection.count()) {
        await directSection.first().click();
      }
    } else {
      await studio.getByRole("tablist").getByRole("tab", { name: pattern }).first().click();
    }
  };

  const studio = await openDynamicStudio();
  await shot("dynamic-studio");

  // 2. Surface 1: Compare runs (signed absolute + signed relative values, goal flip,
  // and restored visible goal selector after reload and reopening Compare).
  await openTab(studio, /Compare|Confront/i);
  const compareSection = studio.getByRole("region", { name: "Run comparison" });
  await compareSection.waitFor();
  const runBoxes = compareSection.locator('fieldset input[type="checkbox"]');
  const runBoxCount = await runBoxes.count();
  assert(runBoxCount >= 2, `need at least 2 completed dynamic runs to compare, found ${runBoxCount}`);

  if (fixture) {
    await compareSection.getByRole("checkbox", { name: `Compare run ${fixture.run_a.slice(0, 8)}` }).check();
    await compareSection.getByRole("checkbox", { name: `Compare run ${fixture.run_b.slice(0, 8)}` }).check();
  } else {
    await runBoxes.nth(0).check();
    await runBoxes.nth(1).check();
  }
  const table = compareSection.getByRole("table", { name: "Comparison KPI differences" });
  await table.waitFor();
  if (fixture) {
    await compareSection.getByLabel("Comparison baseline").selectOption(fixture.run_a);
    await table.getByRole("columnheader", { name: fixture.run_b.slice(0, 8) }).waitFor();
  }

  const harvestGoal = fixture
    ? table.getByLabel("Goal for Cumulative harvest")
    : table.locator('select[aria-label^="Goal for "]').first();
  const goalLabel = await harvestGoal.getAttribute("aria-label");
  assert(goalLabel, "KPI goal select is missing aria-label");
  const goalRow = table.locator(`tr:has([aria-label="${goalLabel}"])`);
  const deltaCell = goalRow.locator("td[data-kpi-verdict]").first();

  await harvestGoal.selectOption("higher");
  await deltaCell.waitFor();
  await shot("compare-goal-higher");
  const higherVerdict = await deltaCell.getAttribute("data-kpi-verdict");
  const higherText = (await deltaCell.innerText()).trim();
  assert(
    higherVerdict === "better" || higherVerdict === "worse" || higherVerdict === "neutral",
    `unexpected verdict for higher: ${higherVerdict}`,
  );
  if (fixture) {
    assert(higherText.includes("+1 kg (+50 %)"), `expected signed relative delta '+1 kg (+50 %)', got: ${higherText}`);
    assert(higherVerdict === "better", `expected 'better' verdict for +1 kg with higher goal, got: ${higherVerdict}`);
  } else {
    assert(
      /[+−-]?\d+(?:\.\d+)?\s*\([+−-]?\d+(?:\.\d+)?\s*%\)|relative n\/a/.test(higherText),
      `delta cell missing signed relative value: ${higherText}`,
    );
  }

  await harvestGoal.selectOption("lower");
  const lowerVerdict = await deltaCell.getAttribute("data-kpi-verdict");
  const lowerText = (await deltaCell.innerText()).trim();
  if (higherVerdict === "better") assert(lowerVerdict === "worse", "expected lower to flip better -> worse");
  if (higherVerdict === "worse") assert(lowerVerdict === "better", "expected lower to flip worse -> better");
  record("compare-signed-relative-and-verdict", { goalLabel, higherVerdict, higherText, lowerVerdict, lowerText });

  // Reload and reopen Compare via visible controls; assert the visible goal selector is restored (no storage inspection).
  await page.reload({ waitUntil: "networkidle" });
  const studioAfter = await openDynamicStudio();
  await openTab(studioAfter, /Compare|Confront/i);
  const compareAfter = studioAfter.getByRole("region", { name: "Run comparison" });
  await compareAfter.waitFor();
  if (fixture) {
    await compareAfter.getByRole("checkbox", { name: `Compare run ${fixture.run_a.slice(0, 8)}` }).check();
    await compareAfter.getByRole("checkbox", { name: `Compare run ${fixture.run_b.slice(0, 8)}` }).check();
    await compareAfter.getByLabel("Comparison baseline").selectOption(fixture.run_a);
  } else {
    const boxesAfter = compareAfter.locator('fieldset input[type="checkbox"]');
    await boxesAfter.nth(0).check();
    await boxesAfter.nth(1).check();
  }
  const tableAfter = compareAfter.getByRole("table", { name: "Comparison KPI differences" });
  await tableAfter.waitFor();
  if (fixture) {
    await tableAfter.getByRole("columnheader", { name: fixture.run_b.slice(0, 8) }).waitFor();
  }
  const restoredGoal = tableAfter.getByLabel(goalLabel);
  const restoredValue = await restoredGoal.inputValue();
  assert(restoredValue === "lower", `expected restored goal selector '${goalLabel}' to be 'lower', got '${restoredValue}'`);
  const restoredVerdict = await tableAfter.locator(`tr:has([aria-label="${goalLabel}"])`).locator("td[data-kpi-verdict]").first().getAttribute("data-kpi-verdict");
  assert(restoredVerdict === lowerVerdict, `expected restored verdict '${lowerVerdict}', got '${restoredVerdict}'`);
  await shot("compare-goal-restored");
  record("compare-goal-restored-via-ui", { goalLabel, restoredValue, restoredVerdict });

  // 3. Surface 2: Runs and results -> multi-target action event jump (keyboard activation)
  // -> auto-open Plant overview -> visible TimeBar instant -> visible equipment identity
  // -> manual equipment switch -> run preservation -> no stale jump override on remount.
  await openTab(studioAfter, /^Run\b|Runs and results/i);
  const targetRunId = fixture ? fixture.run_a : null;
  const viewBtn = targetRunId
    ? studioAfter.locator(`ul[aria-label="Dynamic runs"] li[data-job="${targetRunId}"]`).getByRole("button", { name: /View results of run/ })
    : studioAfter.locator('ul[aria-label="Dynamic runs"] li').first().getByRole("button", { name: /View results of run/ });
  await viewBtn.click();
  const results = studioAfter.locator("section.dyn-results");
  await results.waitFor();
  const activeJobId = await results.getAttribute("data-job");

  let jumpButton;
  if (fixture) {
    const jumpA = results.getByRole("button", { name: "Go to actions (draw) event on PBR_A at 86400 seconds" });
    jumpButton = results.getByRole("button", { name: "Go to actions (refill) event on PBR_B at 86400 seconds" });
    await jumpA.waitFor();
    await jumpButton.waitFor();
  } else {
    jumpButton = results.locator("button.dyn-warning-jump").first();
    await jumpButton.waitFor();
  }
  const jumpLabel = await jumpButton.getAttribute("aria-label");

  // Keyboard selection (Enter) activates the jump.
  await jumpButton.focus();
  await page.keyboard.press("Enter");

  const plant = studioAfter.getByRole("region", { name: "Dynamic plant overview" });
  await plant.waitFor();
  await shot("plant-overview-after-keyboard-jump");

  const timeBar = page.getByRole("region", { name: "Linea del tempo" });
  await timeBar.waitFor();
  const instant = (await timeBar.locator('output[aria-label="Istante mostrato"]').innerText()).trim();
  assert(instant.length > 0 && !instant.includes("Apro la prova"), `unexpected TimeBar instant: ${instant}`);
  if (fixture) {
    assert(instant.includes("2 gen") && instant.includes("00:00"), `expected TimeBar instant for 86400 s from 2026-01-01T00:00:00Z to show '2 gen' and '00:00', got: ${instant}`);
    const pbrBButton = plant.getByRole("group", { name: "Equipment on PFD" }).getByRole("button", { name: "PBR_B", exact: true });
    assert((await pbrBButton.getAttribute("aria-pressed")) === "true", "expected PBR_B selected after keyboard jump");
    const localHeading = (await plant.getByRole("complementary", { name: "Equipment KPIs" }).locator("h5").innerText()).trim();
    assert(localHeading.includes("PBR_B"), `expected Equipment KPIs heading to identify PBR_B, got: ${localHeading}`);
    record("warning-jump-keyboard-equipment-and-time", { jumpLabel, instant, localHeading });

    // Manual override to PBR_A must survive remounting Runs -> Plant without stale jump overriding it.
    const pbrAButton = plant.getByRole("group", { name: "Equipment on PFD" }).getByRole("button", { name: "PBR_A", exact: true });
    await pbrAButton.focus();
    await page.keyboard.press("Enter");
    assert((await pbrAButton.getAttribute("aria-pressed")) === "true", "expected manual keyboard selection of PBR_A");

    await openTab(studioAfter, /^Run\b|Runs and results/i);
    const preservedResults = studioAfter.locator(`section.dyn-results[data-job="${activeJobId}"]`);
    await preservedResults.waitFor();
    const preservedJump = preservedResults.getByRole("button", { name: jumpLabel });
    assert((await preservedJump.getAttribute("aria-pressed")) === "true", "expected selected jump button to retain aria-pressed=true after returning to Runs");

    await openTab(studioAfter, /Results & compare|Plant overview/i);
    const plantReopened = studioAfter.getByRole("region", { name: "Dynamic plant overview" });
    await plantReopened.waitFor();
    const pbrAReopened = plantReopened.getByRole("group", { name: "Equipment on PFD" }).getByRole("button", { name: "PBR_A", exact: true });
    assert((await pbrAReopened.getAttribute("aria-pressed")) === "true", "stale jump must not override manual PBR_A selection after tab remount");
    const localReopened = (await plantReopened.getByRole("complementary", { name: "Equipment KPIs" }).locator("h5").innerText()).trim();
    assert(localReopened.includes("PBR_A"), `expected Equipment KPIs heading to stay on PBR_A, got: ${localReopened}`);
    await shot("plant-overview-manual-selection-preserved");
    record("manual-selection-and-run-preserved-across-remount", { activeJobId, localReopened });
  } else {
    record("warning-jump-keyboard-equipment-and-time", { jumpLabel, instant });
  }

  assert(summary.page_errors.length === 0, `Page errors: ${summary.page_errors.join("; ")}`);
  assert(summary.http_5xx.length === 0, `HTTP 5xx: ${summary.http_5xx.join("; ")}`);
  summary.status = "pass";
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2));
  console.log("dynamic_comparison_warning_walk: PASS");
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await delay(500);
  await rm(dataRoot, { recursive: true, force: true }).catch(() => undefined);
}
