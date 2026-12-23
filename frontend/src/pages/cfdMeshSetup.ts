// Spec 478: the Mesh node's editable setup. Pure helpers so the form maps one-to-one to the saved setup.
import type { CfdRunEvent, CfdRunEvents, MeshFaces, MeshRole, MeshRun, MeshSchema, MeshSetup, Sourced } from "../api/designProject";

export const MESH_ROLES: readonly MeshRole[] = ["inlet", "outlet", "enclosure_wall", "solid_wall"];
export const ROLE_LABELS: Record<MeshRole, string> = {
  inlet: "Inlet", outlet: "Outlet", enclosure_wall: "Enclosure wall", solid_wall: "Body wall",
};

/** One editable value: the text the user typed and where the value came from; empty text means the default. */
export type DraftValue = { text: string; source: string };
export type MeshDraft = {
  enclosureId: string; solidId: string | null;  // null: no internal body (spec 506)
  roles: Record<string, MeshRole>; names: Record<MeshRole, string>;
  settings: Record<string, DraftValue>; limits: Record<string, DraftValue>; bands: Record<string, DraftValue>;
  location: DraftValue;
};

export const valueText = (value: unknown): string =>
  value === null || value === undefined ? "" : Array.isArray(value) ? value.join(" ") : String(value);

/** Roles the draft maps: with no internal body there is no body wall. */
export const activeRoles = (draft: Pick<MeshDraft, "solidId">): readonly MeshRole[] =>
  draft.solidId === null ? MESH_ROLES.filter((role) => role !== "solid_wall") : MESH_ROLES;

export const NO_INTERNAL_BODY_LABEL = "No internal body";

/** The part with the larger total face area is proposed as the enclosure; the user can swap them. One part is the
 * enclosure alone and proposes no internal body. */
export function proposedParts(faces: MeshFaces): [string, string | null] {
  if (faces.solids.length === 1) return [faces.solids[0].part_id, null];
  const area = (index: number) => faces.solids[index].faces.reduce((sum, face) => sum + face.area, 0);
  const [a, b] = faces.solids.map((solid) => solid.part_id);
  return area(0) >= area(1) ? [a, b] : [b, a];
}

/** Draft from a saved setup, or a proposal from the faces: every enclosure face a wall, every body face the body wall. */
export function draftFrom(faces: MeshFaces, schema: MeshSchema, saved: MeshSetup | null): MeshDraft {
  const sourced = (fields: Record<string, unknown>, part: Sourced | undefined) => Object.fromEntries(Object.keys(fields).map((name) => {
    const set = part && name in part.values;
    return [name, { text: set ? valueText(part.values[name]) : "", source: set ? part.sources[name] ?? "user" : "default" }];
  }));
  const usable = saved && !saved.stale && saved.mapping.candidate_digest === faces.candidate_digest ? saved : null;
  const [enclosureId, solidId] = usable ? [usable.mapping.enclosure_id, usable.mapping.solid_id] : proposedParts(faces);
  const roles: Record<string, MeshRole> = {};
  for (const solid of faces.solids) {
    for (const face of solid.faces) roles[face.id] = solid.part_id === solidId ? "solid_wall" : "enclosure_wall";
  }
  if (usable) for (const role of MESH_ROLES) for (const id of usable.mapping[role]?.faces ?? []) roles[id] = role;
  // Names do not depend on the geometry, so a stale mapping still keeps them.
  const names = Object.fromEntries(MESH_ROLES.map((role) => [role, saved?.mapping[role]?.name
    ?? { inlet: "inlet", outlet: "outlet", enclosure_wall: "walls", solid_wall: "body" }[role]])) as Record<MeshRole, string>;
  return {
    enclosureId, solidId, roles, names,
    settings: sourced(schema.settings, saved?.settings), limits: sourced(schema.limits, saved?.limits),
    bands: sourced(schema.bands, saved?.bands),
    location: saved?.location.point ? { text: valueText(saved.location.point), source: saved.location.source } : { text: "", source: "default" },
  };
}

/** Parse typed text by the setting kind; the server checks the domain and names the setting when it refuses. */
export function parseValue(text: string, kind: string): unknown {
  const parts = text.trim().split(/[\s,]+/).filter(Boolean).map(Number);
  const width = { int2: 2, int3: 3, real3: 3 }[kind];
  if (width) return parts.length === width && parts.every(Number.isFinite) ? parts : text.trim();
  if (kind === "bool") return text.trim() === "true" ? true : text.trim() === "false" ? false : text.trim();
  return parts.length === 1 && Number.isFinite(parts[0]) ? parts[0] : text.trim();
}

