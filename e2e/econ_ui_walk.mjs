#!/usr/bin/env node
// Spec 483 (ECON-UI-1): clean-profile Chromium walk for Design -> Costi and assistant single-step undo.
// Usage:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   node e2e/econ_ui_walk.mjs <evidence-dir> [<data-root-copy>]
import { createHash } from "node:crypto";
import { openSync, closeSync } from "node:fs";
import { cp, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/econ_ui_walk.mjs <evidence-dir> [<data-root-copy>]");
  process.exit(0);
}
if (!process.argv[2]) throw new Error("usage: econ_ui_walk.mjs <evidence-dir> [<data-root-copy>]");

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8483);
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

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-483-data-"));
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
        ws = client.post("/workspaces", json={"name": "TEA Walk Plant", "slug": "tea-walk-plant"}).json()
        ws_id = ws["id"]
    vers = client.get(f"/workspaces/{ws_id}/design-versions").json()
    v1_id = vers["active_version_id"]
    comp = client.post(
        f"/workspaces/{ws_id}/design-versions/{v1_id}/components",
        json={"name": "Pump Unit P-101", "parent_id": None, "expected_active_version_id": v1_id},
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
  spec: "483",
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

  // 1. Clean profile at `/` -> visible controls to Design -> Costi
  await page.goto(base, { waitUntil: "networkidle" });
  const costiBtn = page.getByRole("button", { name: "Costi", exact: true });
  await costiBtn.waitFor({ state: "visible" });
  await costiBtn.click();

  const costiPanel = page.getByRole("region", { name: "Costi" });
  await costiPanel.waitFor({ state: "visible" });
  await costiPanel.getByText("Cosa pesa di più").waitFor();
  await costiPanel.getByText("nessuna voce inserita").waitFor();
  await shot("costi-initial");
  summary.steps.push("opened Design -> Costi from / via visible stage button");

  // 2. Add CAPEX item without unit cost -> simulate preview -> verify incomplete warning
  await costiPanel.getByRole("button", { name: /^Voci di investimento/ }).click();
  await costiPanel.getByRole("button", { name: "+ Aggiungi CAPEX" }).click();
  await costiPanel.getByLabel("CAPEX nome 1").fill("Feed Pump P-101");
  await costiPanel.getByLabel("CAPEX componente 1").selectOption(seeded.component_id);
  await costiPanel.getByRole("button", { name: "Simula senza salvare" }).click();
  await costiPanel.getByText("Anteprima non salvata").waitFor();
  await costiPanel.getByText("Feed Pump P-101: costo unitario").waitFor();
  await shot("costi-uncosted-preview");
  summary.steps.push("verified uncosted CAPEX warning in Simula senza salvare preview");

  // 3. Add unit cost + OPEX item -> simulate -> save -> verify totals & hotspots
  await costiPanel.getByLabel("CAPEX costo unitario 1").fill("10000");
  await costiPanel.getByLabel("CAPEX fattore installazione 1").fill("1.5");
  await costiPanel.getByRole("button", { name: /^Voci di esercizio/ }).click();
  await costiPanel.getByRole("button", { name: "+ Aggiungi OPEX" }).click();
  await costiPanel.getByLabel("OPEX nome 1").fill("Electricity");
  await costiPanel.getByLabel("OPEX tariffa unitaria 1").fill("0.2");
  await costiPanel.getByLabel("OPEX consumo annuo 1").fill("10000");
  await costiPanel.getByLabel("OPEX unità 1").fill("kWh");

  await costiPanel.getByRole("button", { name: "Simula senza salvare" }).click();
  await costiPanel.getByText("Anteprima non salvata").waitFor();
  await costiPanel.getByText("nessuno", { exact: true }).waitFor();

  await costiPanel.getByRole("button", { name: "Salva", exact: true }).click();
  await costiPanel.getByText("Salvato ").waitFor();
  assert(
    (await costiPanel.getByText("Anteprima non salvata").count()) === 0,
    "preview banner should clear after Salva",
  );
  await costiPanel.getByRole("button", { name: /Feed Pump P-101/ }).first().waitFor();
  await costiPanel.getByText("15.000 EUR").first().waitFor();
  await shot("costi-saved-complete");
  summary.steps.push("saved complete CAPEX + OPEX model and verified totals & hotspots");

  // 4. Offline deterministic assistant write via backend jarvis_economics_act handler against the same data root
  const assistantScript = `
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef

ws_id = ${JSON.stringify(seeded.workspace_id)}
worker = SimpleNamespace(live_grants={})
brief = SurfaceBrief(
    surface="none", route_id="none", workspace_id=ws_id,
    summary="none", text="none", digest="sha256:" + "0" * 64,
)
_install_surface_grants(worker, ws_id, "walk-thread-483", SurfaceRef(route_id="none"), brief)
act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.economics_act")
now = datetime.now(UTC)
call = StructuredToolCall(
    call_id="walk-econ-act-1",
    grant_id=act_grant.grant_id,
    capability_id="jarvis.economics_act",
    correlation_id="walk-corr-483",
    session_ref=AgentSessionRef(
        jarvis_thread_id="walk-thread-483",
        hermes_session_id="walk-hermes-483",
        profile_id="isaac",
        workspace_id=ws_id,
        generation=1,
        upstream_revision="walk",
    ),
    arguments={
        "op": "upsert_capex_item",
        "item": {
            "id": "hx-101",
            "name": "Plate Heat Exchanger HX-101",
            "category": "equipment",
            "quantity": 1,
            "unit_cost": 20000.0,
            "installation_factor": 1.2,
        },
    },
    requested_at=now,
    deadline_at=now + timedelta(minutes=10),
)
res = dispatch_tool(call, live_grants=worker.live_grants)
assert res.status == "succeeded", res
assert res.result["written_by"] == "assistant"
assert res.result["undo_token"]
print(json.dumps({"undo_token": res.result["undo_token"]}))
`;
  const assistRes = spawnSync(python, ["-c", assistantScript], { cwd: backend, env, encoding: "utf8" });
  assert(assistRes.status === 0, `assistant write failed: ${assistRes.stderr}\n${assistRes.stdout}`);
  summary.steps.push("triggered offline deterministic jarvis_economics_act write against same data root");

  // 5. Reload Design -> Costi and verify "scritto dall'assistente" persists from model.json
  await page.reload({ waitUntil: "networkidle" });
  await page.getByRole("region", { name: "Costi" }).getByText("scritto dall'assistente").waitFor();
  await page.getByRole("region", { name: "Costi" }).getByRole("button", { name: /^Voci di investimento/ }).click();
  assert(
    (await page.getByLabel("CAPEX nome 2").inputValue()) === "Plate Heat Exchanger HX-101",
    "assistant CAPEX item should be visible after reload",
  );
  await shot("costi-assistant-badge");
  summary.steps.push("reloaded Costi and verified 'scritto dall'assistente' badge persisted");

  // 6. Click one-click Annulla undo and verify exact restoration
  await page.getByRole("region", { name: "Costi" }).getByRole("button", { name: "Annulla", exact: true }).click();
  await page.waitForFunction(() => !document.body.innerText.includes("scritto dall'assistente"));
  assert(
    (await page.getByLabel("CAPEX nome 2").count()) === 0,
    "assistant CAPEX item should be removed after Annulla",
  );
  assert(
    (await page.getByLabel("CAPEX nome 1").inputValue()) === "Feed Pump P-101",
    "original user CAPEX item should remain after Annulla",
  );
  await shot("costi-after-undo");
  summary.steps.push("clicked Annulla and verified exact restoration of prior saved model");

  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join("; ")}`);
  assert(summary.http_5xx.length === 0, `http 5xx: ${summary.http_5xx.join("; ")}`);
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
