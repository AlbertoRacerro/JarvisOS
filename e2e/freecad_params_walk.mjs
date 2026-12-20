#!/usr/bin/env node
// Spec 492: FreeCAD named-parameter spreadsheet read/preview/apply/rollback/history walk.
// node e2e/freecad_params_walk.mjs <evidence-dir> [<data-root-copy>]
import { createHash } from "node:crypto";
import { createServer } from "node:http";
import { mkdir, mkdtemp, open, readFile, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help") || process.argv.includes("-h")) {
  console.log("usage: node e2e/freecad_params_walk.mjs <evidence-dir> [<data-root-copy>]");
  process.exit(0);
}

const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = resolve(root, process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python"));
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8392);
const base = `http://127.0.0.1:${port}`;

if (!process.argv[2]) throw new Error("usage: freecad_params_walk.mjs <evidence-dir> [<data-root-copy>]");
const evidence = resolve(process.argv[2]);
await mkdir(evidence, { recursive: true });

const dataRoot = resolve(process.argv[3] ?? await mkdtemp(join(tmpdir(), "jarvisos-492-data-")));
if (process.argv[3] && spawnSync("python3", [resolve(root, "scripts/vault_guard.py"), "check", resolve(process.argv[3])], { stdio: "inherit" }).status !== 0) {
  throw new Error("source data root refused by the vault guard");
}

const controlDir = join(dataRoot, "control");
await mkdir(join(controlDir, "continuity", "jobs"), { recursive: true });
await mkdir(join(dataRoot, "relay-repo", ".agent-relay", "devctx"), { recursive: true });
await mkdir(join(dataRoot, "host"), { recursive: true });

const peer = join(dataRoot, "fake-python");
await writeFile(peer, '#!/bin/sh\nexec "$JARVISOS_PROOF_PYTHON" "$1"\n', { mode: 0o755 });
const token = "offline-walk-492-token";
const tokenFile = join(dataRoot, "freecad-token");
await writeFile(tokenFile, token, { mode: 0o600 });

const statePath = join(dataRoot, "freecad-params-state.json");
await writeFile(statePath, JSON.stringify({
  params: {
    height: {
      alias: "height",
      cell: "B2",
      expression: "200 mm",
      value: 200.0,
      unit: "mm",
      internal_value: 200.0,
      unit_signature: "(1,0,0,0,0,0,0,0)",
      recompute_error: null,
    },
    width: {
      alias: "width",
      cell: "B1",
      expression: "1 m",
      value: 1.0,
      unit: "m",
      internal_value: 1000.0,
      unit_signature: "(1,0,0,0,0,0,0,0)",
      recompute_error: null,
    },
  },
}));

function parseLengthExpression(expr) {
  const trimmed = String(expr).trim();
  const match = trimmed.match(/^([0-9]+(?:\.[0-9]+)?)\s*(mm|cm|m)$/);
  if (!match) return null;
  const val = Number(match[1]);
  const unit = match[2];
  const factor = unit === "m" ? 1000.0 : unit === "cm" ? 10.0 : 1.0;
  return { value: val, unit, internal_value: val * factor };
}

const assert = (condition, message) => { if (!condition) throw new Error(message); };
const allowedScripts = new Set([
  "ping",
  "list_documents",
  "get_objects",
  "get_object",
  "edit_object",
  "list_spreadsheets",
  "get_spreadsheet_params",
  "set_spreadsheet_params",
]);

