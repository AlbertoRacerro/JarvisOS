import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const panel = readFileSync(new URL("../src/components/coding/CommitmentsPanel.tsx", import.meta.url), "utf8");
const workbench = readFileSync(new URL("../src/pages/CodingWorkbench.tsx", import.meta.url), "utf8");
const client = readFileSync(new URL("../src/api/client.ts", import.meta.url), "utf8");

for (const label of ["Richieste e regole", "Aperte", "Chiuse con prova", "Riaperte", "Ferme"]) {
  assert.ok(panel.includes(label), `missing ${label}`);
}
assert.match(panel, /role="tablist"/);
assert.match(panel, /role="tabpanel"/);
assert.match(panel, /Registro richieste non disponibile/);
assert.match(workbench, /<CommitmentsPanel\s*\/>/);
assert.match(client, /getCodingCommitments\(\)/);
assert.doesNotMatch(panel, /\bR-[A-Za-z0-9-]+\b|\bL20\w+\b|#\d+/);
