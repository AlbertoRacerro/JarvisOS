#!/usr/bin/env node
// Spec 484 (ECON-PROFILES-1): clean-profile Chromium walk for V0 prototype vs V1 target should-cost.
// Usage:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   node e2e/econ_profiles_walk.mjs <evidence-dir> [<data-root-copy>]
import { createHash } from "node:crypto";
import { openSync, closeSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/econ_profiles_walk.mjs <evidence-dir> [<data-root-copy>]");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: econ_profiles_walk.mjs <evidence-dir> [<data-root-copy>]");

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8484);
const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => {
  if (!ok) throw new Error(message);
};

assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port");
await mkdir(evidence, { recursive: true });

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-484-data-"));
if (process.argv[3]) {
  if (spawnSync("python3", [resolve(root, "scripts/vault_guard.py"), "check", resolve(process.argv[3])], { stdio: "inherit" }).status !== 0) {
    throw new Error("source data root refused by vault guard");
  }
  await cp(resolve(process.argv[3]), dataRoot, { recursive: true });
}
const controlDir = join(dataRoot, "control");
await mkdir(join(controlDir, "continuity", "jobs"), { recursive: true });
await mkdir(join(dataRoot, "relay-repo", ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });

const env = Object.fromEntries(
  Object.entries(process.env).filter(([key]) => !/^(JARVIS|OPENAI|ANTHROPIC|OLLAMA|SCW_|SCALEWAY)/i.test(key))
);
Object.assign(env, {
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVISOS_CORS_ORIGINS: base,
  JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: join(controlDir, "continuity"),
  JARVIS_RELAY_REPO: join(dataRoot, "relay-repo"),
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
});

const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();

const seedScript = `
import json
from fastapi.testclient import TestClient
from app.core.bootstrap import initialize_storage
from app.main import create_app

initialize_storage()
app = create_app()
with TestClient(app) as client:
    existing = client.get("/workspaces").json()
    if existing:
        ws_id = existing[0]["id"]
    else:
        ws = client.post("/workspaces", json={"name": "Econ Profiles Plant", "slug": "econ-profiles-plant"}).json()
        ws_id = ws["id"]
    vers = client.get(f"/workspaces/{ws_id}/design-versions").json()
    v1_id = vers["active_version_id"]
    comp = client.post(
        f"/workspaces/{ws_id}/design-versions/{v1_id}/components",
        json={"name": "Reactor Manifold", "parent_id": None, "expected_active_version_id": v1_id},
    )
    assert comp.status_code == 201, comp.text
    print(json.dumps({"workspace_id": ws_id, "version_id": v1_id, "component_id": comp.json()["id"]}))
`;

const seedRes = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
assert(seedRes.status === 0, `seed failed: ${seedRes.stderr}\n${seedRes.stdout}`);
const seeded = JSON.parse(seedRes.stdout.trim().split("\n").pop());

const logFd = openSync(join(evidence, "backend.log"), "w");
const server = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", logFd, logFd] },
);

const summary = {
  spec: "484",
  head,
  browser: null,
  started_at: new Date().toISOString(),
  workspace_id: seeded.workspace_id,
  console_errors: [],
  page_errors: [],
  http_errors: [],
  http_5xx: [],
  screenshots: [],
  steps: [],
};

