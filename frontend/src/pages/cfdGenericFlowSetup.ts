// Spec 491: Pure state and payload helpers for Design -> CFD -> Physics (generic flow & Boussinesq heat transfer).
import type {
  GenericCfdFieldSchema,
  GenericCfdObservables,
  GenericCfdPostprocessSetup,
  GenericCfdRun,
  GenericCfdSchema,
  GenericCfdSetup,
  MeshRun,
  Sourced,
} from "../api/designProject";
import { parseValue, valueText, type DraftValue } from "./cfdMeshSetup";

export type GenericFlowSection = {
  id: string;
  title: string;
};

export const GENERIC_FLOW_SECTIONS: readonly GenericFlowSection[] = [
  { id: "solver", title: "Solver" },
  { id: "turbulence", title: "Turbulence" },
  { id: "fluid", title: "Fluid & Boussinesq properties" },
  { id: "inlet", title: "Inlet boundary" },
  { id: "outlet", title: "Outlet boundary" },
  { id: "enclosure_wall", title: "Enclosure wall boundary" },
  { id: "solid_wall", title: "Solid wall boundary" },
  { id: "numerics", title: "Numerics" },
  { id: "limits", title: "Run limits & resources" },
  { id: "phases", title: "Gas & liquid phases" },
  { id: "interphase", title: "Interphase closures" },
  { id: "two_phase_bc", title: "Two-phase boundary & initial conditions" },
  { id: "transient_numerics", title: "Transient numerics & averaging" },
];

export const GENERIC_STALE_REASON_TEXT: Readonly<Record<string, string>> = {
  geometry_missing: "no geometry is attached now",
  geometry_unreadable: "the attached geometry cannot be read now",
  geometry_changed: "the attached geometry changed",
  mesh_setup_missing: "no mesh setup is saved now",
  mesh_setup_changed: "the mesh setup was saved again",
  mesh_run_missing: "the referenced mesh run is missing",
  mesh_run_not_meshed: "the referenced mesh run is not a finished meshed run",
  mesh_run_stale: "the referenced mesh run is stale against the current geometry or mesh setup",
  solid_wall_settings_without_body: "solid_wall settings do not apply: no internal body",
  setup_changed: "the generic CFD setup was saved again after this run",
  setup_missing: "no generic CFD setup is saved now",
  mesh_run_changed: "the generic CFD setup now references a different mesh run",
  postprocess_setup_changed: "the 3D post-process settings were saved again after this run",
};

export type GenericFlowDraft = {
  meshRunId: string;
  settings: Record<string, DraftValue>;
};

/** Spec 478 mesh runs eligible to launch a Spec 491 flow/heat simulation. */
export function eligibleMeshRuns(meshRuns: readonly MeshRun[]): MeshRun[] {
  return meshRuns.filter(
    (run) => run.kind === "mesh" && run.state === "finished" && run.mesh?.status === "meshed" && !run.stale,
  );
}

/** A saved setup keeps the value it recorded for a setting left at default, so that value is its default here. */
export function schemaForSetup(schema: GenericCfdSchema, saved: { settings: Sourced } | null): GenericCfdSchema {
  if (!saved) return schema;
  const settings = Object.fromEntries(Object.entries(schema.settings).map(([name, field]) => {
    const value = saved.settings.values[name];
    const moved = name !== "outlet_pressure_pa" && saved.settings.sources[name] === "default"
      && value !== undefined && valueText(value) !== valueText(field.default);
    return [name, moved ? { ...field, default: value, current_default: field.default } : field];
  }));
  return { ...schema, settings };
}

/** Build a draft from a saved setup (or schema defaults) while preserving explicit non-default sources. */
export function draftFrom(
  schema: GenericCfdSchema,
  saved: GenericCfdSetup | null,
  meshRuns: readonly MeshRun[],
): GenericFlowDraft {
  const eligible = eligibleMeshRuns(meshRuns);
  const meshRunId = saved?.mesh_run_id ?? eligible[0]?.run_id ?? "";
  return {
    meshRunId,
    settings: sourcedDraft(schema.settings, saved?.settings),
  };
}

