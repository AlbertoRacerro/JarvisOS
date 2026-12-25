import { number } from "../space3d/space3dLogic";

// The flowsheet over time: one quantity at a time, read on every unit at the cursor's instant.
export type Quantity = Readonly<{ id: string; label: string; unit: string; offset?: number; factor?: number }>;
const KNOWN: ReadonlyArray<Quantity> = [
  { id: "T_K", label: "Temperatura", unit: "°C", offset: -273.15 },
  { id: "T_water_K", label: "Temperatura acqua", unit: "°C", offset: -273.15 },
  { id: "temperature", label: "Temperatura", unit: "°C", offset: -273.15 },
  { id: "velocity_m_s", label: "Velocità", unit: "m/s" },
  { id: "pressure_drop", label: "Caduta di pressione", unit: "Pa" },
  { id: "pumping_power", label: "Potenza di pompaggio", unit: "W" },
  { id: "O2", label: "Ossigeno disciolto", unit: "mg/L", factor: 1000 },
  { id: "DO", label: "Ossigeno disciolto", unit: "mg/L" },
  { id: "X", label: "Concentrazione", unit: "g/L" },
  { id: "N", label: "Nutriente", unit: "g/L" },
  { id: "pH", label: "pH", unit: "" },
  { id: "co2_aq_mol_m3", label: "CO₂ disciolta", unit: "mol/m³" },
  { id: "CO2", label: "CO₂ disciolta", unit: "mol/m³" },
  { id: "dic_mol_m3", label: "Carbonio inorganico disciolto (DIC)", unit: "mol/m³" },
  { id: "V_m3", label: "Volume", unit: "m³" },
  { id: "mu", label: "Tasso di crescita μ", unit: "1/d" },
  { id: "I_avg", label: "Irradianza media", unit: "µmol/(m²·s)" },
  { id: "par_eq_umol_m2_s", label: "Irradianza PAR equivalente", unit: "µmol/(m²·s)" },
  { id: "par_intercepted_umol_s_m", label: "PAR intercettata", unit: "µmol/(s·m)" },
  { id: "par_absorbed_umol_s_m", label: "PAR assorbita", unit: "µmol/(s·m)" },
  { id: "beam_unshaded_fraction", label: "Frazione fascio non ombreggiata", unit: "" },
  { id: "pass_rate_1_s", label: "Frequenza di passaggio", unit: "1/s" },
  { id: "harvest_X_kg", label: "Biomassa raccolta", unit: "kg" },
  { id: "reynolds_number", label: "Numero di Reynolds", unit: "" },
  { id: "P", label: "Produttività", unit: "" },
  { id: "Q", label: "Portata", unit: "m³/s" },
];
const PRETTY_UNITS: Readonly<Record<string, string>> = {
  "umol/(m2*s)": "µmol/(m²·s)",
  "umol/(s*m)": "µmol/(s·m)",
  "kg/m3": "kg/m³",
  "mol/m3": "mol/m³",
  "m3/s": "m³/s",
  m3: "m³",
  m2: "m²",
};
function prettyUnit(unit: string): string {
  const trimmed = unit.trim();
  if (!trimmed || trimmed === "1" || trimmed === "-" || trimmed === "pH" || trimmed === "unknown" || trimmed === "unit not recorded") return "";
  return PRETTY_UNITS[trimmed] ?? trimmed;
}
/** Totals and means of a whole culture loop: the engine files them under its first reactor's tag, but they are not that reactor's. */
const LOOP = new Set(["X_mean", "N_mean", "volume_m3", "biomass_kg", "T_mean_K", "dic_mean_mol_m3", "pH_mean",
  "pass_transit_time_s", "circulation_Q_m3_s", "net_dilution_1_s", "culture_residence_time_s"]);

/** The quantities at least one flowsheet unit reports in this run; the known ones first, the others under their own name. */
export function quantitiesOf(channels: Readonly<Record<string, string>>, tags: readonly string[]): Quantity[] {
  const found = new Map<string, string>();
  // The longest tag wins, so "PBR_2" is never read as unit "PBR" with quantity "2_…".
  const ordered = [...tags].sort((a, b) => b.length - a.length);
  for (const [name, unit] of Object.entries(channels)) {
    const tag = ordered.find((item) => name.startsWith(`${item}_`));
    const id = tag ? name.slice(tag.length + 1) : null;
    if (id && !LOOP.has(id)) found.set(id, unit);
  }
  // When the run computes the temperature, the profile it was given is only what surrounds the unit.
  const known = KNOWN.filter((item) => found.has(item.id)).map((item) => {
    const rawUnit = (found.get(item.id) ?? "").trim();
    const applyKelvinOffset = item.offset === -273.15 && rawUnit === "K";
    const applyMgFactor = item.factor === 1000 && (rawUnit === "kg/m3" || rawUnit === "g/L");
    const label = item.id === "temperature" && found.has("T_K") ? "Temperatura imposta dal meteo" : item.label;
    if (applyKelvinOffset) return { id: item.id, label, unit: "°C", offset: -273.15 };
    if (applyMgFactor) return { id: item.id, label, unit: "mg/L", factor: 1000 };
    return { id: item.id, label, unit: rawUnit ? prettyUnit(rawUnit) : item.unit };
  });
  const rest = [...found].filter(([id]) => !KNOWN.some((item) => item.id === id)).sort(([a], [b]) => a.localeCompare(b))
    .map(([id, unit]) => ({ id, label: id.replace(/_/g, " "), unit: prettyUnit(unit) }));
  return [...known, ...rest];
}
export const shownValue = (value: number, quantity: Quantity) => value * (quantity.factor ?? 1) + (quantity.offset ?? 0);
export const shownText = (value: number, quantity: Quantity) => `${number(shownValue(value, quantity))}${quantity.unit ? ` ${quantity.unit}` : ""}`;

/** The saved sample at or just before `t`: values between samples are not invented. */
export function sampleAt(times: readonly number[], t: number): number {
  let low = 0, high = times.length - 1;
  while (low < high) { const middle = Math.ceil((low + high) / 2); if (times[middle]! <= t) low = middle; else high = middle - 1; }
  return low;
}
/** "giorno 3, 14:00" from the seconds since the start, with the calendar date when the scenario has one. */
export function instantText(seconds: number, startUtc: string | undefined): string {
  const start = startUtc ? Date.parse(startUtc) : NaN;
  if (Number.isFinite(start)) return new Date(start + seconds * 1000).toLocaleString("it-IT", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "UTC" });
  const minutes = Math.floor(seconds / 60);
  return `giorno ${Math.floor(minutes / 1440) + 1}, ${String(Math.floor(minutes / 60) % 24).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
}
