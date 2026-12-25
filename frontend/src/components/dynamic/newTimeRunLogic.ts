import type { DynScenario } from "./dynamicLogic";

const DAY_MS = 86400000;
const iso = (ms: number) => new Date(ms).toISOString().replace(".000Z", "Z");
export type Weather = Readonly<{ profile_id: string; digest: string; start: string; end: string }>;
/** `save` is false when nothing changed and the saved scenario runs as it is; `why` says what stops the run. */
export type Plan = Readonly<{ scenario: DynScenario | null; save: boolean; why: string | null }>;

/** The weather a scenario runs on: the one it names, else its first. */
export const forcingOf = (scenario: DynScenario) => scenario.profiles.find((row) => row.profile_id === scenario.forcing_profile_id) ?? scenario.profiles[0];

/**
 * The scenario of a new run: the starting one with another weather, first day or length. A change gets a name of its
 * own, because the earlier runs still read their dates from the scenario they were started with.
 */
export function planScenario(base: DynScenario, wanted: Readonly<{ profile: Weather | null; start: string; days: number }>, taken: readonly string[]): Plan {
  const { profile, start, days } = wanted, no = (why: string): Plan => ({ scenario: null, save: false, why });
  if (!profile) return no("Scegli il meteo.");
  if (!/^\d{4}-\d{2}-\d{2}$/.test(start) || !Number.isFinite(Date.parse(start))) return no("Scegli il primo giorno.");
  if (!(days > 0)) return no("Scrivi quanti giorni.");
  // The hour of the starting scenario stays: only the day was chosen.
  const from = start === base.start_utc.slice(0, 10) ? Date.parse(base.start_utc) : Date.parse(`${start}T${base.start_utc.slice(11) || "00:00:00Z"}`);
  const was = Date.parse(base.end_utc) - Date.parse(base.start_utc);
  const length = Math.abs(days * DAY_MS - was) < was * 1e-3 ? was : Math.round(days * DAY_MS / 1000) * 1000;
  if (from < Date.parse(profile.start) || from + length > Date.parse(profile.end)) {
    const day = (value: string) => new Date(value).toLocaleDateString("it-IT", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
    return no(`Questo meteo va dal ${day(profile.start)} al ${day(profile.end)}.`);
  }
  const saved = taken.includes(base.id);
  const same = profile.digest === forcingOf(base)?.digest && from === Date.parse(base.start_utc) && length === was;
  if (saved && same) return { scenario: base, save: false, why: null };
  let id = base.id;
  if (saved) { let n = taken.length + 1; do id = `prova-${n++}`; while (taken.includes(id)); }
  const old = forcingOf(base)?.profile_id, others = base.profiles.filter((row) => row.profile_id !== old && row.profile_id !== profile.profile_id);
  return { scenario: { ...base, id, profiles: [{ profile_id: profile.profile_id, digest: profile.digest }, ...others], ...(base.forcing_profile_id ? { forcing_profile_id: profile.profile_id } : {}), start_utc: iso(from), end_utc: iso(from + length) }, save: true, why: null };
}

/** Seconds left at the pace so far; null while there is too little to tell. */
export const runLeft = (share: number, passed: number): number | null => share >= 0.05 && share < 1 && passed >= 2 ? passed * (1 - share) / share : null;
