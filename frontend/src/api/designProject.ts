import { request, StudioApiError } from "./studio";
import { API_BASE_URL } from "./client";
import type { DesignGovernanceRead } from "./designGovernance";
import type { RequirementCheck } from "./designRequirements";

export type DesignVersion = {
  profile_role: "prototype" | "target" | null;
  id: string; project_id: string; data_workspace_id: string;
  parent_version_id: string | null; label: string; active: boolean;
  starts_empty: boolean; source_mode: "fork" | "empty" | null; created_at: string;
};
export type DesignVersionSet = { project_id: string; active_version_id: string; versions: DesignVersion[] };
export type DesignComponent = {
  id: string; project_id: string; version_id: string; parent_id: string | null;
  name: string; revision: number; created_at: string; updated_at: string;
  source_draft_id: string | null; source_unit_id: string | null;
  geometry_candidate_id: string | null; geometry_source_draft_revision: string | null;
  /** Workspace owning the attached candidate; differs from the version's data workspace after a fork. */
  geometry_workspace_id: string | null;
  models: DesignComponentModel[];
};
export type DesignComponentModel = {
  model_version_id: string; node: string; category: string; source_sha256: string; contract_sha256: string; attached_at: string;
};
export type ComponentFmeaMode = {
  failure_mode_id: string; component_type: string; mode: string; mechanism: string; effect: string;
  detection: string; mitigation_check: string; severity: "high" | "medium" | "low";
};
export type ComponentFmeaRead = {
  component_id: string; component_name: string; detected_types: string[]; fmea_checklist: ComponentFmeaMode[];
  governing_regulations: {
    requirement_id: string; statement: string; rationale: string | null; notes: string | null;
    status: string; match_reasons: string[];
  }[];
};
export type RegulationImpactRead = {
  rule_summary: string; requirement_id: string | null; matched_component_types: string[]; matched_materials: string[];
  affected_components: {
    component_id: string; component_name: string; detected_types: string[]; match_reasons: string[];
  }[];
  affected_decisions: { decision_id: string; title: string; status: string; match_reasons: string[] }[];
};
/** Studio categories that attach to a component node; process units and procedures attach to Plant. */
export const COMPONENT_NODE_OF_CATEGORY: Record<string, string> = { calculation: "Physics", geometry: "Geometry" };

const base = (projectId: string) => `/workspaces/${encodeURIComponent(projectId)}/design-versions`;
const components = (projectId: string, versionId: string) => `${base(projectId)}/${encodeURIComponent(versionId)}/components`;

export const listDesignVersions = (projectId: string) => request<DesignVersionSet>(base(projectId));
export const createDesignVersion = (projectId: string, label: string, expected: string, mode: "fork" | "empty" = "fork", profileRole: "prototype" | "target" | null = null) =>
  request<DesignVersionSet>(base(projectId), "POST", { label, expected_active_version_id: expected, mode, profile_role: profileRole });
export const updateDesignVersion = (projectId: string, versionId: string, expected: string, profileRole: "prototype" | "target" | null) =>
  request<DesignVersionSet>(`${base(projectId)}/${encodeURIComponent(versionId)}`, "PATCH", { expected_active_version_id: expected, profile_role: profileRole });
export const diffDesignVersions = (projectId: string, baseVersionId: string, targetVersionId: string) => {
  const query = new URLSearchParams({ base_version_id: baseVersionId, target_version_id: targetVersionId });
  return request<{ economics: import("./economics").EconomicsDiffSummary }>(`${base(projectId)}/diff?${query}`);
};
export const activateDesignVersion = (projectId: string, versionId: string, expected: string) =>
  request<DesignVersionSet>(`${base(projectId)}/activate`, "POST", { version_id: versionId, expected_active_version_id: expected });
export const listDesignComponents = (projectId: string, versionId: string) =>
  request<DesignComponent[]>(components(projectId, versionId));
export const readComponentFmea = (projectId: string, versionId: string, componentId: string,
  params: { component_type?: string; material?: string } = {}) => {
  const query = new URLSearchParams();
  if (params.component_type) query.set("component_type", params.component_type);
  if (params.material) query.set("material", params.material);
  const encoded = query.toString();
  const suffix = encoded ? `?${encoded}` : "";
  return request<ComponentFmeaRead>(
    `${components(projectId, versionId)}/${encodeURIComponent(componentId)}/fmea${suffix}`
  );
};
export const runRegulationImpact = (
  projectId: string,
  versionId: string,
  payload: { requirement_id?: string; rule_text?: string; component_types?: string[]; materials?: string[] },
) => request<RegulationImpactRead>(`${base(projectId)}/${encodeURIComponent(versionId)}/regulation-impact`, "POST", payload);
export const createDesignComponent = (projectId: string, versionId: string, name: string, parentId: string | null) =>
  request<DesignComponent>(components(projectId, versionId), "POST", {
    name, parent_id: parentId, expected_active_version_id: versionId
  });
export const openDesignUnit = (projectId: string, versionId: string, draftId: string, revision: string, unitId: string) =>
  request<DesignComponent>(`${components(projectId, versionId)}/from-unit`, "POST", {
    draft_id: draftId, unit_id: unitId, expected_draft_revision: revision,
    expected_active_version_id: versionId
  });
export const editDesignComponent = (projectId: string, versionId: string, component: DesignComponent,
  name: string, parentId: string | null) =>
  request<DesignComponent>(`${components(projectId, versionId)}/${encodeURIComponent(component.id)}`, "PUT", {
    name, parent_id: parentId, expected_revision: component.revision, expected_active_version_id: versionId
  });
export const attachDesignGeometry = (projectId: string, versionId: string, component: DesignComponent,
  candidateId: string, draftRevision: string | null) =>
  request<DesignComponent>(`${components(projectId, versionId)}/${encodeURIComponent(component.id)}/geometry`, "PUT", {
    candidate_id: candidateId, expected_revision: component.revision, expected_active_version_id: versionId,
    expected_draft_revision: draftRevision
  });
/** A `feature_sequence_v1` feature; numeric params are literals or `{ $param }` references into `parameters`. */
export type FeatureKind = "tube_run" | "bend" | "manifold" | "serpentine" | "filled_body";
/** A string is only a filled body's `label` or `shape`. */
export type FeatureParamValue = number | string | { $param: string };
export type FeatureStep = {
  feature_id: string; enabled: boolean; kind: FeatureKind; params: Record<string, FeatureParamValue>;
  frame?: { origin: [number, number, number]; direction: [number, number, number] } | null;
  connect_to?: { from_port: string; to_feature_id: string; to_port: string } | null;
  /** Filled bodies only; unset shows no badge. */
  created_by?: "user" | "assistant" | null;
};
export type FeatureSequence = {
  schema_version: "feature_sequence_v1"; parameters: { name: string; value: number; unit: "mm" | "deg" }[]; features: FeatureStep[];
  /** A chat draft's mark, kept across rebuilds. */
  draft_note?: string | null;
};
export type ComponentFeatureHistory = {
  component_id: string; persisted: boolean; revision: number | null; sequence: FeatureSequence | null;
  sequence_digest: string | null; compiled_spec_id: string | null; candidate_id: string | null;
  attached_candidate_id: string | null; stale_against_attached_candidate: boolean;
  updated_at: string | null; updated_by: string | null;
};
export const getComponentFeatureHistory = (projectId: string, versionId: string, componentId: string) =>
  request<ComponentFeatureHistory>(`${components(projectId, versionId)}/${encodeURIComponent(componentId)}/geometry/feature-history`);
export const putComponentFeatureHistory = (projectId: string, versionId: string, component: DesignComponent,
  sequence: FeatureSequence, draftRevision: string | null) =>
  request<ComponentFeatureHistory>(`${components(projectId, versionId)}/${encodeURIComponent(component.id)}/geometry/feature-history`, "PUT", {
    sequence, expected_revision: component.revision, expected_active_version_id: versionId,
    expected_draft_revision: draftRevision
  });
export type ProcessGeometryMapping = {
  supported: boolean; unit_type: string; template: string | null; inner_d_mm: number | null; length_mm: number | null;
  segment_count: number | null; segment_length_mm: number | null; bend_radius_mm: number | null;
  basis: string; draft_revision: string;
};
export const getProcessGeometryMapping = (projectId: string, versionId: string, componentId: string) =>
  request<ProcessGeometryMapping>(`${components(projectId, versionId)}/${encodeURIComponent(componentId)}/geometry/process-mapping`);
