import type { CostHotspot, EconomicsEvaluation, EconomicsModelInput, MissingCostItem, ProductionDrivers } from "../api/economics";

/** The side pane of Costi: the editable details, one click deeper than the overview. */
export type CostDetail = "capex" | "opex" | "ipotesi" | "driver" | "scomposizione" | "versioni";

export const DETAIL_LABEL: Record<CostDetail, string> = {
  capex: "Voci di investimento", opex: "Voci di esercizio", ipotesi: "Ipotesi", driver: "Driver e costo al kg",
  scomposizione: "Da dove vengono", versioni: "Confronta versioni",
};

export const OPEX_LABEL: Record<string, string> = {
  utilities_energy: "Energia e utenze", raw_materials: "Materie prime", consumables: "Consumabili", labor: "Personale",
  maintenance: "Manutenzione", waste_treatment: "Rifiuti", insurance_overhead: "Assicurazioni e generali", other: "Altro",
};

export const DRIVER_LABEL: Record<string, string> = {
  service_life_years: "Vita utile", maintenance_hours_per_month: "Ore di manutenzione", areal_productivity_g_m2_day: "Produttività per area",
  specific_energy_kwh_per_kg: "Energia per kg", maintenance_hourly_rate: "Tariffa manutenzione", culture_area_m2: "Area",
  operating_days_per_year: "Giorni operativi", electricity_price_per_kwh: "Prezzo elettricità",
};

/** How sure a number is, in the user's own words: an estimate, from a quote, from a stated assumption, or a source that was measured. */
export type Sure = { word: string; tone: "warn" | "ok" | "info" | "none" };

/** One word, one colour everywhere. */
const SURE_TONE: Record<string, Sure["tone"]> = { stima: "warn", ipotesi: "warn", parziale: "warn", preventivo: "ok", "da preventivi": "ok", misurato: "ok", letteratura: "info" };
export const sure = (word: string): Sure => ({ word, tone: SURE_TONE[word] ?? "none" });

export function numberText(value: number): string {
  const digits = Math.abs(value) >= 100 || Number.isInteger(value) ? 0 : 2;
  return value.toLocaleString("it-IT", { minimumFractionDigits: digits, maximumFractionDigits: digits, useGrouping: "always" as unknown as boolean });
}

export const moneyText = (value: number, currency: string): string => `${numberText(value)} ${currency}`;

export const signedNumber = (value: number): string => `${value > 0 ? "+" : value < 0 ? "−" : ""}${numberText(Math.abs(value))}`;

const stripSide = (name: string) => name.replace(/ \((CAPEX|OPEX)\)$/, "");

/** The name the backend gives a row, without its English side tag or allowance wording. */
export function spotLabel(spot: CostHotspot): string {
  if (spot.item_id.endsWith("allowance:contingency")) return "Contingenza";
  if (spot.item_id.endsWith("allowance:periodic_maintenance")) return "Manutenzione periodica";
  if (spot.item_id.startsWith("subcat:")) return OPEX_LABEL[spot.name] ?? spot.name;
  return stripSide(spot.name);
}

/** The id of the CAPEX/OPEX row a hotspot stands for, and which list it lives in; null for allowances and groups. */
export function spotRow(spot: CostHotspot, side: "capex" | "opex" | "annual"): { detail: "capex" | "opex" | "ipotesi"; id: string | null } | null {
  const id = spot.item_id;
  if (id.startsWith("subcat:")) return { detail: "opex", id: null };
  if (id === "allowance:contingency") return { detail: "ipotesi", id: null };
  if (id === "allowance:periodic_maintenance") return { detail: "ipotesi", id: null };
  if (id.startsWith("capex:")) return { detail: "capex", id: id.slice(6) };
  if (id.startsWith("opex:")) return { detail: "opex", id: id.slice(5) };
  return side === "annual" ? null : { detail: side, id };
}

export function spotSure(spot: CostHotspot, model: EconomicsModelInput): Sure {
  if (spot.item_id.includes("allowance:")) return sure("ipotesi");
  const row = spotRow(spot, "annual");
  if (row?.detail === "capex") {
    const item = model.capex_items.find((entry) => entry.id === row.id);
    const tier = item?.active_volume_tier;
    const quote = tier && item ? item[`quote_${tier}` as "quote_1" | "quote_1k" | "quote_10k"] : null;
    return quote?.source?.trim() ? sure("preventivo") : sure("stima");
  }
  if (row?.detail === "opex") return sure("stima");
  return { word: "", tone: "none" };
}

