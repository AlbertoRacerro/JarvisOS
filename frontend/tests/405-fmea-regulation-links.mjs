import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
const page = read("src/pages/DesignProject.tsx");
const api = read("src/api/designProject.ts");

assert.ok(page.includes("<summary>FMEA e normative</summary>"), "inspector fold title");
assert.ok(page.includes('className="design-project__fold"'), "uses the Design fold style");
assert.ok(!/<details[^>]*\sopen[\s>=]/.test(page), "fold starts collapsed");
assert.ok(page.includes("readComponentFmea(projectId, versionId, component.id)"), "fetches the selected component lazily");
assert.ok(page.includes("Nessuna normativa collegata"), "shows the empty regulations state");
assert.ok(page.includes("<h4>Impatto nuova norma</h4>"), "shows the regulation-impact form");
assert.ok(page.includes("Verifica impatto"), "runs the proposed-rule lookup");
assert.ok(api.includes("readComponentFmea") && api.includes("/fmea"), "API helper reads component FMEA");
assert.ok(api.includes("runRegulationImpact") && api.includes("/regulation-impact"), "API helper runs regulation impact");

console.log("405 FMEA and regulation links checks passed");
