import { number } from "../space3d/space3dLogic";

// The flowsheet over time: one quantity at a time, read on every unit at the cursor's instant.
export type Quantity = Readonly<{ id: string; label: string; unit: string; offset?: number; factor?: number }>;
const KNOWN: ReadonlyArray<Quantity> = [
  { id: "T_K", label: "Temperatura", unit: "°C", offset: -273.15 }, { id: "temperature", label: "Temperatura", unit: "°C", offset: -273.15 },
  { id: "velocity_m_s", label: "Velocità", unit: "m/s" },
  { id: "pressure_drop", label: "Caduta di pressione", unit: "Pa" }, { id: "pumping_power", label: "Potenza di pompaggio", unit: "W" },
  { id: "O2", label: "Ossigeno disciolto", unit: "mg/L", factor: 1000 }, { id: "X", label: "Concentrazione", unit: "g/L" }, { id: "N", label: "Nutriente", unit: "g/L" },
  { id: "reynolds_number", label: "Reynolds", unit: "" }
];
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
  const known = KNOWN.filter((item) => found.has(item.id)).map((item) => item.id === "temperature" && found.has("T_K") ? { ...item, label: "Temperatura imposta dal meteo" } : item);
  const rest = [...found].filter(([id]) => !KNOWN.some((item) => item.id === id)).sort(([a], [b]) => a.localeCompare(b))
    .map(([id, unit]) => ({ id, label: id.replace(/_/g, " "), unit: unit === "1" ? "" : unit }));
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
