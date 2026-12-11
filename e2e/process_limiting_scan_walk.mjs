#!/usr/bin/env node
// Spec 473 PROCESS-LIMITING-SCAN-1: from a fresh temporary data root and visible controls only, create a Process draft,
// add a photobioreactor, set the parameters the screening hydraulics and the oxygen balance need (everything except the Biology card), open "Vincoli", enter draft-wide scan settings
// and Save. Checks: the binding check is first and marked "vincolante" with its margin; the oxygen check (no pinned
// Biology card) shows "manca: model_card" and is never shown as passed; the numbers on screen match
// GET /workspaces/{ws}/process/drafts/{id}/limiting-scan for the same revision; Clear removes the settings and the
// checks go back to missing. No DWSIM run is needed. Evidence: walk.json (pass/fail per check), screenshots, backend.log.

import { createHash } from "node:crypto";
import { openSync } from "node:fs";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/process_limiting_scan_walk.mjs <evidence-dir>\nJARVISOS_PROOF_PORT (default 8484); no DWSIM needed");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: node e2e/process_limiting_scan_walk.mjs <evidence-dir>");

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8484);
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

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-473-data-"));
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

const walk = { spec: "473", head, browser: null, started_at: new Date().toISOString(), checks: [], scans: {}, requests: [],
  console_errors: [], page_errors: [], screenshots: [] };
const check = (id, pass, detail) => {
  walk.checks.push({ id, pass: Boolean(pass), detail });
  console.log(`${pass ? "PASS" : "FAIL"} ${id}${pass ? "" : `: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`}`);
};

