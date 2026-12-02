import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
const component = read("src/components/design/EvidenceDistance.tsx");
const api = read("src/api/designProject.ts");
const page = read("src/pages/DesignProject.tsx");

// Spec 400: a collapsed "Distanza dalle prove" section in the Versions fold; nothing is fetched until "Verifica distanza".
assert.ok(component.includes("<summary>Distanza dalle prove</summary>"), "section title");
assert.ok(component.includes("data-evidence-distance"), "section carries data-evidence-distance for the walk");
assert.ok(component.includes("Verifica distanza"), "action button label");
assert.ok(component.includes("<label htmlFor=\"evidence-distance-version\">Version</label>"), "version label");
assert.ok(!/<details[^>]*\sopen[\s>=]/.test(component), "the section starts collapsed");
assert.ok(!/useEffect/.test(component), "opening the section must not fetch");
assert.ok(component.includes("useState(activeVersionId)"), "defaults to active version");
assert.ok(component.includes("data-evidence-reliability"), "renders reliability badge");
assert.ok(component.includes("data-evidence-distance-message"), "renders plain summary message");
assert.ok(component.includes("Nearest case") && component.includes("Score") && component.includes("Effective factor"), "renders nearest case, score, factor");
for (const column of ["Group", "Reference", "Candidate", "Ratio", "Log distance"]) {
  assert.ok(component.includes(`<th>${column}</th>`), `column ${column}`);
}

assert.ok(api.includes("getDesignVersionEvidenceDistance") && api.includes("/evidence-distance"), "API call hits /evidence-distance");
assert.ok(
  page.includes("<EvidenceDistance ")
  && page.indexOf("<EvidenceDistance ") > page.indexOf("<VersionSimilarity ")
  && page.indexOf("<EvidenceDistance ") > page.indexOf("<summary>Versions</summary>"),
  "mounted in Versions fold right after VersionSimilarity"
);
assert.ok(page.includes("versions.versions.length > 0"), "visible whenever project has at least one version");

console.log("400 evidence distance checks passed");