export const deepenDesignGeometry = (projectId: string, versionId: string, component: DesignComponent,
  wallMm: number, draftRevision: string) =>
  request<DesignComponent>(`${components(projectId, versionId)}/${encodeURIComponent(component.id)}/geometry/from-process`, "POST", {
    wall_t_mm: wallMm, expected_revision: component.revision, expected_active_version_id: versionId,
    expected_draft_revision: draftRevision
  });
export const attachDesignModel = (projectId: string, versionId: string, component: DesignComponent, modelVersionId: string) =>
  request<DesignComponent>(`${components(projectId, versionId)}/${encodeURIComponent(component.id)}/models`, "PUT", {
    model_version_id: modelVersionId, expected_revision: component.revision, expected_active_version_id: versionId
  });

export type ReducedSegmentStatus = {
  regime: string; reynolds_min: number; reynolds_max: number; diameter_m: number; density_kg_m3: number;
  dynamic_viscosity_pa_s: number; turbulence_model: string | null; wall_treatment: string;
  combined_uncertainty: number; reference: string;
};
export type ReducedModelStatusValue = "current" | "obsolete" | "unknown" | "invalid";
export type ReducedModelStatus = {
  model_version_id: string; reduced_model_id: string | null; reduced_model_version_id: string | null;
  node: string; attached_at: string; fidelity: string; status: ReducedModelStatusValue | string;
  segments: ReducedSegmentStatus[]; geometry_digest: string | null; current_geometry_digest: string | null;
  obsolete_reasons: string[]; process_unit_pinned: boolean;
};
export type ReducedModelOutOfRange = "refuse" | "warn";
export const getComponentReducedModels = (projectId: string, versionId: string, componentId: string) =>
  request<ReducedModelStatus[]>(`${components(projectId, versionId)}/${encodeURIComponent(componentId)}/reduced-models`);
export const pinReducedModelToProcess = (projectId: string, versionId: string, component: DesignComponent,
  modelVersionId: string, draftRevision: string, outOfRange: ReducedModelOutOfRange) =>
  request<ReducedModelStatus>(`${components(projectId, versionId)}/${encodeURIComponent(component.id)}/reduced-models/${encodeURIComponent(modelVersionId)}/process-pin`, "POST", {
    expected_active_version_id: versionId, expected_revision: component.revision,
    expected_draft_revision: draftRevision, out_of_range: outOfRange
  });

export type FluidDomain = {
  domain_version: "cfd_pipe_fluid_domain_v1"; geometry_digest: string; source_part_id: string;
  inner_diameter_m: number; length_m: number; patches: string[];
};
export type PipeStudyContract = {
  contract_version: "cfd_pipe_study_v1"; domain: FluidDomain;
  fluid: { name: string; density_kg_m3: number; dynamic_viscosity_pa_s: number };
  inlet: { mean_velocity_m_s?: number | null; flow_rate_m3_s?: number | null; turbulence_intensity: number; mixing_length_over_d: number };
  outlet_pressure_pa: number; regime: "laminar" | "turbulent_rans";
  turbulence_model: "kOmegaSST" | "kEpsilon" | null;
  wall_treatment: "resolved" | "low_re_resolved" | "wall_function"; mesh_level: number;
  solver: { max_iterations: number; residual_target: number; wall_time_limit_s: number };
};
export type StudyTemplate = { regime: string; template_digest: string; updated_at: string; source: string; contract: Record<string, unknown> };
export type CfdToolchainStatus = {
  binary_verified: boolean;
  tools: { tool_id: string; binary_verified: boolean; version_pin: string | null; reason: string | null }[];
};
const componentPath = (projectId: string, versionId: string, componentId: string) =>
  `${components(projectId, versionId)}/${encodeURIComponent(componentId)}`;
export const getComponentCfdToolchain = (projectId: string, versionId: string, componentId: string) =>
  request<CfdToolchainStatus>(`${componentPath(projectId, versionId, componentId)}/cfd-toolchain`);
export const getComponentFluidDomainStatus = (projectId: string, versionId: string, componentId: string) =>
  request<{ domain: FluidDomain | null; reason: string | null }>(`${componentPath(projectId, versionId, componentId)}/fluid-domain-status`);
export type JsonSchema = {
  type?: string; title?: string; unit?: string; default?: unknown; const?: unknown; enum?: string[]; pattern?: string;
  minimum?: number; maximum?: number; exclusiveMinimum?: number; exclusiveMaximum?: number;
  properties?: Record<string, JsonSchema>; anyOf?: JsonSchema[]; allOf?: JsonSchema[]; $ref?: string;
  $defs?: Record<string, JsonSchema>;
};
/** JSON schema of the study contract (bounds, units, choices); the template editor renders its controls from it. */
export const getComponentStudyContractSchema = (projectId: string, versionId: string, componentId: string) =>
  request<JsonSchema>(`${componentPath(projectId, versionId, componentId)}/cfd-study-contract-schema`);
export const listComponentStudyTemplates = (projectId: string, versionId: string, componentId: string) =>
  request<StudyTemplate[]>(`${componentPath(projectId, versionId, componentId)}/cfd-study-templates`);
export const setComponentStudyTemplate = (projectId: string, versionId: string, component: DesignComponent, contract: PipeStudyContract) =>
  request<StudyTemplate>(`${componentPath(projectId, versionId, component.id)}/cfd-study-templates/${encodeURIComponent(contract.regime)}`, "PUT", {
    contract, expected_revision: component.revision, expected_active_version_id: versionId
  });

export type CfdRunState = "queued" | "running" | "stopping" | "stopped" | "finished" | "failed" | "interrupted" | string;
export type CfdRun = {
  run_id: string; component_id: string; regime: string; state: CfdRunState; live: boolean; retry_of: string | null; processors?: number;
  queued_at: string; started_at?: string; finished_at?: string; message?: string; qualifies_publication: boolean; authority: string;
  case_status?: string; mesh_status?: string; mesh_reason?: string | null; solver_status?: string | null;
  solver_reason?: string | null; residual_converged?: boolean; user_stopped_kept?: boolean; stop_mode?: string; iterations?: number; events_truncated?: boolean;
  /** Server-measured result of a finished run; absent on runs that predate measurement. */
  measurement?: CfdRunMeasurement;
  /** Server-derived reliability label of the run; absent on responses that predate it. */
  quality?: CfdRunQuality;
  /** Spec 455: the exact contract this run was started with, and its digests; only the single-run read serves the contract. */
  source?: string; contract?: PipeStudyContract | null; contract_available?: boolean; contract_digest?: string; template_digest?: string;
};
export type CfdRunQuality = {
  label: "usable" | "usable_with_warnings" | "unchecked" | "not_usable"; reasons: string[];
  checks: { id: string; status: "pass" | "fail" | "not_evaluated"; detail: string }[];
  /** Spec 470: what the run's saved contract covers physically; separate from numerical convergence. */
  coverage?: CfdRunCoverage;
};
export type CfdCoverageEntry = {
  id: string; category: string; label: string; state: "known" | "unknown";
  status: "covered" | "skipped" | "missing" | "out_of_range" | "none"; detail: string; source: string; affected_outputs: string[];
};
export type CfdRunCoverage = {
  state: "known" | "unknown"; reason: string | null; basis: string;
  scope: { domain: { kind: string; inner_diameter_m: number; length_m: number }; physics: { regime: string } } | null;
  entries: CfdCoverageEntry[];
  unmodelled?: { id: string; title?: string; label?: string; detail?: string }[];
};
export type CfdRunMeasurement =
  | { status: "measured"; reason?: null; regime?: string; pressure_gradient_pa_m: number | null; wall_shear_pa?: number | null;
    wall_shear_method?: string; reynolds?: number; mesh_level?: number;
    cells?: number | null; case_manifest_digest?: string | null; tool_versions?: Record<string, string>;
    /** The run against the pipe correlations; signed errors are fractions. */
    comparison?: { colebrook_smooth_pa_m?: number; blasius_pa_m?: number; signed_error_vs_colebrook?: number; hagen_poiseuille_pa_m?: number; pressure_gradient_relative_error?: number } }
  | { status: "unmeasured"; reason: string | null };
