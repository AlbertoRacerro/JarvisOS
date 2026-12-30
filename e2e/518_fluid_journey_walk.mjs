#!/usr/bin/env node
// Spec 518: clean-profile Chromium walk of the unified freeform Fluid journey from `/`,
// using visible controls only (no seeding).
//
// Reuses e2e/single_body_cfd_common.mjs (`runProof`: isolated temporary data root, port guard,
// operator registry build, clean-profile Chromium, evidence summary) and the two-body CAD
// setup from e2e/509_generic_cfd_fields_walk.mjs.
//
// Usage (run by coordinator with built frontend and OpenFOAM v2412 tools):
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/518_fluid_journey_walk.mjs <evidence-dir>
//   # or JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
//
// Env: JARVISOS_PROOF_PORT (8518; 8000 is refused), JARVISOS_PROOF_REGISTRY, JARVISOS_PROOF_CFD_ENV,
//      JARVISOS_PROOF_PYTHON, PLAYWRIGHT_MODULE.
import { resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { assert, runProof } from "./single_body_cfd_common.mjs";

const PROJECT = "Spec 518 Fluid Journey Proof";
const COMPONENT = "Annular duct";
const ENCLOSURE = { outer_d_mm: "200", wall_t_mm: "60", length_mm: "200" };
const BODY = { outer_d_mm: "20", wall_t_mm: "2", length_mm: "100" };
const BODY_PLACEMENT = ["50", "0", "70", "0"];
const CHANGED_LENGTH = "250";
const MESH_BLOCKS = "16 16 16";
const MEMORY_MB = 2048;
const FIRST_END_TIME = "15";
const RERUN_END_TIME = "25";
const RUN_TIMEOUT_MS = 10 * 60_000;

const evidence = process.argv[2] ? resolve(process.argv[2]) : "";

await runProof(
  {
    script: "518_fluid_journey_walk.mjs",
    defaultPort: 8518,
    tmpPrefix: "jarvisos-518-proof-",
    about: {
      spec: "518",
      title: "Unified freeform Fluid journey: single start, tolerance policy, live state, side-by-side comparison, staleness, legacy deep links",
      evidence_dir: evidence,
    },
  },
  async ({ page, base, get, shot, step }) => {
    let ids = {};
    const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;

    const primaryNav = page.getByRole("navigation", { name: /Primary|Principale/ });
    const stages = page.getByRole("navigation", { name: "Sezioni del progetto" });
    const tree = page.getByRole("tree", { name: "Component model tree" });
    const featureInspector = page.getByRole("region", { name: "Feature sequence" });
    const lineage = page.getByLabel("Geometry lineage");
    const journey = page.getByLabel("Percorso Fluido su forma libera");
    const statusBanner = journey.getByRole("region", { name: "Stato della prova" });
    const compareGrid = page.getByLabel("Confronto campi CFD 3D affiancati");

    const openDesign = async () => {
      const link = primaryNav.getByRole("link", { name: "Design", exact: true });
      if (await link.count()) await link.click();
    };
    const openModelStage = async (label) => {
      await stages.getByRole("button", { name: "Modello 3D", exact: true }).click();
      await stages.getByRole("button", { name: label, exact: true }).click();
    };
    const waitRenderFrames = () =>
      page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));

    const waitSequenceIdle = async (requestId) => {
      const deadline = Date.now() + RUN_TIMEOUT_MS;
      while (Date.now() < deadline) {
        const state = await get(`${compPath()}/fluid-starts/latest?request_id=${encodeURIComponent(requestId)}`);
        if (state && !state.active) return state;
        await delay(1000);
      }
      throw new Error(`fluid sequence ${requestId} timed out`);
    };

    // 1. Clean profile at `/` -> create workspace -> open Design via visible controls.
    await step("create_workspace_and_open_design_from_root", async () => {
      await page.context().addInitScript(() => {
        if (!("__proofInitialStorage" in window)) {
          window.__proofInitialStorage = [localStorage.length, sessionStorage.length];
        }
      });
      await page.goto(`${base}/`, { waitUntil: "networkidle" });
      const storageCounts = await page.evaluate(() => window.__proofInitialStorage);
      assert(storageCounts[0] === 0 && storageCounts[1] === 0, `expected clean storage on arrival, got ${storageCounts}`);
      await page.getByLabel("Workspace name").fill(PROJECT);
      await page.getByRole("button", { name: "Create workspace", exact: true }).click();
      await primaryNav.waitFor();
      await openDesign();
      const projects = await get("/workspaces");
      const project = projects.find((item) => item.name === PROJECT);
      assert(project && projects.length === 1, "expected exactly the UI-created workspace");
      const versions = await get(`/workspaces/${project.id}/design-versions`);
      ids = { project: project.id, version: versions.active_version_id };
      await shot("01-design-from-root");
      return { project_id: ids.project, version_id: ids.version };
    });

    // 2. Build two-body freeform CAD geometry (enclosure + internal obstacle).
    await step("build_two_solid_cad_geometry", async () => {
      await openModelStage("Geometria");
      await page.getByLabel("Aggiungi un componente").fill(COMPONENT);
      await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Aggiungi", exact: true }).click();
      await tree.getByRole("treeitem", { name: new RegExp(`^${COMPONENT}\\b`) }).click();
      const geomNode = tree.getByRole("treeitem", { name: /^Geometria\b/ });
      if (await geomNode.count()) await geomNode.first().click();
      await featureInspector.waitFor();
      await lineage.getByText("No geometry yet").waitFor();

      await featureInspector.getByRole("button", { name: "Add tube", exact: true }).click();
      for (const [k, v] of Object.entries(ENCLOSURE)) await featureInspector.locator(`#feature-tube_run_1-${k}`).fill(v);
      await featureInspector.getByRole("button", { name: "Add tube", exact: true }).click();
      for (const [k, v] of Object.entries(BODY)) await featureInspector.locator(`#feature-tube_run_2-${k}`).fill(v);
      await featureInspector.getByLabel("Placement tube_run_2").selectOption("free");
      for (const [i, value] of BODY_PLACEMENT.entries()) {
        await featureInspector.locator(`#placement-tube_run_2-${i}`).fill(value);
      }
      await featureInspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
      await lineage.getByText(/Feature history revision 1 /).waitFor({ timeout: 120_000 });
      await page.getByRole("region", { name: "Component viewport" }).locator("canvas").waitFor({ timeout: 120_000 });
      await page.getByText("Apro la geometria…").waitFor({ state: "hidden", timeout: 120_000 });
      await waitRenderFrames();
      const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
        (item) => item.name === COMPONENT,
      );
      assert(component, "created component missing");
      ids.component = component.id;
      await shot("02-cad-two-solids");
      return { component_id: component.id };
    });

    // 3. Open Fluido directly (no redirect), edit native mesh/flow settings & check residual_target policy.
    await step("open_fluid_and_check_residual_target_policy", async () => {
      await openModelStage("Fluido");
      await journey.waitFor({ timeout: 60_000 });

      const tolInput = journey.getByLabel("Numerics: residual_target", { exact: true });
      await tolInput.waitFor({ timeout: 30_000 });
      const initialTol = await tolInput.inputValue();
      assert(initialTol === "0.0001", `expected prefilled residual_target 0.0001, got ${initialTol}`);
      const journeyText = await journey.innerText();
      assert(journeyText.includes("valore suggerito"), "residual_target default should be labelled valore suggerito");

      // Edit tolerance and endTime in steady mode
      await tolInput.fill("0.00005");
      await journey.getByLabel("Numerics: endTime", { exact: true }).fill(FIRST_END_TIME);

      // Switch to twoPhaseEulerFoam -> residual_target replaced with inapplicable explanation
      const solverSelect = journey.getByLabel("Solver: solver_mode", { exact: true });
      await solverSelect.selectOption("twoPhaseEulerFoam");
      await journey.getByText(/Non applicabile a twoPhaseEulerFoam/).waitFor({ timeout: 10_000 });
      assert((await tolInput.count()) === 0, "residual_target input must be hidden for twoPhaseEulerFoam");
      await shot("03-twophase-residual-inapplicable");

      // Return to steady in the same open form -> prior edit and source are restored
      await solverSelect.selectOption("simpleFoam");
      await tolInput.waitFor({ timeout: 10_000 });
      const restoredTol = await tolInput.inputValue();
      assert(restoredTol === "0.00005", `expected restored residual_target 0.00005, got ${restoredTol}`);

      // Open Mesh fold and map the two enclosure end planes + native mesh settings
      await journey.locator("summary", { hasText: "Mesh e mappatura facce" }).click();
      const faces = await get(`${compPath()}/cfd-mesh/faces`);
      assert(faces.solids.length === 2, `expected 2 solids, found ${faces.solids.length}`);
      const planes = faces.solids
        .flatMap((solid) => solid.faces.map((f) => ({ ...f, part: solid.part_id })))
        .filter((face) => face.part === "tube_run_1" && /PLANE/i.test(face.type))
        .sort((a, b) => a.center[0] - b.center[0]);
      assert(planes.length === 2, `expected 2 enclosure end faces, found ${planes.length}`);
      await journey.getByLabel(`Fluid role of face ${planes[0].id}`, { exact: true }).selectOption({ label: "Inlet" });
      await journey.getByLabel(`Fluid role of face ${planes[1].id}`, { exact: true }).selectOption({ label: "Outlet" });
      await journey.getByLabel("Impostazioni mesh: blocks", { exact: true }).fill(MESH_BLOCKS);
      await journey.getByLabel("Limiti esecuzione mesh: memory_bytes", { exact: true }).fill(String(MEMORY_MB * 1024 * 1024));
      await shot("04-fluid-ready-to-start");
    });

    // 4. One coordinated start -> live stage, elapsed, ETA, logs -> finish.
    let firstRunId;
    await step("single_start_live_progress_and_finish", async () => {
      let sentBody = null;
      const onRequest = (req) => {
        if (req.method() === "POST" && req.url().endsWith("/fluid-starts")) {
          try { sentBody = JSON.parse(req.postData() ?? "{}"); } catch { /* ignore */ }
        }
      };
      page.on("request", onRequest);
      try {
        await journey.getByRole("button", { name: "Avvia la prova", exact: true }).click();
        await statusBanner.waitFor({ timeout: 30_000 });
        await shot("05-live-progress");

        assert(sentBody && sentBody.request_id, "fluid-starts POST must include request_id");
        assert(sentBody.flow?.values?.residual_target === 0.00005, "submitted steady payload must include edited residual_target");
        assert(sentBody.flow?.sources?.residual_target === "user", "submitted steady payload must include user source for residual_target");

        const bannerText = await statusBanner.innerText();
        assert(
          bannerText.includes("Passati:") && bannerText.includes("Tempo rimasto:"),
          `live banner missing elapsed/ETA fields: ${bannerText}`,
        );

        const ended = await waitSequenceIdle(sentBody.request_id);
        assert(ended.flow_state === "finished", `expected finished flow, got ${JSON.stringify(ended)}`);
        firstRunId = ended.flow_run_id;
        await page.reload();
        await journey.waitFor({ timeout: 30_000 });
        await shot("06-first-run-finished");
        return { first_run_id: firstRunId, request_id: sentBody.request_id };
      } finally {
        page.off("request", onRequest);
      }
    });

    // 5. Edit one value from the finished run, rerun, and verify side-by-side comparison on the part.
    let secondRunId;
    await step("edit_rerun_and_side_by_side_comparison", async () => {
      const rerunBtn = page.getByRole("button", { name: "Modifica e rilancia", exact: true }).first();
      await rerunBtn.waitFor({ timeout: 30_000 });
      await rerunBtn.click();
      await journey.getByLabel("Numerics: endTime", { exact: true }).fill(RERUN_END_TIME);

      const startPromise = page.waitForResponse(
        (res) => res.request().method() === "POST" && res.url().endsWith("/fluid-starts"),
        { timeout: 30_000 },
      );
      await journey.getByRole("button", { name: "Avvia nuova prova", exact: true }).click();
      const started = await (await startPromise).json();
      assert(started.source_run_id === firstRunId, `expected source_run_id ${firstRunId}, got ${started.source_run_id}`);

      const ended = await waitSequenceIdle(started.request_id);
      assert(ended.flow_state === "finished", `expected finished rerun, got ${JSON.stringify(ended)}`);
      secondRunId = ended.flow_run_id;

      await page.goto(`${base}/design/project?stage=cfd&component=${encodeURIComponent(ids.component)}&node=results&compare=${encodeURIComponent(`${secondRunId},${firstRunId}`)}`);
      await compareGrid.waitFor({ timeout: 30_000 });
      const scaleText = await page.getByLabel("Scala comune e compatibilità").innerText();
      assert(scaleText.includes("Scala comune") || scaleText.includes("non confrontabile"), `missing scale status: ${scaleText}`);
      const compatText = await page.getByLabel("Compatibilità tra le due prove").innerText();
      assert(compatText.includes("Geometria:") && compatText.includes("Mesh / griglia:"), `missing compatibility details: ${compatText}`);
      await shot("07-side-by-side-comparison");
      return { second_run_id: secondRunId };
    });

    // 6. Change geometry and verify older runs read as stale.
    await step("geometry_edit_stales_older_runs", async () => {
      await openModelStage("Geometria");
      await tree.getByRole("treeitem", { name: /^Geometria\b/ }).click();
      await featureInspector.locator("#feature-tube_run_1-length_mm").fill(CHANGED_LENGTH);
      await featureInspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
      await lineage.getByText(/Feature history revision 2 /).waitFor({ timeout: 120_000 });
      await page.goto(`${base}/design/project?stage=cfd&component=${encodeURIComponent(ids.component)}&node=results&compare=${encodeURIComponent(`${secondRunId},${firstRunId}`)}`);
      await compareGrid.waitFor({ timeout: 30_000 });
      const alerts = await compareGrid.getByRole("alert").allInnerTexts();
      assert(alerts.some((text) => /Obsoleta/i.test(text)), `expected stale alert after geometry change, got: ${JSON.stringify(alerts)}`);
      await shot("08-stale-after-geometry-edit");
    });

    // 7. Legacy deep links remain reachable with settings, sources, and evidence.
    await step("legacy_deep_links_work", async () => {
      await page.goto(`${base}/design/project?stage=cfd&component=${encodeURIComponent(ids.component)}&node=mesh`);
      await page.getByRole("region", { name: "Mesh setup" }).waitFor({ timeout: 30_000 });
      await page.goto(`${base}/design/project?stage=cfd&component=${encodeURIComponent(ids.component)}&node=physics&run=${encodeURIComponent(firstRunId)}`);
      await page.getByRole("region", { name: "Generic CFD physics setup" }).waitFor({ timeout: 30_000 });
      await page.goto(`${base}/design/project?stage=cfd&component=${encodeURIComponent(ids.component)}&node=studies`);
      await journey.waitFor({ timeout: 30_000 });
      await shot("09-legacy-deep-links-ok");
    });

    // Note: backend kill/restart during a live parallel flow is proven by the backend real-process tests
    // (backend/tests/test_518_fluid_start.py and backend/tests/test_518_run_ownership.py); single_body_cfd_common.mjs
    // owns a single backend process for the browser walk.
    return {
      first_run_id: firstRunId,
      second_run_id: secondRunId,
      note: "Coordinator runs real OpenFOAM proof and verifies backend kill/restart separately.",
    };
  },
);
