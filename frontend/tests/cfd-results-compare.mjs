// CFD Studies and Results are one node: Results shows the compared runs stacked in the viewport, and the inspector
// lists every run with a checkbox (latest finished checked by default) above the folded study templates.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");
const require = createRequire(import.meta.url);
function load(path, imports = {}) {
  const module = { exports: {} };
  const code = ts.transpileModule(read(path), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 }
  }).outputText;
  new Function("require", "module", "exports", code)((name) => imports[name] ?? require(name), module, module.exports);
  return module.exports;
}

// ---- One merged node; old links still land on it ----
const targets = load("src/app/designTargets.ts");
const tree = load("src/components/design/DesignComponentTree.tsx", { "../../app/designTargets": targets });
const view = load("src/pages/designView.ts", { "../components/design/DesignComponentTree": tree });
assert.ok(tree.DESIGN_NODES.includes("Results") && !tree.DESIGN_NODES.includes("Studies"), "Studies is merged into Results");
assert.equal(view.STAGE_NODE.CFD, "Results", "the CFD stage opens on Results");
assert.equal(view.readDesignView("?stage=cfd&component=c-1&node=studies").node, "Results", "node=studies maps to Results");
assert.ok(!("design.tree.node.studies" in targets.DESIGN_TARGETS) && "design.tree.node.results" in targets.DESIGN_TARGETS);
const { cfdNodeStatus } = load("src/components/design/designNodeStatus.ts");
assert.equal(cfdNodeStatus({ state: "ready", templates: 1, runs: [], reduced: [] }, "Studies"), undefined);

// ---- Compare selection ----
const compare = load("src/pages/cfdResultsCompare.ts");
const runs = [
  { run_id: "a", state: "finished", queued_at: "2026-10-01T10:00:00Z", finished_at: "2026-10-01T10:05:00Z" },
  { run_id: "b", state: "failed", queued_at: "2026-10-03T10:00:00Z" },
  { run_id: "c", state: "finished", queued_at: "2026-10-02T10:00:00Z", finished_at: "2026-10-02T10:05:00Z" }
];
assert.deepEqual(compare.newestFirst(runs).map((run) => run.run_id), ["b", "c", "a"]);
assert.deepEqual(compare.defaultCompareSelection(runs), ["c"], "the latest finished run is compared by default");
assert.deepEqual(compare.defaultCompareSelection([runs[1]]), ["b"], "without a finished run, the latest run");
assert.deepEqual(compare.defaultCompareSelection([]), []);
assert.deepEqual(compare.comparedRuns(runs, null).map((run) => run.run_id), ["c"]);
const both = compare.toggleCompared(runs, null, "a");
assert.deepEqual(both, ["c", "a"], "checking a run adds it to the default selection");
assert.deepEqual(compare.comparedRuns(runs, both).map((run) => run.run_id), ["c", "a"], "compared runs stack newest first");
assert.deepEqual(compare.toggleCompared(runs, both, "c"), ["a"], "unchecking removes it");
assert.deepEqual(compare.comparedRuns(runs, ["gone", "a"]).map((run) => run.run_id), ["a"], "unknown ids are dropped");
assert.deepEqual(compare.runBadge(runs[0]), { state: "ready", detail: "Finished" });
assert.equal(compare.runBadge(runs[1]).state, "failed");
const quality = (label, reasons = []) => ({ ...runs[0], quality: { label, reasons } });
assert.deepEqual(compare.runBadge(quality("not_usable", ["residual target 1e-6 not met after 300 of 20000 iterations"])),
  { state: "failed", detail: "Finished · residual target 1e-6 not met after 300 of 20000 iterations" });
assert.deepEqual(compare.runBadge(quality("usable_with_warnings")), { state: "ready", detail: "Finished · converged · mesh independence not studied" });
assert.deepEqual(compare.runBadge(quality("usable")), { state: "ready", detail: "Finished · converged" });
assert.deepEqual(compare.runBadge(quality("unchecked")), { state: "ready", detail: "Finished" }, "unchecked keeps today's badge");
assert.equal(compare.runBadge({ ...quality("not_usable", ["x"]), state: "failed" }).detail, "failed", "non-finished runs keep their state");
assert.equal(compare.runBadge({ ...runs[1], state: "running" }).state, "running");
const residual = (status) => ({ ...quality("not_usable", ["x"]), quality: { label: "not_usable", reasons: ["x"], checks: [{ id: "residual_convergence", status }] } });
assert.equal(compare.notConverged(residual("fail")), true, "a failed residual check is not converged");
assert.equal(compare.notConverged(residual("pass")), false, "a converged but unmeasured run is not called unconverged");
assert.equal(compare.notConverged({ ...residual("fail"), state: "failed" }), false, "only finished runs");

