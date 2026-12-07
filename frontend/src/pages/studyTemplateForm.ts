// Spec 455: the study template editor renders its controls from the backend JSON schema of the typed contract
// (`PipeStudyContract.model_json_schema()`), so bounds, units and choices have one owner. The only hand-written
// rules are the cross-field ones the schema cannot express: regime to turbulence model and wall treatment, and
// the mean velocity derived from a flow rate. The backend stays the validator for every other physics check.
// The fluid domain always comes from the server-derived fluid-domain route; the user never types it.
import type { FluidDomain, JsonSchema, PipeStudyContract } from "../api/designProject";

export type StudyRegime = "laminar" | "turbulent_rans";
export type TurbulenceModel = "kOmegaSST" | "kEpsilon";
export type WallTreatment = "resolved" | "low_re_resolved" | "wall_function";

export type FieldKind = "number" | "integer" | "enum" | "text" | "fixed";
export type LeafField = {
  path: string; label: string; kind: FieldKind; unit: string | null; nullable: boolean; fallback: string;
  min?: number; max?: number; minExclusive?: boolean; maxExclusive?: boolean; options?: string[]; pattern?: string;
};

export const COARSE_MESH_MAX = -1;

/** Mesh levels at or below -1 are coarse screening meshes, not production evidence. */
export const isCoarseMesh = (level: number): boolean => level <= COARSE_MESH_MAX;

const NOT_EDITED = new Set(["domain"]);

const refName = (ref: string) => ref.slice(ref.lastIndexOf("/") + 1);

/** Resolve a property schema to its non-null branch, noting whether null is allowed. */
function resolve(prop: JsonSchema, defs: Record<string, JsonSchema>): { schema: JsonSchema; nullable: boolean } {
  let nullable = false;
  let schema = prop;
  const branches = prop.anyOf?.filter((branch) => {
    if (branch.type === "null") { nullable = true; return false; }
    return true;
  });
  if (branches && branches.length === 1) schema = { ...prop, ...branches[0], anyOf: undefined };
  const ref = schema.$ref ?? schema.allOf?.find((item) => item.$ref)?.$ref;
  if (ref) schema = { ...defs[refName(ref)], default: prop.default, title: prop.title ?? defs[refName(ref)]?.title };
  return { schema, nullable };
}

/** "fluid.density_kg_m3" -> "Fluid density": the unit suffix is shown from the schema's unit instead. */
const readable = (path: string) => path.replace(/_(kg_m3|pa_s|m3_s|m_s|pa|s)$/, "").replace(/[._]/g, " ").replace(/^./, (c) => c.toUpperCase());

/** Every editable leaf of the contract, in schema order. `domain` is derived from geometry and never editable. */
export function leafFields(schema: JsonSchema): LeafField[] {
  const defs = schema.$defs ?? {};
  const out: LeafField[] = [];
  const walk = (node: JsonSchema, prefix: string, defaults: Record<string, unknown>) => {
    for (const [name, prop] of Object.entries(node.properties ?? {})) {
      if (!prefix && NOT_EDITED.has(name)) continue;
      const path = prefix ? `${prefix}.${name}` : name;
      const { schema: leaf, nullable } = resolve(prop, defs);
      const given = name in defaults ? defaults[name] : leaf.default;
      if (leaf.properties) { walk(leaf, path, (given && typeof given === "object" ? given : {}) as Record<string, unknown>); continue; }
      const unit = prop.unit ?? leaf.unit ?? null;
      const base = { path, label: readable(path), unit, nullable, fallback: given == null ? "" : String(given) };
      if (leaf.const !== undefined) out.push({ ...base, kind: "fixed", fallback: String(leaf.const) });
      else if (leaf.enum) out.push({ ...base, kind: "enum", options: leaf.enum });
      else if (leaf.type === "number" || leaf.type === "integer") out.push({
        ...base, kind: leaf.type, min: leaf.minimum ?? leaf.exclusiveMinimum, max: leaf.maximum ?? leaf.exclusiveMaximum,
        minExclusive: leaf.exclusiveMinimum !== undefined, maxExclusive: leaf.exclusiveMaximum !== undefined });
      else out.push({ ...base, kind: "text", pattern: leaf.pattern });
    }
  };
  walk(schema, "", {});
  return out;
}

/** The one-of inlet specification: the nullable numeric inlet fields without a default (velocity or flow rate). */
export const inletChoices = (fields: LeafField[]): LeafField[] =>
  fields.filter((field) => field.path.startsWith("inlet.") && field.nullable && field.fallback === "" &&
    (field.kind === "number" || field.kind === "integer"));

