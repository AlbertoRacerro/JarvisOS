#!/usr/bin/env node
// Spec 511 criterion 8: clean-profile Chromium walk for paper sketch clarification in chat,
// starting at `/` and using visible controls only.
//
// Full acceptance requires BOTH:
//   1. An active real local vision-capable model (local_llamacpp / Hermes agent with reads_images=true;
//      synthetic/fake and cloud routes are refused).
//   2. An external invented public hand-drawn sketch image passed via --image <path> or
//      JARVISOS_511_SKETCH_IMAGE=<path>.
//
// When either prerequisite is missing, the walk NEVER fabricates model output or sketch data:
// it runs all reachable checks from `/` through visible controls (workspace creation, opening Jarvis,
// checking vision availability, inspecting the composer, and attaching --image if provided), records
// the exact blocker(s) and screenshots in <evidence-dir>/summary.json with acceptance_passed=false,
// and exits with status 2.
//
// Exit codes:
//   0 = full criterion 8 acceptance passed with real local vision
//   2 = reachability checked, acceptance blocked (missing local vision and/or external test image)
//   1 = unexpected failure or assertion error
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PORT=8531 \
//   JARVISOS_PROOF_PYTHON=<backend venv python> \
//   PLAYWRIGHT_MODULE=<playwright index.mjs> \
//   node e2e/511_paper_sketch_walk.mjs <evidence-dir> --image <sketch.png> [options]
//
// Options:
//   --image <path>              External invented public sketch photo (PNG/JPEG/WEBP; env: JARVISOS_511_SKETCH_IMAGE)
//   --local-models <path>       Local model registry copied into the isolated data root
//   --destination cad|process   Target draft destination (default: cad)
//   --dimension-label <text>    Specific unreadable dimension label to correct (default: first unreadable row)
//   --correction-value <num>    Numeric value entered for the unreadable dimension (default: 25)
//   --correction-unit <unit>    Unit entered for the unreadable dimension (default: mm)
//   --ambiguous-prompt <text>   Initial prompt that omits view/dimensions so Jarvis asks for a sketch
//   --photo-prompt <text>       Message sent with the attached sketch photo
//   --timeout-ms <ms>           Timeout waiting for local vision replies (default: 300000)
//   --help                      Print usage and exit
//
// Env: JARVISOS_PROOF_PORT (default 8531; 8000 refused), JARVISOS_PROOF_PYTHON (default backend/.venv/bin/python),
//      PLAYWRIGHT_MODULE (default "playwright"), JARVISOS_511_SKETCH_IMAGE, JARVISOS_LLAMACPP_*.
import { createHash } from "node:crypto";
import { openSync, readFileSync, statSync } from "node:fs";
import { copyFile, mkdir, mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

const HELP = `Usage: node e2e/511_paper_sketch_walk.mjs <evidence-dir> [options]

Options:
  --image <path>              External invented public sketch photo (PNG/JPEG/WEBP)
  --local-models <path>       Copy a local model registry into the isolated data root
  --destination cad|process   Draft destination to confirm and hand off (default: cad)
  --dimension-label <text>    Label of the unreadable dimension to correct (default: first unreadable row)
  --correction-value <num>    Corrected numeric value (default: 25)
  --correction-unit <unit>    Corrected unit (default: mm)
  --ambiguous-prompt <text>   Initial ambiguous drawing prompt
  --photo-prompt <text>       Follow-up prompt sent with the attached sketch photo
  --timeout-ms <ms>           Wait timeout for real local vision turns (default: 300000)
  --help                      Show this message

Environment:
  JARVISOS_PROOF_PORT         Backend port (default: 8531; port 8000 is refused)
  JARVISOS_PROOF_PYTHON       Backend virtualenv python (default: backend/.venv/bin/python)
  PLAYWRIGHT_MODULE           Playwright module path or package name (default: playwright)
  JARVISOS_511_SKETCH_IMAGE   Default path for --image
  JARVISOS_511_LOCAL_MODELS   Default path for --local-models
  JARVISOS_LLAMACPP_*         Optional local llama.cpp configuration for real local vision

Exit codes:
  0  Full criterion 8 acceptance passed (real local vision + external test image)
  2  Reachability checked as far as possible, acceptance blocked (no fake evidence)
  1  Walk error or failed assertion`;

if (process.argv.includes("--help")) {
  console.log(HELP);
  process.exit(0);
}

const DEFAULT_AMBIGUOUS_PROMPT =
  "Vorrei progettare un piccolo tubo di prova per un banco di laboratorio. Mi fai una bozza CAD?";
const DEFAULT_PHOTO_PROMPT =
  "Ecco la foto dello schizzo su carta con le quote leggibili e una quota illeggibile. Ricostruiscilo senza inventare le quote mancanti.";
const WORKSPACE_NAME = "Spec 511 Paper Sketch Walk";
const MAX_IMAGE_BYTES = 12 * 1024 * 1024;

function parseArgs(argv) {
  const opts = {
    evidenceDir: null,
    imagePath: process.env.JARVISOS_511_SKETCH_IMAGE || null,
    localModelsPath: process.env.JARVISOS_511_LOCAL_MODELS || null,
    destination: "cad",
    dimensionLabel: null,
    correctionValue: "25",
    correctionUnit: "mm",
    ambiguousPrompt: DEFAULT_AMBIGUOUS_PROMPT,
    photoPrompt: DEFAULT_PHOTO_PROMPT,
    timeoutMs: 300_000,
  };
  const takeValue = (flag, index) => {
    const value = argv[index + 1];
    if (!value || value.startsWith("--")) {
      throw new Error(`missing value for ${flag}`);
    }
    return value;
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--image") {
      opts.imagePath = takeValue(arg, i);
      i += 1;
    } else if (arg === "--local-models") {
      opts.localModelsPath = takeValue(arg, i);
      i += 1;
    } else if (arg === "--destination") {
      opts.destination = takeValue(arg, i).toLowerCase();
      i += 1;
    } else if (arg === "--dimension-label") {
      opts.dimensionLabel = takeValue(arg, i);
      i += 1;
    } else if (arg === "--correction-value") {
      opts.correctionValue = takeValue(arg, i);
      i += 1;
    } else if (arg === "--correction-unit") {
      opts.correctionUnit = takeValue(arg, i);
      i += 1;
    } else if (arg === "--ambiguous-prompt") {
      opts.ambiguousPrompt = takeValue(arg, i);
      i += 1;
    } else if (arg === "--photo-prompt") {
      opts.photoPrompt = takeValue(arg, i);
      i += 1;
    } else if (arg === "--timeout-ms") {
      opts.timeoutMs = Number(takeValue(arg, i));
      i += 1;
    } else if (arg.startsWith("--")) {
      throw new Error(`unknown flag: ${arg}`);
    } else if (!opts.evidenceDir) {
      opts.evidenceDir = arg;
    } else {
      throw new Error(`unexpected positional argument: ${arg}`);
    }
  }
  return opts;
}

