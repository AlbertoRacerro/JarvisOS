// Spec 505 mounted on a fake DOM: the controls are clicked and the reads they make are answered or refused.
import assert from "node:assert/strict";
import { all, disabled, fakeFetch, installDom, loader, mount, one, props } from "./fakeDom.mjs";

const RUN_B = "b".repeat(32);
const versionSet = (active) => ({
  project_id: "p", active_version_id: active,
  versions: [{ id: "v", label: "Base", data_workspace_id: "w" }, { id: "v2", label: "Second", data_workspace_id: "w2" }],
});

export async function run({ binding, stored, run: eligible }) {
  installDom();
  const load = loader();
  const logic = load("components/process/cfdBindingLogic");
  const panel = load("components/process/CfdBindingPanel");
  await panelControls({ load, panel, binding, stored, eligible });
  wording({ logic, binding });
  await processSource({ load, logic, binding });
  await linkedVersion({ load });
  await processEditor({ binding, stored, eligible });
  await designPage({ binding, stored });
  await chatTurn();
}

async function panelControls({ load, panel, binding, stored, eligible }) {
  const ui = mount(load);
  const { React, container } = ui;
  const h = React.createElement;
  const server = {
    versions: () => versionSet("v"), components: () => [{ id: "c" }], runs: () => [eligible()],
    schema: () => ({ settings: { nu: { unit: "m2/s" }, solver_mode: { unit: "-" } } }),
    events: () => ({ run_id: binding.run_id, events: [{ seq: 1, kind: "log", stream: "stdout", line: "Time = 1\n" }] }),
  };
  const calls = fakeFetch((method, path) => {
    if (path.endsWith("/cfd-bindings/eligible-runs")) return server.runs();
    if (path.endsWith("/design-versions")) return server.versions();
    if (path.endsWith("/components")) return server.components();
    if (path.endsWith("/generic-cfd-schema")) return server.schema();
    if (path.includes("/events?")) return server.events();
    return [404, {}];
  });
  const refuse = (message) => () => [500, { detail: { code: "x", message } }];

  // The picker sends the run's own component and run ids, closes and keeps the focus.
  const bound = [];
  const onBind = (componentId, runId) => bound.push([componentId, runId]);
  await ui.render(h(panel.CfdLinkPicker, { key: "a", workspaceId: "w", draftId: "d", buttonText: "Collega a risultato CFD", onBind }));
  assert.equal(calls.length, 0, "the list is read only when it is opened");
  const toggle = one(container, "button", "Collega a risultato CFD");
  await ui.click(toggle);
  await ui.click(one(container, "button", `Collega la simulazione ${"a".repeat(8)}`));
  assert.deepEqual(bound, [["c", "a".repeat(32)]]);
  assert.equal(all(container, "div", "Simulazioni di flusso").length, 0);
  assert.ok(document.activeElement === toggle, "focus stays on the picker");

  // A list that cannot be read says so.
  server.runs = refuse("elenco non letto");
  await ui.click(toggle);
  assert.equal(one(container, "p", "elenco non letto").getAttribute("role"), "alert");

  // A blocked picker is disabled, says why and reads nothing.
  const before = calls.length;
  await ui.render(h(panel.CfdLinkPicker, { key: "b", workspaceId: "w", draftId: "d", buttonText: "Collega", disabledReason: "non ora", onBind }));
  assert.ok(disabled(one(container, "button", "Collega")));
  assert.equal(one(container, "button", "Collega").hasAttribute("disabled"), true);
  assert.match(container.textContent, /non ora/);
  assert.equal(calls.length, before);

  // The linked panel.
  server.runs = () => [eligible({ component_id: "c2", run_id: RUN_B })];
  let unbound = 0;
  const show = (key, over = {}, extra = {}) => ui.render(h(panel.CfdBoundValue, {
    key, workspaceId: "w", draftId: "d", label: "Pressure drop", stored, binding: { ...binding, ...over }, navigate: () => {},
    onBind, onUnbind: () => { unbound += 1; }, ...extra,
  }));
  const links = () => all(container, "a");
  const newer = { newer_run: { run_id: RUN_B, queued_at: "q2", value_si: 99, unit: "Pa" } };

  bound.length = 0;
  await show("current", newer);
  assert.equal(links().length, 1);
  assert.equal(links()[0].getAttribute("href"), `/design/project?stage=cfd&component=c&node=physics&run=${"a".repeat(32)}&version=v`);
  assert.equal(links()[0].textContent, "Apri la simulazione in Design → CFD → Physics");
  assert.equal(one(container, "section").getAttribute("class"), "draft-cfd-link");
  await ui.click(one(container, "button", "Ricollega a questa simulazione"));
  await ui.click(one(container, "button", "Ricollega a un'altra simulazione"));
  await ui.click(one(container, "button", `Collega la simulazione ${"b".repeat(8)}`));
  assert.deepEqual(bound, [["c", RUN_B], ["c2", RUN_B]]);
  await ui.click(one(container, "button", "Scollega (rimuove il valore)"));
  assert.equal(unbound, 1);

  for (const status of ["stale", "inactive"]) {
    await show(status, { status });
    assert.equal(one(container, "section").getAttribute("class"), "draft-cfd-link is-stale", status);
  }

  // An inactive valve: neither rebind control can be used, and the reason is on screen.
  await show("blocked", newer, { rebindBlock: "Per ricollegare imposta Unit mode" });
  assert.ok(disabled(one(container, "button", "Ricollega a questa simulazione")));
  assert.ok(disabled(one(container, "button", "Ricollega a un'altra simulazione")));
  assert.match(container.textContent, /Per ricollegare imposta Unit mode/);
  assert.ok(!disabled(one(container, "button", "Scollega (rimuove il valore)")));

  // The link names the bound run's version and exists only while it does.
  server.versions = () => versionSet("v2");
  await show("other-version");
  assert.equal(links()[0].textContent, "Apri la simulazione in Design → CFD → Physics (attiva la versione «Base»)");
  assert.match(links()[0].getAttribute("href"), /&version=v$/);
  await show("gone-version", { version_id: "v-gone" });
  assert.equal(links().length, 0);
  assert.match(container.textContent, /la versione di Design del run collegato non esiste più/);
  server.components = () => [{ id: "another" }];
  await show("gone-component");
  assert.equal(links().length, 0);
  assert.match(container.textContent, /il componente del run collegato non esiste più/);
  server.versions = refuse("versioni non lette");
  await show("unread-version");
  assert.equal(links().length, 0);
  assert.match(container.textContent, /la versione di Design del run non si legge\. versioni non lette/);

  // The same link is checked again when the server's stale reasons change, and only the last check answers.
  server.components = () => [{ id: "c" }];
  server.versions = () => versionSet("v");
  await show("again");
  assert.equal(links().length, 1);
  const held = [];
  server.versions = () => new Promise((answer) => held.push(answer));
  await show("again", { stale_reasons: ["geometry_changed"] });
  assert.equal(links().length, 0, "the earlier answer is not kept while reading again");
  assert.match(container.textContent, /Verifica della versione di Design/);
  await show("again", { stale_reasons: ["setup_changed"] });
  await show("again", { stale_reasons: ["mesh_changed"] });
  assert.equal(held.length, 3);
  await ui.act(() => held[2](versionSet("v")));
  assert.equal(links().length, 1);
  await ui.act(() => held[0]({ ...versionSet("v"), versions: [] }));
  assert.equal(links().length, 1, "a late answer is dropped");
  await ui.act(() => held[1]([500, { detail: { code: "x", message: "tardi" } }]));
  assert.equal(links().length, 1, "a late failure is dropped");
  assert.doesNotMatch(container.textContent, /tardi/);

  // Settings units: read, or refused with the reason.
  const settings = () => one(container, "ul", "Impostazioni del run collegato");
  const fold = (name) => one(container, "summary", name).parentNode;
  await show("schema");
  await ui.toggle(fold("Impostazioni del run e loro fonte"));
  assert.match(settings().textContent, /nu: 0\.000001 m2\/s · fonte chat/);
  server.schema = () => [500, { detail: "schema rifiutato" }];
  await show("schema-refused");
  await ui.toggle(fold("Impostazioni del run e loro fonte"));
  assert.match(container.textContent, /Unità non lette: schema rifiutato/);
  assert.match(settings().textContent, /non disponibile/);

  // The log: its lines, or the error and nothing that claims to still be reading.
  const log = () => one(container, "pre", "Log della simulazione collegata");
  await show("log");
  await ui.toggle(fold("Log della simulazione"));
  assert.equal(log().textContent, "stdout: Time = 1");
  server.events = () => [500, { detail: "log rifiutato" }];
  await show("log-refused");
  await ui.toggle(fold("Log della simulazione"));
  assert.match(container.textContent, /log rifiutato/);
  assert.doesNotMatch(log().textContent, /Lettura/);
  assert.match(log().textContent, /Log non letto/);
  await ui.unmount();
}

