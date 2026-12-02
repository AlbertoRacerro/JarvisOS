#!/usr/bin/env node
// Spec 411 VERSION-SCENARIO-ROBUSTNESS-1: clean-profile software-rendered Chromium walk
// proving reachability from / -> Design -> Versions fold -> "Robustezza sugli scenari"
// with fragile-winner warning banner, percentile table, and zero console/page/HTTP errors.
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { closeSync, existsSync, openSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/design_version_robustness_walk.mjs <evidence-dir>');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 18411);
const base = `http://127.0.0.1:${port}`;
const defaultPython = existsSync(join(backend, '.venv/bin/python'))
  ? join(backend, '.venv/bin/python')
  : '/home/thera/src/JarvisOS/backend/.venv/bin/python';
const python = process.env.JARVISOS_PROOF_PYTHON ?? (existsSync(defaultPython) ? defaultPython : 'python3');

const summary = {
  spec: 411,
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
      .once('listening', function () { this.close(ok); })
      .listen(port, '127.0.0.1')
  );

  data = await mkdtemp(join(tmpdir(), 'jarvisos-411-'));
  await mkdir(join(data, 'host'));

  const env = Object.fromEntries(
    Object.entries(process.env).filter(([k]) => !/^(JARVIS|OPENAI|ANTHROPIC|OLLAMA|SCW_|SCALEWAY)/i.test(k))
  );
  Object.assign(env, {
    PYTHONPATH: backend,
    JARVISOS_DATA_ROOT: data,
    XDG_STATE_HOME: join(data, 'host'),
    LOCALAPPDATA: join(data, 'host'),
  });

  // Seed a Design project with two versions and two SHA-256 verified dynamic scenarios each (fragile winner)
  const seedScript = `
import hashlib, json
from pathlib import Path
from app.core.database import initialize_database, open_sqlite_connection
from app.core.paths import build_paths
from app.modules.workspaces.service import create_workspace, default_workspace_payload
from app.modules.workspaces.design_versions import list_design_versions, create_design_version, VersionCreate

initialize_database()
ws = create_workspace(default_workspace_payload())
state = list_design_versions(ws.id)
v1_ws = state.versions[0].data_workspace_id
v2_state = create_design_version(ws.id, VersionCreate(label="Variant B (Robust)", expected_active_version_id=state.active_version_id))
v2_ws = [v for v in v2_state.versions if v.label == "Variant B (Robust)"][0].data_workspace_id

def write_run(ws_id, job_id, scenario_id, prod_val):
    d = build_paths().data_root / "process_dynamic" / ws_id / job_id
    d.mkdir(parents=True, exist_ok=True)
    manifest = {"scenario_id": scenario_id, "productivity": {"harvest_kg": prod_val * 10.0, "volumetric_kg_m3_day": prod_val, "areal_kg_m2_day": prod_val * 0.5}}
    m_bytes = json.dumps(manifest, sort_keys=True).encode()
    (d / "manifest.json").write_bytes(m_bytes)
    job = {"job_id": job_id, "workspace_id": ws_id, "draft_id": "d1", "scenario_id": scenario_id, "status": "succeeded", "created_at": "2026-12-01T10:00:00Z", "artifacts": {"manifest_sha256": hashlib.sha256(m_bytes).hexdigest()}}
    (d / "job.json").write_text(json.dumps(job), encoding="utf-8")

# Version 1 wins on summer (2.4) but collapses on winter (0.4); Variant B is robust (1.9 / 1.3)
write_run(v1_ws, "j_sum", "summer", 2.4)
write_run(v1_ws, "j_win", "winter", 0.4)
write_run(v2_ws, "j_sum", "summer", 1.9)
write_run(v2_ws, "j_win", "winter", 1.3)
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
    args: ['--disable-gpu', '--use-gl=angle', '--use-angle=swiftshader'],
  });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.setDefaultTimeout(30000);
  page.on('console', (msg) => {
    if (msg.type() === 'error') summary.console_errors.push(msg.text());
  });
  page.on('pageerror', (err) => summary.page_errors.push(String(err)));
  page.on('response', (res) => {
    if (res.status() >= 400 && !res.url().includes('favicon')) {
      summary.http_errors.push({ url: res.url(), status: res.status() });
    }
  });

  // Reach Design -> CAD (where model tree + Versions fold live) -> Versions fold -> Robustezza sugli scenari from /
  await page.goto(`${base}/`, { waitUntil: 'networkidle' });
  await page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: 'Design', exact: true }).click();
  await page.locator('.design-project').waitFor();
  await page.getByRole('navigation', { name: 'Design stages' }).getByRole('button', { name: 'CAD', exact: true }).click();
  const versionsFold = page.locator('details.design-project__fold').filter({ has: page.locator(':scope > summary', { hasText: 'Versions' }) });
  await versionsFold.waitFor();
  if ((await versionsFold.getAttribute('open')) === null) {
    await versionsFold.locator(':scope > summary').click();
  }
  await page.locator('details.design-project__robustness > summary').click();
  await page.getByRole('button', { name: 'Valuta robustezza', exact: true }).click();

  await page.locator('.design-project__robustness-fragile').waitFor({ state: 'visible' });
  await page.locator('.design-project__robustness-table tbody tr').first().waitFor({ state: 'visible' });
  const fragileText = await page.locator('.design-project__robustness-fragile').textContent();
  const rowCount = await page.locator('.design-project__robustness-table tbody tr').count();
  const firstRowText = await page.locator('.design-project__robustness-table tbody tr').first().textContent();
  assert(fragileText && fragileText.includes('Fragile best-day winner'), `unexpected fragile banner: ${fragileText}`);
  assert(rowCount === 2, `expected 2 ranked versions, got ${rowCount}`);
  assert(firstRowText && firstRowText.includes('Variant B (Robust)'), `expected Variant B ranked #1, got ${firstRowText}`);

  await page.screenshot({ path: join(evidence, '01-robustness-fragile-winner.png'), fullPage: true });
  summary.screenshots.push('01-robustness-fragile-winner.png');
  summary.checks.push({ name: 'robustness_fragile_winner_banner_and_table', ok: true, rowCount });

  assert(summary.http_errors.length === 0, `HTTP errors: ${JSON.stringify(summary.http_errors)}`);
  assert(summary.console_errors.length === 0, `Console errors: ${JSON.stringify(summary.console_errors)}`);
  assert(summary.page_errors.length === 0, `Page errors: ${JSON.stringify(summary.page_errors)}`);
  summary.status = 'PASS';
} catch (err) {
  failure = err;
  summary.status = 'FAIL';
  summary.error = String(err?.stack ?? err);
} finally {
  if (browser) await browser.close().catch(() => {});
  if (server && server.exitCode === null) {
    server.kill('SIGTERM');
    await delay(300);
    if (server.exitCode === null) server.kill('SIGKILL');
  }
  if (log !== undefined) closeSync(log);
  if (data) await rm(data, { recursive: true, force: true }).catch(() => {});
  await writeFile(join(evidence, 'summary.json'), `${JSON.stringify(summary, null, 2)}\n`);
}

console.log(JSON.stringify({ status: summary.status, checks: summary.checks.length, error: summary.error }, null, 2));
if (failure) process.exit(1);