const assert = (condition, message) => {
  if (!condition) throw new Error(message);
};

function detectImageFormat(filePath) {
  const resolved = resolve(filePath);
  const st = statSync(resolved);
  assert(st.isFile(), `image path is not a regular file: ${resolved}`);
  assert(st.size > 0 && st.size <= MAX_IMAGE_BYTES, `image size must be between 1 and ${MAX_IMAGE_BYTES} bytes`);
  const buf = readFileSync(resolved);
  const isPng =
    buf.length >= 8 &&
    buf[0] === 0x89 &&
    buf[1] === 0x50 &&
    buf[2] === 0x4e &&
    buf[3] === 0x47 &&
    buf[4] === 0x0d &&
    buf[5] === 0x0a &&
    buf[6] === 0x1a &&
    buf[7] === 0x0a;
  const isJpeg = buf.length >= 3 && buf[0] === 0xff && buf[1] === 0xd8 && buf[2] === 0xff;
  const isWebp =
    buf.length >= 12 &&
    buf.subarray(0, 4).toString("ascii") === "RIFF" &&
    buf.subarray(8, 12).toString("ascii") === "WEBP";
  assert(isPng || isJpeg || isWebp, "external test image must be a PNG, JPEG, or WEBP file");
  return {
    resolved,
    format: isPng ? "png" : isJpeg ? "jpeg" : "webp",
    bytes: st.size,
    sha256: createHash("sha256").update(buf).digest("hex"),
  };
}

