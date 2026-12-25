#!/usr/bin/env node
// Spec 503 PR 2: clean-profile Chromium walk of Design -> Motion/Mechanics -> "Analisi statica (FreeCAD)" WITHOUT a FreeCAD runtime.
//
// What this walk proves: the section is reachable from `/` with visible controls only; the registered part and every editable
// setting are listed with their source (predefinito, utente, chat); an unsaved edit shows its visible reason on the chat
// proposal (confirm is already disabled without a runtime, so that the edit alone blocks confirming is NOT proven here); saving a setting persists it with source "utente"; with no registered FreeCAD runtime the section says so and
// the run and the proposal confirmation stay disabled (no success is shown, no run record exists).
// What it does NOT prove: any inspection, solver run, result, verdict or mesh. That needs a Linux FreeCAD, Gmsh and CalculiX
// and has not been run here.
// Seeding (disclosed): the fresh temporary data root gets one registered part (a minimal zip named Beam.FCStd, not a real
// FreeCAD document), a setup written through the service (utente + chat sources) and a run proposal stored as the chat tool
// would store it. The tool path that creates a proposal needs a runtime, so the proposal file is written directly with the same
// digests the service computes. The walk after that only drives the browser and GETs public routes (plus one POST that must be refused).
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PORT=<free port> node e2e/freecad_static_fem_walk.mjs <evidence-dir>
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) { console.log("JARVISOS_PROOF_PORT=<port> node e2e/freecad_static_fem_walk.mjs <evidence-dir>  (needs built frontend, Playwright; no FreeCAD)"); process.exit(0); }
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ? resolve(process.env.JARVISOS_PROOF_PYTHON) : join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8503);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
assert(port !== 8000, "port 8000 is the live app; refusing");
assert(process.argv[2], "usage: freecad_static_fem_walk.mjs <evidence-dir>");
const base = `http://127.0.0.1:${port}`;
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();

