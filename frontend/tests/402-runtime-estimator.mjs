import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
const component = read("src/components/RuntimeEstimatorPanel.tsx");
const api = read("src/api/benchRuns.ts");
const page = read("src/pages/RunsWorkbench.tsx");

// Spec 402: collapsed "Stima tempi di calcolo" section in RunsWorkbench; fetches only when "Stima tempo" is clicked.
assert.ok(component.includes('className="runtime-estimator"'), "details carries runtime-estimator class");
assert.ok(component.includes("data-runtime-estimator"), "details carries data-runtime-estimator");
assert.ok(component.includes("<summary>Stima tempi di calcolo</summary>"), "section title");
assert.ok(!/<details[^>]*\sopen[\s>=]/.test(component), "section starts collapsed");
assert.ok(!/useEffect/.test(component), "must not fetch on mount");
assert.ok(component.includes("Tipo risolutore"), "solver selector label");
for (const kind of ["cfd", "dynamic", "fem", "runner"]) {
  assert.ok(component.includes(`<option value="${kind}">${kind}</option>`), `solver option ${kind}`);
}
assert.ok(component.includes("Regime / fisica"), "physics key label");
assert.ok(component.includes("Dimensione (celle / ore×unità)"), "size label");
assert.ok(component.includes("Stima tempo"), "action button label");
assert.ok(component.includes("data-runtime-estimate-message"), "renders estimate message");
assert.ok(component.includes("data-scheduling-hint"), "renders scheduling hint badge");
for (const badge of ["Interattivo", "In background", "Notturno"]) {
  assert.ok(component.includes(badge), `badge label ${badge}`);
}
assert.ok(component.includes("data-runtime-extrapolated"), "renders extrapolation notice");

assert.ok(api.includes("getRuntimeEstimate") && api.includes("/engineering/runtime-estimate"), "API helper hits /engineering/runtime-estimate");
assert.ok(page.includes("<RuntimeEstimatorPanel workspaceId={workspaceId} />"), "RunsWorkbench renders RuntimeEstimatorPanel");

console.log("402 runtime estimator checks passed");
