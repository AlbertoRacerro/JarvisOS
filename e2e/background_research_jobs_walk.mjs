#!/usr/bin/env node
// Spec 467: clean-profile Chromium walk of Background research jobs from / through visible controls:
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PYTHON=<backend venv python> node e2e/background_research_jobs_walk.mjs <evidence-dir>
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/background_research_jobs_walk.mjs <evidence-dir>");
  process.exit(0);
}
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8467);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: background_research_jobs_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-467-data-"));
const controlDir = join(dataRoot, "control");
const continuityDir = join(controlDir, "continuity");
await mkdir(continuityDir, { recursive: true });
await mkdir(join(dataRoot, "relay-repo", ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });

const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: continuityDir,
  JARVIS_RELAY_REPO: join(dataRoot, "relay-repo"),
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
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

// Seed isolated DB + workspace + one completed job (for completion notice & brief) and one failed job
const seedScript = `
import json
from app.core.database import initialize_database
from app.modules.workspaces.service import create_workspace, default_workspace_payload
from app.modules.memory import research_jobs

initialize_database()
ws = create_workspace(default_workspace_payload())
ws_id = ws.id
ws_dir = research_jobs._workspace_dir(ws_id)
ws_dir.mkdir(parents=True, exist_ok=True)

# 1. Completed job with 7 sections and a source excerpt requiring review
research_jobs._atomic_write_json(ws_dir / "res-demo-done.json", {
    "version": 1, "job_id": "res-demo-done", "workspace_id": ws_id, "thread_id": None,
    "question": "Degassaggio a membrana e fabbisogno energetico",
    "status": "completed", "include_public_search": False, "route_class": None,
    "created_at": "2026-12-01T09:00:00Z", "started_at": "2026-12-01T09:00:02Z",
    "ended_at": "2026-12-01T09:01:00Z", "notice_created_at": "2026-12-01T09:01:00Z",
    "notice_acknowledged_at": None, "ai_job_id": "ai-demo-1", "error": None,
    "evidence_records": [{
        "evidence_id": "ev-1", "source_id": "doi:10.1000/demo", "title": "Pilot Membrane Degassing",
        "url": "https://example.org/demo.pdf", "locator": "p. 1-4",
        "retrieved_scope": "full_text", "retrieval_method": "paper_pdf_read",
        "evidence_basis": "full_text", "company_name": None, "excerpt": "Measured 0.7 kWh/kg.",
        "truncated": False, "error": None
    }],
    "brief": {
        "advisory": True,
        "advisory_note": "Rapporto di ricerca esplorativo: non promosso automaticamente a conoscenza accettata.",
        "coverage_limits": [],
        "source_errors": {},
        "sections": [
            {"key": "state_of_the_art", "title": "Stato dell'arte", "status": "supported",
             "summary": "1 elemento collegato a fonti verificate.",
             "items": [{"statement": "Measured 0.7 kWh/kg.", "evidence_id": "ev-1",
                        "source_title": "Pilot Membrane Degassing", "source_ref": "https://example.org/demo.pdf",
                        "locator": "p. 1-4", "retrieved_scope": "full_text", "retrieval_method": "paper_pdf_read",
                        "evidence_basis": "full_text", "company_name": None, "truncated": False, "uncertainty": None}]},
            {"key": "energy", "title": "Energia", "status": "unavailable", "summary": "Nessuna evidenza verificata.", "items": []},
            {"key": "cost", "title": "Costi", "status": "unavailable", "summary": "Nessuna evidenza verificata.", "items": []},
            {"key": "maturity", "title": "Maturità tecnologica", "status": "unavailable", "summary": "Nessuna evidenza verificata.", "items": []},
            {"key": "who_has_tried_it", "title": "Chi lo ha provato", "status": "unavailable", "summary": "Nessuna evidenza verificata.", "items": []},
            {"key": "open_gap", "title": "Gap aperti", "status": "unavailable", "summary": "Nessuna evidenza verificata.", "items": []},
            {"key": "adjacent_fields", "title": "Settori adiacenti", "status": "unavailable", "summary": "Nessuna evidenza verificata.", "items": []}
        ]
    },
    "source_errors": {"workspace_literature": "index unavailable"},
    "coverage_limits": ["Letteratura del workspace non disponibile: index unavailable"]
})

# 2. Failed job (visible error)
research_jobs._atomic_write_json(ws_dir / "res-demo-fail.json", {
    "version": 1, "job_id": "res-demo-fail", "workspace_id": ws_id, "thread_id": None,
    "question": "Confronto costi moduli esterni",
    "status": "failed", "include_public_search": False, "route_class": "paid_cloud",
    "created_at": "2026-12-01T08:00:00Z", "started_at": "2026-12-01T08:00:02Z",
    "ended_at": "2026-12-01T08:00:05Z", "notice_created_at": "2026-12-01T08:00:05Z",
    "notice_acknowledged_at": "2026-12-01T08:05:00Z", "ai_job_id": None,
    "error": "paid_ai_disabled", "evidence_records": [], "brief": None,
    "source_errors": {}, "coverage_limits": []
})
print(json.dumps({"workspace_id": ws_id}))
`;