const mcpCalls = [];
const mcp = createServer(async (req, res) => {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  const request = JSON.parse(Buffer.concat(chunks).toString());
  assert(req.url === "/mcp" && req.method === "POST", "unexpected MCP endpoint");
  assert(req.headers.authorization === `Bearer ${token}`, "missing MCP bearer token");
  assert(req.headers["mcp-protocol-version"] === "2025-11-25", "wrong MCP version");
  assert(request.method === "tools/call" && request.params.name === "execute_python", "unexpected MCP tool");
  const code = request.params.arguments.code;
  const method = code.match(/# Jarvis FreeCAD: (\w+)/)?.[1];
  assert(allowedScripts.has(method), `unexpected script: ${method}`);
  const literal = code.match(/_params = json.loads\(([^\n]+)\)/)?.[1];
  assert(literal, "missing JSON parameters");
  const params = JSON.parse(JSON.parse(literal));
  mcpCalls.push(method);

  const state = JSON.parse(await readFile(statePath, "utf8"));
  const sortedRows = () => Object.values(state.params).sort((a, b) => (a.alias < b.alias ? -1 : a.alias > b.alias ? 1 : 0));
  let result;
  if (method === "ping") {
    result = true;
  } else if (method === "list_documents") {
    result = ["Demo"];
  } else if (method === "get_objects") {
    result = [
      { Name: "Body", Label: "Body", TypeId: "PartDesign::Body", Properties: {} },
      { Name: "Params", Label: "Params", TypeId: "Spreadsheet::Sheet", Properties: {} },
    ];
  } else if (method === "list_spreadsheets") {
    result = [{ Name: "Params", Label: "Params", TypeId: "Spreadsheet::Sheet", alias_count: Object.keys(state.params).length }];
  } else if (method === "get_spreadsheet_params") {
    result = sortedRows();
  } else if (method === "set_spreadsheet_params") {
    const beforeParameters = [];
    let stale = false;
    for (const edit of params.edits) {
      const current = state.params[edit.alias];
      if (!current) {
        result = { success: false, code: "FREECAD_ALIAS_NOT_FOUND", mutation_outcome: "unchanged" };
        break;
      }
      beforeParameters.push({ ...current });
      if (current.expression !== edit.expected_expression) {
        stale = true;
        result = {
          success: false,
          code: "FREECAD_STALE_PREVIEW",
          mutation_outcome: "unchanged",
          before_parameters: beforeParameters,
          failed_aliases: [{ alias: edit.alias, cell: current.cell, error_code: "FREECAD_STALE_PREVIEW" }],
        };
        break;
      }
    }
    if (!result && !stale) {
      const rollbackEdit = params.edits.find((edit) => edit.expression.trim() === "999 mm");
      if (rollbackEdit) {
        result = {
          success: false,
          mutation_outcome: "rolled_back",
          error_code: "FREECAD_RECOMPUTE_FAILED",
          before_parameters: beforeParameters,
          invalid_objects: [{ name: "Body", type_id: "PartDesign::Body", state: ["Invalid", "Error"] }],
          failed_aliases: [],
        };
      } else {
        const updated = [];
        for (const edit of params.edits) {
          const parsed = parseLengthExpression(edit.expression);
          if (!parsed) {
            result = {
              success: false,
              code: "FREECAD_PROPERTY_UNIT_MISMATCH",
              mutation_outcome: "unchanged",
              before_parameters: beforeParameters,
              failed_aliases: [{ alias: edit.alias, cell: state.params[edit.alias].cell, error_code: "FREECAD_PROPERTY_UNIT_MISMATCH" }],
            };
            break;
          }
          state.params[edit.alias] = {
            ...state.params[edit.alias],
            expression: edit.expression,
            value: parsed.value,
            unit: parsed.unit,
            internal_value: parsed.internal_value,
          };
          updated.push({ ...state.params[edit.alias] });
        }
        if (!result) {
          await writeFile(statePath, JSON.stringify(state));
          result = {
            success: true,
            mutation_outcome: "applied",
            before_parameters: beforeParameters,
            parameters: updated,
          };
        }
      }
    }
  }

  const page = { has_more: false, page: [{ stream: "stdout", text: `JARVIS_FREECAD_RESULT:${JSON.stringify(result)}\n` }] };
  const envelope = { jsonrpc: "2.0", id: request.id, result: { content: [{ type: "text", text: JSON.stringify(page) }] } };
  res.writeHead(200, { "Content-Type": "application/json" });
  res.end(JSON.stringify(envelope));
});
await new Promise((resolveListen, rejectListen) => mcp.listen(39280, "127.0.0.1", resolveListen).once("error", rejectListen));

const sha = createHash("sha256").update(await readFile(peer)).digest("hex");
const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVIS_CONTROL_DIR: controlDir,
  RELAY_CONTINUITY_DIR: join(controlDir, "continuity"),
  RELAY_REPO: join(dataRoot, "relay-repo"),
  XDG_STATE_HOME: join(dataRoot, "host"),
  LOCALAPPDATA: join(dataRoot, "host"),
  JARVISOS_FREECAD_PYTHON_PATH: peer,
  JARVISOS_FREECAD_PYTHON_SHA256: sha,
  JARVISOS_FREECAD_MCP_TOKEN_FILE: tokenFile,
  JARVISOS_PROOF_PYTHON: python,
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
};
delete env.GH_TOKEN;
delete env.GITHUB_TOKEN;
delete env.JARVISOS_GITHUB_READ_TOKEN;