/** Keep inactive IATE edits local to this editor until reload or discard. */
export function draftAfterSave(
  schema: GenericCfdSchema,
  saved: GenericCfdSetup,
  meshRuns: readonly MeshRun[],
  previous: GenericFlowDraft,
): GenericFlowDraft {
  const next = draftFrom(schema, saved, meshRuns);
  const { solver_mode, diameter_model } = effectiveValues(schema, next);
  for (const [name, field] of Object.entries(schema.settings)) {
    if (name.startsWith("iate_") && previous.settings[name] && !visibleForSolver(name, field, solver_mode, diameter_model)) {
      next.settings[name] = previous.settings[name];
    }
  }
  return next;
}

function sourcedDraft(fields: Record<string, GenericCfdFieldSchema>, part: Sourced | undefined): Record<string, DraftValue> {
  return Object.fromEntries(
    Object.keys(fields).map((name) => {
      const source = part?.sources?.[name] ?? "default";
      const explicit = part !== undefined && name in part.values && source !== "default";
      return [
        name,
        {
          text: explicit ? valueText(part.values[name]) : "",
          source: explicit ? source : "default",
        },
      ];
    }),
  );
}

/** Load an existing run's settings into the editor for one-click Edit & Rerun. */
export function draftFromRun(
  schema: GenericCfdSchema,
  run: GenericCfdRun,
  meshRuns: readonly MeshRun[],
): GenericFlowDraft {
  const eligible = eligibleMeshRuns(meshRuns);
  const runMeshEligible = eligible.some((item) => item.run_id === run.mesh_run_id);
  const meshRunId = runMeshEligible ? run.mesh_run_id : eligible[0]?.run_id ?? run.mesh_run_id;
  const settings = sourcedDraft(schema.settings, run.settings);
  // A run made under an older default is reproduced by setting its value; leaving "default" would change it.
  for (const [name, field] of Object.entries(schema.settings)) {
    const value = run.settings?.values[name];
    if (name !== "outlet_pressure_pa" && settings[name].source === "default" && value !== undefined
      && valueText(value) !== valueText(field.default)) {
      settings[name] = { text: valueText(value), source: "user" };
    }
  }
  return { meshRunId, settings };
}

/** Parse one field value without misinterpreting enum strings. */
export function parseSettingValue(text: string, kind: string): unknown {
  return kind === "enum" ? text.trim() : parseValue(text, kind);
}

/** Effective values (explicit draft edits merged onto schema defaults) for conditional hints. */
export function effectiveValues(schema: GenericCfdSchema, draft: GenericFlowDraft): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [name, field] of Object.entries(schema.settings)) {
    const entry = draft.settings[name];
    if (entry && entry.source !== "default" && entry.text.trim() !== "") {
      out[name] = parseSettingValue(entry.text, field.kind);
    } else {
      out[name] = field.default;
    }
  }
  if (out.solver_mode === "twoPhaseEulerFoam" && draft.settings.outlet_pressure_pa?.source === "default") {
    out.outlet_pressure_pa = schema.settings.outlet_pressure_pa?.solver_defaults?.twoPhaseEulerFoam ?? 101325;
  }
  return out;
}

/** Whether a field's `applies_when` condition is active under the current effective values. */
export function appliesWhenMet(field: GenericCfdFieldSchema, effective: Record<string, unknown>): boolean {
  if (!field.applies_when) return true;
  return Object.entries(field.applies_when).every(([key, expected]) =>
    Array.isArray(expected) ? expected.includes(effective[key]) : effective[key] === expected);
}

