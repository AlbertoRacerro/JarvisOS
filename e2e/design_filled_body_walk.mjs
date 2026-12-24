#!/usr/bin/env node
// Spec 508 criterion 9: clean-profile Chromium walk from `/`, visible controls only, no seeded geometry: Design -> new
// component -> Geometry -> "Add filled body" (cylinder D 10 mm, L 300 mm along x) -> rebuild (viewer, "You" badge) ->
// change the length -> direction (1, 0, 1), tilted body -> Undo -> CFD -> Mesh (the body's faces; inlet, outlet, wall)
// -> mesh run -> Physics -> flow run -> results ("no internal body") -> change a setting and rerun. A last step, on a
// second component, checks that unapplied edits keep their own history when other geometry is attached.
// The walk only GETs public routes to cross-check what the page shows.
//
//   (cd frontend && VITE_API_BASE_URL= npm run build)
//   JARVISOS_PROOF_REGISTRY=<operator registry yaml> node e2e/design_filled_body_walk.mjs <evidence-dir> [<data-root-copy>]
//   # or set JARVISOS_PROOF_CFD_ENV=<conda env with OpenFOAM v2412>
//
// Env: see e2e/single_body_cfd_common.mjs (default port 8508).
import { setTimeout as delay } from "node:timers/promises";
import { assert, blocksFor, runProof, singleBodyCfdSteps } from "./single_body_cfd_common.mjs";

const DIAMETER_MM = 10;
const FIRST_LENGTH_MM = 300;
const LENGTH_MM = 250;
const PROJECT = "Spec 508 Filled Body Proof";
const COMPONENT = "Filled pipe";
const SECOND = "Second part";
const POSE = ["Position X (mm)", "Position Y (mm)", "Position Z (mm)", "Direction X", "Direction Y", "Direction Z"];

const about = {
  spec: "508",
  criterion: "9 (browser walk from `/`, filled body made in the inspector)",
  geometry: { kind: "filled_body", shape: "cylinder", diameter_mm: DIAMETER_MM, length_mm: [FIRST_LENGTH_MM, LENGTH_MM], blocks: blocksFor(DIAMETER_MM, LENGTH_MM) },
  seeded_outside_the_page: "nothing",
};

