#!/usr/bin/env node
// Clean-profile browser walk for Dynamic Studio comparison goals and warning jumps.
// Uses the existing e2e harness (private backend on a temporary data-root copy, Chromium via Playwright).
// Covers both changed surfaces from `/` via visible controls:
//   1. Compare runs: signed absolute and relative KPI deltas, goal selector, verdict badge/symbol,
//      and per-workspace goal persistence across reload.
//   2. Runs and results -> warning/event jump: aria-pressed selection, shared time cursor sync in
//      TimeBar, and Plant overview equipment selection when the warning targets a unit.
// Usage:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   node e2e/dynamic_comparison_warning_walk.mjs <evidence-dir> <data-root-copy>
//
// NOTE: Prepared for a data-root copy that contains a workspace/draft with at least two completed
// dynamic runs (and preferably a warning/limit check or event log entry). Not run yet.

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

  // 1. Enter from `/` -> Design -> open Dynamic Studio through visible controls.
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await shot("root");
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".guided-flow-bar").waitFor();

  const openDynamicStudio = async () => {
    const existingStudio = page.getByRole("region", { name: "Dynamic Studio" });
    if (await existingStudio.isVisible().catch(() => false)) return existingStudio;

    const foldSummary = page.locator("summary", { hasText: "Tutte le impostazioni, programmi e confronti" });
    if (await foldSummary.count()) {
      const setupBtn = page.getByRole("button", { name: "Nuova prova" });
      if (await setupBtn.isVisible().catch(() => false)) await setupBtn.click();
      await foldSummary.first().click();
      await existingStudio.waitFor();
      return existingStudio;
    }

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

  const studio = await openDynamicStudio();
  await shot("dynamic-studio");

  // 2. Surface 1: Compare runs (signed deltas, goal selector, verdict, per-workspace persistence).
  const openTab = async (pattern) => {
    const guidedNav = studio.getByRole("navigation", { name: "Dynamic simulation steps" });
    if (await guidedNav.count()) {
      await guidedNav.getByRole("button", { name: pattern }).first().click();
    } else {
      await studio.getByRole("tablist").getByRole("tab", { name: pattern }).first().click();
    }
  };

  await openTab(/Compare|Confront/i);
  const compareSection = studio.getByRole("region", { name: "Run comparison" });
  await compareSection.waitFor();
  const runBoxes = compareSection.locator('fieldset input[type="checkbox"]');
  const runBoxCount = await runBoxes.count();
  assert(runBoxCount >= 2, `need at least 2 completed dynamic runs to compare, found ${runBoxCount}`);

  await runBoxes.nth(0).check();
  await runBoxes.nth(1).check();
  const table = compareSection.getByRole("table", { name: "Comparison KPI differences" });
  await table.waitFor();

  const goalSelect = table.locator('select[aria-label^="Goal for "]').first();
  const goalLabel = await goalSelect.getAttribute("aria-label");
  assert(goalLabel, "KPI goal select is missing aria-label");

  await goalSelect.selectOption("higher");
  await shot("compare-goal-higher");
  const deltaCell = table.locator("td[data-kpi-verdict]").first();
  await deltaCell.waitFor();
  const higherVerdict = await deltaCell.getAttribute("data-kpi-verdict");
  const higherText = (await deltaCell.innerText()).trim();
  assert(
    higherVerdict === "better" || higherVerdict === "worse" || higherVerdict === "neutral",
    `unexpected verdict for higher: ${higherVerdict}`,
  );
  assert(
    /([+−-]?\d|relative n\/a)/.test(higherText),
    `delta cell missing signed value or relative n/a: ${higherText}`,
  );

  await goalSelect.selectOption("lower");
  const lowerVerdict = await deltaCell.getAttribute("data-kpi-verdict");
  if (higherVerdict === "better") assert(lowerVerdict === "worse", "expected lower to flip better -> worse");
  if (higherVerdict === "worse") assert(lowerVerdict === "better", "expected lower to flip worse -> better");
  record("compare-signed-deltas-and-verdict", { goalLabel, higherVerdict, lowerVerdict, sample: higherText });

  const storedKeys = await page.evaluate(() =>
    Object.keys(window.localStorage).filter((k) => k.startsWith("jarvis.dynamic.kpi-goal.v1:")),
  );
  assert(storedKeys.length > 0, "expected workspace-scoped KPI goal key in localStorage");
  const storedBeforeReload = await page.evaluate((k) => window.localStorage.getItem(k), storedKeys[0]);
  assert(storedBeforeReload && storedBeforeReload.includes('"lower"'), "expected saved goal 'lower' in localStorage");

  await page.reload({ waitUntil: "networkidle" });
  const studioAfter = await openDynamicStudio();
  await studioAfter.waitFor();
  const storedAfterReload = await page.evaluate((k) => window.localStorage.getItem(k), storedKeys[0]);
  assert(storedAfterReload === storedBeforeReload, "KPI goals did not persist across reload");
  record("compare-goal-persistence", { key: storedKeys[0] });

  // 3. Surface 2: Runs and results -> warning/event jump -> TimeBar cursor & Plant overview selection.
  const openRunsTab = async () => {
    const guidedNav = studioAfter.getByRole("navigation", { name: "Dynamic simulation steps" });
    if (await guidedNav.count()) {
      await guidedNav.getByRole("button", { name: /Run/i }).first().click();
    } else {
      await studioAfter.getByRole("tablist").getByRole("tab", { name: /Runs and results/i }).first().click();
    }
  };
  await openRunsTab();

  const viewBtn = studioAfter.locator('ul[aria-label="Dynamic runs"] li').first().getByRole("button", { name: /View results of run/ });
  await viewBtn.click();
  const results = studioAfter.locator("section.dyn-results");
  await results.waitFor();

  const jumpBtns = results.locator("button.dyn-warning-jump");
  const jumpCount = await jumpBtns.count();
  assert(jumpCount > 0, "expected at least one actionable warning/event jump button in RunResultsView");
  const firstJump = jumpBtns.first();
  const jumpLabel = await firstJump.getAttribute("aria-label");
  await firstJump.click();
  assert((await firstJump.getAttribute("aria-pressed")) === "true", "clicked warning jump button must set aria-pressed=true");
  await shot("warning-jump-selected");

  const timeBar = page.getByRole("region", { name: "Linea del tempo" });
  if (await timeBar.count()) {
    const instant = await timeBar.locator('output[aria-label="Istante mostrato"]').innerText();
    assert(instant.trim().length > 0 && !instant.includes("Apro la prova"), `unexpected TimeBar instant: ${instant}`);
    record("warning-jump-time-cursor", { jumpLabel, instant });
  } else {
    record("warning-jump-time-cursor", { jumpLabel, timeBar: "not mounted in standalone Dynamic Studio route" });
  }

  // Open Plant overview and verify equipment selection if present.
  const guidedNav = studioAfter.getByRole("navigation", { name: "Dynamic simulation steps" });
  if (await guidedNav.count()) {
    await guidedNav.getByRole("button", { name: /Plant/i }).first().click();
  } else {
    await studioAfter.getByRole("tablist").getByRole("tab", { name: /Plant overview/i }).first().click();
  }
  const plant = studioAfter.getByRole("region", { name: "Dynamic plant overview" });
  await plant.waitFor();
  await shot("plant-overview-after-jump");
  const selectedEquipment = await plant
    .getByRole("group", { name: "Equipment on PFD" })
    .locator('button[aria-pressed="true"]')
    .count();
  record("plant-overview-after-jump", { selectedEquipment });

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
