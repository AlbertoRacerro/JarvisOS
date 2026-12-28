import type {
  CfdField3d,
  CfdField3dOperator,
  CfdField3dSurface,
  GenericCfdField3d,
} from "../api/designProject";

const finite = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const vec3 = (value: unknown): value is [number, number, number] => Array.isArray(value) && value.length === 3 && value.every(finite);
const sign3 = (value: unknown): value is [number, number, number] => vec3(value) && value.every((part) => part === 1 || part === -1);
const obj = (value: unknown): value is Record<string, unknown> => !!value && typeof value === "object" && !Array.isArray(value);

export function radialStretch(surfaces: readonly CfdField3dSurface[], minRatio = 0.25): number {
  let minX = Infinity, maxX = -Infinity, radial = 0;
  for (const surface of surfaces) for (const [x, y, z] of surface.points) {
    minX = Math.min(minX, x); maxX = Math.max(maxX, x);
    radial = Math.max(radial, Math.abs(y), Math.abs(z));
  }
  const axial = maxX - minX;
  return radial <= 0 || axial <= 0 ? 1 : Math.max(1, minRatio * axial / radial);
}

/** The API type is compile-time only; reject malformed exports before allocating WebGL geometry. */
export function validField3d(raw: unknown): raw is Extract<CfdField3d, { status: "available" }> {
  if (!obj(raw) || raw.status !== "available" || !Array.isArray(raw.surfaces) || !raw.surfaces.length || !obj(raw.symmetry) || !obj(raw.reflection_operators)) return false;
  if (raw.symmetry.domain !== "quarter" || raw.symmetry.axis !== "x" || !Array.isArray(raw.symmetry.mirror_planes) || !raw.symmetry.mirror_planes.every((plane) => typeof plane === "string")) return false;
  for (const surface of raw.surfaces) {
    if (!obj(surface) || surface.provenance !== "computed" || !["wall", "symmetry_plane", "section"].includes(String(surface.kind)) || typeof surface.name !== "string") return false;
    if (!Array.isArray(surface.points) || !surface.points.length || !surface.points.every(vec3) || !Array.isArray(surface.polygons) || !obj(surface.fields) || !obj(surface.fields.p) || !obj(surface.fields.U)) return false;
    if (!Array.isArray(surface.fields.p.values) || surface.fields.p.values.length !== surface.points.length || !surface.fields.p.values.every(finite)) return false;
    if (!Array.isArray(surface.fields.U.values) || surface.fields.U.values.length !== surface.points.length || !surface.fields.U.values.every(vec3)) return false;
    if (!finite(surface.fields.p.min) || !finite(surface.fields.p.max) || !finite(surface.fields.U.magnitude_min) || !finite(surface.fields.U.magnitude_max) || surface.fields.p.min > surface.fields.p.max || surface.fields.U.magnitude_min > surface.fields.U.magnitude_max) return false;
    const pointCount = surface.points.length;
    if (!surface.polygons.every((polygon: unknown) => Array.isArray(polygon) && polygon.length >= 3 && polygon.every((index) => Number.isInteger(index) && index >= 0 && index < pointCount))) return false;
  }
  for (const plane of raw.symmetry.mirror_planes) {
    const operator = raw.reflection_operators[plane];
    if (!obj(operator) || !sign3(operator.position) || !sign3(operator.vector_field) || operator.scalar !== "unchanged") return false;
  }
  return true;
}

export function transforms(payload: Extract<CfdField3d, { status: "available" }>, full: boolean) {
  const identity: { planes: string[]; position: [number, number, number]; U: [number, number, number] } = { planes: [], position: [1, 1, 1], U: [1, 1, 1] };
  if (!full) return [identity];
  // Compose only operators explicitly supplied for the run. Never infer a missing plane.
  return payload.symmetry.mirror_planes.reduce<typeof identity[]>((copies, plane) => {
    const op: CfdField3dOperator = payload.reflection_operators[plane]!;
    return [...copies, ...copies.map((copy) => ({ planes: [...copy.planes, plane],
      position: copy.position.map((sign, axis) => sign * op.position[axis]!) as [number, number, number],
      U: copy.U.map((sign, axis) => sign * op.vector_field[axis]!) as [number, number, number] }))];
  }, [identity]);
}

export function reflectedSample(surface: CfdField3dSurface, index: number, transform: ReturnType<typeof transforms>[number]) {
  const point = surface.points[index]!;
  const U = surface.fields.U.values[index]!;
  return { position: point.map((n, axis) => n * transform.position[axis]!) as [number, number, number],
    U: U.map((n, axis) => n * transform.U[axis]!) as [number, number, number],
    source: point, p: surface.fields.p.values[index]!, planes: transform.planes };
}

const cleanZero = (n: number): number => (n === 0 ? 0 : n);

/** Deterministic CAD Z-up (metres) -> glTF Y-up (metres) frame transform matching build123d.export_gltf (-90 deg around X). */
export function cadToGltf(point: readonly [number, number, number]): [number, number, number] {
  return [cleanZero(point[0]), cleanZero(point[2]), cleanZero(-point[1])];
}

/** Exact inverse glTF Y-up (metres) -> CAD/OpenFOAM Z-up (metres) coordinate transform. */
export function gltfToCad(point: readonly [number, number, number]): [number, number, number] {
  return [cleanZero(point[0]), cleanZero(-point[2]), cleanZero(point[1])];
}

