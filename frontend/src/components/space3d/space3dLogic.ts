import { ShapeUtils, Vector2 } from "three";
import type {
  CfdField3d,
  CfdField3dSurface,
  GenericCfdField3d,
  GenericCfdField3dSurface,
} from "../../api/designProject";
import {
  cadToGltf,
  convertGenericFieldValue,
  genericFieldRhoAttribution,
  genericFieldUnit,
  reflectedSample,
  transforms,
  type GenericFieldKey,
} from "../../pages/cfdField3d";

// One 3D space for every physics of a part: the geometry stays, and each lens paints its own computed result on it.
export type Lens = "geometry" | "materials" | "fluid" | "structure" | "light" | "reduced";
export type FieldName = "U" | "p";
export type Vec3 = readonly [number, number, number];
export type Bounds = Readonly<{ min: Vec3; max: Vec3 }>;
export type AvailableField = Extract<CfdField3d, { status: "available" }>;

export const size = ({ min, max }: Bounds): Vec3 => [max[0] - min[0], max[1] - min[1], max[2] - min[2]];
export const longestAxis = (bounds: Bounds): 0 | 1 | 2 => {
  const s = size(bounds);
  return s[0] >= s[1] && s[0] >= s[2] ? 0 : s[1] >= s[2] ? 1 : 2;
};

export function fieldBounds(field: AvailableField): { length: number; radius: number } {
  let length = 0, radius = 0;
  for (const surface of field.surfaces) for (const [x, y, z] of surface.points) {
    length = Math.max(length, x); radius = Math.max(radius, Math.hypot(y, z));
  }
  return { length, radius };
}

/**
 * Where a computed bore sits in the drawn part: along its longest axis, centred, from the end with the lower coordinate.
 * `null` when the two no longer describe the same tube (another length, or a bore wider than the part), so an old run
 * is never painted on a changed geometry.
 */
export function placeField(geometry: Bounds, field: AvailableField): { axis: 0 | 1 | 2; origin: Vec3 } | null {
  const { length, radius } = fieldBounds(field);
  const axis = longestAxis(geometry), s = size(geometry);
  const across = Math.min(...s.filter((_, index) => index !== axis));
  if (!(length > 0) || Math.abs(s[axis] - length) > 0.01 * length || 2 * radius > across * 1.01) return null;
  const origin = [0, 1, 2].map((index) => index === axis ? geometry.min[index]! : (geometry.min[index]! + geometry.max[index]!) / 2);
  return { axis, origin: origin as unknown as Vec3 };
}

/** Long thin parts read as a line: the cross-section can be drawn larger. Values and positions stay the computed ones. */
export function sectionScale(bounds: Bounds, minRatio = 0.22): number {
  const s = size(bounds), axis = longestAxis(bounds);
  const across = Math.max(...s.filter((_, index) => index !== axis));
  const wanted = across > 0 ? (minRatio * s[axis]) / across : 1;
  return wanted <= 1.5 ? 1 : wanted >= 10 ? Math.round(wanted) : Math.round(wanted * 2) / 2;
}

// Charter scale: deep blue to chlorophyll. Never a rainbow; warm colours stay free for what is out of range.
const STOPS: readonly Vec3[] = [[12, 47, 98], [24, 104, 158], [52, 150, 150], [104, 176, 92], [196, 214, 110]];
export function flowColor(value: number, min: number, max: number): [number, number, number] {
  if (!Number.isFinite(value)) return [0.5, 0.5, 0.5];
  const t = max > min ? Math.min(1, Math.max(0, (value - min) / (max - min))) : 0.5;
  const x = t * (STOPS.length - 1), i = Math.min(Math.floor(x), STOPS.length - 2), f = x - i;
  return [0, 1, 2].map((k) => (STOPS[i]![k]! + (STOPS[i + 1]![k]! - STOPS[i]![k]!) * f) / 255) as [number, number, number];
}
export const flowGradient = `linear-gradient(to right, ${STOPS.map((c, i) => `rgb(${c.join(",")}) ${(i / (STOPS.length - 1)) * 100}%`).join(", ")})`;