function summarizeConversationOptions(options) {
  const activeModel = options?.active_model
    ? {
        id: options.active_model.id ?? null,
        label: options.active_model.label ?? null,
        reads_images: Boolean(options.active_model.reads_images),
        context_window: options.active_model.context_window ?? null,
      }
    : null;
  const routes = Array.isArray(options?.routes)
    ? options.routes.map((route) => ({
        route_class: route.route_class ?? null,
        label: route.label ?? null,
        execution_class: route.execution_class ?? null,
        configured: route.availability?.configured ?? null,
        runtime_reachable: route.availability?.runtime_reachable ?? null,
        model_installed: route.availability?.model_installed ?? null,
        model_loaded: route.availability?.model_loaded ?? null,
        qualified: route.availability?.qualified ?? null,
        reason_code: route.availability?.reason_code ?? null,
      }))
    : [];
  const realVisionRoutes = routes.filter(
    (route) =>
      route.execution_class !== "synthetic" &&
      route.route_class !== "local:fake" &&
      route.configured === true &&
      route.runtime_reachable !== false &&
      (route.route_class === "hermes:agent" || route.route_class === "local:llamacpp"),
  );
  return { active_model: activeModel, routes, real_vision_routes: realVisionRoutes };
}

function evaluateVisionPrerequisites(optionsSummary, imageInfo) {
  const blockers = [];
  if (!optionsSummary.active_model) {
    blockers.push("no_active_local_model: /ai/threads/conversation-options reported active_model=null");
  } else if (!optionsSummary.active_model.reads_images) {
    blockers.push(
      `local_model_not_vision_capable: active model '${optionsSummary.active_model.id}' reports reads_images=false`,
    );
  }
  if (optionsSummary.real_vision_routes.length === 0) {
    const reasons = optionsSummary.routes
      .filter((r) => r.route_class === "hermes:agent" || r.route_class === "local:llamacpp")
      .map((r) => `${r.route_class}:${r.reason_code ?? (r.runtime_reachable === false ? "unreachable" : "unavailable")}`);
    blockers.push(
      `no_reachable_local_vision_route: ${reasons.length ? reasons.join(", ") : "no local_llamacpp or hermes:agent route configured"}`,
    );
  }
  if (!imageInfo) {
    blockers.push(
      "missing_external_test_image: pass --image <path> (or JARVISOS_511_SKETCH_IMAGE) with an invented public hand-drawn sketch photo",
    );
  }
  return blockers;
}

const opts = parseArgs(process.argv.slice(2));
assert(opts.evidenceDir, "usage: 511_paper_sketch_walk.mjs <evidence-dir> [--image <path>]");
assert(opts.destination === "cad" || opts.destination === "process", "--destination must be 'cad' or 'process'");
assert(
  Number.isFinite(Number(opts.correctionValue)) && String(opts.correctionValue).trim() !== "",
  "--correction-value must be a finite number",
);
assert(String(opts.correctionUnit).trim().length > 0, "--correction-unit must be non-empty");
assert(Number.isFinite(opts.timeoutMs) && opts.timeoutMs >= 5_000, "--timeout-ms must be >= 5000");

const imageInfo = opts.imagePath ? detectImageFormat(opts.imagePath) : null;

const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8531);
assert(Number.isInteger(port) && port > 0 && port <= 65535 && port !== 8000, "invalid proof port (port 8000 is refused)");

const playwright = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const chromium = playwright.chromium ?? playwright.default.chromium;

const evidence = resolve(opts.evidenceDir);
await mkdir(evidence, { recursive: true });

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use; refusing to use a foreign backend`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const base = `http://127.0.0.1:${port}`;
const head = spawnSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).stdout.trim();
const dirty = spawnSync("git", ["status", "--porcelain"], { cwd: root, encoding: "utf8" }).stdout.trim();

const summary = {
  spec: "511",
  criterion: "8 (clean-profile browser walk from /, visible controls only)",
  head,
  worktree_dirty: Boolean(dirty),
  port,
  browser: null,
  started_at: new Date().toISOString(),
  finished_at: null,
  data_root: "fresh temporary JARVISOS_DATA_ROOT, removed at the end",
  destination: opts.destination,
  external_image: imageInfo
    ? { format: imageInfo.format, bytes: imageInfo.bytes, sha256: imageInfo.sha256 }
    : null,
  mode: null,
  acceptance_passed: false,
  reachability_passed: false,
  passed: false,
  blockers: [],
  local_vision: null,
  observed_request_text: null,
  observed_dimensions: null,
  draft_result: null,
  steps: [],
  screenshots: [],
  console_errors: [],
  page_errors: [],
  foreign_requests: [],
  write_requests: [],
  error_responses: [],
};

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-511-data-"));
await mkdir(join(dataRoot, "host"), { recursive: true, mode: 0o700 });
if (opts.localModelsPath) {
  await mkdir(join(dataRoot, "settings"), { recursive: true, mode: 0o700 });
  await copyFile(resolve(opts.localModelsPath), join(dataRoot, "settings", "local_models.json"));
}

