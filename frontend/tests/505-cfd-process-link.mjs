// Spec 505: the bind control, the provenance panel of a linked parameter and its stale label.
import assert from "node:assert/strict";
import fs from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
const read = (path) => fs.readFileSync(resolve(root, path), "utf8");
function load(relPath, imports = {}) {
  const mod = { exports: {} };
  const code = ts.transpileModule(read(relPath), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX },
  }).outputText;
  new Function("require", "module", "exports", code)((name) => imports[name] ?? require(name), mod, mod.exports);
  return mod.exports;
}
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");

const logic = load("src/components/process/cfdBindingLogic.ts");
const designView = load("src/pages/designView.ts", {
  "../components/design/DesignComponentTree": { DESIGN_NODES: ["Parameters", "Geometry", "Mesh", "Physics", "Results"] },
});
const meshSetup = load("src/pages/cfdMeshSetup.ts");
const none = async () => [];
const panel = load("src/components/process/CfdBindingPanel.tsx", {
  "../../api/designProject": { getComponentGenericCfdRunEvents: none, getComponentGenericCfdSchema: none },
  "../../api/processDraft": { listCfdEligibleRuns: none },
  "../../app/AppLink": { __esModule: true, default: ({ href, children }) => React.createElement("a", { href }, children) },
  "../../pages/cfdGenericFlowSetup": load("src/pages/cfdGenericFlowSetup.ts", { "./cfdMeshSetup": meshSetup }),
  "../../pages/cfdRunConsole": load("src/pages/cfdRunConsole.ts"),
  "../../pages/designView": designView,
  "./SourceChip": load("src/components/process/SourceChip.tsx"),
  "./cfdBindingLogic": logic,
});

// The bind control is offered on the one bindable parameter, in the mode that uses it.
assert.equal(logic.cfdBindableMode("Valve", "pressure_drop"), "pressure_drop");
assert.equal(logic.cfdBindableMode("Heater", "pressure_drop"), undefined);
const picker = renderToStaticMarkup(React.createElement(panel.CfdLinkPicker,
  { workspaceId: "w", draftId: "d", buttonText: "Collega a risultato CFD", onBind: () => {} }));
assert.match(picker, /<button type="button" aria-expanded="false">Collega a risultato CFD<\/button>/);

const run = (over) => ({ component_id: "c", component_name: "Tube", run_id: "a".repeat(32), queued_at: "q", finished_at: "f",
  state: "finished", solver_mode: "simpleFoam", value_si: 1234.5, unit: "Pa", label: "unvalidated", eligible: true, refusal: null, ...over });
const list = renderToStaticMarkup(React.createElement(panel.CfdRunList, { onBind: () => {}, runs: [run(),
  run({ run_id: "b".repeat(32), eligible: false, value_si: null, refusal: { code: "CFD_BINDING_STALE", message: "Changed.", stale_reasons: ["setup_changed"] } })] }));
assert.match(list, /Tube · simulazione aaaaaaaa/);
assert.match(list, /1234\.5 Pa · unvalidated/);
assert.match(list, /aria-label="Collega la simulazione aaaaaaaa">Collega</);
assert.match(list, /Non idonee \(1\)/);
assert.doesNotMatch(list, /aria-label="Collega la simulazione bbbbbbbb"/);
assert.match(renderToStaticMarkup(React.createElement(panel.CfdRunList, { runs: [], onBind: () => {} })), /Nessuna simulazione di flusso/);

const binding = {
  schema_version: "cfd_observable_binding_v1", binding_id: "bid", binding_digest: "dig", unit_id: "u1", unit_tag: "V-1",
  param_key: "pressure_drop", observable: "pressure_drop_pa", observable_kind: "static_delta_p", value_si: 1234.5, unit: "Pa",
  label: "unvalidated", project_id: "p", version_id: "v", component_id: "c", run_id: "a".repeat(32), mesh_run_id: "m",
  candidate_digest: "cd", mesh_setup_digest: "md", setup_digest: "sd", solver_mode: "simpleFoam", tool_versions: { simpleFoam: "v2412" },
  final_time: "200", settings: { values: { nu: 0.000001, solver_mode: "simpleFoam" }, sources: { nu: "chat" } },
  inlet: { mass_flow_in_kg_s: 0.5, volumetric_flow_m3_s: 0.0005 }, rho_ref: 1000, nu: 0.000001,
  gates: [{ gate: "observable_present", value: 1234.5, passed: true }, { gate: "mass_imbalance_rel", value: 0.002, passed: true }],
  skipped_effects: [{ id: "unmodelled.compressibility", label: "compressible flow", detail: "constant density", affected_outputs: ["pressure_drop_pa"] }],
  coverage_sha256: "cs", events: { count: 3, truncated: false }, created_by: "user", created_at: "t", supersedes: null,
  status: "current", reasons: [], stale_reasons: [], links: { run: "r", events: "e" },
  operating_point: { status: "not_checked", cfd_volumetric_flow_m3_s: 0.0005, process_volumetric_flow_m3_s: null },
  run: { state: "finished", queued_at: "q", finished_at: "f", coverage: {}, observable_errors: [] }, newer_run: null,
};
const stored = { si: 1234.5, value: 1234.5, unit: "Pa", source: { kind: "result", ref_id: "bid", label: "CFD result (unvalidated)" } };
const bound = (over = {}) => renderToStaticMarkup(React.createElement(panel.CfdBoundValue, { workspaceId: "w", draftId: "d",
  label: "Pressure drop", stored, binding: { ...binding, ...over }, navigate: () => {}, onBind: () => {}, onUnbind: () => {} }));