const speed = (u: readonly number[]) => Math.hypot(u[0]!, u[1]!, u[2]!);
/** Kinematic pressure becomes Pa with the density the run was computed with; without it the solver's own unit stays. */
export function valueAt(surface: CfdField3dSurface, index: number, name: FieldName, density: number | null): number {
  return name === "p" ? surface.fields.p.values[index]! * (density ?? 1) : speed(surface.fields.U.values[index]!);
}
export const fieldUnit = (name: FieldName, density: number | null) => name === "U" ? "m/s" : density ? "Pa" : "m²/s²";
export function fieldRange(field: AvailableField, name: FieldName, density: number | null): { min: number; max: number } {
  const k = density ?? 1;
  const mins = field.surfaces.map((s) => name === "p" ? s.fields.p.min * k : s.fields.U.magnitude_min);
  const maxs = field.surfaces.map((s) => name === "p" ? s.fields.p.max * k : s.fields.U.magnitude_max);
  return { min: Math.min(...mins), max: Math.max(...maxs) };
}

export type Patch = Readonly<{ role: "plane" | "wall" | "section"; x: number | null; positions: number[]; values: number[] }>;
const flat = (surface: CfdField3dSurface, axis: 1 | 2) => surface.points.every((point) => Math.abs(point[axis]) < 1e-9);

/**
 * The tube opened along its axis: the computed longitudinal plane across the whole diameter, the wall of the half
 * behind it, and whole cross-sections. The halves that were not computed are the run's own mirror images.
 */
export function openedTube(field: AvailableField, name: FieldName, density: number | null, closed = false): Patch[] {
  const out: Patch[] = [];
  const all = transforms(field, true), mirrored = all.some((copy) => copy.position[2] < 0);
  for (const surface of field.surfaces) {
    const role = surface.kind === "wall" ? "wall" : surface.kind === "section" ? "section" : "plane";
    if (role === "plane" && (closed || !flat(surface, 2))) continue;
    const copies = all.filter((copy) => closed || role === "section" || !mirrored || (role === "wall" ? copy.position[2] < 0 : copy.position[2] > 0));
    const positions: number[] = [], values: number[] = [];
    for (const copy of copies) for (const polygon of surface.polygons) for (let j = 1; j + 1 < polygon.length; j++) {
      for (const index of [polygon[0]!, polygon[j]!, polygon[j + 1]!]) {
        positions.push(...reflectedSample(surface, index, copy).position);
        values.push(valueAt(surface, index, name, density));
      }
    }
    out.push({ role, x: role === "section" ? surface.points[0]![0] : null, positions, values });
  }
  return out;
}

export type ProfilePoint = Readonly<{ x: number; value: number }>;
const byStation = (rows: readonly ProfilePoint[]) => {
  const groups = new Map<string, { x: number; sum: number; count: number }>();
  for (const { x, value } of rows) {
    const key = x.toFixed(5), group = groups.get(key) ?? { x, sum: 0, count: 0 };
    group.sum += value; group.count += 1; groups.set(key, group);
  }
  return [...groups.values()].map(({ x, sum, count }) => ({ x, value: sum / count })).sort((a, b) => a.x - b.x);
};
/** Along the tube: wall pressure, or the speed on the axis. Both read from the computed surfaces, nothing fitted. */
export function axialProfile(field: AvailableField, name: FieldName, density: number | null): ProfilePoint[] {
  const rows: ProfilePoint[] = [];
  for (const surface of field.surfaces) {
    if (name === "p" ? surface.kind !== "wall" : surface.kind !== "symmetry_plane") continue;
    surface.points.forEach((point, index) => {
      if (name === "U" && Math.hypot(point[1], point[2]) > 1e-9) return;
      rows.push({ x: point[0], value: valueAt(surface, index, name, density) });
    });
  }
  return byStation(rows);
}
export function valueOnProfile(profile: readonly ProfilePoint[], x: number): number | null {
  if (!profile.length) return null;
  const after = profile.findIndex((point) => point.x >= x);
  if (after === 0) return profile[0]!.value;
  if (after < 0) return profile[profile.length - 1]!.value;
  const a = profile[after - 1]!, b = profile[after]!;
  return a.value + ((b.value - a.value) * (x - a.x)) / Math.max(b.x - a.x, 1e-12);
}

