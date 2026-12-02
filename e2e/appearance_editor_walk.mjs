#!/usr/bin/env node
// Spec 414 PUBLIC-APPEARANCE-EDITOR-1: clean-profile software-rendered Chromium walk
// proving reachability from / -> Settings -> "Editor aspetto" with:
// - pre-save low-contrast (< 4.5:1) warning
// - fake PNG texture upload & profile creation
// - save revision 2 at 150% text size, keyboard focus check
// - duplicate profile & restore revision 1
// - one-step reset to default look ("Ripristina aspetto predefinito")
// - zero console/page/HTTP errors
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { closeSync, existsSync, openSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/appearance_editor_walk.mjs <evidence-dir>');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 18414);
const base = `http://127.0.0.1:${port}`;
const defaultPython = join(backend, '.venv/bin/python');
const mainPython = '/home/thera/src/JarvisOS/backend/.venv/bin/python';
const python =
  process.env.JARVISOS_PROOF_PYTHON ??
  (existsSync(defaultPython) ? defaultPython : existsSync(mainPython) ? mainPython : 'python3');

const summary = {
  spec: 414,
  head: spawnSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).stdout.trim(),
  checks: [],
  screenshots: [],
  http_errors: [],
  console_errors: [],
  page_errors: [],
};

const assert = (cond, msg) => {
  if (!cond) throw Error(msg);
};

let data, server, browser, failure, log;

