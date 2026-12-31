import { API_BASE_URL } from "./client";

export const CODING_REPOSITORY = import.meta.env.VITE_CODING_REPOSITORY ?? "AlbertoRacerro/JarvisOS";
export const CODING_TARGET_REF = import.meta.env.VITE_CODING_TARGET_REF ?? "master";

export type RepositoryTruthResult = Readonly<{
  provider: string;
  repository: string;
  operation: string;
  requested_ref: string | null;
  resolved_sha: string | null;
  partial: boolean;
  payload: Record<string, unknown>;
  observed_at: string;
}>;

export type RuntimeTruth = Readonly<{
  startup: Record<string, unknown>;
  live: Record<string, unknown>;
  remote: Record<string, unknown> | null;
  alignment: "aligned" | "local_behind" | "divergent" | "unknown";
  reason?: string | null;
  worktree_changed_since_start: boolean;
  semantic_delta: Record<string, unknown>;
  observer_status: "ok" | "degraded" | "unavailable";
  remote_status: string;
}>;

export type ControlRoomSpecRef = Readonly<{
  spec_id: string;
  name: string | null;
  title: string | null;
  status: string | null;
}>;

export type ControlRoomRecentItem = Readonly<{
  sha: string;
  merged_at: string;
  subject: string;
  pr_number: number | null;
  branch: string | null;
  kind: string;
  spec_ids: string[];
  maintenance: boolean;
  specs: ControlRoomSpecRef[];
}>;

export type ControlRoomUpcomingItem = Readonly<{
  spec_id: string;
  status: string;
  name: string;
  title: string;
  description: string;
  dependencies: Readonly<{ spec_id: string; title: string | null; status: string | null }>[];
  dependencies_merged: boolean;
  implementation_prs: number[];
}>;

export type ControlRoomPlanStep = Readonly<{
  title: string;
  state: "done" | "in_progress" | "next" | "later";
  note: string | null;
  specs: ControlRoomSpecRef[];
}>;

export type ControlRoomPlan =
  | Readonly<{ status: "absent" }>
  | Readonly<{ status: "invalid" }>
  | Readonly<{ status: "available"; goal: string; updated_at: string; steps: ControlRoomPlanStep[] }>;

export type BenchFailureEntry = Readonly<{
  failure_class: string;
  task: string;
  arm: string;
  example: string;
  proposed_fix: string;
  verification_case: string;
  status: "open" | "fixed_verified" | "wont_fix";
  review_state: string;
}>;

export type BenchFailureRegister =
  | Readonly<{ status: "absent" | "invalid" | "unavailable"; total: number; entries: BenchFailureEntry[] }>
  | Readonly<{ status: "available"; total: number; entries: BenchFailureEntry[] }>;

export type ControlRoom = Readonly<{
  repository: string;
  target_ref: string;
  observed_at: string;
  runtime: RuntimeTruth | null;
  plan?: ControlRoomPlan;
  bench_failures: BenchFailureRegister;
  source: Readonly<{ git_ref: string; sha: string | null; status_path: string }>;
  recent_work: Readonly<{ status: "available" | "unavailable"; limit: number; items: ControlRoomRecentItem[] }>;
  upcoming: Readonly<{
    status: "available" | "unavailable";
    authorized: ControlRoomUpcomingItem[];
    planned_ready: ControlRoomUpcomingItem[];
    planned_waiting: ControlRoomUpcomingItem[];
    blocked: ControlRoomUpcomingItem[];
  }>;
  warnings: string[];
}>;

export type CodingActionResult = Readonly<{
  state: string;
  reason?: string;
  [key: string]: unknown;
}>;

export type CodingContextPreview = Readonly<{
  state: string;
  reason?: string;
  repository?: string;
  base_sha?: string;
  target_paths?: string[];
  added_context_refs?: unknown[];
  context_digest?: string;
  context_sources_manifest?: unknown[];
}>;

export class CodingRequestError extends Error {
  constructor(readonly status: number, readonly code: string) {
    super(`Coding request failed: ${code}`);
  }
}

function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== "") search.set(key, String(value));
  });
  return search.toString();
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init);
  if (!response.ok) {
    let code = `http_${response.status}`;
    try {
      const body = await response.json() as { detail?: { code?: string } };
      code = body.detail?.code ?? code;
    } catch {
      // Preserve the deterministic HTTP fallback code.
    }
    throw new CodingRequestError(response.status, code);
  }
  return response.json() as Promise<T>;
}

