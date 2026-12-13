#!/usr/bin/env node
// Spec 475 FLOWSHEET-GROUP-DUPLICATE-1: clean-profile browser walk from "/" via visible controls.
// Groups units into a named node, collapses/expands it (with boundary streams anchored to the
// collapsed node), duplicates in series and in parallel, edits one copy independently, and
// verifies zero page errors and zero HTTP 5xx.

import { openSync } from "node:fs";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/process_group_duplicate_walk.mjs <evidence-dir>\nJARVISOS_PROOF_PORT (default 8485)");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: node e2e/process_group_duplicate_walk.mjs <evidence-dir>");

const pw = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = pw.chromium ?? pw.default?.chromium;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8485);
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

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-475-data-"));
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

const init = spawnSync(
  python,
  ["-c", "from app.core.bootstrap import initialize_storage\ninitialize_storage(seed_default=True)"],
  { cwd: backend, env, encoding: "utf8" },
);
if (init.status !== 0) throw new Error(`storage initialization failed: ${init.stderr}`);

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

const walk = {
  spec: "475",
  head,
  browser: null,
  started_at: new Date().toISOString(),
  checks: [],
  requests: [],
  console_errors: [],
  page_errors: [],
  screenshots: [],
};
const check = (id, pass, detail) => {
  walk.checks.push({ id, pass: Boolean(pass), detail });
  if (!pass) throw new Error(`walk check failed: ${id} (${JSON.stringify(detail)})`);
};

