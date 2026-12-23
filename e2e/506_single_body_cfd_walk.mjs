#!/usr/bin/env node
// Spec 506 criterion 5: clean-profile Chromium walk of the "no internal body" generic CFD path, from `/`, through
// visible controls: one-cylinder candidate (D 10 mm, L 300 mm) -> Design -> CFD -> Mesh (No internal body; inlet, outlet
// and enclosure wall only) -> run mesh -> Physics (solid-wall controls not applicable) -> laminar flow run -> results
// (solid_* observables "not applicable") -> change a setting and rerun.
//
// Authoring. The Design feature inspector builds hollow tubes only; a filled cylinder is a BlueCad `draft_body`, which
// enters through a chat sketch ("Salva come bozza in Design" -> "Use as starting point" -> "Attach geometry"). The one
// thing the walk does not do through the page is produce the agent's sketch itself (a model proposal): after the
// workspace exists, a Python seed in the same temporary data root records one assistant sketch holding a single assumed
// cylinder draft_body, exactly as e2e/cad_draft_bodies_walk.mjs does. Every step after that is a visible control. The
// walk only GETs public routes to cross-check what the page shows.
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/506_single_body_cfd_walk.mjs <evidence-dir> [<data-root-copy>]
//   # or set JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
//
// Env: see e2e/single_body_cfd_common.mjs (default port 8506).
import { spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import { assert, blocksFor, runProof, singleBodyCfdSteps } from "./single_body_cfd_common.mjs";

const DIAMETER_MM = 10;
const LENGTH_MM = 300;
const PROJECT = "Spec 506 Single Body Proof";
const COMPONENT = "Empty pipe";

// The agent's sketch: one assumed cylinder draft_body along x, recorded as an assistant chat interaction.
const SEED = [
  "import json, sys, uuid",
  "from app.core.database import initialize_database, open_sqlite_connection",
  "from app.modules.ai.settings import get_ai_settings",
  "from app.modules.ai.token_flow_service import create_flow_in_transaction",
  "from app.modules.workspace_actions.models import ActionOrigin, ActionRequest",
  "from app.modules.workspace_actions.service import submit",
  "ws_id, diameter, length = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])",
  "initialize_database()",
  "get_ai_settings()",
  "thread_id, inter_id = str(uuid.uuid4()), str(uuid.uuid4())",
  "with open_sqlite_connection() as conn:",
  "    conn.execute(\"INSERT INTO ai_threads (id, workspace_id, title, created_at, last_activity_at) VALUES (?, ?, 'Walk 506', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')\", (thread_id, ws_id))",
  "    f1 = create_flow_in_transaction(conn, task_kind='agent', requested_route_class='hermes:agent', workspace_id=ws_id)",
  "    conn.execute(\"UPDATE ai_flows SET state='complete' WHERE id=?\", (f1,))",
  "    conn.execute(\"INSERT INTO ai_thread_interactions (id, thread_id, request_id, request_digest, interaction_index, user_text, assistant_text, assistant_text_truncated, flow_id, persistence_state, created_at, updated_at) VALUES (?, ?, 'req-506', 'sha256:506', 1, 'Disegnami un tubo vuoto', 'Ecco il tubo come corpo pieno. Lo salvo come bozza?', 0, ?, 'captured', '2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z')\", (inter_id, thread_id, f1))",
  "    conn.commit()",
  "req = ActionRequest.model_validate({'surface':'bluecad','base_revision':'new','actions':[{'op':'render_sketch','name':'empty_pipe','draft_note':'Single cylinder, no internal body','mode':'3d','parts':[{'part_id':'pipe','kind':'draft_body','label':'pipe','params':{'shape':'cylinder','diameter':diameter,'length':length},'frame':{'origin':[0.0,0.0,0.0],'direction':[1.0,0.0,0.0]},'source':{'assumed':'walk geometry'}}]}]})",
  "out = submit(ws_id, req, ActionOrigin(kind='local', thread_id=thread_id, interaction_id=inter_id))",
  "assert out.state == 'applied' and out.sketch is not None, out",
  "print(json.dumps({'thread_id': thread_id, 'sketch_id': out.sketch.sketch_id}))",
].join("\n");

const about = {
  spec: "506",
  criterion: "5 (browser walk from `/`, no internal body)",
  geometry: { kind: "draft_body", shape: "cylinder", diameter_mm: DIAMETER_MM, length_mm: LENGTH_MM, blocks: blocksFor(DIAMETER_MM, LENGTH_MM) },
  seeded_outside_the_page: "one assistant sketch with a single assumed cylinder draft_body (the agent proposal)",
};

await runProof({ script: "506_single_body_cfd_walk.mjs", defaultPort: 8506, tmpPrefix: "jarvisos-506-data-", about }, async (proof) => {
  const { page, base, get, shot, step, backend, python, env } = proof;
  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  const stages = page.getByRole("navigation", { name: "Design stages" });
  const tree = page.getByRole("tree", { name: "Component model tree" });

  let ids = {};
  const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;

  const openDesign = async () => {
    await primaryNav.getByRole("link", { name: "Design", exact: true }).click();
    await stages.waitFor();
  };
  const openComponent = async () => {
    await tree.getByRole("treeitem", { name: new RegExp(`^${COMPONENT}\\b`) }).click();
  };

  // 1. Workspace from `/`.
  await step("create_workspace_from_root", async () => {
    await page.goto(`${base}/`, { waitUntil: "networkidle" });
    await page.getByLabel("Workspace name").fill(PROJECT);
    await page.getByRole("button", { name: "Create workspace", exact: true }).click();
    await primaryNav.waitFor();
    let project;
    for (let i = 0; i < 40 && !project; i++) {
      project = (await get("/workspaces")).find((item) => item.name === PROJECT);
      if (!project) await delay(250);
    }
    assert(project, "the UI-created workspace is not listed");
    const versions = await get(`/workspaces/${project.id}/design-versions`);
    ids = { project: project.id, version: versions.active_version_id };
    await shot("workspace-created-from-root");
    return { project_id: project.id, version_id: ids.version };
  });

  // 2. The one-cylinder draft body: the agent's sketch is recorded, then saved and used from the page.
  await step("author_one_cylinder_candidate", async () => {
    const seeded = spawnSync(python, ["-c", SEED, ids.project, String(DIAMETER_MM), String(LENGTH_MM)], {
      cwd: backend,
      env,
      encoding: "utf8",
    });
    assert(seeded.status === 0, `sketch seed failed: ${seeded.stderr}\n${seeded.stdout}`);
    await page.reload({ waitUntil: "networkidle" });

    await page.getByRole("button", { name: /open jarvis/i }).click();
    const expand = page.getByRole("dialog", { name: "Jarvis" }).getByRole("button", { name: "Expand" });
    if (await expand.isVisible().catch(() => false)) await expand.click();
    const jarvis = page.getByRole("complementary", { name: "Jarvis" });
    await jarvis.waitFor({ timeout: 60_000 });
    const history = jarvis.getByRole("button", { name: /conversations|history/i });
    if (await history.isVisible().catch(() => false)) {
      await history.click();
      await jarvis.getByRole("button", { name: /Walk 506/i }).click();
    }
    const card = jarvis.locator(".jarvis-cad-sketch-card").first();
    await card.waitFor({ timeout: 60_000 });
    await card.getByRole("button", { name: /Salva come bozza in Design/i }).click();
    await card.getByRole("button", { name: /Bozza salvata in Design/i }).waitFor({ timeout: 60_000 });
    await shot("sketch-saved-as-draft");

    await primaryNav.getByRole("link", { name: /^Design$/i }).click();
    await page.locator("summary", { hasText: /Design tools/i }).first().click();
    await page.getByRole("link", { name: /BlueCad/i }).first().click();
    await page.locator(".status-draft").first().waitFor({ timeout: 60_000 });
    await page.getByRole("button", { name: /Use as starting point/i }).click();
    await page.getByText(/Created ordinary design from draft/i).waitFor({ timeout: 60_000 });
    await page.locator(".status-draft").waitFor({ state: "detached", timeout: 60_000 });
    await shot("candidate-from-draft");
    return { thread: JSON.parse(seeded.stdout.trim().split("\n").pop()) };
  });

  // 3. Attach it to a Design component.
  await step("attach_candidate_to_design_component", async () => {
    await openDesign();
    await stages.getByRole("button", { name: "CAD", exact: true }).click();
    await page.getByLabel("Add a component").fill(COMPONENT);
    await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Add", exact: true }).click();
    await openComponent();
    const geometry = tree.getByRole("treeitem", { name: /^Geometry\b/ });
    if (await geometry.count()) await geometry.first().click();
    const attach = page.getByLabel("Attach BlueCad candidate");
    await attach.waitFor();
    await attach.locator("option", { hasText: /Agent-derived BLUECAD child of/ }).first().waitFor({ state: "attached", timeout: 60_000 });
    const options = await attach.locator("option").evaluateAll((all) =>
      all.map((o) => ({ value: o.value, text: o.textContent ?? "" })).filter((o) => o.value),
    );
    const ordinary = options.filter((o) => /Agent-derived BLUECAD child of/.test(o.text));
    assert(ordinary.length === 1, `expected one ordinary candidate from the draft, found ${JSON.stringify(options)}`);
    await attach.selectOption(ordinary[0].value);
    await page.getByRole("button", { name: "Attach geometry", exact: true }).click();
    const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
      (item) => item.name === COMPONENT,
    );
    assert(component, "component not listed");
    ids.component = component.id;
    let faces = null;
    for (let i = 0; i < 60 && !faces; i++) {
      faces = await get(`${compPath()}/cfd-mesh/faces`).catch(() => null);
      if (!faces) await delay(500);
    }
    assert(faces, "the attached candidate never exposed its faces");
    assert(faces.solids.length === 1, `expected one solid, found ${faces.solids.length}`);
    await shot("candidate-attached");
    return { component_id: component.id, candidate_part: faces.solids[0].part_id };
  });

  await singleBodyCfdSteps(proof, { ids, diameterMm: DIAMETER_MM, lengthMm: LENGTH_MM });
});
