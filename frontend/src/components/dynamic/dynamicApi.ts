import { StudioApiError, request } from "../../api/studio";
import { DraftApiError, type LimitCheckRead, type ShearExposureResultRead } from "../../api/processDraft";
import { listProcedureLinks, listProcedureRuns, type ProcedureLink } from "../../api/studioProcedure";
import { collectSeries, type ChannelNoise, type DiscriminateResult, type DynRun, type HypothesisRun, type LinkInfo, type Manifest, type MeasuredRow, type ResidualResult, type SeriesData, type SeriesFetch } from "./dynamicLogic";

// Spec 173: the 172 dynamic run routes, read-only apart from start and cancel; spec 396 adds the read-only residual analysis POST.
export type EnvProfile = { profile_id: string; digest: string; name: string; start: string; end: string; channels: Record<string, string>; integrity_error?: string };
const base = (workspaceId: string, draftId: string) => `/workspaces/${encodeURIComponent(workspaceId)}/process/drafts/${encodeURIComponent(draftId)}/dynamic`;
export const listDynamicRuns = (ws: string, draftId: string, limit = 50) => request<DynRun[]>(`${base(ws, draftId)}/runs?limit=${limit}`);
export const getDynamicRun = (ws: string, draftId: string, jobId: string) => request<DynRun>(`${base(ws, draftId)}/runs/${encodeURIComponent(jobId)}`);
export const startDynamicRun = (ws: string, draftId: string, scenarioId: string) => request<{ job_id: string; status: string }>(`${base(ws, draftId)}/runs`, "POST", { scenario_id: scenarioId });
export const cancelDynamicRun = (ws: string, draftId: string, jobId: string) => request<DynRun>(`${base(ws, draftId)}/runs/${encodeURIComponent(jobId)}/cancel`, "POST", {});
export const getDynamicManifest = (ws: string, draftId: string, jobId: string) => request<Manifest>(`${base(ws, draftId)}/runs/${encodeURIComponent(jobId)}/manifest`);
export type SeriesQuery = { channels?: string[]; start_s?: number; end_s?: number; max_points?: number };
export const getDynamicSeries = (ws: string, draftId: string, jobId: string, query: SeriesQuery) => {
  const params = new URLSearchParams();
  if (query.channels?.length) params.set("channels", query.channels.join(","));
  if (query.start_s !== undefined) params.set("start_s", String(query.start_s));
  if (query.end_s !== undefined) params.set("end_s", String(query.end_s));
  params.set("max_points", String(query.max_points ?? 5000));
  return request<SeriesData>(`${base(ws, draftId)}/runs/${encodeURIComponent(jobId)}/series?${params}`);
};
export const analyseResiduals = (ws: string, draftId: string, jobId: string, body: { channel: string; measured: MeasuredRow[]; utc_offset_hours: number }) =>
  request<ResidualResult>(`${base(ws, draftId)}/runs/${encodeURIComponent(jobId)}/residual-analysis`, "POST", body);
export const discriminateHypotheses = (ws: string, draftId: string, body: {
  runs: HypothesisRun[]; noise: Record<string, ChannelNoise>; default_rel: number; utc_offset_hours: number;
}) => request<DiscriminateResult>(`${base(ws, draftId)}/hypotheses/discriminate`, "POST", body);
export type LimitingFactorStats = {
  status: "active" | "not_modeled";
  daytime_mean: number | null;
  daytime_min: number | null;
  daytime_max: number | null;
  min_at_h: number | null;
};
export type LimitingFactorO2Diagnostic = {
  max_o2: number | null;
  oxygen_saturation: number;
  max_saturation_ratio: number | null;
  supersaturated: boolean;
};
export type LimitingFactorUnit = {
  tag: string;
  unit_type: string;
  mu_max_h: number;
  daytime_hours: number;
  dark_hours: number;
  total_hours: number;
  dominant_daytime_factor: string;
  daytime_shares: Record<"light" | "temperature" | "nitrogen" | "co2" | "none", number>;
  mean_daytime_mu_fraction: number;
  factors: Record<"light" | "temperature" | "nitrogen" | "co2" | "o2_inhibition", LimitingFactorStats>;
  o2_diagnostic: LimitingFactorO2Diagnostic;
  headline: string;
  series: {
    t_s: number[];
    dominant: string[];
    f_light: number[];
    f_temperature: number[];
    f_nitrogen: number[];
    f_co2: (number | null)[];
    mu_eff: number[];
    mu_fraction: number[];
  };
};
export type LimitingFactorSkippedUnit = { tag: string; unit_type: string; reason: string };
export type LimitingFactorResult = {
  job_id: string;
  draft_id: string;
  scenario_id: string;
  status: string;
  unit_count: number;
  dominant_factor: string;
  headline: string;
  units: LimitingFactorUnit[];
  skipped_units: LimitingFactorSkippedUnit[];
};
export const getLimitingFactors = (ws: string, draftId: string, jobId: string, maxPoints = 240) => {
  const params = new URLSearchParams({ max_points: String(maxPoints) });
  return request<LimitingFactorResult>(`${base(ws, draftId)}/runs/${encodeURIComponent(jobId)}/limiting-factors?${params}`);
};
export type DynamicLimitChecksResult = {
  job_id: string;
  checks: LimitCheckRead[];
  summary: { within: number; exceeded: number; missing: number; not_evaluated: number };
};
export const getDynamicLimitChecks = (ws: string, draftId: string, jobId: string) =>
  request<DynamicLimitChecksResult>(`${base(ws, draftId)}/runs/${encodeURIComponent(jobId)}/limit-checks`);
export type ShearExposureDynamicResult = {
  job_id: string;
  draft_id: string;
  scenario_id: string;
  status: "ok" | "not_applicable" | "legacy_unpinned";
  exposure_hours: number;
  units: Record<string, ShearExposureResultRead>;
  summary: {
    evaluated: number;
    refused: number;
    missing_data: number;
    not_evaluated: number;
    culture_penalised_units: number;
    harvest_only_units: number;
    combined_culture_surviving_fraction: number | null;
  };
};
export const getDynamicShearExposure = (ws: string, draftId: string, jobId: string) =>
  request<ShearExposureDynamicResult>(`${base(ws, draftId)}/runs/${encodeURIComponent(jobId)}/shear-exposure`);
export const seriesFetcher = (ws: string, draftId: string, jobId: string): SeriesFetch => (query) => getDynamicSeries(ws, draftId, jobId, query);
export const exportRunRows = (ws: string, draftId: string, jobId: string, channels: string[]) => collectSeries(seriesFetcher(ws, draftId, jobId), channels);
export const listEnvProfiles = (ws: string) => request<EnvProfile[]>(`/workspaces/${encodeURIComponent(ws)}/environment/profiles`);

/** 191 link info, read-only. Never written from here. */
export const listDraftLinks = (ws: string, draftId: string): Promise<LinkInfo[]> => listProcedureLinks(ws, draftId).then((links: ProcedureLink[]) => links);
export const listRunLinks = (ws: string, draftId: string) => listProcedureRuns(ws, draftId).then((rows) => Object.fromEntries(rows.map((row) => [row.job.job_id, row.procedure_link])));
export const failureText = (cause: unknown): { code: string | null; message: string } =>
  cause instanceof StudioApiError || cause instanceof DraftApiError ? { code: cause.code, message: cause.message } : { code: null, message: cause instanceof Error ? cause.message : "Request failed" };