export function readRepositoryRef(repository = CODING_REPOSITORY, ref = CODING_TARGET_REF): Promise<RepositoryTruthResult> {
  return requestJson(`/api/coding/repository/ref?${query({ repository, ref })}`);
}

export function readRepositoryTree(repository: string, ref: string, path = ""): Promise<RepositoryTruthResult> {
  return requestJson(`/api/coding/repository/tree?${query({ repository, ref, path })}`);
}

export function readRepositoryFile(repository: string, ref: string, path: string): Promise<RepositoryTruthResult> {
  return requestJson(`/api/coding/repository/file?${query({ repository, ref, path })}`);
}

export function readSafeGithubUrl(repository: string, commitSha: string, path?: string): Promise<RepositoryTruthResult> {
  return requestJson(`/api/coding/repository/url?${query({ repository, commit_sha: commitSha, path })}`);
}

export function searchRepository(repository: string, ref: string, literal: string): Promise<RepositoryTruthResult> {
  return requestJson(`/api/coding/repository/search?${query({ repository, ref, literal })}`);
}

export function readPullRequest(repository: string, prNumber: number): Promise<RepositoryTruthResult> {
  return requestJson(`/api/coding/repository/pull-request?${query({ repository, pr_number: prNumber })}`);
}

export function readChecks(repository: string, prNumber: number, expectedHeadSha: string): Promise<RepositoryTruthResult> {
  return requestJson(`/api/coding/repository/checks?${query({ repository, pr_number: prNumber, expected_head_sha: expectedHeadSha })}`);
}

export function readReviews(repository: string, prNumber: number, expectedHeadSha: string): Promise<RepositoryTruthResult> {
  return requestJson(`/api/coding/repository/reviews?${query({ repository, pr_number: prNumber, expected_head_sha: expectedHeadSha })}`);
}

export function readRuntimeTruth(repository = CODING_REPOSITORY, targetRef = CODING_TARGET_REF): Promise<RuntimeTruth> {
  return requestJson(`/api/coding/runtime-truth?${query({ repository, target_ref: targetRef })}`);
}

export function readControlRoom(repository = CODING_REPOSITORY, targetRef = CODING_TARGET_REF): Promise<ControlRoom> {
  return requestJson(`/api/coding/control-room?${query({ repository, target_ref: targetRef })}`);
}

export function readPipelineState(repository: string, prNumber: number, specId: string): Promise<Record<string, unknown>> {
  return requestJson(`/api/coding/pipeline-state?${query({ repository, pr_number: prNumber, spec_id: specId })}`);
}

type ExactCodingTarget = {
  workspace_id: string;
  repository: string;
  base_ref: string;
  base_sha: string;
  target_paths: string[];
};

