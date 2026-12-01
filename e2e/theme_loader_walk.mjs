#!/usr/bin/env node
// Spec 408 PUBLIC-THEME-LOADER-1: clean-profile software-rendered Chromium walk for text scaling,
// opt-in fake local theme loading, PresenceSlot states/fallback, and zero console/page/HTTP errors.
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { closeSync, existsSync, openSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/theme_loader_walk.mjs <evidence-dir>');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const fakeThemeDir = join(backend, 'tests', 'fixtures', 'fake_theme');
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8408);
const base = `http://127.0.0.1:${port}`;
const defaultPython = existsSync(join(backend, '.venv/bin/python'))
  ? join(backend, '.venv/bin/python')
  : 'python3';
const python = process.env.JARVISOS_PROOF_PYTHON ?? defaultPython;

const summary = {
  spec: 408,
  head: spawnSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).stdout.trim(),
  data_root: 'fresh temporary data root',
  checks: [],
  screenshots: [],
  requests: [],
  http_errors: [],
  console_errors: [],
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
      .once('error', (error) => fail(Error(`cannot bind proof port ${port}: ${error.message}`)))
      .once('listening', function () { this.close(ok); })
      .listen(port, '127.0.0.1')
  );

  data = await mkdtemp(join(tmpdir(), 'jarvisos-408-'));
  await mkdir(join(data, 'host'));

  const env = Object.fromEntries(
    Object.entries(process.env).filter(([key]) => !/^(JARVIS|OPENAI|ANTHROPIC|OLLAMA|SCW_|SCALEWAY)/i.test(key))
  );
  Object.assign(env, {
    PYTHONPATH: backend,
    JARVISOS_DATA_ROOT: data,
    JARVISOS_THEME_DIR: fakeThemeDir,
    XDG_STATE_HOME: join(data, 'host'),
    LOCALAPPDATA: join(data, 'host'),
  });

  const init = spawnSync(
    python,
    [
      '-c',
      'from app.core.database import initialize_database; from app.modules.workspaces.service import create_workspace, default_workspace_payload; initialize_database(); create_workspace(default_workspace_payload())',
    ],
    { cwd: backend, env, encoding: 'utf8' }
  );
  assert(init.status === 0, `isolated database initialization failed: ${init.error ?? init.stderr}`);

  log = openSync(join(evidence, 'backend.log'), 'w');
  server = spawn(
    python,
    ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)],
    { cwd: backend, env, stdio: ['ignore', log, log] }
  );
  for (let i = 0; ; i += 1) {
    assert(server.exitCode === null, 'backend exited; see backend.log');
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {}
    assert(i < 120, 'backend did not become healthy');
    await delay(500);
  }

  const npxPw = join(root, 'frontend', 'node_modules', 'playwright', 'index.js');
  const pwModule = process.env.PLAYWRIGHT_MODULE ?? (existsSync(npxPw) ? npxPw : 'playwright');
  const playwright = await import(pwModule);
  const chromium = playwright.chromium ?? playwright.default?.chromium;
  browser = await chromium.launch({
    headless: true,
    args: ['--disable-gpu', '--use-gl=angle', '--use-angle=swiftshader'],
  });
  summary.browser = `chromium ${browser.version()}`;

  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  let allowSimulatedThreadError = false;
  page.on('pageerror', (error) => summary.page_errors.push(String(error)));
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      const text = msg.text();
      if (allowSimulatedThreadError && text.includes('status of 500')) return;
      summary.console_errors.push(text);
    }
  });
  page.on('request', (request) => summary.requests.push(`${request.method()} ${new URL(request.url()).pathname}`));
  page.on('response', (response) => {
    if (response.status() >= 400) {
      const path = new URL(response.url()).pathname;
      if (allowSimulatedThreadError && response.status() === 500 && path.startsWith('/ai/threads')) return;
      summary.http_errors.push(`${response.status()} ${path}`);
    }
  });
  await context.route('**/*', (route) =>
    new URL(route.request().url()).origin === base ? route.continue() : route.abort()
  );

  const shot = async (name) => {
    await page.screenshot({ path: join(evidence, name), fullPage: true });
    summary.screenshots.push(name);
  };

  await page.goto(`${base}/`, { waitUntil: 'networkidle' });
  const createBtn = page.getByRole('button', { name: 'Create workspace', exact: true });
  if (await createBtn.isVisible()) {
    await page.getByLabel('Workspace name').fill('Theme Proof');
    await createBtn.click();
  }

  await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Settings', exact: true }).click();
  const appearanceTab = page.getByRole('tab', { name: 'Appearance', exact: true }).or(
    page.getByRole('button', { name: 'Appearance', exact: true })
  ).first();
  if (await appearanceTab.isVisible()) await appearanceTab.click();
  await page.getByText('Dimensione testo', { exact: true }).waitFor();
  await page.getByText('Tema locale', { exact: true }).waitFor();

  // Verify default look is active initially
  const initialState = await page.evaluate(() => ({
    extLinks: document.querySelectorAll('link[data-jarvis-external-theme="1"]').length,
    textScale: document.documentElement.dataset.textScale,
    rootFontSize: getComputedStyle(document.documentElement).fontSize,
    hasBubuImg: Boolean(document.querySelector('#bubu-launcher img[src*="/mascots/bubu/"]')),
    hasFakePresence: Boolean(document.querySelector('#bubu-launcher [data-fake-presence="1"]')),
  }));
  assert(initialState.extLinks === 0, 'default look must not inject external theme links');
  assert(initialState.textScale === '100', `expected initial textScale 100, got ${initialState.textScale}`);
  assert(initialState.rootFontSize === '16px', `expected 16px root fontSize at 100%, got ${initialState.rootFontSize}`);
  assert(initialState.hasBubuImg && !initialState.hasFakePresence, 'default Bubu img must be active initially');
  await shot('01-default-1440-100pct.png');
  summary.checks.push('initial default look and Bubu verified at 1440px (100%)');

  // Verify text scaling at 1440px and 1700x1060 across 100%, 125%, and 150%
  const checkScale = async (pct, expectedPx, viewportLabel) => {
    await page.locator('label.settings-choice', { hasText: `${pct}%` }).click();
    const measured = await page.evaluate(() => ({
      textScale: document.documentElement.dataset.textScale,
      cssVar: getComputedStyle(document.documentElement).getPropertyValue('--jarvis-text-scale').trim(),
      rootFontSize: getComputedStyle(document.documentElement).fontSize,
    }));
    assert(measured.textScale === String(pct), `${viewportLabel}: expected data-text-scale=${pct}, got ${measured.textScale}`);
    assert(measured.rootFontSize === expectedPx, `${viewportLabel}: expected root font-size ${expectedPx}, got ${measured.rootFontSize}`);
  };

  await checkScale(125, '20px', '1440x900');
  await page.reload({ waitUntil: 'networkidle' });
  const persisted125 = await page.evaluate(() => getComputedStyle(document.documentElement).fontSize);
  assert(persisted125 === '20px', `125% did not persist across reload (${persisted125})`);
  await shot('02-scale-1440-125pct.png');

  await checkScale(150, '24px', '1440x900');
  await shot('03-scale-1440-150pct.png');
  summary.checks.push('text scaling 100%, 125% (persisted), 150% verified at 1440px');

  await page.setViewportSize({ width: 1700, height: 1060 });
  await checkScale(100, '16px', '1700x1060');
  await checkScale(125, '20px', '1700x1060');
  await checkScale(150, '24px', '1700x1060');
  await checkScale(100, '16px', '1700x1060');
  summary.checks.push('text scaling 100%, 125%, 150% verified at 1700x1060');

  // Toggle custom fake theme ON
  await page.locator('label.settings-choice', { hasText: 'Synthetic Test Theme' }).click();
  await page.waitForFunction(() => {
    const link = document.querySelector('link[data-jarvis-external-theme="1"]');
    const activeToken = getComputedStyle(document.documentElement).getPropertyValue('--jarvis-fake-theme-active').trim();
    const presence = document.querySelector('#bubu-launcher [data-fake-presence="1"]');
    return Boolean(link && activeToken === '1' && presence);
  });
  const idlePresence = await page.locator('#bubu-launcher [data-fake-presence="1"]').getAttribute('data-presence-state');
  assert(idlePresence === 'idle', `expected initial presence state idle, got ${idlePresence}`);
  await shot('04-fake-theme-1700.png');

  // Open bubble with NO run -> presence must stay idle (not answering)
  await page.locator('#bubu-launcher').click();
  await page.locator('#bubu-bubble').waitFor();
  const bubbleIdlePresence = await page.locator('#bubu-launcher [data-fake-presence="1"]').getAttribute('data-presence-state');
  assert(bubbleIdlePresence === 'idle', `expected idle presence state when bubble opens without a run, got ${bubbleIdlePresence}`);

  // Submit a prompt that succeeds -> thinking -> answering, then close bubble -> idle
  const threadSuccessHandler = async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    await delay(400);
    await route.continue();
  };
  await page.route('**/ai/threads**', threadSuccessHandler);
  await page.locator('#bubu-bubble .bubu-bubble__input').fill('presence success check');
  await page.locator('#bubu-bubble .bubu-bubble__input').press('Enter');
  await page.waitForFunction(
    () => document.querySelector('#bubu-launcher [data-fake-presence="1"]')?.getAttribute('data-presence-state') === 'thinking'
  );
  await page.waitForFunction(
    () => document.querySelector('#bubu-launcher [data-fake-presence="1"]')?.getAttribute('data-presence-state') === 'answering'
  );
  await page.unroute('**/ai/threads**', threadSuccessHandler);
  await page.locator('#bubu-bubble').getByRole('button', { name: 'Close' }).click();
  await page.waitForFunction(
    () => document.querySelector('#bubu-launcher [data-fake-presence="1"]')?.getAttribute('data-presence-state') === 'idle'
  );

  // Re-open bubble (still idle), submit a prompt that fails (500) -> thinking -> error, then close & reload -> idle
  await page.locator('#bubu-launcher').click();
  await page.locator('#bubu-bubble').waitFor();
  const reopenIdlePresence = await page.locator('#bubu-launcher [data-fake-presence="1"]').getAttribute('data-presence-state');
  assert(reopenIdlePresence === 'idle', `expected idle presence state on re-open, got ${reopenIdlePresence}`);

  allowSimulatedThreadError = true;
  const threadFailHandler = async (route) => {
    if (route.request().method() !== 'POST') return route.continue();
    await delay(450);
    await route.fulfill({
      status: 500,
      contentType: 'application/json',
      body: JSON.stringify({ detail: 'Simulated presence error check' })
    });
  };
  await page.route('**/ai/threads**', threadFailHandler);
  await page.locator('#bubu-bubble .bubu-bubble__input').fill('presence state check');
  await page.locator('#bubu-bubble .bubu-bubble__input').press('Enter');
  await page.waitForFunction(
    () => document.querySelector('#bubu-launcher [data-fake-presence="1"]')?.getAttribute('data-presence-state') === 'thinking'
  );
  await page.waitForFunction(
    () => document.querySelector('#bubu-launcher [data-fake-presence="1"]')?.getAttribute('data-presence-state') === 'error'
  );
  await page.unroute('**/ai/threads**', threadFailHandler);
  allowSimulatedThreadError = false;
  await page.locator('#bubu-bubble').getByRole('button', { name: 'Close' }).click();

  // Reload with custom theme active and verify persistence + idle state
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForFunction(
    () => document.querySelector('#bubu-launcher [data-fake-presence="1"]')?.getAttribute('data-presence-state') === 'idle'
  );
  summary.checks.push('fake theme stylesheet and PresenceSlot mounted, stayed idle on bubble open, transitioned idle -> thinking -> answering -> idle and idle -> thinking -> error -> idle, and persisted across reload');

  // Toggle back to default and verify Bubu returns cleanly
  await page.locator('label.settings-choice', { hasText: 'Predefinito' }).click();
  await page.waitForFunction(() => {
    const links = document.querySelectorAll('link[data-jarvis-external-theme="1"]').length;
    const bubuImg = document.querySelector('#bubu-launcher img[src*="/mascots/bubu/"]');
    const fakePresence = document.querySelector('#bubu-launcher [data-fake-presence="1"]');
    return links === 0 && Boolean(bubuImg) && !fakePresence;
  });
  await shot('05-restored-default-1700.png');
  summary.checks.push('toggling back to Predefinito removed external stylesheet and restored default Bubu');

  // Re-enable custom theme, then simulate a broken presence module on reload and verify
  // BOTH default look (stylesheet removed, mode reset to default) AND Bubu fallback
  await page.locator('label.settings-choice', { hasText: 'Synthetic Test Theme' }).click();
  await page.waitForFunction(() => Boolean(document.querySelector('link[data-jarvis-external-theme="1"]')));
  const brokenPresenceHandler = async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'text/javascript',
      headers: { 'X-Content-Type-Options': 'nosniff' },
      body: 'export function mountPresence() { throw new Error("simulated broken presence module"); }\n'
    });
  };
  await page.route('**/system/theme/assets/presence.mjs', brokenPresenceHandler);
  await page.reload({ waitUntil: 'networkidle' });
  await page.waitForFunction(() => {
    const links = document.querySelectorAll('link[data-jarvis-external-theme="1"]').length;
    const bubuImg = document.querySelector('#bubu-launcher img[src*="/mascots/bubu/"]');
    const fakePresence = document.querySelector('#bubu-launcher [data-fake-presence="1"]');
    const storedMode = window.localStorage.getItem('jarvisos:theme-mode:v1');
    return links === 0 && Boolean(bubuImg) && !fakePresence && storedMode === 'default';
  });
  await page.unroute('**/system/theme/assets/presence.mjs', brokenPresenceHandler);
  summary.checks.push('broken presence module removed custom stylesheet, reset mode to default, and restored Bubu with zero uncaught page errors');

  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join('; ')}`);
  assert(summary.console_errors.length === 0, `console errors: ${summary.console_errors.join('; ')}`);
  assert(summary.http_errors.length === 0, `HTTP errors: ${summary.http_errors.join('; ')}`);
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
console.log(`theme loader walk: pass (${evidence})`);