/** Keep the editor focused on settings actually consumed by the selected solver and diameter model. */
export function visibleForSolver(
  name: string,
  field: GenericCfdFieldSchema,
  solverMode: unknown,
  diameterModel?: unknown,
): boolean {
  if (name.startsWith("iate_")) {
    return solverMode === "twoPhaseEulerFoam" && diameterModel === "IATE";
  }
  const eulerSections = new Set(["phases", "interphase", "two_phase_bc", "transient_numerics"]);
  if (solverMode === "twoPhaseEulerFoam") {
    return eulerSections.has(field.section) || ["log_mb", "solver_mode", "gravity_m_s2", "outlet_pressure_pa",
      "wall_seconds", "memory_mb", "disk_mb", "processors"].includes(name);
  }
  return !eulerSections.has(field.section) && name !== "log_mb";
}

/** Update a single field in the draft, preserving "default" semantics when cleared or reverted. */
export function editSetting(
  schema: GenericCfdSchema,
  draft: GenericFlowDraft,
  name: string,
  rawText: string,
): GenericFlowDraft {
  const field = schema.settings[name];
  if (!field) return draft;
  if (field.kind === "enum") {
    const prevSource = draft.settings[name]?.source ?? "default";
    const defaultText = valueText(field.default);
    const keepDefault = prevSource === "default" && rawText === defaultText;
    return {
      ...draft,
      settings: {
        ...draft.settings,
        [name]: keepDefault ? { text: "", source: "default" } : { text: rawText, source: "user" },
      },
    };
  }
  const cleared = rawText.trim() === "";
  return {
    ...draft,
    settings: {
      ...draft.settings,
      [name]: cleared ? { text: "", source: "default" } : { text: rawText, source: "user" },
    },
  };
}

/** Reset one field back to its schema default. */
export function resetSetting(draft: GenericFlowDraft, name: string): GenericFlowDraft {
  return {
    ...draft,
    settings: {
      ...draft.settings,
      [name]: { text: "", source: "default" },
    },
  };
}

/** Build the PUT body (without revision guards); default-sourced fields are omitted so server validation passes cleanly. */
export function setupPayload(draft: GenericFlowDraft, schema: GenericCfdSchema): { mesh_run_id: string; settings: Sourced } {
  const values: Record<string, unknown> = {};
  const sources: Record<string, string> = {};
  const effective = effectiveValues(schema, draft);
  const solverMode = effective.solver_mode;
  const diameterModel = effective.diameter_model;
  for (const [name, entry] of Object.entries(draft.settings)) {
    if (entry.source === "default" || entry.text.trim() === "") continue;
    if (schema.settings[name] && !visibleForSolver(name, schema.settings[name], solverMode, diameterModel)) continue;
    const kind = schema.settings[name]?.kind ?? "real";
    values[name] = parseSettingValue(entry.text, kind);
    sources[name] = entry.source;
  }
  return {
    mesh_run_id: draft.meshRunId.trim(),
    settings: { values, sources },
  };
}

const canonical = (value: unknown): unknown =>
  Array.isArray(value)
    ? value.map(canonical)
    : value && typeof value === "object"
      ? Object.fromEntries(
          Object.entries(value)
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([key, item]) => [key, canonical(item)]),
        )
      : value;

/** Whether saving the current draft would differ from the saved baseline. */
export function draftDiffers(
  draft: GenericFlowDraft,
  savedDraft: GenericFlowDraft,
  schema: GenericCfdSchema,
): boolean {
  const body = (value: GenericFlowDraft) => JSON.stringify(canonical(setupPayload(value, schema)));
  return body(draft) !== body(savedDraft);
}

/** Structural client-side prerequisites preventing an impossible Save request. */
export function draftProblems(draft: GenericFlowDraft): string[] {
  const problems: string[] = [];
  if (!draft.meshRunId.trim()) {
    problems.push("Select a checked Spec 478 mesh run first.");
  }
  return problems;
}

