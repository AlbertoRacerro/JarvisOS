#!/usr/bin/env node
// Spec 500: clean-profile Chromium walk. From /, navigate to Design -> Materials via visible controls,
// verify "manca il dato", add a material, add/edit a property, and verify assistant provenance + one-click Undo.
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_PYTHON=<backend venv python> node e2e/materials_library_walk.mjs <evidence-dir>
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { openSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";

if (process.argv.includes("--help")) {
  console.log("node e2e/materials_library_walk.mjs <evidence-dir>");
  process.exit(0);
}
const { chromium } = await import(process.env.PLAYWRIGHT_MODULE ?? "playwright");
const root = resolve(new URL("../", import.meta.url).pathname);
const backend = join(root, "backend");
const python = process.env.JARVISOS_PROOF_PYTHON ?? join(backend, ".venv/bin/python");
const port = Number(process.env.JARVISOS_PROOF_PORT ?? 8500);
const base = `http://127.0.0.1:${port}`;
if (!process.argv[2]) throw new Error("usage: materials_library_walk.mjs <evidence-dir>");
const evidence = resolve(process.argv[2]);
const assert = (ok, message) => { if (!ok) throw new Error(message); };
await mkdir(evidence, { recursive: true });

const dataRoot = await mkdtemp(join(tmpdir(), "jarvisos-500-data-"));
const env = {
  ...process.env,
  PYTHONPATH: backend,
  JARVISOS_DATA_ROOT: dataRoot,
  JARVISOS_AGY_BIN: "/nonexistent/agy",
  JARVISOS_CODEX_BIN: "/nonexistent/codex",
  JARVISOS_AGENT_RELAY_BIN: "/nonexistent/agent-relay",
};

await new Promise((ok, fail) => {
  const probe = createServer()
    .once("error", () => fail(new Error(`port ${port} is in use`)))
    .once("listening", () => probe.close(ok))
    .listen(port, "127.0.0.1");
});

const seedScript = `
from app.core.database import initialize_database
from app.modules.workspaces.service import create_workspace, default_workspace_payload

initialize_database()
ws = create_workspace(default_workspace_payload())
print(ws.id)
`;
const seeded = spawnSync(python, ["-c", seedScript], { cwd: root, env, encoding: "utf8" });
if (seeded.status !== 0) {
  throw new Error(`Seed failed: ${seeded.stderr || seeded.stdout}`);
}
const workspaceId = seeded.stdout.trim().split("\n").pop();

const logFd = openSync(join(evidence, "backend.log"), "w");
const server = spawn(
  python,
  ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(port)],
  { cwd: backend, env, stdio: ["ignore", logFd, logFd] },
);

const pageErrors = [];
const http5xx = [];
let browser;