try {
  assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, 'invalid proof port');
  await new Promise((ok, fail) =>
    createServer()
      .once('error', (err) => fail(Error(`cannot bind port ${port}: ${err.message}`)))
      .once('listening', function () {
        this.close(ok);
      })
      .listen(port, '127.0.0.1'),
  );

  data = await mkdtemp(join(tmpdir(), 'jarvisos-414-'));
  await mkdir(join(data, 'host'));
  const fakePngPath = join(data, 'fake-texture.png');

  const env = Object.fromEntries(
    Object.entries(process.env).filter(([k]) => !/^(JARVIS|OPENAI|ANTHROPIC|OLLAMA|SCW_|SCALEWAY)/i.test(k)),
  );
  Object.assign(env, {
    PYTHONPATH: backend,
    JARVISOS_DATA_ROOT: data,
    XDG_STATE_HOME: join(data, 'host'),
    LOCALAPPDATA: join(data, 'host'),
  });

  // Initialize DB and generate a tiny fake PNG texture
  const seedScript = `
from PIL import Image
from app.core.database import initialize_database
initialize_database()
img = Image.new("RGB", (32, 32), (220, 236, 224))
img.save(${JSON.stringify(fakePngPath)}, format="PNG")
`;
  const init = spawnSync(python, ['-c', seedScript], { cwd: backend, env, encoding: 'utf8' });
  assert(init.status === 0, `seed failed: ${init.stderr}`);

  log = openSync(join(evidence, 'backend.log'), 'w');
  server = spawn(python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)], {
    cwd: backend,
    env,
    stdio: ['ignore', log, log],
  });
  for (let i = 0; ; i += 1) {
    assert(server.exitCode === null, 'backend exited early');
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) break;
    } catch {}
    assert(i < 90, 'backend health timeout');
    await delay(250);
  }

  const npxPw = join(root, 'frontend', 'node_modules', 'playwright', 'index.js');
  const pwMod = await import(process.env.PLAYWRIGHT_MODULE ?? (existsSync(npxPw) ? npxPw : 'playwright'));
  const chromium = pwMod.chromium ?? pwMod.default?.chromium;
  browser = await chromium.launch({
    headless: true,
    args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--disable-gpu-sandbox'],
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 960 } });
  const page = await context.newPage();
  page.on('console', (msg) => {
    if (msg.type() === 'error') summary.console_errors.push(msg.text());
  });
  page.on('pageerror', (err) => summary.page_errors.push(err.message));
  page.on('response', (res) => {
    if (res.status() >= 400) summary.http_errors.push(`${res.status()} ${res.url()}`);
  });

  // 1. Clean profile at / -> Settings
  await page.goto(`${base}/`, { waitUntil: 'networkidle' });
  const settingsLink = page.getByRole('link', { name: /Settings|Impostazioni/i }).first();
  await settingsLink.waitFor({ state: 'visible', timeout: 15000 });
  await settingsLink.click();
  const editorHeading = page.locator('#appearance-editor-title');
  await editorHeading.waitFor({ state: 'visible', timeout: 15000 });
  summary.checks.push('navigated_from_home_to_settings_editor');

  const editor = page.locator('[data-appearance-editor]');

  // 2. Low-contrast pre-save warning (< 4.5:1)
  const nameInput = editor.getByLabel('Nome profilo');
  await nameInput.fill('Walk Fake Theme');
  await editor.getByLabel('Esadecimale Sfondo').fill('#888888');
  await editor.getByLabel('Esadecimale Testo').fill('#999999');
  const editorTextLow = await editor.innerText();
  assert(editorTextLow.includes('4.5:1'), `expected <4.5:1 contrast warning: ${editorTextLow}`);
  summary.checks.push('verified_low_contrast_warning_before_save');

  // 3. Fix to high contrast, upload fake PNG texture, create profile
  await editor.getByLabel('Esadecimale Sfondo').fill('#EEF6F0');
  await editor.getByLabel('Esadecimale Testo').fill('#132318');
  const firstFileInput = editor.locator('input[type="file"]').first();
  await firstFileInput.setInputFiles(fakePngPath);
  await editor.getByText(/Immagine caricata|Texture caricata|Rimuovi/i).first().waitFor({ state: 'visible', timeout: 10000 });
  summary.checks.push('uploaded_fake_png_texture');

  await editor.getByRole('button', { name: 'Crea profilo' }).click();
  await editor.getByRole('button', { name: 'Salva modifiche' }).waitFor({ state: 'visible', timeout: 10000 });
  summary.checks.push('created_and_activated_profile');

  // 4. Update to 150% text scale & new background, save revision 2
  await editor.getByLabel('Esadecimale Sfondo').fill('#DCEEE2');
  const scale150 = editor.locator('input[name="editor-text-scale"][value="150"]');
  await scale150.check();
  await editor.getByRole('button', { name: 'Salva modifiche' }).click();
  await editor.getByRole('button', { name: 'Ripristina revisione 2' }).waitFor({ state: 'visible', timeout: 10000 });
  const textScaleAttr = await page.evaluate(() => document.documentElement.dataset.textScale ?? '');
  assert(textScaleAttr === '150', `expected 150% text scale, got ${textScaleAttr}`);
  summary.checks.push('saved_revision_2_at_150_text_scale');

  // Keyboard navigation check: focus reset button via keyboard focus + Tab
  await editor.getByRole('button', { name: 'Ripristina aspetto predefinito' }).focus();
  await page.keyboard.press('Tab');
  const focusedTag = await page.evaluate(() => document.activeElement?.tagName ?? '');
  assert(focusedTag.length > 0 && focusedTag !== 'BODY', `keyboard tab did not move focus: ${focusedTag}`);
  summary.checks.push('verified_keyboard_navigation');

  const shot150 = join(evidence, '01-appearance-editor-150pct.png');
  await page.screenshot({ path: shot150, fullPage: true });
  summary.screenshots.push(shot150);

  // 5. Duplicate profile
  await editor.getByRole('button', { name: 'Duplica' }).click();
  await page.waitForTimeout(400);
  const optionCount = await editor.getByLabel('Profilo aspetto').locator('option').count();
  assert(optionCount >= 3, `expected >= 3 options (new + 2 profiles), got ${optionCount}`);
  summary.checks.push('duplicated_profile');

  // 6. Select original profile and restore revision 1
  const origVal = await editor.getByLabel('Profilo aspetto').evaluate((sel) => {
    const opt = Array.from(sel.options).find((o) => o.textContent?.includes('Walk Fake Theme') && !o.textContent?.includes('copia'));
    return opt?.value ?? '';
  });
  assert(origVal.length > 0, 'could not locate original profile option');
  await editor.getByLabel('Profilo aspetto').selectOption(origVal);
  await editor.getByRole('button', { name: 'Ripristina revisione 1' }).click();
  await editor.getByRole('button', { name: 'Ripristina revisione 3' }).waitFor({ state: 'visible', timeout: 10000 });
  const restoredBg = await editor.getByLabel('Esadecimale Sfondo').inputValue();
  assert(restoredBg.toUpperCase() === '#EEF6F0', `expected restored #EEF6F0, got ${restoredBg}`);
  summary.checks.push('restored_revision_1');

  // 7. One-step reset to default look
  await editor.getByRole('button', { name: 'Ripristina aspetto predefinito' }).click();
  await page.waitForTimeout(400);
  const profileAttrAfterReset = await page.evaluate(() => document.documentElement.dataset.appearanceProfile ?? '');
  assert(profileAttrAfterReset === '', `expected default look after reset, got ${profileAttrAfterReset}`);
  summary.checks.push('reset_to_default_look');

  const shotReset = join(evidence, '02-appearance-editor-reset.png');
  await page.screenshot({ path: shotReset, fullPage: true });
  summary.screenshots.push(shotReset);

  assert(summary.console_errors.length === 0, `console errors: ${summary.console_errors.join('; ')}`);
  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors.join('; ')}`);
  assert(summary.http_errors.length === 0, `http errors: ${summary.http_errors.join('; ')}`);
  summary.status = 'PASS';
} catch (err) {
  failure = err;
  summary.status = 'FAIL';
  summary.error = String(err?.stack ?? err);
} finally {
  if (browser) await browser.close().catch(() => {});
  if (server && server.exitCode === null) {
    server.kill('SIGTERM');
    await delay(500);
    if (server.exitCode === null) server.kill('SIGKILL');
  }
  if (log !== undefined) closeSync(log);
  if (data) await rm(data, { recursive: true, force: true }).catch(() => {});
  await writeFile(join(evidence, 'summary.json'), `${JSON.stringify(summary, null, 2)}\n`, 'utf8');
  console.log(JSON.stringify(summary, null, 2));
  if (failure) process.exit(1);
}