/** Why simpleFoam needs walls adiabatic if a thermal mode was carried over from buoyant mode. */
export function isothermalWallConflict(schema: GenericCfdSchema, draft: GenericFlowDraft, hasBody = true): boolean {
  const eff = effectiveValues(schema, draft);
  if (eff.solver_mode !== "simpleFoam") return false;
  return eff.enclosure_wall_thermal_mode !== "adiabatic" || (hasBody && eff.solid_wall_thermal_mode !== "adiabatic");
}

/** Why Run simulation is disabled, or null when ready. */
export function runBlocked(saved: GenericCfdSetup | null, dirty: boolean, live: boolean): string | null {
  if (!saved) return "Save a generic CFD setup first.";
  if (saved.stale) return "The saved setup is stale; select a current checked mesh run and save.";
  if (dirty) return "Unsaved changes: Run simulation runs the saved setup, so save or discard edits first.";
  if (live) return "A generic CFD run is already active.";
  return null;
}

/** Group schema fields by section in canonical UI order. */
export function groupedSchemaSections(schema: GenericCfdSchema): { id: string; title: string; fields: [string, GenericCfdFieldSchema][] }[] {
  const bySection = new Map<string, [string, GenericCfdFieldSchema][]>();
  for (const [name, field] of Object.entries(schema.settings)) {
    const list = bySection.get(field.section) ?? [];
    list.push([name, field]);
    bySection.set(field.section, list);
  }
  const seen = new Set<string>();
  const ordered: { id: string; title: string; fields: [string, GenericCfdFieldSchema][] }[] = [];
  for (const sec of GENERIC_FLOW_SECTIONS) {
    const fields = bySection.get(sec.id);
    if (fields?.length) {
      ordered.push({ id: sec.id, title: sec.title, fields });
      seen.add(sec.id);
    }
  }
  for (const [id, fields] of bySection) {
    if (!seen.has(id) && fields.length) ordered.push({ id, title: id, fields });
  }
  return ordered;
}

export function sectionsForSolver(schema: GenericCfdSchema, solverMode: unknown, diameterModel?: unknown):
  { id: string; title: string; fields: [string, GenericCfdFieldSchema][] }[] {
  const grouped = groupedSchemaSections(schema);
  if (solverMode !== "twoPhaseEulerFoam") {
    return grouped.map((section) => ({ ...section, fields: section.fields.filter(([name, field]) =>
      visibleForSolver(name, field, solverMode, diameterModel)) })).filter((section) => section.fields.length > 0);
  }
  const fields = Object.entries(schema.settings).filter(([name, field]) =>
    visibleForSolver(name, field, solverMode, diameterModel));
  const remap = (name: string, field: GenericCfdFieldSchema) =>
    name === "gravity_m_s2" ? "phases" : name === "outlet_pressure_pa" ? "two_phase_bc" : field.section;
  const order = ["solver", "phases", "interphase", "two_phase_bc", "transient_numerics", "limits"];
  return order.map((id) => ({ id, title: GENERIC_FLOW_SECTIONS.find((section) => section.id === id)?.title ?? id,
    fields: fields.filter(([name, field]) => remap(name, field) === id) })).filter((section) => section.fields.length > 0);
}

export function formatStaleReasons(reasons: readonly string[] | undefined): string {
  if (!reasons?.length) return "stale";
  return reasons.map((reason) => GENERIC_STALE_REASON_TEXT[reason] ?? reason).join("; ");
}

export function formatObservableValue(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (Array.isArray(value)) return value.map((item) => formatObservableValue(item)).join(", ");
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "n/a";
    if (value === 0) return "0";
    const abs = Math.abs(value);
    return abs >= 1e-3 && abs < 1e5 ? String(Number(value.toPrecision(5))) : value.toExponential(3);
  }
  return String(value);
}

type TemperatureLimit = {
  min_k: number; max_k: number;
  phases?: Record<string, { clamp_events: number; max_limited_cells: number;
    unlimited_tmin_k?: number | null; unlimited_tmax_k?: number | null }>;
};