export type CfdRunEvent =
  | { seq: number; kind: "log"; emitted_at: string; stream: string; line: string }
  | { seq: number; kind: "progress"; emitted_at: string; time_s: number;
      courant_max?: number; alpha_min?: number; alpha_max?: number }
  | { seq: number; kind: "residual"; emitted_at: string; iteration: number; initial: Record<string, number | null>;
    final: Record<string, number | null>; max_normalized_residual: number | null };
export type CfdRunEvents = { run_id: string; state: CfdRunState; live: boolean; events: CfdRunEvent[]; cursor: number };
export type CfdFieldSlice =
  | { status: "available"; run_id?: string; time: string; plane: { patch?: string; normal?: number[]; axis?: string; description?: string };
    association: "point" | "cell"; points: number[][]; polygons: number[][]; point_count: number; cell_count: number; source_files: string[];
    fields: { p: { values: number[]; min: number; max: number; units: string };
      U: { values: number[][]; magnitude_min: number; magnitude_max: number; units: string } } }
  | { status: "unavailable"; run_id?: string; reason: string }
  | { status: "too_large"; run_id?: string; reason: string; time?: string; cells?: number; points?: number };
export const getComponentCfdRunFields = (projectId: string, versionId: string, componentId: string, runId: string) =>
  request<CfdFieldSlice>(`${componentPath(projectId, versionId, componentId)}/cfd-runs/${encodeURIComponent(runId)}/fields`);
export type CfdField3dOperator = { position: [number, number, number]; vector_field: [number, number, number]; scalar: "unchanged" };
export type CfdField3dSurface = {
  name: string; kind: "wall" | "symmetry_plane" | "section"; provenance: "computed";
  points: [number, number, number][]; polygons: number[][];
  fields: { p: { values: number[]; min: number; max: number; units: string };
    U: { values: [number, number, number][]; magnitude_min: number; magnitude_max: number; units: string } };
};
export type CfdField3d =
  | { status: "available"; run_id: string; time: string; surfaces: CfdField3dSurface[];
    symmetry: { domain: "quarter"; axis: "x"; mirror_planes: string[]; basis: string };
    reflection_operators: Record<string, CfdField3dOperator> }
  | { status: "unavailable" | "too_large"; run_id?: string; reason: string };
export const getComponentCfdRunFields3d = (projectId: string, versionId: string, componentId: string, runId: string) =>
  request<CfdField3d>(`${componentPath(projectId, versionId, componentId)}/cfd-runs/${encodeURIComponent(runId)}/fields-3d`);
export const startComponentCfdRun = (projectId: string, versionId: string, componentId: string, regime: string, retryOf?: string, processors = 1) =>
  request<CfdRun>(`${componentPath(projectId, versionId, componentId)}/cfd-runs`, "POST",
    { regime, ...(retryOf ? { retry_of: retryOf } : {}), ...(processors > 1 ? { processors } : {}) });
export const listComponentCfdRuns = (projectId: string, versionId: string, componentId: string) =>
  request<CfdRun[]>(`${componentPath(projectId, versionId, componentId)}/cfd-runs`);
export const getComponentCfdRun = (projectId: string, versionId: string, componentId: string, runId: string) =>
  request<CfdRun>(`${componentPath(projectId, versionId, componentId)}/cfd-runs/${encodeURIComponent(runId)}`);
export const getComponentCfdRunEvents = (projectId: string, versionId: string, componentId: string, runId: string, cursor: number) =>
  request<CfdRunEvents>(`${componentPath(projectId, versionId, componentId)}/cfd-runs/${encodeURIComponent(runId)}/events?cursor=${cursor}`);
export const stopComponentCfdRun = (
  projectId: string,
  versionId: string,
  componentId: string,
  runId: string,
  options?: { keep_last_state?: boolean },
) =>
  request<CfdRun>(
    `${componentPath(projectId, versionId, componentId)}/cfd-runs/${encodeURIComponent(runId)}/stop`,
    "POST",
    options?.keep_last_state !== undefined ? { keep_last_state: options.keep_last_state } : undefined,
  );

/** Spec 478: the Mesh node's setup and mesh runs; refusals keep the field or faces they name. */
export type MeshRole = "inlet" | "outlet" | "enclosure_wall" | "solid_wall";
export type MeshFace = { id: string; type: string; area: number; center: number[] };
export type MeshFaces = { candidate_digest: string; solids: { part_id: string; units: string; units_provenance?: string; faces: MeshFace[] }[] };
export type MeshSettingField = { dictionary: string; default: unknown; unit: string; kind: string; domain: string };
export type MeshLimitField = { default: number | null; minimum: number | null; maximum: number | null; unit: string; integer: boolean };
export type MeshSchema = {
  settings: Record<string, MeshSettingField>; limits: Record<string, MeshLimitField>;
  bands: Record<string, { default: number; unit: string; domain: string }>;
  locationInMesh: { unit: string; domain: string }; sources: string[];
  host_ceilings: Record<string, number | string>;
};
export type Sourced = { values: Record<string, unknown>; sources: Record<string, string> };
export type MeshSetup = {
  // solid_id and solid_wall are both null when the setup has no internal body (spec 506).
  mapping: { candidate_digest: string; enclosure_id: string; solid_id: string | null }
    & Record<Exclude<MeshRole, "solid_wall">, { name: string; faces: string[] }>
    & { solid_wall: { name: string; faces: string[] } | null };
  settings: Sourced & { disabled_checks?: string[] }; limits: Sourced & { warnings?: string[] }; bands: Sourced;
  location: { point: number[] | null; source: string };
  candidate_digest: string; setup_digest: string; updated_at: string; source: string; stale: boolean; stale_reason: string | null;
  effective?: { settings: Record<string, unknown>; limits: Record<string, unknown>; host_ceilings?: Record<string, unknown>; bands: Record<string, number> };
  region?: { fluid_volume_m3: number; clearance_m: number; tolerance_m: number; kernel_version: string };
};