export function inspectCodingTarget(payload: ExactCodingTarget): Promise<CodingActionResult> {
  return requestJson("/api/coding/actions/inspect", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
}

export function previewCodingContext(payload: ExactCodingTarget): Promise<CodingContextPreview> {
  return requestJson("/api/coding/actions/context-preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
}

export function suggestCodingModification(payload: ExactCodingTarget & {
  intent: string;
  added_context_refs?: unknown[];
  expected_context_digest?: string | null;
  expected_checks?: string[];
}): Promise<CodingActionResult> {
  return requestJson("/api/coding/actions/suggest-modification", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });
}

export type RelayMonitorItem = Readonly<{
  kind: "message" | "thinking" | "agent" | "tool" | "output" | "edit" | "error" | "done" | "turn" | "mission" | "gap";
  says?: string;
  agent?: boolean;
  mark: string;
  text: string;
  detail?: string;
  failed?: boolean;
  session: string | null;
  turn: string | null;
  offset: number;
}>;

export type RelayMonitorPage = Readonly<{
  state: "ok" | "unknown" | "refused";
  reason?: string;
  mission?: string | null;
  items?: readonly RelayMonitorItem[];
  cursor?: string | null;
  more?: boolean;
}>;

export type RelayQuestionOption = Readonly<{ index: number; label: string; recommended?: boolean; consequence?: string | null }>;
export type RelayOpenQuestion = Readonly<{ id: string; at?: string | null; prompt: string | null; options: readonly RelayQuestionOption[] }>;
export type RelayControlAction = "pause" | "resume" | "graceful_restart" | "stop";
export type RelayControlResult = Readonly<{ state: "ok" | "refused"; reason?: string; action?: RelayControlAction; decision_id?: string; question_id?: string; snapshot?: RelayMonitorSnapshot }>;

export type RelayLaunchError = Readonly<{
  message: string;
  attempt_id?: string | null;
  ts?: string | null;
}>;

export type RelayWorker = Readonly<{
  id: string; label: string; spec?: string | null; worker?: string | null; calculation: boolean;
  started_at?: string | null; last_at?: string | null; notes: readonly string[];
}>;

export type RelayMonitorSnapshot = Readonly<{
  workers?: readonly RelayWorker[];
  state: string;
  reason?: string | null;
  at?: string;
  owner?: boolean | null;
  stop?: boolean;
  stop_since?: string | null;
  restart?: boolean;
  start_pending?: boolean;
  start_problem?: string | null;
  launch_error?: RelayLaunchError | null;
  wait_kind?: "network" | "quota" | "jobs";
  mission?: Readonly<{ id: string; task?: string; label?: string | null; agent?: string | null }> | null;
  turn?: Readonly<{ turn?: string; status?: string | null; at?: string | null; reason?: string | null; next_step?: string | null; running?: boolean }>;
  roadmap?: Readonly<{ enabled: boolean; cycle: number | null; paused: string | null }>;
  focus?: string | null;
  question?: string | null;
  open_questions?: readonly RelayOpenQuestion[];
  problems?: readonly string[];
  incidents?: readonly string[];
}>;

export function readRelayMonitor(repository = CODING_REPOSITORY): Promise<RelayMonitorSnapshot> {
  return requestJson(`/api/coding/relay-monitor?${query({ repository })}`);
}

export type ProviderQuotaWindow = Readonly<{
  id: string;
  label: string | null;
  kind: "five_hour" | "weekly" | "frontier" | "pool";
  used_percent: number | null;
  remaining_percent: number | null;
  last_used_percent?: number | null;
  last_as_of?: string | null;
  resets_at: string | null;
  exhausted: boolean;
  stale: boolean;
}>;

export type ProviderQuota = Readonly<{
  provider: "claude" | "codex" | "antigravity" | "copilot";
  label: string;
  source: string | null;
  status: "ok" | "unavailable" | "unauthenticated" | "waiting_renewal";
  reason?: string;
  last_error?: string;
  as_of?: string | null;
  windows: readonly ProviderQuotaWindow[];
}>;

export type FreeModelQuota = Readonly<{
  id: string;
  label: string;
  source: string;
  model_id: string;
  intelligence_index: number | null;
  status: "active" | "exhausted" | "throttled" | "unqualified";
  limit_kind: "ring" | "live_dot";
  remaining_percent: number | null;
  exhausted: boolean;
}>;

export type PrepaidBalance = Readonly<{
  provider: string;
  label: string;
  mode: "read_only";
  balance_usd: number | null;
  spent_eur: number | null;
  cap_eur: number | null;
  status: "ok" | "unavailable";
  reason: string | null;
}>;

export type ProviderQuotas = Readonly<{
  state: "ok";
  read_at: string;
  next_read_at?: string;
  providers: readonly ProviderQuota[];
  free_models?: readonly FreeModelQuota[];
  prepaid_balances?: readonly PrepaidBalance[];
}>;

export function readProviderQuotas(repository = CODING_REPOSITORY, refresh = false): Promise<ProviderQuotas> {
  return requestJson(`/api/coding/provider-quotas?${query({ repository, refresh: refresh ? "true" : undefined })}`);
}

export function readRelayMonitorTimeline(cursor: string | null, repository = CODING_REPOSITORY): Promise<RelayMonitorPage> {
  return requestJson(`/api/coding/relay-monitor/timeline?${query({ repository, cursor: cursor ?? undefined })}`);
}

export function controlRelaySupervisor(action: RelayControlAction, confirm = false, repository = CODING_REPOSITORY): Promise<RelayControlResult> {
  return requestJson("/api/coding/relay-monitor/control", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ repository, action, confirm }) });
}
export function answerRelayQuestion(questionId: string, payload: { option_index?: number; custom_text?: string }, repository = CODING_REPOSITORY): Promise<RelayControlResult> {
  return requestJson("/api/coding/relay-monitor/questions/answer", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ repository, question_id: questionId, ...payload }) });
}

