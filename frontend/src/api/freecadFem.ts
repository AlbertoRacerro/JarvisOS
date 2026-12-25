import { API_BASE_URL } from "./client";
import { request } from "./studio";

export type FemSource = "default" | "local_model" | "chat" | "user";
export type FemFaceRef = { face: number; area_mm2?: number; centroid_mm?: number[]; normal?: number[] | null };
export type FemConstraint = { faces: FemFaceRef[]; magnitude_n?: number; magnitude_mpa?: number; direction?: number[]; reversed?: boolean };
export type FemValues = Record<string, unknown>;
export type FemField = {
  section: string;
  kind: "string" | "constraint_list" | "bool" | "real3" | "real" | "int" | "enum";
  unit: string;
  default: unknown;
  target: string;
  domain: string;
  minimum?: number;
  maximum?: number;
  choices?: (string | number)[];
};
export type FemContract = {
  version: string;
  editable: Record<string, FemField>;
  not_yet_editable: Record<string, string>;
  sources: FemSource[];
  analysis_type: string;
};
export type FemStatus = { ready: boolean; code: string | null; message?: string; tools: Record<string, { version: string; sha256: string }> };
export type FemFile = { file_sha256: string; file_name: string };
export type FemSetup = { values: FemValues; sources: Record<string, FemSource>; file_sha256: string; updated_at: string | null; undo_token: string | null };
export type FemSolid = { object: string; label?: string; solids?: number; volume_mm3?: number };
export type FemFace = { face: number; surface?: string; area_mm2: number; centroid_mm: number[]; normal?: number[] | null };
export type FemAlias = { alias: string; expression?: string; value?: unknown };
export type FemInspection = { object: string | null; solids?: FemSolid[]; faces: FemFace[]; aliases: FemAlias[]; volume_mm3?: number | null };
export type FemOverride = { alias: string; expression: string };
export type FemProposal = {
  proposal_id: string;
  file_sha256: string;
  object_name: string | null;
  parameter_overrides: (FemOverride & { source: string })[];
  source: string;
  setup_values: FemValues;
  material: { material_id: string; name: string };
};
export type FemRunSummary = { run_id: string; status: string; verdict: string | null; created_at: string; finished_at: string | null; errors: FemError[] };
export type FemError = { code: string; message: string; detail?: Record<string, unknown> };
export type FemReactionPerConstraint = {
  set: string;
  constraint_index?: number;
  shared_nodes_counted_earlier?: number;
  force_n: number[];
  moment_n_mm?: number[];
};
export type FemResults = {
  verdict: string;
  max_displacement: { value_mm: number; location_mm: number[] | null };
  max_von_mises: { value_mpa: number; location_mm: number[] | null };
  reactions: { total_force_n: number[] | null; total_moment_n_mm: number[] | null; per_constraint: FemReactionPerConstraint[] };
  equilibrium: { status: string; residual_relative: number | null; reason?: string | null };
  mesh: {
    nodes?: number;
    volumes?: number;
    element_order?: number;
    element_type?: string;
    high_order_optimize?: string;
    quality: { status: string; min_quality: number | null; limit: number };
  } & Record<string, unknown>;
  utilisation: { status: string; reason: string | null; value: number | null };
};
export type FemRun = FemRunSummary & {
  file_sha256: string;
  object_name?: string | null;
  settings: { values: FemValues; sources: Record<string, FemSource> };
  fixed_native_settings?: Record<string, unknown>;
  parameter_overrides: (FemOverride & { source: string })[];
  tools: Record<string, { version?: string; sha256?: string; runtime_sha256?: string }>;
  worker_sha256?: string;
  freecad_version: string | null;
  analysis_file?: string | null;
  results: FemResults | null;
  log: string;
};

const base = (workspaceId: string) => `/workspaces/${encodeURIComponent(workspaceId)}/bluecad/freecad-fem`;
const sha = (file: string) => `file_sha256=${encodeURIComponent(file)}`;

export const getFemStatus = (workspaceId: string) => request<FemStatus>(`${base(workspaceId)}/status`);
export const getFemContract = (workspaceId: string) => request<FemContract>(`${base(workspaceId)}/settings-contract`);
export const listFemFiles = (workspaceId: string) => request<FemFile[]>(`${base(workspaceId)}/files`);
export const getFemSetup = (workspaceId: string, file: string) => request<FemSetup>(`${base(workspaceId)}/setup?${sha(file)}`);
export const putFemSetup = (workspaceId: string, file: string, values: FemValues) =>
  request<FemSetup>(`${base(workspaceId)}/setup`, "PUT", { file_sha256: file, values });
export const undoFemSetup = (workspaceId: string, file: string, undoToken: string) =>
  request<FemSetup>(`${base(workspaceId)}/setup/undo`, "POST", { file_sha256: file, undo_token: undoToken });
export const getFemInspection = (workspaceId: string, file: string) => request<FemInspection | null>(`${base(workspaceId)}/setup/inspection?${sha(file)}`);
export const inspectFemPart = (workspaceId: string, file: string, overrides: FemOverride[], objectName?: string | null) =>
  request<FemInspection>(`${base(workspaceId)}/setup/inspect`, "POST", {
    file_sha256: file,
    parameter_overrides: overrides,
    ...(objectName ? { object_name: objectName } : {}),
  });
export const startFemRun = (workspaceId: string, file: string, overrides: FemOverride[], objectName?: string | null) =>
  request<FemRun>(`${base(workspaceId)}/runs`, "POST", {
    file_sha256: file,
    parameter_overrides: overrides,
    ...(objectName ? { object_name: objectName } : {}),
  });
export const listFemRuns = (workspaceId: string) => request<FemRunSummary[]>(`${base(workspaceId)}/runs`);
export const getFemRun = (workspaceId: string, runId: string) => request<FemRun>(`${base(workspaceId)}/runs/${encodeURIComponent(runId)}`);
export const femRunAnalysisUrl = (workspaceId: string, runId: string) =>
  `${API_BASE_URL}${base(workspaceId)}/runs/${encodeURIComponent(runId)}/analysis.FCStd`;
export const getFemProposal = (workspaceId: string) => request<FemProposal | null>(`${base(workspaceId)}/run-proposal`);
export const confirmFemProposal = (workspaceId: string, proposalId: string) =>
  request<FemRun>(`${base(workspaceId)}/run-proposal/confirm`, "POST", { proposal_id: proposalId });
export const dismissFemProposal = (workspaceId: string, proposalId: string) =>
  request<{ dismissed: boolean }>(`${base(workspaceId)}/run-proposal/dismiss`, "POST", { proposal_id: proposalId });