export type ObservableRow = { key: string; label: string; value: string; unit: string };

/** Spec 506: without an internal body the solid_* settings and observables do not apply; never shown as zero. */
export const NO_INTERNAL_BODY_REASON = "no internal body";
export const DOMAIN_UNKNOWN_REASON = "domain not known until the mesh setup is saved again";
export type MeshDomain = "body" | "no_body" | "unknown";

/** What the saved mesh setup says about the domain; a stale or missing setup says nothing (spec 506). */
export function meshDomain(setup: { stale: boolean; mapping: { solid_id: string | null } } | null): MeshDomain {
  if (!setup || setup.stale) return "unknown";
  return setup.mapping.solid_id === null ? "no_body" : "body";
}
export const NOT_APPLICABLE_NO_BODY = `not applicable: ${NO_INTERNAL_BODY_REASON}`;
export const SOLID_WALL_SECTION = "solid_wall";

export function isIateObservables(obs: GenericCfdObservables | undefined): boolean {
  if (!obs) return false;
  return (
    "sauter_mean_diameter_m" in obs ||
    "inlet_sauter_diameter_m" in obs ||
    "bubble_diameter_cell_count" in obs ||
    "bubble_diameter_basis" in obs
  );
}

/** Build ordered observable rows with honest units and pressure-drop distinction (static vs piezometric). */
export function observableRows(obs: GenericCfdObservables | undefined, solverMode: string, hasBody = true): ObservableRow[] {
  if (!obs) return [];
  if (solverMode === "twoPhaseEulerFoam") {
    const definitions: [string, string, string][] = [
      ["dispersion_gas_holdup", "Gas holdup in the aerated liquid (time-mean)", "fraction"],
      ["mean_gas_holdup", "Mean gas fraction, whole domain with headspace (averaging window)", "fraction"],
      ["max_gas_holdup", "Maximum gas holdup", "fraction"],
      ["superficial_gas_velocity_m_s", "Superficial gas velocity (inlet patch area)", "m/s"],
      ["mean_liquid_velocity_m_s", "Mean liquid speed", "m/s"],
      ["mean_upward_liquid_velocity_m_s", "Mean upward liquid velocity in the aerated liquid (time-mean)", "m/s"],
      ["max_liquid_velocity_m_s", "Maximum liquid speed", "m/s"],
      ["gas_mass_flow_in_kg_s", "Gas mass flow in", "kg/s"],
      ["gas_mass_flow_out_kg_s", "Gas mass flow out", "kg/s"],
      ["gas_mass_imbalance_rel", "Relative gas mass imbalance", "fraction"],
      ["liquid_volume_drift_rel", "Relative liquid volume drift", "fraction"],
      ["pressure_drop_pa", "Time-averaged inlet-to-outlet p_rgh drop", "Pa"],
      ["final_time_s", "Final simulated time", "s"],
      ["max_courant_number", "Maximum Courant number", "dimensionless"],
    ];
    const rows = definitions.map(([key, label, unit]) => ({ key, label, unit, value: formatObservableValue(obs[key]) }));
    if (isIateObservables(obs)) {
      rows.push(
        { key: "sauter_mean_diameter_m", label: "Sauter mean diameter d32 (bubbly region)", unit: "m",
          value: formatObservableValue(obs.sauter_mean_diameter_m) },
        { key: "bubble_diameter_min_m", label: "Minimum bubble diameter d.air (bubbly region)", unit: "m",
          value: formatObservableValue(obs.bubble_diameter_min_m) },
        { key: "bubble_diameter_max_m", label: "Maximum bubble diameter d.air (bubbly region)", unit: "m",
          value: formatObservableValue(obs.bubble_diameter_max_m) },
        { key: "inlet_sauter_diameter_m", label: "Inlet Sauter mean diameter (unmasked)", unit: "m",
          value: formatObservableValue(obs.inlet_sauter_diameter_m) },
        { key: "inlet_kappai_m_inv", label: "Inlet interfacial area density kappai.air (6/d)", unit: "1/m",
          value: formatObservableValue(obs.inlet_kappai_m_inv) },
        obs.comparison_slab_d32_m != null
          ? { key: "comparison_slab_d32_m", label: "Comparison slab Sauter mean diameter", unit: "m",
              value: formatObservableValue(obs.comparison_slab_d32_m) }
          : { key: "comparison_slab_d32_m", label: "Comparison slab Sauter mean diameter", unit: "",
              value: String(obs.comparison_slab_status ?? "not available") },
      );
      if (obs.comparison_slab_d32_m != null && obs.comparison_slab_cell_count != null) {
        rows.push({ key: "comparison_slab_cell_count", label: "Comparison slab bubbly cell count", unit: "cells",
          value: formatObservableValue(obs.comparison_slab_cell_count) });
      }
      rows.push(
        obs.free_surface_height_m != null
          ? { key: "free_surface_height_m", label: "Free-surface height", unit: "m",
              value: formatObservableValue(obs.free_surface_height_m) }
          : { key: "free_surface_height_m", label: "Free-surface height", unit: "",
              value: String(obs.free_surface_status ?? "not detected") },
        { key: "slice_thickness_d_m", label: "Slice thickness D (max cell extent along -g/|g|)", unit: "m",
          value: formatObservableValue(obs.slice_thickness_d_m) },
        { key: "bubble_diameter_cell_count", label: "Bubbly-region cell count", unit: "cells",
          value: formatObservableValue(obs.bubble_diameter_cell_count) },
      );
      if (obs.sparger_excluded_gas_share != null) {
        rows.push({ key: "sparger_excluded_gas_share", label: "Excluded high-gas share below free surface f", unit: "fraction",
          value: formatObservableValue(obs.sparger_excluded_gas_share) });
      }
      if (obs.sparger_excluded_d32_m != null) {
        const excludedD32Id = "sparger_excluded_d32_m";
        rows.push({
          label: "Excluded high-gas Sauter mean diameter d_x",
          key: excludedD32Id,
          unit: "m",
          value: formatObservableValue(obs.sparger_excluded_d32_m),
        });
      }
      if (obs.sparger_exclusion_rel_bias != null) {
        rows.push({ key: "sparger_exclusion_rel_bias", label: "Sparger exclusion relative bias f(d_k/d_x - 1)", unit: "fraction",
          value: formatObservableValue(obs.sparger_exclusion_rel_bias) });
      }
      if (obs.iate_sources_encoding) {
        rows.push({ key: "iate_sources_encoding", label: "IATE sources encoding", unit: "",
          value: String(obs.iate_sources_encoding) });
      }
    }
    const limit = (obs as { temperature_limit?: TemperatureLimit }).temperature_limit;
    if (limit) {
      rows.push({ key: "temperature_limit_bounds", label: "limitTemperature bounds", unit: "K",
        value: `${formatObservableValue(limit.min_k)} to ${formatObservableValue(limit.max_k)}` });
      for (const phase of ["air", "water"]) {
        const entry = limit.phases?.[phase];
        rows.push({ key: `temperature_limit_${phase}`, label: `limitTemperature ${phase}: clamp events (max limited cells; unlimited Tmin / Tmax)`,
          unit: "K",
          value: entry
            ? `${entry.clamp_events} (${entry.max_limited_cells}; ${formatObservableValue(entry.unlimited_tmin_k)} / ${formatObservableValue(entry.unlimited_tmax_k)})`
            : "no telemetry" });
      }
    }
    return rows;
  }
  const thermal = solverMode === "buoyantBoussinesqSimpleFoam" || "inlet_temp_k" in obs || "solid_heat_rate_w" in obs;
  const rows: ObservableRow[] = [
    {
      key: "pressure_drop_pa",
      label: obs.pressure_drop_label || "Pressure drop Δp",
      value: formatObservableValue(obs.pressure_drop_pa),
      unit: "Pa",
    },
    { key: "inlet_pressure_pa", label: "Inlet pressure", value: formatObservableValue(obs.inlet_pressure_pa), unit: "Pa" },
    { key: "outlet_pressure_pa", label: "Outlet pressure", value: formatObservableValue(obs.outlet_pressure_pa), unit: "Pa" },
    { key: "mass_flow_in_kg_s", label: "Mass flow in", value: formatObservableValue(obs.mass_flow_in_kg_s), unit: "kg/s" },
    { key: "mass_flow_out_kg_s", label: "Mass flow out", value: formatObservableValue(obs.mass_flow_out_kg_s), unit: "kg/s" },
    { key: "mass_imbalance_rel", label: "Relative mass imbalance", value: formatObservableValue(obs.mass_imbalance_rel), unit: "dimensionless" },
    {
      key: "solid_drag_force_n",
      label: obs.solid_drag_basis ? `Solid drag force (${obs.solid_drag_basis.replace(/_/g, " ")})` : "Solid drag force",
      value: formatObservableValue(obs.solid_drag_force_n),
      unit: "N",
    },
    { key: "solid_total_force_mag_n", label: "Solid total force magnitude", value: formatObservableValue(obs.solid_total_force_mag_n), unit: "N" },
    { key: "solid_force_vector_n", label: "Solid force vector", value: formatObservableValue(obs.solid_force_vector_n), unit: "N" },
    { key: "max_wall_shear_pa", label: "Max wall shear stress", value: formatObservableValue(obs.max_wall_shear_pa), unit: "Pa" },
    { key: "mean_y_plus", label: "Mean y+", value: formatObservableValue(obs.mean_y_plus), unit: "dimensionless" },
  ];
  if (thermal) {
    rows.push(
      { key: "inlet_temp_k", label: "Inlet temperature", value: formatObservableValue(obs.inlet_temp_k), unit: "K" },
      { key: "outlet_temp_k", label: "Outlet temperature", value: formatObservableValue(obs.outlet_temp_k), unit: "K" },
      { key: "wall_heat_rate_w", label: "Enclosure wall heat rate", value: formatObservableValue(obs.wall_heat_rate_w), unit: "W" },
      { key: "solid_heat_rate_w", label: "Solid wall heat rate", value: formatObservableValue(obs.solid_heat_rate_w), unit: "W" },
      { key: "energy_imbalance_rel", label: "Relative energy imbalance", value: formatObservableValue(obs.energy_imbalance_rel), unit: "dimensionless" },
    );
  }
  return hasBody ? rows : rows.map((row) => row.key.startsWith("solid_") ? { ...row, value: NOT_APPLICABLE_NO_BODY, unit: "" } : row);
}