function wording({ logic, binding }) {
  const unread = (code) => logic.cfdRunErrorsText({ ...binding, run: null, reasons: [{ code }] });
  assert.match(unread("CFD_BINDING_VERSION_MISMATCH"), /^non letti: il collegamento è di un'altra versione di Design/);
  assert.match(unread("CFD_BINDING_NO_DESIGN_VERSION"), /^non letti: questa bozza non appartiene/);
  assert.match(unread("CFD_BINDING_DIGEST_INVALID"), /^non letti: il collegamento non supera/);
  assert.equal(unread("CFD_BINDING_RUN_CHANGED"), "non disponibili, la simulazione non si legge");
  assert.equal(logic.cfdRunErrorsText({ ...binding, run: { observable_errors: ["x: 1", "y: 2"] } }), "x: 1; y: 2");

  assert.equal(logic.cfdRebindBlock("Valve", "pressure_drop", "pressure_drop"), undefined);
  assert.match(logic.cfdRebindBlock("Valve", "pressure_drop", "outlet_pressure"), /imposta Unit mode su pressure_drop/);
  assert.equal(logic.cfdNote({ ...binding, unread: "pending" }), "Risultato CFD, simulazione aaaaaaaa · unvalidated · stato in lettura");
  assert.equal(logic.cfdNote({ ...binding, unread: "failed" }), "Risultato CFD, simulazione aaaaaaaa · unvalidated · stato non letto");
  const other = { ...binding, unit_id: "u2" };
  assert.deepEqual(logic.cfdLinksFor([binding, other], "u1", "pressure_drop"), [binding]);
  assert.deepEqual(logic.cfdLinksFor([binding, other], "u2", "pressure_drop"), [other]);
  assert.deepEqual(logic.cfdLinksFor([binding], "u1", "duty"), []);

  const fields = Object.fromEntries(logic.cfdRecordRows(binding));
  assert.equal(fields.Mesh, "m");
  assert.equal(fields.Simulazione, "a".repeat(32));
  assert.equal(fields.Componente, "c");

  const current = { draft_id: "d", revision: "1:x", objects: [{ id: "u1" }] };
  const same = logic.keepObjectsOnSameRevision(current, { ...current, objects: [{ id: "u1" }], cfd_bindings: [] });
  assert.equal(same.objects, current.objects);
  assert.deepEqual(same.cfd_bindings, []);
  for (const next of [{ ...current, revision: "2:y", objects: [] }, { ...current, draft_id: "e", objects: [] }])
    assert.equal(logic.keepObjectsOnSameRevision(current, next), next);
}

/** Reads of the draft that stay open until the test answers them. */
function heldDrafts() {
  const held = [];
  const calls = fakeFetch((method) => method === "GET" ? new Promise((answer) => held.push(answer)) : {});
  return { calls, held };
}

async function processSource({ load, logic, binding }) {
  const { useProcessSource } = load("pages/useProcessSource");
  const api = load("api/designProject");
  const ui = mount(load);
  const { calls, held } = heldDrafts();
  const projection = (status) => ({
    revision: "1:x", objects: [{ id: "u1", kind: "unit", tag: "V-1" }], cfd_bindings: [{ ...binding, status }],
  });
  let seen;
  const Probe = (input) => { seen = useProcessSource(input); return null; };
  const base = { workspaceId: "w", draftId: "d", unitId: "u1", shown: true, changes: 0 };
  const render = (over = {}) => ui.render(ui.React.createElement(Probe, { ...base, ...over }));
  const answer = (value) => ui.act(() => held.shift()(value));
  const note = () => seen.links.map(logic.cfdNote).join();

  await render();
  assert.deepEqual(seen.links, []);
  await answer(projection("current"));
  assert.match(note(), /· aggiornato$/);
  assert.equal(seen.revision, "1:x");

  // Leaving the node and coming back reads again; nothing claims currency meanwhile.
  await render({ shown: false });
  await render();
  assert.match(note(), /stato in lettura$/);
  assert.equal(seen.unit.id, "u1");
  assert.equal(held.length, 2);
  await answer(projection("current")); // the read asked before the node was shown again: ignored
  assert.match(note(), /stato in lettura$/);
  await answer(projection("stale"));
  assert.match(note(), /· non aggiornato$/);

  await render({ changes: 9 });
  await render({ changes: 10 });
  await ui.act(() => held.pop()(projection("stale")));
  await answer(projection("current"));
  assert.match(note(), /· non aggiornato$/);

  // A change made on the page reads again.
  await render({ changes: 1 });
  assert.match(note(), /stato in lettura$/);
  await answer(projection("current"));
  assert.match(note(), /· aggiornato$/);

  // So does each stored CFD or mesh setup, even one that finishes after its panel is gone.
  const component = { id: "c", revision: 1 };
  for (const write of [
    () => api.setComponentGenericCfdSetup("p", "v", component, {}),
    () => api.setComponentMeshSetup("p", "v", component, {}),
    () => api.undoComponentGenericCfdSetup("p", "v", "c", "t"),
  ]) {
    const before = calls.filter((call) => call.method === "GET").length;
    await ui.act(() => { void write(); });
    assert.equal(calls.filter((call) => call.method === "GET").length, before + 1);
    assert.match(note(), /stato in lettura$/);
    await answer(projection("current"));
  }

  // A failed read claims nothing.
  await render({ changes: 2 });
  await answer([500, { detail: { code: "x", message: "bozza non letta" } }]);
  assert.match(note(), /stato non letto$/);
  assert.equal(seen.error, "bozza non letta");
  assert.equal(seen.revision, null);

  // Another unit never shows the previous one's links.
  await render({ unitId: "u2" });
  assert.deepEqual(seen.links, []);
  await answer(projection("current"));
  assert.equal(seen.unit, null);
  assert.match(seen.error, /no longer in this draft/);

  // A read that fails after a later one answered is dropped.
  await render({ changes: 3 });
  await render({ changes: 4 });
  await ui.act(() => held.pop()(projection("current")));
  await answer([500, { detail: { code: "x", message: "tardi" } }]);
  assert.match(note(), /· aggiornato$/);
  assert.equal(seen.error, null);

  // A failed read of another unit borrows nothing from the previous one.
  await render({ unitId: "u2", changes: 5 });
  await answer([500, { detail: { code: "x", message: "bozza non letta" } }]);
  assert.equal(seen.unit, null);
  assert.deepEqual(seen.links, []);
  assert.equal(seen.error, "bozza non letta");
  await ui.unmount();
}

async function linkedVersion({ load }) {
  const { useLinkedVersion } = load("pages/useLinkedVersion");
  const ui = mount(load);
  const log = [];
  const Probe = ({ requested, versions, projectId = "p" }) => {
    useLinkedVersion({ requested, versions, projectId,
      activate: (id, expected) => log.push(["activate", id, expected]), opened: () => log.push(["opened"]), missing: () => log.push(["missing"]) });
    return null;
  };
  const render = async (input) => { log.length = 0; await ui.render(ui.React.createElement(Probe, input)); return [...log]; };
  assert.deepEqual(await render({ requested: null, versions: versionSet("v2") }), []);
  assert.deepEqual(await render({ requested: "v", versions: null }), []);
  assert.deepEqual(await render({ requested: "v", versions: versionSet("v2"), projectId: "other" }), []);
  assert.deepEqual(await render({ requested: "v", versions: versionSet("v2") }), [["activate", "v", "v2"]]);
  assert.deepEqual(await render({ requested: "v", versions: versionSet("v2") }), [], "asked once");
  // An activation that failed is asked again when the link is followed again.
  assert.deepEqual(await render({ requested: null, versions: versionSet("v2") }), []);
  assert.deepEqual(await render({ requested: "v", versions: versionSet("v2") }), [["activate", "v", "v2"]]);
  assert.deepEqual(await render({ requested: "v", versions: versionSet("v") }), [["opened"]]);
  assert.deepEqual(await render({ requested: "gone", versions: versionSet("v") }), [["missing"]]);
  await ui.unmount();
}

const registry = {
  compiler_version: "1", compounds: [], property_packages: [], stream_specs: [], unsupported: {},
  quantity_units: { pressure_difference: { si: "Pa", display: ["Pa"] }, velocity: { si: "m/s", display: ["m/s"] }, temperature: { si: "K", display: ["K"] } },
  units: [
    { type: "Valve", label: "Valve", owner: "dwsim", culture_rule: "pass_through", inlets: ["inlet"], outlets: ["outlet"], required_inlets: 1,
      modes: ["pressure_drop", "outlet_pressure"], params: [{ key: "pressure_drop", label: "Pressure drop", kind: "pressure_difference", modes: ["pressure_drop"], default: null }] },
    { type: "PhotobioreactorT1", label: "PBR", owner: "jarvis", culture_rule: "refuse", inlets: ["inlet"], outlets: ["outlet"], required_inlets: 1,
      modes: [], params: [{ key: "liquid_velocity", label: "Liquid velocity", kind: "velocity", modes: [], default: null, group: "Geometry" }] },
    { type: "ShearExposure", label: "Shear", owner: "jarvis", culture_rule: "refuse", inlets: ["inlet"], outlets: ["outlet"], required_inlets: 1,
      modes: [], params: [{ key: "liquid_velocity", label: "Liquid velocity", kind: "velocity", modes: [], default: null }] },
  ],
};
const unit = (id, type, tag, over = {}) => ({ id, kind: "unit", type, tag, x: 100, y: 100, params: {}, options: {}, ...over });

async function processEditor({ binding, stored, eligible }) {
  const intervals = [];
  window.setInterval = (callback) => intervals.push(callback);
  window.clearInterval = (id) => { intervals[id - 1] = () => {}; };
  const load = loader();
  const ui = mount(load);
  const { container } = ui;
  const Editor = load("stages/ProcessDraftEditor").default;

  const other = { ...binding, unit_id: "u9", unit_tag: "V-9", run_id: "9".repeat(32), value_si: 7, binding_id: "bid9" };
  let links = [other];
  let revision = 1;
  const objects = () => [
    unit("u1", "Valve", "V-1", { mode: "pressure_drop", params: links.some((item) => item.unit_id === "u1") ? { pressure_drop: stored } : {} }),
    unit("u9", "Valve", "V-9", { mode: "outlet_pressure", params: { pressure_drop: stored } }),
    unit("u2", "PhotobioreactorT1", "R-1"),
    unit("u3", "ShearExposure", "S-1"),
  ];
  const draft = () => JSON.parse(JSON.stringify({
    workspace_id: "w", draft_id: "d", name: "Draft", revision: `${revision}:x`, seq: revision, compounds: [], property_package: null,
    objects: objects(), findings: [], results: { state: "none", last_attempt: null }, dwsim: null, proposals: [], cfd_bindings: links,
  }));
  let refuseBind = false;
  // While set, a link request stays open until the test answers it.
  let holdBind = false;
  let release = null;
  const calls = fakeFetch((method, path, body) => {
    if (path.endsWith("/drafts/registry")) return registry;
    if (path.endsWith("/process/drafts")) return [{ draft_id: "d", name: "Draft", revision: `${revision}:x`, seq: revision }];
    if (path.endsWith("/drafts/d")) return draft();
    if (path.endsWith("/eligible-runs")) return [eligible()];
    if (method === "POST" && path.endsWith("/cfd-bindings")) {
      if (holdBind) return new Promise((answer) => { release = answer; });
      if (refuseBind) return [409, { detail: { code: "CFD_BINDING_STALE", message: "rifiutato" } }];
      links = [{ ...binding }, other];
      revision += 1;
      return draft();
    }
    if (method === "DELETE") {
      links = links.filter((item) => !path.includes(`/cfd-bindings/${item.unit_id}/`));
      revision += 1;
      return draft();
    }
    return [];
  });
  await ui.render(ui.React.createElement(Editor, { workspaceId: "w", initialDraftId: "d", navigate: () => {} }));
  const nodeOf = (tag) => all(container, "g").find((node) => node.getAttribute("data-testid") === `node-${tag}`);
  // A press and a release on the unit: a selection, not a drag (a drag holds the poll back).
  const pointer = (target) => ({ button: 0, pointerId: 1, clientX: 0, clientY: 0, preventDefault() {}, stopPropagation() {}, currentTarget: target, target });
  const pick = async (tag) => {
    await ui.act(() => props(nodeOf(tag)).onPointerDown(pointer(nodeOf(tag))));
    const canvas = all(container, "svg").find((node) => props(node).onPointerUp);
    await ui.act(() => props(canvas).onPointerUp(pointer(canvas)));
  };
  const linked = () => all(container, "section", "Pressure drop da risultato CFD");
  const link = () => one(container, "button", "Collega a risultato CFD");

  await pick("V-1");
  assert.equal(linked().length, 0, "another unit's link is not this one's");
  assert.ok(!disabled(link()));
  const mode = () => one(container, "select", "Modalità unità");
  await ui.type(mode(), "outlet_pressure");
  assert.equal(all(container, "button", "Collega a risultato CFD").length, 0);
  await ui.type(mode(), "pressure_drop");

  // A refused link leaves the focus on the button that stays.
  refuseBind = true;
  await ui.click(link());
  await ui.click(one(container, "button", `Collega la simulazione ${"a".repeat(8)}`));
  assert.ok(document.activeElement === link(), "focus after a refusal");
  assert.match(container.textContent, /rifiutato/);
  refuseBind = false;

  // The refused link's target takes no focus when it appears later, nor does a re-render take a free focus.
  const poll = () => ui.act(() => intervals.forEach((callback) => callback()));
  document.activeElement.blur();
  links = [{ ...binding }, other];
  revision += 1;
  await poll();
  assert.equal(linked().length, 1);
  assert.ok(document.activeElement === document.body, "focus is left where it was");
  links = [other];
  revision -= 1;
  await poll();
  assert.equal(linked().length, 0);
  assert.ok(document.activeElement === document.body, "focus is left where it was");

  // A link answered after the operator moved on does not take the focus back.
  const collega = async () => {
    await ui.click(link());
    await ui.click(one(container, "button", `Collega la simulazione ${"a".repeat(8)}`));
  };
  holdBind = true;
  await collega();
  mode().focus();
  links = [{ ...binding }, other];
  revision += 1;
  await ui.act(() => release(draft()));
  assert.equal(linked().length, 1);
  assert.ok(document.activeElement === mode(), "the operator's focus stays");
  holdBind = false;
  links = [other];
  revision -= 1;
  await poll();

  await ui.click(link());
  await ui.click(one(container, "button", `Collega la simulazione ${"a".repeat(8)}`));
  const sent = calls.filter((call) => call.method === "POST").at(-1);
  assert.equal(sent.path, "/workspaces/w/process/drafts/d/cfd-bindings");
  assert.deepEqual(sent.body, { expected_revision: "1:x", unit_id: "u1", param_key: "pressure_drop", component_id: "c", run_id: "a".repeat(32) });
  assert.equal(linked().length, 1);
  assert.ok(document.activeElement === one(container, "summary", "Impostazioni del run e loro fonte"), "focus after Collega");

  // Linking the bound parameter again sends the chosen run for the same parameter.
  const posts = () => calls.filter((call) => call.method === "POST");
  const count = posts().length;
  await ui.click(one(container, "button", "Ricollega a un'altra simulazione"));
  await ui.click(one(container, "button", `Collega la simulazione ${"a".repeat(8)}`));
  assert.equal(posts().length, count + 1);
  assert.deepEqual(posts().at(-1).body, { expected_revision: "2:x", unit_id: "u1", param_key: "pressure_drop", component_id: "c", run_id: "a".repeat(32) });

  await ui.click(one(container, "button", "Scollega (rimuove il valore)"));
  const removed = calls.filter((call) => call.method === "DELETE").at(-1);
  assert.equal(removed.path, "/workspaces/w/process/drafts/d/cfd-bindings/u1/pressure_drop?expected_revision=3%3Ax");
  assert.equal(linked().length, 0);
  assert.ok(document.activeElement === link(), "focus after Scollega");

  // An inactive valve cannot be linked again; unlinking it puts the focus on the mode that hides the button.
  await pick("V-9");
  assert.equal(linked().length, 1);
  assert.ok(disabled(one(container, "button", "Ricollega a un'altra simulazione")));
  assert.match(container.textContent, /imposta Unit mode su pressure_drop/);
  // The mode applied on the server decides, not the one only chosen in the selector.
  await ui.type(mode(), "pressure_drop");
  assert.ok(disabled(one(container, "button", "Ricollega a un'altra simulazione")));
  await ui.type(mode(), "outlet_pressure");
  // A link refused while an unlink waits behind it leaves the unlink its focus.
  await pick("V-1");
  holdBind = true;
  await collega();
  await pick("V-9");
  await ui.click(one(container, "button", "Scollega (rimuove il valore)"));
  holdBind = false;
  await ui.act(() => release([409, { detail: { code: "CFD_BINDING_STALE", message: "rifiutato" } }]));
  assert.match(calls.filter((call) => call.method === "DELETE").at(-1).path, /\/cfd-bindings\/u9\/pressure_drop\?/);
  assert.ok(document.activeElement === mode(), "focus goes to the mode that hides the link button");
  // A mode chosen but not applied offers the link button, disabled.
  await ui.type(mode(), "pressure_drop");
  assert.ok(disabled(link()));
  assert.match(container.textContent, /Applica prima la nuova modalità/);
  // Unsaved input survives a CFD status that changes on another unit, without a new revision.
  for (const tag of ["R-1", "S-1"]) {
    links = [{ ...other }];
    await ui.act(() => intervals.forEach((callback) => callback()));
    await pick(tag);
    if (tag === "R-1") await ui.click(one(container, "button", "Geometria"));
    const input = () => all(container, "input", /^Liquid velocity$/)[0];
    assert.ok(input(), `${tag} velocity input`);
    await ui.type(input(), "0.42");
    assert.equal(input().value, "0.42");
    links = [{ ...other, status: "stale" }];
    const reads = calls.length;
    await ui.act(() => intervals.forEach((callback) => callback()));
    assert.ok(calls.length > reads, "the draft was polled");
    assert.equal(input().value, "0.42", `${tag} unsaved input`);
    // A reload after a workspace action on the same revision keeps it too.
    await ui.act(() => window.dispatchEvent(new CustomEvent("jarvis:workspace-action", { detail: { workspaceId: "w", surface: "process" } })));
    assert.equal(input().value, "0.42", `${tag} unsaved input after a reload`);
  }
  await ui.unmount();
}

async function designPage({ binding, stored }) {
  const nothing = () => null;
  const panels = {};
  const probe = (name) => ({ __esModule: true, default: (input) => { panels[name] = input; return null; } });
  const load = loader({
    "pages/CfdMeshPanel": probe("mesh"),
    "pages/CfdGenericFlowPanel": probe("physics"),
    "pages/CfdResultsCompare": { CfdResultBlocks: nothing, CfdRunPicker: nothing },
    "pages/ReducedModelsPanel": probe("reduced"),
    "pages/Studio": probe("studio"),
    "pages/DesignFeatureInspector": probe("features"),
    "stages/ProcessDraftEditor": probe("editor"),
    "components/BluecadGlbViewer": { __esModule: true, default: nothing },
    "components/design/GuidedFlowBar": { __esModule: true, default: nothing },
    "components/design/VersionPareto": { VersionPareto: nothing },
    "components/design/VersionRobustness": { VersionRobustness: nothing },
    "components/design/VersionSimilarity": { __esModule: true, default: nothing },
    "components/design/EvidenceDistance": { __esModule: true, default: nothing },
  });
  const ui = mount(load);
  const { container } = ui;
  const Page = load("pages/DesignProject").default;
  let active = "v";
  let status = "current";
  const component = { id: "c", project_id: "p", version_id: "v", parent_id: null, name: "Valve body", revision: 1, models: [],
    source_draft_id: "d", source_unit_id: "u1", geometry_candidate_id: null };
  let gone = [];
  let forked = [];
  let refuseActivation = false;
  const listed = () => {
    const set = versionSet(active);
    return { ...set, versions: [...set.versions, ...forked].filter((item) => !gone.includes(item.id)) };
  };
  const calls = fakeFetch((method, path, body) => {
    if (method === "POST" && path.endsWith("/activate")) {
      if (refuseActivation) return [409, { detail: { code: "x", message: "attivazione rifiutata" } }];
      active = body.version_id;
      return listed();
    }
    if (method === "POST" && path.endsWith("/design-versions")) {
      forked = [{ id: "v3", label: body.label, data_workspace_id: "w3" }];
      active = "v3";
      return listed();
    }
    if (path.endsWith("/design-versions")) return listed();
    if (path.endsWith("/components")) return path.includes("/design-versions/v/") ? [component] : [];
    if (path === "/workspaces") return [{ id: "p", name: "Project" }];
    if (path.endsWith("/drafts/d")) return {
      revision: "1:x", objects: [unit("u1", "Valve", "V-1", { mode: "pressure_drop", params: { pressure_drop: stored } })],
      cfd_bindings: [{ ...binding, status }, { ...binding, unit_id: "u9", run_id: "9".repeat(32), binding_id: "bid9" }],
    };
    return [];
  });
  const visited = [];
  let search = "?stage=plant&component=c&node=parameters";
  window.location.pathname = "/design/project";
  const element = () => {
    window.location.search = search;
    return ui.React.createElement(Page, { projectId: "p", onProjectChange: () => {}, search, navigate, engineeringProperties: { set: () => {}, clear: () => {} } });
  };
  let pending = null;
  // Like the router's: the address changes at once, the page renders afterwards.
  function navigate(href) {
    visited.push(href);
    search = new URL(href, "http://x").search;
    window.location.search = search;
    pending = href;
  }
  const go = async (next) => {
    search = next;
    await ui.render(element());
    while (pending) { pending = null; await ui.render(element()); }
  };
  const notes = () => all(container, "small").map((node) => node.textContent);

  await go(search);
  assert.deepEqual(notes(), [" · Risultato CFD, simulazione aaaaaaaa · unvalidated · aggiornato"]);
  // Physics, a change that stales the link, and back: the note is read again.
  await go("?stage=cfd&component=c&node=physics");
  status = "stale";
  await go("?stage=plant&component=c&node=parameters");
  assert.deepEqual(notes(), [" · Risultato CFD, simulazione aaaaaaaa · unvalidated · non aggiornato"]);
  // A change reported by a panel of this page is read again too.
  await go("?stage=cfd&component=c&node=mesh");
  const reads = () => calls.filter((call) => call.path.endsWith("/drafts/d")).length;
  const before = reads();
  await ui.act(() => { void panels.mesh.onChanged(); });
  assert.equal(reads(), before + 1);

  // A link into another version activates it, keeps the component and the run, and drops the version from the URL.
  active = "v2";
  await ui.unmount();
  const next = mount(load);
  Object.assign(ui, { render: next.render });
  visited.length = 0;
  delete panels.physics;
  const linkedTo = "?stage=cfd&component=c&node=physics&run=r1&version=v";
  const opened = "?stage=cfd&component=c&node=physics&run=r1";
  const activations = () => calls.filter((call) => call.path.endsWith("/activate")).map((call) => call.body.version_id);
  await go(linkedTo);
  assert.deepEqual(calls.find((call) => call.path.endsWith("/activate")).body, { version_id: "v", expected_active_version_id: "v2" });
  assert.equal(window.location.search, opened);
  assert.ok(visited.every((href) => href.includes("component=c")), visited.join());
  assert.equal(panels.physics.component.id, "c");
  assert.equal(panels.physics.initialRunId, "r1");

  // The link is used once: the version chosen next in the selector stays.
  const selector = () => all(next.container, "select").find((node) => node.getAttribute("id") === "design-version");
  const choose = async (value) => {
    await next.type(selector(), value);
    while (pending) { pending = null; await ui.render(element()); }
  };
  await choose("version:v2");
  assert.deepEqual(activations(), ["v", "v2"]);
  assert.doesNotMatch(window.location.search, /version=/);

  // Back or Forward to the linked address opens that version again, and one already active is consumed too.
  await go(linkedTo);
  assert.deepEqual(activations(), ["v", "v2", "v"]);
  assert.equal(window.location.search, opened);
  await go(linkedTo);
  assert.equal(window.location.search, opened);
  await choose("version:v2");
  assert.deepEqual(activations(), ["v", "v2", "v", "v2"]);

  // So does a version forked after following a link.
  await go(linkedTo);
  await next.type(all(next.container, "input").find((node) => node.getAttribute("id") === "design-new-version"), "Fork");
  const form = all(next.container, "form").find((node) => /New version/.test(node.textContent));
  await next.act(() => props(form).onSubmit({ preventDefault() {} }));
  while (pending) { pending = null; await ui.render(element()); }
  assert.equal(active, "v3");
  assert.equal(activations().at(-1), "v", "the fork is not switched away from");
  assert.doesNotMatch(window.location.search, /version=/);

  // A link whose activation was refused is given up as soon as another version is chosen.
  refuseActivation = true;
  await go(linkedTo);
  assert.match(next.container.textContent, /attivazione rifiutata/);
  refuseActivation = false;
  const asked = activations().length;
  await choose("version:v2");
  assert.deepEqual(activations().slice(asked), ["v2"]);
  assert.doesNotMatch(window.location.search, /version=/);

  // A version that no longer exists is named, not silently ignored, and leaves the address.
  gone = ["v"];
  await next.unmount();
  const last = mount(load);
  Object.assign(ui, { render: last.render });
  await go(linkedTo);
  assert.match(last.container.textContent, /La versione di Design indicata dal collegamento non esiste più/);
  assert.equal(window.location.search, "?stage=cfd");
  await last.unmount();
}

// The assistant's tools act inside a turn and leave no action record: the end of the turn is what the page hears.
async function chatTurn() {
  const { tick } = installDom();
  const load = loader();
  const { useJarvisSidecar } = load("components/ai/useJarvisSidecar");
  const { DESIGN_CFD_CHANGED_EVENT } = load("api/designProject");
  const ui = mount(load);
  let flow = "running";
  fakeFetch((method, path) => {
    if (path.startsWith("/ai/threads?")) return { threads: [{ id: "t", workspace_id: "w", title: "T" }] };
    if (/^\/ai\/threads\/t(\?|$)/.test(path)) return { id: "t", workspace_id: "w", interactions: [{
      id: "i", request_id: "r", interaction_index: 0, user_text: "set nu", assistant_text: null, flow_state: flow,
      route_class: "hermes:agent", proposal_ids: [], proposal_count: 0,
    }] };
    return [404, {}];
  });
  let announced = 0;
  window.addEventListener(DESIGN_CFD_CHANGED_EVENT, () => { announced += 1; });
  const Probe = () => { useJarvisSidecar("w", "design-project", null); return null; };
  await ui.render(ui.React.createElement(Probe));
  await ui.act(tick);
  assert.equal(announced, 0, "nothing to say while the turn runs");
  flow = "complete";
  await ui.act(tick);
  assert.equal(announced, 1);
  await ui.act(tick);
  assert.equal(announced, 1, "once per turn");
  await ui.unmount();
}
