#!/usr/bin/env node
// Spec 482 WEATHER-FETCH-1: clean-profile browser walk from / into Design -> Process -> Environment,
// saving a site, performing a real public weather fetch, and verifying the profile and provenance.
import { cp, mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { openSync, closeSync, existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/environment_weather_fetch_walk.mjs <evidence-dir> [<data-root-copy>]');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8482);
const base = `http://127.0.0.1:${port}`;
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, '.venv/bin/python');

const summary = {
  spec: '482',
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

  data = await mkdtemp(join(tmpdir(), 'jarvisos-482-walk-'));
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

  const init = spawnSync(
    python,
    ['-c', 'from app.core.bootstrap import initialize_storage; initialize_storage(seed_default=True)'],
    { cwd: backend, env, encoding: 'utf8' }
  );
  assert(init.status === 0, `isolated database initialization failed: ${init.error ?? init.stderr}`);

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
  const pwModule = existsSync(npxPw) ? npxPw : 'playwright';
  const playwright = await import(pwModule);
  const chromium = playwright.chromium ?? playwright.default?.chromium;
  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;

  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } });
  const page = await context.newPage();
  page.setDefaultTimeout(30000);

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

  // 1. Reach Design -> Process editor -> Environment from / via visible controls only
  await page.goto(base + '/', { waitUntil: 'networkidle' });
  await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Design', exact: true }).click();
  await page.locator('.guided-flow-bar').waitFor();
  await page.locator('.guided-flow-bar__new-btn').click();
  await page.locator('.guided-flow-bar__create-form input[type="text"]').first().fill('Weather Fetch Proof');
  const created = page.waitForResponse(r => r.request().method() === 'POST' && /\/engineering\/guided-questions$/.test(r.url()));
  await page.getByRole('button', { name: 'Crea domanda' }).click();
  const createdBody = await (await created).json();
  assert(Boolean(createdBody.workspace_id), 'guided question did not return workspace_id');
  await page.locator('.guided-flow-bar__question-card', { hasText: 'Weather Fetch Proof' }).click();
  const tools = page.getByRole('navigation', { name: 'Design tools' });
  if (!(await tools.getByRole('link', { name: 'Process editor', exact: true }).isVisible())) {
    await tools.getByText('More Design tools').click();
  }
  await tools.getByRole('link', { name: 'Process editor', exact: true }).click();
  await page.getByRole('heading', { name: 'Process workspace' }).waitFor();

  const envBtn = page.getByRole('button', { name: /Environment/i }).first();
  await envBtn.waitFor({ timeout: 15000 });
  await envBtn.click();

  const heading = page.getByRole('heading', { name: /Environment profiles/i });
  await heading.waitFor({ timeout: 15000 });
  const fetchHeading = page.getByRole('heading', { name: /Fetch real weather/i });
  await fetchHeading.waitFor({ timeout: 10000 });
  await shot('01-environment-panel.png');
  summary.checks.push('opened Environment panel from / via visible controls and found Fetch real weather card');

  // 2. Save a generic public coastal site and verify coordinates pre-fill in Fetch real weather
  const siteSection = page.locator('section.environment-card', { hasText: /^Site/ }).first();
  await siteSection.getByLabel(/Site name/i).fill('Public Reference Site');
  await siteSection.getByLabel(/Latitude/i).fill('43.3');
  await siteSection.getByLabel(/Longitude/i).fill('5.3');
  await siteSection.getByLabel(/Elevation/i).fill('10');
  await siteSection.getByRole('button', { name: /Save site/i }).click();
  await delay(600);

  const fetchSection = page.locator('section.environment-card', { hasText: /Fetch real weather/i }).first();
  const prefilledLat = await fetchSection.getByLabel(/Latitude/i).inputValue();
  const prefilledLon = await fetchSection.getByLabel(/Longitude/i).inputValue();
  assert(prefilledLat === '43.3' && prefilledLon === '5.3', `expected prefilled site coords 43.3/5.3, got ${prefilledLat}/${prefilledLon}`);
  summary.checks.push(`saved site and verified pre-filled coordinates (${prefilledLat}, ${prefilledLon})`);

  // 3. Perform a real public weather fetch (NASA POWER hourly, 3-day window in June 2023)
  await fetchSection.getByLabel(/^Source/i).selectOption('nasa_power_hourly');
  await fetchSection.getByLabel(/Start date/i).fill('2023-06-01');
  await fetchSection.getByLabel(/End date/i).fill('2023-06-03');
  await fetchSection.getByLabel(/Profile name/i).fill('Live NASA POWER 2023-06');
  await shot('02-before-fetch.png');

  const fetchRespPromise = page.waitForResponse(
    res => res.request().method() === 'POST' && res.url().includes('/environment/fetch'),
    { timeout: 60000 }
  );
  await fetchSection.getByRole('button', { name: /Fetch weather/i }).click();
  const fetchResp = await fetchRespPromise;
  assert(fetchResp.status() === 200, `real weather fetch failed with HTTP ${fetchResp.status()}: ${await fetchResp.text()}`);
  const fetchedProfile = await fetchResp.json();
  assert(fetchedProfile.provenance?.kind === 'fetch', `expected provenance.kind='fetch', got ${fetchedProfile.provenance?.kind}`);
  assert(fetchedProfile.provenance?.source === 'nasa_power_hourly', `unexpected source ${fetchedProfile.provenance?.source}`);
  assert(typeof fetchedProfile.provenance?.raw_sha256 === 'string' && fetchedProfile.provenance.raw_sha256.length === 64, 'missing raw_sha256');
  summary.fetched_profile = {
    digest: fetchedProfile.digest,
    name: fetchedProfile.name,
    source: fetchedProfile.provenance.source,
    grid_cell: fetchedProfile.provenance.grid_cell,
    downloaded_at: fetchedProfile.provenance.downloaded_at,
    raw_sha256: fetchedProfile.provenance.raw_sha256,
    channels: Object.keys(fetchedProfile.channels ?? {}),
  };

  // 4. Verify Provenance section renders source, version, grid cell, downloaded_at, raw SHA-256
  const provSection = page.locator('section.environment-prov');
  await provSection.waitFor({ timeout: 10000 });
  const provText = await provSection.innerText();
  assert(provText.includes('NASA POWER'), `Provenance missing NASA POWER: ${provText}`);
  assert(provText.includes('Grid cell'), `Provenance missing Grid cell: ${provText}`);
  assert(provText.includes('43.500,5.000'), `Provenance missing rounded grid cell 43.500,5.000: ${provText}`);
  assert(provText.includes('Downloaded at'), `Provenance missing Downloaded at: ${provText}`);
  assert(provText.includes(fetchedProfile.provenance.raw_sha256), 'Provenance missing raw_sha256');
  await shot('03-fetched-profile-provenance.png');
  summary.checks.push('live NASA POWER fetch succeeded, selected new profile, and displayed source/grid/downloaded_at/raw_sha256 provenance');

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
console.log(`environment weather fetch walk (482): pass (${evidence})`);
