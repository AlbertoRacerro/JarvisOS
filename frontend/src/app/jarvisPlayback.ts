// What Jarvis changed on a flowsheet, played back one box at a time so it can be followed on the screen.
// Every frame is the saved flowsheet with the changes made so far: nothing shown here is invented or typed twice.
import { formatQuantity, type DraftObject, type DraftProjection, type StoredQuantity } from "../api/processDraft";

export type PlaybackFrame = Readonly<{
  draft: DraftProjection;
  /** The object whose boxes are open, when the change belongs to one. */
  selectedId: string | null;
  /** The change is in the fluid and thermodynamics drawer. */
  setup: boolean;
  /** The place to point at, as in data-jarvis-target. */
  target: string;
  label: string;
}>;

/** The drawing itself, for what is no longer on it. */
export const DRAWING_TARGET = "process.drawing";
export const objectTarget = (id: string) => `process.object.${id}`;
export const fieldTarget = (key: string) => `process.field.${key}`;

type Values = Record<string, unknown>;
const same = (a: unknown, b: unknown) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);
const HOLDERS = ["params", "options", "spec"] as const;

function shown(key: string, value: unknown): string {
  if (value === undefined || value === null) return "—";
  if (typeof value === "object" && "value" in value && "unit" in value) return formatQuantity(value as StoredQuantity);
  if (key === "composition") return Object.entries(value as Record<string, number>).filter(([, part]) => part).map(([name, part]) => `${name} ${Number((part * 100).toPrecision(4))}%`).join(" · ");
  return typeof value === "object" ? "" : String(value);
}

/** The object with none of the values that will be filled in after it. */
const bare = (item: DraftObject): DraftObject => ({ ...item, params: {}, options: {}, ...(item.spec ? { spec: {} } : {}) }) as DraftObject;

export function playbackFrames(before: DraftProjection | null, after: DraftProjection): PlaybackFrame[] {
  const frames: PlaybackFrame[] = [];
  let now: DraftProjection = { ...after, objects: before?.objects ?? [], compounds: before?.compounds ?? [], property_package: before?.property_package ?? null,
    ...(before ? { results: before.results, findings: before.findings } : {}) };
  const show = (next: Partial<DraftProjection>, frame: Omit<PlaybackFrame, "draft">) => { now = { ...now, ...next }; frames.push({ draft: now, ...frame }); };
  const put = (item: DraftObject) => ({ objects: now.objects.some((other) => other.id === item.id) ? now.objects.map((other) => (other.id === item.id ? item : other)) : [...now.objects, item] });

  if (!same(now.compounds, after.compounds)) show({ compounds: after.compounds }, { selectedId: null, setup: true, target: fieldTarget("compounds"), label: after.compounds.join(", ") || "—" });
  if (now.property_package !== after.property_package) show({ property_package: after.property_package }, { selectedId: null, setup: true, target: fieldTarget("property_package"), label: after.property_package ?? "—" });

  const kept = new Set(after.objects.map((item) => item.id));
  for (const gone of now.objects.filter((item) => !kept.has(item.id)))
    show({ objects: now.objects.filter((item) => item.id !== gone.id) }, { selectedId: null, setup: false, target: DRAWING_TARGET, label: `${gone.tag} ×` });

  // Making room is no news: what only moved is in its new place from the start.
  const placed = new Map(after.objects.map((item) => [item.id, item]));
  now = { ...now, objects: now.objects.map((item) => { const to = placed.get(item.id); return to ? { ...item, x: to.x, y: to.y, route: to.route } : item; }) };
  const old = new Map(now.objects.map((item) => [item.id, item]));
  // A connection can only be drawn between units that are already there; what enters and leaves comes last.
  const rank = (item: DraftObject) => (old.has(item.id) ? 3 : item.kind === "unit" ? 0 : item.source && item.target ? 1 : 2);
  const ordered = after.objects.map((item, index) => ({ item, index })).sort((a, b) => rank(a.item) - rank(b.item) || a.index - b.index);
  for (const { item } of ordered) {
    const known = old.get(item.id);
    if (known && same(known, item)) continue;
    let drawn = known ?? bare(item);
    const outside = { ...item, params: drawn.params, options: drawn.options, ...(item.spec ? { spec: drawn.spec ?? {} } : {}), mode: drawn.mode } as DraftObject;
    if (!known || !same(drawn, outside)) {
      drawn = outside;
      show(put(drawn), { selectedId: item.id, setup: false, target: objectTarget(item.id), label: item.tag });
    }
    if (!same(drawn.mode, item.mode)) {
      drawn = { ...drawn, mode: item.mode };
      show(put(drawn), { selectedId: item.id, setup: false, target: fieldTarget("mode"), label: shown("mode", item.mode).replace(/_/g, " ") });
    }
    for (const holder of HOLDERS) {
      const next = (item as unknown as Record<string, Values | undefined>)[holder];
      if (!next) continue;
      for (const key of Object.keys(next)) {
        const have = (drawn as unknown as Record<string, Values | undefined>)[holder] ?? {};
        if (same(have[key], next[key])) continue;
        drawn = { ...drawn, [holder]: { ...have, [key]: next[key] } } as DraftObject;
        const label = shown(key, next[key]);
        if (!label || key === "composition_basis") { now = { ...now, ...put(drawn) }; continue; }
        show(put(drawn), { selectedId: item.id, setup: false, target: fieldTarget(key), label });
      }
    }
    now = { ...now, ...put(item) };
  }
  return frames;
}

/** Long enough to read a value, short enough that a whole plant never keeps the user waiting. */
export const framePace = (count: number) => Math.round(Math.min(900, Math.max(160, 15000 / Math.max(1, count))));

// The page a kind of work belongs to; the names are those the backend reads from the message (agents/hermes/ways.py NEEDS).
const SCREENS: Readonly<Record<string, string>> = {
  flowsheet: "/design/process",
  flow_simulation: "/design/project?stage=cfd",
  strength: "/design/project?stage=mechanics",
  materials: "/design/project?stage=materials",
  costs: "/design/project?stage=costs",
  drawing: "/design/bluecad",
  write_down: "/memory/project-basis",
};
const SURFACES: Readonly<Record<string, string>> = { process: "flowsheet", bluecad: "drawing", decisions: "write_down" };

/** Where the work is happening: the page of the last change, or the first page the request speaks of. */
export function followedScreen(screens: readonly string[], lastSurface: string | null): string | null {
  const changed = lastSurface ? SCREENS[SURFACES[lastSurface] ?? ""] : undefined;
  // Writing something down goes with other work; its page opens by itself only when it is all there is to see.
  const first = [...screens.filter((name) => name !== "write_down"), ...screens].map((name) => SCREENS[name]);
  return changed ?? first.find(Boolean) ?? null;
}

const screenOf = (href: string) => { const url = new URL(href, "http://x"); return `${url.pathname}?${url.searchParams.get("stage") ?? ""}`; };
/** Open the page of the work only once, and only while the user is still where the last one left them. */
export const mayFollow = (href: string, opened: readonly string[], here: string) =>
  !opened.includes(href) && (!opened.length || screenOf(opened[opened.length - 1]) === screenOf(here));
