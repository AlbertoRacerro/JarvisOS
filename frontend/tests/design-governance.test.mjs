import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const module = { exports: {} };
new Function(
  "require",
  "module",
  "exports",
  ts.transpileModule(readFileSync(resolve(root, "src/components/design/governanceLogic.ts"), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS },
  }).outputText,
)(() => ({}), module, module.exports);

const {
  CATEGORY_LABEL,
  LEVEL_SHORT,
  LEVEL_TONE,
  IMPACT_LABEL,
  formatRelDelta,
  formatGovNumber,
  governanceChip,
  verdictLabel,
} = module.exports;

assert.equal(CATEGORY_LABEL.geometry, "Geometria");
assert.equal(CATEGORY_LABEL.prototype, "Prototipo");
assert.equal(LEVEL_SHORT.L0_concept, "L0");
assert.equal(LEVEL_SHORT.L3_frozen_clean, "L3");
assert.equal(LEVEL_TONE.L3_frozen_clean, "success");
assert.equal(IMPACT_LABEL.clean, "Nessuna variazione rispetto al congelamento");

assert.equal(formatRelDelta(0.25), "+25,0%");
assert.equal(formatRelDelta(-0.105), "-10,5%");
assert.equal(formatRelDelta(null), "—");
assert.equal(formatGovNumber(12.345, "degC"), "12,35 °C");
assert.equal(formatGovNumber(null, "Pa"), "—");
assert.equal(verdictLabel("met"), "Soddisfatto");
assert.equal(verdictLabel("violated"), "Violato");
assert.equal(verdictLabel("removed"), "Rimosso");

const chip = governanceChip({
  validation_level: { level: "L2_field_checked" },
  holds: [{ status: "open" }, { status: "resolved" }],
  auto_holds: [{ severity: "stale" }],
});
assert.deepEqual(chip, { levelShort: "L2", tone: "info", openHoldCount: 2 });

// Static wiring checks
const page = readFileSync(resolve(root, "src/pages/DesignProject.tsx"), "utf8");
assert.ok(page.includes("<DesignGovernance"), "DesignProject renders DesignGovernance");

const ui = readFileSync(resolve(root, "src/components/design/DesignGovernance.tsx"), "utf8");
assert.ok(ui.includes("Livello di validazione"));
assert.ok(ui.includes("Congela versione"));
assert.ok(ui.includes("Lista HOLD (Cosa manca)"));
assert.ok(ui.includes("HOLD automatici dai requisiti"));

console.log("design governance: ok");