/** A refusal keeps the server's detail as sent: `{code, message, field | identities}` or FastAPI's list of `{loc, msg}`. */
export class MeshRefusal extends Error {
  constructor(readonly detail: unknown, readonly status: number) {
    super(typeof detail === "string" ? detail : `Request failed with ${status}`); this.name = "MeshRefusal";
  }
}
async function meshRequest<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, { method, headers: body === undefined ? undefined : { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  if (!response.ok) throw new MeshRefusal(((await response.json().catch(() => null)) as { detail?: unknown } | null)?.detail, response.status);
  return response.json() as Promise<T>;
}
/** A stored CFD or mesh setup: a save can finish after its panel is gone, so the page listens here (spec 505). */
export const DESIGN_CFD_CHANGED_EVENT = "jarvis:design-cfd-changed";
export const announceDesignCfdChanged = () => window.dispatchEvent(new Event(DESIGN_CFD_CHANGED_EVENT));
const announced = <T>(write: Promise<T>): Promise<T> => write.then((result) => {
  announceDesignCfdChanged();
  return result;
});
export const getComponentMeshFaces = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<MeshFaces>(`${componentPath(projectId, versionId, componentId)}/cfd-mesh/faces`);
export const getComponentMeshSchema = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<MeshSchema>(`${componentPath(projectId, versionId, componentId)}/cfd-mesh/schema`);
export const getComponentMeshSetup = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<MeshSetup | null>(`${componentPath(projectId, versionId, componentId)}/cfd-mesh/setup`);
export const setComponentMeshSetup = (projectId: string, versionId: string, component: DesignComponent, payload: object) =>
  announced(meshRequest<MeshSetup>(`${componentPath(projectId, versionId, component.id)}/cfd-mesh/setup`, "PUT", {
    ...payload, expected_revision: component.revision, expected_active_version_id: versionId
  }));
export type MeshRun = {
  run_id: string; kind: "mesh"; state: CfdRunState; live: boolean; queued_at: string; started_at?: string; finished_at?: string;
  message?: string; refused_at?: string; source: string; setup_digest: string; candidate_digest: string;
  stale: boolean; stale_reasons: string[]; events?: number; events_truncated?: boolean;
  stop_mode?: string; stop_requested_at?: string; holder_pids?: number[];
  start_requests?: { request_id: string; request_digest?: string; at?: string; source_run_id?: string | null; flow?: Sourced; postprocess?: Sourced | null }[];
  mesh?: { status: string; reasons: string[]; cells?: number | null; patch_faces?: Record<string, number>; tools_run?: string[];
    settings?: Sourced & { disabled_checks?: string[] }; limits?: Sourced & { ceilings?: Record<string, unknown>; warnings?: string[] };
    limit?: Record<string, unknown> | null; tool_versions?: Record<string, string>; files?: Record<string, string>;
    failed_checks?: string[]; flagged_checks?: string[]; tool_runs?: Record<string, unknown>[];
    coverage?: Record<string, unknown>; location?: Record<string, unknown> | null };
};
/** One mesh run with the exact setup it was started from (`setup.json` as pinned; null when unreadable). */
export type MeshRunDetail = MeshRun & {
  setup: { mapping: MeshSetup["mapping"]; settings: MeshSetup["settings"]; limits: MeshSetup["limits"]; bands: Sourced;
    location: MeshSetup["location"] } | null;
};
export const listComponentMeshRuns = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<MeshRun[]>(`${componentPath(projectId, versionId, componentId)}/cfd-mesh-runs`);
export const getComponentMeshRun = (projectId: string, versionId: string, componentId: string, runId: string) =>
  meshRequest<MeshRunDetail>(`${componentPath(projectId, versionId, componentId)}/cfd-mesh-runs/${encodeURIComponent(runId)}`);
export const startComponentMeshRun = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<MeshRun>(`${componentPath(projectId, versionId, componentId)}/cfd-mesh-runs`, "POST");

/** Spec 491: Generic turbulent flow and Boussinesq heat transfer on checked Spec 478 meshes. */
export type GenericCfdFieldSchema = {
  current_default?: unknown;
  section: string;
  dictionary: string;
  default: unknown;
  unit: string;
  kind: "enum" | "int" | "real" | "real3" | string;
  domain: string;
  choices?: string[];
  minimum?: number | null;
  maximum?: number | null;
  applies_when?: Record<string, unknown>;
  solver_defaults?: Record<string, unknown>;
};
export type GenericCfdSchema = {
  version: string;
  settings: Record<string, GenericCfdFieldSchema>;
  patch_roles: MeshRole[];
  deferred_settings: Record<string, string>;
  sources: string[];
  host_ceilings: Record<string, number | string> | null;
};
export type GenericCfdClosureAdvice = { model: string; status: string; range: string; reason: string };
export type GenericCfdBubbleRegime = {
  available: boolean;
  summary: string;
  velocity_method?: string;
  regime_limits?: string;
  fit?: { text: string };
  closures?: Record<string, GenericCfdClosureAdvice>;
};
export type GenericCfdSetup = {
  bubble_regime?: GenericCfdBubbleRegime;
  component_id: string;
  mesh_run_id: string;
  settings: Sourced;
  setup_digest: string;
  candidate_digest: string;
  mesh_setup_digest: string;
  updated_at: string;
  source: string;
  stale: boolean;
  stale_reasons: string[];
  revision?: number;
  effective?: {
    values: Record<string, unknown>;
    sources: Record<string, string>;
    host_ceilings?: Record<string, unknown> | null;
  };
  undo_token?: string;
  active_undo_token?: string;
};
export type GenericCfdUndoResult = {
  undone: boolean;
  undo_token: string;
  revision: number;
  setup: GenericCfdSetup | null;
};
export type GenericCfdObservables = {
  mean_gas_holdup?: number | null;
  dispersion_gas_holdup?: number | null;
  mean_upward_liquid_velocity_m_s?: number | null;
  max_gas_holdup?: number | null;
  superficial_gas_velocity_m_s?: number | null;
  mean_liquid_velocity_m_s?: number | null;
  max_liquid_velocity_m_s?: number | null;
  gas_mass_flow_in_kg_s?: number | null;
  gas_mass_flow_out_kg_s?: number | null;
  gas_mass_imbalance_rel?: number | null;
  liquid_volume_drift_rel?: number | null;
  final_time_s?: number | null;
  max_courant_number?: number | null;
  superficial_gas_velocity_basis?: string;
  gas_mass_flow_basis?: string;
  pressure_drop_kind?: string;
  pressure_drop_label?: string;
  pressure_drop_pa?: number | null;
  inlet_pressure_pa?: number | null;
  outlet_pressure_pa?: number | null;
  mass_flow_in_kg_s?: number | null;
  mass_flow_out_kg_s?: number | null;
  mass_imbalance_rel?: number | null;
  solid_drag_force_n?: number | null;
  solid_total_force_mag_n?: number | null;
  solid_drag_basis?: string | null;
  solid_force_vector_n?: number[] | null;
  solid_pressure_force_vector_n?: number[] | null;
  solid_viscous_force_vector_n?: number[] | null;
  max_wall_shear_pa?: number | null;
  mean_y_plus?: number | null;
  inlet_temp_k?: number | null;
  outlet_temp_k?: number | null;
  wall_heat_rate_w?: number | null;
  solid_heat_rate_w?: number | null;
  energy_imbalance_rel?: number | null;
  [key: string]: unknown;
};
export type GenericCfdCoverage = {
  state: "known" | "unknown";
  reason: string | null;
  basis: string;
  scope?: {
    domain?: {
      kind?: string;
      mesh_run_id?: string;
      enclosure_id?: string;
      solid_id?: string | null;
      internal_body?: boolean;
      statement?: string;
      cells?: number | null;
      patches?: Record<string, string>;
    };
    physics?: {
      phase?: string;
      time?: string;
      compressibility?: string;
      solver_mode?: string;
      simulationType?: string;
      RASModel?: string | null;
      heat_transfer?: boolean;
      boussinesq?: boolean;
    };
  } | null;
  entries: CfdCoverageEntry[];
  unmodelled?: { id: string; title?: string; label?: string; detail?: string }[];
};
export type GenericCfdRun = {
  run_id: string;
  component_id: string;
  kind: "generic_flow";
  state: CfdRunState;
  status?: "finished" | "refused" | string;
  live: boolean;
  solver_mode: string;
  settings: Sourced;
  setup_digest: string;
  mesh_run_id: string;
  candidate_digest: string;
  mesh_setup_digest: string;
  source: string;
  queued_at: string;
  started_at?: string;
  finished_at?: string;
  message?: string;
  reasons?: string[];
  limit?: Record<string, unknown> | null;
  patches?: Record<string, string>;
  tool_versions?: Record<string, string>;
  tool_runs?: Record<string, unknown>[];
  files?: Record<string, string>;
  iterations?: {
    iteration: number;
    initial: Record<string, number | null>;
    final: Record<string, number | null>;
    max_normalized_residual?: number | null;
  }[];
  residual_converged?: boolean;
  user_stopped_kept?: boolean;
  stop_mode?: string;
  final_time?: string | null;
  postprocess_settings?: Sourced;
  postprocess_setup_digest?: string | null;
  postprocess_export_valid?: boolean;
  velocity?: { time: string; sha256: string; polymesh_sha256?: Record<string, string> } | null;
  observables?: GenericCfdObservables;
  observable_errors?: string[];
  coverage?: GenericCfdCoverage;
  events?: number;
  events_truncated?: boolean;
  request_id?: string | null;
  request_digest?: string | null;
  started_from_run_id?: string | null;
  stop_requested_at?: string;
  holder_pids?: number[];
  stale: boolean;
  stale_reasons: string[];
  qualifies_publication: boolean;
  authority: string;
};
export const getComponentGenericCfdSchema = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<GenericCfdSchema>(`${componentPath(projectId, versionId, componentId)}/generic-cfd-schema`);
export const getComponentGenericCfdSetup = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<GenericCfdSetup | null>(`${componentPath(projectId, versionId, componentId)}/generic-cfd-setup`);
export const setComponentGenericCfdSetup = (
  projectId: string,
  versionId: string,
  component: DesignComponent,
  payload: { mesh_run_id: string; settings: Sourced },
) =>
  announced(meshRequest<GenericCfdSetup>(`${componentPath(projectId, versionId, component.id)}/generic-cfd-setup`, "PUT", {
    ...payload,
    expected_revision: component.revision,
    expected_active_version_id: versionId,
  }));
export const undoComponentGenericCfdSetup = (
  projectId: string,
  versionId: string,
  componentId: string,
  undoToken: string,
) =>
  announced(meshRequest<GenericCfdUndoResult>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-setup/undo/${encodeURIComponent(undoToken)}`,
    "POST",
  ));
export const startComponentGenericCfdRun = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<GenericCfdRun>(`${componentPath(projectId, versionId, componentId)}/generic-cfd-runs`, "POST");
export const listComponentGenericCfdRuns = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<GenericCfdRun[]>(`${componentPath(projectId, versionId, componentId)}/generic-cfd-runs`);
export const getComponentGenericCfdRun = (projectId: string, versionId: string, componentId: string, runId: string) =>
  meshRequest<GenericCfdRun>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-runs/${encodeURIComponent(runId)}`,
  );
export const getComponentGenericCfdRunEvents = (
  projectId: string,
  versionId: string,
  componentId: string,
  runId: string,
  cursor: number,
) =>
  meshRequest<CfdRunEvents>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-runs/${encodeURIComponent(runId)}/events?cursor=${cursor}`,
  );
export const stopComponentGenericCfdRun = (
  projectId: string,
  versionId: string,
  componentId: string,
  runId: string,
  options?: { keep_last_state?: boolean },
) =>
  meshRequest<GenericCfdRun>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-runs/${encodeURIComponent(runId)}/stop`,
    "POST",
    options?.keep_last_state !== undefined ? { keep_last_state: options.keep_last_state } : undefined,
  );