export type StudyTemplateFormState = { values: Record<string, string>; inletChoice: string };

export const initialStudyTemplateForm = (fields: LeafField[]): StudyTemplateFormState => {
  const choices = inletChoices(fields);
  const values = Object.fromEntries(fields.map((field) => [field.path, field.fallback]));
  return normalizeStudyTemplateForm({ values: { ...values, regime: values.regime || "turbulent_rans",
    turbulence_model: values.turbulence_model || "kOmegaSST", wall_treatment: values.wall_treatment || "low_re_resolved" },
  inletChoice: choices[0]?.path ?? "" });
};

/** Wall treatments the contract accepts for a regime and model (kEpsilon is valid only with wall functions). */
export function wallTreatmentsFor(regime: string, model: string): WallTreatment[] {
  if (regime === "laminar") return ["resolved"];
  return model === "kEpsilon" ? ["wall_function"] : ["low_re_resolved", "wall_function"];
}

/** Keep the dependent selections valid after a regime or model change. */
export function normalizeStudyTemplateForm(form: StudyTemplateFormState): StudyTemplateFormState {
  const { regime, turbulence_model: model, wall_treatment: wall } = form.values;
  const allowed = wallTreatmentsFor(regime ?? "", model ?? "");
  return !wall || allowed.includes(wall as WallTreatment) ? form : { ...form, values: { ...form.values, wall_treatment: allowed[0]! } };
}

const parse = (text: string): number | null => {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const value = Number(trimmed);
  return Number.isFinite(value) ? value : null;
};

/** Bounds text of a numeric field, as the schema states it, with its unit. */
export function boundsText(field: LeafField): string {
  const parts: string[] = [];
  if (field.min !== undefined) parts.push(`${field.minExclusive ? ">" : "≥"} ${field.min}`);
  if (field.max !== undefined) parts.push(`${field.maxExclusive ? "<" : "≤"} ${field.max}`);
  return `${field.unit && field.unit !== "-" ? `${field.unit}; ` : ""}${parts.join(", ")}`.replace(/; $/, "");
}

/** Schema-bound check of one field's text; the server owns every cross-field physics rule. */
export function fieldProblem(field: LeafField, text: string): string | null {
  if (field.kind === "fixed") return null;
  const trimmed = text.trim();
  if (!trimmed) return field.nullable && field.kind !== "enum" ? null : "Required.";
  if (field.kind === "enum") return field.options?.includes(trimmed) ? null : `Choose one of ${field.options?.join(", ")}.`;
  if (field.kind === "text") return field.pattern && !new RegExp(field.pattern).test(trimmed) ? `Must match ${field.pattern}.` : null;
  const value = parse(trimmed);
  if (value === null) return "Enter a number.";
  if (field.kind === "integer" && !Number.isInteger(value)) return "Enter a whole number.";
  if (field.min !== undefined && (field.minExclusive ? value <= field.min : value < field.min))
    return `Must be ${field.minExclusive ? "above" : "at least"} ${field.min}.`;
  if (field.max !== undefined && (field.maxExclusive ? value >= field.max : value > field.max))
    return `Must be ${field.maxExclusive ? "below" : "at most"} ${field.max}.`;
  return null;
}

export type StudyTemplateBuild = {
  contract: PipeStudyContract | null; fieldErrors: Record<string, string>; problems: string[]; reynolds: number | null;
};

const setPath = (target: Record<string, unknown>, path: string, value: unknown) => {
  const keys = path.split(".");
  let node = target;
  for (const key of keys.slice(0, -1)) node = (node[key] ??= {}) as Record<string, unknown>;
  node[keys[keys.length - 1]!] = value;
};

/** Mean velocity from the chosen inlet field; a flow rate is divided by the tube bore area. */
function meanVelocity(form: StudyTemplateFormState, domain: FluidDomain | null): number | null {
  const value = parse(form.values[form.inletChoice] ?? "");
  if (value === null || value <= 0) return null;
  if (!form.inletChoice.endsWith("flow_rate_m3_s")) return value;
  return domain ? value / (Math.PI * domain.inner_diameter_m ** 2 / 4) : null;
}

