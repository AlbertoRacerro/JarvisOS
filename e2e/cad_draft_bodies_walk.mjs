#!/usr/bin/env node
// Spec 466: clean-profile Playwright walk for CAD-DRAFT-BODIES-1.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PYTHON=<backend venv python> PLAYWRIGHT_MODULE=<playwright index.mjs> node e2e/cad_draft_bodies_walk.mjs <evidence-dir>

import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/cad_draft_bodies_walk.mjs <evidence-dir>");
  process.exit(0);
}

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8466);
const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2] ?? "");
if (!process.argv[2]) throw new Error("usage: cad_draft_bodies_walk.mjs <evidence-dir>");
const assert = (ok, message) => {
  if (!ok) throw new Error(message);
};

await mkdir(evidence, { recursive: true });
const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-466-data-"));
const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
};
delete env.JARVISOS_BLUECAD_TOOL_REGISTRY;

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const seedScript = [
  "import json, uuid",
  "from app.core.database import initialize_database, open_sqlite_connection",
  "from app.modules.ai.settings import get_ai_settings",
  "from app.modules.ai.token_flow_service import create_flow_in_transaction",
  "from app.modules.workspaces.service import create_workspace, default_workspace_payload",
  "from app.modules.bluecad.spec import canonicalize_geometry_spec",
  "from app.modules.bluecad.ledger import list_candidates",
  "from app.modules.workspace_actions.bluecad_actions import _create_candidate",
  "from app.modules.workspace_actions.models import ActionOrigin, ActionRequest",
  "from app.modules.workspace_actions.service import submit",
  "initialize_database()",
  "get_ai_settings()",
  "ws = create_workspace(default_workspace_payload())",
  "ws_id = ws.id",
  "spec = canonicalize_geometry_spec({'spec_version':'bluecad_geometry_spec_v0_1','name':'stored_pipe','parts':[{'part_id':'t1','kind':'tube_run','params':{'outer_d':50.0,'wall_t':4.0,'length':300.0},'frame':{'origin':[0.0,0.0,0.0],'direction':[1.0,0.0,0.0]}}],'connections':[]})",
  "cid = _create_candidate(ws_id, None, spec, ActionOrigin(kind='local', thread_id='seed', interaction_id='seed-0'), 'seed-466')",
  "thread_id = str(uuid.uuid4())",
  "inter_id = str(uuid.uuid4())",
  "with open_sqlite_connection() as conn:",
  "    conn.execute(\"INSERT INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) VALUES (?, ?, 'Walk 466', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')\", (thread_id, ws_id))",
  "    f1 = create_flow_in_transaction(conn, task_kind='agent', requested_route_class='hermes:agent', workspace_id=ws_id)",
  "    conn.execute(\"UPDATE ai_flows SET state='complete' WHERE id=?\", (f1,))",
  "    conn.execute(\"INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) VALUES (?, ?, 'req-466', 'sha256:466', 1, 'Disegnami come hai capito impianto', 'Ecco lo schizzo 3D. Procediamo con quello che ho capito?', 0, ?, 'captured', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')\", (inter_id, thread_id, f1))",
  "    conn.commit()",
  "req = ActionRequest.model_validate({'surface':'bluecad','base_revision':'new','actions':[{'op':'render_sketch','name':'impianto_3d','draft_note':'Tubo salvato + vasca e sonda ipotizzati','mode':'3d','parts':[{'part_id':'t1','kind':'tube_run','params':{'outer_d':50.0,'wall_t':4.0,'length':300.0},'frame':{'origin':[0.0,0.0,0.0],'direction':[1.0,0.0,0.0]},'source':{'stored':{'candidate_id':cid,'part_id':'t1'}}},{'part_id':'b1','kind':'draft_body','label':'vasca','params':{'shape':'box','size_x':200.0,'size_y':120.0,'size_z':90.0},'frame':{'origin':[320.0,0.0,0.0],'direction':[1.0,0.0,0.0]},'source':{'assumed':'stima vasca'}},{'part_id':'s1','kind':'draft_body','label':'sonda','params':{'shape':'sphere','diameter':45.0},'frame':{'origin':[320.0,0.0,80.0],'direction':[1.0,0.0,0.0]},'source':{'assumed':'stima sonda'}}]}]})",
  "out = submit(ws_id, req, ActionOrigin(kind='local', thread_id=thread_id, interaction_id=inter_id))",
  "assert out.state == 'applied' and out.sketch is not None",
  "assert len(list_candidates(ws_id)) == 1",
  "print(json.dumps({'workspace_id': ws_id, 'candidate_id': cid, 'thread_id': thread_id, 'sketch_id': out.sketch.sketch_id}))",
].join("\n");

const init = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
assert(init.status === 0, `seed failed: ${init.stderr}\n${init.stdout}`);
const seeded = JSON.parse(init.stdout.trim().split("\n").pop());

const log = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", log, log],
});

const summary = {
  spec: "466-cad-draft-bodies",
  checks: [],
  screenshots: [],
  pageErrors: [],
  http5xx: [],
};

