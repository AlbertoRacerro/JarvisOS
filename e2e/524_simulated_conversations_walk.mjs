#!/usr/bin/env node
// Spec 524: clean-profile browser walk for the simulated conversations viewer and human feedback.
// Executed by coordinator after backend integration (requires migration 0053 + workspace-scoped routes).
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { openSync, closeSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/524_simulated_conversations_walk.mjs <evidence-dir>');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8524);
const base = `http://127.0.0.1:${port}`;
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, '.venv/bin/python');
const summary = {
  spec: 524,
  head: spawnSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).stdout.trim(),
  data_root: 'fresh temporary data root',
  checks: [],
  screenshots: [],
  requests: [],
  bad_responses: [],
  expected_failures: [],
  page_errors: [],
};
const assert = (condition, message) => { if (!condition) throw Error(message); };

let data;
let server;
let browser;
let failure;
let log;

try {
  assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, 'invalid proof port');
  await new Promise((ok, fail) =>
    createServer()
      .once('error', error => fail(Error(`cannot bind proof port ${port}: ${error.message}`)))
      .once('listening', function () { this.close(ok); })
      .listen(port, '127.0.0.1')
  );

  data = await mkdtemp(join(tmpdir(), 'jarvisos-524-'));
  await mkdir(join(data, 'host'));

  // Do not inherit provider, pack, runtime, vault or data-root configuration from the host.
  const env = Object.fromEntries(
    Object.entries(process.env).filter(([key]) => !/^(JARVIS|OPENAI|ANTHROPIC|OLLAMA|SCW_|SCALEWAY)/i.test(key))
  );
  Object.assign(env, {
    PYTHONPATH: backend,
    JARVISOS_DATA_ROOT: data,
    XDG_STATE_HOME: join(data, 'host'),
    LOCALAPPDATA: join(data, 'host'),
  });

  const initScript = [
    'import json',
    'from app.core.database import initialize_database',
    'from app.modules.workspaces.service import create_workspace, default_workspace_payload',
    'initialize_database()',
    'ws = create_workspace(default_workspace_payload())',
    'print(json.dumps({"workspace_id": ws.id}))',
  ].join('\n');
  const init = spawnSync(python, ['-c', initScript], { cwd: backend, env, encoding: 'utf8' });
  assert(init.status === 0, `isolated database initialization failed: ${init.error ?? init.stderr}`);
  const { workspace_id: workspaceId } = JSON.parse(init.stdout.trim().split('\n').pop());
  assert(typeof workspaceId === 'string' && workspaceId.length > 0, 'workspace_id missing');

  log = openSync(join(evidence, 'backend.log'), 'w');
  server = spawn(
    python,
    ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)],
    { cwd: backend, env, stdio: ['ignore', log, log] }
  );
  for (;;) {
    assert(server.exitCode === null, 'backend exited; see backend.log');
    try { if ((await fetch(`${base}/health`)).ok) break; } catch {}
    await delay(500);
  }

  // Seed one isolated simulated conversation with zero real ai_threads.
  const seedResponse = await fetch(`${base}/ai/simulated-conversations`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      external_id: 'walk-524-sim-1',
      workspace_id: workspaceId,
      title: 'Verifica simulata illuminazione ufficio',
      subject: 'illuminazione-ufficio',
      branch_ref: 'sim/walk-524',
      model_id: 'local:test-assistant',
      simulator_model: 'local:test-supervisor',
      status: 'completed',
      turns: [
        {
          turn_index: 0,
          speaker: 'supervisor_sim',
          content: 'Descrivi il piano di illuminazione per un ufficio sintetico.',
        },
        {
          turn_index: 1,
          speaker: 'assistant',
          content: 'Il piano di illuminazione rispetta i livelli target sul caso sintetico.',
          elapsed_ms: 1450,
          input_tokens: 320,
          output_tokens: 180,
          tokens_per_second: 42.5,
          tools_used: [
            'read_spec',
            { name: 'search_records' },
            { tool: 'calc_balance' },
            { id: 'check_unit' },
          ],
          raw_usage: { prompt_tokens: 320, completion_tokens: 180 },
        },
      ],
    }),
  });
  if (!seedResponse.ok) {
    throw Error(`seed import failed: ${seedResponse.status} ${await seedResponse.text()}`);
  }
  const seeded = await seedResponse.json();
  summary.seeded_conversation_id = seeded.id;
  summary.workspace_id = workspaceId;

  const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? 'playwright');
  browser = await playwright.chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({
    viewport: { width: 1600, height: 1000 },
    locale: 'it-IT',
    timezoneId: 'UTC',
  });
  const page = await context.newPage();
  const expectedFailureUrls = new Set();
  page.on('pageerror', error => summary.page_errors.push(String(error)));
  page.on('request', request => {
    const url = new URL(request.url());
    summary.requests.push(`${request.method()} ${url.pathname}${url.search}`);
  });
  page.on('response', response => {
    if (response.status() >= 500) {
      const line = `${response.status()} ${response.url()}`;
      if (expectedFailureUrls.has(response.url())) summary.expected_failures.push(line);
      else summary.bad_responses.push(line);
    }
  });
  await context.route('**/*', route => new URL(route.request().url()).origin === base ? route.continue() : route.abort());

  const shot = async name => {
    await page.screenshot({ path: join(evidence, name), fullPage: true });
    summary.screenshots.push(name);
  };

  const jarvis = page.getByRole('complementary', { name: 'Jarvis' });
  const openJarvisSidecar = async () => {
    const openBtn = page.getByRole('button', { name: /open jarvis/i });
    await openBtn.or(jarvis).waitFor();
    if (await jarvis.isVisible()) return;
    await openBtn.click();
    const bubble = page.getByRole('dialog', { name: 'Jarvis' });
    await bubble.or(jarvis).waitFor();
    const expandBtn = bubble.getByRole('button', { name: 'Expand' });
    if (await expandBtn.isVisible()) {
      await expandBtn.click();
    }
    await jarvis.waitFor();
  };

  // Open app at / and open Jarvis sidecar via visible control (Bubu launcher + Expand).
  await page.goto(`${base}/`, { waitUntil: 'domcontentloaded' });
  await openJarvisSidecar();

  // History dropdown is visible even with 0 real threads, shows explicit simulations heading + Simulazione badge, and filters via search.
  const history = jarvis.locator('details.jarvis-sidecar__history');
  await history.locator('summary').click();
  const simHeading = history.getByTestId('sim-history-heading');
  await simHeading.waitFor();
  assert(((await simHeading.textContent()) ?? '').trim() === 'Simulazioni (sola lettura)', 'missing explicit simulations history heading');
  const searchInput = history.getByRole('searchbox', { name: 'Cerca nelle conversazioni' });
  await searchInput.waitFor();
  await searchInput.fill('illuminazione-ufficio');
  const simRow = history.getByRole('button', { name: /Verifica simulata illuminazione ufficio/i });
  await simRow.waitFor();
  const badgeText = await simRow.locator('.jarvis-sim-badge').first().innerText();
  assert(badgeText.trim() === 'Simulazione', `expected Simulazione badge, got ${JSON.stringify(badgeText)}`);
  await shot('01-history-badge-search.png');
  summary.checks.push('history shows simulations heading, Simulazione badge, and matches search with zero real threads');

  // Open simulated transcript.
  await simRow.click();
  const banner = jarvis.getByTestId('sim-readonly-banner');
  await banner.waitFor();
  await banner.getByText(/illuminazione-ufficio/).waitFor();
  const bannerText = await banner.innerText();
  assert(bannerText.includes('Conversazione simulata dal supervisor — sola lettura'), 'missing read-only banner');
  assert(bannerText.includes('illuminazione-ufficio'), 'missing subject in banner');
  assert(bannerText.includes('sim/walk-524'), 'missing branch in banner');
  assert(bannerText.includes('local:test-assistant'), 'missing model in banner');
  assert(bannerText.includes('local:test-supervisor'), 'missing simulator model in banner');
  assert(bannerText.includes('stato: completed'), 'missing status in banner');
  assert(bannerText.includes(`workspace: ${workspaceId}`), 'missing workspace scope in banner');

  // Selecting the same simulated conversation ID twice does not clear the transcript.
  await history.locator('summary').click();
  await simRow.click();
  await banner.waitFor();
  assert((await banner.innerText()).includes('illuminazione-ufficio'), 'reselecting same simulated ID cleared transcript');
  summary.checks.push('reselecting same simulated ID preserves transcript');

  // Both speaker labels and metrics/tools render cleanly without [object Object].
  const transcriptText = await jarvis.locator('.jarvis-sidecar__transcript').innerText();
  assert(transcriptText.includes('Supervisor (simulazione)'), 'missing Supervisor (simulazione) label');
  assert(transcriptText.includes('Jarvis (simulazione)'), 'missing Jarvis (simulazione) label');
  assert(transcriptText.includes('42.5 tok/s'), 'missing tokens_per_second');
  assert(transcriptText.includes('read_spec'), 'missing string tool');
  assert(transcriptText.includes('search_records'), 'missing object.name tool');
  assert(transcriptText.includes('calc_balance'), 'missing object.tool tool');
  assert(transcriptText.includes('check_unit'), 'missing object.id tool');
  assert(!transcriptText.includes('[object Object]'), 'rendered [object Object] for tool');

  // Live composer and mutation controls are absent while viewing simulated conversation.
  assert(await jarvis.locator('form.jarvis-sidecar__composer').count() === 0, 'live composer still visible');
  assert(await jarvis.getByTestId('jarvis-research-controls').count() === 0, 'research mutations still visible');
  await jarvis.getByRole('button', { name: 'Riduci a fumetto' }).click();
  const bubble = page.getByRole('dialog', { name: 'Jarvis' });
  await bubble.waitFor();
  assert(await bubble.getByRole('textbox', { name: 'Message to Jarvis' }).isDisabled(), 'Bubu shortcut still accepts live text');
  assert(await bubble.getByRole('button', { name: 'Send' }).isDisabled(), 'Bubu shortcut can submit while viewing simulation');
  await bubble.getByRole('button', { name: 'Expand' }).click();
  await jarvis.waitFor();
  await shot('02-transcript-readonly.png');
  summary.checks.push('read-only banner, both speaker labels, metrics, object-safe tools, composer and research controls absent, Bubu send disabled');

  // Save feedback on supervisor_sim turn (0), assistant turn (1), and overall.
  const turn0Note = 'Domanda chiara per la prova E2E.';
  const turn1Note = 'Risposta sintetica corretta con metriche.';
  const overallNote = 'Simulazione complessivamente valida.';

  const box0 = jarvis.getByTestId('sim-feedback-turn-0');
  await box0.locator('textarea').fill(turn0Note);
  await box0.getByRole('button', { name: 'Salva giudizio' }).click();
  await box0.getByText(turn0Note).waitFor();

  const box1 = jarvis.getByTestId('sim-feedback-turn-1');
  await box1.locator('textarea').fill(turn1Note);
  await box1.getByRole('button', { name: 'Salva giudizio' }).click();
  await box1.getByText(turn1Note).waitFor();

  const boxOverall = jarvis.getByTestId('sim-feedback-overall');
  await boxOverall.locator('textarea').fill(overallNote);
  await boxOverall.getByRole('button', { name: 'Salva giudizio' }).click();
  await boxOverall.getByText(overallNote).waitFor();
  await shot('03-feedback-saved.png');
  summary.checks.push('saved feedback on supervisor_sim turn, assistant turn, and overall');

  // Reload and reopen to verify persistence.
  await page.reload({ waitUntil: 'domcontentloaded' });
  await openJarvisSidecar();
  await jarvis.locator('details.jarvis-sidecar__history summary').click();
  await jarvis.locator('details.jarvis-sidecar__history').getByRole('button', { name: /Verifica simulata illuminazione ufficio/i }).click();
  await jarvis.getByTestId('sim-feedback-turn-0').getByText(turn0Note).waitFor();
  await jarvis.getByTestId('sim-feedback-turn-1').getByText(turn1Note).waitFor();
  await jarvis.getByTestId('sim-feedback-overall').getByText(overallNote).waitFor();
  await shot('04-feedback-reloaded.png');
  summary.checks.push('feedback persists after page reload');

  // A feedback failure after leaving the simulation must not appear in the live composer.
  let releaseFeedback;
  let feedbackArrived;
  const feedbackRequest = new Promise(resolve => { feedbackArrived = resolve; });
  const feedbackPath = url => url.pathname.endsWith(`/ai/simulated-conversations/${seeded.id}/feedback`);
  const holdFeedback = async route => {
    if (route.request().method() !== 'POST') return route.continue();
    feedbackArrived();
    await new Promise(resolve => { releaseFeedback = resolve; });
    expectedFailureUrls.add(route.request().url());
    await route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"test late failure"}' });
  };
  await context.route(feedbackPath, holdFeedback);
  const pendingNote = 'Giudizio in attesa durante la navigazione.';
  const pendingBox = jarvis.getByTestId('sim-feedback-overall');
  await pendingBox.locator('textarea').fill(pendingNote);
  await pendingBox.getByRole('button', { name: 'Salva giudizio' }).click();
  await feedbackRequest;
  await jarvis.getByRole('button', { name: 'Nuova conversazione' }).click();
  const feedbackResponse = page.waitForResponse(response => feedbackPath(new URL(response.url())) && response.status() === 503);
  releaseFeedback();
  await feedbackResponse;
  assert(await jarvis.locator('form.jarvis-sidecar__composer').count() === 1, 'live composer did not return');
  assert(await jarvis.getByText('Non riesco a salvare il giudizio del manutentore.').count() === 0, 'late feedback failure leaked into live chat');
  assert(await jarvis.locator('#jarvis-prompt').inputValue() === '', 'feedback draft leaked into live composer');
  await context.unroute(feedbackPath, holdFeedback);
  await jarvis.locator('details.jarvis-sidecar__history summary').click();
  await jarvis.locator('details.jarvis-sidecar__history').getByRole('button', { name: /Verifica simulata illuminazione ufficio/i }).click();
  await jarvis.getByTestId('sim-feedback-overall').getByText(overallNote).waitFor();
  assert(await jarvis.getByTestId('sim-feedback-overall').getByText(pendingNote).count() === 0, 'failed feedback appeared as saved');
  summary.checks.push('pending feedback failure after navigation stays out of live chat and does not create feedback');

  // Seed a real thread only after the zero-real-thread history check above.
  const longTitle = 'Conversazione con titolo lungo che deve restare interamente visibile nello storico anche quando supera novanta caratteri';
  const threadResponse = await fetch(`${base}/ai/threads`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ workspace_id: workspaceId, title: longTitle }),
  });
  assert(threadResponse.ok, `real thread seed failed: ${threadResponse.status}`);
  await page.reload({ waitUntil: 'domcontentloaded' });
  await openJarvisSidecar();
  const realHistory = jarvis.locator('details.jarvis-sidecar__history');
  await realHistory.locator('summary').click();
  const realRow = realHistory.getByRole('button', { name: longTitle });
  await realRow.waitFor();
  assert((await realRow.innerText()).includes(longTitle), 'history title was shortened');
  assert((await realRow.locator('span').first().boundingBox()).height > 20, 'long history title did not wrap');
  await shot('05-full-history-title.png');
  await realRow.click();

  // Delay a live submit failure, write a second draft, then select the simulation before the failure arrives.
  // The pending live request may settle, but its message and error belong only to the live thread.
  const responder = jarvis.getByRole('button', { name: 'Chi risponde' });
  await responder.click();
  await page.getByRole('menuitem', { name: /Risposte di prova, non AI/ }).click();
  let releaseLive;
  let liveArrived;
  const liveRequest = new Promise(resolve => { liveArrived = resolve; });
  const interactionPath = url => /\/ai\/threads\/[^/]+\/interactions$/.test(url.pathname);
  const holdLive = async route => {
    if (route.request().method() !== 'POST') return route.continue();
    liveArrived();
    await new Promise(resolve => { releaseLive = resolve; });
    expectedFailureUrls.add(route.request().url());
    await route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"test late failure"}' });
  };
  await context.route(interactionPath, holdLive);
  const failedPrompt = 'Prima domanda reale con errore tardivo.';
  const preservedDraft = 'Seconda domanda reale ancora in bozza.';
  await jarvis.locator('#jarvis-prompt').fill(failedPrompt);
  await jarvis.locator('button.jarvis-send').click();
  await liveRequest;
  await jarvis.locator('#jarvis-prompt').fill(preservedDraft);
  await realHistory.locator('summary').click();
  await realHistory.getByRole('button', { name: /Verifica simulata illuminazione ufficio/i }).click();
  const liveResponse = page.waitForResponse(response => interactionPath(new URL(response.url())) && response.status() === 503);
  releaseLive();
  await liveResponse;
  await jarvis.getByTestId('sim-readonly-banner').waitFor();
  assert(await jarvis.locator('.jarvis-sidecar__error').count() === 0, 'live error alert leaked into simulated transcript');
  assert(await jarvis.getByText(/Jarvis è occupato o si sta avviando/).count() === 0, 'live 503 failure message leaked into simulated transcript');
  assert(await jarvis.locator('form.jarvis-sidecar__composer').count() === 0, 'live draft leaked into simulated viewer');
  await context.unroute(interactionPath, holdLive);
  await realHistory.locator('summary').click();
  await realHistory.getByRole('button', { name: longTitle }).click();
  assert(await jarvis.locator('#jarvis-prompt').inputValue() === preservedDraft, 'late failure overwrote newer live draft');
  assert((await jarvis.innerText()).includes(failedPrompt), 'failed prompt was not retained for live retry');
  summary.checks.push('long history title wraps; late live failure after selecting simulation preserves newer live draft and retry');

  // Verify workspace_id query parameter was sent on detail and feedback calls.
  const expectedQuery = `workspace_id=${encodeURIComponent(workspaceId)}`;
  assert(
    summary.requests.some(line => line.startsWith(`GET /ai/simulated-conversations/${seeded.id}?`) && line.includes(expectedQuery)),
    'detail request missing workspace_id query param'
  );
  assert(
    summary.requests.some(line => line.startsWith(`POST /ai/simulated-conversations/${seeded.id}/feedback?`) && line.includes(expectedQuery)),
    'feedback request missing workspace_id query param'
  );
  summary.checks.push('workspace_id query passed on detail and feedback requests');

  const browserLiveMutations = summary.requests.filter(line => /^(POST|PUT|PATCH|DELETE) \/ai\/threads(?:\/|\?)/.test(line));
  assert(browserLiveMutations.length === 1 && /\/interactions\?/.test(browserLiveMutations[0]), `unexpected live thread mutations: ${browserLiveMutations.join('; ')}`);
  assert(summary.expected_failures.length === 2, `expected both held failures: ${summary.expected_failures.join('; ')}`);
  assert(summary.bad_responses.length === 0, `5xx responses: ${summary.bad_responses.join('; ')}`);
  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join('; ')}`);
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
console.log(`524 simulated conversations walk: pass (${evidence})`);
