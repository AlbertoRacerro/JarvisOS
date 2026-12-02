#!/usr/bin/env node
// Spec 413 SITE-PROFILE-SWAP-DELTA-1: clean-profile software-rendered Chromium walk
// proving reachability from / -> Design -> Environment… -> "Confronto profili sito"
// with ranked deltas table, site changes, 5 chain status badges, and zero console/page/HTTP errors.
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { closeSync, existsSync, openSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { setTimeout as delay } from 'node:timers/promises';

if (process.argv.includes('--help')) {
  console.log('node e2e/site_profile_compare_walk.mjs <evidence-dir>');
  process.exit(0);
}
if (!process.argv[2]) throw Error('evidence directory required');

const root = resolve(new URL('../', import.meta.url).pathname);
const backend = join(root, 'backend');
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const port = Number(process.env.JARVISOS_PROOF_PORT ?? 18413);
const base = `http://127.0.0.1:${port}`;
const defaultPython = join(backend, '.venv/bin/python');
const mainPython = '/home/thera/src/JarvisOS/backend/.venv/bin/python';
const python =
  process.env.JARVISOS_PROOF_PYTHON ??
  (existsSync(defaultPython) ? defaultPython : existsSync(mainPython) ? mainPython : 'python3');

const summary = {
  spec: 413,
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

  data = await mkdtemp(join(tmpdir(), 'jarvisos-413-'));
  await mkdir(join(data, 'host'));

  const env = Object.fromEntries(
    Object.entries(process.env).filter(([k]) => !/^(JARVIS|OPENAI|ANTHROPIC|OLLAMA|SCW_|SCALEWAY)/i.test(k)),
  );
  Object.assign(env, {
    PYTHONPATH: backend,
    JARVISOS_DATA_ROOT: data,
    XDG_STATE_HOME: join(data, 'host'),
    LOCALAPPDATA: join(data, 'host'),
  });

  const seedScript = `
import hashlib, json
from app.core.database import initialize_database
from app.core.paths import build_paths
from app.modules.workspaces.service import create_workspace, default_workspace_payload
from app.modules.workspaces.design_versions import list_design_versions
from app.modules.environment import profiles

initialize_database()
ws = create_workspace(default_workspace_payload())
state = list_design_versions(ws.id)
active_ws = state.versions[0].data_workspace_id

profiles.put_site(active_ws, {"name": "Site North", "latitude": 44.5, "longitude": 12.2, "elevation_m": 2.0, "timezone": "Europe/Rome", "water_body": "Adriatic"}, expected_revision=0)
p1 = profiles.create_profile(
    active_ws,
    name="Site North Baseline",
    timestamps=["2026-06-01T00:00:00Z", "2026-06-01T01:00:00Z", "2026-06-01T02:00:00Z"],
    channels={"ghi": [400.0, 500.0, 600.0], "air_temperature": [293.15, 295.15, 297.15]},
    resolution_minutes=60,
    provenance={"kind": "manual", "site_snapshot": profiles.get_site(active_ws)},
)

profiles.put_site(active_ws, {"name": "Site South", "latitude": 37.5, "longitude": 15.1, "elevation_m": 5.0, "timezone": "Europe/Rome", "water_body": "Ionian"}, expected_revision=1)
p2 = profiles.create_profile(
    active_ws,
    name="Site South Candidate",
    timestamps=["2026-06-01T00:00:00Z", "2026-06-01T01:00:00Z", "2026-06-01T02:00:00Z"],
    channels={"ghi": [600.0, 750.0, 900.0], "air_temperature": [297.15, 300.15, 303.15]},
    resolution_minutes=60,
    provenance={"kind": "manual", "site_snapshot": profiles.get_site(active_ws)},
)

def write_run(ws_id, job_id, profile_id, harvest, vol):
    d = build_paths().data_root / "process_dynamic" / ws_id / job_id
    d.mkdir(parents=True, exist_ok=True)
    manifest = {"forcing_profile_id": profile_id, "productivity": {"harvest_kg": harvest, "volumetric_kg_m3_day": vol, "areal_kg_m2_day": vol * 0.5}}
    m_bytes = json.dumps(manifest, sort_keys=True).encode()
    (d / "manifest.json").write_bytes(m_bytes)
    job = {"job_id": job_id, "workspace_id": ws_id, "draft_id": "d1", "status": "succeeded", "created_at": "2026-12-01T10:00:00Z", "artifacts": {"manifest_sha256": hashlib.sha256(m_bytes).hexdigest()}}
    (d / "job.json").write_text(json.dumps(job), encoding="utf-8")

write_run(active_ws, "job_base", p1["digest"], 100.0, 1.0)
write_run(active_ws, "job_cand", p2["digest"], 140.0, 1.4)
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

  // 1. Clean profile at /
  await page.goto(`${base}/`, { waitUntil: 'networkidle' });
  const designLink = page.getByRole('link', { name: /Design/i }).first();
  await designLink.waitFor({ state: 'visible', timeout: 15000 });
  await designLink.click();
  summary.checks.push('navigated_from_home_to_design');

  // 2. Open Environment panel via visible Environment… button
  const envBtn = page.getByRole('button', { name: /Environment/i }).first();
  await envBtn.waitFor({ state: 'visible', timeout: 15000 });
  await envBtn.click();
  const compareSummary = page.locator('summary', { hasText: 'Confronto profili sito' });
  await compareSummary.waitFor({ state: 'visible', timeout: 15000 });
  summary.checks.push('opened_environment_panel');

  // 3. Expand "Confronto profili sito" and click "Confronta profili"
  await compareSummary.click();
  const compareBtn = page.getByRole('button', { name: 'Confronta profili' });
  await compareBtn.waitFor({ state: 'visible', timeout: 10000 });
  await compareBtn.click();

  // 4. Verify ranked deltas table, chain status badges, and site changes render
  const table = page.locator('.environment-compare-table');
  await table.waitFor({ state: 'visible', timeout: 15000 });
  const bodyText = await page.locator('.environment-compare-results').innerText();
  assert(bodyText.includes('Forzanti: compared'), `missing Forzanti badge: ${bodyText}`);
  assert(bodyText.includes('Processo: compared'), `missing Processo badge: ${bodyText}`);
  assert(bodyText.includes('CFD: not_coupled'), `missing CFD badge: ${bodyText}`);
  assert(bodyText.includes('FEM: not_coupled'), `missing FEM badge: ${bodyText}`);
  assert(bodyText.includes('Variazioni sito'), `missing site changes: ${bodyText}`);
  assert(bodyText.includes('ghi'), `missing ghi delta row: ${bodyText}`);
  assert(bodyText.includes('harvest_kg'), `missing harvest_kg delta row: ${bodyText}`);
  summary.checks.push('compared_site_profiles_and_verified_deltas');

  const shot = join(evidence, '01-site-profile-compare.png');
  await page.screenshot({ path: shot, fullPage: true });
  summary.screenshots.push(shot);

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
