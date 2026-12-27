#!/usr/bin/env node
// Spec 509: clean-profile Chromium walk of generic CFD 3D surface & cutting-plane fields from `/`,
// using visible controls only (no seeding).
//
// Reuses:
//   - e2e/single_body_cfd_common.mjs (`runProof`: isolated temporary data root, port guard,
//     e2e/cfd_operator_registry.py build, clean-profile Chromium, evidence summary)
//   - e2e/generic_cfd_flow_heat_walk.mjs two-body enclosure + internal obstacle setup
//   - e2e/509_vtk_compare.py independent native OpenFOAM v2412 ASCII VTK comparator
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<registry.yaml> node e2e/509_generic_cfd_fields_walk.mjs <evidence-dir>
//   # or JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
//
// Env: JARVISOS_PROOF_PORT (8509; 8000 is refused), JARVISOS_PROOF_REGISTRY, JARVISOS_PROOF_CFD_ENV,
//      JARVISOS_PROOF_PYTHON (backend/.venv/bin/python), PLAYWRIGHT_MODULE.
import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { assert, runProof } from "./single_body_cfd_common.mjs";

// Two-body enclosure + internal obstacle geometry from e2e/generic_cfd_flow_heat_walk.mjs.
const ENCLOSURE = { outer_d_mm: "200", wall_t_mm: "60", length_mm: "200" };
const BODY = { outer_d_mm: "20", wall_t_mm: "2", length_mm: "100" };
const BODY_PLACEMENT = ["50", "0", "70", "0"];
const CHANGED_LENGTH = "250";
const MESH_BLOCKS = "16 16 16";
const MEMORY_MB = 2048;
const RHO_REF = 998.2;
const END_TIME = "15";
const PROJECT = "Spec 509 3D Fields Proof";
const COMPONENT = "Annular duct";
const RUN_TIMEOUT_MS = 10 * 60_000;

const root = resolve(new URL("../", import.meta.url).pathname);
const evidence = process.argv[2] ? resolve(process.argv[2]) : "";

const shortDigest = (digest) => String(digest ?? "").replace(/^sha256:/, "").slice(0, 12);

// Parse Italian-formatted numbers (e.g. "1.234,5" or "-0,05") emitted by space3dLogic.ts `number()`.
function parseItalianNumber(text) {
  const cleaned = String(text ?? "").trim().replace(/\u00a0|\s/g, "").replace(/\./g, "").replace(",", ".");
  assert(cleaned.length > 0, `empty Italian number from ${JSON.stringify(text)}`);
  const value = Number(cleaned);
  assert(Number.isFinite(value), `could not parse Italian number from ${JSON.stringify(text)}`);
  return value;
}

function parseProbeCoords(whereText) {
  const match = whereText.trim().match(/^([^\s·]+)\s+·\s+\(([^)]+)\)\s+m$/);
  assert(match, `unexpected probe location text: ${JSON.stringify(whereText)}`);
  const parts = match[2].split(", ");
  assert(parts.length === 3, `expected 3 CAD coordinates in ${JSON.stringify(whereText)}`);
  return { surface: match[1], cad: parts.map(parseItalianNumber) };
}