// Keep local llama.cpp configuration if explicitly provided by the operator, but never enable
// cloud providers, paid AI, or external agent CLIs.
const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  LANG: "C.UTF-8",
  LC_ALL: "C.UTF-8",
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
};
delete env.JARVISOS_BLUECAD_TOOL_REGISTRY;

const init = spawnSync(python, ["-c", "from app.core.database import initialize_database; initialize_database()"], {
  cwd: backend,
  env,
  encoding: "utf8",
});
assert(init.status === 0, `isolated database initialization failed: ${init.stderr}`);

const logFd = openSync(join(evidence, "backend.log"), "w");
const server = spawn(python, ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)], {
  cwd: backend,
  env,
  stdio: ["ignore", logFd, logFd],
});

async function getJson(path) {
  const response = await fetch(`${base}${path}`);
  const body = await response.text();
  assert(response.ok, `GET ${path} -> ${response.status}: ${body.slice(0, 300)}`);
  return body ? JSON.parse(body) : null;
}

async function waitForJarvisReply(jarvis, priorTurnCount, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const working = await jarvis.locator(".jarvis-bubble--jarvis.is-working").count();
    const turns = jarvis.locator(".jarvis-turn .jarvis-bubble--jarvis:not(.is-working)");
    const count = await turns.count();
    if (working === 0 && count > priorTurnCount) {
      return turns.last();
    }
    await delay(500);
  }
  throw new Error(`Jarvis reply did not complete within ${timeoutMs} ms`);
}

let browser;
let context;
let failure = null;