const seedScript = `
from app.core.bootstrap import initialize_storage
from app.core.database import open_sqlite_connection
from app.modules.events.service import log_event
from app.modules.workspaces.service import list_workspaces

initialize_storage(seed_default=True)
ws_id = list_workspaces()[0].id
with open_sqlite_connection() as conn:
    log_event(
        conn,
        event_type="FreecadSpreadsheetParamsApplied",
        actor="local-agent",
        target_type="FreeCADSpreadsheet",
        target_id="Demo.Params",
        workspace_id=ws_id,
        payload={
            "document": "Demo",
            "sheet": "Params",
            "source": "chat",
            "snapshot_digest": None,
            "edits": [
                {
                    "alias": "height",
                    "cell": "B2",
                    "expected_expression": "180 mm",
                    "expression": "200 mm",
                    "before_expression": "180 mm",
                    "before_value": 180.0,
                    "before_unit": "mm",
                    "after_expression": "200 mm",
                    "after_value": 200.0,
                    "after_unit": "mm",
                }
            ],
            "outcome": {"success": True, "mutation_outcome": "applied"},
            "document_unchanged": False,
            "invalid_objects": [],
            "failed_aliases": [],
        },
    )
    conn.commit()
`;
const init = spawnSync(python, ["-c", seedScript], { cwd: backend, env, encoding: "utf8" });
if (init.status !== 0) throw new Error(`database initialization failed: ${init.stderr}`);

const log = await open(join(evidence, "backend.log"), "w");
const server = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", log.fd, log.fd] },
);

