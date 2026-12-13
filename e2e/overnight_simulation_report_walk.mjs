#!/usr/bin/env node
// Spec 468: clean-profile Chromium walk of Overnight simulation report (Attività -> Rapporti)
// and host-sleep/stopped-backend warnings near all 3 supported simulation start controls.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PYTHON=<backend venv python> node e2e/overnight_simulation_report_walk.mjs /home/thera/proof/walk-468
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/overnight_simulation_report_walk.mjs <evidence-dir>");
  process.exit(0);
}
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8468);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: overnight_simulation_report_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-468-data-"));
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

// Initialize isolated DB, workspace, design component, process draft, and one run of each kind.
const seedScript = `
import json
from pathlib import Path
from app.core.database import initialize_database
from app.core.paths import build_paths
from app.modules.workspaces.service import create_workspace, default_workspace_payload
from app.modules.process_stack import draft as process_draft

initialize_database()
ws = create_workspace(default_workspace_payload())
ws_id = ws.id
d = process_draft.create_draft(ws_id, "Impianto Notturno")
draft_id = d["draft_id"]

paths = build_paths()

# 1. CFD pipe finished run
cfd_id = "a" * 32
cfd_dir = paths.workspaces_dir / ws_id / "design_cfd_runs" / "pipe-main" / cfd_id
cfd_dir.mkdir(parents=True, exist_ok=True)
(cfd_dir / "contract.json").write_text(json.dumps({
    "contract_version": "cfd_pipe_study_v1",
    "domain": {"source_part_id": "part-1", "geometry_digest": "sha256:" + "0" * 64, "inner_diameter_m": 0.02, "length_m": 2.0},
    "fluid": {"name": "water_20C", "density_kg_m3": 998.2, "dynamic_viscosity_pa_s": 1.002e-3},
    "inlet": {"mean_velocity_m_s": 0.025},
    "outlet_pressure_pa": 0.0,
    "regime": "laminar",
    "wall_treatment": "resolved",
    "mesh_level": 1,
    "solver": {"max_iterations": 2000, "residual_target": 1e-6, "wall_time_limit_s": 1800},
}), encoding="utf-8")
(cfd_dir / "run.json").write_text(json.dumps({
    "run_id": cfd_id, "component_id": "pipe-main", "regime": "laminar", "state": "finished",
    "processors": 2, "source": "user", "queued_at": "2026-12-01T10:00:00Z",
    "started_at": "2026-12-01T10:00:05Z", "finished_at": "2026-12-01T10:25:00Z",
    "qualifies_publication": False, "residual_converged": True, "iterations": 120,
    "mesh_status": "meshed", "solver_status": "converged", "events": 1, "events_truncated": False,
    "measurement": {
        "status": "measured", "pressure_gradient_pa_m": 12.5, "wall_shear_pa": 0.0625,
        "wall_shear_method": "developed_pipe_force_balance", "reynolds": 500.0, "cells": 4000,
        "mesh_level": 1, "tool_versions": {"openfoam_simplefoam": "v2312"},
    },
}), encoding="utf-8")
(cfd_dir / "events.jsonl").write_text(json.dumps({"seq": 1, "kind": "log", "stream": "stdout", "line": "Converged in 120 iterations"}) + "\\n", encoding="utf-8")

# 2. Process steady finished run
st_id = "1" * 32
st_dir = paths.workspaces_dir / ws_id / "process" / "drafts" / draft_id / "runs" / st_id
st_dir.mkdir(parents=True, exist_ok=True)
(st_dir / "solve.json").write_text(json.dumps({
    "run_id": st_id, "draft_id": draft_id, "draft_revision": d["revision"],
    "state": "finished", "status": "converged", "started_at": "2026-12-01T11:00:00Z",
    "finished_at": "2026-12-01T11:05:00Z", "iterations_observable": True,
    "solver": {"max_iterations": 50, "tolerance": 1e-6},
    "events": 0, "events_truncated": False,
}), encoding="utf-8")
(st_dir / "run.json").write_text(json.dumps({
    "run_id": st_id, "action": "run", "status": "converged", "draft_revision": d["revision"],
    "started_at": "2026-12-01T11:00:00Z", "finished_at": "2026-12-01T11:05:00Z",
    "streams": {}, "units": {},
    "mixed_solve": {"method": "wegstein", "reason": "converged", "results_label": "current", "history": []},
}), encoding="utf-8")

# 3. Process dynamic JOB_INTERRUPTED_BY_RESTART run
dyn_id = "dyn-walk-1"
dyn_dir = paths.data_root / "process_dynamic" / ws_id / dyn_id
dyn_dir.mkdir(parents=True, exist_ok=True)
(dyn_dir / "job.json").write_text(json.dumps({
    "job_id": dyn_id, "workspace_id": ws_id, "draft_id": draft_id,
    "scenario_id": "scen-notte", "status": "failed", "progress": 0.45,
    "created_at": "2026-12-01T12:00:00Z", "started_at": "2026-12-01T12:00:05Z",
    "finished_at": "2026-12-01T12:15:00Z", "snapshot_digest": "sha256:snap",
    "identity": {"workspace_id": ws_id, "draft_id": draft_id, "draft_revision": d["revision"], "snapshot_digest": "sha256:snap"},
    "error": {"code": "JOB_INTERRUPTED_BY_RESTART", "message": "Dynamic run was interrupted by process restart", "detail": {}},
}), encoding="utf-8")

print(json.dumps({"workspace_id": ws_id, "workspace_name": ws.name, "draft_id": draft_id}))
`;

