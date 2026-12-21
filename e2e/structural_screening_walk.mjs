#!/usr/bin/env node
// Spec 501: clean-profile Chromium walk. From /, navigate to Design -> Motion/Mechanics via visible controls,
// run closed-form structural screening (with library material and wave enabled, fatigue omitted -> not_evaluated),
// verify validity gates, equation provenance, conservative wave bound label, and persisted FEM 10x cross-check.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PYTHON=<backend venv python> node e2e/structural_screening_walk.mjs <evidence-dir>
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/structural_screening_walk.mjs <evidence-dir>");
  process.exit(0);
}
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ? resolve(process.env.JARVISOS_PROOF_PYTHON) : join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8501);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: structural_screening_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-501-data-"));
const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
};

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const seedScript = `
import json
from pathlib import Path
from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.modules.workspaces.service import create_workspace, default_workspace_payload

initialize_database()
ws = create_workspace(default_workspace_payload())
now = "2026-12-21T00:00:00+00:00"
run_id = "run-walk-501"
cand_id = "cand-walk-501"
att_id = "att-walk-501"
spec_art = "spec-walk-501"
fem_art = "fem-walk-501"
ev_id = "ev-walk-501"

spec_doc = {
    "spec_version": "bluecad_geometry_spec_v0_1",
    "spec_id": "sha256:" + "0" * 64,
    "parts": [{"part_id": "pipe1", "kind": "tube_run", "params": {"outer_d": 200.0, "wall_t": 10.0, "length": 4000.0}}],
    "connections": [],
}
spec_path = build_paths().artifacts_dir / ws.id / "bluecad" / spec_art / "spec.json"
spec_path.parent.mkdir(parents=True, exist_ok=True)
spec_path.write_text(json.dumps(spec_doc), encoding="utf-8")

fem_payload = {
    "result_summary": {
        "schema_version": "bluecad_result_summary_v0_1",
        "verdict": "pass",
        "errors": [],
        "solver": {"tool_id": "calculix", "version": "2.21", "returncode": 0},
        "analysis_type": "static",
        "sampled_locations": [
            {"location": "inner_top", "stress_measure": "von_mises", "value_mpa": 6.0}
        ],
    },
    "report": None,
}
fem_path = build_paths().artifacts_dir / ws.id / "bluecad" / fem_art / "fem_result.json"
fem_path.parent.mkdir(parents=True, exist_ok=True)
fem_path.write_text(json.dumps(fem_payload), encoding="utf-8")

analysis_spec = {
    "schema_version": "bluecad_analysis_spec_v0_1",
    "analysis_id": "an-walk-501",
    "analysis_type": "static",
    "material": {"name": "AISI_316L", "E": 193000.0, "nu": 0.29, "rho": 8.0e-9, "yield_strength": 205.0},
    "bcs": [{"port_label": "pipe1.port_a", "kind": "fixed"}, {"port_label": "pipe1.port_b", "kind": "fixed"}],
    "loads": [{"port_label": "pipe1.bore", "type": "pressure", "pressure": 0.5}],
    "mesh": {"target_size": 5.0},
    "pass_criteria": [{"metric": "max_von_mises", "op": "<=", "value": 200.0}],
    "screening_case": {
        "internal_pressure_pa": 500000.0,
        "external_pressure_pa": 100000.0,
        "pressure_end_condition": "closed_end",
        "wave_included": False,
        "support_condition": "fixed_fixed",
    },
}

with open_sqlite_connection() as conn:
    conn.execute(
        "INSERT INTO artifacts (id, workspace_id, filename, stored_path, artifact_type, mime_type, sha256, status, created_at) "
        "VALUES (?, ?, 'spec.json', ?, 'bluecad_spec', 'application/json', ?, 'registered', ?)",
        (spec_art, ws.id, str(spec_path), "a" * 64, now),
    )
    conn.execute(
        "INSERT INTO artifacts (id, workspace_id, filename, stored_path, artifact_type, mime_type, sha256, status, created_at) "
        "VALUES (?, ?, 'fem_result.json', ?, 'bluecad_sim_report', 'application/json', ?, 'registered', ?)",
        (fem_art, ws.id, str(fem_path), "b" * 64, now),
    )
    conn.execute(
        "INSERT INTO bluecad_candidates (id, workspace_id, brief_text, brief_digest, status, spec_artifact_id, origin, loop_config_json, created_at, updated_at) "
        "VALUES (?, ?, 'pipe', ?, 'valid', ?, 'template', '{}', ?, ?)",
        (cand_id, ws.id, "sha256:" + "c" * 64, spec_art, now, now),
    )
    conn.execute(
        "INSERT INTO bluecad_attempts (id, candidate_id, attempt_no, route_class, proposal_outcome, build_outcome, validation_verdict, spec_artifact_id, started_at, finished_at) "
        "VALUES (?, ?, 1, 'auto', 'ok', 'pass', 'pass', ?, ?, ?)",
        (att_id, cand_id, spec_art, now, now),
    )
    conn.execute(
        "INSERT INTO simulation_runs (id, workspace_id, model_version_id, run_label, status, input_payload, parameter_payload, output_payload, started_at, completed_at, created_at, notes) "
        "VALUES (?, ?, NULL, 'Pipe-FEM-Walk', 'completed', ?, ?, '{}', ?, ?, ?, 'walk')",
        (run_id, ws.id, json.dumps({"candidate_id": cand_id, "attempt_id": att_id}), json.dumps(analysis_spec), now, now, now),
    )
    conn.execute(
        "INSERT INTO evidence_records (id, workspace_id, kind, verdict, metrics_json, source_run_id, candidate_id, attempt_id, report_artifact_id, created_at) "
        "VALUES (?, ?, 'fem_static_v0', 'pass', '{}', ?, ?, ?, ?, ?)",
        (ev_id, ws.id, run_id, cand_id, att_id, fem_art, now),
    )
    conn.commit()
print(ws.id)
`;
const seeded = spawnSync(python, ["-c", seedScript], { cwd: root, env, encoding: "utf8" });
if (seeded.status !== 0) {
  throw new Error(`Seed failed: ${seeded.stderr || seeded.stdout}`);
}
const workspaceId = seeded.stdout.trim().split("\n").pop();