/** Spec 509: 3D post-process settings, bounded VTK surface fields, and re-sampling on finished generic CFD runs. */
export type GenericCfdCuttingPlane = {
  name: string;
  point_m: [number, number, number];
  normal: [number, number, number];
};
export type GenericCfdPostprocessFixedSetting = {
  value: unknown;
  interpolate?: boolean;
  formatOptions?: unknown;
  dictionary: string;
  reason: string;
};
export type GenericCfdPostprocessSchema = {
  version: string;
  settings: {
    surfaces_enabled: {
      section: string;
      dictionary: string;
      default: boolean;
      unit: string;
      kind: "bool" | string;
      domain: string;
    };
    cutting_planes: {
      section: string;
      dictionary: string;
      default: GenericCfdCuttingPlane[];
      unit: string;
      kind: "cutting_plane_list" | string;
      domain: string;
      max_items: number;
      item_schema: Record<string, { kind: string; unit?: string; domain: string }>;
    };
  };
  fixed_settings: Record<string, GenericCfdPostprocessFixedSetting>;
  sources: string[];
};
export type GenericCfdPostprocessSetup = {
  component_id: string;
  settings: {
    values: {
      surfaces_enabled: boolean;
      cutting_planes: GenericCfdCuttingPlane[];
    };
    sources: Record<string, string>;
  };
  postprocess_setup_digest: string;
  updated_at: string | null;
  source: string;
  saved: boolean;
  revision?: number;
  undo_token?: string;
  active_undo_token?: string | null;
};
export type GenericCfdPostprocessUndoResult = {
  undone: boolean;
  undo_token: string;
  revision: number;
  postprocess_setup: GenericCfdPostprocessSetup | null;
};
export type GenericCfdField3dScalar = {
  values: number[];
  min: number;
  max: number;
  units: string;
};
export type GenericCfdField3dVector = {
  values: [number, number, number][];
  magnitude_min: number;
  magnitude_max: number;
  units: string;
};
export type GenericCfdField3dSurface = {
  name: string;
  kind: "wall" | "boundary" | "section";
  provenance: "computed";
  points: [number, number, number][];
  polygons: number[][];
  point_count: number;
  cell_count: number;
  source_files: string[];
  fields: {
    p?: GenericCfdField3dScalar;
    p_rgh?: GenericCfdField3dScalar;
    U?: GenericCfdField3dVector;
    "|U|"?: GenericCfdField3dScalar;
    T?: GenericCfdField3dScalar;
    wallShearStress?: GenericCfdField3dVector;
    "|wallShearStress|"?: GenericCfdField3dScalar;
    yPlus?: GenericCfdField3dScalar;
  };
};
export type GenericCfdField3dProvenance = {
  run_id?: string;
  solver_mode?: string;
  final_time?: string | null;
  mesh_run_id?: string;
  candidate_digest?: string;
  mesh_setup_digest?: string;
  setup_digest?: string;
  postprocess_setup_digest?: string | null;
  postprocess_settings?: Sourced;
  rho_ref_kg_m3?: number | null;
  tool_versions?: Record<string, string>;
  source_files?: string[];
  residual_converged?: boolean;
  user_stopped_kept?: boolean;
  stale?: boolean;
  stale_reasons?: string[];
  coverage?: GenericCfdCoverage & { unmodelled?: { id: string; title?: string; label?: string; detail?: string }[] };
};
export type GenericCfdField3d =
  | (GenericCfdField3dProvenance & {
      status: "available";
      time: string;
      coordinate_frame: "cad_z_up_m";
      surfaces: GenericCfdField3dSurface[];
      point_count: number;
      cell_count: number;
      exported_fields: string[];
    })
  | (GenericCfdField3dProvenance & {
      status: "too_large";
      time?: string;
      surfaces?: string[];
      points?: number;
      cells?: number;
      bytes?: number;
      reason: string;
    })
  | (GenericCfdField3dProvenance & {
      status: "unavailable";
      reason: string;
    });
export const getComponentGenericCfdPostprocessSchema = (
  projectId: string,
  versionId: string,
  componentId: string,
) =>
  meshRequest<GenericCfdPostprocessSchema>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-postprocess-schema`,
  );
export const getComponentGenericCfdPostprocessSetup = (
  projectId: string,
  versionId: string,
  componentId: string,
) =>
  meshRequest<GenericCfdPostprocessSetup>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-postprocess-setup`,
  );
export const setComponentGenericCfdPostprocessSetup = (
  projectId: string,
  versionId: string,
  component: DesignComponent,
  payload: { settings: Sourced },
) =>
  announced(meshRequest<GenericCfdPostprocessSetup>(
    `${componentPath(projectId, versionId, component.id)}/generic-cfd-postprocess-setup`,
    "PUT",
    {
      ...payload,
      expected_revision: component.revision,
      expected_active_version_id: versionId,
    },
  ));
export const undoComponentGenericCfdPostprocessSetup = (
  projectId: string,
  versionId: string,
  componentId: string,
  undoToken: string,
) =>
  announced(meshRequest<GenericCfdPostprocessUndoResult>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-postprocess-setup/undo/${encodeURIComponent(undoToken)}`,
    "POST",
  ));
export const getComponentGenericCfdRunFields3d = (
  projectId: string,
  versionId: string,
  componentId: string,
  runId: string,
) =>
  meshRequest<GenericCfdField3d>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-runs/${encodeURIComponent(runId)}/fields-3d`,
  );
export const repostprocessComponentGenericCfdRun = (
  projectId: string,
  versionId: string,
  componentId: string,
  runId: string,
  payload?: { settings?: Sourced },
) =>
  meshRequest<GenericCfdRun>(
    `${componentPath(projectId, versionId, componentId)}/generic-cfd-runs/${encodeURIComponent(runId)}/postprocess`,
    "POST",
    payload,
  );