// Parse a binary glTF (.glb) to extract world-space vertex bounds (glTF Y-up metres) without touching product code.
function glbBounds(buffer) {
  const view = new DataView(buffer.buffer, buffer.byteOffset, buffer.byteLength);
  assert(view.getUint32(0, true) === 0x46546c67, "invalid GLB magic header");
  const chunk0Len = view.getUint32(12, true);
  assert(view.getUint32(16, true) === 0x4e4f534a, "GLB chunk 0 is not JSON");
  const gltf = JSON.parse(new TextDecoder("utf-8").decode(buffer.subarray(20, 20 + chunk0Len)));
  const accessors = gltf.accessors ?? [];
  const meshes = gltf.meshes ?? [];
  const nodes = gltf.nodes ?? [];
  const sceneIdx = gltf.scene ?? 0;
  const rootNodes = gltf.scenes?.[sceneIdx]?.nodes ?? [];

  const matMul = (a, b) => {
    const out = new Array(16).fill(0);
    for (let col = 0; col < 4; col++) {
      for (let row = 0; row < 4; row++) {
        for (let k = 0; k < 4; k++) out[col * 4 + row] += a[k * 4 + row] * b[col * 4 + k];
      }
    }
    return out;
  };
  const nodeMatrix = (node) => {
    if (Array.isArray(node.matrix) && node.matrix.length === 16) return node.matrix;
    const [tx, ty, tz] = node.translation ?? [0, 0, 0];
    const [qx, qy, qz, qw] = node.rotation ?? [0, 0, 0, 1];
    const [sx, sy, sz] = node.scale ?? [1, 1, 1];
    const x2 = qx + qx, y2 = qy + qy, z2 = qz + qz;
    const xx = qx * x2, xy = qx * y2, xz = qx * z2;
    const yy = qy * y2, yz = qy * z2, zz = qz * z2;
    const wx = qw * x2, wy = qw * y2, wz = qw * z2;
    return [
      (1 - (yy + zz)) * sx, (xy + wz) * sx, (xz - wy) * sx, 0,
      (xy - wz) * sy, (1 - (xx + zz)) * sy, (yz + wx) * sy, 0,
      (xz + wy) * sz, (yz - wx) * sz, (1 - (xx + yy)) * sz, 0,
      tx, ty, tz, 1,
    ];
  };
  const applyMat = (m, [x, y, z]) => [
    m[0] * x + m[4] * y + m[8] * z + m[12],
    m[1] * x + m[5] * y + m[9] * z + m[13],
    m[2] * x + m[6] * y + m[10] * z + m[14],
  ];

  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  const visit = (nodeIdx, parentMat) => {
    const node = nodes[nodeIdx];
    const world = matMul(parentMat, nodeMatrix(node));
    if (typeof node.mesh === "number") {
      for (const prim of meshes[node.mesh]?.primitives ?? []) {
        const posIdx = prim.attributes?.POSITION;
        const acc = typeof posIdx === "number" ? accessors[posIdx] : null;
        if (!acc?.min || !acc?.max) continue;
        for (const x of [acc.min[0], acc.max[0]]) {
          for (const y of [acc.min[1], acc.max[1]]) {
            for (const z of [acc.min[2], acc.max[2]]) {
              const p = applyMat(world, [x, y, z]);
              for (let k = 0; k < 3; k++) {
                min[k] = Math.min(min[k], p[k]);
                max[k] = Math.max(max[k], p[k]);
              }
            }
          }
        }
      }
    }
    for (const child of node.children ?? []) visit(child, world);
  };
  const identity = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
  for (const idx of rootNodes) visit(idx, identity);
  assert(Number.isFinite(min[0]), "GLB had no POSITION accessor bounds");
  return { min, max };
}

function fieldBoundsGltfFromPayload(payload) {
  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  for (const surf of payload.surfaces) {
    for (const [cx, cy, cz] of surf.points) {
      const [gx, gy, gz] = [cx, cz, -cy];
      min[0] = Math.min(min[0], gx); min[1] = Math.min(min[1], gy); min[2] = Math.min(min[2], gz);
      max[0] = Math.max(max[0], gx); max[1] = Math.max(max[1], gy); max[2] = Math.max(max[2], gz);
    }
  }
  return { min, max };
}

async function runNativeVtkCompare(python, tmpDir, tag, payload, caseDir, { expectSurfaces, forbidSurfaces = [] }) {
  const payloadFile = join(tmpDir, `${tag}.json`);
  const reportFile = join(evidence, `vtk_comparison_${tag}.json`);
  await writeFile(payloadFile, JSON.stringify(payload));
  const args = [
    join(root, "e2e/509_vtk_compare.py"),
    "--payload", payloadFile,
    "--case", caseDir,
    "--expect-surfaces", expectSurfaces.join(","),
    "--out", reportFile,
  ];
  if (forbidSurfaces.length) args.push("--forbid-surfaces", forbidSurfaces.join(","));
  const res = spawnSync(python, args, { encoding: "utf8" });
  assert(res.status === 0, `native VTK comparison (${tag}) failed:\n${res.stderr}\n${res.stdout}`);
  return JSON.parse(res.stdout);
}

const about = {
  spec: "509",
  geometry: { enclosure: ENCLOSURE, body: BODY, body_placement: BODY_PLACEMENT, blocks: MESH_BLOCKS },
  seeded: [],
};