/** Whether a saved setup shows assistant / chat attribution. */
export function hasChatAttribution(saved: GenericCfdSetup | null): boolean {
  if (!saved) return false;
  if (saved.source === "agent") return true;
  return Object.values(saved.settings.sources ?? {}).some((src) => src === "chat");
}

/** Spec 509: Pure state, validation, and payload helpers for 3D post-process settings. */
export type CuttingPlaneDraft = {
  name: string;
  point_m: [string, string, string];
  normal: [string, string, string];
};

export type PostprocessDraft = {
  surfacesEnabled: boolean;
  surfacesSource: string;
  cuttingPlanes: CuttingPlaneDraft[];
  planesSource: string;
};

const PLANE_NAME_RE = /^[A-Za-z][A-Za-z0-9_]{0,63}$/;

export function postprocessDraftFrom(saved: GenericCfdPostprocessSetup | null): PostprocessDraft {
  const vals = saved?.settings?.values;
  const srcs = saved?.settings?.sources ?? {};
  const planes = Array.isArray(vals?.cutting_planes) ? vals.cutting_planes : [];
  return {
    surfacesEnabled: vals?.surfaces_enabled ?? true,
    surfacesSource: srcs.surfaces_enabled ?? "default",
    cuttingPlanes: planes.map((p) => ({
      name: String(p.name ?? ""),
      point_m: [String(p.point_m?.[0] ?? 0), String(p.point_m?.[1] ?? 0), String(p.point_m?.[2] ?? 0)],
      normal: [String(p.normal?.[0] ?? 0), String(p.normal?.[1] ?? 0), String(p.normal?.[2] ?? 1)],
    })),
    planesSource: srcs.cutting_planes ?? "default",
  };
}