/** Spec 504: Particle tracks, collimated light rays, and radiant exposure history. */
export type LightHistoryFieldSchema = {
  group: "tracks" | "light" | "exposure";
  unit: string;
  domain: string;
  default: unknown;
  required: boolean;
};
export type LightHistoryReadOnlyEntry = { value: unknown; reason: string };
export type LightHistorySchema = {
  algorithm: string;
  fields: Record<string, LightHistoryFieldSchema>;
  read_only_settings: Record<string, LightHistoryReadOnlyEntry>;
  not_included: string[];
  turbulence_note: string;
  sources: string[];
  max_field_rays: number;
  limits: Record<string, MeshLimitField>;
  host_ceilings: Record<string, number | string> | null;
};
export type LightBeam = { direction: [number, number, number]; flux_w_m2: number };
export type LightHistorySetup = {
  component_id: string;
  flow_run_id: string;
  mesh_run_id: string;
  patches: Record<string, string>;
  settings: { tracks: Sourced; light: Sourced | null; exposure: Sourced | null; limits?: Sourced };
  setup_digest: string;
  tracks_digest: string;
  light_digest: string | null;
  exposure_digest: string | null;
  candidate_digest: string;
  mesh_setup_digest: string;
  flow_setup_digest: string;
  velocity: { time: string; sha256: string; polymesh_sha256: Record<string, string> };
  updated_at: string;
  source: string;
  active_undo_token?: string | null;
  undo_token?: string;
  revision?: number;
  stale: boolean;
  stale_reasons: string[];
};
export type LightHistoryUndoResult = {
  undone: boolean;
  undo_token: string;
  revision: number;
  setup: LightHistorySetup | null;
};
export type LightTrackExposure = {
  duration_s: number;
  dose_j_m2: number;
  mean_w_m2: number | null;
  dark_time_s: number;
  longest_dark_s: number;
  transitions: number;
  cumulative_j_m2?: number[];
};
export type LightTrackSummary = {
  seed_index: number;
  seed: number[];
  end: string;
  end_patch: string | null;
  complete: boolean;
  samples: number;
  retained_samples: number;
  timed_samples: number;
  duration_s: number | null;
  exposure?: LightTrackExposure;
};
export type LightTrackFull = LightTrackSummary & {
  points: number[][];
  speeds: number[];
  times: number[];
  g_w_m2?: number[];
  shift_m?: number[];
};
export type LightDistributionMetric = {
  values: number[];
  mean: number | null;
  min: number | null;
  median: number | null;
  max: number | null;
};
export type LightDistribution = {
  included: number;
  excluded: number;
  excluded_reasons: Record<string, number>;
  metrics: Record<string, LightDistributionMetric>;
};
export type LightFieldSummary = {
  available: boolean;
  count: number;
  min_w_m2: number | null;
  max_w_m2: number | null;
  mean_w_m2: number | null;
  shadow_count: number | null;
  field_rays: number;
  field_refusal: string | null;
};
export type LightHistoryRun = {
  run_id: string;
  workspace_id?: string;
  component_id: string;
  kind: "light_history";
  state: CfdRunState;
  status?: string;
  live: boolean;
  algorithm: string;
  flow_run_id: string;
  flow_setup_digest: string;
  mesh_run_id: string;
  mesh_setup_digest: string;
  candidate_digest: string;
  velocity: { time: string; sha256: string };
  setup_digest: string;
  tracks_digest: string;
  light_digest: string | null;
  exposure_digest: string | null;
  settings: { tracks: Sourced; light: Sourced | null; exposure: Sourced | null; limits?: Sourced };
  read_only_settings?: Record<string, LightHistoryReadOnlyEntry>;
  threshold_rerun_of: string | null;
  source: string;
  queued_at: string;
  started_at?: string;
  finished_at?: string;
  message?: string;
  reasons?: string[];
  limit?: Record<string, unknown> | null;
  patches?: Record<string, string>;
  tool_versions?: Record<string, string>;
  tool_runs?: Record<string, unknown>[];
  files?: Record<string, string>;
  dropped_seeds?: { seed_index: number; seed: number[] }[];
  stagnation_floor_m_s?: number | null;
  track_summaries?: LightTrackSummary[];
  distribution?: LightDistribution | null;
  field_summary?: LightFieldSummary | null;
  tracks_only?: boolean;
  notes?: string[];
  not_included?: string[];
  coverage?: GenericCfdCoverage;
  results?: {
    tracks: LightTrackFull[];
    dropped_seeds: { seed_index: number; seed: number[] }[];
    stagnation_floor_m_s: number | null;
    distribution: LightDistribution | null;
    field: LightFieldSummary | null;
  };
  field_g_w_m2?: number[] | null;
  stage_stale: { tracks: boolean; light: boolean; exposure: boolean };
  stage_stale_reasons: { tracks: string[]; light: string[]; exposure: string[] };
  events?: number;
  events_truncated?: boolean;
  request_id?: string | null;
  request_digest?: string | null;
  started_from_run_id?: string | null;
  stop_requested_at?: string;
  holder_pids?: number[];
  stale: boolean;
  stale_reasons: string[];
  qualifies_publication: boolean;
  authority: string;
};
export const getComponentLightHistorySchema = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<LightHistorySchema>(`${componentPath(projectId, versionId, componentId)}/light-history-schema`);
export const getComponentLightHistorySetup = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<LightHistorySetup | null>(`${componentPath(projectId, versionId, componentId)}/light-history-setup`);
export const setComponentLightHistorySetup = (
  projectId: string,
  versionId: string,
  component: DesignComponent,
  payload: { flow_run_id: string; tracks: Sourced; light: Sourced; exposure: Sourced; limits?: Sourced },
) =>
  meshRequest<LightHistorySetup>(`${componentPath(projectId, versionId, component.id)}/light-history-setup`, "PUT", {
    ...payload,
    expected_revision: component.revision,
    expected_active_version_id: versionId,
  });
export const undoComponentLightHistorySetup = (
  projectId: string,
  versionId: string,
  componentId: string,
  undoToken: string,
) =>
  meshRequest<LightHistoryUndoResult>(
    `${componentPath(projectId, versionId, componentId)}/light-history-setup/undo/${encodeURIComponent(undoToken)}`,
    "POST",
  );
export const startComponentLightHistoryRun = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<LightHistoryRun>(`${componentPath(projectId, versionId, componentId)}/light-history-runs`, "POST");
export const listComponentLightHistoryRuns = (projectId: string, versionId: string, componentId: string) =>
  meshRequest<LightHistoryRun[]>(`${componentPath(projectId, versionId, componentId)}/light-history-runs`);
export const getComponentLightHistoryRun = (
  projectId: string,
  versionId: string,
  componentId: string,
  runId: string,
  includeField = false,
) =>
  meshRequest<LightHistoryRun>(
    `${componentPath(projectId, versionId, componentId)}/light-history-runs/${encodeURIComponent(runId)}${includeField ? "?include_field=true" : ""}`,
  );
export const getComponentLightHistoryRunEvents = (
  projectId: string,
  versionId: string,
  componentId: string,
  runId: string,
  cursor: number,
) =>
  meshRequest<CfdRunEvents>(
    `${componentPath(projectId, versionId, componentId)}/light-history-runs/${encodeURIComponent(runId)}/events?cursor=${cursor}`,
  );
export const stopComponentLightHistoryRun = (projectId: string, versionId: string, componentId: string, runId: string) =>
  meshRequest<LightHistoryRun>(
    `${componentPath(projectId, versionId, componentId)}/light-history-runs/${encodeURIComponent(runId)}/stop`,
    "POST",
  );
export const rerunComponentLightHistoryThreshold = (
  projectId: string,
  versionId: string,
  componentId: string,
  runId: string,
  darkThresholdWM2: number | null,
) =>
  meshRequest<LightHistoryRun>(
    `${componentPath(projectId, versionId, componentId)}/light-history-runs/${encodeURIComponent(runId)}/threshold-rerun`,
    "POST",
    darkThresholdWM2 === null ? {} : { dark_threshold_w_m2: darkThresholdWM2, source: "user" },
  );

export type ReducedModelRegime = "laminar" | "turbulent_rans";
/** Exactly the backend ReducedModelPublication body: run ids only, never measured values (spec 216 contract 7). */
export type ReducedModelPublication = {
  model_id: string; run_ids: string[]; mesh_study_run_ids: Partial<Record<ReducedModelRegime, string[]>>;
  tolerances: { laminar: number; turbulent_rans: number }; expected_revision: number; expected_active_version_id: string;
};
/** Server refusals carry a message plus reasons; both are joined verbatim into the error message. */
export const publishComponentReducedModel = async (projectId: string, versionId: string, componentId: string, body: ReducedModelPublication) => {
  try { return await request<ReducedModelStatus>(`${componentPath(projectId, versionId, componentId)}/reduced-models`, "POST", body); }
  catch (cause) {
    if (cause instanceof StudioApiError && cause.reasons.length) throw new StudioApiError(`${cause.message} ${cause.reasons.join("; ")}`, cause.code, cause.reasons);
    throw cause;
  }
};