/** Italian numbers with a sensible count of digits: 0,48 · 43,8 · 18 330. */
export function number(value: number, digits = 3): string {
  if (!Number.isFinite(value)) return "–";
  return new Intl.NumberFormat("it-IT", { maximumSignificantDigits: Math.abs(value) >= 1000 ? 5 : digits, useGrouping: true }).format(value);
}

export type Motion = Readonly<{ heave: number; surge: number; pitch: number; conditions: string | null; figures: ReadonlyArray<Readonly<{ label: string; value: string; unit: string; note?: string }>> }>;
type Output = Readonly<{ name: string; value: Readonly<{ value: number; unit: string }> }>;
/** The sea and mooring a saved run used. It keeps only its outputs, so they are read back through the model's own definitions
 * (amplitude per metre of wave, acceleration = ω² × amplitude, pull = stiffness × travel). */
export function motionInputs(outputs: readonly Output[]): Readonly<{ wave: number; period: number; stiffness: number }> | null {
  const read = (name: string) => outputs.find((item) => item.name === name)?.value.value ?? NaN;
  const wave = read("heave_amplitude") / read("heave_rao"), period = 2 * Math.PI * Math.sqrt(read("heave_amplitude") / read("heave_acceleration"));
  const stiffness = read("mooring_tension") / read("surge_amplitude");
  return [wave, period, stiffness].every(Number.isFinite) ? { wave, period, stiffness } : null;
}
/** What the wave evaluation says, or null when it has no amplitudes to draw. */
export function motionOf(outputs: readonly Output[]): Motion | null {
  const read = (name: string) => outputs.find((item) => item.name === name)?.value.value;
  const heave = read("heave_amplitude"), surge = read("surge_amplitude"), pitch = read("pitch_amplitude");
  if (![heave, surge, pitch].every((value) => typeof value === "number" && Number.isFinite(value))) return null;
  const figure = (name: string, label: string, unit: string, factor = 1, note?: string) => {
    const value = read(name);
    return typeof value === "number" ? [{ label, value: number(value * factor), unit, ...(note ? { note } : {}) }] : [];
  };
  const per = (name: string) => { const value = read(name); return typeof value === "number" ? `${number(value)} m per metro di ampiezza` : undefined; };
  const used = motionInputs(outputs);
  const conditions = used ? `Prova con onda di ampiezza ${number(used.wave)} m (alta ${number(used.wave * 2)} m) ogni ${number(used.period)} s e ${used.stiffness > 0 ? `ormeggio da ${number(used.stiffness / 1000)} kN/m` : "ormeggio senza rigidezza: per questo il tiro è zero"}.` : null;
  return { heave: heave!, surge: surge!, pitch: pitch!, conditions, figures: [
    ...figure("heave_amplitude", "Su e giù", "m", 1, per("heave_rao")), ...figure("surge_amplitude", "Avanti e indietro", "m", 1, per("surge_rao")),
    ...figure("pitch_amplitude", "Beccheggio", "°", 180 / Math.PI, typeof read("pitch_rao") === "number" ? `${number(read("pitch_rao")! * 180 / Math.PI)}° per metro di ampiezza` : undefined), ...figure("mooring_tension", "Tiro dell'ormeggio", "kN", 1 / 1000),
    ...figure("heave_acceleration", "Accelerazione verticale", "m/s²"), ...figure("heave_natural_period", "Periodo proprio", "s", 1, "verticale")] };
}

/** The tube's own checks, in the operator's words; an unknown check keeps its detail. */
const CHECK_WORDS: Readonly<Record<string, string>> = {
  run_state: "Calcolo", mesh_check: "Mesh", residual_convergence: "Convergenza", measurement: "Misura", mesh_independence: "Indipendenza dalla mesh", coverage: "Fisica coperta"
};
export const checkWord = (id: string) => CHECK_WORDS[id] ?? id.replace(/_/g, " ");

// --- Spec 509: Generic CFD 3D surface rendering (exact CAD Z-up <-> glTF Y-up, no pipe symmetry/scaling) ---

export type AvailableGenericField = Extract<GenericCfdField3d, { status: "available" }>;

export const GENERIC_FIELD_ORDER: readonly GenericFieldKey[] = [
  "U",
  "p",
  "p_rgh",
  "T",
  "wallShearStress",
  "yPlus",
];