await runProof({ script: "design_filled_body_walk.mjs", defaultPort: 8508, tmpPrefix: "jarvisos-508-data-", about }, async (proof) => {
  const { page, base, get, shot, view, step } = proof;
  const primaryNav = page.getByRole("navigation", { name: "Primary navigation" });
  const stages = page.getByRole("navigation", { name: "Design stages" });
  const tree = page.getByRole("tree", { name: "Component model tree" });
  const inspector = page.getByRole("region", { name: "Feature inspector" });
  const lineage = inspector.getByRole("status").first();
  const viewport = page.getByRole("region", { name: "Component viewport" });
  const body = inspector.getByRole("listitem").filter({ hasText: "body_1" });
  const field = (name) => inspector.getByLabel(name, { exact: true });
  const rebuild = () => inspector.getByRole("button", { name: "Rebuild geometry", exact: true }).click();
  const loaded = new Set();
  page.on("response", (response) => { if (response.ok()) loaded.add(response.url()); });

  let ids = {};
  let dataWorkspace;
  const versionPath = () => `/workspaces/${ids.project}/design-versions/${ids.version}`;
  const compPath = (component = ids.component) => `${versionPath()}/components/${component}`;
  const history = (component) => get(`${compPath(component)}/geometry/feature-history`);

  const addComponent = async (name) => {
    await stages.getByRole("button", { name: "CAD", exact: true }).click();
    // With a component selected the same field reads "Add within <name>".
    await page.getByLabel(/^Add (a component|within )/).fill(name);
    await page.getByRole("complementary", { name: "Model tree" }).getByRole("button", { name: "Add", exact: true }).click();
    await tree.getByRole("treeitem", { name: new RegExp(`^${name}\\b`) }).click();
    const geometry = tree.getByRole("treeitem", { name: /^Geometry\b/ });
    if (await geometry.count()) await geometry.first().click();
    await inspector.waitFor();
    await lineage.getByText("No geometry yet").waitFor();
    return (await get(`${versionPath()}/components`)).find((item) => item.name === name).id;
  };

  // The attached candidate's own model has loaded in the viewer, seen from the front (CAD x to the right, z up).
  const seeGeometry = async (candidateId, name) => {
    const { glb_artifact_id: glb } = await get(`/workspaces/${dataWorkspace}/bluecad/candidates/${candidateId}`);
    const url = `${base}/workspaces/${dataWorkspace}/bluecad/artifacts/${glb}/content`;
    for (let i = 0; i < 120 && !loaded.has(url); i++) await delay(250);
    assert(loaded.has(url), `the viewer never loaded the model of candidate ${candidateId}`);
    const front = viewport.getByRole("button", { name: "Front view", exact: true });
    for (let i = 0; i < 120 && !(await front.isEnabled()); i++) await delay(250);
    await front.click();
    await delay(1000);
    await shot(name, viewport);
  };

  // Vector between the two end faces of the one attached body, normalised.
  const bodyAxis = async () => {
    const faces = await get(`${compPath()}/cfd-mesh/faces`);
    assert(faces.solids.length === 1, `expected one solid, found ${faces.solids.length}`);
    const [a, b] = faces.solids[0].faces.filter((face) => /PLANE/i.test(face.type)).map((face) => face.center);
    const delta = b.map((value, i) => value - a[i]);
    const norm = Math.hypot(...delta);
    return delta.map((value) => Math.abs(value) / norm);
  };
  const near = (actual, expected) => actual.every((value, i) => Math.abs(value - expected[i]) < 1e-3);

  const applied = async (revision, params, direction) => {
    await lineage.getByText(new RegExp(`Feature history revision ${revision} · matches the attached geometry`)).waitFor({ timeout: 120_000 });
    const state = await history();
    assert(state.revision === revision && state.attached_candidate_id === state.candidate_id, `revision ${revision} is not attached`);
    const feature = state.sequence.features[0];
    assert(state.sequence.features.length === 1 && feature.kind === "filled_body", "the history is not one filled body");
    for (const [key, value] of Object.entries(params)) assert(feature.params[key] === value, `${key} is ${feature.params[key]}, not ${value}`);
    assert(JSON.stringify(feature.frame.direction) === JSON.stringify(direction), `direction is ${JSON.stringify(feature.frame.direction)}`);
    assert(feature.created_by === "user" && !state.sequence.draft_note, "a body made here is not the user's, or carries a draft note");
    await body.getByText("You", { exact: true }).waitFor();
    return state;
  };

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
    dataWorkspace = versions.versions.find((item) => item.id === versions.active_version_id).data_workspace_id;
    await shot("workspace-created-from-root");
    return { project_id: project.id, version_id: ids.version };
  });

  await step("open_design_add_component_open_geometry", async () => {
    await primaryNav.getByRole("link", { name: "Design", exact: true }).click();
    await stages.waitFor();
    ids.component = await addComponent(COMPONENT);
    assert(await viewport.locator("canvas").count() === 0, "a 3D preview exists before any geometry");
    await shot("geometry-node-without-geometry");
    return { component_id: ids.component };
  });

  // "What you will see" 1: "Add filled body"; box, cylinder or sphere; measures, position and direction.
  await step("add_filled_body_cylinder_10x300", async () => {
    await inspector.getByRole("button", { name: "Add filled body", exact: true }).click();
    const shape = field("Shape");
    const offered = (await shape.locator("option").allInnerTexts()).map((text) => text.trim());
    assert(JSON.stringify(offered) === JSON.stringify(["box", "cylinder", "sphere"]), `shapes offered: ${JSON.stringify(offered)}`);
    for (const [name, dimensions] of [["box", ["Size X (mm)", "Size Y (mm)", "Size Z (mm)"]], ["sphere", ["Diameter (mm)"]], ["cylinder", ["Diameter (mm)", "Length (mm)"]]]) {
      await shape.selectOption(name);
      for (const label of [...dimensions, ...POSE]) await field(label).waitFor();
    }
    await field("Diameter (mm)").fill(String(DIAMETER_MM));
    await field("Length (mm)").fill(String(FIRST_LENGTH_MM));
    assert(await field("Direction X").inputValue() === "1" && await field("Direction Z").inputValue() === "0", "a new body is not along x");
    await view("filled-body-fields", inspector);
    return { shapes: offered };
  });

  // "What you will see" 2: the badge, "Rebuild geometry" and "Undo".
  await step("rebuild_shows_viewer_and_you_badge", async () => {
    await rebuild();
    const state = await applied(1, { shape: "cylinder", diameter: DIAMETER_MM, length: FIRST_LENGTH_MM }, [1, 0, 0]);
    assert(near(await bodyAxis(), [1, 0, 0]), "the body is not along x");
    await view("badge-you-revision-1", inspector);
    await seeGeometry(state.candidate_id, "viewer-length-300-along-x");
    return { candidate_id: state.candidate_id };
  });

  await step("change_length_and_rebuild", async () => {
    await field("Length (mm)").fill(String(LENGTH_MM));
    await inspector.getByRole("status").getByText("Edits not applied yet.").waitFor();
    await rebuild();
    const state = await applied(2, { length: LENGTH_MM }, [1, 0, 0]);
    await seeGeometry(state.candidate_id, "viewer-length-250-along-x");
    return { candidate_id: state.candidate_id };
  });

  await step("tilt_direction_1_0_1_and_rebuild", async () => {
    await field("Direction Z").fill("1");
    await rebuild();
    const state = await applied(3, { length: LENGTH_MM }, [1, 0, 1]);
    const axis = await bodyAxis();
    assert(near(axis, [Math.SQRT1_2, 0, Math.SQRT1_2]), `the body axis is ${JSON.stringify(axis)}`);
    await view("direction-1-0-1-fields", inspector);
    await seeGeometry(state.candidate_id, "viewer-tilted-1-0-1");
    return { candidate_id: state.candidate_id, axis };
  });

  await step("undo_returns_to_the_axis", async () => {
    await inspector.getByRole("button", { name: "Undo", exact: true }).click();
    const state = await applied(4, { length: LENGTH_MM }, [1, 0, 0]);
    assert(await field("Direction Z").inputValue() === "0" && await field("Length (mm)").inputValue() === String(LENGTH_MM), "Undo did not restore the fields");
    assert(near(await bodyAxis(), [1, 0, 0]), "the body is not back along x");
    await view("undo-fields", inspector);
    await seeGeometry(state.candidate_id, "viewer-after-undo");
    ids.bodyCandidate = state.candidate_id;
    return { candidate_id: state.candidate_id };
  });

  // "What you will see" 3: the filled body is a part of the candidate in CFD -> Mesh.
  await step("cfd_mesh_shows_the_filled_body_faces", async () => {
    await stages.getByRole("button", { name: "CFD", exact: true }).click();
    await tree.getByRole("treeitem", { name: /^Mesh\b/ }).click();
    const table = page.getByRole("region", { name: "Mesh setup" }).getByRole("table", { name: "Face roles" });
    await table.waitFor({ timeout: 60_000 });
    const parts = await table.locator("tbody tr td:nth-child(2)").allInnerTexts();
    assert(parts.length === 3 && parts.every((part) => part.trim() === "body_1"), `face rows belong to ${JSON.stringify(parts)}`);
    await view("cfd-mesh-faces-of-the-body", table);
    return { faces: parts.length };
  });

  await singleBodyCfdSteps(proof, { ids, diameterMm: DIAMETER_MM, lengthMm: LENGTH_MM });

  await step("unapplied_edits_keep_their_history_when_other_geometry_is_attached", async () => {
    const second = await addComponent(SECOND);
    await inspector.getByRole("button", { name: "Add tube", exact: true }).click();
    await rebuild();
    await lineage.getByText(/Feature history revision 1 · matches/).waitFor({ timeout: 120_000 });
    const length = inspector.getByRole("spinbutton", { name: /^Length/ });
    await length.fill("260");

    const attach = async () => {
      await page.getByLabel("Attach BlueCad candidate").selectOption(ids.bodyCandidate);
      await page.getByRole("button", { name: "Attach geometry", exact: true }).click();
    };
    await attach();
    await lineage.getByText(/Feature history revision 1 · stale against the attached geometry/).waitFor();
    assert(await length.inputValue() === "260" && !(await body.count()), "the unapplied tube edit was replaced");
    await view("unapplied-tube-edit-after-attach", inspector);
    await rebuild();
    await lineage.getByText(/Feature history revision 2 · matches/).waitFor({ timeout: 120_000 });
    const rebuilt = await history(second);
    assert(rebuilt.sequence.features[0].kind === "tube_run" && rebuilt.sequence.features[0].params.length_mm === 260, "Rebuild did not apply the edited tube");

    // Without edits the attached body is listed, with no badge (its maker cannot be established here) and the warning.
    await attach();
    await body.waitFor();
    await inspector.getByText(/Rebuild geometry replaces the whole earlier tube or bend history on this component/).waitFor();
    assert(!(await body.getByText(/^(You|Assistant)$/).count()), "a badge is shown for a body whose maker is unknown here");
    await view("attached-body-over-tube-history", inspector);
    return { component_id: second };
  });
});