const sourcedPayload = (draft: Record<string, DraftValue>, kind: (name: string) => string) => {
  const values: Record<string, unknown> = {}; const sources: Record<string, string> = {};
  for (const [name, value] of Object.entries(draft)) {
    if (value.text.trim() === "") continue;
    values[name] = parseValue(value.text, kind(name));
    sources[name] = value.source === "default" ? "user" : value.source;
  }
  return { values, sources };
};

/** The PUT body without the revision guards; a value the user typed is sourced "user" unless it came from elsewhere. */
export function setupPayload(draft: MeshDraft, faces: MeshFaces, schema: MeshSchema) {
  const hasBody = draft.solidId !== null;
  const role = (target: MeshRole) => ({
    name: draft.names[target].trim(),
    faces: Object.entries(draft.roles).filter(([, value]) => value === target).map(([id]) => id).sort(),
  });
  const point = draft.location.text.trim();
  return {
    mapping: { candidate_digest: faces.candidate_digest, enclosure_id: draft.enclosureId, solid_id: draft.solidId,
      ...Object.fromEntries(MESH_ROLES.map((target) => [target, target === "solid_wall" && !hasBody ? null : role(target)])) },
    settings: sourcedPayload(draft.settings, (name) => schema.settings[name]?.kind ?? "real"),
    limits: sourcedPayload(draft.limits, (name) => schema.limits[name]?.integer ? "int" : "real"),
    bands: sourcedPayload(draft.bands, () => "real"),
    location: point ? { point: parseValue(point, "real3"), source: draft.location.source === "default" ? "user" : draft.location.source } : {},
  };
}

/** Faces a role may take: inlet and outlet on either part (a sparger on the body), each wall on its own part. */
export const rolesFor = (partId: string, draft: MeshDraft): MeshRole[] =>
  draft.solidId !== null && partId === draft.solidId ? ["inlet", "outlet", "solid_wall"] : ["inlet", "outlet", "enclosure_wall"];

/** Swap which part is the enclosure; every face goes back to its part's wall. */
export function swapParts(draft: MeshDraft, faces: MeshFaces): MeshDraft {
  if (draft.solidId === null) return draft;
  const next = { ...draft, enclosureId: draft.solidId, solidId: draft.enclosureId, roles: { ...draft.roles } };
  for (const solid of faces.solids) {
    for (const face of solid.faces) next.roles[face.id] = solid.part_id === next.solidId ? "solid_wall" : "enclosure_wall";
  }
  return next;
}

export const STALE_REASON_TEXT: Record<string, string> = {
  setup_changed: "the mesh setup was saved again after this run",
  setup_missing: "no mesh setup is saved now",
  geometry_changed: "the attached geometry changed after this run",
  geometry_unreadable: "the attached geometry cannot be read now",
};

/** The short face id the face table shows; refusals and run evidence use the same one. Ids are `<part>:face:<hash>`, so a
 * plain prefix would read the same for every face of a part: keep the part and the start of the hash. */
export const faceLabel = (id: string) => {
  const match = /^(.+):face:([0-9a-f]+)$/.exec(id);
  return match ? `${match[1]}:${match[2].slice(0, 8)}` : id.slice(0, 12);
};

export const PATCH_NAME = /^[A-Za-z][A-Za-z0-9_]*$/;

/** What the server would refuse before parsing the body: a role without faces or a patch name OpenFOAM cannot use. */
export function draftProblems(draft: MeshDraft): { role: MeshRole; text: string }[] {
  const problems: { role: MeshRole; text: string }[] = [];
  for (const role of activeRoles(draft)) {
    const name = draft.names[role].trim();
    if (!PATCH_NAME.test(name)) problems.push({ role, text: `${ROLE_LABELS[role]} patch name ${name ? `"${name}" ` : ""}must start with a letter and use only letters, digits and _.` });
    if (!Object.values(draft.roles).includes(role)) problems.push({ role, text: role === "solid_wall"
      ? `${ROLE_LABELS[role]} has no faces: the body needs at least one face.`
      : `${ROLE_LABELS[role]} has no faces: set at least one enclosure face to ${ROLE_LABELS[role]}.` });
  }
  return problems;
}