export type GenericFieldKey = "p" | "p_rgh" | "U" | "T" | "wallShearStress" | "yPlus";

const GENERIC_SCALAR_FIELDS = new Set(["p", "p_rgh", "|U|", "T", "|wallShearStress|", "yPlus"]);
const GENERIC_VECTOR_FIELDS = new Set(["U", "wallShearStress"]);

function validGenericScalar(fieldObj: unknown, pointCount: number): boolean {
  if (!obj(fieldObj) || !Array.isArray(fieldObj.values) || fieldObj.values.length !== pointCount) return false;
  if (!fieldObj.values.every(finite) || !finite(fieldObj.min) || !finite(fieldObj.max) || fieldObj.min > fieldObj.max) return false;
  return typeof fieldObj.units === "string";
}

function validGenericVector(fieldObj: unknown, pointCount: number): boolean {
  if (!obj(fieldObj) || !Array.isArray(fieldObj.values) || fieldObj.values.length !== pointCount) return false;
  if (!fieldObj.values.every(vec3) || !finite(fieldObj.magnitude_min) || !finite(fieldObj.magnitude_max) || fieldObj.magnitude_min > fieldObj.magnitude_max) return false;
  return typeof fieldObj.units === "string";
}

/**
 * Spec 509 generic 3D field payload validator: accepts ``coordinate_frame === "cad_z_up_m"``
 * with no quarter-symmetry or reflection_operators requirement.
 */
export function validGenericField3d(raw: unknown): raw is Extract<GenericCfdField3d, { status: "available" }> {
  if (!obj(raw) || raw.status !== "available" || raw.coordinate_frame !== "cad_z_up_m") return false;
  if (!Array.isArray(raw.surfaces) || !raw.surfaces.length) return false;
  if (raw.exported_fields !== undefined && (!Array.isArray(raw.exported_fields) || !raw.exported_fields.every((f) => typeof f === "string"))) {
    return false;
  }
  for (const surface of raw.surfaces) {
    if (!obj(surface) || surface.provenance !== "computed") return false;
    if (!["wall", "boundary", "section"].includes(String(surface.kind)) || typeof surface.name !== "string" || !surface.name) return false;
    if (!Array.isArray(surface.points) || !surface.points.length || !surface.points.every(vec3)) return false;
    if (!Array.isArray(surface.polygons) || !surface.polygons.length || !obj(surface.fields)) return false;
    const pointCount = surface.points.length;
    if (!surface.polygons.every((poly: unknown) => Array.isArray(poly) && poly.length >= 3 && poly.every((idx) => Number.isInteger(idx) && idx >= 0 && idx < pointCount))) {
      return false;
    }
    const entries = Object.entries(surface.fields);
    if (!entries.length) return false;
    for (const [fname, fobj] of entries) {
      if (GENERIC_SCALAR_FIELDS.has(fname)) {
        if (!validGenericScalar(fobj, pointCount)) return false;
      } else if (GENERIC_VECTOR_FIELDS.has(fname)) {
        if (!validGenericVector(fobj, pointCount)) return false;
      } else {
        return false;
      }
    }
  }
  return true;
}

export type GenericFieldConversion = {
  value: number;
  unit: string;
  rhoAttribution: string | null;
};

/**
 * Single shared rho_ref conversion helper: converts kinematic m2/s2 fields
 * (``p``, ``p_rgh``, ``wallShearStress``) to ``Pa`` with explicit ``rho_ref`` attribution;
 * ``U`` / ``|U|`` stay ``m/s``, ``T`` stays ``K``, ``yPlus`` stays ``dimensionless``.
 */
export function convertGenericFieldValue(
  fieldName: string,
  rawValue: number,
  rhoRefKgM3: number | null | undefined,
): GenericFieldConversion {
  const hasRho = typeof rhoRefKgM3 === "number" && Number.isFinite(rhoRefKgM3) && rhoRefKgM3 > 0;
  if (fieldName === "p" || fieldName === "p_rgh" || fieldName === "wallShearStress" || fieldName === "|wallShearStress|") {
    if (hasRho) {
      return {
        value: rawValue * rhoRefKgM3,
        unit: "Pa",
        rhoAttribution: `convertito con ρ_ref = ${rhoRefKgM3} kg/m³`,
      };
    }
    return { value: rawValue, unit: "m²/s²", rhoAttribution: null };
  }
  if (fieldName === "U" || fieldName === "|U|") {
    return { value: rawValue, unit: "m/s", rhoAttribution: null };
  }
  if (fieldName === "T") {
    return { value: rawValue, unit: "K", rhoAttribution: null };
  }
  if (fieldName === "yPlus") {
    return { value: rawValue, unit: "dimensionless", rhoAttribution: null };
  }
  return { value: rawValue, unit: "", rhoAttribution: null };
}

export function genericFieldUnit(fieldName: string, rhoRefKgM3: number | null | undefined): string {
  return convertGenericFieldValue(fieldName, 0, rhoRefKgM3).unit;
}

export function genericFieldRhoAttribution(fieldName: string, rhoRefKgM3: number | null | undefined): string | null {
  return convertGenericFieldValue(fieldName, 0, rhoRefKgM3).rhoAttribution;
}
