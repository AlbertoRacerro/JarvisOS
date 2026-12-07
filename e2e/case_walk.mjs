#!/usr/bin/env node
// Spec 328: one browser walk takes a readiness case from seven red cells to seven green through visible controls.
// After the isolated backend starts, this script only READS the board over HTTP; every record is made in the UI.
// A step that cannot be done with visible controls fails the walk at that step (summary.json names the control).

import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { appendFile, cp, mkdir, mkdtemp, readFile, rm, writeFile, stat } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

const USAGE = "node e2e/case_walk.mjs <evidence-dir> [--pack <pack-dir>] [--case <case-id>] [--data-root-copy <dir>]";
if (process.argv.includes("--help")) {
  console.log(USAGE);
  process.exit(0);
}
const args = process.argv.slice(2);
const flag = (name) => {
  const i = args.indexOf(name);
  if (i < 0) return null;
  const value = args[i + 1];
  if (!value) throw new Error(`${name} needs a value; usage: ${USAGE}`);
  args.splice(i, 2);
  return value;
};
const packArg = flag("--pack");
const caseArg = flag("--case");
const copyArg = flag("--data-root-copy");
if (!args[0]) throw new Error(`usage: ${USAGE}`);

const root = resolve(new URL("../", import.meta.url).pathname);
// Spec 377: a source data root inside or containing the private vault is refused before it is read.
if (copyArg && spawnSync("python3", [resolve(root, "scripts/vault_guard.py"), "check", resolve(copyArg)], { stdio: "inherit" }).status !== 0) {
  throw new Error("source data root refused by the vault guard");
}
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8328);
const base = `http://127.0.0.1:${port}`;
if (!Number.isInteger(port) || port < 1 || port > 65535 || port === 8000) throw new Error("Invalid proof port");
const evidence = resolve(args[0]);
const packDir = resolve(packArg ?? join(backend, "tests/fixtures/packs/zephyr"));
const caseId = caseArg ?? "generic-literature-1";

const tomlToJson = (file) => {
  const r = spawnSync(
    python,
    ["-I", "-c", "import json,sys,tomllib\nprint(json.dumps(tomllib.load(open(sys.argv[1],'rb'))))", file],
    { encoding: "utf8", env: { ...process.env, LANG: "C.UTF-8", LC_ALL: "C.UTF-8" } }
  );
  if (r.status !== 0) throw new Error(`cannot read ${file}: ${r.stderr.trim()}`);
  return JSON.parse(r.stdout);
};

const casesFile = join(packDir, "readiness_cases.toml");
const caseDef = (tomlToJson(casesFile).cases ?? []).find((c) => c.id === caseId);
if (!caseDef) throw new Error(`case '${caseId}' not found in ${casesFile}`);
const walkFile = join(packDir, "case_walks", `${caseId}.toml`);
const walkInput = await stat(walkFile).then(() => tomlToJson(walkFile), () => {
  throw new Error(`walk input file missing: ${walkFile}`);
});

let pw;
try {
  pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
} catch (err) {
  if (!process.env.PLAYWRIGHT_MODULE) throw err;
  pw = await import(`${process.env.PLAYWRIGHT_MODULE}/index.js`);
}
const chromium = pw.chromium ?? pw.default?.chromium;

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", (error) => fail(new Error(`port ${port} is in use: ${error.message}`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});
await mkdir(evidence, { recursive: true });
await rm(join(evidence, "board.jsonl"), { force: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-328-data-"));
if (copyArg) await cp(resolve(copyArg), dataRoot, { recursive: true });
const docsDir = await mkdtemp(join(tmpdir(), "jarvisos-328-docs-"));
const controlDir = join(dataRoot, "control");
await mkdir(join(controlDir, "continuity", "jobs"), { recursive: true });
await mkdir(join(dataRoot, "relay-repo", ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });

const env = {
  ...process.env,
  LANG: "C.UTF-8",
  LC_ALL: "C.UTF-8",
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: join(controlDir, "continuity"),
  JARVIS_RELAY_REPO: join(dataRoot, "relay-repo"),
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_PACK_PATH: packDir,
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay"
};
delete env.GH_TOKEN;
delete env.GITHUB_TOKEN;
delete env.JARVISOS_GITHUB_READ_TOKEN;

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const init = spawnSync(
  python,
  ["-c", "from app.core.bootstrap import initialize_storage\ninitialize_storage(seed_default=False)"],
  { cwd: backend, env, encoding: "utf8" }
);
if (init.status !== 0) throw new Error(`isolated database initialization failed: ${init.stderr}`);

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log]
});

// No absolute data-root, pack or scratch path in the evidence.
const scrub = (text) =>
  String(text).split(dataRoot).join("<data-root>").split(docsDir).join("<docs>").split(packDir).join("<pack>").split(root).join("<repo>");

const STEPS = ["paper", "facts", "bound", "run", "compare", "decide", "answer"];
const summary = {
  spec: "328",
  pack_id: null,
  case_id: caseId,
  head,
  browser: null,
  started_at: new Date().toISOString(),
  passed: false,
  first_failing_step: null,
  failure: null,
  console_errors: [],
  page_errors: [],
  screenshots: [],
  steps: []
};
try {
  summary.pack_id = tomlToJson(join(packDir, "jarvis_pack.toml")).id ?? null;
} catch {
  /* pack manifest is optional for the walk */
}

class MissingControl extends Error {}

let browser;
let page;
let current = "start";
let last = null; // newest board read of this case

const readBoard = async () => {
  const res = await fetch(`${base}/readiness`);
  if (!res.ok) throw new Error(`board read failed: ${res.status}`);
  const board = await res.json();
  const item = board.cases.find((c) => c.id === caseId);
  if (!item) throw new Error(`case '${caseId}' is not on the board (${JSON.stringify(board.errors)})`);
  return item;
};
const states = (item) => Object.fromEntries(STEPS.map((s) => [s, item.steps[s].status]));
const checkpoint = async (step) => {
  const item = await readBoard();
  const cells = states(item);
  const missing = Object.fromEntries(STEPS.filter((s) => cells[s] === "red").map((s) => [s, item.steps[s].missing]));
  await appendFile(join(evidence, "board.jsonl"), `${scrub(JSON.stringify({ step, cells, missing }))}\n`);
  return { item, cells, missing };
};