const logFd = openSync(join(evidence, "backend.log"), "w");
const server = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", logFd, logFd] },
);

const pageErrors = [];
const http5xx = [];
let browser;

try {
  let ready = false;
  for (let i = 0; i < 120; i += 1) {
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) { ready = true; break; }
    } catch { /* wait */ }
    await delay(250);
  }
  assert(ready, "Backend did not become ready in time");

  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (err) => pageErrors.push(String(err)));
  page.on("response", (res) => { if (res.status() >= 500) http5xx.push(`${res.status()} ${res.url()}`); });

  await page.goto(base, { waitUntil: "networkidle" });
  await page.getByRole("link", { name: "Design" }).click();
  await page.getByRole("button", { name: "Motion/Mechanics" }).click();

  const mechanicsPanel = page.getByRole("region", { name: "Motion and Mechanics" });
  await mechanicsPanel.waitFor({ state: "visible" });

  const screeningSection = mechanicsPanel.getByRole("region", { name: "Structural screening (pre-FEM)" });
  await screeningSection.waitFor({ state: "visible" });

  // Run 1: default library material, no wave, no fatigue -> not_evaluated overall
  await screeningSection.getByLabel("Support condition").selectOption("fixed_fixed");
  await screeningSection.getByLabel("Persisted FEM run_id").selectOption("run-walk-501");
  await screeningSection.getByLabel("Sample location selector (optional)").fill("inner_top");
  await screeningSection.getByRole("button", { name: "Run structural screening" }).click();

  await screeningSection.getByText("1. Ring / Hoop & External Collapse").waitFor({ state: "visible" });
  await screeningSection.getByText("6. 10x FEM Cross-Check (run-walk-501)").waitFor({ state: "visible" });
  const text1 = await screeningSection.innerText();
  assert(text1.includes("manca il dato"), "Expected missing fatigue data to surface 'manca il dato'");
  assert(text1.includes("NOT_EVALUATED"), "Expected unvalidated fatigue/wave to prevent overall PASS");
  assert(text1.includes("CalculiX mm-N-s"), "Expected explicit mm-N-s conversion summary");
  await page.screenshot({ path: join(evidence, "01-screening-fem-x10.png") });

  // Run 2: enable regular wave AND sourced S-N fatigue -> overall PASS
  await screeningSection.getByLabel("Persisted FEM run_id").selectOption("");
  await screeningSection.getByLabel("Regular Airy wave (normal incidence)").check();
  await screeningSection.getByLabel("Sourced S-N cyclic fatigue (optional)").check();
  await screeningSection.getByLabel("S-N curve source").fill("DNV-RP-C203 Class C");
  await screeningSection.getByLabel("S-N applicability").fill("Seawater cathodic-protected");
  await screeningSection.getByLabel("S-N slope m (-)").fill("3");
  await screeningSection.getByLabel("S-N ref stress amplitude (Pa)").fill("120000000");
  await screeningSection.getByLabel("S-N ref cycles (-)").fill("2000000");
  await screeningSection.getByLabel("Design cycles (-)").fill("1000000");
  await screeningSection.getByRole("button", { name: "Run structural screening" }).click();

  await screeningSection.locator('[data-overall-verdict="pass"]').waitFor({ state: "visible" });
  const text2 = await screeningSection.innerText();
  assert(text2.includes("proceed_to_fem"), "Expected proceed_to_fem recommendation on full pass");
  assert(text2.includes("Conservative absolute bound"), "Expected conservative wave bound label");
  await page.screenshot({ path: join(evidence, "02-screening-full-pass.png") });

  assert(pageErrors.length === 0, `Page errors: ${pageErrors.join("; ")}`);
  assert(http5xx.length === 0, `HTTP 5xx errors: ${http5xx.join("; ")}`);

  await writeFile(
    join(evidence, "summary.json"),
    JSON.stringify({ ok: true, workspaceId, pageErrors, http5xx }, null, 2),
    "utf8",
  );
  console.log("structural_screening_walk.mjs PASSED");
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
}