// ---- Spec 470: physical coverage next to the values, separate from convergence ----
const known = { state: "known", reason: null, basis: "verified", scope: { physics: { regime: "laminar" } },
  entries: [{ category: "unmodelled_physics", label: "heat transfer", status: "skipped" }, { category: "solved_domain", label: "solved domain", status: "covered" }] };
const covered = (label, coverage, checks = [{ id: "residual_convergence", status: "pass" }]) => ({ ...runs[0], quality: { label, reasons: [], checks, coverage } });
assert.equal(compare.coverageLabel(covered("usable_with_warnings", known)),
  "Scope: one straight smooth tube bore, single-phase steady incompressible laminar flow · not modelled: heat transfer · rest of the component not covered");
assert.equal(compare.coverageLabel(covered("unchecked", { ...known, state: "unknown", scope: null, reason: "the saved contract is not valid JSON" })),
  "Coverage unknown: the saved contract is not valid JSON");
assert.equal(compare.coverageLabel(runs[0]), null, "no coverage sent, no invented label");
assert.deepEqual(compare.runBadge(covered("usable_with_warnings", known)),
  { state: "ready", detail: "Finished · converged · mesh independence not studied · scope: smooth tube bore only" });
assert.deepEqual(compare.runBadge(covered("unchecked", { ...known, state: "unknown", scope: null, reason: "x" })),
  { state: "ready", detail: "Finished · converged · coverage unknown" }, "converged residuals and unknown coverage are two statements");

// ---- Wiring on the page ----
const page = read("src/pages/DesignProject.tsx");
const blocks = read("src/pages/CfdResultsCompare.tsx");
const slice = read("src/pages/CfdFieldSlicePanel.tsx");
assert.ok(blocks.includes("{notConverged(run) ? <p>Not converged: values are a last iterate</p>"), "a finished run that missed its residual target says its values are a last iterate");
assert.ok(blocks.includes('{scope ? <p role="note" className="design-project__result-scope">{scope}</p> : null}'), "every compared block carries its scope label");
assert.ok(read("src/pages/DesignPartView.tsx").includes("scope={finished[0] ? coverageLabel(finished[0]) : null}") && read("src/components/space3d/SpaceCanvas.tsx").includes("{scope ? <small title={scope}>{scope.split(\" · \")[0]}</small> : null}"), "the 3D probe readout repeats the scope");
assert.ok(read("src/pages/CfdRunsPanel.tsx").includes('<details aria-label="Physical coverage" open>'), "run detail shows the full coverage manifest");
assert.ok(page.includes("<CfdResultBlocks") && page.includes("<CfdRunPicker runs={cfdRuns} chosen={compareIds} onChoose={setCompareIds} />"), "Results shows the blocks and the picker");
assert.ok(page.includes('node: stage === "CFD" ? "Results" :'), "selecting a component on CFD opens Results");
assert.ok(/<summary>Registro completo e modello ridotto<\/summary>\s*\{recordsOpen \? <StudyTemplatesPanel/.test(page), "the full record is folded under the new run");
assert.ok(!page.includes('selectedNode === "Studies"'), "no separate Studies screen");
assert.ok(page.includes('designTarget("design.field.expand")'), "the Expand field toggle stays on Results");
assert.ok(blocks.includes('type="checkbox"') && blocks.includes('<legend>Compare runs</legend>') && blocks.includes('designTarget("design.field.compare")'), "each run has a compare checkbox");
assert.ok(blocks.includes("shown.map((run, index)") && blocks.includes("primary={index === 0}"), "one block per compared run, only the first carries the stable targets");
assert.ok(blocks.includes('<DesignStatus state={badge.state}'), "without a run the same block reads empty with a status dot");
assert.ok(slice.includes("run: CfdRun | null") && !slice.includes("listComponentCfdRuns"), "the field section renders the run it is given");

assert.match(read("package.json"), /"test:cfd-compare": "node tests\/cfd-results-compare\.mjs"/);
assert.match(read("package.json"), /npm run test:cfd-compare/);
console.log("cfd results compare ok");
