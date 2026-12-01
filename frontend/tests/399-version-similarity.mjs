import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
const component = read("src/components/design/VersionSimilarity.tsx");
const api = read("src/api/designProject.ts");
const page = read("src/pages/DesignProject.tsx");

// Spec 399: a collapsed "Similitudine di scala" section in the Versions fold; nothing is fetched until "Confronta".
assert.ok(component.includes("<summary>Similitudine di scala</summary>"), "section title");
assert.ok(component.includes("data-version-similarity"), "section carries data-version-similarity for the walk");
for (const label of ["Reference version", "Candidate version", "Tolerance (%)", ">Confronta<"]) {
  assert.ok(component.includes(label), `missing label ${label}`);
}
assert.ok(!/<details[^>]*\sopen[\s>=]/.test(component), "the section starts collapsed");
assert.ok(!/useEffect/.test(component), "opening the section must not fetch");
assert.ok(component.includes("NumericInput") && !component.includes('type="number"'), "tolerance uses NumericInput");
assert.ok(component.includes("versions[0]?.id") && component.includes("useState(activeVersionId)"), "defaults: first and active version");
assert.ok(component.includes('useState("10")'), "default tolerance 10 %");
assert.ok(component.includes("tolerance <= 1") && component.includes("tolerance > 0"), "tolerance bounds mirror the route");
assert.ok(component.includes("data-similarity-message") && component.includes("not preserved: ${row.reason}"), "message and per-group verdict");
for (const column of ["Group", "Reference", "Candidate", "Ratio", "Result"]) assert.ok(component.includes(`<th>${column}</th>`), `column ${column}`);

assert.ok(api.includes("/similarity`, \"POST\""), "API call posts to /similarity");
assert.ok(api.includes("reference_version_id: referenceVersionId") && api.includes("candidate_version_id: candidateVersionId"), "request body");
assert.ok(page.includes("<VersionSimilarity ") && page.indexOf("<VersionSimilarity ") > page.indexOf("<summary>Versions</summary>"), "rendered in the Versions fold");

console.log("399 version similarity checks passed");