export type ParetoObjective = { kpi: string; sense: "minimize" | "maximize"; weight: number };
export type ParetoKpi = { name: string; unit: string; units: string[]; versions: number };
export type ParetoRow = {
  id: string; label: string; on_front: boolean; score: number; values: Record<string, number>;
  dominated_by: { id: string; label: string }[];
  beaten_by: { id: string; label: string; differences: { kpi: string; unit: string; value: number; better_value: number; difference: number }[] } | null;
};
export type ParetoIncomplete = { id: string; label: string; missing: { kpi: string; reason: "missing" | "unit_mismatch"; unit?: string; expected_unit?: string }[] };
type ParetoCommon = { available_kpis: ParetoKpi[]; cost_complete: Record<string, boolean>; version_count: number };
export type ParetoWeightsSource = { kind: "request" } | { kind: "stored"; revision: number };
export type ParetoResult = ParetoCommon & {
  status: "ok"; message: string; objectives: ParetoObjective[]; weights_source: ParetoWeightsSource; units: Record<string, string>;
  front: string[]; ranking: ParetoRow[]; incomplete: ParetoIncomplete[];
};
export type ParetoRefusal = ParetoCommon & { status: "refused"; code: string; reason: string };

export type KpiPreferenceRevision = {
  project_id: string;
  revision: number;
  objectives: ParetoObjective[];
  digest: string;
  origin: "user" | "chat";
  note: string | null;
  restored_from_revision: number | null;
  action_id: string | null;
  created_at: string;
  change_summary: string;
};
export type KpiPreferencesState = {
  project_id: string;
  current: KpiPreferenceRevision | null;
  history: KpiPreferenceRevision[];
};

/** The KPIs the project's versions hold, to choose objectives from. */
export const listParetoKpis = (projectId: string) => request<ParetoCommon>(`${base(projectId)}/pareto`);

export const getKpiPreferences = (projectId: string) =>
  request<KpiPreferencesState>(`${base(projectId)}/kpi-preferences`);

export const saveKpiPreferences = (projectId: string, objectives: ParetoObjective[], note?: string | null) =>
  request<KpiPreferencesState>(`${base(projectId)}/kpi-preferences`, "PUT", {
    objectives,
    ...(note !== undefined ? { note } : {}),
  });

export const restoreKpiPreferences = (projectId: string, revision: number) =>
  request<KpiPreferencesState>(`${base(projectId)}/kpi-preferences/restore`, "POST", { revision });

/** Rank the project's versions on the chosen KPIs; a plain refusal (HTTP 422) comes back as data, with the KPIs on offer. */
export async function rankDesignVersions(projectId: string, objectives: ParetoObjective[] | null): Promise<ParetoResult | ParetoRefusal> {
  const response = await fetch(`${API_BASE_URL}${base(projectId)}/pareto`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ version_ids: null, objectives }),
  });
  const data = await response.json().catch(() => null) as ({ detail?: unknown } & Partial<ParetoResult>) | null;
  if (response.ok && data?.status === "ok") return data as ParetoResult;
  const detail = data?.detail as Partial<ParetoRefusal> | undefined;
  if (response.status === 422 && detail && detail.status === "refused") return detail as ParetoRefusal;
  throw new StudioApiError(typeof data?.detail === "string" ? data.detail : `Request failed with ${response.status}`, null, []);
}

export type PrimaryKpiInfo = {
  kpi_id: string;
  source: "simulation_results" | "process_dynamic" | string;
  output_name: string;
  quantity: string;
  units: string[];
  has_multiple_units: boolean;
  versions_with_finite: number;
  versions_total: number;
};

export type PrimaryKpiProvenance = {
  source?: string;
  run_id?: string | null;
  batch_id?: string | null;
  value_id?: string | null;
  source_payload_digest?: string | null;
  job_id?: string | null;
  scenario_id?: string | null;
  manifest_digest?: string | null;
  status?: string | null;
  created_at?: string | null;
  source_reference_label?: string | null;
};

export type PrimaryKpiEntry = {
  kpi_id: string;
  source: string;
  output_name: string;
  quantity: string;
  value: number | null;
  value_text: string | null;
  unit: string | null;
  unit_key?: string;
  status: string | null;
  eligibility?: string;
  conditions: Record<string, unknown>;
  provenance: PrimaryKpiProvenance;
};

export type PrimaryKpiCost = {
  available: boolean;
  cost_per_kg_dry_weight: number | null;
  currency: string | null;
  unit: string | null;
  annualized_cost: number | null;
  annualized_unit: string | null;
  effective_annual_cost: number | null;
  annual_dry_kg: number | null;
  is_complete: boolean;
  missing_drivers: string[];
  missing_items: { kind: string; name: string; message: string }[];
  headline: string;
};

export type PrimaryKpiVersionRow = {
  id: string;
  label: string;
  rank?: number | null;
  comparable?: boolean;
  non_comparable_reason?: "missing" | "exception" | "invalid_number" | "unit_mismatch" | string | null;
  non_comparable_detail?: string | null;
  primary?: PrimaryKpiEntry;
  results: Record<string, PrimaryKpiEntry>;
  cost: PrimaryKpiCost;
};

type PrimaryKpiCommon = {
  available_kpis: PrimaryKpiInfo[];
  other_kpis: PrimaryKpiInfo[];
  version_count: number;
  multiple_currencies: boolean;
  currencies: string[];
};

export type PrimaryKpiResponse = PrimaryKpiCommon & {
  status: "ok" | "selection_required" | "unit_selection_required";
  message: string;
  selected_kpi: PrimaryKpiInfo | null;
  sense: "maximize" | "minimize" | null;
  reference_unit: string | null;
  available_units: string[];
  single_comparable?: boolean;
  comparable: PrimaryKpiVersionRow[];
  non_comparable: PrimaryKpiVersionRow[];
  versions: PrimaryKpiVersionRow[];
};

export type PrimaryKpiRefusal = PrimaryKpiCommon & {
  status: "refused";
  code: string;
  reason: string;
};

export type PrimaryKpiRequestPayload = {
  version_ids?: string[] | null;
  primary_kpi?: string | null;
  sense?: "maximize" | "minimize" | null;
  reference_unit?: string | null;
};