const seeded = spawnSync(python, ["-c", seedScript], { cwd: root, env, encoding: "utf8" });
if (seeded.status !== 0) {
  throw new Error(`seed failed:\n${seeded.stdout}\n${seeded.stderr}`);
}
JSON.parse(seeded.stdout.trim().split("\n").pop());

const serverLog = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", serverLog, serverLog],
});

let browser;
const consoleErrors = [];
const pageErrors = [];
const httpErrors = [];
const steps = [];

try {
  let ready = false;
  for (let i = 0; i < 60; i += 1) {
    try {
      const res = await fetch(`${base}/health`);
      if (res.ok) { ready = true; break; }
    } catch {}
    await delay(250);
  }
  assert(ready, "backend did not become ready on /health");

  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
  page.on("pageerror", (err) => pageErrors.push(String(err)));
  page.on("response", (res) => { if (res.status() >= 400) httpErrors.push(`${res.status()} ${res.url()}`); });

  // Step 1: Open / and open Jarvis sidecar via visible Bubu launcher + Expand control
  await page.goto(base, { waitUntil: "networkidle" });
  const openJarvis = page.getByRole("button", { name: /open jarvis/i }).first();
  if (await openJarvis.isVisible().catch(() => false)) {
    await openJarvis.click();
    const expandBtn = page.getByRole("dialog", { name: "Jarvis" }).getByRole("button", { name: "Expand" });
    if (await expandBtn.isVisible({ timeout: 3000 }).catch(() => false)) {
      await expandBtn.click();
    }
  }
  const notice = page.getByTestId("research-completion-notice");
  await notice.waitFor({ state: "visible", timeout: 15000 });
  await page.screenshot({ path: join(evidence, "01-completion-notice.png"), fullPage: true });
  steps.push("completion-notice-visible");

  // Step 2: Click notice -> opens completed brief with 7 sections and review status
  await notice.click();
  const detail = page.getByTestId("research-job-detail");
  await detail.waitFor({ state: "visible", timeout: 10000 });
  const detailText = await detail.textContent();
  assert(detailText.includes("Stato dell'arte"), "missing state_of_the_art section");
  assert(detailText.includes("Testo completo"), "missing full_text evidence basis badge");
  assert(detailText.includes("recuperato: testo completo"), "missing retrieved scope on candidate");
  assert(detailText.includes("metodo: paper_pdf_read"), "missing retrieval method on candidate");
  assert(detailText.includes("da verificare"), "candidate section was presented as supported");
  assert(detailText.includes("workspace_literature: index unavailable"), "missing workspace source failure");
  assert(detailText.includes("Limite di copertura: Letteratura del workspace non disponibile"), "missing coverage limit");
  await page.screenshot({ path: join(evidence, "02-research-brief.png"), fullPage: true });
  steps.push("brief-and-sources-visible");

  // Step 3: Acknowledge notice without deleting job, return to list
  await page.getByRole("button", { name: /Conferma presa visione/i }).click();
  await page.getByText(/Presa visione confermata/i).waitFor({ state: "visible", timeout: 10000 });
  await page.getByRole("button", { name: /Torna all'elenco/i }).click();
  await page.getByText("Confronto costi moduli esterni").waitFor({ state: "visible", timeout: 10000 });
  await page.screenshot({ path: join(evidence, "03-research-list.png"), fullPage: true });
  steps.push("ack-and-list-visible");

  // Step 4: Submit a real offline fake-provider job, then follow its completion notice.
  await page.getByLabel(/Includi ricerca pubblica/i).uncheck();
  await page.getByLabel(/Domanda di ricerca in secondo piano/i).fill("Riduzione sporcamento tubi trasparenti");
  await page.getByRole("button", { name: /Avvia ricerca in secondo piano/i }).click();
  await page.getByTestId("research-job-detail").waitFor({ state: "visible", timeout: 10000 });
  const liveNotice = page.getByTestId("research-completion-notice");
  await liveNotice.filter({ hasText: "Riduzione sporcamento tubi trasparenti" }).waitFor({ state: "visible", timeout: 60000 });
  await liveNotice.click();
  await page.getByTestId("research-job-detail").locator('[data-research-status="completed"]').waitFor({ state: "visible", timeout: 10000 });
  assert(await page.getByTestId("research-job-detail").locator(".jarvis-research__section").count() === 7,
    "live fake-provider job did not produce all seven sections");
  await page.screenshot({ path: join(evidence, "04-submitted-research.png"), fullPage: true });
  steps.push("fake-provider-research-completed-and-notice-opened");

  assert(consoleErrors.length === 0, `console errors: ${consoleErrors.join("; ")}`);
  assert(pageErrors.length === 0, `page errors: ${pageErrors.join("; ")}`);
  assert(httpErrors.length === 0, `http errors: ${httpErrors.join("; ")}`);

  await writeFile(join(evidence, "evidence.json"), JSON.stringify({
    spec: 467, head, steps, consoleErrors, pageErrors, httpErrors, status: "PASS",
  }, null, 2));
  console.log(`walk-467 PASS: ${steps.length} steps, 4 screenshots`);
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
}