await new Promise((ok, fail) => {
  const probe = createServer().once("error", () => fail(new Error(`port ${port} is in use`))).once("listening", () => probe.close(ok)).listen(port, "127.0.0.1");
});
const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-503-fem-"));
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
// No FreeCAD runtime variable is set: the section must report it as unavailable.
const env = { ...process.env, PYTHONPATH: backend, JARVISOS_DATA_ROOT: dataRoot, LANG: "C.UTF-8", LC_ALL: "C.UTF-8",
  XDG_STATE_HOME: join(dataRoot, "host"), LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_AGY_BIN: "/nonexistent/agy", JARVISOS_CODEX_BIN: "/nonexistent/codex", JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay" };
delete env.JARVISOS_FREECAD_PYTHON_PATH;
delete env.JARVISOS_FREECAD_PYTHON_SHA256;

const seedScript = `
import hashlib, io, json, zipfile
from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.core.paths import build_paths
from app.modules.bluecad.freecad_fem import service

initialize_storage(seed_default=True)
ws = "main"
buffer = io.BytesIO()
with zipfile.ZipFile(buffer, "w") as archive:
    archive.writestr("Document.xml", "<document/>")
body = buffer.getvalue()
digest = hashlib.sha256(body).hexdigest()
source = build_paths().bluecad_freecad_source_file(ws, digest)
source.parent.mkdir(parents=True, exist_ok=True)
source.write_bytes(body)
now = "2026-12-22T00:00:00+00:00"
with open_sqlite_connection() as conn:
    conn.execute("INSERT INTO bluecad_candidates (id, workspace_id, brief_text, brief_digest, status, spec_artifact_id, origin, loop_config_json, created_at, updated_at) VALUES ('cand-walk-503', ?, 'beam', ?, 'valid', NULL, 'template', '{}', ?, ?)", (ws, "sha256:" + "c" * 64, now, now))
    conn.execute("INSERT INTO bluecad_freecad_references (id, workspace_id, candidate_id, document_file_name, object_name, object_label, fcstd_sha256, step_sha256, stl_sha256, three_mf_sha256, glb_sha256, translation_mm_json, rotation_deg_json, created_at, updated_at) VALUES ('ref-walk-503', ?, 'cand-walk-503', 'Beam.FCStd', 'Beam', 'Beam', ?, ?, ?, ?, ?, '[0,0,0]', '[0,0,0]', ?, ?)", (ws, digest, "a" * 64, "b" * 64, "d" * 64, "e" * 64, now, now))
    conn.commit()
face = lambda i, c, n: {"face": i, "area_mm2": 100.0, "centroid_mm": c, "normal": n}
service.put_setup(ws, digest, {"material_id": "pet", "fixed": [{"faces": [face(1, [0.0, 5.0, 5.0], [-1.0, 0.0, 0.0])]}],
    "forces": [{"faces": [face(2, [200.0, 5.0, 5.0], [1.0, 0.0, 0.0])], "magnitude_n": 100.0, "direction": [0, 0, -1]}]}, "user")
service.put_setup(ws, digest, {"mesh_max_length_mm": 4.0}, "chat")
setup = service.get_setup(ws, digest)
material = service.material_inputs(ws, setup["values"]["material_id"])
proposal = {"proposal_id": "femprop_walk503000", "file_sha256": digest, "object_name": None, "parameter_overrides": [], "source": "chat",
            "created_at": now, "setup_values": setup["values"], "setup_digest": service._digest(setup["values"]),
            "material": {"material_id": material["material_id"], "name": material["name"]}, "material_digest": service._digest(material)}
service._write_json(service._proposal_path(ws), proposal)
print(digest)
`;
const seeded = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
assert(seeded.status === 0, `seed failed: ${seeded.stderr || seeded.stdout}`);
const digest = seeded.stdout.trim().split("\n").pop();
const FEM = "/workspaces/main/bluecad/freecad-fem";

const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", openSync(join(evidence, "backend.log"), "w"), openSync(join(evidence, "backend.log"), "a")] });
const summary = { spec: "503", slice: "PR 2 UI: Analisi statica (FreeCAD) without a FreeCAD runtime", head, worktree_dirty: Boolean(dirty),
  data_root: "fresh temporary JARVISOS_DATA_ROOT, removed at the end", started_at: new Date().toISOString(), steps: [], screenshots: [],
  page_errors: [], console_errors: [], foreign_requests: [], error_responses: [], write_requests: [],
  not_proven: ["part inspection", "face list", "solver run, results, verdict, mesh quality", "chat tool call through Hermes (proposal was seeded)",
    "confirm and start enabled with a working FreeCAD, Gmsh and CalculiX"] };
const get = async (path) => { const r = await fetch(`${base}${path}`); assert(r.ok, `GET ${path} -> ${r.status}`); return r.json(); };
let browser; let failure = null;
try {
  for (let i = 0; ; i++) {
    assert(server.exitCode === null, "backend exited; see backend.log");
    try { if ((await fetch(`${base}/health`)).ok) break; } catch { /* starting */ }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }
  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext({ viewport: { width: 1500, height: 1100 } }); // clean profile
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("pageerror", (e) => summary.page_errors.push(String(e)));
  page.on("console", (m) => { if (m.type() === "error") summary.console_errors.push(m.text()); });
  page.on("request", (r) => {
    const url = r.url();
    if (!url.startsWith(base) && !url.startsWith("data:") && !url.startsWith("blob:")) summary.foreign_requests.push(url);
    if (!["GET", "HEAD", "OPTIONS"].includes(r.method())) summary.write_requests.push(`${r.method()} ${url.replace(base, "").split("?")[0]}`);
  });
  page.on("response", (r) => { if (r.status() >= 400) summary.error_responses.push(`${r.status()} ${r.request().method()} ${r.url().replace(base, "")}`); });
  const shot = async (name) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await page.screenshot({ path: file });
    summary.screenshots.push({ file: file.slice(evidence.length + 1), sha256: createHash("sha256").update(await readFile(file)).digest("hex") });
  };
  const step = async (name, work) => {
    try { summary.steps.push({ step: name, status: "pass", ...((await work()) ?? {}) }); }
    catch (error) { summary.steps.push({ step: name, status: "fail", error: String(error).slice(0, 800) }); await shot(`FAILED-${name}`).catch(() => {}); throw error; }
  };

  let panel;
  const field = (name) => panel.locator(`[data-fem-field='${name}']`);
  const sourceOf = async (name) => field(name).locator("[data-fem-source]").getAttribute("data-fem-source");
  await step("reach_section_from_root_with_visible_controls", async () => {
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    await page.getByRole("link", { name: "Design" }).click();
    await page.getByRole("button", { name: "Modello 3D" }).click();
    await page.getByRole("button", { name: "Strutture e moto" }).click();
    const motion = page.getByRole("region", { name: "Strutture e moto" });
    await motion.waitFor();
    await motion.locator("summary", { hasText: "Analisi statica (FreeCAD)" }).click();
    panel = page.getByRole("region", { name: "Analisi statica (FreeCAD)" });
    await panel.scrollIntoViewIfNeeded();
    await panel.waitFor();
    await shot("section-reached");
  });

  await step("freecad_unavailable_is_stated_not_hidden", async () => {
    await panel.locator("[data-fem-ready='false']").waitFor();
    assert((await panel.locator("[data-fem-ready='false']").textContent()).includes("FreeCAD non disponibile"), "status badge text");
    const alert = (await panel.getByRole("alert").first().innerText());
    assert(alert.includes("Analisi non disponibile") && alert.includes("FREECAD_FEM_RUNTIME"), `alert text: ${alert}`);
    assert(await panel.locator("[data-fem-ready='true']").count() === 0, "ready badge must not appear");
    const status = await get(`${FEM}/status`);
    assert(status.ready === false, `API status ready: ${JSON.stringify(status)}`);
    return { alert: alert.replace(/\s+/g, " "), api_code: status.code };
  });

  await step("part_and_settings_listed_with_sources", async () => {
    const options = await panel.getByLabel("Documento FreeCAD").locator("option").allInnerTexts();
    assert(options.length === 1 && options[0] === "Beam.FCStd", `parts: ${options}`);
    assert(await panel.getByRole("button", { name: "Ispeziona la parte" }).isDisabled(), "inspect must be disabled without FreeCAD");
    const contract = await get(`${FEM}/settings-contract`);
    const editable = Object.keys(contract.editable);
    const shown = await panel.locator("[data-fem-field]").evaluateAll((nodes) => nodes.map((n) => n.getAttribute("data-fem-field")));
    assert(editable.length > 0 && editable.every((name) => shown.includes(name)), `fields missing in the UI: ${editable.filter((n) => !shown.includes(n))}`);
    const sources = {};
    for (const name of shown) sources[name] = await sourceOf(name);
    assert(sources.material_id === "user" && sources.fixed === "user" && sources.mesh_max_length_mm === "chat" && sources.solver_timeout_s === "default",
      `sources: ${JSON.stringify(sources)}`);
    const setup = await get(`${FEM}/setup?file_sha256=${digest}`);
    for (const name of shown) assert((setup.sources[name] ?? "default") === sources[name], `UI source of ${name} differs from the API`);
    await panel.getByText(/Impostazioni non ancora modificabili/).scrollIntoViewIfNeeded();
    await shot("settings-with-sources");
    return { fields: shown.length, sources };
  });

  await step("unsaved_edit_shows_visible_reason", async () => {
    const card = panel.getByRole("group", { name: "Analisi proposta dalla chat" }).or(panel.locator("[aria-label='Analisi proposta dalla chat']"));
    await card.waitFor();
    const confirm = card.getByRole("button", { name: "Conferma e avvia" });
    assert(await confirm.isDisabled(), "confirm must be disabled without FreeCAD");
    const proposed = await card.innerText();
    assert(proposed.includes("La chat propone") && proposed.includes("Beam.FCStd") && /mesh max 4/.test(proposed), `proposal card: ${proposed}`);
    await field("solver_timeout_s").locator("input").fill("333");
    await card.locator("[data-fem-proposal-block]").waitFor();
    const reason = (await card.locator("[data-fem-proposal-block]").innerText()).trim();
    assert(reason.includes("modifiche non salvate"), `reason: ${reason}`);
    assert(await confirm.isDisabled(), "confirm must stay disabled");
    await card.scrollIntoViewIfNeeded();
    await shot("proposal-confirm-disabled-unsaved");
    return { proposal_card: proposed.replace(/\s+/g, " "), disabled_reason: reason };
  });

  await step("save_a_setting_it_becomes_user_sourced", async () => {
    await panel.getByRole("button", { name: "Salva impostazioni" }).click();
    await page.waitForFunction(() => document.querySelector("[data-fem-field='solver_timeout_s'] [data-fem-source]")?.getAttribute("data-fem-source") === "user");
    const setup = await get(`${FEM}/setup?file_sha256=${digest}`);
    assert(setup.values.solver_timeout_s === 333 && setup.sources.solver_timeout_s === "user", `saved: ${JSON.stringify(setup.sources)}`);
    assert(setup.sources.mesh_max_length_mm === "chat", "an unrelated chat-sourced field must keep its source");
    await field("solver_timeout_s").scrollIntoViewIfNeeded();
    await shot("saved-setting-user-source");
    return { solver_timeout_s: setup.values.solver_timeout_s, source: setup.sources.solver_timeout_s };
  });

  await step("after_save_run_and_confirm_stay_refused", async () => {
    const run = panel.getByRole("button", { name: "Avvia analisi" });
    assert(await run.isDisabled(), "Avvia analisi must be disabled without FreeCAD");
    assert(await panel.getByRole("button", { name: "Conferma e avvia" }).isDisabled(), "confirm disabled");
    // Server side: the same refusal, typed, and nothing recorded. This POST is expected to be refused (409).
    const refused = await page.evaluate(async ([url, sha]) => {
      const r = await fetch(url, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ file_sha256: sha, parameter_overrides: [] }) });
      return { status: r.status, body: await r.json() };
    }, [`${FEM}/runs`, digest]);
    assert(refused.status === 409 && /^FREECAD_FEM_RUNTIME/.test(refused.body.detail?.code ?? ""), `run POST: ${JSON.stringify(refused)}`);
    assert((await get(`${FEM}/runs`)).length === 0, "a run record exists");
    assert(await panel.locator("[data-fem-run-status]").count() === 0, "a result card is shown");
    await shot("run-refused-no-result");
    return { post_status: refused.status, code: refused.body.detail.code, runs: 0 };
  });

  const writes = summary.write_requests.filter((w) => /freecad-fem/.test(w)).filter((w) => !/^PUT \/workspaces\/main\/bluecad\/freecad-fem\/setup$/.test(w) && !/^POST \/workspaces\/main\/bluecad\/freecad-fem\/runs$/.test(w));
  assert(writes.length === 0, `unexpected writes: ${writes}`);
  assert(summary.page_errors.length === 0, `page errors: ${summary.page_errors}`);
  assert(!summary.error_responses.some((e) => e.startsWith("5")), `5xx: ${summary.error_responses}`);
  assert(summary.foreign_requests.length === 0, `foreign requests: ${summary.foreign_requests}`);
} catch (error) {
  failure = error;
} finally {
  summary.result = failure ? `FAIL: ${String(failure).slice(0, 500)}` : "PASS (without FreeCAD; see not_proven)";
  summary.finished_at = new Date().toISOString();
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2));
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
}
console.log(summary.result);
process.exit(failure ? 1 : 0);
