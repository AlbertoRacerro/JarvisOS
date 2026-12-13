import { API_BASE_URL } from "./client";

async function apiRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

export type ResearchJobStatus = "queued" | "running" | "completed" | "failed" | "interrupted";
export type ResearchEvidenceBasis = "full_text" | "partial_text" | "abstract_only" | "company_claim" | "stored_claim" | "metadata_only";
export type ResearchRetrievedScope = "full_text" | "metadata_abstract" | "metadata_only" | "stored_claim" | "page";

export type ResearchEvidenceRecord = Readonly<{
  evidence_id: string;
  source_id: string;
  title: string;
  url: string | null;
  locator: string | null;
  retrieved_scope: ResearchRetrievedScope;
  retrieval_method: string;
  evidence_basis: ResearchEvidenceBasis;
  company_name: string | null;
  excerpt: string | null;
  truncated: boolean;
  error: string | null;
}>;

export type ResearchBriefItem = Readonly<{
  statement: string;
  evidence_id: string;
  source_title: string;
  source_ref: string;
  locator: string | null;
  retrieved_scope: ResearchRetrievedScope;
  retrieval_method: string;
  evidence_basis: ResearchEvidenceBasis;
  company_name: string | null;
  truncated: boolean;
  uncertainty: string | null;
}>;

export type ResearchBriefSection = Readonly<{
  key:
    | "state_of_the_art"
    | "energy"
    | "cost"
    | "maturity"
    | "who_has_tried_it"
    | "open_gap"
    | "adjacent_fields";
  title: string;
  status: "supported" | "unavailable";
  summary: string;
  items: readonly ResearchBriefItem[];
}>;

export type ResearchBrief = Readonly<{
  advisory: boolean;
  advisory_note: string;
  sections: readonly ResearchBriefSection[];
  coverage_limits: readonly string[];
  source_errors: Readonly<Record<string, string>>;
}>;

export type ResearchJobNotice = Readonly<{
  job_id: string;
  workspace_id: string;
  thread_id: string | null;
  question: string;
  status: "completed" | "failed" | "interrupted";
  ended_at: string | null;
  summary: string;
}>;

export type ResearchJobSummary = Readonly<{
  job_id: string;
  workspace_id: string;
  thread_id: string | null;
  question: string;
  status: ResearchJobStatus;
  include_public_search: boolean;
  route_class: string | null;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  notice_created_at: string | null;
  notice_acknowledged_at: string | null;
  acknowledged: boolean;
  ai_job_id: string | null;
  error: string | null;
  summary: string;
}>;

export type ResearchJobDetail = ResearchJobSummary & Readonly<{
  evidence_records: readonly ResearchEvidenceRecord[];
  brief: ResearchBrief | null;
  source_errors: Readonly<Record<string, string>>;
  coverage_limits: readonly string[];
}>;

export type ResearchJobListResponse = Readonly<{
  workspace_id: string;
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  unacknowledged_count: number;
  unacknowledged_notices: readonly ResearchJobNotice[];
  items: readonly ResearchJobSummary[];
}>;

export type ResearchJobAcknowledgeResponse = Readonly<{
  workspace_id: string;
  job_id: string;
  acknowledged_at: string;
  already_acknowledged: boolean;
}>;

export function submitResearchJob(
  workspaceId: string,
  payload: { question: string; thread_id?: string | null; include_public_search?: boolean; route_class?: string | null },
): Promise<ResearchJobDetail> {
  return apiRequest<ResearchJobDetail>(`/workspaces/${encodeURIComponent(workspaceId)}/research-jobs`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function listResearchJobs(
  workspaceId: string,
  params?: { limit?: number; offset?: number; thread_id?: string },
): Promise<ResearchJobListResponse> {
  const query = new URLSearchParams();
  if (params?.limit != null) query.set("limit", String(params.limit));
  if (params?.offset != null) query.set("offset", String(params.offset));
  if (params?.thread_id) query.set("thread_id", params.thread_id);
  const qs = query.toString();
  return apiRequest<ResearchJobListResponse>(
    `/workspaces/${encodeURIComponent(workspaceId)}/research-jobs${qs ? `?${qs}` : ""}`,
  );
}

export function getResearchJob(workspaceId: string, jobId: string): Promise<ResearchJobDetail> {
  return apiRequest<ResearchJobDetail>(
    `/workspaces/${encodeURIComponent(workspaceId)}/research-jobs/${encodeURIComponent(jobId)}`,
  );
}

export function acknowledgeResearchJobNotice(workspaceId: string, jobId: string): Promise<ResearchJobAcknowledgeResponse> {
  return apiRequest<ResearchJobAcknowledgeResponse>(
    `/workspaces/${encodeURIComponent(workspaceId)}/research-jobs/${encodeURIComponent(jobId)}/acknowledge`,
    { method: "POST" },
  );
}
