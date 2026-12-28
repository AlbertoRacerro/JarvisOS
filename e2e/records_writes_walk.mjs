#!/usr/bin/env node
// Spec 465 (ASSISTANT-RECORDS-WRITES-1): clean-profile browser walk from / with deterministic offline scripted writes.
import { cp, mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { openSync, closeSync, existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/records_writes_walk.mjs <evidence-dir> [<data-root-copy>]');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8465);
const base = `http://127.0.0.1:${port}`;
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, '.venv/bin/python');

const summary = {
  spec: '465',
  head: spawnSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).stdout.trim(),
  data_root: process.argv[3] ? `copy of ${resolve(process.argv[3])}` : 'fresh temporary data root',
  checks: [],
  screenshots: [],
  requests: [],
  page_errors: [],
  server_errors: [],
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

  data = await mkdtemp(join(tmpdir(), 'jarvisos-465-walk-'));
  if (process.argv[3]) {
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
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from app.core.database import initialize_database, open_sqlite_connection
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.settings import ensure_ai_settings
from app.modules.ai.thread_service import _install_surface_grants
from app.modules.ai.token_flow_service import create_flow_in_transaction
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef
from app.modules.workspaces.models import WorkspaceCreate
from app.modules.workspaces.service import create_workspace

initialize_database()
ensure_ai_settings()
ws = create_workspace(WorkspaceCreate(name="Records Walk 465", slug="records-walk-465"))
ws_id = ws.id
reminder_date = (datetime.now(UTC).date() + timedelta(days=3)).isoformat()

with open_sqlite_connection() as conn:
    conn.execute(
        "INSERT INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) "
        "VALUES ('thread-walk-465', ?, 'Walk Thread 465', '2026-12-13T10:00:00+00:00', '2026-12-13T10:00:20+00:00')",
        (ws_id,),
    )
    f1 = create_flow_in_transaction(conn, task_kind="agent", requested_route_class="hermes:agent", workspace_id=ws_id)
    conn.execute("UPDATE ai_flows SET state='complete' WHERE id=?", (f1,))
    conn.execute(
        "INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) "
        "VALUES ('inter-rem-465', 'thread-walk-465', 'req-rem-1', 'sha256:r1', 1, 'Ricordami di ordinare i tubi fra 3 giorni alle 09:30.', 'Ho salvato il promemoria Order silicone tubes per ' || ? || ' alle 09:30 (Europe/Rome).', 0, ?, 'captured', '2026-12-13T10:00:01+00:00', '2026-12-13T10:00:02+00:00')",
        (reminder_date, f1),
    )
    f2 = create_flow_in_transaction(conn, task_kind="agent", requested_route_class="hermes:agent", workspace_id=ws_id)
    conn.execute("UPDATE ai_flows SET state='complete' WHERE id=?", (f2,))
    conn.execute(
        "INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) "
        "VALUES ('inter-dec-465', 'thread-walk-465', 'req-dec-2', 'sha256:d2', 2, 'Parcheggia la scelta del materiale dei tubi finché non arriva il test chimico.', 'Ho registrato la decisione Tubing material hold come parked con condizione di riapertura.', 0, ?, 'captured', '2026-12-13T10:00:05+00:00', '2026-12-13T10:00:06+00:00')",
        (f2,),
    )
    conn.commit()

worker = SimpleNamespace(live_grants={})
brief = SurfaceBrief(surface="none", route_id="none", workspace_id=ws_id, summary="none", text="none", digest="sha256:" + "0" * 64)
_install_surface_grants(worker, ws_id, "thread-walk-465", SurfaceRef(route_id="none"), brief)
act_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.records_act")
session = AgentSessionRef(
    jarvis_thread_id="thread-walk-465",
    hermes_session_id="hermes-walk-465",
    profile_id="isaac",
    workspace_id=ws_id,
    generation=1,
    upstream_revision="walk",
)
now = datetime.now(UTC)

rem_res = dispatch_tool(
    StructuredToolCall(
        call_id="call-rem-465",
        capability_id="jarvis.records_act",
        grant_id=act_grant.grant_id,
        correlation_id="corr-rem-465",
        session_ref=session,
        arguments={
            "actions": [{
                "op": "add_reminder",
                "title": "Order silicone tubes",
                "date": reminder_date,
                "time": "09:30",
                "timezone": "Europe/Rome",
                "description": "Verify shore hardness 60A",
            }]
        },
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    ),
    live_grants=worker.live_grants,
    interaction_id="inter-rem-465",
    ai_job_id="ai-job-walk-rem",
)
assert rem_res.status == "succeeded" and rem_res.result["applied"] is True, rem_res

dec_res = dispatch_tool(
    StructuredToolCall(
        call_id="call-dec-465",
        capability_id="jarvis.records_act",
        grant_id=act_grant.grant_id,
        correlation_id="corr-dec-465",
        session_ref=session,
        arguments={
            "actions": [{
                "op": "record_decision",
                "title": "Tubing material hold",
                "decision_text": "Hold silicone vs PTFE tubing choice",
                "rationale": "Pending chemical compatibility test",
                "ledger_state": "parked",
                "reopen_condition": "After chemical compatibility test",
            }]
        },
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    ),
    live_grants=worker.live_grants,
    interaction_id="inter-dec-465",
    ai_job_id="ai-job-walk-dec",
)
assert dec_res.status == "succeeded" and dec_res.result["applied"] is True, dec_res

print(json.dumps({
    "workspace_id": ws_id,
    "reminder_date": reminder_date,
    "rem_action_id": rem_res.result["action_id"],
    "dec_action_id": dec_res.result["action_id"],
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

  // 1. Open / and select the workspace via visible controls
  await page.goto(base + '/', { waitUntil: 'networkidle' });
  const wsSelect = page.getByRole('combobox', { name: /workspace/i }).first();
  if (await wsSelect.isVisible().catch(() => false)) {
    await wsSelect.selectOption(seeded.workspace_id).catch(() => {});
    await delay(500);
  }

  // Open Jarvis sidecar and verify both immediate action cards
  await page.getByRole('button', { name: /open jarvis/i }).click();
  const expandBtn = page.getByRole('dialog', { name: 'Jarvis' }).getByRole('button', { name: 'Expand' });
  if (await expandBtn.isVisible().catch(() => false)) {
    await expandBtn.click();
  }
  const jarvis = page.getByRole('complementary', { name: 'Jarvis' });
  await jarvis.waitFor();
  const historyBtn = jarvis.getByRole('button', { name: /conversations|history/i });
  if (await historyBtn.isVisible().catch(() => false)) {
    await historyBtn.click();
    const threadBtn = jarvis.getByRole('button', { name: /Walk Thread 465/i });
    await threadBtn.waitFor({ timeout: 5000 });
    await threadBtn.click();
  }

  const remCard = jarvis.locator('.jarvis-action-card', { hasText: /Order silicone tubes/i }).first();
  const decCard = jarvis.locator('.jarvis-action-card', { hasText: /Tubing material hold/i }).first();
  await remCard.waitFor({ timeout: 10000 });
  await decCard.waitFor({ timeout: 10000 });

  for (const [label, card] of [['reminder', remCard], ['decision', decCard]]) {
    const text = await card.innerText();
    assert(text.includes("scritto dall'assistente"), `${label} card missing "scritto dall'assistente" badge: ${text}`);
    assert((await card.getByRole('button', { name: /^Applica/i }).count()) === 0, `${label} card must not show Apply button`);
    assert((await card.getByRole('button', { name: /^Annulla/i }).count()) === 1, `${label} card must show Undo button`);
  }
  const remCardText = await remCard.innerText();
  assert(remCardText.includes('09:30') && remCardText.includes('09:45') && remCardText.includes('Europe/Rome'), `reminder card missing local start/end/tz: ${remCardText}`);
  assert(remCardText.includes('Verify shore hardness 60A'), `reminder card missing description: ${remCardText}`);
  const decCardText = await decCard.innerText();
  assert(decCardText.includes('parked') && decCardText.includes('After chemical compatibility test'), `decision card missing parked/reopen condition: ${decCardText}`);
  await shot('01-jarvis-immediate-cards.png');
  summary.checks.push('immediate action cards show scritto dall\'assistente, exact fields, Undo, and no Apply button');

  // 2. Navigate from / to Development -> Roadmap -> Calendar via visible controls
  await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Development', exact: true }).click();
  await page.getByRole('navigation', { name: 'Roadmap views' }).getByRole('link', { name: 'Calendar', exact: true }).click();
  await page.locator('[data-testid="development-roadmap-calendar"]').waitFor({ timeout: 10000 });
  const calEventBtn = page.locator('.calendar-event', { hasText: /Order silicone tubes/i }).first();
  await calEventBtn.waitFor({ timeout: 10000 });
  assert((await calEventBtn.innerText()).includes("scritto dall'assistente"), 'Calendar event missing assistant badge');
  await calEventBtn.click();
  const calDetail = page.locator('[data-testid="calendar-allocation"]');
  await calDetail.waitFor({ timeout: 5000 });
  assert((await calDetail.innerText()).includes("scritto dall'assistente"), 'Calendar detail card missing assistant badge');
  await shot('02-development-calendar-reminder.png');
  summary.checks.push('reminder visible in Development -> Roadmap -> Calendar with scritto dall\'assistente badge');

  // 3. Navigate to Memory -> Project Basis via visible controls
  await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Memory', exact: true }).click();
  await page.getByRole('heading', { name: 'Project knowledge' }).waitFor({ timeout: 10000 });
  const decBtn = page.locator('.basis-record', { hasText: /Tubing material hold/i }).first();
  await decBtn.waitFor({ timeout: 10000 });
  const decRowText = await decBtn.innerText();
  assert(decRowText.includes('parked') && decRowText.includes("scritto dall'assistente"), `Project Basis decision row missing parked/badge: ${decRowText}`);
  await decBtn.click();
  const decDetail = page.locator('.basis-record-detail').first();
  await decDetail.waitFor({ timeout: 5000 });
  const decDetailText = await decDetail.innerText();
  assert(decDetailText.includes('After chemical compatibility test'), `Project Basis decision detail missing reopen_condition: ${decDetailText}`);
  await shot('03-memory-project-basis-decision.png');
  summary.checks.push('parked decision visible in Memory -> Project Basis with ledger_state, reopen_condition, and scritto dall\'assistente badge');

  // 4. Undo the reminder from the Jarvis sidecar card and verify removal in Calendar
  const jarvis2 = page.locator('[aria-label="Jarvis"]').first();
  await jarvis2.waitFor();
  const remCard2 = jarvis2.locator('.jarvis-action-card', { hasText: /Order silicone tubes/i }).first();
  await remCard2.waitFor({ timeout: 10000 });
  await remCard2.getByRole('button', { name: /^Annulla/i }).click();
  await remCard2.getByText(/Annullata/i).waitFor({ timeout: 10000 });
  assert((await remCard2.getByRole('button', { name: /^Annulla/i }).count()) === 0, 'Undo button should disappear after Undone');

  await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Development', exact: true }).click();
  await page.getByRole('navigation', { name: 'Roadmap views' }).getByRole('link', { name: 'Calendar', exact: true }).click();
  await page.locator('[data-testid="development-roadmap-calendar"]').waitFor({ timeout: 10000 });
  await delay(400);
  assert((await page.locator('.calendar-event', { hasText: /Order silicone tubes/i }).count()) === 0, 'Undone reminder still present in Calendar');
  await shot('04-after-undo-calendar.png');
  summary.checks.push('clicking Undo removed the untouched reminder from Calendar');

  // 5. Verify a new conversation's jarvis_records_read reflects the stored state (0 reminders, 1 parked decision)
  const readCheckScript = `
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from app.modules.agents.hermes.supervisor import dispatch_tool
from app.modules.ai.agent_contracts import AgentSessionRef, StructuredToolCall
from app.modules.ai.thread_service import _install_surface_grants
from app.modules.workspace_actions.models import SurfaceBrief, SurfaceRef

ws_id = ${JSON.stringify(seeded.workspace_id)}
worker = SimpleNamespace(live_grants={})
brief = SurfaceBrief(surface="none", route_id="none", workspace_id=ws_id, summary="none", text="none", digest="sha256:" + "0" * 64)
_install_surface_grants(worker, ws_id, "thread-new-465", SurfaceRef(route_id="none"), brief)
read_grant = next(g for g in worker.live_grants.values() if g.capability_id == "jarvis.records_read")
now = datetime.now(UTC)
res = dispatch_tool(
    StructuredToolCall(
        call_id="call-new-read",
        capability_id="jarvis.records_read",
        grant_id=read_grant.grant_id,
        correlation_id="corr-new-read",
        session_ref=AgentSessionRef(
            jarvis_thread_id="thread-new-465",
            hermes_session_id="hermes-new-465",
            profile_id="isaac",
            workspace_id=ws_id,
            generation=1,
            upstream_revision="walk",
        ),
        arguments={},
        requested_at=now,
        deadline_at=now + timedelta(seconds=60),
    ),
    live_grants=worker.live_grants,
)
assert res.status == "succeeded", res
assert res.result["reminders"]["total"] == 0, res.result
assert res.result["decisions"]["total"] == 1, res.result
dec = res.result["decisions"]["items"][0]
assert dec["title"] == "Tubing material hold" and dec["ledger_state"] == "parked" and dec["reopen_condition"] == "After chemical compatibility test", dec
print(json.dumps({"reminders_total": res.result["reminders"]["total"], "decisions_total": res.result["decisions"]["total"]}))
`;
  const readCheck = spawnSync(python, ['-c', readCheckScript], { cwd: backend, env, encoding: 'utf8' });
  assert(readCheck.status === 0, `new conversation jarvis_records_read failed: ${readCheck.stderr}`);
  summary.checks.push('new conversation jarvis_records_read reflects stored state (0 reminders, 1 parked decision)');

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
console.log(`records writes walk (465): pass (${evidence})`);
