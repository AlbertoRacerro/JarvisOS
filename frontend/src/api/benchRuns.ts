import { API_BASE_URL } from "./client";

// Spec 299: read-only bench results of one workspace. The routes carry no filesystem path.
export type BenchVerdict = "usable" | "usable_with_warnings" | "unchecked" | "not_usable";
export type BenchRunRow = { run_id: string; evaluator_id: string; status: string; verdict: BenchVerdict; completed_at: string };
export type BenchRunList = { runs: BenchRunRow[]; skipped: number };
export type BenchCheck = {
  id: string; family: string; status: string; actual: number | null; limit: number | null;
  unit: string | null; hint: string; source: string;
};
export type BenchOutput = { name: string; value: { value: number; unit: string } };
export type BenchPort = {
  name: string; interface: string; origin: number[]; direction: number[];
  outer_d?: number; wall_t?: number; pad_d?: number;
};
export type BenchRunDetail = {
  run_id: string; evaluator_id: string; status: string; verdict: BenchVerdict;
  failure: { code?: string; message?: string } | null; checks: BenchCheck[]; outputs: BenchOutput[];
  outputs_withheld: boolean; artifacts: unknown[]; truncated: boolean; ports?: BenchPort[];
  /** What the run was computed with; null for a run saved before they were kept. */
  inputs?: Record<string, number> | null;
};
type Side = { value: number | null; unit: string | null } | null;
export type BenchCompare = {
  run_id_a: string; run_id_b: string; evaluator_a: string; evaluator_b: string;
  status_a: string; status_b: string; verdict_a: BenchVerdict; verdict_b: BenchVerdict;
  outputs: Record<string, { a: Side; b: Side; unit?: string | null; absolute_difference: number | null; relative_difference: number | null; mark: string }>;
  checks: Record<string, { status_a: string | null; actual_a: number | null; status_b: string | null; actual_b: number | null }>;
  truncated: boolean;
};
export type BenchCardField = { name: string; label: string; unit: string; default: number };
export type BenchCardOption = { name: string; label: string; choices: string[]; default: string };
export type BenchCard = {
  card_id: string; evaluator_id: string; title: string; formula: string;
  validity: string; source: string; fields: BenchCardField[]; options: BenchCardOption[];
};
export type BenchCardCatalog = { cards: BenchCard[] };
export type CreateBenchRunPayload = { card_id: string; inputs: Record<string, number>; options: Record<string, string> };
export type ElasticitySweepPayload = {
  card_id: string;
  sweep_parameter: string;
  base_inputs: Record<string, number>;
  options: Record<string, string>;
  min_factor: number;
  max_factor: number;
  num_points: number;
};
export type ElasticityScalingSummary = {
  value: number | null;
  ratio: number | null;
  scaling_label: string;
};
export type OutputElasticity = {
  output_name: string;
  unit: string;
  baseline_value: number;
  local_elasticity: number | null;
  method: "log_log" | "normalized_slope" | "unavailable";
  at_min_factor: ElasticityScalingSummary;
  at_max_factor: ElasticityScalingSummary;
  monotonic: "increasing" | "decreasing" | "constant" | "non_monotonic" | "insufficient";
};
export type SweepPointResult = {
  factor: number;
  parameter_value: number;
  is_baseline: boolean;
  status: string;
  verdict: BenchVerdict;
  usable: boolean;
  outputs: Record<string, number>;
  output_units: Record<string, string>;
  error: string | null;
};
export type ElasticitySweepResponse = {
  card_id: string;
  card_title: string;
  evaluator_id: string;
  sweep_parameter: string;
  sweep_parameter_label: string;
  sweep_parameter_unit: string;
  baseline_value: number;
  min_factor: number;
  max_factor: number;
  point_count: number;
  usable_point_count: number;
  failed_point_count: number;
  min_factor_headline: string;
  max_factor_headline: string;
  elasticities: OutputElasticity[];
  points: SweepPointResult[];
};
export type RuntimeSolverKind = "cfd" | "dynamic" | "fem" | "runner";
export type RuntimeSchedulingHint = "interactive" | "short_background" | "overnight";
export type RuntimeEstimateResult = {
  workspace_id: string;
  solver_kind: RuntimeSolverKind;
  physics_key: string | null;
  target_size: number | null;
  status: "ok" | "insufficient_data";
  sample_count: number;
  method: "power_law_scaling" | "linear_scaling" | "median" | "none";
  estimated_seconds: number | null;
  low_seconds: number | null;
  high_seconds: number | null;
  formatted: string | null;
  scheduling_hint: RuntimeSchedulingHint | null;
  extrapolated: boolean;
  exponent: number | null;
  message: string;
};

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`);
  if (!response.ok) throw new Error(`Request failed with ${response.status}`);
  return response.json() as Promise<T>;
}

const base = (workspaceId: string) => `/workspaces/${encodeURIComponent(workspaceId)}/engineering/bench`;

export function listBenchRuns(workspaceId: string): Promise<BenchRunList> {
  return getJson(`${base(workspaceId)}/runs`);
}

export function getBenchRun(workspaceId: string, runId: string): Promise<BenchRunDetail> {
  return getJson(`${base(workspaceId)}/runs/${encodeURIComponent(runId)}`);
}

export function compareBenchRuns(workspaceId: string, runA: string, runB: string): Promise<BenchCompare> {
  return getJson(`${base(workspaceId)}/compare?run_a=${encodeURIComponent(runA)}&run_b=${encodeURIComponent(runB)}`);
}

export function listBenchCards(workspaceId: string): Promise<BenchCardCatalog> {
  return getJson(`${base(workspaceId)}/cards`);
}

export function createBenchRun(workspaceId: string, payload: CreateBenchRunPayload): Promise<BenchRunDetail> {
  return fetch(`${API_BASE_URL}${base(workspaceId)}/runs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).then(async (response) => {
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(body?.detail?.message ?? body?.detail?.code ?? `Richiesta non riuscita (${response.status})`);
    }
    return response.json() as Promise<BenchRunDetail>;
  });
}

export function getRuntimeEstimate(
  workspaceId: string,
  params: { solver_kind: RuntimeSolverKind; physics_key?: string; target_size?: number },
): Promise<RuntimeEstimateResult> {
  const query = new URLSearchParams({ solver_kind: params.solver_kind });
  if (params.physics_key && params.physics_key.trim()) {
    query.set("physics_key", params.physics_key.trim());
  }
  if (params.target_size !== undefined && Number.isFinite(params.target_size) && params.target_size > 0) {
    query.set("target_size", String(params.target_size));
  }
  return getJson(`/workspaces/${encodeURIComponent(workspaceId)}/engineering/runtime-estimate?${query.toString()}`);
}

export function runElasticitySweep(
  workspaceId: string,
  payload: ElasticitySweepPayload,
): Promise<ElasticitySweepResponse> {
  return fetch(`${API_BASE_URL}${base(workspaceId)}/elasticity-sweep`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  }).then(async (response) => {
    if (!response.ok) {
      const body = await response.json().catch(() => null);
      throw new Error(body?.detail?.message ?? body?.detail?.code ?? `Richiesta non riuscita (${response.status})`);
    }
    return response.json() as Promise<ElasticitySweepResponse>;
  });
}