/** One word for a whole total: the weakest source in it. */
export function totalSure(evaluation: EconomicsEvaluation, model: EconomicsModelInput): Sure {
  const costMissing = evaluation.missing_items.some((item) => item.kind !== "missing_production_driver");
  if (!model.capex_items.length && !model.opex_items.length) return { word: "", tone: "none" };
  if (costMissing) return sure("parziale");
  const everyCapexQuoted = model.capex_items.every((item) => {
    const tier = item.active_volume_tier;
    return Boolean(tier && item[`quote_${tier}` as "quote_1" | "quote_1k" | "quote_10k"]?.source?.trim());
  });
  return everyCapexQuoted && !model.opex_items.length ? sure("da preventivi") : sure("stima");
}

export function driverSure(provenance: ProductionDrivers["service_life_years"]["provenance"]): Sure {
  return provenance === "measured" ? sure("misurato") : provenance === "literature" ? sure("letteratura") : sure("ipotesi");
}

/** A warning that takes you to the place: which side pane holds the thing that is missing. */
export function missingPlace(item: MissingCostItem): { detail: CostDetail; id: string | null } {
  if (item.kind === "missing_production_driver") return { detail: "driver", id: null };
  if (item.kind === "missing_opex_cost") return { detail: "opex", id: item.item_id };
  return { detail: "capex", id: item.item_id };
}

export function missingText(item: MissingCostItem): string {
  const what = {
    missing_capex_unit_cost: "costo unitario", missing_opex_cost: "costo annuo o tariffa per consumo", uncosted_component: "nessuna voce collegata",
    missing_cad_volume: "volume CAD", missing_production_driver: "valore del driver", empty_model: "nessuna voce inserita",
  }[item.kind];
  return item.kind === "empty_model" ? what : `${item.kind === "missing_production_driver" ? DRIVER_LABEL[item.name] ?? item.name : item.name}: ${what}`;
}

export type Sensitivity = { driver: string; label: string; spread: number; low: number; high: number; width: number; pct: number; sure: Sure };

/** The drivers that move the cost per kg, biggest first, each with the bar to draw (0–100). */
export function sensitivityRows(evaluation: EconomicsEvaluation): Sensitivity[] {
  const rows = evaluation.driver_sensitivities ?? [];
  const top = Math.max(0, ...rows.map((row) => row.delta_cost_per_kg_spread));
  return rows.map((row) => ({
    driver: row.driver, label: DRIVER_LABEL[row.driver] ?? row.driver, spread: row.delta_cost_per_kg_spread, low: row.cost_per_kg_min, high: row.cost_per_kg_max,
    width: top > 0 ? Math.max(3, (row.delta_cost_per_kg_spread / top) * 100) : 0, pct: row.sensitivity_pct,
    sure: driverSure(row.provenance as ProductionDrivers["service_life_years"]["provenance"]),
  }));
}

export type Headline = { id: string; label: string; unit: string; value: number | null; before: number | null; note: string; sure: Sure };

/** The four numbers a person asks first: what it costs to build, to run for a year, all together per year, and per kg. */
export function headlines(evaluation: EconomicsEvaluation, model: EconomicsModelInput, saved: EconomicsEvaluation | null): Headline[] {
  const currency = evaluation.currency;
  const sure = totalSure(evaluation, model);
  const items = model.capex_items.length + model.opex_items.length;
  const drivers = model.production_drivers;
  // The weakest source among the four drivers decides: any assumption makes the per-kg cost an assumption.
  const sources = drivers ? [drivers.service_life_years, drivers.areal_productivity_g_m2_day, drivers.specific_energy_kwh_per_kg, drivers.maintenance_hours_per_month].map((item) => item.provenance) : [];
  const kgSure = driverSure(sources.includes("assumed") ? "assumed" : sources.includes("literature") ? "literature" : "measured");
  return [
    { id: "investimento", label: "Investimento", unit: currency, value: items ? evaluation.total_capex_with_contingency : null, before: saved?.total_capex_with_contingency ?? null,
      note: `una tantum, con contingenza ${model.assumptions.contingency_pct}%`, sure },
    { id: "esercizio", label: "Esercizio", unit: `${currency}/anno`, value: items ? evaluation.total_annual_opex : null, before: saved?.total_annual_opex ?? null,
      note: "ogni anno, manutenzione inclusa", sure },
    { id: "totale", label: "Costo annuo totale", unit: `${currency}/anno`, value: items ? evaluation.total_annualized_cost : null, before: saved?.total_annualized_cost ?? null,
      note: "investimento spalmato negli anni + esercizio", sure },
    { id: "al-kg", label: "Costo al kg", unit: `${currency}/kg`, value: evaluation.cost_per_kg_dry_weight ?? null, before: saved?.cost_per_kg_dry_weight ?? null,
      note: "serve produttività, area e prezzi", sure: evaluation.cost_per_kg_dry_weight != null ? kgSure : { word: "", tone: "none" } },
  ];
}

/** What a preview moved against the saved model, or null when nothing moved or there is nothing to compare. */
export function movedBy(now: number | null, before: number | null): number | null {
  if (now == null || before == null) return null;
  const delta = now - before;
  return Math.abs(delta) < 0.005 ? null : delta;
}
