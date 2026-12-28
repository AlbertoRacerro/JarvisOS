#!/usr/bin/env node
// Spec 464 Slice 2 (A4): clean-profile browser walk proving Apply -> Undo on study template and Studio update,
// and inline stale Undo reason on the card after a manual edit.
import { cp, mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { openSync, closeSync, existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/chat_authority_undo_walk.mjs <evidence-dir> [<data-root-copy>]');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8464);
const base = `http://127.0.0.1:${port}`;
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, '.venv/bin/python');

const summary = {
  spec: '464-slice2',
  head: spawnSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).stdout.trim(),
  data_root: process.argv[3] ? `copy of ${resolve(process.argv[3])}` : 'fresh temporary data root',
  checks: [],
  screenshots: [],
  requests: [],
  page_errors: [],
};

const assert = (condition, message) => {
  if (!condition) throw Error(message);
};

let data, server, browser, failure, log;

try {
  assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, 'invalid proof port');
  await new Promise((ok, fail) =>
    createServer()
      .once('error', error => fail(Error(`cannot bind proof port ${port}: ${error.message}`)))
      .once('listening', function () { this.close(ok); })
      .listen(port, '127.0.0.1')
  );

  data = await mkdtemp(join(tmpdir(), 'jarvisos-464-a4-'));
  if (process.argv[3]) {
    // Spec 377: refuse a source data root inside or containing the private vault before reading it.
    if (spawnSync('python3', [resolve(root, 'scripts/vault_guard.py'), 'check', resolve(process.argv[3])], { stdio: 'inherit' }).status !== 0) {
      throw Error('source data root refused by the vault guard');
    }
    await cp(resolve(process.argv[3]), data, { recursive: true });
  }
  await mkdir(join(data, 'host'), { recursive: true });

  const env = Object.fromEntries(
    Object.entries(process.env).filter(([key]) => !/^(JARVIS|OPENAI|ANTHROPIC|OLLAMA|SCW_|SCALEWAY)/i.test(key))
  );
  Object.assign(env, {
    PYTHONPATH: backend,
    JARVISOS_DATA_ROOT: data,
    JARVISOS_CORS_ORIGINS: base,
    XDG_STATE_HOME: join(data, 'host'),
    LOCALAPPDATA: join(data, 'host'),
  });

  const seedScript = `
import json
from fastapi.testclient import TestClient
from app.core.database import initialize_database, open_sqlite_connection
from app.main import app
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.token_flow_service import create_flow_in_transaction
from app.modules.process_stack import draft
from app.modules.studio import service as studio_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
from app.modules.workspace_actions.service import apply as wa_apply, submit as wa_submit
from app.modules.workspaces.service import create_workspace, default_workspace_payload

initialize_database()
ensure_ai_settings()

# Seed a Design project/component with a prior study template and a linked Process draft
from tests.test_216_process_pin_from_design import _setup as setup_216

with TestClient(app) as client:
    ctx = setup_216(client, "walk-464")
    project_id = ctx["project_id"]
    component_id = ctx["component_id"]
    draft_id = ctx["draft_id"]

    # Record a prior study template (mesh_level=0, mean_velocity_m_s=0.15)
    prior_req = ActionRequest.model_validate({
        "surface": "process",
        "draft_id": draft_id,
        "base_revision": draft.projection(project_id, draft_id)["revision"],
        "actions": [{
            "op": "set_cfd_study_template",
            "unit": "pbr",
            "regime": "turbulent_rans",
            "inlet": {"mean_velocity_m_s": 0.15},
            "turbulence_model": "kOmegaSST",
            "wall_treatment": "low_re_resolved",
            "mesh_level": 0,
        }],
    })
    prior_origin = ActionOrigin(kind="local", thread_id="seed-prior", interaction_id="seed-prior-1")
    prior_prop = wa_submit(project_id, prior_req, prior_origin)
    wa_apply(project_id, prior_prop.action_id)

    # Create a prior Studio draft in the same workspace
    studio_input = {"name": "dp", "label": "Delta P", "unit": "Pa", "description": "Pressure drop", "min": 0.0}
    studio_output = {"name": "dp_bar", "label": "Delta P bar", "unit": "bar", "description": "Pressure drop bar"}
    prior_src = "def main(inputs):\\n    return {'dp_bar': inputs['dp'] / 1e5}\\n"
    updated_src = "def main(inputs):\\n    return {'dp_bar': inputs['dp'] * 1e-5}\\n"
    created = wa_apply(project_id, wa_submit(project_id, ActionRequest.model_validate({
        "surface": "studio",
        "base_revision": "new",
        "draft_id": None,
        "actions": [{
            "op": "studio_draft",
            "mode": "create",
            "category": "calculation",
            "name": "Pressure Model v1",
            "engineering_question": "Convert Pa to bar",
            "contract": {"inputs": [studio_input], "outputs": [studio_output]},
            "source": prior_src,
            "assumptions": "Incompressible",
        }],
    }), ActionOrigin(kind="local", thread_id="seed-prior", interaction_id="seed-studio-1")).action_id)
    model_id = created.draft_id
    before_rev = studio_service.proposal_revision(studio_service.get(project_id, model_id))

    # Create a chat thread and two interactions with proposals
    with open_sqlite_connection() as conn:
        conn.execute(
            "INSERT INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) "
            "VALUES ('thread-walk-464', ?, 'Walk Thread 464', '2026-01-01T10:00:00+00:00', '2026-01-01T10:00:20+00:00')",
            (project_id,),
        )
        f1 = create_flow_in_transaction(conn, task_kind="agent", requested_route_class="hermes:agent", workspace_id=project_id)
        conn.execute("UPDATE ai_flows SET state='complete' WHERE id=?", (f1,))
        conn.execute(
            "INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) "
            "VALUES ('inter-tpl-464', 'thread-walk-464', 'req-1', 'sha256:1', 1, 'Propose updated CFD study template at mesh level 1.', 'Proposed the CFD study template update (mesh level 1).', 0, ?, 'captured', '2026-01-01T10:00:01+00:00', '2026-01-01T10:00:02+00:00')",
            (f1,),
        )
        f2 = create_flow_in_transaction(conn, task_kind="agent", requested_route_class="hermes:agent", workspace_id=project_id)
        conn.execute("UPDATE ai_flows SET state='complete' WHERE id=?", (f2,))
        conn.execute(
            "INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) "
            "VALUES ('inter-studio-464', 'thread-walk-464', 'req-2', 'sha256:2', 2, 'Propose Studio draft update to v2.', 'Proposed the Studio draft update to Pressure Model v2.', 0, ?, 'captured', '2026-01-01T10:00:05+00:00', '2026-01-01T10:00:06+00:00')",
            (f2,),
        )
        conn.execute(
            "UPDATE artifacts SET sha256 = '0000000000000000000000000000000000000000000000000000000000000000' WHERE sha256 IS NULL"
        )
        conn.commit()

    tpl_prop = wa_submit(project_id, ActionRequest.model_validate({
        "surface": "process",
        "draft_id": draft_id,
        "base_revision": draft.projection(project_id, draft_id)["revision"],
        "actions": [{
            "op": "set_cfd_study_template",
            "unit": "pbr",
            "regime": "turbulent_rans",
            "inlet": {"mean_velocity_m_s": 0.2175},
            "turbulence_model": "kOmegaSST",
            "wall_treatment": "low_re_resolved",
            "mesh_level": 1,
        }],
    }), ActionOrigin(kind="local", thread_id="thread-walk-464", interaction_id="inter-tpl-464"))

    studio_prop = wa_submit(project_id, ActionRequest.model_validate({
        "surface": "studio",
        "base_revision": before_rev,
        "draft_id": model_id,
        "actions": [{
            "op": "studio_draft",
            "mode": "update",
            "category": "calculation",
            "name": "Pressure Model v2",
            "engineering_question": "Convert Pa to bar (v2)",
            "contract": {"inputs": [studio_input], "outputs": [studio_output]},
            "source": updated_src,
            "assumptions": "Incompressible v2",
        }],
    }), ActionOrigin(kind="local", thread_id="thread-walk-464", interaction_id="inter-studio-464"))

print(json.dumps({
    "project_id": project_id,
    "component_id": component_id,
    "draft_id": draft_id,
    "model_id": model_id,
    "tpl_action_id": tpl_prop.action_id,
    "studio_action_id": studio_prop.action_id,
    "base_components_url": ctx["base"],
}))
`;

  const init = spawnSync(python, ['-c', seedScript], { cwd: backend, env, encoding: 'utf8' });
  assert(init.status === 0, `isolated database initialization failed: ${init.error ?? init.stderr}`);
  const seeded = JSON.parse(init.stdout.trim().split('\n').pop());
  summary.seeded = seeded;

  log = openSync(join(evidence, 'backend.log'), 'w');
  server = spawn(python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)], {
    cwd: backend,
    env,
    stdio: ['ignore', log, log],
  });

  for (let i = 0; ; i++) {
    assert(server.exitCode === null, 'backend exited; see backend.log');
    try {
      if ((await fetch(base + '/health')).ok) break;
    } catch {}
    assert(i < 120, 'backend did not become healthy');
    await delay(500);
  }

  const npxPw = join(process.env.HOME ?? '', '.npm/_npx/fd3bca3c548369c0/node_modules/playwright/index.mjs');
  const pwModule = process.env.PLAYWRIGHT_MODULE ?? (existsSync(npxPw) ? npxPw : 'playwright');
  const playwright = await import(pwModule);
  const chromium = playwright.chromium ?? playwright.default?.chromium;
  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;

  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);

  summary.server_errors = [];
  page.on('pageerror', error => summary.page_errors.push(String(error)));
  page.on('request', request => summary.requests.push(`${request.method()} ${new URL(request.url()).pathname}`));
  page.on('response', response => {
    if (response.status() >= 500) {
      summary.server_errors.push(`${response.status()} ${response.request().method()} ${new URL(response.url()).pathname}`);
    }
  });
  await context.route('**/*', route => (new URL(route.request().url()).origin === base ? route.continue() : route.abort()));

  const shot = async name => {
    await page.screenshot({ path: join(evidence, name), fullPage: true });
    summary.screenshots.push(name);
  };

  const fetchJson = async (url, initOpt) => {
    const res = await fetch(base + url, initOpt);
    const body = await res.json().catch(() => ({}));
    return { status: res.status, body };
  };

  // Start at / and switch to the seeded project workspace via visible controls
  await page.goto(base + '/', { waitUntil: 'networkidle' });
  const wsSelect = page.getByRole('combobox', { name: /workspace/i }).first();
  if (await wsSelect.isVisible().catch(() => false)) {
    await wsSelect.selectOption(seeded.project_id).catch(() => {});
    await delay(500);
  }

  // Open Jarvis sidecar
  const openBtn = page.getByRole('button', { name: /open jarvis/i });
  await openBtn.click();
  const expandBtn = page.getByRole('dialog', { name: 'Jarvis' }).getByRole('button', { name: 'Expand' });
  if (await expandBtn.isVisible().catch(() => false)) {
    await expandBtn.click();
  }
  const jarvis = page.getByRole('complementary', { name: 'Jarvis' });
  await jarvis.waitFor();

  // Select Walk Thread 464
  const historyBtn = jarvis.getByRole('button', { name: /conversations|history/i });
  if (await historyBtn.isVisible().catch(() => false)) {
    await historyBtn.click();
    const threadBtn = jarvis.getByRole('button', { name: /Walk Thread 464/i });
    await threadBtn.waitFor({ timeout: 5000 });
    await threadBtn.click();
  }

  const tplCard = jarvis.locator('.jarvis-action-card', { hasText: /study template/i }).first();
  const studioCard = jarvis.locator('.jarvis-action-card', { hasText: /Pressure Model v2/i }).first();
  await tplCard.waitFor({ timeout: 10000 });
  await studioCard.waitFor({ timeout: 10000 });
  await shot('01-proposals.png');
  summary.checks.push('both study template and Studio update proposals visible in Jarvis sidecar');

  // 1. Study template: Apply -> Undo
  await tplCard.getByRole('button', { name: /^Applica/i }).click();
  await tplCard.getByRole('button', { name: /^Annulla/i }).waitFor({ timeout: 10000 });
  const afterTplApply = await fetchJson(`${seeded.base_components_url}/${seeded.component_id}/cfd-study-templates`);
  const tplApplyItem = Array.isArray(afterTplApply.body) ? afterTplApply.body.find(item => item.regime === 'turbulent_rans') : null;
  assert(afterTplApply.status === 200 && tplApplyItem?.contract?.mesh_level === 1, `expected mesh_level 1 after Apply, got ${JSON.stringify(afterTplApply)}`);
  await shot('02-template-applied.png');
  summary.checks.push('study template Apply recorded mesh_level=1 and enabled Undo');

  await tplCard.getByRole('button', { name: /^Annulla/i }).click();
  await tplCard.getByText(/Annullata/i).waitFor({ timeout: 10000 });
  const afterTplUndo = await fetchJson(`${seeded.base_components_url}/${seeded.component_id}/cfd-study-templates`);
  const tplUndoItem = Array.isArray(afterTplUndo.body) ? afterTplUndo.body.find(item => item.regime === 'turbulent_rans') : null;
  assert(
    afterTplUndo.status === 200
      && tplUndoItem?.contract?.mesh_level === 0
      && Math.abs(tplUndoItem.contract.inlet.mean_velocity_m_s - 0.15) < 1e-9,
    `expected prior contract (mesh_level=0, v=0.15) after Undo, got ${JSON.stringify(afterTplUndo)}`
  );
  await shot('03-template-undone.png');
  summary.checks.push('study template Undo restored prior contract (mesh_level=0, v=0.15)');

  // 2. Studio update: Apply -> Undo
  await studioCard.getByRole('button', { name: /^Applica/i }).click();
  await studioCard.getByRole('button', { name: /^Annulla/i }).waitFor({ timeout: 10000 });
  const afterStudioApply = await fetchJson(`/workspaces/${seeded.project_id}/studio/models/${seeded.model_id}`);
  assert(afterStudioApply.status === 200 && afterStudioApply.body.source.includes('* 1e-5'), `expected updated source after Apply, got ${JSON.stringify(afterStudioApply)}`);
  await shot('04-studio-applied.png');
  summary.checks.push('Studio update Apply wrote v2 source and enabled Undo');

  await studioCard.getByRole('button', { name: /^Annulla/i }).click();
  await studioCard.getByText(/Annullata/i).waitFor({ timeout: 10000 });
  const afterStudioUndo = await fetchJson(`/workspaces/${seeded.project_id}/studio/models/${seeded.model_id}`);
  assert(
    afterStudioUndo.status === 200
      && afterStudioUndo.body.source.includes('/ 1e5')
      && afterStudioUndo.body.name === 'Pressure Model v1',
    `expected prior Studio source and title after Undo, got ${JSON.stringify(afterStudioUndo)}`
  );
  await shot('05-studio-undone.png');
  summary.checks.push('Studio update Undo restored prior source (/ 1e5) and title (Pressure Model v1)');

  // 3. Stale Undo after manual edit shows inline alert on card and is final
  const seedStaleScript = `
from app.core.database import open_sqlite_connection
from app.modules.ai.token_flow_service import create_flow_in_transaction
from app.modules.studio import service as studio_service
from app.modules.workspace_actions.models import ActionOrigin, ActionRequest
from app.modules.workspace_actions.service import submit as wa_submit

project_id = ${JSON.stringify(seeded.project_id)}
model_id = ${JSON.stringify(seeded.model_id)}
cur = studio_service.get(project_id, model_id)
rev = studio_service.proposal_revision(cur)
with open_sqlite_connection() as conn:
    f3 = create_flow_in_transaction(conn, task_kind="agent", requested_route_class="hermes:agent", workspace_id=project_id)
    conn.execute("UPDATE ai_flows SET state='complete' WHERE id=?", (f3,))
    conn.execute(
        "INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) "
        "VALUES ('inter-stale-464', 'thread-walk-464', 'req-3', 'sha256:3', 3, 'Propose Studio draft update to v3.', 'Proposed Pressure Model v3.', 0, ?, 'captured', '2026-01-01T10:00:10+00:00', '2026-01-01T10:00:11+00:00')",
        (f3,),
    )
    conn.commit()
wa_submit(project_id, ActionRequest.model_validate({
    "surface": "studio",
    "base_revision": rev,
    "draft_id": model_id,
    "actions": [{
        "op": "studio_draft",
        "mode": "update",
        "category": "calculation",
        "name": "Pressure Model v3",
        "engineering_question": "Convert Pa to bar (v3)",
        "contract": {"inputs": cur["inputs"], "outputs": cur["outputs"]},
        "source": "def main(inputs):\\n    return {'dp_bar': inputs['dp'] * 0.00001}\\n",
        "assumptions": "Incompressible v3",
    }],
}), ActionOrigin(kind="local", thread_id="thread-walk-464", interaction_id="inter-stale-464"))
`;
  const seedStale = spawnSync(python, ['-c', seedStaleScript], { cwd: backend, env, encoding: 'utf8' });
  assert(seedStale.status === 0, `stale seed failed: ${seedStale.stderr}`);

  // Reload thread in sidecar so v3 card renders
  await page.reload({ waitUntil: 'networkidle' });
  if (await wsSelect.isVisible().catch(() => false)) {
    await wsSelect.selectOption(seeded.project_id).catch(() => {});
    await delay(300);
  }
  const openBtn2 = page.getByRole('button', { name: /open jarvis/i });
  if (await openBtn2.isVisible().catch(() => false)) {
    await openBtn2.click();
  }
  const expandBtn2 = page.getByRole('dialog', { name: 'Jarvis' }).getByRole('button', { name: 'Expand' });
  if (await expandBtn2.isVisible().catch(() => false)) {
    await expandBtn2.click();
  }
  const jarvis2 = page.getByRole('complementary', { name: 'Jarvis' });
  await jarvis2.waitFor();
  const historyBtn2 = jarvis2.getByRole('button', { name: /conversations|history/i });
  if (await historyBtn2.isVisible().catch(() => false)) {
    await historyBtn2.click();
    const threadBtn2 = jarvis2.getByRole('button', { name: /Walk Thread 464/i });
    if (await threadBtn2.isVisible().catch(() => false)) await threadBtn2.click();
  }

  const staleCard = jarvis2.locator('.jarvis-action-card', { hasText: /Pressure Model v3/i }).first();
  await staleCard.waitFor({ timeout: 10000 });
  await staleCard.getByRole('button', { name: /^Applica/i }).click();
  await staleCard.getByRole('button', { name: /^Annulla/i }).waitFor({ timeout: 10000 });

  // Perform a manual Studio edit between Apply and Undo
  const manualEdit = await fetchJson(`/workspaces/${seeded.project_id}/studio/models/${seeded.model_id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ source: "def main(inputs):\n    # manual edit\n    return {'dp_bar': inputs['dp'] * 0.00001}\n" }),
  });
  assert(manualEdit.status === 200, `manual Studio edit failed: ${JSON.stringify(manualEdit)}`);

  // Click Undo -> expect inline [role="alert"] reason and Undo button removed (stale undo is final)
  await staleCard.getByRole('button', { name: /^Annulla/i }).click();
  const alertEl = staleCard.locator('[role="alert"]');
  await alertEl.waitFor({ timeout: 10000 });
  const alertText = (await alertEl.innerText()).trim();
  assert(alertText.length > 0, 'stale undo alert text was empty');
  assert((await staleCard.getByRole('button', { name: /^Annulla/i }).count()) === 0, 'Undo button should disappear after stale undo (final)');
  const afterStale = await fetchJson(`/workspaces/${seeded.project_id}/studio/models/${seeded.model_id}`);
  assert(afterStale.body.source.includes('# manual edit'), 'manual edit was unexpectedly overwritten on stale undo');
  await shot('06-stale-undo-alert.png');
  summary.checks.push(`stale Undo displayed inline alert ("${alertText}"), hid Undo button (final), and preserved manual edit`);

  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join('; ')}`);
  assert(summary.server_errors.length === 0, `server 5xx errors: ${summary.server_errors.join('; ')}`);
} catch (error) {
  failure = error;
  summary.failure = String(error.stack ?? error);
  await browser?.contexts()[0]?.pages()[0]?.screenshot({ path: join(evidence, 'failure.png') }).catch(() => {});
} finally {
  summary.result = failure ? 'fail' : 'pass';
  await writeFile(join(evidence, 'evidence.json'), JSON.stringify(summary, null, 2) + '\n');
  await browser?.close().catch(() => {});
  if (server) {
    server.kill('SIGTERM');
    await delay(500);
  }
  if (log !== undefined) closeSync(log);
  if (data) await rm(data, { recursive: true, force: true });
}

if (failure) {
  console.error(failure);
  process.exit(1);
}
console.log(`chat authority undo walk (464 slice 2): pass (${evidence})`);