export const GENERIC_FIELD_LABELS: Readonly<Record<GenericFieldKey, string>> = {
  U: "Velocità |U|",
  p: "Pressione p",
  p_rgh: "Pressione piezometrica p_rgh",
  T: "Temperatura T",
  wallShearStress: "Sforzo alla parete |τ_w|",
  yPlus: "y+",
};

export function genericAvailableFields(field: AvailableGenericField): GenericFieldKey[] {
  const present = new Set<string>(field.exported_fields ?? []);
  if (!present.size) {
    for (const surface of field.surfaces) {
      for (const key of Object.keys(surface.fields)) {
        if (!key.startsWith("|")) present.add(key);
      }
    }
  }
  return GENERIC_FIELD_ORDER.filter((key) => present.has(key));
}

function surfaceHasField(surface: GenericCfdField3dSurface, fieldName: string): boolean {
  return Boolean((surface.fields as Record<string, unknown>)[fieldName]);
}

function genericRawScalarAt(surface: GenericCfdField3dSurface, fieldName: string, index: number): number | null {
  const fields = surface.fields as Record<string, { values: unknown[] } | undefined>;
  if (fieldName === "U" || fieldName === "wallShearStress") {
    const magField = fields[`|${fieldName}|`];
    if (magField && typeof magField.values[index] === "number") {
      return magField.values[index] as number;
    }
    const vecField = fields[fieldName];
    const vec = vecField?.values[index];
    if (Array.isArray(vec) && vec.length === 3) {
      return Math.hypot(Number(vec[0]), Number(vec[1]), Number(vec[2]));
    }
    return null;
  }
  const scalarField = fields[fieldName];
  const val = scalarField?.values[index];
  return typeof val === "number" ? val : null;
}

export function genericFieldRange(
  field: AvailableGenericField,
  fieldName: string,
  rhoRefKgM3: number | null | undefined,
  visibleSurfaces?: ReadonlySet<string>,
): { min: number; max: number } | null {
  let min = Infinity;
  let max = -Infinity;
  for (const surface of field.surfaces) {
    if (visibleSurfaces && !visibleSurfaces.has(surface.name)) continue;
    if (!surfaceHasField(surface, fieldName)) continue;
    const fields = surface.fields as Record<
      string,
      { min?: number; max?: number; magnitude_min?: number; magnitude_max?: number } | undefined
    >;
    const fobj = fields[fieldName];
    if (!fobj) continue;
    const rawMin = typeof fobj.min === "number" ? fobj.min : fobj.magnitude_min;
    const rawMax = typeof fobj.max === "number" ? fobj.max : fobj.magnitude_max;
    if (typeof rawMin !== "number" || typeof rawMax !== "number") continue;
    const convMin = convertGenericFieldValue(fieldName, rawMin, rhoRefKgM3).value;
    const convMax = convertGenericFieldValue(fieldName, rawMax, rhoRefKgM3).value;
    min = Math.min(min, convMin, convMax);
    max = Math.max(max, convMin, convMax);
  }
  return Number.isFinite(min) && Number.isFinite(max) ? { min, max } : null;
}

export type GenericSurfacePatch = Readonly<{
  name: string;
  kind: "wall" | "boundary" | "section";
  positions: Float32Array;
  values: Float64Array;
  cadPositions: Float64Array;
}>;

export function genericProbeValue(patch: GenericSurfacePatch, indices: readonly number[], weights: readonly number[]): number {
  return indices.reduce((sum, index, i) => sum + patch.values[index]! * weights[i]!, 0);
}

export function genericProbeCoordinates(patch: GenericSurfacePatch, indices: readonly number[], weights: readonly number[]): [number, number, number] {
  return [0, 1, 2].map((axis) => indices.reduce(
    (sum, index, i) => sum + patch.cadPositions[index * 3 + axis]! * weights[i]!, 0,
  )) as [number, number, number];
}