try {
  for (let i = 0; i < 40; i++) {
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) break;
    } catch {}
    await delay(250);
  }

  const browser = await chromium.launch({ headless: true });
  try {
    const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
    const page = await context.newPage();
    page.on("pageerror", (err) => summary.pageErrors.push(err.message));
    page.on("response", (res) => {
      if (res.status() >= 500) summary.http5xx.push(`${res.status()} ${res.url()}`);
    });

    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    const openBtn = page.getByRole("button", { name: /open jarvis/i });
    await openBtn.click();
    const expandBtn = page.getByRole("dialog", { name: "Jarvis" }).getByRole("button", { name: "Expand" });
    if (await expandBtn.isVisible().catch(() => false)) {
      await expandBtn.click();
    }
    const jarvis = page.getByRole("complementary", { name: "Jarvis" });
    await jarvis.waitFor({ timeout: 10000 });

    const historyBtn = jarvis.getByRole("button", { name: /conversations|history/i });
    if (await historyBtn.isVisible().catch(() => false)) {
      await historyBtn.click();
      const threadBtn = jarvis.getByRole("button", { name: /Walk 466/i });
      await threadBtn.waitFor({ timeout: 5000 });
      await threadBtn.click();
    }

    const sketchCard = jarvis.locator(".jarvis-cad-sketch-card").first();
    await sketchCard.waitFor({ timeout: 10000 });
    const img = sketchCard.locator("img").first();
    await img.waitFor({ timeout: 10000 });
    const loaded = await img.evaluate((el) => el.complete && el.naturalWidth > 0);
    assert(loaded, "Sketch preview SVG did not load in <img>");

    const stlLink = sketchCard.getByRole("link", { name: /Scarica STL/i });
    await stlLink.waitFor({ timeout: 5000 });
    summary.checks.push("3D sketch card preview image and Scarica STL link visible in chat");

    await page.screenshot({ path: join(evidence, "01-chat-sketch-card.png"), fullPage: true });
    summary.screenshots.push("01-chat-sketch-card.png");

    const promoteBtn = sketchCard.getByRole("button", { name: /Salva come bozza in Design/i });
    await promoteBtn.click();
    await sketchCard.getByRole("button", { name: /Bozza salvata in Design/i }).waitFor({ timeout: 15000 });
    summary.checks.push("Promoted sketch to Design -> CAD draft");

    // Navigate to Design -> BlueCad
    await page.getByRole("link", { name: /^Design$/i }).click();
    const toolsToggle = page.getByRole("button", { name: /Design tools/i }).first();
    if (await toolsToggle.isVisible().catch(() => false)) {
      await toolsToggle.click();
    }
    const bluecadLink = page.getByRole("link", { name: /BlueCad/i }).first();
    if (await bluecadLink.isVisible().catch(() => false)) {
      await bluecadLink.click();
    } else {
      await page.goto(`${base}/design/bluecad`, { waitUntil: "networkidle" });
    }

    // Select the newly created draft candidate if not already selected
    const draftPill = page.locator(".status-draft").first();
    if (!(await draftPill.isVisible().catch(() => false))) {
      const navBtn = page.getByRole("button", { name: /Open candidate list/i });
      if (await navBtn.isVisible().catch(() => false)) {
        await navBtn.click();
      }
      const draftRow = page.locator(".bluecad-tree__row", { hasText: /Agent-derived BLUECAD draft/i }).first();
      if (await draftRow.isVisible().catch(() => false)) {
        await draftRow.click();
      }
    }
    await draftPill.waitFor({ timeout: 15000 });
    summary.checks.push("Draft badge visible in Design -> CAD");
    await page.screenshot({ path: join(evidence, "02-design-cad-draft.png"), fullPage: true });
    summary.screenshots.push("02-design-cad-draft.png");

    // Replace one placeholder directly from the workbench placeholder bar
    const replaceBtn = page.getByRole("button", { name: /Replace with/i }).first();
    await replaceBtn.waitFor({ timeout: 10000 });
    await replaceBtn.click();
    await page.getByRole("button", { name: /Confirm replace/i }).click();
    await page.getByText(/Replaced /i).waitFor({ timeout: 15000 });
    summary.checks.push("Replaced placeholder via Replace with...");

    // Use as starting point
    const startingPointBtn = page.getByRole("button", { name: /Use as starting point/i });
    await startingPointBtn.waitFor({ timeout: 10000 });
    await startingPointBtn.click();
    await page.getByText(/Created ordinary design from draft/i).waitFor({ timeout: 15000 });
    await page.locator(".status-draft").waitFor({ state: "detached", timeout: 10000 });
    summary.checks.push("Converted draft to ordinary design via Use as starting point");

    await page.screenshot({ path: join(evidence, "03-starting-point.png"), fullPage: true });
    summary.screenshots.push("03-starting-point.png");

    assert(summary.pageErrors.length === 0, `Page errors: ${summary.pageErrors.join("; ")}`);
    assert(summary.http5xx.length === 0, `HTTP 5xx errors: ${summary.http5xx.join("; ")}`);
  } finally {
    await browser.close();
  }
} finally {
  server.kill("SIGTERM");
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2));
  await rm(dataRoot, { recursive: true, force: true });
}

console.log("cad_draft_bodies_walk: PASS");