try {
  let ready = false;
  for (let i = 0; i < 60; i += 1) {
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) { ready = true; break; }
    } catch { /* wait */ }
    await delay(250);
  }
  assert(ready, "Backend did not become ready in time");

  browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.on("pageerror", (err) => pageErrors.push(String(err)));
  page.on("response", (res) => { if (res.status() >= 500) http5xx.push(`${res.status()} ${res.url()}`); });

  await page.goto(base, { waitUntil: "networkidle" });
  await page.getByRole("link", { name: "Design" }).click();
  await page.getByRole("button", { name: "Materials" }).click();

  const panel = page.getByRole("region", { name: "Materials" });
  await panel.waitFor({ state: "visible" });
  await panel.getByRole("button", { name: /PET/i }).waitFor({ state: "visible" });
  const panelText = await panel.innerText();
  assert(panelText.includes("manca il dato"), "Expected missing properties to render as 'manca il dato'");
  await page.screenshot({ path: join(evidence, "01-materials-seeded.png") });

  // Add a new material via visible form
  const addForm = panel.getByRole("form", { name: "Add material" });
  await addForm.getByLabel("Name").fill("PMMA");
  await addForm.getByLabel("Family").selectOption("polymer");
  await addForm.getByLabel("Notes").fill("Polymethyl methacrylate");
  await addForm.getByRole("button", { name: "Add material" }).click();
  await panel.getByRole("heading", { name: "PMMA" }).waitFor({ state: "visible" });

  // Add a custom property via visible form
  const propForm = panel.getByRole("form", { name: "Edit or add property" });
  await propForm.getByLabel("Property key").fill("thermal_conductivity");
  await propForm.getByLabel("Label").fill("Thermal conductivity");
  await propForm.getByLabel("Value").fill("0.19");
  await propForm.getByLabel("Unit").fill("W/(m*K)");
  await propForm.getByLabel("Source").fill("Polymer Handbook");
  await propForm.getByRole("button", { name: "Save property" }).click();
  await panel.getByText("0.19").waitFor({ state: "visible" });
  await page.screenshot({ path: join(evidence, "02-materials-added-prop.png") });

  // Simulate assistant edit using Hermes materials_tool, then verify badge + one-click Undo in UI
  const assistantScript = `
from app.modules.agents.hermes.materials_tool import dispatch_materials_act_tool
from app.modules.ai.agent_contracts import StructuredToolCall

call = StructuredToolCall(
    call_id="walk-1",
    capability_id="jarvis.materials_act",
    grant_id="g1",
    correlation_id="corr-walk-1",
    requested_at="2026-12-21T00:00:00Z",
    deadline_at="2026-12-21T00:05:00Z",
    arguments={
        "op": "upsert_properties",
        "material_id": "pmma",
        "properties": [{
            "key": "unit_price_kg",
            "category": "cost",
            "label": "Unit price",
            "value": 3.5,
            "unit": "EUR/kg",
            "source": "Generic polymer price index",
        }],
    },
)
payload, err = dispatch_materials_act_tool(call, "${workspaceId}", "")
assert err == "", err
`;
  const assist = spawnSync(python, ["-c", assistantScript], { cwd: root, env, encoding: "utf8" });
  if (assist.status !== 0) {
    throw new Error(`Assistant write failed: ${assist.stderr || assist.stdout}`);
  }

  await page.reload({ waitUntil: "networkidle" });
  await panel.getByRole("button", { name: /PMMA/i }).click();
  await panel.getByText("scritto dall'assistente", { exact: true }).waitFor({ state: "visible" });
  const unitPriceRow = panel.locator("tr", { hasText: "Unit price" });
  await unitPriceRow.getByRole("cell", { name: "3.5", exact: true }).waitFor({ state: "visible" });
  await unitPriceRow.getByText(/assistant/i).waitFor({ state: "visible" });
  await page.screenshot({ path: join(evidence, "03-materials-assistant-badge.png") });

  await panel.getByRole("button", { name: "Undo assistant edit" }).click();
  await panel.getByText("Reverted last assistant materials edit.").waitFor({ state: "visible" });
  await unitPriceRow.getByRole("cell", { name: "3.5", exact: true }).waitFor({ state: "detached" });
  await unitPriceRow.getByRole("cell", { name: "manca il dato", exact: true }).first().waitFor({ state: "visible" });
  await unitPriceRow.getByRole("button", { name: "Fill", exact: true }).waitFor({ state: "visible" });
  await panel.getByText("Thermal conductivity").waitFor({ state: "visible" });
  await panel.getByText("0.19").waitFor({ state: "visible" });
  await page.screenshot({ path: join(evidence, "04-materials-after-undo.png") });

  assert(pageErrors.length === 0, `Page errors: ${pageErrors.join("; ")}`);
  assert(http5xx.length === 0, `HTTP 5xx errors: ${http5xx.join("; ")}`);

  await writeFile(
    join(evidence, "summary.json"),
    JSON.stringify({ ok: true, workspaceId, pageErrors, http5xx }, null, 2),
    "utf8",
  );
  console.log("materials_library_walk.mjs PASSED");
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await rm(dataRoot, { recursive: true, force: true });
}