const shot = async (name) => {
  const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
  await page.screenshot({ path: file, fullPage: true });
  summary.screenshots.push({
    file: file.slice(evidence.length + 1),
    sha256: createHash("sha256").update(await readFile(file)).digest("hex")
  });
};

// A control that must be reachable by role, label or visible text; absence fails the step and names the control.
const need = async (description, locator, timeout = 15_000) => {
  try {
    await locator.waitFor({ timeout });
  } catch {
    throw new MissingControl(description);
  }
  return locator;
};

const cell = (stepId) => {
  const labels = { paper: "Articolo", facts: "Dati", bound: "Ingressi legati", run: "Calcolo", compare: "Confronto", decide: "Decisione", answer: "Risposta" };
  return page.locator(`.readiness-board__cell-button[aria-label^="${caseDef.title} - ${labels[stepId]}"]`).first();
};

const step = async (name, ownCell, fn) => {
  current = name;
  const before = last ? last.cells : null;
  try {
    await fn();
    const now = await checkpoint(name);
    last = now;
    await shot(name);
    if (ownCell && now.cells[ownCell] !== "green") {
      throw new Error(`board cell '${ownCell}' is not green after step '${name}': missing ${JSON.stringify(now.missing[ownCell])}`);
    }
    if (before) {
      const regressed = STEPS.filter((s) => before[s] === "green" && now.cells[s] !== "green");
      if (regressed.length) throw new Error(`cells turned red after step '${name}': ${regressed.join(", ")}`);
    }
    summary.steps.push({ step: name, status: "pass", cells: now.cells });
  } catch (error) {
    await shot(`${name}-failed`).catch(() => {});
    throw error;
  }
};

const openMemory = async (destination) => {
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Memory", exact: true }).click();
  await need(`link '${destination}'`, page.getByRole("link", { name: destination, exact: true }).first());
  await page.getByRole("link", { name: destination, exact: true }).first().click();
};
const openBoard = async () => {
  await need("link 'Development'", page.getByRole("link", { name: "Development", exact: true }));
  await page.getByRole("link", { name: "Development", exact: true }).click();
  await need("link 'Prontezza'", page.getByRole("link", { name: "Prontezza", exact: true }));
  await page.getByRole("link", { name: "Prontezza", exact: true }).click();
  await need("Prontezza board", page.locator(".readiness-board"));
};