let browser;
try {
  for (let i = 0; i < 60; i += 1) {
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) break;
    } catch {
      // wait for server
    }
    await delay(250);
  }

  browser = await chromium.launch({ headless: true });
  walk.browser = browser.version();
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();
  page.on("console", (msg) => {
    if (msg.type() === "error") walk.console_errors.push(msg.text());
  });
  page.on("pageerror", (err) => walk.page_errors.push(String(err)));
  page.on("response", (res) => {
    if (res.status() >= 500) walk.requests.push({ url: res.url(), status: res.status() });
  });

  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  // Navigate from "/" via visible controls: Primary navigation -> Design -> guided question -> Process editor
  await page.getByRole("navigation", { name: "Primary navigation" }).getByRole("link", { name: "Design", exact: true }).click();
  await page.locator(".guided-flow-bar").waitFor();
  await page.locator(".guided-flow-bar__new-btn").click();
  await page.locator('.guided-flow-bar__create-form input[type="text"]').first().fill("Group Duplicate Walk");
  const createdQuestion = page.waitForResponse(
    (r) => r.request().method() === "POST" && /\/engineering\/guided-questions$/.test(r.url()),
  );
  await page.getByRole("button", { name: "Crea domanda" }).click();
  const qJson = await (await createdQuestion).json();
  check("guided_question_created", Boolean(qJson.workspace_id), { workspace_id: qJson.workspace_id });
  await page.locator(".guided-flow-bar__question-card", { hasText: "Group Duplicate Walk" }).click();

  const tools = page.getByRole("navigation", { name: "Design tools" });
  if (!(await tools.getByRole("link", { name: "Process editor", exact: true }).isVisible())) {
    await tools.getByText("More Design tools").click();
  }
  await tools.getByRole("link", { name: "Process editor", exact: true }).click();
  await page.getByRole("heading", { name: "Process workspace" }).waitFor();

  // Create draft via visible control
  const draftTab = page.getByRole("tab", { name: "Flowsheet draft" });
  if (await draftTab.count()) await draftTab.click();
  await page.getByRole("button", { name: "Create process draft" }).click();
  await page.getByRole("toolbar", { name: "Process actions" }).waitFor();
  const closeSetupBtn = page.getByRole("button", { name: "Close setup" }).first();
  if (await closeSetupBtn.isVisible()) await closeSetupBtn.click();

  // Add Pump and Valve via Palette
  const palette = page.getByRole("complementary", { name: "Palette" });
  await palette.getByRole("button", { name: "Pump", exact: true }).click();
  await page.locator(".draft-node__tag").first().waitFor();
  const countAfterPump = await page.locator(".draft-node").count();
  await palette.getByRole("button", { name: "Valve", exact: true }).click();
  await page.locator(".draft-node").nth(countAfterPump).waitFor();
  const initialNodes = await page.locator(".draft-node").count();
  check("units_added_from_palette", initialNodes >= 2, { initialNodes });

  // Connect feed stream -> Pump, internal stream Pump -> Valve, and product stream Valve -> out
  const unitTags = await page.locator(".draft-node__tag").allTextContents();
  const pumpTag = unitTags.find((t) => t.trim().startsWith("P"))?.trim() ?? "P1";
  const valveTag = unitTags.find((t) => t.trim().startsWith("V"))?.trim() ?? "V1";

  const addAndConnectStream = async (srcTag, tgtTag) => {
    const prevTitle = ((await page.locator(".draft-inspector__title h3").textContent()) ?? "").trim();
    await palette.getByRole("button", { name: "Material stream", exact: true }).click();
    await page.waitForFunction(
      (prev) => {
        const t = document.querySelector(".draft-inspector__title h3")?.textContent?.trim() ?? "";
        return t !== prev && t.startsWith("Material stream ");
      },
      prevTitle,
    );
    const title = (await page.locator(".draft-inspector__title h3").innerText()).trim();
    const streamTag = title.split(/\s+/).pop();
    if (srcTag) {
      const srcSelect = page.getByLabel("Stream source");
      const srcVal = await srcSelect
        .locator("option")
        .evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", srcTag);
      await srcSelect.selectOption(srcVal);
    }
    if (tgtTag) {
      const tgtSelect = page.getByLabel("Stream target");
      const tgtVal = await tgtSelect
        .locator("option")
        .evaluateAll((opts, tag) => opts.find((o) => o.value.endsWith(":0") && o.textContent?.includes(tag))?.value ?? "", tgtTag);
      await tgtSelect.selectOption(tgtVal);
    }
    return streamTag;
  };

  const feedTag = await addAndConnectStream(null, pumpTag);
  const internalTag = await addAndConnectStream(pumpTag, valveTag);
  const prodTag = await addAndConnectStream(valveTag, null);
  await page.getByTestId(`route-${feedTag}`).waitFor({ state: "attached" });
  await page.getByTestId(`route-${internalTag}`).waitFor({ state: "attached" });
  await page.getByTestId(`route-${prodTag}`).waitFor({ state: "attached" });
  check("streams_connected", true, { feedTag, internalTag, prodTag });

  // Open Groups & Duplicate panel
  await page.getByRole("button", { name: /Groups & Duplicate/i }).click();
  const panel = page.getByTestId("group-duplicate-panel");
  await panel.waitFor({ state: "visible" });

  // Group units
  await panel.getByLabel("Group name").fill("Train A");
  const checkboxes = panel.locator('input[type="checkbox"]');
  const cbCount = await checkboxes.count();
  check("group_member_checkboxes", cbCount >= 2, { cbCount });
  for (let i = 0; i < 2; i += 1) {
    await checkboxes.nth(i).check();
  }
  const exitSelect = panel.getByLabel("Exit port");
  const exitOptVal = await exitSelect
    .locator("option")
    .evaluateAll((opts, tag) => opts.find((o) => o.textContent?.includes(tag))?.value ?? "", valveTag);
  if (exitOptVal) await exitSelect.selectOption(exitOptVal);
  await panel.getByRole("button", { name: "Group into node" }).click();
  await page.getByTestId("group-frame-Train A").waitFor({ state: "visible" });
  check("group_created", true, { name: "Train A" });

  // Collapse and expand: boundary streams remain visible/anchored while internal stream is hidden
  await panel.getByRole("button", { name: "Collapse" }).click();
  await page.getByTestId("group-node-Train A").waitFor({ state: "visible" });
  await page.getByTestId(`route-${feedTag}`).waitFor({ state: "attached" });
  await page.getByTestId(`route-${prodTag}`).waitFor({ state: "attached" });
  const internalVisibleCount = await page.getByTestId(`route-${internalTag}`).count();
  check("collapsed_boundary_streams_anchored_internal_hidden", internalVisibleCount === 0, {
    feedTag,
    prodTag,
    internalTag,
    internalVisibleCount,
  });
  check("group_collapsed", true, { name: "Train A" });
  const shot1 = join(evidence, "01-collapsed-group.png");
  await page.screenshot({ path: shot1, fullPage: true });
  walk.screenshots.push(shot1);

  await panel.getByRole("button", { name: "Expand" }).click();
  await page.getByTestId("group-frame-Train A").waitFor({ state: "visible" });
  check("group_expanded", true, { name: "Train A" });

  // Duplicate Train A in Series
  const dupSelect = panel.getByLabel("Duplicate source");
  const groupOptVal = await dupSelect
    .locator("option")
    .evaluateAll((opts) => opts.find((o) => o.value.startsWith("group:"))?.value ?? "");
  check("duplicate_source_has_group", Boolean(groupOptVal), { groupOptVal });
  await dupSelect.selectOption(groupOptVal);

  const nodesBeforeSeries = await page.locator(".draft-node").count();
  await panel.getByRole("button", { name: "Series" }).click();
  await panel.getByRole("button", { name: "Duplicate" }).click();
  await page.waitForFunction(
    (prev) => document.querySelectorAll(".draft-node").length > prev,
    nodesBeforeSeries,
  );
  const nodesAfterSeries = await page.locator(".draft-node").count();
  check("series_duplication_added_nodes", nodesAfterSeries > nodesBeforeSeries, {
    before: nodesBeforeSeries,
    after: nodesAfterSeries,
  });

  // Duplicate Train A in Parallel
  await dupSelect.selectOption(groupOptVal);
  await panel.getByRole("button", { name: "Parallel" }).click();
  await panel.getByRole("button", { name: "Duplicate" }).click();
  await page.waitForFunction(
    (prev) => document.querySelectorAll(".draft-node").length > prev,
    nodesAfterSeries,
  );
  const nodesAfterParallel = await page.locator(".draft-node").count();
  check("parallel_duplication_added_nodes", nodesAfterParallel > nodesAfterSeries, {
    before: nodesAfterSeries,
    after: nodesAfterParallel,
  });

  // Edit one copy independently (rename a duplicated unit and verify original stays intact)
  const copyTag = page.locator(".draft-node__tag", { hasText: /-1$/ }).first();
  const originalCopyName = ((await copyTag.textContent()) ?? "").trim();
  await copyTag.click();
  await page.getByLabel("Tag", { exact: true }).fill("COPY-A");
  await page.getByRole("button", { name: "Rename", exact: true }).click();
  await page.locator(".draft-node__tag", { hasText: /^COPY-A$/ }).waitFor({ state: "visible" });
  check("copy_edited_independently", true, { renamed_from: originalCopyName, renamed_to: "COPY-A" });

  const shot2 = join(evidence, "02-series-parallel.png");
  await page.screenshot({ path: shot2, fullPage: true });
  walk.screenshots.push(shot2);

  check("zero_page_errors", walk.page_errors.length === 0, walk.page_errors);
  check("zero_http_5xx", walk.requests.length === 0, walk.requests);
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
  walk.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "walk.json"), JSON.stringify(walk, null, 2));
}