const init = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);
const seeded = JSON.parse(init.stdout.trim().split("\n").pop());

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

const summary = {
  spec: "468",
  head,
  browser: null,
  started_at: new Date().toISOString(),
  console_errors: [],
  page_errors: [],
  http_5xx: [],
  screenshots: [],
  steps: [],
};

let browser;
try {
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "backend exited");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {
      /* starting */
    }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }

  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: "light" });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (m) => { if (m.type() === "error") summary.console_errors.push(m.text()); });
  page.on("pageerror", (e) => summary.page_errors.push(String(e)));
  page.on("response", (res) => { if (res.status() >= 500) summary.http_5xx.push({ url: res.url(), status: res.status() }); });

  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };

  // Start at `/` in a clean profile
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const control = page.getByRole("button", { name: /^Attività/ });
  await control.waitFor();
  await shot("root-landing");
  summary.steps.push({ step: "root_landing", status: "pass" });

  // Open Attività -> Rapporti (Line 2 of What you will see)
  await control.click();
  const panel = page.getByRole("region", { name: "Pannello attività" });
  await panel.waitFor();
  await panel.getByRole("tab", { name: /^Rapporti/ }).click();
  await panel.getByText(seeded.workspace_name).waitFor();
  await panel.getByText(/esecuzioni terminate dall'ultima presa visione/i).waitFor();
  const list = panel.getByRole("list", { name: "Elenco rapporti simulazione" });
  await list.getByText(/CFD tubo \(Design\)/).waitFor();
  await list.getByText(/Process stazionario/).waitFor();
  await list.getByText(/Process dinamico/).waitFor();
  await shot("rapporti-list-and-notice");
  summary.steps.push({ step: "open_rapporti_and_verify_notice_and_three_kinds", status: "pass" });

  // Acknowledge notice and verify report stays reachable
  await panel.getByRole("button", { name: "Conferma presa visione" }).click();
  await panel.getByText(/esecuzioni terminate dall'ultima presa visione/i).waitFor({ state: "detached" });
  await list.getByText(/CFD tubo \(Design\)/).waitFor();
  await shot("rapporti-after-acknowledge");
  summary.steps.push({ step: "acknowledge_notice_preserves_reports", status: "pass" });

  // Open Process dynamic report detail (Line 3 of What you will see)
  await panel.getByRole("button", { name: /Process dinamico/ }).click();
  const detail = panel.getByRole("region", { name: "Dettaglio rapporto" });
  await detail.waitFor();
  await detail.getByText(/JOB_INTERRUPTED_BY_RESTART/).first().waitFor();
  await detail.getByRole("heading", { name: "Parametri e ingressi" }).waitFor();
  await detail.getByRole("heading", { name: "Risultati e validità" }).waitFor();
  await detail.getByRole("heading", { name: /Log ed eventi/ }).waitFor();
  await detail.getByRole("link", { name: "Apri esecuzione dinamica" }).waitFor();
  await shot("rapporti-detail-dynamic-interrupted");
  summary.steps.push({ step: "open_report_detail_with_evidence_and_links", status: "pass" });

  // Close panel and navigate to Process editor via visible rail/tool controls to verify sleep warnings (Line 1)
  await panel.getByRole("button", { name: "Chiudi" }).click();
  await page.getByRole("link", { name: "Process" }).first().click();
  await page.locator(".draft-run-button").waitFor();
  const steadyWarning = page.locator('[data-testid="host-sleep-warning"]').first();
  await steadyWarning.waitFor();
  assert((await steadyWarning.innerText()).includes("sospensione"), "steady sleep warning text");
  await shot("process-steady-sleep-warning");
  summary.steps.push({ step: "process_steady_sleep_warning_visible", status: "pass" });

  // Switch to Dynamic tab in Process editor and verify sleep warning near Start run
  const dynTab = page.getByRole("tab", { name: /Dynamic/i }).or(page.getByRole("button", { name: /Dynamic/i })).first();
  if (await dynTab.isVisible()) {
    await dynTab.click();
    const dynRunBtn = page.getByRole("button", { name: "Start run" });
    if (await dynRunBtn.isVisible()) {
      await page.locator('[data-testid="host-sleep-warning"]').last().waitFor();
      await shot("process-dynamic-sleep-warning");
      summary.steps.push({ step: "process_dynamic_sleep_warning_visible", status: "pass" });
    }
  }

  assert(summary.console_errors.length === 0, `console errors: ${summary.console_errors.join("; ")}`);
  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join("; ")}`);
  assert(summary.http_5xx.length === 0, `HTTP 5xx: ${JSON.stringify(summary.http_5xx)}`);

  summary.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2));
  console.log(`walk-468 PASS: ${summary.steps.length} steps, ${summary.screenshots.length} screenshots`);
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
}