// Project onto the plane with the largest normal component before triangulating.
function genericPolygonTriangles(points: readonly Vec3[], polygon: readonly number[]): number[] {
  if (polygon.length < 3) return [];
  if (polygon.length === 3) return [...polygon];
  const normal = [0, 0, 0];
  for (let i = 0; i < polygon.length; i++) {
    const a = points[polygon[i]!]!, b = points[polygon[(i + 1) % polygon.length]!]!;
    normal[0]! += (a[1] - b[1]) * (a[2] + b[2]);
    normal[1]! += (a[2] - b[2]) * (a[0] + b[0]);
    normal[2]! += (a[0] - b[0]) * (a[1] + b[1]);
  }
  const axis = longestAxis({ min: [0, 0, 0], max: normal.map(Math.abs) as unknown as Vec3 });
  const axes = [0, 1, 2].filter((i) => i !== axis);
  const contour = polygon.map((index) => new Vector2(points[index]![axes[0]!]!, points[index]![axes[1]!]!));
  return ShapeUtils.triangulateShape(contour, []).flatMap((triangle) => triangle.map((i) => polygon[i]!));
}

export function genericSurfaceMeshes(
  field: AvailableGenericField,
  fieldName: string,
  rhoRefKgM3: number | null | undefined,
  visibleSurfaces?: ReadonlySet<string>,
): GenericSurfacePatch[] {
  const out: GenericSurfacePatch[] = [];
  for (const surface of field.surfaces) {
    if (visibleSurfaces && !visibleSurfaces.has(surface.name)) continue;
    if (!surfaceHasField(surface, fieldName)) continue;
    const indices = surface.polygons.flatMap((polygon) => genericPolygonTriangles(surface.points, polygon));
    if (!indices.length) continue;
    const triCount = indices.length / 3;
    const positions = new Float32Array(triCount * 9);
    const values = new Float64Array(triCount * 3);
    const cadPositions = new Float64Array(triCount * 9);
    let pOff = 0;
    let vOff = 0;
    for (const index of indices) {
      const cadPt = surface.points[index]!;
      cadPositions.set(cadPt, pOff);
      const gltfPt = cadToGltf(cadPt);
      positions[pOff++] = gltfPt[0];
      positions[pOff++] = gltfPt[1];
      positions[pOff++] = gltfPt[2];
      const raw = genericRawScalarAt(surface, fieldName, index) ?? NaN;
      values[vOff++] = convertGenericFieldValue(fieldName, raw, rhoRefKgM3).value;
    }
    out.push({ name: surface.name, kind: surface.kind, positions, values, cadPositions });
  }
  return out;
}

export function buildGenericUvArray(values: ArrayLike<number>, min: number, max: number): Float32Array {
  const uvs = new Float32Array(values.length * 2);
  for (let i = 0; i < values.length; i++) {
    const value = values[i]!;
    uvs[i * 2] = Number.isFinite(value) && max > min ? Math.min(1, Math.max(0, (value - min) / (max - min))) : 0.5;
    uvs[i * 2 + 1] = 0.5;
  }
  return uvs;
}

export function buildColormapRampData(size = 256): Uint8Array {
  const data = new Uint8Array(size * 4);
  for (let i = 0; i < size; i++) {
    const color = flowColor(i / (size - 1), 0, 1);
    for (let channel = 0; channel < 3; channel++) data[i * 4 + channel] = Math.round(color[channel]! * 255);
    data[i * 4 + 3] = 255;
  }
  return data;
}

export function formatGenericProbeNumber(value: number): string {
  return Number(value.toPrecision(6)).toString();
}

export function genericFieldBoundsGltf(field: AvailableGenericField): Bounds {
  const min: [number, number, number] = [Infinity, Infinity, Infinity];
  const max: [number, number, number] = [-Infinity, -Infinity, -Infinity];
  for (const surface of field.surfaces) {
    for (const pt of surface.points) {
      const [gx, gy, gz] = cadToGltf(pt);
      min[0] = Math.min(min[0], gx); min[1] = Math.min(min[1], gy); min[2] = Math.min(min[2], gz);
      max[0] = Math.max(max[0], gx); max[1] = Math.max(max[1], gy); max[2] = Math.max(max[2], gz);
    }
  }
  return Number.isFinite(min[0]) ? { min, max } : { min: [0, 0, 0], max: [1, 1, 1] };
}

export { genericFieldRhoAttribution, genericFieldUnit };