try {
  for (let i = 0; ; i += 1) {
    assert(server.exitCode === null, "backend exited prematurely; see backend.log");
    try {
      if ((await fetch(`${base}/health`)).ok) break;
    } catch {
      /* backend starting */
    }
    assert(i < 120, "backend did not become healthy");
    await delay(500);
  }

  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  // Clean browser profile: no cookies, no localStorage, no pre-seeded workspace shortcuts.
  context = await browser.newContext({ viewport: { width: 1500, height: 1000 } });
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (message) => {
    if (message.type() === "error") summary.console_errors.push(message.text());
  });
  page.on("pageerror", (error) => summary.page_errors.push(String(error)));
  page.on("request", (request) => {
    const url = request.url();
    if (!url.startsWith(base) && !url.startsWith("data:") && !url.startsWith("blob:")) {
      summary.foreign_requests.push(url);
    }
    if (!["GET", "HEAD", "OPTIONS"].includes(request.method())) {
      summary.write_requests.push(`${request.method()} ${url.replace(base, "").split("?")[0]}`);
    }
  });
  page.on("response", (response) => {
    if (response.status() >= 400) {
      summary.error_responses.push(
        `${response.status()} ${response.request().method()} ${response.url().replace(base, "")}`,
      );
    }
  });

  const shot = async (name, locator) => {
    const file = join(evidence, `${String(summary.screenshots.length + 1).padStart(2, "0")}-${name}.png`);
    await (locator ?? page).screenshot({ path: file });
    summary.screenshots.push({
      file: file.slice(evidence.length + 1),
      sha256: createHash("sha256").update(await readFile(file)).digest("hex"),
    });
  };
  const step = async (name, run) => {
    const began = Date.now();
    try {
      const detail = (await run()) ?? {};
      summary.steps.push({ step: name, status: "pass", seconds: Math.round((Date.now() - began) / 1000), ...detail });
    } catch (error) {
      summary.steps.push({
        step: name,
        status: "fail",
        seconds: Math.round((Date.now() - began) / 1000),
        error: String(error).slice(0, 800),
      });
      await shot(`FAILED-${name.replace(/\W+/g, "-")}`).catch(() => {});
      throw error;
    }
  };
  const markBlocked = (name, reason) => {
    summary.steps.push({ step: name, status: "blocked", seconds: 0, reason });
  };

  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  let workspaceId = null;
  let jarvis = null;
  let composer = null;
  let sendBtn = null;

  // 1. Start at `/` and create an invented public workspace via visible controls.
  await step("create_workspace_from_root", async () => {
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    await page.getByLabel("Workspace name").fill(WORKSPACE_NAME);
    await page.getByRole("button", { name: "Create workspace", exact: true }).click();
    await primaryNav.waitFor();
    let ws = null;
    for (let i = 0; i < 40 && !ws; i += 1) {
      ws = (await getJson("/workspaces")).find((item) => item.name === WORKSPACE_NAME) ?? null;
      if (!ws) await delay(250);
    }
    assert(ws, "UI-created workspace was not listed by GET /workspaces");
    workspaceId = ws.id;
    await shot("workspace-from-root");
    return { workspace_id: workspaceId };
  });

  // 2. Open Jarvis sidecar via visible controls.
  await step("open_jarvis_chat", async () => {
    await page.getByRole("button", { name: /open jarvis/i }).click();
    const expand = page.getByRole("dialog", { name: "Jarvis" }).getByRole("button", { name: "Expand" });
    if (await expand.isVisible().catch(() => false)) await expand.click();
    jarvis = page.getByRole("complementary", { name: "Jarvis" });
    await jarvis.waitFor({ timeout: 30_000 });
    composer = jarvis.locator("#jarvis-prompt");
    await composer.waitFor();
    sendBtn = jarvis.locator('button[type="submit"].jarvis-send');
    await shot("jarvis-chat-open");
  });

  // 3. Read-only check of real local vision availability (never switch to fake or cloud).
  let optionsSummary = null;
  await step("check_local_vision_availability", async () => {
    const raw = await getJson("/ai/threads/conversation-options");
    optionsSummary = summarizeConversationOptions(raw);
    summary.local_vision = optionsSummary;
    summary.blockers = evaluateVisionPrerequisites(optionsSummary, imageInfo);
    return {
      active_model: optionsSummary.active_model?.id ?? null,
      reads_images: optionsSummary.active_model?.reads_images ?? false,
      real_vision_routes: optionsSummary.real_vision_routes.map((r) => r.route_class),
      external_image_provided: Boolean(imageInfo),
    };
  });

  // Check reachability of the composer and attachment control before branching.
  await step("verify_composer_and_attach_control", async () => {
    const attachBtn = jarvis.getByRole("button", { name: "Allega immagini o file" });
    await attachBtn.waitFor();
    assert(await attachBtn.isEnabled(), "attach button should be enabled inside a workspace");
    const fileInput = jarvis.locator('.jarvis-sidecar__tools input[type="file"]');
    assert((await fileInput.count()) === 1, "expected exactly one file input in the chat composer");
    const responderBtn = jarvis.getByRole("button", { name: "Chi risponde" });
    const responderLabel = (await responderBtn.textContent())?.trim() ?? null;
    await shot("composer-reachability");
    return { responder_label: responderLabel, attach_button_enabled: true };
  });

  if (summary.blockers.length > 0) {
    summary.mode = "blocked_reachability";
    if (imageInfo) {
      await step("attach_photo_reachability_check", async () => {
        const fileInput = jarvis.locator('.jarvis-sidecar__tools input[type="file"]');
        await fileInput.setInputFiles(imageInfo.resolved);
        const chip = jarvis.locator(".jarvis-attachment--ready").first();
        await chip.waitFor({ timeout: 15_000 });
        const thumb = chip.locator("img").first();
        await thumb.waitFor({ timeout: 10_000 });
        const loaded = await thumb.evaluate((el) => el.complete && el.naturalWidth > 0);
        assert(loaded, "attached photo thumbnail did not load");
        const noticeLocator = jarvis.locator(".jarvis-attachments__notice");
        const notice = (await noticeLocator.count()) > 0 ? await noticeLocator.first().textContent() : null;
        await composer.fill(opts.photoPrompt);
        const sendDisabled = await sendBtn.isDisabled();
        await shot("photo-attached-blocked");
        return { attachment_loaded: true, attachment_notice: notice?.trim() ?? null, send_disabled: sendDisabled };
      });
    } else {
      markBlocked(
        "attach_photo",
        "No external test sketch image was provided (--image / JARVISOS_511_SKETCH_IMAGE).",
      );
    }

    const blockerReason = summary.blockers.join("; ");
    markBlocked("request_missing_view_dimension", blockerReason);
    markBlocked("clean_sketch_with_unreadable_dimension", blockerReason);
    markBlocked("user_correction_with_value_and_unit", blockerReason);
    markBlocked("confirm_revised_sketch_and_destination", blockerReason);
    markBlocked("resulting_draft_handoff", blockerReason);

    assert(summary.page_errors.length === 0, `page errors: ${JSON.stringify(summary.page_errors)}`);
    assert(summary.foreign_requests.length === 0, `foreign requests: ${JSON.stringify(summary.foreign_requests)}`);
    const serverErrors = summary.error_responses.filter((line) => /^5\d\d /.test(line));
    assert(serverErrors.length === 0, `HTTP 5xx responses: ${JSON.stringify(serverErrors)}`);
    summary.reachability_passed = true;
    summary.acceptance_passed = false;
  } else {
    summary.mode = "full_local_vision_acceptance";

    // Ensure a real local vision responder (never synthetic/prova/fake/cloud) is selected.
    const responderBtn = jarvis.getByRole("button", { name: "Chi risponde" });
    let currentResponder = ((await responderBtn.textContent()) ?? "").trim();
    if (/risposte di prova|non ai|synthetic|fake|nessun modello/i.test(currentResponder)) {
      await responderBtn.click();
      const candidate = page
        .getByRole("menuitem")
        .filter({ hasNotText: /risposte di prova|non ai|synthetic|fake|non disponibile|relay|scrivi a jarvis|mostra proprietà/i })
        .first();
      if (await candidate.isVisible().catch(() => false)) {
        await candidate.click();
        currentResponder = ((await responderBtn.textContent()) ?? "").trim();
      } else {
        await page.keyboard.press("Escape").catch(() => {});
      }
    }
    assert(
      !/risposte di prova|non ai|synthetic|fake|nessun modello|cloud|openai|anthropic|claude/i.test(currentResponder),
      `refusing non-local or synthetic responder: ${currentResponder}`,
    );

    // Draft count before any turn starts.
    const draftEndpoint =
      opts.destination === "cad"
        ? `/workspaces/${workspaceId}/bluecad/candidates`
        : `/workspaces/${workspaceId}/process/drafts`;
    const initialDrafts = await getJson(draftEndpoint);
    const initialDraftCount = Array.isArray(initialDrafts) ? initialDrafts.length : 0;

    // 4. Ask an ambiguous drawing question so Jarvis asks for a paper sketch with named view/dimension.
    await step("request_missing_view_dimension", async () => {
      const priorCount = await jarvis.locator(".jarvis-turn .jarvis-bubble--jarvis:not(.is-working)").count();
      await composer.fill(opts.ambiguousPrompt);
      await sendBtn.click();
      const reply = await waitForJarvisReply(jarvis, priorCount, opts.timeoutMs);
      const replyText = ((await reply.textContent()) ?? "").trim();
      summary.observed_request_text = replyText;
      const asksForSketch = /(schizzo|sketch|disegn|carta|foto|photo)/i.test(replyText);
      const namesViewOrMissing = /(vista|view|front|top|side|diametro|diameter|lunghezza|length|spessore|thickness|quota|dimension|conness|connection|manc)/i.test(
        replyText,
      );
      await shot("sketch-request");
      assert(asksForSketch, `assistant reply did not ask for a paper sketch: ${replyText.slice(0, 240)}`);
      assert(
        namesViewOrMissing,
        `assistant reply did not name a view or missing dimension/connection: ${replyText.slice(0, 240)}`,
      );
      return { reply_length: replyText.length, asks_for_sketch: true, names_view_or_missing: true };
    });

    // 5. Attach the external test photo via visible composer control and send it.
    let card = null;
    await step("attach_photo_and_send", async () => {
      const fileInput = jarvis.locator('.jarvis-sidecar__tools input[type="file"]');
      await fileInput.setInputFiles(imageInfo.resolved);
      const chip = jarvis.locator(".jarvis-attachment--ready").first();
      await chip.waitFor({ timeout: 15_000 });
      const thumb = chip.locator("img").first();
      await thumb.waitFor({ timeout: 10_000 });
      const loaded = await thumb.evaluate((el) => el.complete && el.naturalWidth > 0);
      assert(loaded, "attached photo thumbnail did not load");
      const noticeLocator = jarvis.locator(".jarvis-attachments__notice");
      const notice = (await noticeLocator.count()) > 0 ? (await noticeLocator.first().textContent()) ?? "" : "";
      assert(!/non vede le immagini/i.test(notice), `active model refused images in UI: ${notice}`);
      await composer.fill(opts.photoPrompt);
      await shot("photo-attached");
      await sendBtn.click();
      card = jarvis.locator("section.jarvis-paper-sketch-card").last();
      await card.waitFor({ timeout: opts.timeoutMs });
      return { image_sha256: imageInfo.sha256, image_format: imageInfo.format };
    });

    // 6. Clean sketch rendered with read dimensions and at least one required unreadable dimension.
    let initialRevision = null;
    let targetLabel = null;
    await step("clean_sketch_with_unreadable_dimension", async () => {
      const preview = card.locator("img").first();
      await preview.waitFor({ timeout: 30_000 });
      const loaded = await preview.evaluate((el) => el.complete && el.naturalWidth > 0);
      assert(loaded, "clean sketch preview SVG did not load");

      initialRevision = ((await card.locator("code").first().textContent()) ?? "").trim();
      assert(initialRevision.length > 0, "paper sketch revision code not visible");

      const dimRows = await card.locator("li").evaluateAll((items) =>
        items.map((el) => {
          const strong = el.querySelector("strong");
          return {
            label: strong?.textContent?.trim() ?? "",
            text: el.textContent?.replace(/\s+/g, " ").trim() ?? "",
          };
        }),
      );
      summary.observed_dimensions = dimRows;
      assert(dimRows.length > 0, "no dimensions listed on paper sketch card");
      const hasRead = dimRows.some((row) => /Letta dallo schizzo/i.test(row.text));
      const unreadableRows = dimRows.filter((row) => /Illeggibile/i.test(row.text) && /\?/.test(row.text));
      assert(hasRead, "expected at least one dimension marked 'Letta dallo schizzo'");
      assert(unreadableRows.length > 0, "expected at least one dimension marked 'Illeggibile' with '?'");

      if (opts.dimensionLabel) {
        const match = unreadableRows.find((r) => r.label.toLowerCase().includes(opts.dimensionLabel.toLowerCase()));
        assert(match, `unreadable dimension matching '${opts.dimensionLabel}' not found`);
        targetLabel = match.label;
      } else {
        targetLabel = unreadableRows[0].label;
      }

      const destSelect = card.getByLabel("Destinazione schizzo");
      await destSelect.selectOption(opts.destination);
      if (opts.destination === "process") {
        await card.locator(".jarvis-paper-sketch-base").filter({ hasText: /Base Process:/i }).waitFor();
      }
      const missingNotice = await card.getByText(/Dimensioni richieste ancora illeggibili:/i).isVisible();
      assert(missingNotice, "expected missing required unreadable dimension notice before correction");

      const confirmBtn = card.getByRole("button", { name: /Conferma revisione/i });
      const handoffBtn = card.getByRole("button", { name: /Crea bozza/i });
      assert(await confirmBtn.isDisabled(), "confirm button must be disabled while required dimension is unreadable");
      assert(await handoffBtn.isDisabled(), "handoff button must be disabled before confirmation");

      const draftsNow = await getJson(draftEndpoint);
      assert(
        Array.isArray(draftsNow) && draftsNow.length === initialDraftCount,
        "a draft was created before correction and confirmation",
      );
      await shot("clean-sketch-incomplete", card);
      return { initial_revision: initialRevision, dimension_count: dimRows.length, target_label: targetLabel };
    });

    // 7. Correct the unreadable required dimension with value and unit (no photo re-upload).
    let revisedRevision = null;
    await step("user_correction_with_value_and_unit", async () => {
      const escapedLabel = targetLabel.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const targetRow = card
        .locator("li", { has: card.locator("strong", { hasText: new RegExp(`^${escapedLabel}$`) }) })
        .first();
      await targetRow.getByLabel(`Correggi ${targetLabel}`).fill(String(opts.correctionValue));
      await targetRow.getByLabel(`Unità ${targetLabel}`).fill(String(opts.correctionUnit));
      await targetRow.getByRole("button", { name: "Correggi", exact: true }).click();

      const deadline = Date.now() + 30_000;
      while (Date.now() < deadline) {
        revisedRevision = ((await card.locator("code").first().textContent()) ?? "").trim();
        if (revisedRevision && revisedRevision !== initialRevision) break;
        await delay(250);
      }
      assert(revisedRevision && revisedRevision !== initialRevision, "revision did not advance after correction");

      const updatedText = ((await targetRow.textContent()) ?? "").replace(/\s+/g, " ");
      assert(/Corretta da te/i.test(updatedText), "corrected dimension missing 'Corretta da te' provenance");
      assert(/lettura originale:/i.test(updatedText), "corrected dimension did not preserve original reading");
      const missingStillVisible = await card.getByText(/Dimensioni richieste ancora illeggibili:/i).isVisible();
      assert(!missingStillVisible, "unreadable required dimensions still remain after correction");

      const confirmBtn = card.getByRole("button", { name: new RegExp(`Conferma revisione ${revisedRevision}`, "i") });
      const handoffBtn = card.getByRole("button", { name: /Crea bozza/i });
      assert(await confirmBtn.isEnabled(), "confirm button must be enabled after all required dimensions are corrected");
      assert(await handoffBtn.isDisabled(), "handoff button must remain disabled until confirmation");

      const draftsNow = await getJson(draftEndpoint);
      assert(
        Array.isArray(draftsNow) && draftsNow.length === initialDraftCount,
        "a draft was created before explicit confirmation",
      );
      await shot("sketch-corrected", card);
      return { revised_revision: revisedRevision, corrected_label: targetLabel, value: opts.correctionValue, unit: opts.correctionUnit };
    });

    // 8. Confirm the revised sketch and explicit destination.
    await step("confirm_revised_sketch_and_destination", async () => {
      const destSelect = card.getByLabel("Destinazione schizzo");
      await destSelect.selectOption(opts.destination);
      const destText = opts.destination === "cad" ? "CAD" : "Process";
      const confirmBtn = card.getByRole("button", { name: new RegExp(`Conferma revisione ${revisedRevision} per ${destText}`, "i") });
      await confirmBtn.click();
      await card.getByRole("button", { name: new RegExp(`Crea bozza ${destText}`, "i") }).waitFor();
      assert(await destSelect.isDisabled(), "destination selector should lock after confirmation");
      const handoffBtn = card.getByRole("button", { name: new RegExp(`Crea bozza ${destText}`, "i") });
      const deadline = Date.now() + opts.timeoutMs;
      while (!(await handoffBtn.isEnabled()) && Date.now() < deadline) await delay(100);
      assert(await handoffBtn.isEnabled(), "handoff button should be enabled after confirmation");
      await shot("sketch-confirmed", card);
      return { confirmed_revision: revisedRevision, destination: opts.destination };
    });

    // 9. Trigger the selected draft handoff and verify via read-only GET.
    await step("resulting_draft_handoff", async () => {
      const destText = opts.destination === "cad" ? "CAD" : "Process";
      await card.getByRole("button", { name: new RegExp(`Crea bozza ${destText}`, "i") }).click();
      const status = card.locator('p[role="status"]').filter({ hasText: new RegExp(`^Bozza ${destText} `) });
      await status.waitFor({ timeout: 30_000 });
      const statusText = ((await status.textContent()) ?? "").trim();
      const afterDrafts = await getJson(draftEndpoint);
      assert(
        Array.isArray(afterDrafts) && afterDrafts.length === initialDraftCount + 1,
        `expected ${initialDraftCount + 1} ${opts.destination} draft(s) after handoff, got ${Array.isArray(afterDrafts) ? afterDrafts.length : "non-array"}`,
      );
      summary.draft_result = { destination: opts.destination, status_text: statusText, draft_count: afterDrafts.length };
      await shot("draft-handoff", card);
      return summary.draft_result;
    });

    assert(summary.page_errors.length === 0, `page errors: ${JSON.stringify(summary.page_errors)}`);
    assert(summary.foreign_requests.length === 0, `foreign requests: ${JSON.stringify(summary.foreign_requests)}`);
    const serverErrors = summary.error_responses.filter((line) => /^5\d\d /.test(line));
    assert(serverErrors.length === 0, `HTTP 5xx responses: ${JSON.stringify(serverErrors)}`);
    summary.reachability_passed = true;
    summary.acceptance_passed = true;
  }
} catch (error) {
  failure = error;
  summary.failure = String(error?.stack ?? error);
} finally {
  await context?.close().catch(() => {});
  await browser?.close().catch(() => {});
  server.kill("SIGTERM");
  for (let i = 0; i < 40 && server.exitCode === null; i += 1) await delay(250);
  await rm(dataRoot, { recursive: true, force: true });
  summary.finished_at = new Date().toISOString();
  summary.passed = !failure && summary.acceptance_passed;
  await writeFile(join(evidence, "summary.json"), `${JSON.stringify(summary, null, 2)}\n`);
  console.log(
    JSON.stringify(
      {
        evidence,
        mode: summary.mode,
        reachability_passed: summary.reachability_passed,
        acceptance_passed: summary.acceptance_passed,
        blockers: summary.blockers,
        steps: summary.steps.map((item) => `${item.status} ${item.step} ${item.seconds}s`),
      },
      null,
      2,
    ),
  );
}

if (failure) {
  console.error(failure);
  process.exit(1);
}
if (!summary.acceptance_passed) {
  process.exit(2);
}