function parsePlaneTriplet(raw: readonly [string, string, string]): [number, number, number] | null {
  const nums = raw.map((s) => (s.trim() === "" ? NaN : Number(s)));
  if (nums.length !== 3 || !nums.every((n) => Number.isFinite(n))) return null;
  return [nums[0]!, nums[1]!, nums[2]!];
}

export function postprocessDraftProblems(draft: PostprocessDraft, maxPlanes = 6): string[] {
  const problems: string[] = [];
  if (draft.cuttingPlanes.length > maxPlanes) {
    problems.push(`At most ${maxPlanes} cutting planes are supported.`);
  }
  const seen = new Set<string>();
  draft.cuttingPlanes.forEach((plane, idx) => {
    const label = `Cutting plane #${idx + 1}`;
    const name = plane.name.trim();
    if (!PLANE_NAME_RE.test(name)) {
      problems.push(`${label}: name must match [A-Za-z][A-Za-z0-9_]* (1-64 chars).`);
    } else if (seen.has(name)) {
      problems.push(`${label}: duplicate plane name "${name}".`);
    } else {
      seen.add(name);
    }
    if (!parsePlaneTriplet(plane.point_m)) {
      problems.push(`${label}: point_m must have 3 finite numbers in metres.`);
    }
    const normal = parsePlaneTriplet(plane.normal);
    if (!normal) {
      problems.push(`${label}: normal must have 3 finite numbers.`);
    } else if (Math.hypot(normal[0], normal[1], normal[2]) <= 0) {
      problems.push(`${label}: normal vector must be non-zero.`);
    }
  });
  return problems;
}