/** Build the typed contract from the form and the derived domain; only schema bounds are checked here. */
export function buildStudyContract(form: StudyTemplateFormState, fields: LeafField[], domain: FluidDomain | null): StudyTemplateBuild {
  const fieldErrors: Record<string, string> = {};
  const problems: string[] = [];
  if (!domain) problems.push("The tube fluid domain is unknown; attach a single smooth tube geometry first.");
  const choices = inletChoices(fields).map((field) => field.path);
  const laminar = form.values.regime === "laminar";
  const body: Record<string, unknown> = {};
  for (const field of fields) {
    if (choices.includes(field.path) && field.path !== form.inletChoice) continue;
    let text = form.values[field.path] ?? "";
    if (laminar && field.path === "turbulence_model") text = "";
    const problem = laminar && field.path === "turbulence_model" ? null
      : field.path === form.inletChoice && !text.trim() ? "Required." : fieldProblem(field, text);
    if (problem) { fieldErrors[field.path] = problem; continue; }
    if (field.kind === "fixed") setPath(body, field.path, field.fallback);
    else if (!text.trim()) setPath(body, field.path, null);
    else setPath(body, field.path, field.kind === "number" || field.kind === "integer" ? Number(text) : text.trim());
  }
  if (form.values.regime === "turbulent_rans" && !wallTreatmentsFor("turbulent_rans", form.values.turbulence_model ?? "")
    .includes(form.values.wall_treatment as WallTreatment)) fieldErrors.wall_treatment = "kEpsilon is valid only with wall functions.";
  let reynolds: number | null = null;
  const velocity = meanVelocity(form, domain);
  const density = parse(form.values["fluid.density_kg_m3"] ?? "");
  const viscosity = parse(form.values["fluid.dynamic_viscosity_pa_s"] ?? "");
  if (domain && velocity !== null && density && viscosity) reynolds = velocity * domain.inner_diameter_m * density / viscosity;
  if (Object.keys(fieldErrors).length || problems.length || !domain) return { contract: null, fieldErrors, problems, reynolds };
  return { contract: { ...body, domain } as unknown as PipeStudyContract, fieldErrors, problems, reynolds };
}

/** Short display form of a template digest ("sha256:" prefix dropped). */
export const shortDigest = (digest: string): string => digest.replace(/^sha256:/, "").slice(0, 12);

const flatten = (value: unknown, prefix: string, out: Record<string, unknown>) => {
  if (value && typeof value === "object" && !Array.isArray(value)) {
    for (const [key, item] of Object.entries(value)) flatten(item, prefix ? `${prefix}.${key}` : key, out);
  } else out[prefix] = value;
};

/** Load a saved contract into the form. Null only when it holds a setting this schema has no control for. */
export function formFromStudyContract(contract: PipeStudyContract, fields: LeafField[]): StudyTemplateFormState | null {
  const saved: Record<string, unknown> = {};
  flatten({ ...contract, domain: undefined }, "", saved);
  delete saved.domain;
  const known = new Set(fields.map((field) => field.path));
  if (Object.keys(saved).some((path) => !known.has(path))) return null;
  const base = initialStudyTemplateForm(fields);
  const values = { ...base.values };
  for (const field of fields) {
    if (field.path in saved) values[field.path] = saved[field.path] == null ? "" : String(saved[field.path]);
    else if (field.nullable && field.fallback === "") values[field.path] = "";
  }
  const choices = inletChoices(fields);
  const chosen = choices.find((field) => values[field.path]?.trim()) ?? choices[0];
  for (const field of choices) if (field !== chosen) values[field.path] = "";
  return normalizeStudyTemplateForm({ values, inletChoice: chosen?.path ?? "" });
}

/** Ids older browser walks use for the original fields; every other field gets `study-<path>`. */
const LEGACY_IDS: Record<string, string> = {
  regime: "study-regime", turbulence_model: "study-model", wall_treatment: "study-wall", mesh_level: "study-mesh",
  "fluid.density_kg_m3": "study-density", "fluid.dynamic_viscosity_pa_s": "study-viscosity", "inlet.mean_velocity_m_s": "study-velocity"
};
export const fieldId = (path: string): string => LEGACY_IDS[path] ?? `study-${path.replace(/[._]/g, "-")}`;

/** Parse the server's "contract.<path>: message" field errors out of a refused save. */
export function serverFieldErrors(text: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const part of text.split("; ")) {
    const match = /^contract\.([\w.]+): (.*)$/.exec(part);
    if (match) out[match[1]!] = match[2]!;
  }
  return out;
}

/** Only bounded server-provided template provenance is displayed. */
export const sourceLabel = (source?: string): string => source === "user" ? "User" : source === "agent" ? "Agent action" : "Unknown";