// Number formatting exactly as the panel shows it (4 significant digits; margin in percent with one decimal).
const num = (value) => Number(value.toPrecision(4)).toString();
const percent = (fraction) => `${Number((fraction * 100).toFixed(1))}%`;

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
  const context = await browser.newContext({ viewport: { width: 1440, height: 1200 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (m) => { if (m.type() === "error") walk.console_errors.push(m.text()); });
  page.on("pageerror", (e) => walk.page_errors.push(String(e)));
  page.on("request", (r) => walk.requests.push({ method: r.method(), url: r.url().replace(base, "") }));

  const panelScans = [];
  page.on("response", async (r) => {
    if (r.request().method() === "GET" && /\/limiting-scan$/.test(new URL(r.url()).pathname) && r.ok()) panelScans.push(await r.json().catch(() => null));
  });

  const shot = async (name) => {
    const file = join(evidence, `${String(walk.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    walk.screenshots.push({ file: file.slice(evidence.length + 1), sha256: createHash("sha256").update(await readFile(file)).digest("hex") });
  };

  // 1. From `/`: Design, a new question (this makes the workspace), Design tools > Process editor
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".guided-flow-bar").waitFor();
  await page.locator(".guided-flow-bar__new-btn").click();
  await page.locator('.guided-flow-bar__create-form input[type="text"]').first().fill("Vincoli Process");
  const created = page.waitForResponse((r) => r.request().method() === "POST" && /\/engineering\/guided-questions$/.test(r.url()));
  await page.getByRole("button", { name: "Crea domanda" }).click();
  const workspaceId = (await (await created).json()).workspace_id;
  if (!workspaceId) throw new Error("question has no workspace_id");
  await page.locator(".guided-flow-bar__question-card", { hasText: "Vincoli Process" }).click();
  const tools = page.getByRole("navigation", { name: "Design tools" });
  if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible())) await tools.getByText("More Design tools").click();
  await tools.getByRole("link", { name: "Process editor", exact: true }).click();
  await page.getByRole("heading", { name: "Process workspace" }).waitFor();

  // 2. A draft and a photobioreactor, through the visible controls
  const draftTab = page.getByRole("tab", { name: "Flowsheet draft" });
  if (await draftTab.count()) await draftTab.click();
  await page.getByRole("button", { name: "Create process draft" }).click();
  await page.getByRole("toolbar", { name: "Process actions" }).waitFor();
  await shot("draft-created");
  await page.getByRole("complementary", { name: "Palette" }).getByRole("button", { name: "Photobioreactor (T1)", exact: true }).click();
  const inspector = page.getByRole("region", { name: "Photobioreactor inspector" });
  await inspector.waitFor();
  const unitTag = ((await page.locator("[data-process-unit-id]").first().textContent()) ?? "").trim();
  check("setup.pbr photobioreactor unit is on the canvas", unitTag.length > 0, { unitTag });

  // 3. The parameters the screening hydraulics need (Geometry, then Operation, then Light & environment tabs)
  const PARAMS = [
    ["Geometry", [["Tube inner diameter", "0.05", "m"], ["Tube length", "100", "m"]]],
    ["Operation", [["Liquid velocity", "0.5", "m/s"], ["Baffle friction multiplier", "1.5", null],
      ["Oxygen saturation concentration", "8", "mg/L"]]],
    ["Light & environment", [["Mean culture temperature", "25", "degC"]]],
  ];
  for (const [tab, fields] of PARAMS) {
    await inspector.getByRole("tab", { name: tab, exact: true }).click();
    const panel = inspector.getByRole("tabpanel").filter({ has: page.locator(":visible") }).locator(":visible").first();
    for (const [label, value, unit] of fields) {
      await inspector.getByRole("textbox", { name: label, exact: true }).fill(value);
      if (unit) {
        // A parameter with one display unit has a disabled chooser; it must already show the unit we mean.
        const chooser = inspector.getByLabel(`${label} unit`, { exact: true });
        if (await chooser.isEnabled()) await chooser.selectOption(unit);
        else if ((await chooser.inputValue()) !== unit) throw new Error(`${label}: fixed unit is not ${unit}`);
      }
    }
    await inspector.getByRole("button", { name: new RegExp(`^Apply ${tab.toLowerCase().replace(/[&]/g, "\\&")} inputs$`) }).click();
    await page.waitForResponse((r) => r.request().method() === "POST" && /\/process\/drafts\/[^/]+\/patch/.test(r.url()), { timeout: 15_000 }).catch(() => undefined);
    void panel;
  }
  await shot("pbr-parameters-set");

  // 4. Open "Vincoli": before any setting, every check is missing and none is binding
  const draftId = (await (await fetch(`${base}/workspaces/${workspaceId}/process/drafts`)).json());
  const draftRow = Array.isArray(draftId) ? draftId[0] : draftId.drafts[0];
  const scanUrl = `${base}/workspaces/${workspaceId}/process/drafts/${draftRow.draft_id}/limiting-scan`;
  const fetchScan = async () => (await fetch(scanUrl)).json();
  await page.getByRole("button", { name: "Vincoli", exact: true }).click();
  const panel = page.getByRole("region", { name: "Vincoli", exact: true });
  const checksList = panel.getByRole("list", { name: "Vincoli verificati" });
  await checksList.waitFor();
  await shot("vincoli-before-settings");
  const before = await fetchScan();
  walk.scans.before = before;
  check("before.a no check is binding and every check is missing",
    before.binding === null && before.checks.length === 2 && before.checks.every((c) => c.verdict === "missing" && !c.binding), before.checks.map((c) => [c.check, c.verdict]));
  check("before.b the panel shows no 'vincolante' and no 'rispettato'",
    (await panel.getByText("vincolante", { exact: true }).count()) === 0 && (await panel.getByText("rispettato", { exact: true }).count()) === 0, null);

  // 5. Draft-wide scan settings through the panel, then Save
  const draftWide = panel.getByRole("group", { name: "Impostazioni vincoli: Tutta la bozza" });
  const setting = async (label, value, unit) => {
    await draftWide.getByLabel(label, { exact: true }).fill(value);
    if (unit) await draftWide.getByLabel(`${label} unit`, { exact: true }).selectOption(unit);
  };
  await setting("Inlet oxygen, fraction of saturation", "1.0");
  await setting("Oxygen limit, fraction of saturation", "3.0");
  await setting("Daytime peak volumetric productivity", "1.2", "kg/(m3*d)");
  await setting("Available pump head", "20", "kPa");
  await shot("settings-typed");
  await draftWide.getByRole("button", { name: "Save", exact: true }).click();
  await panel.locator(".scan-check--binding").waitFor();
  await page.waitForTimeout(500);
  await shot("vincoli-after-save");

  // 6. The panel against the route, same revision
  const after = await fetchScan();
  walk.scans.after = after;
  const items = await panel.locator("ul.scan-checks > li").evaluateAll((lis) => lis.map((li) => ({
    binding: li.classList.contains("scan-check--binding"),
    quantity: li.querySelector(".scan-check__header strong")?.innerText.trim() ?? null,
    text: li.innerText.replace(/\s+/g, " ").trim(),
    chips: [...li.querySelectorAll(".scan-chip")].map((c) => c.innerText.trim()),
    meter: li.querySelector("[role=meter]")?.getAttribute("aria-valuenow") ?? null,
  })));
  walk.panel_items = items;
  const bindingApi = after.checks[0];
  const oxygenApi = after.checks.find((c) => c.check === "oxygen_length");
  check("after.a route has the head check binding, computed, ranked first",
    after.binding?.check === "loop_head" && bindingApi.binding && bindingApi.verdict !== "missing" && bindingApi.margin !== null,
    { binding: after.binding, first: bindingApi?.check, verdict: bindingApi?.verdict });
  check("after.b binding check is at the top of the panel, marked 'vincolante'",
    items[0]?.binding && items[0].chips.includes("vincolante") && items.filter((i) => i.binding).length === 1 && items[0].quantity === bindingApi.quantity, items[0]);
  check("after.c binding check shows the margin percent from the route",
    items[0].text.includes(`margine ${percent(bindingApi.margin)}`), { shown: items[0].text, margin: bindingApi.margin });
  check("after.d binding check shows value and limit from the route",
    items[0].text.includes(`${num(bindingApi.value)} `) && items[0].text.includes(`limite ${num(bindingApi.limit)} `),
    { shown: items[0].text, value: bindingApi.value, limit: bindingApi.limit });
  check("after.e utilisation bar equals the route's utilisation", items[0].meter === String(Math.round(bindingApi.utilisation * 100)), { meter: items[0].meter, utilisation: bindingApi.utilisation });
  check("after.f allowed length from head equals the route's derived value",
    items[0].text.includes(`lunghezza consentita dalla prevalenza: ${num(bindingApi.derived.allowed_length)} m`), { shown: items[0].text, derived: bindingApi.derived });
  const oxygenItem = items.find((i) => i.quantity === oxygenApi.quantity);
  check("after.g route: oxygen check is missing and names model_card",
    oxygenApi.verdict === "missing" && oxygenApi.value === null && oxygenApi.reason?.missing?.includes("model_card"), oxygenApi);
  check("after.h panel: oxygen check shows 'manca: model_card', not binding, never passed or exceeded",
    oxygenItem && oxygenItem.text.includes("manca: model_card") && !oxygenItem.binding && !/rispettato|superato/.test(oxygenItem.text) && oxygenItem.meter === null, oxygenItem);
  check("after.i panel order is the route's order (computed first, missing after)",
    items.length === after.checks.length && items.every((item, i) => item.quantity === after.checks[i].quantity), items.map((i) => i.quantity));
  const panelScan = panelScans.at(-1);
  check("after.j the panel's own request for this revision returned the same scan as the route",
    Boolean(after.revision) && panelScan?.revision === after.revision && JSON.stringify(panelScan) === JSON.stringify(after),
    { panel_revision: panelScan?.revision, route_revision: after.revision });
  const draftWideStored = after.settings.draft ?? {};
  check("after.k route stores the draft-wide settings as typed (inlet 1.0, limit 3.0, 1.2 kg/(m3*d), head 20 kPa)",
    draftWideStored.inlet_oxygen_fraction?.value === 1 && draftWideStored.oxygen_limit_fraction?.value === 3 &&
    draftWideStored.peak_volumetric_productivity?.value === 1.2 && draftWideStored.peak_volumetric_productivity?.unit === "kg/(m3*d)" &&
    draftWideStored.available_head?.value === 20 && draftWideStored.available_head?.unit === "kPa", draftWideStored);

  // 7. Clear: settings go, checks go back to missing
  await draftWide.getByRole("button", { name: "Clear", exact: true }).click();
  await panel.locator(".scan-check--binding").waitFor({ state: "detached" });
  await page.waitForTimeout(500);
  await shot("vincoli-after-clear");
  const cleared = await fetchScan();
  walk.scans.cleared = cleared;
  const clearedItems = await panel.locator("ul.scan-checks > li").evaluateAll((lis) => lis.map((li) => li.innerText.replace(/\s+/g, " ").trim()));
  check("clear.a route has no scan settings and no binding check, every check missing",
    Object.keys(cleared.settings).length === 0 && cleared.binding === null && cleared.checks.every((c) => c.verdict === "missing"),
    { settings: cleared.settings, binding: cleared.binding });
  check("clear.b panel shows every check as manca, none binding, none passed",
    clearedItems.length === cleared.checks.length && clearedItems.every((t) => t.includes("manca") && !/rispettato|superato/.test(t)) &&
    (await panel.getByText("vincolante", { exact: true }).count()) === 0, clearedItems);
  check("clear.c the draft-wide inputs are empty again",
    (await draftWide.getByLabel("Available pump head", { exact: true }).inputValue()) === "", null);
  check("clear.d clearing made a new revision", cleared.revision !== after.revision, { after: after.revision, cleared: cleared.revision });

  check("console and page errors absent", !walk.console_errors.length && !walk.page_errors.length, { console: walk.console_errors, page: walk.page_errors });
  check("no request to port 8000 or a provider", walk.requests.every((r) => !r.url.includes(":8000")), null);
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