const current = bound();
assert.match(current, /<strong>1234\.5 Pa<\/strong> · unvalidated · <span data-testid="cfd-link-status">aggiornato<\/span>/);
assert.match(current, /Risultato · Non verificato/);
assert.match(current, /Origine: simulazione CFD aaaaaaaa \(simpleFoam, finita f\)/);
assert.match(current, /compressible flow: constant density/);
assert.match(current, /Errori registrati: nessuno/);
assert.match(current, /href="\/design\/project\?stage=cfd&amp;component=c&amp;node=physics&amp;run=a{32}"/);
for (const fold of ["Impostazioni del run e loro fonte", "Controlli di idoneità registrati", "Log della simulazione", "Tutti i campi del collegamento"])
  assert.ok(current.includes(`<summary>${fold}</summary>`), fold);
assert.match(current, /1234\.5 Pa · superato/);
assert.match(current, /Punto di lavoro non controllato \(not checked\)/);
assert.match(current, /Scollega \(rimuove il valore\)/);
assert.doesNotMatch(current, /<input/); // a linked value is not edited in place
assert.doesNotMatch(current, /non usa questo valore|più recente/);

const stale = bound({ status: "stale", reasons: [{ code: "CFD_BINDING_STALE", message: "The CFD component changed." }], stale_reasons: ["setup_changed"],
  newer_run: { run_id: "b".repeat(32), queued_at: "q2", value_si: 99, unit: "Pa" } });
assert.match(stale, /data-status="stale"/);
assert.match(stale, /data-testid="cfd-link-status">non aggiornato</);
assert.match(stale, /Risultato · Fonte modificata/);
assert.match(stale, /Il calcolo di Process non usa questo valore/);
assert.match(stale, /The CFD component changed\./);
assert.match(stale, /più recente: bbbbbbbb, 99 Pa · unvalidated/);
assert.match(stale, /Ricollega a questa simulazione/);
assert.match(bound({ status: "inactive" }), /data-testid="cfd-link-status">inattivo</);
assert.match(bound({ run: null }), /Errori registrati: non disponibili/);
assert.match(bound({ operating_point: { status: "mismatch", cfd_volumetric_flow_m3_s: 0.0005, process_volumetric_flow_m3_s: 0.001 } }),
  /oltre il 10%\. Portata CFD 0\.0005000 m³\/s, portata Process 0\.001000 m³\/s/);

// Every run setting has a unit and the source the run recorded.
const rows = logic.cfdSettingRows(binding.settings, { nu: { unit: "m2/s" }, solver_mode: { unit: "-" } });
assert.deepEqual(rows, [{ name: "nu", value: "0.000001", unit: "m2/s", source: "chat" }, { name: "solver_mode", value: "simpleFoam", unit: "-", source: "default" }]);
assert.equal(logic.cfdSettingRows(binding.settings, null)[0].unit, "non disponibile");
const fields = Object.fromEntries(logic.cfdRecordRows(binding));
assert.equal(fields["Densità di riferimento rho_ref (impostazione)"], "1000 kg/m³");
assert.equal(fields["Digest del collegamento"], "dig");
assert.equal(logic.cfdNote(binding), "Risultato CFD, simulazione aaaaaaaa · unvalidated · aggiornato");

// The run deep link round-trips on the Physics node only.
const view = designView.readDesignView("?stage=cfd&component=c&node=physics&run=r1");
assert.equal(view.runId, "r1");
assert.equal(designView.designViewHref(view, ""), "/design/project?stage=cfd&component=c&node=physics&run=r1");
assert.equal(designView.readDesignView("?stage=cfd&component=c&node=mesh&run=r1").runId, undefined);

// Wiring in the editor and in Design.
const editor = read("src/stages/ProcessDraftEditor.tsx");
assert.match(editor, /buttonText="Collega a risultato CFD"/);
assert.match(editor, /JSON\.stringify\(current\.cfd_bindings\) === JSON\.stringify\(next\.cfd_bindings\)/);
assert.match(editor, /!cause\.code\.startsWith\("CFD_"\)/);
assert.match(read("src/pages/DesignProject.tsx"), /initialRunId=\{view\.runId\}/);
assert.match(read("src/pages/DesignProject.tsx"), /cfdNote\(link\)/);

console.log("505 CFD process link: ok");
