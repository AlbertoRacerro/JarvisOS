import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { buildSurfaceRef, isToolCallShaped } from "../src/components/ai/workspaceActionPresentation.ts";

// Spec 410: KPI preferences memory controls in Confronta versioni and chat versions surface.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const read = (path) => readFileSync(resolve(root, path), "utf8");

const section = read("src/components/design/VersionPareto.tsx");
const api = read("src/api/designProject.ts");
const sidecar = read("src/components/ai/useJarvisSidecar.tsx");

assert.match(section, /Pesi salvati: rev \{prefs\.current\.revision\}/, "saved preferences revision line");
assert.match(section, />Salva come preferenze<\/button>/, "save preferences button");
assert.match(section, /<details className="design-project__pareto-history">[\s\S]*?<summary>Cronologia pesi<\/summary>/, "collapsed preferences history");
assert.match(section, />Ripristina<\/button>/, "restore revision button");
assert.match(section, /rowsFromPreferences/, "rows start from stored preferences");
assert.match(section, /jarvis:workspace-action/, "refreshes when chat updates KPI preferences");
assert.match(section, /saveKpiPreferences[\s\S]*?setResult\(null\)/, "clears stale Pareto result after saving preferences");
assert.match(section, /restoreKpiPreferences[\s\S]*?setResult\(null\)/, "clears stale Pareto result after restoring revision");
assert.match(section, /jarvis:workspace-action[\s\S]*?setResult\(null\)/, "clears stale Pareto result on chat versions action");

assert.match(api, /\/kpi-preferences`/, "GET and PUT kpi-preferences routes");
assert.match(api, /\/kpi-preferences\/restore`/, "POST kpi-preferences/restore route");
assert.match(api, /kind:\s*"stored";\s*revision:\s*number/, "Pareto weights_source stored shape");

assert.deepEqual(buildSurfaceRef("design-project", null, { draft_id: null, process_selection: [] }), {
  route_id: "design-versions",
});
assert.equal(
  isToolCallShaped('{"op":"set_kpi_preferences","objectives":[{"kpi":"yield","sense":"maximize","weight":2}]}'),
  true,
);
assert.equal(isToolCallShaped("jarvis_versions_act({})"), true);
assert.match(sidecar, /"versions"/, "sidecar listens for versions surface updates");

console.log("kpi preferences controls: ok");

// The chat beside Design knows which component is open; in the plant it sees the flowsheet itself.
assert.deepEqual(buildSurfaceRef("design-project", null, { draft_id: null, process_selection: [] }, null, "?stage=cfd&component=c1&node=results"),
  { route_id: "design-versions", component_id: "c1", stage: "cfd" });
assert.deepEqual(buildSurfaceRef("design-project", null, { draft_id: "d1", process_selection: [] }, null, ""),
  { route_id: "design-process", draft_id: "d1", process_selection: [] });
// A variant keeps its plant elsewhere with the same draft ids: the chat must never edit the first version's plant instead.
assert.deepEqual(buildSurfaceRef("design-project", null, { draft_id: "d1", process_selection: [], workspace_id: "variant" }, null, "", "project"),
  { route_id: "design-versions", stage: "variant-plant" });
assert.equal(buildSurfaceRef("design-project", null, { draft_id: "d1", process_selection: [], workspace_id: "project" }, null, "", "project").route_id, "design-process");