let browser;
let failure;
try {
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "backend exited early");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {
      /* starting */
    }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }

  browser = await chromium.launch({
    headless: true,
    args: ["--disable-gpu", "--use-gl=angle", "--use-angle=swiftshader"],
  });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);

  page.on("console", (msg) => {
    if (msg.type() === "error") summary.console_errors.push(msg.text());
  });
  page.on("pageerror", (err) => summary.page_errors.push(String(err)));
  page.on("response", (res) => {
    if (res.status() >= 500) summary.http_5xx.push(`${res.status()} ${res.url()}`);
    if (res.status() >= 400) summary.http_errors.push(`${res.status()} ${res.url()}`);
  });

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };

  // 1. Open `/`, navigate to CAD stage (where Model tree + Versions fold live), create V0 ("prototype") and switch to it
  await page.goto(base, { waitUntil: "networkidle" });
  await page.getByRole("navigation", { name: "Design stages" }).getByRole("button", { name: "CAD", exact: true }).click();
  const versionsSummary = page.locator("details.design-project__fold > summary", { hasText: "Versions" });
  await versionsSummary.waitFor({ state: "visible" });
  await versionsSummary.click();

  await page.locator("#design-new-version").fill("V0 Proto");
  await page.locator("#design-new-version-role").selectOption("prototype");
  await page.getByRole("button", { name: "Fork version" }).click();
  await page.waitForFunction(() =>
    Array.from(document.querySelectorAll("#design-version option")).some((opt) =>
      opt.textContent?.includes("V0 Proto · prototype")
    )
  );

  const v0Value = await page.evaluate(() => {
    const opt = Array.from(document.querySelectorAll("#design-version option")).find((o) =>
      o.textContent?.includes("V0 Proto · prototype")
    );
    return opt?.getAttribute("value") ?? "";
  });
  assert(v0Value, "V0 Proto · prototype option should exist in version picker");
  await page.locator("#design-version").selectOption(v0Value);
  summary.steps.push("created V0 Proto (prototype) and activated it via version selector");

  // 2. Open Costi on V0, enter CAPEX + manual volume raw-material floor + 4 drivers, save, verify €/kg & sensitivity
  await page.getByRole("button", { name: "Costi", exact: true }).click();
  const costiPanel = page.getByRole("region", { name: "Costi" });
  await costiPanel.waitFor({ state: "visible" });
  assert((await costiPanel.locator("#econ-profile-role").inputValue()) === "prototype", "V0 role should be prototype");

  await costiPanel.getByRole("button", { name: "+ Aggiungi CAPEX" }).click();
  await costiPanel.getByLabel("CAPEX nome 1").fill("Proto Manifold");
  await costiPanel.getByLabel("CAPEX costo unitario 1").fill("5000");
  await costiPanel.getByLabel("CAPEX approvvigionamento 1").selectOption("3d_printed");
  await costiPanel.getByLabel("CAPEX densità 1").fill("1200");
  await costiPanel.getByLabel("CAPEX prezzo materia prima 1").fill("4");
  await costiPanel.getByLabel("CAPEX volume manuale 1").fill("2000000");

  await costiPanel.getByLabel("Vita utile (anni)", { exact: true }).fill("5");
  await costiPanel.getByLabel("Vita utile (anni) provenienza", { exact: true }).selectOption("assumed");
  await costiPanel.getByLabel("Ore manutenzione/mese", { exact: true }).fill("10");
  await costiPanel.getByLabel("Ore manutenzione/mese provenienza", { exact: true }).selectOption("measured");
  await costiPanel.getByLabel("Produttività areale g/(m²·giorno)", { exact: true }).fill("20");
  await costiPanel.getByLabel("Produttività areale g/(m²·giorno) provenienza", { exact: true }).selectOption("literature");
  await costiPanel.getByLabel("Energia specifica kWh/kg", { exact: true }).fill("2");
  await costiPanel.getByLabel("Energia specifica kWh/kg provenienza", { exact: true }).selectOption("assumed");

  await costiPanel.getByLabel("Tariffa manutenzione €/h").fill("50");
  await costiPanel.getByLabel("Area coltura m²").fill("100");
  await costiPanel.getByLabel("Giorni operativi/anno").fill("300");
  await costiPanel.getByLabel("Prezzo elettricità €/kWh").fill("0.25");

  await costiPanel.getByRole("button", { name: "Salva", exact: true }).click();
  await costiPanel.getByText("Ultimo salvataggio:").waitFor();
  await costiPanel.getByText("Volume 2000000 mm³ (manual_override)").waitFor();
  await costiPanel.getByText("Raw-material floor: 9.60 EUR").waitFor();
  await costiPanel.getByText("€/kg dry weight: 12.67 EUR").waitFor();
  await costiPanel.getByText("Sensibilità (ordine tornado)").waitFor();
  await shot("v0-prototype-costi");
  summary.steps.push("entered V0 prototype CAPEX, raw-material floor, and 4 drivers; verified €/kg and sensitivity");

  // 3. Return to CAD stage (Versions fold), fork V1 Target (unlabeled initially), switch to it, open Costi, label V1 target
  await page.getByRole("navigation", { name: "Design stages" }).getByRole("button", { name: "CAD", exact: true }).click();
  await versionsSummary.waitFor({ state: "visible" });
  await versionsSummary.click();
  await page.locator("#design-new-version").fill("V1 Target");
  await page.locator("#design-new-version-role").selectOption("");
  await page.getByRole("button", { name: "Fork version" }).click();
  await page.waitForFunction(() =>
    Array.from(document.querySelectorAll("#design-version option")).some((opt) =>
      opt.textContent?.includes("V1 Target")
    )
  );
  const v1Value = await page.evaluate(() => {
    const opt = Array.from(document.querySelectorAll("#design-version option")).find((o) =>
      o.textContent?.includes("V1 Target")
    );
    return opt?.getAttribute("value") ?? "";
  });
  assert(v1Value, "V1 Target option should exist in version picker");
  await page.locator("#design-version").selectOption(v1Value);

  await page.getByRole("button", { name: "Costi", exact: true }).click();
  await costiPanel.waitFor({ state: "visible" });
  assert((await costiPanel.getByLabel("CAPEX nome 1").inputValue()) === "Proto Manifold", "fork should copy CAPEX model");

  await costiPanel.locator("#econ-profile-role").selectOption("target");
  await page.waitForFunction(() =>
    Array.from(document.querySelectorAll("#design-version option")).some((opt) =>
      opt.textContent?.includes("V1 Target · target")
    )
  );

  // 4. Enter V1 volume quotes (1/1k/10k), select 1k tier, update drivers, save
  await costiPanel.getByLabel("CAPEX nome 1").fill("Molded Manifold");
  await costiPanel.getByLabel("CAPEX approvvigionamento 1").selectOption("custom_fabricated");
  await costiPanel.getByLabel("CAPEX quotazione 1 costo 1").fill("4000");
  await costiPanel.getByLabel("CAPEX quotazione 1 fonte 1").fill("ProtoShop");
  await costiPanel.getByLabel("CAPEX quotazione 1 data 1").fill("2026-12-01");
  await costiPanel.getByLabel("CAPEX quotazione 1k costo 1").fill("1200");
  await costiPanel.getByLabel("CAPEX quotazione 1k fonte 1").fill("MoldCo");
  await costiPanel.getByLabel("CAPEX quotazione 1k data 1").fill("2026-12-10");
  await costiPanel.getByLabel("CAPEX quotazione 10k costo 1").fill("800");
  await costiPanel.getByLabel("CAPEX quotazione 10k fonte 1").fill("MoldCo");
  await costiPanel.getByLabel("CAPEX quotazione 10k data 1").fill("2026-12-10");
  await costiPanel.getByLabel("CAPEX livello volume 1").selectOption("1k");

  await costiPanel.getByLabel("Vita utile (anni)", { exact: true }).fill("10");
  await costiPanel.getByLabel("Vita utile (anni) provenienza", { exact: true }).selectOption("literature");
  await costiPanel.getByLabel("Produttività areale g/(m²·giorno)", { exact: true }).fill("25");
  await costiPanel.getByLabel("Produttività areale g/(m²·giorno) provenienza", { exact: true }).selectOption("measured");

  await costiPanel.getByRole("button", { name: "Salva", exact: true }).click();
  await costiPanel.getByText("1,200 EUR").first().waitFor();
  await shot("v1-target-costi");
  summary.steps.push("labeled V1 Target, entered 1/1k/10k quotes, selected 1k tier, updated drivers and saved");

  // 5. Run V0 vs V1 version comparison via visible Confronta control
  const cmpSection = costiPanel.getByRole("region", { name: "Confronta versioni (V0 / V1)" });
  await cmpSection.getByRole("button", { name: "Confronta", exact: true }).click();
  await cmpSection.getByText("Costo annualizzato").waitFor();
  await cmpSection.getByText("Delta %").waitFor();
  await cmpSection.getByText("-76.0%").first().waitFor();
  await shot("v0-vs-v1-comparison");
  summary.steps.push("ran V0 vs V1 comparison via Confronta and verified CAPEX/annualized/€/kg deltas");

  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join("; ")}`);
  assert(summary.http_5xx.length === 0, `http 5xx: ${summary.http_5xx.join("; ")}`);
  assert(summary.http_errors.length === 0, `http errors: ${summary.http_errors.join("; ")}`);
  assert(summary.console_errors.length === 0, `console errors: ${summary.console_errors.join("; ")}`);
} catch (err) {
  failure = err;
} finally {
  summary.finished_at = new Date().toISOString();
  summary.status = failure ? "failed" : "passed";
  if (failure) summary.error = String(failure?.stack ?? failure);
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2));
  if (browser) await browser.close().catch(() => {});
  if (server.exitCode === null) {
    server.kill("SIGTERM");
    await delay(1000);
    if (server.exitCode === null) server.kill("SIGKILL");
  }
  closeSync(logFd);
  await rm(dataRoot, { recursive: true, force: true }).catch(() => {});
}

if (failure) {
  console.error(failure);
  process.exit(1);
}
console.log(JSON.stringify({ status: summary.status, steps: summary.steps.length, screenshots: summary.screenshots.length }));