/** A refusal's text as the server wrote it, plus the role, setting and faces it names so the form can mark them. */
export type Refusal = { text: string; code?: string; field?: string; faces: string[]; roles: MeshRole[] };
export function refusalOf(cause: unknown, fallback: string): Refusal {
  const detail = cause && typeof cause === "object" && "detail" in cause ? (cause as { detail: unknown }).detail : undefined;
  if (Array.isArray(detail)) {  // FastAPI request validation: [{loc: ["body", "mapping", "inlet", "faces"], msg}]
    const roles: MeshRole[] = [];
    const lines = detail.map((item: { loc?: unknown[]; msg?: string }) => {
      const loc = (item?.loc ?? []).filter((part) => part !== "body").map(String);
      const role = loc[0] === "mapping" ? MESH_ROLES.find((name) => name === loc[1]) : undefined;
      if (role && !roles.includes(role)) roles.push(role);
      const where = role ? `${ROLE_LABELS[role]} ${loc.slice(2).join(" ") || "patch"}` : loc.join(".");
      return `${where ? `${where}: ` : ""}${item?.msg ?? "invalid"}`;
    });
    return { text: lines.join("; ") || fallback, faces: [], roles };
  }
  if (detail && typeof detail === "object") {
    const item = detail as { code?: string; message?: string; field?: string | null; identities?: string[] };
    const faces = item.identities ?? [];
    const where = item.field ? ` (${item.field})` : faces.length ? ` (${faces.map(faceLabel).join(", ")})` : "";
    return { text: `${item.message ?? item.code ?? fallback}${where}`, code: item.code, field: item.field ?? undefined, faces, roles: [] };
  }
  if (typeof detail === "string") return { text: detail, faces: [], roles: [] };
  return { text: cause instanceof Error ? cause.message : fallback, faces: [], roles: [] };
}

const canonical = (value: unknown): unknown => Array.isArray(value) ? value.map(canonical)
  : value && typeof value === "object" ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a.localeCompare(b)).map(([key, item]) => [key, canonical(item)]))
  : value;
/** Whether saving the draft would send something other than what the saved setup holds. */
export function draftDiffers(draft: MeshDraft, savedDraft: MeshDraft, faces: MeshFaces, schema: MeshSchema): boolean {
  const body = (value: MeshDraft) => JSON.stringify(canonical(setupPayload(value, faces, schema)));
  return body(draft) !== body(savedDraft);
}

/** Why Run mesh is unavailable, or null when it runs the saved setup. */
export function runBlocked(saved: MeshSetup | null, dirty: boolean, live: boolean): string | null {
  if (!saved) return "Save a mesh setup first.";
  if (saved.stale) return "The saved setup is stale; map the faces again and save.";
  if (dirty) return "Unsaved changes: Run mesh runs the saved setup, so save or undo the edits first.";
  if (live) return "A mesh run is already running.";
  return null;
}

export const eventLine = (event: CfdRunEvent) => event.kind === "log" ? `${event.stream}: ${event.line.replace(/\r?\n$/, "")}`
  : event.kind === "progress" ? `Time ${event.time_s} s · Courant ${event.courant_max ?? "pending"}`
  : `iteration ${event.iteration}`;
/** Read every event after the cursor, page by page, until a page comes back empty. */
export async function readEvents(read: (cursor: number) => Promise<CfdRunEvents>, cursor: number, maxPages = 60) {
  const lines: string[] = [];
  for (let page = 0; page < maxPages; page += 1) {
    const result = await read(cursor);
    if (!result.events.length) return { lines, cursor, live: result.live, complete: true };
    lines.push(...result.events.map(eventLine)); cursor = result.cursor;
  }
  return { lines, cursor, live: true, complete: false };
}
/** The notice a log needs when the run stopped recording events. */
export const logNotice = (run: Pick<MeshRun, "events_truncated"> | undefined) => run?.events_truncated
  ? "The run wrote more output than the event log keeps, so this log ends early; each tool's full log is in the case directory (listed under Tool runs)." : null;

/** Nested evidence as [key, text] rows: objects flatten to dotted keys, lists of plain values join. */
export function flatRows(value: unknown, prefix = ""): [string, string][] {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const rows = Object.entries(value).flatMap(([key, item]) => flatRows(item, prefix ? `${prefix}.${key}` : key));
    return rows.length || !prefix ? rows : [[prefix, "none"]];
  }
  if (Array.isArray(value) && value.some((item) => item && typeof item === "object")) {
    return value.flatMap((item, index) => flatRows(item, `${prefix}[${index}]`));
  }
  return [[prefix, value === null || value === undefined ? "none" : Array.isArray(value) ? (value.length ? value.join(", ") : "none") : String(value)]];
}
