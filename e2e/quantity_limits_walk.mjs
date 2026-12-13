#!/usr/bin/env node
// Spec 471 (QUANTITY-LIMITS-1): clean-profile browser walk from `/` via visible controls.
// Usage:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   node e2e/quantity_limits_walk.mjs <evidence-dir>

import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/quantity_limits_walk.mjs <evidence-dir>");
  process.exit(0);
}

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8471);
const assert = (cond, msg) => {
  if (!cond) throw new Error(msg);
};
assert(port !== 8000, "port 8000 is the live app; refusing");
assert(process.argv[2], "usage: quantity_limits_walk.mjs <evidence-dir>");
const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const portFree = () =>
  new Promise((ok, fail) => {
    const probe = createServer()
      .once("error", () => fail(new Error(`port ${port} is in use`)))
      .once("listening", () => probe.close(ok))
      .listen(port, "127.0.0.1");
  });

await portFree();
const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-471-"));
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  LANG: "C.UTF-8",
  LC_ALL: "C.UTF-8",
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
};
const init = spawnSync(python, ["-c", "from app.core.database import initialize_database; initialize_database()"], {
  cwd: backend,
  env,
  encoding: "utf8",
});
assert(init.status === 0, `DB init failed: ${init.stderr}`);
const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

for (let i = 0; i < 60; i++) {
  assert(server.exitCode === null, "backend exited early");
  try {
    const res = await fetch(`${base}/api/health`);
    if (res.ok) break;
  } catch {
    // wait
  }
  await delay(250);
}

const pageErrors = [];
const http5xx = [];
const browser = await chromium.launch({ headless: true });

try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (err) => pageErrors.push(err.message));
  page.on("response", (res) => {
    if (res.status() >= 500) http5xx.push(`${res.status()} ${res.url()}`);
  });

  await page.goto(base, { waitUntil: "networkidle" });
  const wsInput = page.getByPlaceholder(/workspace name/i).or(page.getByLabel(/workspace name/i)).first();
  if (await wsInput.isVisible().catch(() => false)) {
    await wsInput.fill("Quantity Limits Walk");
    await page.getByRole("button", { name: /create workspace/i }).click();
    await page.waitForLoadState("networkidle");
  }

  // Navigate to Process via visible navigation
  const processLink = page.getByRole("link", { name: /process/i }).or(page.getByRole("button", { name: /process/i })).first();
  await processLink.click();
  await page.waitForLoadState("networkidle");

  // Open Biology model library
  await page.getByRole("button", { name: /biology/i }).click();
  await page.getByRole("button", { name: /new empty template/i }).click();
  await page.getByTestId("bio-limit-missing-dissolved_oxygen").waitFor({ state: "visible" });
  await page.screenshot({ path: join(evidence, "01-bio-missing-limits.png"), fullPage: true });

  // Add dissolved_oxygen limit
  await page.getByLabel("Limit quantity").fill("dissolved_oxygen");
  await page.getByLabel("Limit min").fill("0.004");
  await page.getByLabel("Limit max").fill("0.02");
  await page.getByLabel("Limit unit").fill("kg/m^3");
  await page.getByRole("button", { name: /save quantity limit/i }).click();
  await page.getByTestId("bio-limit-row-dissolved_oxygen").getByText("0.004").waitFor({ state: "visible" });

  // Create card, then edit another limit so repin button appears, then repin
  await page.getByRole("button", { name: /save model card/i }).click();
  await page.getByLabel("Limit quantity").fill("ph");
  await page.getByLabel("Limit min").fill("6.5");
  await page.getByLabel("Limit max").fill("8.5");
  await page.getByLabel("Limit unit").fill("pH");
  await page.getByRole("button", { name: /save quantity limit/i }).click();
  await page.getByRole("button", { name: /update card to latest set/i }).click();
  await page.screenshot({ path: join(evidence, "02-bio-limits-and-repin.png"), fullPage: true });

  assert(pageErrors.length === 0, `Page errors: ${pageErrors.join("; ")}`);
  assert(http5xx.length === 0, `HTTP 5xx errors: ${http5xx.join("; ")}`);

  await writeFile(
    join(evidence, "summary.json"),
    JSON.stringify({ spec: "471", status: "pass", pageErrors: 0, http5xx: 0 }, null, 2),
  );
  console.log("471 quantity limits browser walk: PASS");
} finally {
  await browser.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
}