const summary = { spec: "492", browser: null, console_errors: [], page_errors: [], http_5xx: [], steps: [], screenshots: [] };
let browser;
try {
  for (let i = 0; i < 120; i++) {
    try { if ((await fetch(`${base}/health`)).ok) break; } catch {}
    await delay(500);
  }
  browser = await chromium.launch({ headless: true });
  summary.browser = `chromium ${browser.version()}`;
  const context = await browser.newContext();
  const page = await context.newPage();
  page.setDefaultTimeout(30_000);
  page.on("console", (message) => { if (message.type() === "error") summary.console_errors.push(message.text()); });
  page.on("pageerror", (error) => summary.page_errors.push(String(error)));
  page.on("response", (response) => {
    if (response.status() >= 500) summary.http_5xx.push(`${response.status()} ${response.url()}`);
  });

  // 1. Clean profile at `/`, navigate via visible Design -> CAD controls to BlueCad workbench -> FreeCAD panel.
  await page.goto(`${base}/`, { waitUntil: "networkidle" });
  const tools = page.getByRole("navigation", { name: "Design tools" });
  if (!await tools.getByRole("link", { name: "BlueCad workbench", exact: true }).isVisible()) {
    await tools.getByText("More Design tools").click();
  }
  await tools.getByRole("link", { name: "BlueCad workbench", exact: true }).click();
  await page.getByRole("heading", { name: "Model workbench" }).waitFor();
  await page.getByRole("button", { name: "FreeCAD", exact: true }).click();
  await page.getByText("FreeCAD connesso.").waitFor();
  summary.steps.push({ step: "reach_freecad_from_root_visible_controls", status: "pass" });

  // 2. Verify spreadsheet selector, aliased parameter rows, and seeded chat source badge in history.
  await page.getByRole("heading", { name: "Parametri nominati (Spreadsheet)" }).waitFor();
  await page.getByLabel("Foglio parametri (Spreadsheet)").locator("option", { hasText: "Params" }).waitFor({ state: "attached" });
  assert(await page.getByLabel("Foglio parametri (Spreadsheet)").inputValue() === "Params", "Params spreadsheet not selected");
  const table = page.locator("table.bluecad-freecad__params-table");
  await table.getByText("width", { exact: true }).waitFor();
  await table.getByText("1 m", { exact: true }).first().waitFor();
  await table.getByText("200 mm", { exact: true }).first().waitFor();
  const historySection = page.locator("section.bluecad-freecad__history");
  await historySection.locator(".bluecad-freecad__source-badge--chat", { hasText: "chat" }).waitFor();
  summary.steps.push({ step: "inspect_spreadsheet_params_and_chat_history_badge", status: "pass" });

  // 3. Edit `width` to `2 m`, preview before/after diff, apply & recompute, verify read-back & `user` badge.
  const widthInput = page.getByLabel("Nuova espressione per width");
  await widthInput.fill("2 m");
  await page.getByRole("button", { name: "Anteprima modifiche", exact: true }).click();
  const previewBox = page.locator(".bluecad-freecad__preview");
  await previewBox.waitFor();
  const previewText = await previewBox.textContent();
  assert(previewText && previewText.includes("1 m") && previewText.includes("2 m"), `unexpected preview text: ${previewText}`);
  await page.getByRole("button", { name: "Applica e ricalcola", exact: true }).click();
  await page.getByText("Modifiche applicate e FreeCAD ricalcolato.").waitFor();
  await table.getByText("2 m", { exact: true }).first().waitFor();
  await historySection.locator(".bluecad-freecad__source-badge--user", { hasText: "user" }).first().waitFor();
  await page.screenshot({ path: join(evidence, "freecad-params-applied.png"), fullPage: true });
  summary.screenshots.push("freecad-params-applied.png");
  summary.steps.push({ step: "preview_apply_and_user_history_badge", status: "pass" });

  // 4. Edit `width` to `999 mm` -> recompute failure triggers verified rollback and diagnostics.
  await widthInput.fill("999 mm");
  await page.getByRole("button", { name: "Anteprima modifiche", exact: true }).click();
  await page.locator(".bluecad-freecad__preview").waitFor();
  await page.getByRole("button", { name: "Applica e ricalcola", exact: true }).click();
  await page.getByText("Il documento non è stato modificato; il foglio è tornato allo stato precedente.").waitFor();
  await page.getByText("FREECAD_RECOMPUTE_FAILED").first().waitFor();
  await page.getByText(/Body/).first().waitFor();
  assert((await widthInput.inputValue()) === "2 m", "draft input did not restore to rolled-back value");
  await historySection.getByText("rolled_back").first().waitFor();
  await page.screenshot({ path: join(evidence, "freecad-params-rollback.png"), fullPage: true });
  summary.screenshots.push("freecad-params-rollback.png");
  summary.steps.push({ step: "recompute_failure_verified_rollback_and_history", status: "pass" });

  assert(summary.console_errors.length === 0, `console errors: ${JSON.stringify(summary.console_errors)}`);
  assert(summary.page_errors.length === 0, `page errors: ${JSON.stringify(summary.page_errors)}`);
  assert(summary.http_5xx.length === 0, `http 5xx: ${JSON.stringify(summary.http_5xx)}`);
  for (const requiredMethod of ["list_spreadsheets", "get_spreadsheet_params", "set_spreadsheet_params"]) {
    assert(mcpCalls.includes(requiredMethod), `MCP method ${requiredMethod} did not run`);
  }
  summary.passed = true;
  await writeFile(join(evidence, "summary.json"), JSON.stringify(summary, null, 2));
  await context.close();
} finally {
  await browser?.close();
  server.kill("SIGTERM");
  mcp.close();
  await log.close();
}