/** Compare Design versions by an engineer-selected primary KPI with Spec 484 cost alongside. */
export async function compareVersionsByPrimaryKpi(
  projectId: string,
  payload: PrimaryKpiRequestPayload = {},
): Promise<PrimaryKpiResponse | PrimaryKpiRefusal> {
  const response = await fetch(`${API_BASE_URL}${base(projectId)}/primary-kpi`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await response.json().catch(() => null) as ({ detail?: unknown } & Partial<PrimaryKpiResponse>) | null;
  if (response.ok && data?.status) return data as PrimaryKpiResponse;
  const detail = data?.detail as Partial<PrimaryKpiRefusal> | undefined;
  if (response.status === 422 && detail && detail.status === "refused") return detail as PrimaryKpiRefusal;
  throw new StudioApiError(typeof data?.detail === "string" ? data.detail : `Request failed with ${response.status}`, null, []);
}

export type RobustnessMetricInfo = { name: string; unit: string; default_sense: "minimize" | "maximize" };
export type RobustnessRow = {
  id: string; label: string; rank: number;
  worst_case: number; worst_scenario_id: string;
  best_case: number; best_scenario_id: string;
  mean: number; p10: number; p50: number; p90: number;
  spread: number; fragility_ratio: number | null;
  covered_scenarios: string[]; missing_scenarios: string[];
  scenario_values: Record<string, number>;
};
export type RobustnessIncomplete = { id: string; label: string; covered_scenarios: string[]; missing_scenarios: string[] };
export type FragileBest =
  | {
    detected: true;
    best_day_version_id: string; best_day_label: string; best_day_value: number; best_day_scenario_id: string;
    best_day_worst_value: number; best_day_worst_scenario_id: string;
    robust_version_id: string; robust_label: string; robust_worst_value: number; robust_worst_scenario_id: string;
    summary: string;
  }
  | { detected: false; robust_version_id: string; robust_label: string; summary: string };
type RobustnessCommon = {
  available_scenarios: string[]; available_metrics: RobustnessMetricInfo[];
  version_count: number; unit: string | null; skipped_corrupt_runs: number;
};
export type RobustnessResult = RobustnessCommon & {
  status: "ok"; message: string; metric: string; sense: "minimize" | "maximize";
  require_common_scenarios: boolean; envelope_scenarios: string[];
  ranking: RobustnessRow[]; incomplete: RobustnessIncomplete[]; fragile_best: FragileBest;
};
export type RobustnessRefusal = RobustnessCommon & { status: "refused"; code: string; reason: string };
export type RobustnessRequestPayload = {
  version_ids?: string[] | null;
  scenario_ids?: string[] | null;
  metric?: string;
  sense?: "minimize" | "maximize";
  require_common_scenarios?: boolean;
};

/** Evaluate scenario-envelope robustness across the project's versions; a plain refusal (HTTP 422) comes back as data. */
export async function evaluateVersionRobustness(
  projectId: string,
  payload: RobustnessRequestPayload = {},
): Promise<RobustnessResult | RobustnessRefusal> {
  const response = await fetch(`${API_BASE_URL}${base(projectId)}/robustness`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await response.json().catch(() => null) as ({ detail?: unknown } & Partial<RobustnessResult>) | null;
  if (response.ok && data?.status === "ok") return data as RobustnessResult;
  const detail = data?.detail as Partial<RobustnessRefusal> | undefined;
  if (response.status === 422 && detail && detail.status === "refused") return detail as RobustnessRefusal;
  throw new StudioApiError(typeof data?.detail === "string" ? data.detail : `Request failed with ${response.status}`, null, []);
}

export type SimilarityGroup = { value: number; formula: string; regime: string | null };
export type SimilarityRow = {
  group: string; formula: string; reference: number; candidate: number; ratio: number | null;
  reference_regime: string | null; candidate_regime: string | null; regime_changed: boolean;
  preserved: boolean; reason: string | null;
};
export type SimilarityPair = {
  reference_unit: string; candidate_unit: string; comparison: SimilarityRow[]; message: string;
  reference_groups: Record<string, SimilarityGroup>; candidate_groups: Record<string, SimilarityGroup>;
};
export type SimilarityResult = {
  project_id: string; reference_version_id: string; candidate_version_id: string; tolerance: number;
  paired_by: "name" | "single_unit"; message: string; pairs: SimilarityPair[];
  only_in_reference: string[]; only_in_candidate: string[];
  invalid_parameters: { version: "reference" | "candidate"; unit: string; reason: string; fields: string[] }[];
};
export const compareDesignVersionSimilarity = (projectId: string, referenceVersionId: string, candidateVersionId: string, tolerance: number) =>
  request<SimilarityResult>(`${base(projectId)}/similarity`, "POST", {
    reference_version_id: referenceVersionId, candidate_version_id: candidateVersionId, tolerance
  });

export type EvidenceReliability = "near_validated" | "moderate_extrapolation" | "extrapolated" | "unvalidated";
export type EvidenceDistanceGroupRow = {
  group: string; formula: string; reference: number; candidate: number; ratio: number | null;
  log_distance: number | null; comparable: boolean;
  reference_regime: string | null; candidate_regime: string | null; regime_changed: boolean;
};
export type EvidenceNearestCase = {
  case_id: string; verdict_id: string; workspace_name: string; unit: string; run_id: string; deviation: number;
};
export type EvidenceDistanceUnit = {
  unit: string; draft_name: string; unit_tag: string;
  groups: Record<string, SimilarityGroup>;
  reliability: EvidenceReliability; score: number | null; rms_log_distance: number | null;
  effective_factor: number | null; regime_changed: boolean; largest_gap_group: string | null;
  nearest_case: EvidenceNearestCase | null; group_distances: EvidenceDistanceGroupRow[]; message: string;
};
export type EvidenceDistanceResult = {
  project_id: string; version_id: string; version_label: string; validated_case_count: number;
  overall_reliability: EvidenceReliability; message: string;
  units: EvidenceDistanceUnit[];
  invalid_parameters: { unit: string; reason: string; fields: string[] }[];
};
export const getDesignVersionEvidenceDistance = (projectId: string, versionId?: string) => {
  const query = versionId ? `?version_id=${encodeURIComponent(versionId)}` : "";
  return request<EvidenceDistanceResult>(`${base(projectId)}/evidence-distance${query}`);
};

/** Spec 510: Read-only live engineering datasheet for a Design version or selected component. */
export type DatasheetSourceStatus = "available" | "missing" | "unreadable";

export type DatasheetSourceValue = {
  key: string;
  label: string;
  value: unknown | null;
  unit: string | null;
  source_kind: string;
  project_id: string;
  version_id: string;
  workspace_id: string | null;
  component_id: string | null;
  source_id: string | null;
  source_draft_id: string | null;
  timestamp: string | null;
  stale: boolean | null;
  converged: boolean | null;
  reasons: string[];
  status: DatasheetSourceStatus;
};

export type DatasheetResultFamily = {
  latest_run: Record<string, unknown> | null;
  latest_result: Record<string, unknown> | null;
  status: DatasheetSourceStatus;
  message: string | null;
  results: Record<string, unknown>[];
};

export type DatasheetComponentSheet = {
  component: DesignComponent;
  parameters: DatasheetSourceValue[];
  numbers: DatasheetSourceValue[];
  requirements: RequirementCheck[];
  pipe_cfd: DatasheetResultFamily;
  generic_cfd: DatasheetResultFamily;
  reduced_models: ReducedModelStatus[];
  reduced_models_status: DatasheetSourceStatus;
  unreadable: string[];
};

export type DesignDatasheet = {
  project_id: string;
  version_id: string;
  component_id: string | null;
  workspace_id: string;
  read_at: string;
  scope: "version" | "component";
  components: DatasheetComponentSheet[];
  version_numbers: DatasheetSourceValue[];
  version_requirements: RequirementCheck[];
  process: DatasheetResultFamily;
  structural_fem: DatasheetResultFamily;
  governance: DesignGovernanceRead;
  unreadable: string[];
  attribution_note: string;
};

export const readDesignDatasheet = (
  projectId: string,
  versionId: string,
  componentId?: string | null,
) => {
  const query = componentId ? `?component_id=${encodeURIComponent(componentId)}` : "";
  return request<DesignDatasheet>(
    `${base(projectId)}/${encodeURIComponent(versionId)}/datasheet${query}`,
  );
};

/** Spec 518: Coordinated one-start Fluid journey (mesh setup -> checked mesh -> generic flow run). */
export type FluidStartRequest = {
  request_id: string;
  mesh_setup: {
    mapping: MeshSetup["mapping"];
    settings: Sourced;
    limits: Sourced;
    bands: Sourced;
    location: { point?: unknown; source?: string };
  };
  flow: Sourced;
  postprocess?: Sourced | null;
  source_run_id?: string | null;
  expected_revision: number;
  expected_active_version_id: string;
};

export type FluidStartStep = "mesh_setup" | "mesh" | "flow_setup" | "postprocess" | "flow" | string;

export type FluidStartState = {
  request_id: string;
  source_run_id: string | null;
  active: boolean;
  step: FluidStartStep;
  mesh_run_id: string | null;
  mesh_state: CfdRunState | null;
  flow_run_id: string | null;
  flow_state: CfdRunState | null;
  failed_step: FluidStartStep | null;
  code: string | null;
  reason: string | null;
  holder_pids: number[];
  stop_requested: boolean;
  continue_possible: boolean;
  mesh_reusable: boolean;
  requested: {
    flow: Sourced | null;
    postprocess: Sourced | null;
  };
  owned_elsewhere: string | null;
};

export const startComponentFluid = (
  projectId: string,
  versionId: string,
  componentId: string,
  payload: FluidStartRequest,
) =>
  announced(
    meshRequest<FluidStartState>(
      `${componentPath(projectId, versionId, componentId)}/fluid-starts`,
      "POST",
      payload,
    ),
  );

export const getComponentFluidStart = (
  projectId: string,
  versionId: string,
  componentId: string,
  requestId?: string | null,
) => {
  const query = requestId ? `?request_id=${encodeURIComponent(requestId)}` : "";
  return meshRequest<FluidStartState | null>(
    `${componentPath(projectId, versionId, componentId)}/fluid-starts/latest${query}`,
  );
};

export const stopComponentFluid = (
  projectId: string,
  versionId: string,
  componentId: string,
  requestId: string,
  options?: { keep_last_state?: boolean },
) =>
  meshRequest<FluidStartState>(
    `${componentPath(projectId, versionId, componentId)}/fluid-starts/${encodeURIComponent(requestId)}/stop`,
    "POST",
    options?.keep_last_state !== undefined ? { keep_last_state: options.keep_last_state } : {},
  );