try {
  for (let i = 0; ; i++) {
    if (server.exitCode !== null) throw new Error("backend exited prematurely");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {
      /* wait */
    }
    if (i > 120) throw new Error("backend did not become healthy in time");
    await delay(500);
  }

  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: "light" });
  page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (m) => {
    if (m.type() === "error") summary.console_errors.push(scrub(m.text()));
  });
  page.on("pageerror", (e) => summary.page_errors.push(scrub(e)));

  // Checkpoint before the first step.
  last = await checkpoint("initial");

  // 0. From `/`: create the case workspace (or pick it when the copied data root already has it).
  await step("workspace", null, async () => {
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    const create = page.getByRole("button", { name: "Create workspace" });
    if (await create.count()) {
      await page.getByLabel("Workspace name").fill(caseDef.workspace);
      await page.getByText("Advanced workspace settings").click();
      await page.getByLabel("Workspace slug").fill(caseDef.workspace);
      await create.click();
      await need("workspace shell after 'Create workspace'", page.getByRole("navigation", { name: "Primary navigation" }));
    } else {
      const picker = page.getByLabel("Project", { exact: true });
      if (await picker.count()) await picker.selectOption({ label: caseDef.workspace }).catch(() => {});
    }
  });

  // 1. paper: a literature source titled like the case, with the paper file attached.
  await step("paper", "paper", async () => {
    const paperFile = join(packDir, "case_walks", String(walkInput.paper_file ?? ""));
    if (!walkInput.paper_file) throw new Error(`walk input has no paper_file (${walkFile})`);
    await stat(paperFile).catch(() => {
      throw new Error(`paper file missing: ${walkInput.paper_file}`);
    });
    await openMemory("Literature");
    await need("Literature page", page.locator(".literature-library"));
    await need("button '+ Register source'", page.getByRole("button", { name: "+ Register source" }));
    await page.getByRole("button", { name: "+ Register source" }).click();
    await need("field 'Source title'", page.getByLabel("Source title"));
    await page.getByLabel("Source title").fill(caseDef.source_title);
    await need("field 'Source file (optional)'", page.getByLabel("Source file (optional)"));
    await page.getByLabel("Source file (optional)").setInputFiles(paperFile);
    await page.getByRole("button", { name: "Save source", exact: true }).click();
    await need("registered source with available backing file", page.locator('details[data-source-id][data-backing-availability="available"]'));
  });

  const source = () => page.locator("details[data-source-id]", { hasText: caseDef.source_title }).first();

  const entryIds = {};

  // 2. facts: a located datum per case fact, checked against the paper and accepted.
  await step("facts", "facts", async () => {
    const entries = walkInput.facts ?? [];
    const absent = (caseDef.facts ?? []).filter((q) => !entries.some((f) => f.quantity === q));
    if (absent.length) throw new Error(`walk input has no located value for fact(s): ${absent.join(", ")}`);
    for (const fact of entries.filter((f) => caseDef.facts.includes(f.quantity))) {
      await need("'Add a finding'", source().getByText("Add a finding", { exact: true }));
      if (!(await source().locator(".literature-add-finding form").isVisible())) await source().getByText("Add a finding", { exact: true }).click();
      const form = source().locator(".literature-add-finding form");
      await need("finding form", form);
      const known = await source().locator("details.literature-entry").evaluateAll((els) => els.map((e) => e.getAttribute("data-entry-id")));
      await form.getByLabel("Finding type").selectOption("datum");
      await form.getByLabel("Quantity name (optional)").fill(fact.quantity);
      await form.getByLabel("Reported value").fill(fact.reported);
      await form.getByLabel("Unit (optional)").fill(fact.unit);
      await form.getByLabel("Number (optional)").fill(String(fact.value));
      await form.getByLabel("Lines from (optional)").fill(String(fact.line_from));
      await form.getByLabel("Lines to (optional)").fill(String(fact.line_to));
      await form.getByRole("button", { name: "Save raw finding" }).click();
      await need("'Saved as raw' status", source().getByRole("status").filter({ hasText: "Saved as raw" }).last());
      await need(`saved finding '${fact.quantity}'`, source().locator("details.literature-entry").nth(known.length));
      const ids = await source().locator("details.literature-entry").evaluateAll((els) => els.map((e) => e.getAttribute("data-entry-id")));
      const fresh = ids.filter((id) => !known.includes(id));
      if (fresh.length !== 1) throw new Error(`expected one new finding for '${fact.quantity}', found ${fresh.length}`);
      entryIds[fact.quantity] = fresh[0];
      const entry = source().locator(`details.literature-entry[data-entry-id="${fresh[0]}"]`);
      await entry.locator("summary").first().click();
      await need(`'Checked against the source' for '${fact.quantity}'`, entry.locator("em", { hasText: "Checked against the source" }));
      const accept = entry.getByRole("button", { name: "Accept as fact" });
      await need(`button 'Accept as fact' for '${fact.quantity}'`, accept);
      if (await accept.isDisabled()) throw new MissingControl(`enabled 'Accept as fact' for '${fact.quantity}'`);
      await accept.click();
      await need(`accepted state for '${fact.quantity}'`, entry.locator("summary").first().filter({ hasText: "datum · accepted" }));
    }
  });

  // 3. bound: each accepted datum becomes the case input it binds to.
  await step("bound", "bound", async () => {
    const entries = walkInput.facts ?? [];
    const absent = (caseDef.inputs ?? []).filter((n) => !entries.some((f) => f.input === n));
    if (absent.length) throw new Error(`walk input binds no fact to input(s): ${absent.join(", ")}`);
    for (const fact of entries.filter((f) => caseDef.inputs.includes(f.input))) {
      const entry = source().locator(`details.literature-entry[data-entry-id="${entryIds[fact.quantity]}"]`);
      await need(`finding '${fact.quantity}'`, entry);
      if (!(await entry.getByLabel("Parameter name").isVisible())) await entry.locator("summary").first().click();
      const name = entry.getByLabel("Parameter name");
      await need(`field 'Parameter name' for '${fact.quantity}'`, name);
      await name.fill(fact.input);
      await entry.getByRole("button", { name: "Use as parameter" }).click();
      await need(`parameter '${fact.input}' under 'Used by'`, entry.locator("li", { hasText: `parameter: ${fact.input}` }));
    }
  });

  // 4. run: a Runs card run or a Dynamic Studio run with the walk input's field values.
  const escapeRegExp = (text) => String(text).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

  const setQuantityField = async (scope, label, entry) => {
    if (entry === undefined || entry === null) return false;
    const input = scope.getByLabel(label, { exact: true });
    if (!(await input.count()) || !(await input.first().isVisible())) return false;
    const isObj = typeof entry === "object" && !Array.isArray(entry);
    const value = isObj ? entry.value : entry;
    const unit = isObj ? entry.unit : undefined;
    if (unit) {
      const unitSelect = scope.getByLabel(`${label} unit`, { exact: true });
      if (await unitSelect.count() && !(await unitSelect.first().isDisabled())) {
        await unitSelect.first().selectOption(String(unit));
      }
    }
    if (value !== undefined && value !== null) {
      await input.first().fill(String(value));
    }
    return true;
  };

  const bioParamLabel = (key) => {
    const labels = {
      mu_max: "Maximum specific growth rate",
      K_I: "Light half saturation",
      K_i: "Light inhibition constant",
      I_opt: "Optimum irradiance",
      beta: "Eilers–Peeters curve shape",
      T_min: "Minimum cardinal temperature",
      T_opt: "Optimum cardinal temperature",
      T_max: "Maximum cardinal temperature",
      T_ref: "Reference temperature",
      E_a: "Activation energy",
      k_d: "Specific biomass loss",
      I_dark: "Dark threshold",
      m_L: "Light loss rate",
      m_D: "Dark loss rate",
      k_X: "Specific light extinction k_X — PBR input",
      a: "Biomass formula coefficient a, H per C-mol — PBR input",
      b: "Biomass formula coefficient b, O per C-mol — PBR input",
      c: "Biomass formula coefficient c, N per C-mol — PBR input",
      d: "Biomass formula coefficient d, P per C-mol — PBR input",
      w_ash: "Ash mass fraction w_ash — PBR input"
    };
    if (labels[key]) return labels[key];
    if (key.startsWith("K_j_")) return `Nutrient ${Number(key.slice(4)) + 1} half saturation`;
    if (key.startsWith("Q_min_")) return `Nutrient ${Number(key.slice(6)) + 1} minimum quota`;
    return key;
  };

  const configureEnvironmentProfile = async (envCfg) => {
    if (!envCfg?.kind || !envCfg?.name) throw new Error(`walk input [run.environment] requires kind and name (${walkFile})`);
    await need("button 'Environment…'", page.getByRole("button", { name: "Environment…" }));
    await page.getByRole("button", { name: "Environment…" }).click();
    const envDialog = page.getByRole("dialog", { name: "Environment profiles" });
    await need("Environment profiles dialog", envDialog);

    // Save site when provided or when GeneratorForm's Generate button is disabled because no site exists yet.
    const genBtn = envDialog.getByRole("button", { name: "Generate", exact: true });
    if (envCfg.site || ((envCfg.kind === "synthetic_day" || envCfg.kind === "clear_sky") && (await genBtn.isDisabled()))) {
      const site = envCfg.site ?? {};
      await envDialog.getByLabel("Site name").fill(String(site.name ?? "Walk Site"));
      await envDialog.getByLabel("Latitude (°)").fill(String(site.latitude ?? 0));
      await envDialog.getByLabel("Longitude (°)").fill(String(site.longitude ?? 0));
      await envDialog.getByLabel("Elevation (m)").fill(String(site.elevation_m ?? 0));
      await envDialog.getByLabel("IANA timezone").fill(String(site.timezone ?? "UTC"));
      if (site.water_body != null) await envDialog.getByLabel("Water body").fill(String(site.water_body));
      await envDialog.getByRole("button", { name: "Save site" }).click();
      await need("'Site saved.' status", envDialog.getByRole("status").filter({ hasText: "Site saved." }));
    }

    if (envCfg.kind === "csv") {
      if (!envCfg.csv_file) throw new Error(`walk input [run.environment] kind='csv' requires csv_file (${walkFile})`);
      const csvPath = join(packDir, "case_walks", String(envCfg.csv_file));
      await stat(csvPath).catch(() => {
        throw new Error(`environment csv_file missing: ${envCfg.csv_file}`);
      });
      await envDialog.getByLabel("CSV or EPW file").setInputFiles(csvPath);
      await need("CSV preview table", envDialog.getByRole("table", { name: "CSV preview" }));
      const importBox = envDialog.locator(".environment-import");
      if (envCfg.timestamp_column) await importBox.getByLabel("Timestamp column").selectOption(String(envCfg.timestamp_column));
      if (envCfg.resolution_minutes != null) await importBox.getByLabel("Resolution").selectOption(String(envCfg.resolution_minutes));
      if (envCfg.stamp_convention) await importBox.getByLabel("Timestamp convention").selectOption(String(envCfg.stamp_convention));

      const rawChannels = Array.isArray(envCfg.channels)
        ? envCfg.channels
        : Object.entries(envCfg.channels ?? {}).map(([channel, cfg]) => ({ channel, ...(typeof cfg === "object" ? cfg : { column: String(cfg) }) }));
      if (rawChannels.length) {
        while ((await importBox.locator(".environment-map-row").count()) < rawChannels.length) {
          await importBox.getByRole("button", { name: "Add channel mapping" }).click();
        }
        while ((await importBox.locator(".environment-map-row").count()) > rawChannels.length) {
          await importBox.locator(".environment-map-row").last().getByRole("button", { name: "Remove channel mapping" }).click();
        }
        for (let i = 0; i < rawChannels.length; i++) {
          const ch = rawChannels[i];
          const row = importBox.locator(".environment-map-row").nth(i);
          await row.getByRole("combobox", { name: /^Channel/ }).selectOption(String(ch.channel));
          await row.getByRole("combobox", { name: /^Value column/ }).selectOption(String(ch.column));
          if (ch.unit) await row.getByRole("textbox", { name: /^Unit/ }).fill(String(ch.unit));
        }
      }
      await importBox.getByLabel("Profile name").fill(String(envCfg.name));
      await importBox.getByRole("button", { name: "Create imported profile" }).click();
    } else if (envCfg.kind === "synthetic_day" || envCfg.kind === "clear_sky") {
      const genSection = envDialog.locator("section.environment-card").filter({ has: page.getByRole("heading", { name: "Create profile" }) });
      await genSection.getByLabel("Profile name").fill(String(envCfg.name));
      if (envCfg.start) await genSection.getByLabel("First interval end (UTC)").fill(String(envCfg.start));
      if (envCfg.resolution_minutes != null) await genSection.getByLabel("Resolution").selectOption(String(envCfg.resolution_minutes));
      if (envCfg.days != null) await genSection.getByLabel("Days").fill(String(envCfg.days));
      await genSection.getByLabel("Generator").selectOption(envCfg.kind);
      if (envCfg.kind === "clear_sky") {
        if (envCfg.clearness_factor != null) await genSection.getByLabel("Clearness factor").fill(String(envCfg.clearness_factor));
      } else {
        if (envCfg.photoperiod != null) await genSection.getByLabel("Photoperiod (h)").fill(String(envCfg.photoperiod));
        if (envCfg.peak_par != null) await genSection.getByLabel("Peak PAR (µmol/(m²·s))").fill(String(envCfg.peak_par));
        if (envCfg.temperature_mean != null) await genSection.getByLabel("Mean air temperature (K)").fill(String(envCfg.temperature_mean));
        if (envCfg.temperature_amplitude != null) await genSection.getByLabel("Temperature amplitude (K)").fill(String(envCfg.temperature_amplitude));
      }
      await genBtn.click();
    } else {
      throw new Error(`unsupported [run.environment] kind: ${envCfg.kind}`);
    }

    await need(
      `profile '${envCfg.name}' in profile list`,
      envDialog.locator(".environment-profile-list button strong", { hasText: new RegExp(`^${escapeRegExp(envCfg.name)}$`) }).first()
    );
    await envDialog.getByRole("button", { name: "Close Environment" }).click();
    await envDialog.waitFor({ state: "detached" });
  };

  const configureBioCard = async (bio) => {
    const cardName = String(bio?.name ?? "Walk growth model");
    await need("button 'Biology models…'", page.getByRole("button", { name: "Biology models…" }));
    await page.getByRole("button", { name: "Biology models…" }).click();
    const bioDialog = page.getByRole("dialog", { name: "Biology model library" });
    await need("Biology model library dialog", bioDialog);

    await bioDialog.getByRole("button", { name: "New empty template" }).click();
    await need("parameter table", bioDialog.locator(".bio-parameter-table"));

    // Select card factors first so any factor-specific parameter rows appear in the table.
    await bioDialog.getByLabel("Model card name").fill(cardName);
    if (bio?.light_factor) await bioDialog.getByLabel("Light factor").selectOption(String(bio.light_factor));
    if (bio?.temperature_factor) await bioDialog.getByLabel("Temperature factor").selectOption(String(bio.temperature_factor));
    if (bio?.nutrient_factor_1 !== undefined) await bioDialog.getByLabel("Nutrient factor 1").selectOption(String(bio.nutrient_factor_1));
    if (bio?.nutrient_combination) await bioDialog.getByLabel("Nutrient combination").selectOption(String(bio.nutrient_combination));
    if (bio?.loss_factor) await bioDialog.getByLabel("Loss factor").selectOption(String(bio.loss_factor));
    if (bio?.nitrogen_source) await bioDialog.getByLabel("Nitrogen source").selectOption(String(bio.nitrogen_source));

    for (const [key, entry] of Object.entries(bio?.values ?? {})) {
      const label = bioParamLabel(key);
      const row = bioDialog
        .locator(".bio-parameter-table tbody tr")
        .filter({ has: page.locator("th", { hasText: new RegExp(`^${escapeRegExp(label)}$`) }) })
        .first();
      await need(`parameter row '${label}'`, row);
      await row.getByRole("button", { name: "Edit" }).click();
      const isObj = typeof entry === "object" && entry !== null;
      const value = isObj ? entry.value : entry;
      const unit = isObj ? entry.unit : undefined;
      if (unit) await row.getByLabel(`${label} unit`).selectOption(String(unit));
      await row.getByLabel(`${label} value`).fill(String(value));
      await row.getByRole("button", { name: "Save" }).click();
      await need(`saved row '${label}'`, row.getByRole("button", { name: "Edit" }));
    }

    if (bio?.mu_max != null) {
      const isObj = typeof bio.mu_max === "object" && bio.mu_max !== null;
      const muVal = isObj ? bio.mu_max.value : bio.mu_max;
      const muUnit = isObj ? bio.mu_max.unit : bio.mu_max_unit;
      if (muUnit) await bioDialog.getByLabel("μ_max unit").selectOption(String(muUnit));
      await bioDialog.getByLabel("μ_max value").fill(String(muVal));
      await bioDialog.getByRole("button", { name: "Save μ_max revision" }).click();
      await need(
        "saved μ_max in parameter table",
        bioDialog
          .locator(".bio-parameter-table tbody tr")
          .filter({ has: page.locator("th", { hasText: /^Maximum specific growth rate$/ }) })
          .locator("td")
          .first()
          .filter({ hasText: String(muVal) })
      );
    }

    await bioDialog.getByRole("button", { name: "Save model card" }).click();
    await need(
      `created model card '${cardName}'`,
      bioDialog.locator(".bio-library__builder ul li strong", { hasText: new RegExp(`^${escapeRegExp(cardName)}$`) }).first()
    );
    await bioDialog.getByRole("button", { name: "Close biology model library" }).click();
    await bioDialog.waitFor({ state: "detached" });
    return cardName;
  };

  const selectFlowsheetObject = async (tag) => {
    const node = page
      .locator(".draft-node")
      .filter({ has: page.locator(".draft-node__tag", { hasText: new RegExp(`^${escapeRegExp(tag)}$`) }) })
      .first();
    await need(`flowsheet object '${tag}'`, node);
    await node.click();
    await need(`inspector for '${tag}'`, page.locator(".draft-inspector__title h3", { hasText: new RegExp(`\\b${escapeRegExp(tag)}$`) }));
  };

  const runDynamicWalk = async (run) => {
    const tools = page.getByRole("navigation", { name: "Design tools" });
    await need("navigation 'Design tools'", tools);
    if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible())) {
      await tools.getByText("More Design tools").click();
    }
    await need("link 'Process editor'", tools.getByRole("link", { name: "Process editor", exact: true }));
    await tools.getByRole("link", { name: "Process editor", exact: true }).click();

    await configureEnvironmentProfile(run.environment);

    const createDraftBtn = page.getByRole("button", { name: "Create process draft" });
    await need("Process editor draft or toolbar", createDraftBtn.or(page.getByRole("toolbar", { name: "Process actions" })).first());
    if (await createDraftBtn.isVisible()) {
      await createDraftBtn.click();
      await need("Process actions toolbar", page.getByRole("toolbar", { name: "Process actions" }));
    }

    // Open Setup drawer if not already open, configure Thermo, then close Setup.
    const openSetupBtn = page.getByRole("button", { name: "Setup", exact: true });
    if (await openSetupBtn.isVisible()) await openSetupBtn.click();
    await need("Thermo fieldset", page.getByRole("group", { name: "Thermo" }));
    const pkgSelect = page.getByLabel("Property package");
    const targetPkg = String(run.property_package ?? "NRTL");
    if ((await pkgSelect.inputValue()) !== targetPkg) {
      const revBefore = await page.locator(".draft-revision").innerText();
      await pkgSelect.selectOption(targetPkg);
      await page.locator(".draft-revision").filter({ hasNotText: revBefore }).waitFor();
    }
    for (const compound of run.compounds ?? ["Water"]) {
      const box = page.getByRole("group", { name: "Compounds" }).getByLabel(String(compound), { exact: true });
      await need(`compound '${compound}'`, box);
      if (!(await box.isChecked())) {
        const revBefore = await page.locator(".draft-revision").innerText();
        await box.click();
        await page.locator(".draft-revision").filter({ hasNotText: revBefore }).waitFor();
      }
    }
    await page.getByRole("button", { name: "Close setup" }).first().click();

    const cardName = await configureBioCard(run.bio_card);

    // Build flowsheet: Feed (S1) -> Photobioreactor (PBR-1) -> Product (S2)
    const palette = page.getByRole("complementary", { name: "Palette" });
    await need("Palette", palette);
    await palette.getByRole("button", { name: "Material stream" }).click();
    await need("inspector for S1", page.locator(".draft-inspector__title h3", { hasText: /\bS1$/ }));
    await palette.getByRole("button", { name: "Material stream" }).click();
    await need("inspector for S2", page.locator(".draft-inspector__title h3", { hasText: /\bS2$/ }));
    await palette.getByRole("button", { name: "Photobioreactor (T1)" }).click();
    await need("PBR inspector", page.getByRole("region", { name: "Photobioreactor inspector" }));
    const pbrTitle = (await page.locator(".draft-inspector__title h3").innerText()).trim();
    const pbrTag = pbrTitle.split(/\s+/).pop();

    // Configure S1: connect to PBR port 0, conditions, Water=1, culture medium.
    await selectFlowsheetObject("S1");
    const targetSelect = page.getByLabel("Stream target");
    const targetVal = await targetSelect
      .locator("option")
      .evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", pbrTag);
    if (!targetVal) throw new MissingControl(`Stream target option for '${pbrTag}' port 0`);
    await targetSelect.selectOption(targetVal);

    const feed = run.feed ?? {};
    await setQuantityField(page, "Pressure", feed.pressure ?? { value: 101325, unit: "Pa" });
    await setQuantityField(page, "Temperature", feed.temperature ?? { value: 298.15, unit: "K" });
    await setQuantityField(page, "Mass flow", feed.mass_flow ?? { value: 0.001, unit: "kg/s" });
    await page.getByRole("button", { name: "Apply conditions" }).click();

    await page.getByLabel("Water mass fraction").fill("1");
    await page.getByRole("button", { name: "Apply mass composition" }).click();

    const cultureCheck = page.getByLabel("This feed carries a culture");
    if (!(await cultureCheck.isChecked())) await cultureCheck.check();
    const fc = run.feed_culture ?? {};
    await setQuantityField(page, "Biomass X", fc.biomass ?? { value: 0.05, unit: "kg/m^3" });
    await setQuantityField(page, "Dissolved nitrogen (as N)", fc.nitrogen ?? { value: 0.05, unit: "kg/m^3" });
    await setQuantityField(page, "Dissolved phosphorus (as P)", fc.phosphorus);
    await setQuantityField(page, "Dissolved O₂", fc.oxygen ?? { value: 0.008, unit: "kg/m^3" });
    await setQuantityField(page, "DIC", fc.dic);
    await setQuantityField(page, "pH", fc.ph);
    await setQuantityField(page, "Salinity", fc.salinity ?? { value: 35, unit: "g/kg" });
    await page.getByRole("button", { name: "Apply culture" }).click();

    // Configure S2: connect source to PBR port 0.
    await selectFlowsheetObject("S2");
    const sourceSelect = page.getByLabel("Stream source");
    const sourceVal = await sourceSelect
      .locator("option")
      .evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", pbrTag);
    if (!sourceVal) throw new MissingControl(`Stream source option for '${pbrTag}' port 0`);
    await sourceSelect.selectOption(sourceVal);

    // Configure PBR parameters and pin Biology model card.
    await selectFlowsheetObject(pbrTag);
    const pbrInspector = page.getByRole("region", { name: "Photobioreactor inspector" });
    const pbrParams = run.pbr_params ?? {};
    for (const tabName of ["Geometry", "Operation", "Light & environment"]) {
      await pbrInspector.getByRole("tab", { name: tabName, exact: true }).click();
      const panel = pbrInspector.getByRole("tabpanel", { name: tabName, exact: true });
      let modified = false;
      for (const [label, entry] of Object.entries(pbrParams)) {
        if (await setQuantityField(panel, label, entry)) modified = true;
      }
      if (modified) {
        const applyBtn = panel.getByRole("button", { name: `Apply ${tabName.toLowerCase()} inputs` });
        await need(`button 'Apply ${tabName.toLowerCase()} inputs'`, applyBtn);
        const revBefore = await page.locator(".draft-revision").innerText();
        await applyBtn.click();
        await page.locator(".draft-revision").filter({ hasNotText: revBefore }).waitFor();
      }
    }

    await pbrInspector.getByRole("tab", { name: "Biology", exact: true }).click();
    const useCardBtn = pbrInspector.getByRole("button", { name: `Use model card ${cardName}`, exact: true });
    await need(`button 'Use model card ${cardName}'`, useCardBtn);
    await useCardBtn.click();
    await need(`pinned card '${cardName}'`, pbrInspector.getByRole("button", { name: `Pinned ${cardName}`, exact: true }));

    // Navigate to Dynamic Studio (`Design › Dynamic`).
    const dynLink = page.getByRole("link", { name: "Design › Dynamic", exact: true });
    await need("link 'Design › Dynamic'", dynLink);
    await dynLink.click();
    const dynRegion = page.getByRole("region", { name: "Dynamic Studio" });
    await need("region 'Dynamic Studio'", dynRegion);

    // Scenario editor
    const stepsNav = dynRegion.getByRole("navigation", { name: "Dynamic simulation steps" });
    await need("Dynamic simulation steps", stepsNav);
    await stepsNav.getByRole("button", { name: /Scenario/ }).click();
    const scenarioEditor = dynRegion.getByLabel("Scenario editor");
    await need("Scenario editor", scenarioEditor);

    const sc = run.scenario ?? {};
    const scenarioId = String(sc.id ?? "scenario-1");
    const envSelect = scenarioEditor.getByLabel("Environment profile");
    await need("select 'Environment profile'", envSelect);
    const envOpt = envSelect.locator("option", { hasText: run.environment.name }).first();
    try {
      await envOpt.waitFor({ state: "attached", timeout: 15_000 });
    } catch {
      throw new MissingControl(`Environment profile option '${run.environment.name}'`);
    }
    const envVal = await envOpt.getAttribute("value");
    if (!envVal) throw new MissingControl(`Environment profile option '${run.environment.name}'`);
    await envSelect.selectOption(envVal);

    const idField = scenarioEditor.getByLabel("Scenario id");
    if (await idField.isEnabled()) await idField.fill(scenarioId);
    if (sc.start_utc) await scenarioEditor.getByLabel("Start (UTC)").fill(String(sc.start_utc));
    if (sc.end_utc) await scenarioEditor.getByLabel("End (UTC)").fill(String(sc.end_utc));
    if (sc.output_cadence_s != null) await scenarioEditor.getByLabel("Output cadence [s]").fill(String(sc.output_cadence_s));
    if (sc.temperature_source) await scenarioEditor.getByLabel("Temperature source").selectOption(String(sc.temperature_source));

    const unitCheck = scenarioEditor.getByLabel(`Unit ${pbrTag}`);
    await need(`checkbox 'Unit ${pbrTag}'`, unitCheck);
    if (!(await unitCheck.isChecked())) await unitCheck.check();

    const thermalMode = String(sc.thermal_mode ?? "prescribed");
    await scenarioEditor.getByLabel("Thermal mode").selectOption(thermalMode);
    if (thermalMode === "state") {
      if (sc.thermal_ua != null) await scenarioEditor.getByLabel(`Thermal UA of ${pbrTag} [W/K]`).fill(String(sc.thermal_ua));
      if (sc.thermal_heat_w != null) await scenarioEditor.getByLabel(`External heat of ${pbrTag} [W]`).fill(String(sc.thermal_heat_w));
    }
    if (sc.carbon_mode) await scenarioEditor.getByLabel("Carbon mode").selectOption(String(sc.carbon_mode));

    const opticsGeometry = typeof sc.optics_geometry === "object" && sc.optics_geometry !== null
      ? sc.optics_geometry[pbrTag]
      : sc.optics_geometry;
    if (opticsGeometry != null) {
      await scenarioEditor.getByLabel(`Optics geometry of ${pbrTag}`).selectOption(String(opticsGeometry));
    }
    const backWallAlbedo = typeof sc.back_wall_albedo === "object" && sc.back_wall_albedo !== null
      ? sc.back_wall_albedo[pbrTag]
      : sc.back_wall_albedo;
    if (backWallAlbedo != null) {
      await scenarioEditor.getByLabel(`Back-wall albedo of ${pbrTag}`).fill(String(backWallAlbedo));
    }
    const wallTransmittance = typeof sc.wall_transmittance === "object" && sc.wall_transmittance !== null
      ? sc.wall_transmittance[pbrTag]
      : sc.wall_transmittance;
    if (wallTransmittance != null) {
      await scenarioEditor.getByLabel(`Wall transmittance of ${pbrTag}`).fill(String(wallTransmittance));
    }

    const init = sc.initial ?? {};
    if (init.X != null) await scenarioEditor.getByLabel(`Initial X of ${pbrTag}`).fill(String(init.X));
    if (init.N != null) await scenarioEditor.getByLabel(`Initial N of ${pbrTag}`).fill(String(init.N));
    if (init.O2 != null) await scenarioEditor.getByLabel(`Initial O2 of ${pbrTag}`).fill(String(init.O2));
    if (thermalMode === "state" && init.T != null) {
      await scenarioEditor.getByLabel(`Initial T of ${pbrTag} [K]`).fill(String(init.T));
    }
    if (sc.feed_flow_m3_s != null) await scenarioEditor.getByLabel("Feed flow of S1").fill(String(sc.feed_flow_m3_s));

    await scenarioEditor.getByRole("button", { name: "Save scenario" }).click();
    await need("'Saved scenario' status", scenarioEditor.getByRole("status").filter({ hasText: "Saved scenario" }));

    // Runs and results
    await stepsNav.getByRole("button", { name: /Run/ }).first().click();
    const runsPanel = dynRegion.getByLabel("Runs and results");
    await need("Runs and results", runsPanel);
    const scenarioToRun = runsPanel.getByLabel("Scenario to run");
    if ((await scenarioToRun.inputValue()) !== scenarioId) await scenarioToRun.selectOption(scenarioId);
    await runsPanel.getByRole("button", { name: "Start run" }).click();

    const runRow = runsPanel.locator('ul[aria-label="Dynamic runs"] li').first();
    const refusal = runsPanel.locator(".dyn-refusal, [role='alert']").first();
    await need("dynamic run row or refusal", runRow.or(refusal).first());
    if (await refusal.isVisible()) {
      throw new Error(`Dynamic Studio run refused: ${(await refusal.innerText()).trim()}`);
    }
    const statusBadge = runRow.locator("[data-run-status]");
    await statusBadge.filter({ hasText: /succeeded|failed|cancelled/ }).waitFor({ timeout: 120_000 });
    const finalStatus = (await statusBadge.innerText()).trim();
    if (finalStatus !== "succeeded") {
      const errText = (await runsPanel.innerText()).trim();
      throw new Error(`Dynamic Studio run ended with status '${finalStatus}': ${errText}`);
    }
  };

  await step("run", "run", async () => {
    const run = walkInput.run;
    if (run?.mode === "dynamic") {
      await runDynamicWalk(run);
      return;
    }
    if (!run?.card_title) throw new Error(`walk input has no [run] card_title (${walkFile})`);
    const tools = page.getByRole("navigation", { name: "Design tools" });
    await need("navigation 'Design tools'", tools);
    if (!(await tools.getByRole("link", { name: "Runs", exact: true }).isVisible())) await tools.getByText("More Design tools").click();
    await need("link 'Runs'", tools.getByRole("link", { name: "Runs", exact: true }));
    await tools.getByRole("link", { name: "Runs", exact: true }).click();
    const section = page.getByRole("region", { name: "Banco di prova" });
    await need("region 'Banco di prova'", section);
    const form = section.getByRole("region", { name: "Nuova esecuzione" });
    await need("'Nuova esecuzione' card form", form);
    await need("card list", form.getByLabel("Correlazione"));
    await form.getByLabel("Correlazione").selectOption({ label: run.card_title }).catch(() => {
      throw new MissingControl(`card '${run.card_title}' in 'Correlazione'`);
    });
    for (const [label, value] of Object.entries(run.fields ?? {})) {
      const input = form.getByLabel(new RegExp(`^${label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?:\\s*\\(|$)`, "u"));
      await need(`field '${label}'`, input);
      await input.fill(String(value));
    }
    for (const [label, value] of Object.entries(run.options ?? {})) {
      const select = form.getByLabel(new RegExp(`^${label}`));
      await need(`option '${label}'`, select);
      await select.selectOption(String(value));
    }
    await form.getByRole("button", { name: "Esegui" }).click();
    const detail = section.getByRole("region", { name: "Dettaglio risultato" });
    await need("'Dettaglio risultato'", detail, 60_000);
    // The board needs a usable run. A result still "Non verificato" has no visible control that records checks or a verdict.
    if ((await detail.innerText()).includes("Non verificato")) {
      throw new MissingControl(
        `a visible control that makes the '${run.card_title}' run usable: the result shows 'Non verificato' ('Nessun controllo registrato') and the Runs screen offers no way to record checks or a verdict on a run`
      );
    }
  });

  // 5. compare: the board's Confronto detail shows computed against published.
  await step("compare", "compare", async () => {
    await openBoard();
    const c = cell("compare");
    await need("cell 'Confronto'", c);
    await c.click();
    const detail = page.locator(".readiness-board__detail");
    await need("Confronto detail", detail);
    for (const text of ["Calcolato", "Pubblicato", "Scarto"]) await need(`'${text}' in Confronto detail`, detail.getByText(text).first());
  });

  // 6. verdict: record it and accept it (no board cell of its own; the Decisione step needs it).
  await step("verdict", null, async () => {
    const detail = page.locator(".readiness-board__detail");
    await need("button 'Registra verdetto'", detail.getByRole("button", { name: "Registra verdetto" }));
    await detail.getByRole("button", { name: "Registra verdetto" }).click();
    const rationale = detail.locator(".readiness-board__rationale-input");
    await need("rationale field", rationale);
    await rationale.fill(String(walkInput.verdict?.rationale ?? "Verified in the case walk."));
    await need("button 'Accetta verdetto'", detail.getByRole("button", { name: "Accetta verdetto" }));
    await detail.getByRole("button", { name: "Accetta verdetto" }).click();
    await need("accepted verdict", page.locator('.readiness-board__verdict-status[data-status="accepted"]'));
  });

  // 7. decide: record the decision on the accepted verdict.
  await step("decide", "decide", async () => {
    await cell("decide").click();
    const form = page.locator(".readiness-board__decision-form");
    await need("decision form", form);
    const decision = walkInput.decision ?? {};
    await form.getByLabel("Titolo").fill(String(decision.title ?? "Case walk decision"));
    await form.getByLabel("Decisione", { exact: true }).fill(String(decision.text ?? "The model reproduces the published value."));
    await form.getByLabel("Motivazione (opzionale)").fill(String(decision.rationale ?? "Accepted verdict within tolerance."));
    await form.getByRole("button", { name: "Registra decisione" }).click();
    await need("green 'Decisione' cell", page.locator('.readiness-board__cell-button[aria-label*="Decisione"][data-status="green"]').first());
  });

  // 8. answer: the Ricerca retrieval check over a folder holding the paper text.
  await step("answer", "answer", async () => {
    const answer = walkInput.answer;
    if (!answer?.question || !answer?.expected) throw new Error(`walk input has no [answer] question and expected (${walkFile})`);
    await writeFile(join(docsDir, "paper.md"), await readFile(join(packDir, "case_walks", walkInput.paper_file)));
    await openMemory("Ricerca");
    await need("field 'Percorso della cartella'", page.getByLabel("Percorso della cartella"));
    await page.getByLabel("Percorso della cartella").fill(docsDir);
    await page.getByRole("button", { name: "Registra cartella" }).click();
    await need("'Cartella registrata'", page.getByText("Cartella registrata:", { exact: false }));
    await page.getByRole("button", { name: "Aggiorna cartella" }).click();
    await need("'Inclusi: N, Saltati: 0'", page.getByText(/Inclusi: [1-9]\d*, Saltati: 0\b/));
    await page.getByLabel("Domanda").fill(answer.question);
    await page.getByLabel("Titolo o ID atteso").fill(answer.expected);
    await page.getByRole("button", { name: "Verifica recupero" }).click();
    await need("verdict 'Utilizzabile'", page.getByText("Utilizzabile", { exact: true }));
  });

  // Final: reload the board; all seven cells green on screen and in the board read.
  await step("final_reload", null, async () => {
    await openBoard();
    await page.reload({ waitUntil: "networkidle" });
    await need("board after reload", page.locator(".readiness-board"));
    for (const s of STEPS) await need(`green '${s}' cell after reload`, page.locator(`.readiness-board__cell-button[data-status="green"]`, { hasText: { paper: "Articolo", facts: "Dati", bound: "Ingressi legati", run: "Calcolo", compare: "Confronto", decide: "Decisione", answer: "Risposta" }[s] }).first());
    const now = await checkpoint("final_reload");
    const red = STEPS.filter((s) => now.cells[s] !== "green");
    if (red.length) throw new Error(`cells still red after reload: ${red.join(", ")}`);
  });

  if (summary.console_errors.length) throw new Error(`console errors: ${JSON.stringify(summary.console_errors)}`);
  if (summary.page_errors.length) throw new Error(`page errors: ${JSON.stringify(summary.page_errors)}`);
  summary.passed = true;
  await context.close();
} catch (error) {
  summary.passed = false;
  summary.first_failing_step = current;
  summary.failure = {
    step: current,
    message: scrub(error.message ?? error),
    missing_control: error instanceof MissingControl ? scrub(error.message) : null,
    board_missing: last?.missing ?? null
  };
  process.exitCode = 1;
} finally {
  await browser?.close();
  server.kill("SIGTERM");
  for (let i = 0; i < 20 && server.exitCode === null; i++) await delay(250);
  if (server.exitCode === null) server.kill("SIGKILL");
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
  await rm(docsDir, { recursive: true, force: true }).catch(() => {});
  summary.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
  console.log(JSON.stringify({ pack_id: summary.pack_id, case_id: caseId, passed: summary.passed, first_failing_step: summary.first_failing_step, failure: summary.failure }));
}
