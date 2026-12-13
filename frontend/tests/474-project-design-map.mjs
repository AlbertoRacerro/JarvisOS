import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, "..");
const read = (relative) => fs.readFileSync(path.join(root, relative), "utf8");
const assert = (condition, message) => {
  if (!condition) throw new Error(`474 frontend conformance failure: ${message}`);
};

const api = read("src/api/projectKnowledge.ts");
const surface = read("src/components/fusion/FinalOperatorReadSurface.tsx");
const panel = read("src/components/fusion/ProjectKnowledgePanel.tsx");
const mapView = read("src/components/fusion/DesignMapView.tsx");
const pkg = JSON.parse(read("package.json"));

// 1. Owner kinds and map endpoints in API client
assert(api.includes('"design_variable"') && api.includes('"design_coupling"'), "projectKnowledge.ts must include design_variable and design_coupling owner kinds");
assert(api.includes("/design-map"), "projectKnowledge.ts must call /design-map");
assert(api.includes("/design-map/propagation/"), "projectKnowledge.ts must call /design-map/propagation/{id}");
assert(api.includes("updateProjectKnowledgeDraft"), "projectKnowledge.ts must expose updateProjectKnowledgeDraft");

// 2. Two-button Record / Mappa switch on Project Basis
assert(surface.includes(">Record<") && surface.includes(">Mappa<"), "FinalOperatorReadSurface must render Record / Mappa switch");
assert(surface.includes('aria-label="Project Basis view mode"'), "FinalOperatorReadSurface must label Record / Mappa switch");
assert(surface.includes("mode={basisMode}"), "FinalOperatorReadSurface must pass basisMode to ProjectKnowledgePanel");

// 3. Single draft state in ProjectKnowledgePanel wired to DesignMapView
assert(panel.includes("DesignMapView"), "ProjectKnowledgePanel must render DesignMapView");
assert(panel.includes("updateProjectKnowledgeDraft"), "ProjectKnowledgePanel must append map operations to current draft");
assert(panel.includes("dangling_couplings"), "ProjectKnowledgePanel must surface dangling couplings in impact details");
assert(
  panel.includes("stageOperations = (newOperations: ProjectKnowledgeOperation[]): Promise<boolean>"),
  "ProjectKnowledgePanel stageOperations must return Promise<boolean>"
);
assert(
  panel.includes("expected_revision_token: nextDraft.revision_token") && panel.includes("operations: priorOperations"),
  "ProjectKnowledgePanel must roll back or synchronize draft revision token when preview fails"
);
assert(
  mapView.includes("onStageOperations: (operations: ProjectKnowledgeOperation[]) => Promise<boolean>"),
  "DesignMapView onStageOperations prop must return Promise<boolean>"
);
assert(
  mapView.includes("const ok = await onStageOperations(") &&
    mapView.includes("if (!ok) return;\n    setVarName") &&
    mapView.includes("if (!ok) return;\n    setCouplingExplanation"),
  "DesignMapView must only clear form inputs when onStageOperations succeeds"
);

// 4. DesignMapView labels: states, horizons (explicit unset), forms, path & per-hop effects
for (const pattern of [
  "Nuova variabile",
  "Nuovo legame",
  "Orizzonte non impostato",
  "prototype",
  "pilot",
  "plant",
  "long_term",
  "open",
  "bounded",
  "decided",
  "increases",
  "decreases",
  "changes",
  "unknown",
  "kpi_not_in_preferences",
  "reaching_couplings",
  "linked_decisions",
  "Aggiorna orizzonte",
]) {
  assert(mapView.includes(pattern), `DesignMapView.tsx missing required label/pattern: ${pattern}`);
}

// 5. Build chain registration
assert(pkg.scripts?.["test:474"] === "node tests/474-project-design-map.mjs", "package.json must expose test:474");
assert(pkg.scripts?.build?.includes("npm run test:474"), "npm run build must run test:474");

console.log("474 Project Design Map frontend conformance: PASS");
