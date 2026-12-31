#!/usr/bin/env node
// Clean-profile roadmap dependencies, cycle refusal, links, removal, and navigation walk against an isolated backend.
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { openSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/roadmap_dependencies_walk.mjs <evidence-dir>');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? 'playwright');
const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, '.venv/bin/python');
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8794);
const base = `http://127.0.0.1:${port}`;
if (!Number.isInteger(port) || port < 1 || port > 65535 || port === 8000) throw Error('Invalid proof port');

await new Promise((ok, fail) => {
  const probe = createServer()
    .once('error', (error) => fail(Error(`Cannot bind proof port ${port}: ${error.message}`)))
    .once('listening', () => probe.close(ok))
    .listen(port, '127.0.0.1');
});

const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });
const data = await mkdtemp(join(tmpdir(), 'jarvisos-701-roadmap-'));
await mkdir(join(data, 'host'));
const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: data,
  XDG_STATE_HOME: join(data, 'host'),
  LOCALAPPDATA: join(data, 'host')
};
const log = openSync(join(evidence, 'backend.log'), 'w');
const init = spawnSync(
  python,
  ['-c', 'from app.core.database import initialize_database\ninitialize_database()'],
  { cwd: backend, env, encoding: 'utf8' }
);
if (init.status !== 0) throw Error(`database initialization failed: ${init.stderr}`);

const server = spawn(
  python,
  ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)],
  { cwd: backend, env, stdio: ['ignore', log, log] }
);

const summary = {
  walk: 'roadmap_dependencies',
  head: spawnSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).stdout.trim(),
  steps: [],
  screenshots: [],
  calendar_library_requests: [],
  server_errors: [],
  errors: []
};

