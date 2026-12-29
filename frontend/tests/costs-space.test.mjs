// Costi space: the pure reading of the economics numbers (sureness, where a warning leads, sensitivity bars, what a preview moved).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const module = { exports: {} };
new Function("require", "module", "exports", ts.transpileModule(readFileSync(resolve(root, "src/pages/designCostsLogic.ts"), "utf8"),
  { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText)(() => ({}), module, module.exports);
const { numberText, spotLabel, spotRow, spotSure, totalSure, missingPlace, missingText, sensitivityRows, headlines, movedBy } = module.exports;

const spot = (item_id, name, amount = 10, share_pct = 50) => ({ item_id, name, category: "x", amount, share_pct });
const model = (over = {}) => ({
  assumptions: { currency: "EUR", contingency_pct: 15 }, opex_items: [{ id: "o1" }],
  capex_items: [{ id: "c1", active_volume_tier: "1", quote_1: { unit_cost: 5, source: "Offerta 12", quote_date: null } }, { id: "c2" }],
  production_drivers: { service_life_years: { provenance: "literature" }, areal_productivity_g_m2_day: { provenance: "assumed" }, specific_energy_kwh_per_kg: { provenance: "measured" }, maintenance_hours_per_month: { provenance: "measured" } },
  ...over,
});
const evaluation = (over = {}) => ({
  currency: "EUR", missing_items: [], total_capex_with_contingency: 1000, total_annual_opex: 200, total_annualized_cost: 300, cost_per_kg_dry_weight: null,
  driver_sensitivities: [], ...over,
});

assert.equal(numberText(1234567), "1.234.567");
assert.equal(numberText(12.345), "12,35", "small numbers keep two decimals");

assert.equal(spotLabel(spot("capex:c1", "Pompa (CAPEX)")), "Pompa");
assert.equal(spotLabel(spot("allowance:contingency", "Contingency allowance (CAPEX)")), "Contingenza");
assert.equal(spotLabel(spot("subcat:labor", "labor")), "Personale");
assert.deepEqual(spotRow(spot("capex:c1", "x"), "annual"), { detail: "capex", id: "c1" });
assert.deepEqual(spotRow(spot("c1", "x"), "capex"), { detail: "capex", id: "c1" });
assert.deepEqual(spotRow(spot("allowance:contingency", "x"), "annual"), { detail: "ipotesi", id: null });
assert.equal(spotRow(spot("zzz", "x"), "annual"), null);

assert.equal(spotSure(spot("capex:c1", "x"), model()).word, "preventivo", "a quote with a source is a quote");
assert.equal(spotSure(spot("capex:c2", "x"), model()).word, "stima", "a typed price without a source is an estimate");
assert.equal(spotSure(spot("allowance:contingency", "x"), model()).word, "ipotesi");
assert.equal(totalSure(evaluation(), model()).word, "stima");
assert.equal(totalSure(evaluation({ missing_items: [{ kind: "missing_capex_unit_cost" }] }), model()).word, "parziale");
assert.equal(totalSure(evaluation({ missing_items: [{ kind: "missing_production_driver" }] }), model()).word, "stima", "a missing driver does not make the cost partial");
assert.equal(totalSure(evaluation(), model({ capex_items: [], opex_items: [] })).word, "", "nothing entered: no word");

assert.deepEqual(missingPlace({ kind: "missing_production_driver", item_id: null, name: "culture_area_m2" }), { detail: "driver", id: null });
assert.deepEqual(missingPlace({ kind: "missing_opex_cost", item_id: "o1", name: "x" }), { detail: "opex", id: "o1" });
assert.deepEqual(missingPlace({ kind: "missing_capex_unit_cost", item_id: "c2", name: "x" }), { detail: "capex", id: "c2" });
assert.equal(missingText({ kind: "missing_capex_unit_cost", item_id: "c2", name: "Pompa" }), "Pompa: costo unitario");
assert.equal(missingText({ kind: "missing_production_driver", item_id: null, name: "culture_area_m2" }), "Area: valore del driver");

const rows = sensitivityRows(evaluation({ driver_sensitivities: [
  { driver: "service_life_years", provenance: "assumed", sensitivity_pct: 20, cost_per_kg_at_minus_pct: 3, cost_per_kg_at_plus_pct: 1, cost_per_kg_min: 1, cost_per_kg_max: 3, delta_cost_per_kg_spread: 2 },
  { driver: "specific_energy_kwh_per_kg", provenance: "measured", sensitivity_pct: 10, cost_per_kg_at_minus_pct: 1.9, cost_per_kg_at_plus_pct: 2.1, cost_per_kg_min: 1.9, cost_per_kg_max: 2.1, delta_cost_per_kg_spread: 0.2 }] }));
assert.equal(rows[0].width, 100); assert.ok(rows[1].width < 15 && rows[1].width >= 3);
assert.equal(rows[0].sure.word, "ipotesi"); assert.equal(rows[1].sure.word, "misurato");
assert.deepEqual(sensitivityRows(evaluation()), [], "no drivers: no bars");

const cards = headlines(evaluation(), model(), evaluation({ total_annualized_cost: 250 }));
assert.deepEqual(cards.map((card) => card.id), ["investimento", "esercizio", "totale", "al-kg"]);
assert.equal(cards[2].value, 300); assert.equal(cards[2].before, 250);
assert.equal(cards[3].value, null, "no per-kg cost without its drivers: empty, never a default");
assert.equal(headlines(evaluation(), model({ capex_items: [], opex_items: [] }), null)[0].value, null);
assert.equal(movedBy(300, 250), 50); assert.equal(movedBy(300, 300), null); assert.equal(movedBy(null, 3), null);

console.log("costs space: ok");