export type { ActivityRead, ActivityRow, ActivityWait, ActivityDetailRead } from "./generated/activity";

export function readActivity(): Promise<import("./generated/activity").ActivityRead> {
  return requestJson("/api/coding/activity");
}

export function readActivityDetail(key: string): Promise<import("./generated/activity").ActivityDetailRead> {
  return requestJson(`/api/coding/activity/detail?${query({ key })}`);
}

export type CapabilityProvenanceSpec = Readonly<{
  spec_id: string;
  status: string;
  prs: readonly number[];
  title: string;
  dependencies: readonly string[];
  description: string;
  spec_path: string | null;
}>;

export type CapabilityProvenanceMatch = Readonly<{
  path: string;
  line: number;
  excerpt: string;
  kind: string;
}>;

export type CapabilityProvenanceCommit = Readonly<{
  sha: string;
  short_sha: string;
  date: string;
  subject: string;
  pr_numbers: readonly number[];
}>;

export type CapabilityProvenanceResult = Readonly<{
  query: string;
  limit: number;
  verdict:
    | "present_and_registered"
    | "present_in_code_not_ui_registered"
    | "ui_only"
    | "spec_only_not_implemented"
    | "not_found";
  summary: string;
  specs: readonly CapabilityProvenanceSpec[];
  ui_matches: readonly CapabilityProvenanceMatch[];
  backend_matches: readonly CapabilityProvenanceMatch[];
  git_status: "available" | "unavailable";
  commits: readonly CapabilityProvenanceCommit[];
  last_change: CapabilityProvenanceCommit | null;
}>;

export function readCapabilityProvenance(q: string, limit = 10): Promise<CapabilityProvenanceResult> {
  return requestJson(`/api/coding/capability-provenance?${query({ query: q, limit })}`);
}

export type SimulationKind = "cfd_pipe" | "process_steady" | "process_dynamic";
export type SimulationNormalizedState = "running" | "finished" | "failed" | "stopped" | "interrupted" | "unknown";
export type SimulationCauseClass = "result" | "computation" | "user_stopped" | "undetermined" | "running";
export type SimulationEvidenceStatus = "available" | "truncated" | "missing" | "unreadable" | "inapplicable";

export type SimulationReportLink = Readonly<{
  kind: "run" | "result" | "field" | "series" | "log";
  label: string;
  target: string;
}>;

export type SimulationNoticeItem = Readonly<{
  key: string;
  kind: SimulationKind;
  kind_label: string;
  run_id: string;
  owner_id: string;
  owner_label: string;
  state: SimulationNormalizedState;
  state_label: string;
  finished_at: string | null;
  summary: string;
}>;

export type SimulationReportSummary = Readonly<{
  key: string;
  workspace_id: string;
  kind: SimulationKind;
  kind_label: string;
  run_id: string;
  owner_type: "design_component" | "process_draft";
  owner_id: string;
  owner_label: string;
  state: SimulationNormalizedState;
  owner_state: string;
  state_label: string;
  is_running: boolean;
  is_terminal: boolean;
  started_at: string | null;
  ended_at: string | null;
  acknowledged: boolean;
  acknowledged_at: string | null;
  summary: string;
  cause_class: SimulationCauseClass;
  cause_reason: string;
  links: readonly SimulationReportLink[];
}>;

export type SimulationReportLogs = Readonly<{
  status: SimulationEvidenceStatus;
  note: string;
  total_events: number | null;
  truncated: boolean;
  tail_lines: readonly string[];
}>;

export type SimulationReportDetail = SimulationReportSummary & Readonly<{
  inputs_status: SimulationEvidenceStatus;
  inputs_note: string | null;
  inputs: Record<string, unknown>;
  outputs_status: SimulationEvidenceStatus;
  outputs_note: string | null;
  outputs: Record<string, unknown>;
  validity_status: "valid" | "limited" | "invalid" | "unavailable" | "running";
  validity_label: string;
  validity_reasons: readonly string[];
  error: string | null;
  explanation: string | null;
  logs: SimulationReportLogs;
}>;