let browser;
let failure;
try {
  for (let i = 0; ; i++) {
    if (server.exitCode !== null) throw Error('backend exited');
    try {
      if ((await fetch(base + '/health')).ok) break;
    } catch {}
    if (i > 120) throw Error('backend timeout');
    await delay(500);
  }

  const post = async (path, body) => {
    const r = await fetch(base + path, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body)
    });
    if (!r.ok) throw Error(`${path}: ${r.status} ${await r.text()}`);
    return r.json();
  };

  const ws = await post('/workspaces', { name: 'Roadmap Proof', slug: 'roadmap-proof' });
  const alpha = await post('/development/roadmap/items', {
    workspace_id: ws.id,
    title: 'Alpha',
    item_type: 'Task',
    status: 'Planned',
    priority: 'Normal',
    created_by: 'operator'
  });
  const beta = await post('/development/roadmap/items', {
    workspace_id: ws.id,
    title: 'Beta',
    item_type: 'Task',
    status: 'Planned',
    priority: 'Normal',
    created_by: 'operator'
  });
  const requirement = await post(`/workspaces/${ws.id}/requirements`, {
    statement: 'Must hold pressure',
    status: 'active'
  });
  const parameter = await post(`/workspaces/${ws.id}/parameters`, {
    name: 'Vessel volume',
    symbol: 'V',
    value: '10',
    unit: 'L',
    value_status: 'accepted',
    status: 'accepted'
  });

  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  page.setDefaultTimeout(30000);
  page.on('pageerror', (e) => summary.errors.push(String(e)));
  page.on('response', (res) => {
    if (res.status() >= 500) summary.server_errors.push(`${res.status()} ${res.url()}`);
  });

  let checkingCalendarRequests = false;
  const libraryPathRe = /\/workspaces\/[^/]+\/(requirements|parameters|model-specs|simulation-runs|decisions|literature\/sources)/;
  page.on('request', (req) => {
    if (!checkingCalendarRequests) return;
    const pathname = new URL(req.url()).pathname;
    if (libraryPathRe.test(pathname)) summary.calendar_library_requests.push(pathname);
  });

  // Navigate from / through visible controls only.
  await page.goto(base + '/', { waitUntil: 'networkidle' });
  const picker = page.getByLabel('Project', { exact: true });
  if (await picker.count()) await picker.selectOption({ label: 'Roadmap Proof' });
  await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Development', exact: true }).click();
  await page.getByTestId('development-roadmap-timeline').waitFor();

  // Select Alpha and verify initial empty states.
  await page.getByRole('button', { name: /Alpha/ }).first().click();
  const detail = page.getByTestId('roadmap-item');
  const deps = detail.getByTestId('roadmap-dependencies');
  const links = detail.getByTestId('roadmap-links');
  await deps.getByText('empty', { exact: true }).waitFor();
  await links.getByText('empty', { exact: true }).waitFor();
  summary.steps.push('Opened Development Roadmap timeline and selected Alpha');

  // Add dependency: Alpha depends on Beta.
  await deps.getByLabel('Depends on').selectOption({ label: 'Beta' });
  await deps.getByRole('button', { name: 'Add dependency', exact: true }).click();
  await deps.getByRole('button', { name: 'Beta · Planned', exact: true }).waitFor();
  await deps.getByText('Waiting for unfinished dependencies.', { exact: true }).waitFor();
  const remainingDepOptions = await deps.getByLabel('Depends on').locator('option').allTextContents();
  if (remainingDepOptions.includes('Beta')) throw Error('Beta stayed in Depends on options after adding');
  await page.screenshot({ path: join(evidence, '01-dependency-added.png') });
  summary.screenshots.push('01-dependency-added.png');
  summary.steps.push('Added dependency Alpha -> Beta and verified waiting line');

  // Navigate to dependency by clicking it.
  await deps.getByRole('button', { name: 'Beta · Planned', exact: true }).click();
  await detail.locator(`strong`, { hasText: 'Beta' }).waitFor();
  await deps.getByText('empty', { exact: true }).waitFor();
  summary.steps.push('Navigated from Alpha to Beta by clicking dependency');

  // Cycle refusal: attempt Beta depends on Alpha.
  await deps.getByLabel('Depends on').selectOption({ label: 'Alpha' });
  await deps.getByRole('button', { name: 'Add dependency', exact: true }).click();
  const cycleAlert = deps.getByRole('alert');
  await cycleAlert.waitFor();
  const cycleText = (await cycleAlert.textContent()) ?? '';
  if (!cycleText.toLowerCase().includes('cycle')) throw Error(`Expected cycle refusal, got: ${cycleText}`);
  await deps.getByText('empty', { exact: true }).waitFor();
  await page.screenshot({ path: join(evidence, '02-cycle-refused.png') });
  summary.screenshots.push('02-cycle-refused.png');
  summary.steps.push('Verified backend cycle refusal next to Add dependency control');

  // Select Alpha again and add two links (requirement + parameter).
  await page.getByRole('button', { name: /Alpha/ }).first().click();
  await detail.locator(`strong`, { hasText: 'Alpha' }).waitFor();
  await links.getByLabel('Link type').selectOption('requirement');
  await links.getByLabel('Link target').selectOption({ label: 'Must hold pressure' });
  await links.getByRole('button', { name: 'Add link', exact: true }).click();
  await links.getByText('requirement · Must hold pressure', { exact: true }).waitFor();
  const remainingReqOptions = await links.getByLabel('Link target').locator('option').allTextContents();
  if (remainingReqOptions.includes('Must hold pressure')) throw Error('Linked requirement stayed in Link target options');

  await links.getByLabel('Link type').selectOption('parameter');
  await links.getByLabel('Link target').selectOption({ label: 'Vessel volume (V)' });
  await links.getByRole('button', { name: 'Add link', exact: true }).click();
  await links.getByText('parameter · Vessel volume (V)', { exact: true }).waitFor();

  const depsText = (await deps.textContent()) ?? '';
  const linksText = (await links.textContent()) ?? '';
  for (const rawId of [alpha.id, beta.id, requirement.id, parameter.id]) {
    if (depsText.includes(rawId) || linksText.includes(rawId)) throw Error(`Raw id leaked into UI: ${rawId}`);
  }
  await page.screenshot({ path: join(evidence, '03-links-added.png') });
  summary.screenshots.push('03-links-added.png');
  summary.steps.push('Added requirement and parameter links without exposing raw ids');

  // Remove links and dependency.
  await links.getByRole('button', { name: 'Remove link Must hold pressure' }).click();
  await links.getByText('requirement · Must hold pressure', { exact: true }).waitFor({ state: 'detached' });
  await links.getByText('parameter · Vessel volume (V)', { exact: true }).waitFor();
  await links.getByRole('button', { name: 'Remove link Vessel volume (V)' }).click();
  await links.getByText('empty', { exact: true }).waitFor();

  await deps.getByRole('button', { name: 'Remove dependency Beta' }).click();
  await deps.getByText('empty', { exact: true }).waitFor();
  await deps.getByText('Waiting for unfinished dependencies.', { exact: true }).waitFor({ state: 'detached' });
  await page.screenshot({ path: join(evidence, '04-removed.png') });
  summary.screenshots.push('04-removed.png');
  summary.steps.push('Removed links and dependency cleanly');

  // Verify Calendar navigation does not trigger full library loads.
  checkingCalendarRequests = true;
  await page.getByRole('navigation', { name: 'Roadmap views' }).getByRole('link', { name: 'Calendar', exact: true }).click();
  await page.getByTestId('development-roadmap-calendar').waitFor();
  await page.waitForLoadState('networkidle');
  checkingCalendarRequests = false;
  if (summary.calendar_library_requests.length) {
    throw Error(`Calendar loaded link-target libraries unnecessarily: ${summary.calendar_library_requests.join(', ')}`);
  }
  await page.screenshot({ path: join(evidence, '05-calendar.png') });
  summary.screenshots.push('05-calendar.png');
  summary.steps.push('Verified Calendar mode does not load full link-target libraries');

  if (summary.server_errors.length || summary.errors.length) {
    throw Error(`Unexpected errors: page=${summary.errors.length} server5xx=${summary.server_errors.length}`);
  }
} catch (error) {
  failure = error;
  summary.failure = String(error.stack ?? error);
} finally {
  summary.result = failure ? 'fail' : 'pass';
  await writeFile(join(evidence, 'evidence.json'), JSON.stringify(summary, null, 2) + '\n');
  await browser?.close();
  server.kill('SIGTERM');
  await delay(500);
  await rm(data, { recursive: true, force: true });
}
if (failure) throw failure;
console.log(`roadmap dependencies walk passed: ${evidence}`);