export function postprocessPayload(draft: PostprocessDraft): { settings: Sourced } {
  const values: Record<string, unknown> = {};
  const sources: Record<string, string> = {};
  if (draft.surfacesSource !== "default" || !draft.surfacesEnabled) {
    values.surfaces_enabled = draft.surfacesEnabled;
    sources.surfaces_enabled = draft.surfacesSource === "default" ? "user" : draft.surfacesSource;
  }
  if (draft.planesSource !== "default" || draft.cuttingPlanes.length > 0) {
    values.cutting_planes = draft.cuttingPlanes.map((p) => ({
      name: p.name.trim(),
      point_m: parsePlaneTriplet(p.point_m) ?? [0, 0, 0],
      normal: parsePlaneTriplet(p.normal) ?? [0, 0, 1],
    }));
    sources.cutting_planes = draft.planesSource === "default" ? "user" : draft.planesSource;
  }
  return { settings: { values, sources } };
}

export function postprocessDraftDiffers(draft: PostprocessDraft, savedDraft: PostprocessDraft): boolean {
  const norm = (d: PostprocessDraft) =>
    JSON.stringify({
      surfacesEnabled: d.surfacesEnabled,
      planes: d.cuttingPlanes.map((p) => ({
        name: p.name.trim(),
        point_m: p.point_m.map((v) => v.trim()),
        normal: p.normal.map((v) => v.trim()),
      })),
    });
  return norm(draft) !== norm(savedDraft);
}

export function hasPostprocessChatAttribution(saved: GenericCfdPostprocessSetup | null): boolean {
  if (!saved) return false;
  if (saved.source === "agent") return true;
  return Object.values(saved.settings?.sources ?? {}).some((src) => src === "chat");
}