export type SimulationReportListResponse = Readonly<{
  workspace_id: string;
  workspace_name: string | null;
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  unacknowledged_count: number;
  unacknowledged_notices: readonly SimulationNoticeItem[];
  items: readonly SimulationReportSummary[];
}>;

export type SimulationAcknowledgeResponse = Readonly<{
  workspace_id: string;
  acknowledged_count: number;
  acknowledged_at: string;
  unacknowledged_count: number;
}>;

export function listSimulationReports(
  workspaceId: string,
  opts: { limit?: number; offset?: number; kind?: SimulationKind } = {},
): Promise<SimulationReportListResponse> {
  return requestJson(
    `/api/coding/simulation-reports?${query({
      workspace_id: workspaceId,
      limit: opts.limit,
      offset: opts.offset,
      kind: opts.kind,
    })}`,
  );
}

export function readSimulationReport(
  workspaceId: string,
  kind: SimulationKind,
  runId: string,
): Promise<SimulationReportDetail> {
  return requestJson(
    `/api/coding/simulation-reports/${encodeURIComponent(workspaceId)}/${encodeURIComponent(kind)}/${encodeURIComponent(runId)}`,
  );
}

export function acknowledgeSimulationNotices(
  workspaceId: string,
  keys?: readonly string[],
): Promise<SimulationAcknowledgeResponse> {
  return requestJson(`/api/coding/simulation-reports/${encodeURIComponent(workspaceId)}/acknowledge`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(keys ? { keys } : {}),
  });
}

export type CapabilityOriginRadarSlot = Readonly<{
  slot: string;
  label: string;
  modules: readonly string[];
  mapped: boolean;
}>;

export type CapabilityOriginEntry = Readonly<{
  path: string;
  status: string;
  origin_status: string;
  slot: string;
  implementation: string;
  version: string;
  licence: string;
  declared_tier: number;
  effective_tier: number;
  tier_downgraded: boolean;
  admitted: boolean;
  active_implementation: string;
  qualification_evidence: string;
  outcome_evidence: string;
  external_provenance: string;
  local_modifications: boolean;
  supported_programs: readonly string[];
  evidence_flags: readonly string[];
  weekly_search_eligible: boolean;
}>;

export type CapabilityDerivedProgram = Readonly<{
  program: string;
  kind: string;
  slot: string;
  source_file: string;
  wrapper_chain: readonly string[];
  preflight: readonly string[];
  via_worker_routing: boolean;
}>;

export type CapabilityOriginProjection = Readonly<{
  schema: string;
  deterministic_repo: Readonly<{
    plane: string;
    radar_slots: readonly CapabilityOriginRadarSlot[];
    unmapped_radar_slots: readonly string[];
    unmapped_capabilities: readonly string[];
    derived_supported_programs: readonly CapabilityDerivedProgram[];
    entries: readonly CapabilityOriginEntry[];
  }>;
  host_local: Readonly<{
    plane: string;
    checked_in_ci: boolean;
    items: readonly Readonly<{
      program: string;
      binary: string;
      present: boolean;
      version: string;
      licence: string;
    }>[];
  }>;
  mutable_search: Readonly<{
    plane: string;
    checked_in_ci: boolean;
    state_status: string;
    last_searches: Record<string, unknown>;
    negative_findings: readonly Readonly<{
      at: string;
      capability: string;
      slot: string;
      reason: string;
    }>[];
    comparison_queue: readonly Readonly<{
      capability_slot: string;
      candidate_id: string;
      version: string;
      source: string;
      outcome: string;
      status: string;
    }>[];
    errors: readonly Record<string, unknown>[];
  }>;
  selection_boundary: Readonly<{
    single_target_enforced: readonly string[];
    gated_pending_ownership_release: readonly string[];
    model_can_mutate_active: boolean;
  }>;
  exclusive_subscription_exceptions: readonly Readonly<{
    accepted: boolean;
    cli: string | null;
    capability_slot: string | null;
    restricted_to_subscription: string | null;
    reasons: readonly string[];
  }>[];
}>;

export function readCapabilityOrigin(includeHostLocal = true): Promise<CapabilityOriginProjection> {
  return requestJson(`/api/coding/capability-origin?${query({ include_host_local: String(includeHostLocal) })}`);
}
