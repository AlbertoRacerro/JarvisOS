// Spec 478: the Mesh node's editable setup. Pure helpers so the form maps one-to-one to the saved setup.
import type { MeshFaces, MeshRole, MeshSchema, MeshSetup, Sourced } from "../api/designProject";

export const MESH_ROLES: readonly MeshRole[] = ["inlet", "outlet", "enclosure_wall", "solid_wall"];
export const ROLE_LABELS: Record<MeshRole, string> = {
  inlet: "Inlet", outlet: "Outlet", enclosure_wall: "Enclosure wall", solid_wall: "Body wall",
};

/** One editable value: the text the user typed and where the value came from; empty text means the default. */
export type DraftValue = { text: string; source: string };
export type MeshDraft = {
  enclosureId: string; solidId: string;
  roles: Record<string, MeshRole>; names: Record<MeshRole, string>;
  settings: Record<string, DraftValue>; limits: Record<string, DraftValue>; bands: Record<string, DraftValue>;
  location: DraftValue;
};

export const valueText = (value: unknown): string =>
  value === null || value === undefined ? "" : Array.isArray(value) ? value.join(" ") : String(value);

/** The part with the larger total face area is proposed as the enclosure; the user can swap them. */
export function proposedParts(faces: MeshFaces): [string, string] {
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
  if (usable) for (const role of MESH_ROLES) for (const id of usable.mapping[role].faces) roles[id] = role;
  const names = Object.fromEntries(MESH_ROLES.map((role) => [role, usable?.mapping[role].name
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
  const role = (target: MeshRole) => ({
    name: draft.names[target].trim(),
    faces: Object.entries(draft.roles).filter(([, value]) => value === target).map(([id]) => id),
  });
  const point = draft.location.text.trim();
  return {
    mapping: { candidate_digest: faces.candidate_digest, enclosure_id: draft.enclosureId, solid_id: draft.solidId,
      ...Object.fromEntries(MESH_ROLES.map((target) => [target, role(target)])) },
    settings: sourcedPayload(draft.settings, (name) => schema.settings[name]?.kind ?? "real"),
    limits: sourcedPayload(draft.limits, (name) => schema.limits[name]?.integer ? "int" : "real"),
    bands: sourcedPayload(draft.bands, () => "real"),
    location: point ? { point: parseValue(point, "real3"), source: draft.location.source === "default" ? "user" : draft.location.source } : {},
  };
}

/** Faces a role may take: inlet and outlet sit on the enclosure, the body wall on the body. */
export const rolesFor = (partId: string, draft: MeshDraft): MeshRole[] =>
  partId === draft.solidId ? ["solid_wall"] : ["inlet", "outlet", "enclosure_wall"];

/** Swap which part is the enclosure; every face goes back to its part's wall. */
export function swapParts(draft: MeshDraft, faces: MeshFaces): MeshDraft {
  const next = { ...draft, enclosureId: draft.solidId, solidId: draft.enclosureId, roles: { ...draft.roles } };
  for (const solid of faces.solids) {
    for (const face of solid.faces) next.roles[face.id] = solid.part_id === next.solidId ? "solid_wall" : "enclosure_wall";
  }
  return next;
}

/** A refusal's text; a request-shape refusal (a list of field errors, e.g. a role without faces) names each refused field. */
export function refusalText(cause: unknown, fallback: string): string {
  const detail = cause && typeof cause === "object" && "detail" in cause ? (cause as { detail: unknown }).detail : null;
  if (Array.isArray(detail) && detail.length) {
    return detail.map((item: { loc?: unknown[]; msg?: string }) => {
      const field = (item.loc ?? []).filter((part) => part !== "body").join(".");
      return field ? `${field}: ${item.msg ?? "invalid"}` : item.msg ?? "invalid";
    }).join("; ");
  }
  return cause instanceof Error ? cause.message : fallback;
}

export const STALE_REASON_TEXT: Record<string, string> = {
  setup_changed: "the mesh setup was saved again after this run",
  setup_missing: "no mesh setup is saved now",
  geometry_changed: "the attached geometry changed after this run",
  geometry_unreadable: "the attached geometry cannot be read now",
};