await runProof(
  { script: "509_generic_cfd_fields_walk.mjs", defaultPort: 8509, tmpPrefix: "jarvisos-509-data-", about },
  async ({ page, base, get, shot, view, step, python, env }) => {
    const httpErrors = [];
    const consoleErrors = [];
    page.on("response", (response) => {
      if (response.status() >= 400) {
        httpErrors.push(`${response.status()} ${response.request().method()} ${response.url().replace(base, "")}`);
      }
    });
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });

    const tmpDir = await mkdtemp(join(tmpdir(), "jarvisos-509-payloads-"));
    try {
      const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
      const stages = page.getByRole("navigation", { name: "Sezioni del progetto" });
      const tree = page.getByRole("tree", { name: "Component model tree" });
      const featureInspector = page.getByRole("region", { name: "Feature inspector" });
      const lineage = featureInspector.getByRole("status").first();
      const meshSetup = page.getByRole("region", { name: "Mesh setup" });
      const meshRunsRegion = page.getByRole("region", { name: "Mesh runs" });
      const faceTable = meshSetup.getByRole("table", { name: "Face roles" });
      const physicsSetup = page.getByRole("region", { name: "Generic CFD physics setup" });
      const ppSetup = page.getByRole("region", { name: "Generic CFD 3D post-process setup" });
      const physicsRunsRegion = page.getByRole("region", { name: "Generic CFD runs" });
      const physicsRunsTable = page.getByRole("table", { name: "Generic CFD flow and heat runs" });
      const space3d = page.getByRole("region", { name: "Pezzo in 3D" });
      const resultsDock = page.getByRole("region", { name: "Risultati CFD 3D" });

      let ids = {};
      const compPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}/components/${ids.component}`;
      const settingControl = (tableTitle, name) => physicsSetup.getByLabel(`${tableTitle}: ${name}`, { exact: true });
      const physicsRunRow = (runId) => physicsRunsTable.locator(`tr[title='${runId}']`);
      const genericRuns = () => get(`${compPath()}/generic-cfd-runs`);

      const openDesign = async () => {
        await primaryNav.getByRole("link", { name: "Design", exact: true }).click();
        await stages.waitFor();
      };
      const openModelStage = async (label) => {
        const modelBtn = stages.getByRole("button", { name: "Modello 3D", exact: true });
        if ((await modelBtn.getAttribute("aria-current")) !== "page") await modelBtn.click();
        await stages.getByRole("button", { name: label, exact: true }).click();
      };
      const openMesh = async () => {
        await openModelStage("Fluido");
        await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
        await faceTable.waitFor({ timeout: 60_000 });
      };
      const openPhysics = async () => {
        await openModelStage("Fluido");
        await tree.getByRole("treeitem", { name: /^Fisica\b/ }).click();
        await physicsSetup.getByLabel("Checked Spec 478 mesh run", { exact: true }).waitFor({ timeout: 60_000 });
      };
      const openResults = async () => {
        await openModelStage("Fluido");
        await tree.getByRole("treeitem", { name: /^Risultati\b/ }).click();
        await space3d.waitFor({ timeout: 60_000 });
      };

      const waitRenderFrames = () =>
        page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));

      const startAndAwaitRun = async (fetchRuns, trigger, tableLabel, statusCol) => {
        const known = new Set((await fetchRuns()).map((item) => item.run_id));
        await trigger();
        let runId;
        for (let i = 0; i < 40 && !runId; i++) {
          runId = (await fetchRuns()).find((item) => !known.has(item.run_id))?.run_id;
          if (!runId) await delay(250);
        }
        assert(runId, "started run was not listed");
        await page.waitForFunction(
          ([label, id, col]) =>
            /Finished|Failed/i.test(
              document.querySelector(`table[aria-label='${label}'] tr[title='${id}'] td:nth-child(${col})`)?.textContent ?? "",
            ),
          [tableLabel, runId, statusCol],
          { timeout: RUN_TIMEOUT_MS, polling: 500 },
        );
        return runId;
      };

      const saveCuttingPlane = async ({ name, point, normal, addFirst = false }) => {
        if (addFirst) await ppSetup.getByRole("button", { name: "Add cutting plane", exact: true }).click();
        await ppSetup.getByLabel("Plane 1 name", { exact: true }).fill(name);
        for (const [axis, axisName] of ["x", "y", "z"].entries()) {
          await ppSetup.getByLabel(`Plane 1 point ${axisName}`, { exact: true }).fill(point[axis]);
        }
        for (const [axis, axisName] of ["nx", "ny", "nz"].entries()) {
          await ppSetup.getByLabel(`Plane 1 normal ${axisName}`, { exact: true }).fill(normal[axis]);
        }
        await ppSetup.getByRole("button", { name: "Save 3D post-process setup", exact: true }).click();
        await ppSetup.getByText("3D post-process settings saved (solver setup digest unchanged).").waitFor({ timeout: 30_000 });
      };

      const captureFields3d = async (runId, action) => {
        const fieldsPromise = page.waitForResponse(
          (res) => res.request().method() === "GET" && res.url().endsWith(`/generic-cfd-runs/${runId}/fields-3d`),
          { timeout: 60_000 },
        );
        await action();
        const res = await fieldsPromise;
        assert(res.ok(), `fields-3d HTTP ${res.status()}`);
        return res.json();
      };

      const assertFieldLegend = async (fieldLabel, { unit, expectRho = false, forbidRho = false, forbidUnit = null }) => {
        await space3d.getByRole("group", { name: "Campo mostrato" }).getByRole("button", { name: fieldLabel, exact: true }).click();
        const scaleText = await space3d.getByLabel("Scala dei colori").innerText();
        assert(scaleText.includes(unit), `${fieldLabel} legend missing ${unit}: ${scaleText}`);
        if (expectRho) {
          assert(scaleText.includes(`convertito con ρ_ref = ${RHO_REF} kg/m³`), `${fieldLabel} legend missing rho_ref attribution`);
        }
        if (forbidRho) {
          assert(!scaleText.includes("convertito con ρ_ref"), `${fieldLabel} legend unexpectedly showed rho_ref`);
        }
        if (forbidUnit) {
          assert(!scaleText.includes(forbidUnit), `${fieldLabel} legend showed unconverted ${forbidUnit}`);
        }
      };

      const setSurfaceVisibility = async (visibleNames) => {
        const group = space3d.getByRole("group", { name: "Superfici e piani di taglio" });
        const buttons = group.getByRole("button");
        const count = await buttons.count();
        for (let i = 0; i < count; i++) {
          const btn = buttons.nth(i);
          const label = (await btn.innerText()).trim();
          const want = visibleNames.includes(label);
          const pressed = (await btn.getAttribute("aria-pressed")) === "true";
          if (pressed !== want) await btn.click();
        }
        await waitRenderFrames();
      };

      const probeCanvas = async (wherePattern, fallbackViewLabel = null) => {
        const canvas = space3d.getByRole("img", { name: /Pezzo in 3D/ });
        await canvas.scrollIntoViewIfNeeded();
        const trySweep = async () => {
          const box = await canvas.boundingBox();
          assert(box && box.width > 50 && box.height > 50, "3D canvas has empty bounding box");
          for (const yf of [0.5, 0.42, 0.58, 0.35, 0.65, 0.72]) {
            for (const xf of [0.5, 0.42, 0.58, 0.34, 0.66, 0.28, 0.72]) {
              const px = box.x + box.width * xf;
              const py = box.y + box.height * yf;
              await page.mouse.move(px, py);
              const probe = space3d.locator(".space3d__probe");
              if (await probe.isVisible().catch(() => false)) {
                const valueText = (await probe.locator("strong").innerText()).trim();
                const whereText = (await probe.locator("span").innerText()).trim();
                if (wherePattern.test(whereText)) {
                  await page.mouse.click(px, py);
                  const afterClickWhere = (await probe.locator("span").innerText()).trim();
                  assert(wherePattern.test(afterClickWhere), `click probe shifted unexpectedly: ${afterClickWhere}`);
                  return { valueText, whereText: afterClickWhere, ...parseProbeCoords(afterClickWhere) };
                }
              }
            }
          }
          return null;
        };
        let hit = await trySweep();
        if (!hit && fallbackViewLabel) {
          await space3d.getByRole("group", { name: "Punto di vista" }).getByRole("button", { name: fallbackViewLabel, exact: true }).click();
          await waitRenderFrames();
          hit = await trySweep();
        }
        assert(hit, `could not probe surface matching ${wherePattern}`);
        return hit;
      };

      // 1. Clean profile at `/` -> create workspace -> navigate to Design via visible controls.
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
        const activeVer = versions.versions.find((v) => v.id === versions.active_version_id);
        assert(activeVer?.data_workspace_id, "active design version lacks data_workspace_id");
        ids = { project: project.id, version: versions.active_version_id, dataWorkspace: activeVer.data_workspace_id };
        await shot("design-from-root");
        return { project_id: ids.project, version_id: ids.version, data_workspace_id: ids.dataWorkspace };
      });

      // 2. Two-body CAD geometry (enclosure + internal obstacle) matching generic_cfd_flow_heat_walk.mjs.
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
        const component = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
          (item) => item.name === COMPONENT,
        );
        assert(component, "created component missing");
        ids.component = component.id;
        await shot("cad-two-solids");
        return { component_id: component.id };
      });

      // 3. Mesh the two-body geometry (Inlet, Outlet, Enclosure wall, Solid wall).
      let meshRunId;
      await step("mesh_two_solid_geometry", async () => {
        await openMesh();
        await meshSetup.getByRole("button", { name: "Swap enclosure and body", exact: true }).waitFor();
        const faces = await get(`${compPath()}/cfd-mesh/faces`);
        assert(faces.solids.length === 2, `expected 2 solids, found ${faces.solids.length}`);
        const planes = faces.solids
          .flatMap((solid) => solid.faces.map((f) => ({ ...f, part: solid.part_id })))
          .filter((face) => face.part === "tube_run_1" && /PLANE/i.test(face.type))
          .sort((a, b) => a.center[0] - b.center[0]);
        assert(planes.length === 2, `expected 2 enclosure end faces, found ${planes.length}`);
        await meshSetup.getByLabel(`Role of face ${planes[0].id}`, { exact: true }).selectOption({ label: "Inlet" });
        await meshSetup.getByLabel(`Role of face ${planes[1].id}`, { exact: true }).selectOption({ label: "Outlet" });
        await meshSetup.getByLabel("Mesh settings: blocks", { exact: true }).fill(MESH_BLOCKS);
        await meshSetup.getByLabel("Run limits: memory_bytes", { exact: true }).fill(String(MEMORY_MB * 1024 * 1024));
        await meshSetup.getByRole("button", { name: "Save mesh setup", exact: true }).click();
        await meshSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 120_000 });

        meshRunId = await startAndAwaitRun(
          () => get(`${compPath()}/cfd-mesh-runs`),
          () => meshRunsRegion.getByRole("button", { name: "Run mesh", exact: true }).click(),
          "Mesh runs of the saved setup",
          2,
        );
        const record = (await get(`${compPath()}/cfd-mesh-runs`)).find((item) => item.run_id === meshRunId);
        assert(record.state === "finished" && record.mesh?.status === "meshed", `mesh failed: ${JSON.stringify(record)}`);
        await view("checked-mesh-finished", meshRunsRegion);
        return { mesh_run_id: meshRunId, cells: record.mesh.cells };
      });

      // 4. Configure buoyantBoussinesqSimpleFoam + initial cutting plane mid_x (x = 0.1 m, normal [1, 0, 0]).
      let setupBeforeRun;
      let ppBeforeRun;
      await step("configure_physics_and_initial_cutting_plane", async () => {
        await openPhysics();
        assert((await physicsSetup.getByLabel("Checked Spec 478 mesh run", { exact: true }).inputValue()) === meshRunId);

        await settingControl("Solver", "solver_mode").selectOption("buoyantBoussinesqSimpleFoam");
        await settingControl("Turbulence", "simulationType").selectOption("RAS");
        await settingControl("Turbulence", "RASModel").selectOption("kOmegaSST");
        await settingControl("Inlet boundary", "inlet_velocity_m_s").fill("0.2");
        await settingControl("Solid wall boundary", "solid_wall_thermal_mode").selectOption("fixed_heat_flux");
        await settingControl("Solid wall boundary", "solid_wall_heat_flux_w_m2").fill("5000");
        await settingControl("Numerics", "endTime").fill(END_TIME);
        await settingControl("Numerics", "writeInterval").fill(END_TIME);
        await settingControl("Numerics", "residual_target").fill("1e-10");
        await settingControl("Run limits & resources", "memory_mb").fill(String(MEMORY_MB));

        await physicsSetup.getByRole("button", { name: "Save physics setup", exact: true }).click();
        await physicsSetup.getByText(/^Saved .* by user\.$/).waitFor({ timeout: 30_000 });

        assert(await ppSetup.getByLabel("surfaces_enabled", { exact: true }).isChecked(), "surfaces_enabled should default to checked");
        const fixedFold = ppSetup.locator("details[aria-label='Fixed 3D post-process settings']");
        await fixedFold.locator("summary").click();
        await fixedFold.getByText("interpolationScheme = cellPoint").waitFor();
        await fixedFold.getByText("surfaceFormat = vtk").waitFor();

        await saveCuttingPlane({ name: "mid_x", point: ["0.1", "0", "0"], normal: ["1", "0", "0"], addFirst: true });

        setupBeforeRun = await get(`${compPath()}/generic-cfd-setup`);
        ppBeforeRun = await get(`${compPath()}/generic-cfd-postprocess-setup`);
        assert(ppBeforeRun.settings.sources.cutting_planes === "user", "cutting_planes source should be user");
        await view("physics-and-postprocess-saved", ppSetup);
        return {
          setup_digest: setupBeforeRun.setup_digest,
          postprocess_setup_digest: ppBeforeRun.postprocess_setup_digest,
        };
      });

      // 5. Run real OpenFOAM v2412 solver + 3D surfaces export.
      let firstRunId;
      let run1;
      await step("run_real_v2412_flow_and_surfaces", async () => {
        firstRunId = await startAndAwaitRun(
          genericRuns,
          () => physicsRunsRegion.getByRole("button", { name: "Run simulation", exact: true }).click(),
          "Generic CFD flow and heat runs",
          3,
        );
        run1 = await get(`${compPath()}/generic-cfd-runs/${firstRunId}`);
        assert(run1.state === "finished" && run1.status === "finished", `run1 failed: ${JSON.stringify(run1)}`);
        assert(run1.residual_converged === false, "expected residual_converged=false at 15 iters vs 1e-10 target");
        assert(run1.setup_digest === setupBeforeRun.setup_digest, "run1 setup_digest mismatch");
        assert(run1.postprocess_setup_digest === ppBeforeRun.postprocess_setup_digest, "run1 postprocess_setup_digest mismatch");
        return {
          run_id: firstRunId,
          final_time: run1.final_time,
          residual_converged: run1.residual_converged,
          setup_digest: run1.setup_digest,
          postprocess_setup_digest: run1.postprocess_setup_digest,
        };
      });

      // 6. Open Results, capture actual fields-3d payload, compare with native VTK + GLB alignment, verify units/probe/warnings.
      let captured1;
      const caseDir = () => join(env.JARVISOS_DATA_ROOT, "workspaces", ids.dataWorkspace, "design_cfd_runs", ids.component, firstRunId, "case");
      await step("results_capture_vtk_alignment_units_probe_warnings", async () => {
        captured1 = await captureFields3d(firstRunId, openResults);

        await space3d.getByRole("group", { name: "Campo mostrato" }).waitFor({ timeout: 60_000 });
        await space3d.getByRole("group", { name: "Superfici e piani di taglio" }).waitFor();
        assert(
          !(await space3d.getByText("Questo browser non riesce ad avviare la vista 3D.").count()),
          "headless Chromium failed to start WebGL",
        );
        assert(!(await space3d.getByRole("button", { name: "Tubo intero" }).count()), "pipe-only control shown on generic CFD");

        const vtkReport1 = await runNativeVtkCompare(python, tmpDir, "run1", captured1, caseDir(), {
          expectSurfaces: ["walls", "body", "inlet", "outlet", "plane_mid_x"],
        });

        // Verify 1:1 alignment between model.glb and CAD Z-up -> glTF Y-up VTK bounding box.
        const comp = (await get(`/workspaces/${ids.project}/design-versions/${ids.version}/components`)).find(
          (item) => item.id === ids.component,
        );
        const agg = await get(`/workspaces/${ids.dataWorkspace}/bluecad/candidates/${comp.geometry_candidate_id}/aggregate`);
        const glbArtifactId = agg.candidate.glb_artifact_id;
        assert(glbArtifactId, "component geometry candidate lacks glb_artifact_id");
        const glbResp = await fetch(`${base}/workspaces/${ids.dataWorkspace}/bluecad/artifacts/${glbArtifactId}/content`);
        assert(glbResp.ok, `GLB fetch failed: ${glbResp.status}`);
        const cadGlbBounds = glbBounds(new Uint8Array(await glbResp.arrayBuffer()));
        const vtxGltfBounds = fieldBoundsGltfFromPayload(captured1);
        for (let k = 0; k < 3; k++) {
          assert(
            Math.abs(cadGlbBounds.min[k] - vtxGltfBounds.min[k]) <= 0.005 &&
              Math.abs(cadGlbBounds.max[k] - vtxGltfBounds.max[k]) <= 0.005,
            `GLB/VTK alignment mismatch on glTF axis ${k}: GLB=${JSON.stringify(cadGlbBounds)} vs VTK=${JSON.stringify(vtxGltfBounds)}`,
          );
        }

        // Verify units & rho_ref conversion in legend across all active fields.
        const fieldGroup = space3d.getByRole("group", { name: "Campo mostrato" });
        await assertFieldLegend("Pressione piezometrica p_rgh", { unit: "Pa", expectRho: true, forbidUnit: "m²/s²" });
        await assertFieldLegend("Sforzo alla parete |τ_w|", { unit: "Pa", expectRho: true });
        await assertFieldLegend("Temperatura T", { unit: "K", forbidRho: true });
        await assertFieldLegend("y+", { unit: "dimensionless" });

        // Probe cutting plane mid_x under p_rgh (checking Pa conversion + exact CAD plane coordinate x = 0.1 m).
        await fieldGroup.getByRole("button", { name: "Pressione piezometrica p_rgh", exact: true }).click();
        await setSurfaceVisibility(["piano mid_x"]);
        const planeHit = await probeCanvas(/^plane_mid_x · /, "Lato");
        assert(planeHit.valueText.includes("Pa") && planeHit.valueText.includes("convertito con ρ_ref"), `unexpected plane probe value: ${planeHit.valueText}`);
        assert(
          Math.abs(planeHit.cad[0] - 0.1) <= 0.002 && Math.hypot(planeHit.cad[1], planeHit.cad[2]) <= 0.105,
          `plane_mid_x CAD probe outside plane x=0.1: ${JSON.stringify(planeHit)}`,
        );
        await shot("results-cutting-plane-probe");

        // Probe walls under |U| (checking m/s + enclosure cylinder radius ~0.1 m).
        await fieldGroup.getByRole("button", { name: "Velocità |U|", exact: true }).click();
        await setSurfaceVisibility(["walls"]);
        const wallHit = await probeCanvas(/^walls · /, "Tutto");
        assert(wallHit.valueText.includes("m/s"), `unexpected wall probe value: ${wallHit.valueText}`);
        const [wx, wy, wz] = wallHit.cad;
        assert(
          wx >= -0.003 && wx <= 0.203 && Math.hypot(wy, wz) >= 0.095 && Math.hypot(wy, wz) <= 0.105,
          `enclosure_wall CAD probe out of enclosure surface bounds: ${JSON.stringify(wallHit)}`,
        );

        // Restore all surfaces and verify Results warnings, provenance, and Spec 470 unmodelled physics.
        await setSurfaceVisibility(["walls", "body", "inlet", "outlet", "piano mid_x"]);
        await page.getByText("Non a convergenza: valori dell'ultima iterazione").waitFor();
        const dockText = await resultsDock.innerText();
        assert(dockText.includes(firstRunId.slice(0, 8)), "Results dock missing run id");
        assert(dockText.includes("buoyantBoussinesqSimpleFoam"), "Results dock missing solver mode");
        assert(dockText.includes(`ρ_ref = ${RHO_REF} kg/m³`), `Results dock missing rho_ref: ${dockText}`);
        assert(dockText.includes(shortDigest(ppBeforeRun.postprocess_setup_digest)), "Results dock missing postprocess digest");

        const unmodelled = resultsDock.locator("details[aria-label='Fisica non modellata (Spec 470)']");
        await unmodelled.locator("summary").click();
        await unmodelled.getByText(/compressible flow/i).waitFor();
        await unmodelled.getByText(/conjugate solid-region heat transfer/i).waitFor();
        await shot("results-wall-and-plane-mid-x");

        return {
          vtk_compare: vtkReport1,
          glb_bounds: cadGlbBounds,
          vtk_gltf_bounds: vtxGltfBounds,
          plane_probe: planeHit,
          wall_probe: wallHit,
        };
      });

      // 7. Edit cutting plane -> verify Results stale warning -> postprocess-only rerun -> solver provenance unchanged & old plane gone.
      let ppAfterEdit;
      let captured2;
      await step("edit_plane_stale_then_repostprocess_only", async () => {
        await openPhysics();
        await saveCuttingPlane({ name: "mid_z", point: ["0.1", "0", "0.07"], normal: ["0", "0", "1"] });

        const setupAfterPp = await get(`${compPath()}/generic-cfd-setup`);
        ppAfterEdit = await get(`${compPath()}/generic-cfd-postprocess-setup`);
        assert(setupAfterPp.setup_digest === setupBeforeRun.setup_digest, "solver setup_digest mutated on postprocess save");
        assert(ppAfterEdit.postprocess_setup_digest !== ppBeforeRun.postprocess_setup_digest, "postprocess_setup_digest did not change");

        // DesignPartView stays mounted across Physics -> Results and listComponentGenericCfdRuns omits postprocess_setup_changed,
        // so toggle "Sezione e confronto" -> "Sul pezzo" via visible controls to trigger a fresh fields-3d read.
        await openResults();
        const stalePayload = await captureFields3d(firstRunId, async () => {
          await page.getByRole("button", { name: "Sezione e confronto", exact: true }).click();
          await page.getByRole("button", { name: "Sul pezzo", exact: true }).click();
        });
        assert(
          stalePayload.stale === true && stalePayload.stale_reasons.includes("postprocess_setup_changed"),
          `expected stale postprocess_setup_changed, got ${JSON.stringify({ stale: stalePayload.stale, reasons: stalePayload.stale_reasons })}`,
        );
        await page.getByRole("alert").filter({ hasText: /Campo 3D obsoleto:.*post-process settings/ }).waitFor();
        await shot("results-stale-after-plane-edit");

        // Trigger postprocess-only rerun from Physics without re-running OpenFOAM solver.
        await openPhysics();
        const repostPromise = page.waitForResponse(
          (res) => res.request().method() === "POST" && res.url().endsWith(`/generic-cfd-runs/${firstRunId}/postprocess`),
          { timeout: RUN_TIMEOUT_MS },
        );
        await physicsRunRow(firstRunId).getByRole("button", { name: "Riesegui post-processo 3D", exact: true }).click();
        const repostRes = await repostPromise;
        assert(repostRes.ok(), `postprocess rerun failed with HTTP ${repostRes.status()}`);
        await physicsRunRow(firstRunId).getByRole("button", { name: "Riesegui post-processo 3D", exact: true }).waitFor();

        const runsNow = await genericRuns();
        assert(runsNow.length === 1, `expected still 1 run after postprocess-only rerun, found ${runsNow.length}`);
        const runAfter = await get(`${compPath()}/generic-cfd-runs/${firstRunId}`);
        assert(runAfter.setup_digest === run1.setup_digest, "solver setup_digest changed on postprocess-only rerun");
        assert(runAfter.candidate_digest === run1.candidate_digest, "candidate_digest changed on postprocess-only rerun");
        assert(runAfter.mesh_run_id === run1.mesh_run_id, "mesh_run_id changed on postprocess-only rerun");
        assert(runAfter.mesh_setup_digest === run1.mesh_setup_digest, "mesh_setup_digest changed on postprocess-only rerun");
        assert(runAfter.solver_mode === run1.solver_mode && runAfter.final_time === run1.final_time, "solver mode or final_time changed");
        assert(JSON.stringify(runAfter.files) === JSON.stringify(run1.files), "solver case files changed on postprocess-only rerun");
        assert(JSON.stringify(runAfter.observables) === JSON.stringify(run1.observables), "solver observables changed on postprocess-only rerun");
        assert(runAfter.postprocess_setup_digest === ppAfterEdit.postprocess_setup_digest, "run postprocess_setup_digest did not update");

        const solverToolsBefore = run1.tool_runs.filter((t) => t.tool !== "openfoam_postprocess").length;
        const solverToolsAfter = runAfter.tool_runs.filter((t) => t.tool !== "openfoam_postprocess").length;
        const ppToolsBefore = run1.tool_runs.filter((t) => t.tool === "openfoam_postprocess").length;
        const ppToolsAfter = runAfter.tool_runs.filter((t) => t.tool === "openfoam_postprocess").length;
        assert(solverToolsAfter === solverToolsBefore, "solver tool was re-executed during postprocess-only rerun");
        assert(ppToolsAfter === ppToolsBefore + 1, "expected exactly one new openfoam_postprocess tool_run");

        // Re-open Results, capture refreshed payload, verify old plane gone and native VTK parity.
        captured2 = await captureFields3d(firstRunId, openResults);
        assert(captured2.stale === false, `expected fresh fields-3d after repostprocess, got stale=${JSON.stringify(captured2.stale_reasons)}`);
        assert(
          !(await page.getByRole("alert").filter({ hasText: /Campo 3D obsoleto/ }).count()),
          "stale banner remained after postprocess rerun",
        );

        const surfGroup = space3d.getByRole("group", { name: "Superfici e piani di taglio" });
        await surfGroup.getByRole("button", { name: "piano mid_z", exact: true }).waitFor();
        assert(!(await surfGroup.getByRole("button", { name: "piano mid_x", exact: true }).count()), "old plane mid_x still shown in UI");

        const vtkReport2 = await runNativeVtkCompare(python, tmpDir, "run1_repostprocess", captured2, caseDir(), {
          expectSurfaces: ["walls", "body", "inlet", "outlet", "plane_mid_z"],
          forbidSurfaces: ["plane_mid_x"],
        });

        await setSurfaceVisibility(["piano mid_z"]);
        const midZHit = await probeCanvas(/^plane_mid_z · /, "Alto");
        assert(
          Math.abs(midZHit.cad[2] - 0.07) <= 0.002 && midZHit.cad[0] >= -0.003 && midZHit.cad[0] <= 0.203,
          `plane_mid_z CAD probe outside plane z=0.07: ${JSON.stringify(midZHit)}`,
        );
        await setSurfaceVisibility(["walls", "body", "inlet", "outlet", "piano mid_z"]);
        await shot("results-repostprocessed-mid-z");

        return {
          vtk_compare: vtkReport2,
          mid_z_probe: midZHit,
          postprocess_setup_digest: ppAfterEdit.postprocess_setup_digest,
        };
      });

      // 8. Change CAD geometry -> verify Results marks the 3D field stale against geometry_changed.
      await step("geometry_change_marks_results_stale", async () => {
        await openModelStage("Geometria");
        await lineage.getByText(/Feature history revision 1 /).waitFor();
        await featureInspector.locator("#feature-tube_run_1-length_mm").fill(CHANGED_LENGTH);
        await featureInspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
        await lineage.getByText(/Feature history revision 2 /).waitFor({ timeout: 120_000 });

        // Geometria unmounts DesignPartView (BluecadGlbViewer is active), so openResults() mounts it and fetches fields-3d.
        const geomStalePayload = await captureFields3d(firstRunId, openResults);
        assert(
          geomStalePayload.stale === true && geomStalePayload.stale_reasons.includes("geometry_changed"),
          `expected geometry_changed stale, got ${JSON.stringify({ stale: geomStalePayload.stale, reasons: geomStalePayload.stale_reasons })}`,
        );
        const staleAlert = page.getByRole("alert").filter({ hasText: /Campo 3D obsoleto:.*attached geometry changed/ });
        await staleAlert.waitFor({ timeout: 30_000 });
        await shot("results-stale-after-geometry-change");
        return { stale_alert: (await staleAlert.innerText()).trim() };
      });

      const allowedHttp = (line) =>
        /^409 GET \/workspaces\/[^/]+\/design-versions\/[^/]+\/components\/[^/]+\/fluid-domain$/.test(line);
      const unexpectedHttp = httpErrors.filter((line) => !allowedHttp(line));
      assert(unexpectedHttp.length === 0, `unexpected HTTP errors: ${JSON.stringify(unexpectedHttp)}`);
      assert(
        consoleErrors.length === httpErrors.length && consoleErrors.every((t) => t.startsWith("Failed to load resource")),
        `unexpected console errors: ${JSON.stringify(consoleErrors)}`,
      );
    } finally {
      await rm(tmpDir, { recursive: true, force: true });
    }
  },
);
